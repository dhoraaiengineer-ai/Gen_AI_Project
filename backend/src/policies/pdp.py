"""Policy decision point (PDP) contract and inputs (ADR-043, CLAUDE.md capability 4).

Policy enforcement points (PEPs) — the route guard and the tool registry — build a
:func:`decision_input` from server-verified facts only and ask a :class:`PolicyDecisionPoint`.
In every running environment that is OPA (``src/providers/opa.py``) evaluating
``infrastructure/opa/policies/auronexa``. :class:`EmbeddedPdp` mirrors that Rego for offline
tests and OPA-less local runs only; ``tests/integration/test_policy_parity.py`` proves both give
the same decisions, and settings refuse it in staging and production.

Any failure to obtain a decision raises :class:`~src.core.errors.PolicyUnavailable`; callers
deny (fail closed). There is no "allow on error" path.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class PolicyDecision:
    allow: bool
    reasons: tuple[str, ...] = ()
    policy_version: str = ""

    @classmethod
    def from_result(cls, result: Any) -> PolicyDecision:
        """Strictly parse a PDP result; anything malformed is a denial, never an allow."""
        if not isinstance(result, dict) or not isinstance(result.get("allow"), bool):
            raise ValueError("malformed policy decision")
        reasons = result.get("reasons") or []
        if not isinstance(reasons, list):
            raise ValueError("malformed policy reasons")
        return cls(
            allow=result["allow"],
            reasons=tuple(str(r) for r in reasons),
            policy_version=str(result.get("policy_version") or ""),
        )


class PolicyDecisionPoint(Protocol):
    async def decide(self, policy_input: dict[str, Any]) -> PolicyDecision: ...


@dataclass(frozen=True)
class Resource:
    type: str
    id: str | None = None
    tenant_id: str | None = None  # None = platform resource
    attributes: dict[str, Any] = field(default_factory=dict)


def decision_input(
    *,
    action: str,
    tenant_id: str | None,
    roles: list[str] | tuple[str, ...],
    user_id: str | None = None,
    tenant_status: str | None = None,
    resource: Resource | None = None,
    agent: str | None = None,
) -> dict[str, Any]:
    """The policy input. ``tenant_status`` is only passed by the request PEP, which has just
    verified it through the membership; the tool PEP omits the ``tenant`` object."""
    data: dict[str, Any] = {
        "subject": {"user_id": user_id, "roles": list(roles), "tenant_id": tenant_id},
        "action": action,
    }
    if tenant_status is not None:
        data["tenant"] = {"id": tenant_id, "status": tenant_status}
    if resource is not None:
        data["resource"] = {
            "type": resource.type,
            "id": resource.id,
            "tenant_id": resource.tenant_id,
            **resource.attributes,
        }
    if agent is not None:
        data["agent"] = {"key": agent}
    return data


class EmbeddedPdp:
    """Python mirror of ``auronexa/authz.rego`` for offline tests and OPA-less local runs."""

    def __init__(self, policy_data: dict[str, Any]) -> None:
        self.data = policy_data

    async def decide(self, policy_input: dict[str, Any]) -> PolicyDecision:
        return self.evaluate(policy_input)

    def evaluate(self, inp: dict[str, Any]) -> PolicyDecision:
        subject = inp.get("subject") or {}
        action = inp.get("action")
        permissions: dict[str, Any] = self.data["permissions"]
        roles: dict[str, Any] = self.data["roles"]
        # Same validity rules as the Rego: null, "" and non-strings count as missing.
        has_action = isinstance(action, str) and action != ""
        tenant = subject.get("tenant_id")
        has_tenant = isinstance(tenant, str) and tenant != ""
        subject_roles = subject.get("roles")
        permitted = (
            has_action
            and isinstance(subject_roles, list)
            and any(
                isinstance(role, str) and action in roles.get(role, {}).get("permissions", [])
                for role in subject_roles
            )
        )
        deny: set[str] = set()
        if not has_tenant:
            deny.add("missing tenant context")
        if not has_action:
            deny.add("missing action")
        elif action not in permissions:
            deny.add("unknown action")
        elif not permitted:
            deny.add(f"no role of the caller grants {action}")
        tenant = inp.get("tenant")
        if tenant:
            if tenant.get("id") != subject.get("tenant_id"):
                deny.add("tenant context mismatch")
            if tenant.get("status") != "active":
                deny.add("tenant is not active")
        resource = inp.get("resource") or {}
        owner = resource.get("tenant_id")
        if owner is not None and owner != subject.get("tenant_id"):
            deny.add("resource belongs to another tenant")
        if resource.get("type") == "document":
            deny |= self._document_denials(resource, subject_roles)
        return PolicyDecision(
            allow=permitted and not deny,
            reasons=tuple(sorted(deny)),
            policy_version=str(self.data.get("policy_version", "")),
        )

    def _document_denials(self, resource: dict[str, Any], subject_roles: Any) -> set[str]:
        classifications: dict[str, Any] = self.data.get("classifications", {})
        classification = resource.get("classification")
        if not isinstance(classification, str) or classification not in classifications:
            return {"unknown document classification"}
        required = classifications[classification].get("requires")
        roles: dict[str, Any] = self.data["roles"]
        granted = isinstance(subject_roles, list) and any(
            isinstance(role, str) and required in roles.get(role, {}).get("permissions", [])
            for role in subject_roles
        )
        if required is None or granted:
            return set()
        return {f"classification {classification} requires {required}"}
