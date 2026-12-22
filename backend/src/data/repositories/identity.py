"""Identities, tenant memberships and tenant settings (ADR-041, CLAUDE.md MT-2).

These queries run while the active tenant is being *established*, so they are not tenant-scoped
by the ORM hook. Every method filters explicitly by the subject and, where relevant, the tenant:
there is no method that lists another user's memberships or a tenant's members.

``active_membership`` is the single trust check Phase 4 calls on every request: it answers only
when the user, the membership and the tenant are all active. Anything else (unknown, disabled,
suspended, revoked, offboarding) returns ``None`` — callers must deny.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.core.tenancy import identity_scope, tenant_scope, user_scope
from src.db.models import AppUser, Tenant, TenantMembership, TenantSettings
from src.db.session import Database

ACTIVE = "active"


@dataclass(frozen=True)
class Identity:
    user_id: str
    issuer: str
    subject: str
    email: str | None
    status: str


@dataclass(frozen=True)
class Membership:
    membership_id: str
    tenant_id: str
    tenant_slug: str
    tenant_name: str
    user_id: str
    role: str
    status: str  # membership status
    tenant_status: str

    @property
    def usable(self) -> bool:
        return self.status == ACTIVE and self.tenant_status == ACTIVE


@dataclass(frozen=True)
class TenantPolicy:
    """Tenant-approved settings. Empty mappings mean "platform defaults apply"."""

    tenant_id: str
    limits: dict[str, Any]
    retention: dict[str, Any]
    model_policy: dict[str, Any]


def _uuid(value: str | uuid.UUID) -> uuid.UUID | None:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except ValueError:
        return None


class IdentityRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def find_identity(self, issuer: str, subject: str) -> Identity | None:
        stmt = select(AppUser).where(AppUser.idp_issuer == issuer, AppUser.idp_subject == subject)
        # RLS (ADR-044): the application role sees only the identity being resolved.
        with identity_scope(issuer, subject):
            async with self.db.sessions() as session:
                row = await session.scalar(stmt)
        if row is None:
            return None
        return Identity(str(row.id), row.idp_issuer, row.idp_subject, row.email, row.status)

    async def memberships(self, user_id: str) -> list[Membership]:
        """The caller's own memberships (for an explicit tenant choice). Usable ones first."""
        uid = _uuid(user_id)
        if uid is None:
            return []
        stmt = (
            select(TenantMembership, Tenant)
            .join(Tenant, Tenant.id == TenantMembership.tenant_id)
            .join(AppUser, AppUser.id == TenantMembership.user_id)
            .where(TenantMembership.user_id == uid, AppUser.status == ACTIVE)
            .order_by(Tenant.slug)
        )
        with user_scope(uid):  # RLS: own memberships and the tenants they belong to only
            async with self.db.sessions() as session:
                rows = (await session.execute(stmt)).all()
        found = [_membership(m, t) for m, t in rows]
        return sorted(found, key=lambda m: not m.usable)

    async def active_membership(self, user_id: str, tenant_id: str) -> Membership | None:
        """The membership only if user, membership and tenant are all active; else None."""
        uid, tid = _uuid(user_id), _uuid(tenant_id)
        if uid is None or tid is None:
            return None
        stmt = (
            select(TenantMembership, Tenant)
            .join(Tenant, Tenant.id == TenantMembership.tenant_id)
            .join(AppUser, AppUser.id == TenantMembership.user_id)
            .where(
                TenantMembership.user_id == uid,
                TenantMembership.tenant_id == tid,
                TenantMembership.status == ACTIVE,
                Tenant.status == ACTIVE,
                AppUser.status == ACTIVE,
            )
        )
        with user_scope(uid):
            async with self.db.sessions() as session:
                row = (await session.execute(stmt)).first()
        return _membership(row[0], row[1]) if row else None

    # ------------------------------------------------------------------ provisioning (bootstrap)
    async def ensure_identity(
        self, issuer: str, subject: str, *, email: str | None, display_name: str | None
    ) -> str:
        """Create or refresh one identity; returns its app user id. Operator/bootstrap use only."""
        stmt = (
            pg_insert(AppUser)
            .values(idp_issuer=issuer, idp_subject=subject, email=email, display_name=display_name)
            .on_conflict_do_update(
                index_elements=[AppUser.idp_issuer, AppUser.idp_subject],
                set_={"email": email, "display_name": display_name, "updated_at": func.now()},
            )
            .returning(AppUser.id)
        )
        async with self.db.session() as session:
            user_id = (await session.execute(stmt)).scalar_one()
        return str(user_id)

    async def ensure_membership(self, user_id: str, tenant_id: str, role: str) -> None:
        """Grant (or re-activate) ``role`` in a tenant. Operator/bootstrap use only."""
        stmt = (
            pg_insert(TenantMembership)
            .values(user_id=uuid.UUID(user_id), tenant_id=uuid.UUID(tenant_id), role=role)
            .on_conflict_do_update(
                index_elements=[TenantMembership.tenant_id, TenantMembership.user_id],
                set_={"role": role, "status": ACTIVE, "revoked_at": None, "updated_at": func.now()},
            )
        )
        async with self.db.session() as session:
            await session.execute(stmt)

    async def tenant_policy(self, tenant_id: str) -> TenantPolicy:
        """Settings for one tenant; a missing row means platform defaults (never an error)."""
        tid = _uuid(tenant_id)
        row = None
        if tid is not None:
            with tenant_scope(tid):  # RLS: tenant_settings is tenant-isolated
                async with self.db.sessions() as session:
                    row = await session.get(TenantSettings, tid)
        if row is None:
            return TenantPolicy(str(tenant_id), {}, {}, {})
        return TenantPolicy(
            str(row.tenant_id), dict(row.limits), dict(row.retention), dict(row.model_policy)
        )


def _membership(m: TenantMembership, t: Tenant) -> Membership:
    return Membership(
        membership_id=str(m.id),
        tenant_id=str(t.id),
        tenant_slug=t.slug,
        tenant_name=t.name,
        user_id=str(m.user_id),
        role=m.role,
        status=m.status,
        tenant_status=t.status,
    )
