"""Request PEP (require_permission) and tool PEP (tool registry) ask the PDP and fail closed;
grants have one source of truth (ADR-043)."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.core.domain import Role
from src.core.errors import Forbidden, PolicyUnavailable
from src.policies.pdp import PolicyDecision
from src.security.audit import AuditService, InMemoryAuditStore
from src.security.auth import Principal, require_permission
from src.security.rbac import DEFAULT_ROLE_PERMISSIONS, PERMISSIONS, load_policy_data
from src.tools.base import InMemoryRecorder, ToolContext, ToolSpec
from src.tools.inputs import PortfolioInput
from src.tools.registry import ToolRegistry

NW = "0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01"
PRINCIPAL = Principal(user_id="u-1", email=None, role=Role.ANALYST, tenant_id=NW)
SRC = Path(__file__).resolve().parents[2] / "src"


class FakePdp:
    def __init__(self, allow: bool = True, *, broken: bool = False) -> None:
        self.allow, self.broken, self.inputs = allow, broken, []

    async def decide(self, policy_input: dict[str, Any]) -> PolicyDecision:
        self.inputs.append(policy_input)
        if self.broken:
            raise PolicyUnavailable("policy engine unavailable")
        reasons = () if self.allow else ("no role of the caller grants agents:run",)
        return PolicyDecision(self.allow, reasons, "2026.12.22-1")


def _request(pdp: Any) -> tuple[Any, InMemoryAuditStore]:
    store = InMemoryAuditStore()
    container = SimpleNamespace(pdp=pdp, audit=AuditService(store))
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(container=container))), store


# ---------------------------------------------------------------- request PEP


async def test_allowed_request_passes_verified_facts_only() -> None:
    pdp = FakePdp(allow=True)
    request, _ = _request(pdp)
    assert await require_permission("agents:run")(request=request, principal=PRINCIPAL) is PRINCIPAL
    assert pdp.inputs == [
        {
            "subject": {"user_id": "u-1", "roles": ["analyst"], "tenant_id": NW},
            "action": "agents:run",
            "tenant": {"id": NW, "status": "active"},
        }
    ]


async def test_denied_request_is_forbidden_and_audited_with_policy_version() -> None:
    request, store = _request(FakePdp(allow=False))
    with pytest.raises(Forbidden):
        await require_permission("agents:run")(request=request, principal=PRINCIPAL)
    event = store.events[-1]
    assert event.action == "policy.decision" and event.decision == "deny"
    assert event.details["policy_version"] == "2026.12.22-1"


async def test_unreachable_pdp_fails_closed() -> None:
    request, _ = _request(FakePdp(broken=True))
    with pytest.raises(PolicyUnavailable):
        await require_permission("agents:run")(request=request, principal=PRINCIPAL)


async def test_missing_pdp_fails_closed() -> None:
    request, _ = _request(None)
    with pytest.raises(PolicyUnavailable):
        await require_permission("agents:run")(request=request, principal=PRINCIPAL)


# ---------------------------------------------------------------- tool PEP


async def _echo(args: PortfolioInput, ctx: ToolContext) -> dict[str, Any]:
    return {"ok": True}


def _registry(pdp: Any) -> tuple[ToolRegistry, InMemoryRecorder]:
    recorder = InMemoryRecorder()
    reg = ToolRegistry(recorder, pdp=pdp)
    reg.register(ToolSpec("calculate_var", ("risk",), "VaR", PortfolioInput, _echo, "risk:analyze"))
    return reg, recorder


CTX = ToolContext(role=Role.RISK_MANAGER, tenant_id=NW, user_id="u-1", agent="risk")


async def test_tool_call_asks_the_pdp() -> None:
    pdp = FakePdp(allow=True)
    reg, _ = _registry(pdp)
    assert (await reg.execute("calculate_var", {"portfolio_id": "PF-A"}, CTX)).ok
    sent = pdp.inputs[0]
    assert sent["action"] == "risk:analyze" and sent["agent"] == {"key": "risk"}
    assert sent["resource"] == {"type": "tool", "id": "calculate_var", "tenant_id": None}


async def test_tool_denial_carries_policy_version_and_is_audited() -> None:
    reg, recorder = _registry(FakePdp(allow=False))
    result = await reg.execute("calculate_var", {"portfolio_id": "PF-A"}, CTX)
    assert not result.ok and result.error is not None
    assert "policy 2026.12.22-1" in result.error.message
    assert recorder.denied


async def test_tool_call_fails_closed_when_pdp_is_down() -> None:
    reg, _ = _registry(FakePdp(broken=True))
    result = await reg.execute("calculate_var", {"portfolio_id": "PF-A"}, CTX)
    assert not result.ok and result.error is not None
    assert result.error.message == "policy engine unavailable"


# ---------------------------------------------------------------- one source of truth


def test_roles_in_policy_data_match_the_role_enum() -> None:
    assert set(load_policy_data()["roles"]) == {r.value for r in Role}
    assert set(DEFAULT_ROLE_PERMISSIONS) == set(Role)


def test_every_permission_used_in_code_exists_in_policy_data() -> None:
    pattern = re.compile(r"^[a-z_]+:[a-z_]+$")
    prefixes = {p.split(":")[0] for p in PERMISSIONS}
    used: set[str] = set()
    for folder in ("tools", "api", "orchestration"):
        for path in (SRC / folder).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                value = node.value if isinstance(node, ast.Constant) else None
                if (
                    isinstance(value, str)
                    and pattern.match(value)
                    and value.split(":")[0] in prefixes
                ):
                    used.add(value)
    assert used, "no permission literals found: scan is broken"
    assert used <= set(PERMISSIONS), sorted(used - set(PERMISSIONS))
