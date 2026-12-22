"""OPA adapter: every failure mode is PolicyUnavailable (callers deny), never an allow."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from src.core.errors import PolicyUnavailable
from src.providers.opa import DECISION_PATH, OpaPdp


def _pdp(status: int, body: Any) -> tuple[OpaPdp, list[dict[str, Any]]]:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == DECISION_PATH and request.method == "POST"
        seen.append(json.loads(request.content))
        return httpx.Response(status, json=body)

    return OpaPdp("http://opa:8181", transport=httpx.MockTransport(handler)), seen


async def test_allow_decision_is_parsed() -> None:
    pdp, seen = _pdp(200, {"result": {"allow": True, "reasons": [], "policy_version": "v1"}})
    decision = await pdp.decide({"action": "agents:run"})
    assert decision.allow and decision.policy_version == "v1"
    assert seen == [{"input": {"action": "agents:run"}}]


async def test_deny_decision_keeps_reasons() -> None:
    pdp, _ = _pdp(200, {"result": {"allow": False, "reasons": ["tenant is not active"]}})
    decision = await pdp.decide({})
    assert not decision.allow and decision.reasons == ("tenant is not active",)


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (200, {}),  # undefined decision (e.g. policy not loaded)
        (200, {"result": {"allow": "yes"}}),  # malformed
        (200, {"result": None}),
        (401, {"code": "unauthorized"}),  # OPA authorization refused the query
        (500, {"code": "internal_error"}),
    ],
)
async def test_bad_answers_fail_closed(status: int, body: Any) -> None:
    pdp, _ = _pdp(status, body)
    with pytest.raises(PolicyUnavailable):
        await pdp.decide({"action": "agents:run"})


async def test_unreachable_opa_fails_closed() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    pdp = OpaPdp("http://opa:8181", transport=httpx.MockTransport(refuse))
    with pytest.raises(PolicyUnavailable):
        await pdp.decide({"action": "agents:run"})
