"""Tenant LLM policy reads and the usage ledger (ADR-049)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select

from src.core.tenancy import require_tenant, tenant_scope
from src.db.models import LlmUsage, TenantSettings
from src.db.session import Database


class TenantLlmPolicyRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def settings(self, tenant_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        """(model_policy, limits) for one tenant, read in that tenant's own scope."""
        with tenant_scope(tenant_id):
            async with self.db.session() as session:
                row = await session.get(TenantSettings, uuid.UUID(str(tenant_id)))
        if row is None:
            return {}, {}
        return dict(row.model_policy or {}), dict(row.limits or {})


def _day_start(day: datetime | None = None) -> datetime:
    now = day or datetime.now(UTC)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


class LlmUsageRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def record(
        self,
        *,
        model: str,
        purpose: str,
        tokens_in: int,
        tokens_out: int,
        cost_usd: float,
        latency_ms: int | None,
        status: str,
        request_id: str | None,
        user_id: str | None,
    ) -> None:
        try:
            user = uuid.UUID(user_id) if user_id else None
        except ValueError:
            user = None
        async with self.db.session() as session:
            session.add(
                LlmUsage(
                    tenant_id=require_tenant(), model=model[:160], purpose=purpose[:12],
                    tokens_in=tokens_in, tokens_out=tokens_out,
                    cost_usd=Decimal(str(round(cost_usd, 6))), latency_ms=latency_ms,
                    status=status[:20], request_id=(request_id or None) and request_id[:64],
                    user_id=user,
                )
            )  # fmt: skip

    async def today(self) -> tuple[int, float]:
        """(tokens, cost USD) the current tenant used since 00:00 UTC (quota reconciliation)."""
        stmt = select(
            func.coalesce(func.sum(LlmUsage.tokens_in + LlmUsage.tokens_out), 0),
            func.coalesce(func.sum(LlmUsage.cost_usd), 0),
        ).where(LlmUsage.created_at >= _day_start())
        async with self.db.session() as session:
            tokens, cost = (await session.execute(stmt)).one()
        return int(tokens), float(cost)

    async def summary(self, days: int = 7) -> dict[str, Any]:
        """Per-day and per-model usage of the current tenant (cost attribution)."""
        since = _day_start() - timedelta(days=days - 1)
        day = func.date_trunc("day", LlmUsage.created_at)
        by_day = (
            select(day, func.count(), func.sum(LlmUsage.tokens_in + LlmUsage.tokens_out),
                   func.sum(LlmUsage.cost_usd))
            .where(LlmUsage.created_at >= since).group_by(day).order_by(day)
        )  # fmt: skip
        by_model = (
            select(LlmUsage.model, LlmUsage.purpose, func.count(),
                   func.sum(LlmUsage.tokens_in), func.sum(LlmUsage.tokens_out),
                   func.sum(LlmUsage.cost_usd))
            .where(LlmUsage.created_at >= since)
            .group_by(LlmUsage.model, LlmUsage.purpose).order_by(LlmUsage.model)
        )  # fmt: skip
        async with self.db.session() as session:
            days_rows = (await session.execute(by_day)).all()
            model_rows = (await session.execute(by_model)).all()
        return {
            "since": since,
            "days": [
                {"day": d.date().isoformat(), "calls": c, "tokens": int(t or 0),
                 "costUsd": float(cost or 0)}
                for d, c, t, cost in days_rows
            ],
            "models": [
                {"model": m, "purpose": p, "calls": c, "tokensIn": int(i or 0),
                 "tokensOut": int(o or 0), "costUsd": float(cost or 0)}
                for m, p, c, i, o, cost in model_rows
            ],
        }  # fmt: skip
