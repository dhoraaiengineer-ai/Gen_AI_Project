"""Model registry, approval history and evaluation runs (ADR-047)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.core.domain import (
    EVALUATION_STATUSES,
    MODEL_HOSTING,
    MODEL_PURPOSES,
    MODEL_STATUSES,
)
from src.db.base import Base, TenantScoped, TimestampMixin, in_list

_CLASSIFICATIONS = ("public", "internal", "restricted", "confidential")


class ModelRecord(TimestampMixin, Base):
    """A model the platform may call. Platform reference data: not ``TenantScoped``."""

    __tablename__ = "model_registry"
    __table_args__ = (
        UniqueConstraint("provider", "model", "version"),
        CheckConstraint("provider ~ '^[a-z][a-z0-9_-]{1,19}$'", name="provider"),
        CheckConstraint(in_list("hosting", MODEL_HOSTING), name="hosting"),
        CheckConstraint(in_list("status", MODEL_STATUSES), name="status"),
        CheckConstraint(in_list("max_classification", _CLASSIFICATIONS), name="classification"),
        CheckConstraint(
            "purposes <@ ARRAY[" + ", ".join(f"'{p}'" for p in MODEL_PURPOSES) + "]::text[] "
            "AND cardinality(purposes) > 0",
            name="purposes",
        ),
        CheckConstraint(
            "status <> 'approved' OR (approved_by IS NOT NULL AND approved_at IS NOT NULL)",
            name="approval",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(20), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[str] = mapped_column(
        String(80), nullable=False, server_default="provider-managed"
    )
    purposes: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    hosting: Mapped[str] = mapped_column(String(10), nullable=False)
    max_classification: Mapped[str] = mapped_column(
        String(12), nullable=False, server_default="internal"
    )
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="proposed")
    owner: Mapped[str] = mapped_column(String(160), nullable=False, server_default="platform-team")
    notes: Mapped[str | None] = mapped_column(String(500))
    evaluation_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("evaluation_runs.id", ondelete="SET NULL")
    )
    approved_by: Mapped[str | None] = mapped_column(String(160))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status_reason: Mapped[str | None] = mapped_column(String(300))


class ModelHistory(Base):
    """Append-only record of every registry status change."""

    __tablename__ = "model_registry_history"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    model_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("model_registry.id", ondelete="CASCADE"), nullable=False, index=True
    )
    from_status: Mapped[str | None] = mapped_column(String(10))
    to_status: Mapped[str] = mapped_column(String(10), nullable=False)
    actor: Mapped[str] = mapped_column(String(160), nullable=False)
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    evaluation_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("evaluation_runs.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class EvaluationRun(TenantScoped, Base):
    """One evaluation suite result with its provenance. Append-only for the application."""

    __tablename__ = "evaluation_runs"
    __table_args__ = (
        CheckConstraint(in_list("status", EVALUATION_STATUSES), name="status"),
        CheckConstraint("suite ~ '^[a-z][a-z0-9_-]{1,29}$'", name="suite"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    suite: Mapped[str] = mapped_column(String(30), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    thresholds: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    failures: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default="[]")
    models: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, server_default="{}")
    provenance: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    dataset_sha256: Mapped[str | None] = mapped_column(String(64))
    code_version: Mapped[str | None] = mapped_column(String(64))
    started_by: Mapped[str] = mapped_column(String(160), nullable=False)
    mlflow_run_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# Newest runs first per suite (DESC, as in the migration).
Index("ix_evaluation_runs_suite_created", EvaluationRun.suite, EvaluationRun.created_at.desc())


LLM_PURPOSES = ("answer", "agent", "judge", "embedding", "reranker", "other")


class LlmUsage(TenantScoped, Base):
    """One model call, for cost attribution and quotas (ADR-049). No prompt or output text."""

    __tablename__ = "llm_usage"
    __table_args__ = (
        CheckConstraint("tokens_in >= 0 AND tokens_out >= 0 AND cost_usd >= 0", name="usage"),
        CheckConstraint(in_list("purpose", LLM_PURPOSES), name="purpose"),
        Index("ix_llm_usage_tenant_created", "tenant_id", "created_at"),
        Index("ix_llm_usage_request_id", "request_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    request_id: Mapped[str | None] = mapped_column(String(64))
    user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    model: Mapped[str] = mapped_column(String(160), nullable=False)
    purpose: Mapped[str] = mapped_column(String(12), nullable=False)
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False, server_default="0")
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
