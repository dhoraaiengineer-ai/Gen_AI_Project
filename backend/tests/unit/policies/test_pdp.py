"""Policy decisions: the embedded mirror of authz.rego, strict result parsing, decision inputs.
(Parity with real OPA: tests/integration/test_policy_parity.py.)"""

from __future__ import annotations

from typing import Any

import pytest

from src.core.domain import Role
from src.policies.pdp import EmbeddedPdp, PolicyDecision, Resource, decision_input
from src.security.rbac import CLASSIFICATION_ACCESS, POLICY_VERSION, load_policy_data

NW = "0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01"
CT = "0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a02"
PDP = EmbeddedPdp(load_policy_data())


def _inp(role: str, action: str, **kw: Any) -> dict[str, Any]:
    return decision_input(action=action, tenant_id=NW, roles=[role], user_id="u-1", **kw)


@pytest.mark.parametrize(
    ("role", "action"),
    [
        ("analyst", "agents:run"),
        ("risk_manager", "risk:analyze"),
        ("compliance_officer", "approvals:decide"),
        ("viewer", "dashboard:read"),
    ],
)
def test_granted_actions_are_allowed(role: str, action: str) -> None:
    decision = PDP.evaluate(_inp(role, action, tenant_status="active"))
    assert decision.allow and decision.reasons == ()
    assert decision.policy_version == POLICY_VERSION


@pytest.mark.parametrize(
    ("role", "action", "reason"),
    [
        ("viewer", "agents:run", "no role of the caller grants agents:run"),
        ("admin", "approvals:decide", "no role of the caller grants approvals:decide"),
        ("admin", "documents:read", "unknown action"),
        ("superuser", "agents:run", "no role of the caller grants agents:run"),
    ],
)
def test_ungranted_actions_are_denied_with_reasons(role: str, action: str, reason: str) -> None:
    decision = PDP.evaluate(_inp(role, action))
    assert not decision.allow and reason in decision.reasons


def test_missing_tenant_is_denied() -> None:
    decision = PDP.evaluate(decision_input(action="agents:run", tenant_id=None, roles=["analyst"]))
    assert not decision.allow and "missing tenant context" in decision.reasons


@pytest.mark.parametrize("status", ["suspended", "offboarding", ""])
def test_inactive_tenant_is_denied(status: str) -> None:
    assert not PDP.evaluate(_inp("analyst", "agents:run", tenant_status=status)).allow


def test_cross_tenant_resource_is_denied_platform_resource_is_not() -> None:
    foreign = Resource(type="portfolio", id="PF-A", tenant_id=CT)
    decision = PDP.evaluate(_inp("risk_manager", "risk:analyze", resource=foreign))
    assert not decision.allow and "resource belongs to another tenant" in decision.reasons
    platform = Resource(type="agent", id="market", tenant_id=None)
    assert PDP.evaluate(_inp("analyst", "agents:run", resource=platform)).allow


def test_empty_input_is_denied() -> None:
    assert not PDP.evaluate({}).allow


@pytest.mark.parametrize(
    "result",
    [None, [], {}, {"allow": "true"}, {"allow": 1}, {"allow": True, "reasons": "no"}],
)
def test_malformed_results_never_parse_as_allow(result: Any) -> None:
    with pytest.raises(ValueError):
        PolicyDecision.from_result(result)


def test_decision_input_shapes() -> None:
    inp = decision_input(
        action="risk:analyze",
        tenant_id=NW,
        roles=["risk_manager"],
        user_id="u-1",
        tenant_status="active",
        resource=Resource(type="tool", id="calculate_var"),
        agent="risk",
    )
    assert inp["tenant"] == {"id": NW, "status": "active"}
    assert inp["resource"]["tenant_id"] is None and inp["agent"] == {"key": "risk"}
    assert "tenant" not in decision_input(action="x:y", tenant_id=NW, roles=[])


# ---------------------------------------------------------------- documents (ABAC, ADR-044)


def _doc(role: str, classification: Any, tenant: str = NW) -> dict[str, Any]:
    resource = Resource("document", "d-1", tenant, {"classification": classification})
    return _inp(role, "documents:write", tenant_status="active", resource=resource)


@pytest.mark.parametrize(
    ("role", "classification", "allowed"),
    [
        ("analyst", "public", True),
        ("analyst", "internal", True),
        ("analyst", "restricted", False),
        ("analyst", "confidential", False),
        ("compliance_officer", "confidential", True),
        ("compliance_officer", "top-secret", False),
        ("compliance_officer", None, False),
    ],
)
def test_document_classification_rules(role: str, classification: Any, allowed: bool) -> None:
    assert PDP.evaluate(_doc(role, classification)).allow is allowed


def test_document_denial_explains_the_clearance() -> None:
    decision = PDP.evaluate(_doc("analyst", "confidential"))
    assert "classification confidential requires documents:read_restricted" in decision.reasons


def test_classification_filter_derives_from_the_same_rules() -> None:
    assert CLASSIFICATION_ACCESS[Role.ANALYST] == {"public", "internal"}
    assert CLASSIFICATION_ACCESS[Role.COMPLIANCE_OFFICER] == {
        "public",
        "internal",
        "restricted",
        "confidential",
    }
