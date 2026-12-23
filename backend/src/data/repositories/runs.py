"""Supervisor run records (``workflow_runs``): tenant-scoped, no deletes (ADR-048)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select, update

from src.core.tenancy import require_tenant
from src.db.models import WorkflowRun
from src.db.session import Database


def _uuid(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def _view(r: WorkflowRun) -> dict[str, Any]:
    return {
        "runId": str(r.id),
        "requestId": r.request_id,
        "threadId": r.thread_id,
        "userId": str(r.user_id) if r.user_id else None,
        "role": r.role,
        "status": r.status,
        "startedAt": r.started_at,
        "finishedAt": r.finished_at,
        "durationMs": r.duration_ms,
        "usage": {
            "tokensIn": r.tokens_in,
            "tokensOut": r.tokens_out,
            "estimatedCostUsd": float(r.cost_usd),
            "models": r.models_used,
        },
        "error": r.error,
        "cancelRequestedAt": r.cancel_requested_at,
    }


class WorkflowRunRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def started(
        self, *, request_id: str, thread_id: str, user_id: str | None, role: str
    ) -> None:
        async with self.db.session() as session:
            session.add(
                WorkflowRun(
                    tenant_id=require_tenant(), request_id=request_id[:64],
                    thread_id=thread_id, user_id=_uuid(user_id), role=role[:30],
                )
            )  # fmt: skip

    async def finished(
        self,
        thread_id: str,
        *,
        status: str,
        duration_ms: int,
        usage: dict[str, Any],
        error: str | None = None,
    ) -> None:
        values: dict[str, Any] = {
            "status": status,
            "duration_ms": duration_ms,
            "tokens_in": int(usage.get("tokensIn", 0) or 0),
            "tokens_out": int(usage.get("tokensOut", 0) or 0),
            "cost_usd": Decimal(str(usage.get("estimatedCostUsd", 0) or 0)),
            "models_used": list(usage.get("models", []) or []),
            "error": error[:300] if error else None,
        }
        if status != "paused":
            values["finished_at"] = datetime.now(UTC)
        async with self.db.session() as session:
            await session.execute(
                update(WorkflowRun).where(WorkflowRun.thread_id == thread_id).values(**values)
            )

    async def by_request(self, request_id: str) -> dict[str, Any] | None:
        """This tenant's latest run for a request id (RLS: another tenant's is invisible)."""
        stmt = (
            select(WorkflowRun)
            .where(WorkflowRun.request_id == request_id)
            .order_by(WorkflowRun.started_at.desc())
            .limit(1)
        )
        async with self.db.session() as session:
            run = await session.scalar(stmt)
        return _view(run) if run else None

    async def mark_cancel_requested(self, thread_id: str, by: str | None) -> None:
        async with self.db.session() as session:
            await session.execute(
                update(WorkflowRun)
                .where(WorkflowRun.thread_id == thread_id)
                .values(cancel_requested_at=datetime.now(UTC), cancel_requested_by=_uuid(by))
            )
