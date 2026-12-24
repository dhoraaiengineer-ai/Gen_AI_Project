"""Model governance views: the model registry and the tenant's evaluation runs (ADR-047)."""

from __future__ import annotations

from typing import Any

from src.container import Container
from src.data.repositories.evaluations import EvaluationRepository
from src.data.repositories.llm_usage import LlmUsageRepository, TenantLlmPolicyRepository
from src.data.repositories.model_registry import ModelRegistryRepository
from src.governance import prompts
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

    async def evaluations(
        self, principal: Principal, *, suite: str | None, limit: int
    ) -> list[dict[str, Any]]:
        """The caller's tenant's evaluation runs only (tenant scope and RLS)."""
        return await EvaluationRepository(self.container._require_db()).recent(
            suite=suite, limit=limit
        )
