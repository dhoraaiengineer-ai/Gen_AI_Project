"""Model governance views: the model registry and the tenant's evaluation runs (ADR-047)."""

from __future__ import annotations

from typing import Any

from src.container import Container
from src.data.repositories.evaluations import EvaluationRepository
from src.data.repositories.llm_usage import LlmUsageRepository, TenantLlmPolicyRepository
from src.data.repositories.model_registry import ModelRegistryRepository
from src.data.repositories.oversight import OversightRepository
from src.governance import prompts
from src.schemas.views import (
    IncidentActionRequest,
    IncidentRequest,
    IncidentStatusRequest,
    RiskRequest,
)
from src.security.audit import AuditEvent
from src.security.auth import Principal


class GovernancePresenter:
    def __init__(self, container: Container) -> None:
        self.container = container

    async def models(self, principal: Principal) -> dict[str, Any]:
        """Every registered model with its status. The prompt versions in use are included so a
        reviewer sees exactly what the running code sends to models."""
        repo = ModelRegistryRepository(self.container._require_db())
        return {"models": await repo.list_models(), "prompts": prompts.versions()}

    async def usage(self, principal: Principal, *, days: int) -> dict[str, Any]:
        """This tenant's model usage and estimated cost (cost attribution), with its policy."""
        db = self.container._require_db()
        model_policy, limits = await TenantLlmPolicyRepository(db).settings(principal.tenant_id)
        summary = await LlmUsageRepository(db).summary(days)
        return summary | {
            "policy": {
                "allowedModels": sorted(model_policy.get("allowed_models") or []),
                "limits": {k: v for k, v in limits.items() if k.startswith("llm_")},
            }
        }

    def _oversight(self) -> OversightRepository:
        return OversightRepository(self.container._require_db())

    async def audit_integrity(self, principal: Principal) -> dict[str, Any]:
        """Recompute this tenant's tamper-evident audit chain (ADR-053)."""
        return await self._oversight().verify_audit_chain()

    async def risks(self, principal: Principal) -> list[dict[str, Any]]:
        """Platform risks and this tenant's own, highest score first."""
        return await self._oversight().risks()

    async def save_risk(self, principal: Principal, key: str, body: RiskRequest) -> dict[str, Any]:
        risk = await self._oversight().save_risk(
            {"key": key, **body.model_dump()}, tenant=principal.tenant_id
        )
        await self._audit(principal, "risk.save", f"risk:{key}")
        return risk

    async def incidents(self, principal: Principal, status: str | None) -> list[dict[str, Any]]:
        return await self._oversight().incidents(status=status)

    async def incident(self, principal: Principal, incident_id: str) -> dict[str, Any]:
        return await self._oversight().incident(incident_id)

    async def open_incident(self, principal: Principal, body: IncidentRequest) -> dict[str, Any]:
        incident = await self._oversight().open_incident(
            severity=body.severity, title=body.title, summary=body.summary,
            opened_by=f"user:{principal.user_id}", tenant=principal.tenant_id,
            risk_id=body.risk_id,
        )  # fmt: skip
        await self._audit(principal, "incident.open", f"incident:{incident['id']}")
        return incident

    async def incident_status(
        self, principal: Principal, incident_id: str, body: IncidentStatusRequest
    ) -> dict[str, Any]:
        incident = await self._oversight().transition(
            incident_id, body.status, actor=f"user:{principal.user_id}", review=body.review
        )
        await self._audit(principal, f"incident.{body.status}", f"incident:{incident_id}")
        return incident

    async def incident_action(
        self, principal: Principal, incident_id: str, body: IncidentActionRequest
    ) -> dict[str, Any]:
        await self._oversight().record_action(
            incident_id, action=body.action, target=body.target,
            actor=f"user:{principal.user_id}", note=body.note,
        )  # fmt: skip
        await self._audit(principal, "incident.action", f"incident:{incident_id}")
        return await self._oversight().incident(incident_id)

    async def _audit(self, principal: Principal, action: str, resource: str) -> None:
        await self.container.audit.record(
            AuditEvent(
                action=action,
                decision="allow",
                resource=resource[:120],
                user_id=principal.user_id,
                user_role=principal.role.value,
            )
        )

    async def evaluations(
        self, principal: Principal, *, suite: str | None, limit: int
    ) -> list[dict[str, Any]]:
        """The caller's tenant's evaluation runs only (tenant scope and RLS)."""
        return await EvaluationRepository(self.container._require_db()).recent(
            suite=suite, limit=limit
        )
