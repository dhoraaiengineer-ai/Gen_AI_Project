"""Evaluation run records: append-only and tenant-scoped (ADR-047, MT-13 Phase 9)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select

from src.core.tenancy import require_tenant
from src.db.models import EvaluationRun
from src.db.session import Database


class EvaluationRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def record(
        self,
        *,
        suite: str,
        status: str,
        metrics: dict[str, Any],
        thresholds: dict[str, Any],
        failures: Sequence[str],
        models: Sequence[str],
        provenance: dict[str, Any],
        started_by: str,
        mlflow_run_id: str | None = None,
    ) -> str:
        """Insert one run for the current tenant (RLS checks it); returns the run id."""
        dataset = provenance.get("dataset") or {}
        run = EvaluationRun(
            id=uuid.uuid4(),
            tenant_id=require_tenant(),
            suite=suite,
            status=status,
            metrics=metrics,
            thresholds=thresholds,
            failures=list(failures),
            models=sorted(models),
            provenance=provenance,
            dataset_sha256=dataset.get("sha256"),
            code_version=str(provenance.get("code_version", ""))[:64] or None,
            started_by=started_by[:160],
            mlflow_run_id=mlflow_run_id,
        )
        async with self.db.session() as session:
            session.add(run)
        return str(run.id)

    async def recent(self, *, suite: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """The current tenant's runs, newest first."""
        stmt = select(EvaluationRun).order_by(EvaluationRun.created_at.desc()).limit(limit)
        if suite:
            stmt = stmt.where(EvaluationRun.suite == suite)
        async with self.db.session() as session:
            rows = list(await session.scalars(stmt))
        return [
            {
                "id": str(r.id),
                "suite": r.suite,
                "status": r.status,
                "metrics": r.metrics,
                "failures": r.failures,
                "models": r.models,
                "prompts": (r.provenance or {}).get("prompts", {}),
                "datasetSha256": r.dataset_sha256,
                "codeVersion": r.code_version,
                "startedBy": r.started_by,
                "createdAt": r.created_at,
            }
            for r in rows
        ]
