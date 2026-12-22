"""Real OPA and the embedded mirror decide identically (ADR-043). Needs OPA_TEST_URL, e.g.
``http://127.0.0.1:8181`` with the repository policies loaded (`docker compose up -d opa`)."""

from __future__ import annotations

import itertools
import os
from typing import Any

import pytest

from src.policies.pdp import EmbeddedPdp, Resource, decision_input
from src.providers.opa import OpaPdp
from src.security.rbac import PERMISSIONS, load_policy_data

URL = os.environ.get("OPA_TEST_URL")
pytestmark = pytest.mark.skipif(not URL, reason="OPA_TEST_URL not set")

NW = "0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01"
CT = "0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a02"
ROLES = [*load_policy_data()["roles"], "superuser"]
ACTIONS = [*PERMISSIONS, "documents:read", ""]


def _cases() -> list[dict[str, Any]]:
    cases = [
        decision_input(action=a, tenant_id=NW, roles=[r], user_id="u-1", tenant_status="active")
        for r, a in itertools.product(ROLES, ACTIONS)
    ]
    cases += [
        decision_input(action="agents:run", tenant_id=None, roles=["analyst"]),
        decision_input(action="agents:run", tenant_id=NW, roles=["analyst"],
                       tenant_status="suspended"),
        decision_input(action="risk:analyze", tenant_id=NW, roles=["risk_manager"],
                       resource=Resource("portfolio", "PF-A", CT)),
        decision_input(action="agents:run", tenant_id=NW, roles=["analyst"],
                       resource=Resource("agent", "market", None), agent="market"),
        decision_input(action="risk:analyze", tenant_id=NW, roles=["risk_manager", "viewer"]),
        {"subject": {"tenant_id": NW, "roles": ["analyst"]}, "action": "agents:run",
         "tenant": {"id": CT, "status": "active"}},
        # documents (ABAC): every role × classification, plus unknown/missing classification
        *[decision_input(action="documents:write", tenant_id=NW, roles=[r], tenant_status="active",
                         resource=Resource("document", "d-1", NW, {"classification": c}))
          for r in ROLES for c in ("public", "internal", "restricted", "confidential", "x", None)],
        # null/empty/non-string tenants and actions (the bug this test first caught)
        {"subject": {"tenant_id": "", "roles": ["analyst"]}, "action": "agents:run"},
        {"subject": {"tenant_id": True, "roles": ["analyst"]}, "action": "agents:run"},
        {"subject": {"tenant_id": NW, "roles": ["analyst"]}, "action": None},
        {"subject": {"tenant_id": NW, "roles": "analyst"}, "action": "agents:run"},
        {},
    ]  # fmt: skip
    return cases


async def test_opa_and_embedded_agree_on_every_case() -> None:
    assert URL
    opa, embedded = OpaPdp(URL), EmbeddedPdp(load_policy_data())
    mismatches = []
    try:
        for case in _cases():
            remote, local = await opa.decide(case), embedded.evaluate(case)
            if (remote.allow, set(remote.reasons), remote.policy_version) != (
                local.allow,
                set(local.reasons),
                local.policy_version,
            ):
                mismatches.append((case, remote, local))
    finally:
        await opa.aclose()
    assert not mismatches, mismatches[:3]
