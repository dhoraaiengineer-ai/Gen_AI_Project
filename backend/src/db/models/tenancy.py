"""Tenants, identities and memberships (ADR-026, ADR-041).

``AppUser`` and ``TenantMembership`` are deliberately **not** ``TenantScoped``: they are read
while the active tenant is being established (before any tenant is trusted), so the automatic
tenant filter cannot apply. Their repository always filters by user and tenant explicitly.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, TimestampMixin, in_list

TENANT_STATUSES = ("active", "suspended", "offboarding")
TENANT_PLANS = ("demo", "standard", "enterprise")
APP_USER_STATUSES = ("active", "disabled")
MEMBERSHIP_STATUSES = ("active", "suspended", "revoked")


class Tenant(TimestampMixin, Base):
    __tablename__ = "tenants"
    __table_args__ = (
        CheckConstraint("slug ~ '^[a-z0-9][a-z0-9-]{1,40}$'", name="slug_format"),
        CheckConstraint(in_list("status", TENANT_STATUSES), name="status"),
        CheckConstraint(in_list("plan", TENANT_PLANS), name="plan"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    slug: Mapped[str] = mapped_column(String(42), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="active")
    plan: Mapped[str] = mapped_column(String(12), nullable=False, default="standard")
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)


class AppUser(TimestampMixin, Base):
    """One identity-provider subject (issuer + subject). Not tied to a tenant."""

    __tablename__ = "app_users"
    __table_args__ = (
        UniqueConstraint("idp_issuer", "idp_subject"),
        CheckConstraint(in_list("status", APP_USER_STATUSES), name="status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    idp_issuer: Mapped[str] = mapped_column(String(300), nullable=False)
    idp_subject: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str | None] = mapped_column(String(160))
    display_name: Mapped[str | None] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="active")
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TenantMembership(TimestampMixin, Base):
    """Server-side source of truth for "user may act in tenant with role" (MT-2)."""

    __tablename__ = "tenant_memberships"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id"),
        CheckConstraint(in_list("status", MEMBERSHIP_STATUSES), name="status"),
        CheckConstraint("(status = 'revoked') = (revoked_at IS NOT NULL)", name="revoked_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("app_users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(ForeignKey("roles.name", ondelete="RESTRICT"), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="active")
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TenantSettings(TimestampMixin, Base):
    """Per-tenant approved configuration; may only narrow platform policy (MT-9)."""

    __tablename__ = "tenant_settings"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    limits: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    retention: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    model_policy: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
