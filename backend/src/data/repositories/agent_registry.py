"""Agent registry reads and the kill switch (ADR-042, CLAUDE.md capability 3 and 19, MT-7).

``DbAgentDirectory.check`` answers "may agent A call tool T for tenant X right now?". A
tenant-specific record overrides the platform record for that tenant only; another tenant's
record is never visible. Records are cached for ``ttl_seconds`` so a suspension takes effect
within that window on every API and MCP process. Read failures propagate: the tool registry
treats them as a denial (fail closed).
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select, update

from src.core.tenancy import tenant_scope
from src.db.models import AgentRecord
from src.db.session import Database

ACTIVE = "active"
STATUSES = ("active", "suspended", "revoked")


@dataclass(frozen=True)
class AgentEntry:
    key: str
    tenant_id: str | None
    status: str
    allowed_tools: frozenset[str]
    expires_at: datetime | None
    risk_level: str


class DbAgentDirectory:
    def __init__(self, db: Database, *, ttl_seconds: float = 10.0) -> None:
        self.db = db
        self.ttl_seconds = ttl_seconds
        # Keyed by (agent, tenant): under RLS a tenant's own override is visible only in that
        # tenant's scope, so one tenant's cached view must never answer for another.
        self._cache: dict[tuple[str, str], tuple[float, list[AgentEntry]]] = {}

    async def _entries(self, key: str, tenant_id: str) -> list[AgentEntry]:
        cache_key = (key, str(tenant_id))
        cached = self._cache.get(cache_key)
        now = time.monotonic()
        if cached and cached[0] > now:
            return cached[1]
        with tenant_scope(tenant_id):  # this tenant's override + platform records only
            async with self.db.sessions() as session:
                rows = list(
                    await session.scalars(select(AgentRecord).where(AgentRecord.key == key))
                )
        entries = [
            AgentEntry(
                key=r.key,
                tenant_id=str(r.tenant_id) if r.tenant_id else None,
                status=r.status,
                allowed_tools=frozenset(r.allowed_tools or ()),
                expires_at=r.expires_at,
                risk_level=r.risk_level,
            )
            for r in rows
        ]
        self._cache[cache_key] = (now + self.ttl_seconds, entries)
        return entries

    def invalidate(self, key: str | None = None) -> None:
        if key is None:
            self._cache.clear()
        else:
            for cached in [k for k in self._cache if k[0] == key]:
                self._cache.pop(cached, None)

    async def availability(self, agent: str, tenant_id: str) -> str | None:
        """None when the agent may run for this tenant; otherwise why not (kill switch)."""
        _, reason = await self._effective(agent, str(tenant_id))
        return reason

    async def _effective(self, agent: str, tenant_id: str) -> tuple[AgentEntry | None, str | None]:
        entries = await self._entries(agent, tenant_id)
        own = [e for e in entries if e.tenant_id == tenant_id]
        platform = [e for e in entries if e.tenant_id is None]
        candidates = own or platform  # a tenant's own record overrides the platform one
        if not candidates:
            return None, f"agent {agent!r} is not registered"
        entry = candidates[0]
        if entry.status != ACTIVE:
            return entry, f"agent {agent!r} is {entry.status}"
        if entry.expires_at is not None and entry.expires_at <= datetime.now(UTC):
            return entry, f"agent {agent!r} registration has expired"
        return entry, None

    async def check(self, agent: str, tenant_id: str, tool: str) -> str | None:
        entry, reason = await self._effective(agent, str(tenant_id))
        if reason is not None or entry is None:
            return reason
        if tool not in entry.allowed_tools:
            return f"agent {agent!r} is not granted {tool!r} in the registry"
        return None


class AgentRegistryRepository:
    """Operator reads and status changes (kill switch). Platform records only by design here;
    tenant-scoped agent administration arrives with the governance console."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def list_visible(self, tenant_id: str) -> list[dict[str, Any]]:
        tid = uuid.UUID(str(tenant_id))
        stmt = (
            select(AgentRecord)
            .where(or_(AgentRecord.tenant_id.is_(None), AgentRecord.tenant_id == tid))
            .order_by(AgentRecord.key)
        )
        with tenant_scope(tid):  # platform records + this tenant's own (RLS)
            async with self.db.sessions() as session:
                rows = list(await session.scalars(stmt))
        return [
            {
                "key": r.key,
                "scope": r.scope,
                "displayName": r.display_name,
                "purpose": r.purpose,
                "owner": r.owner,
                "status": r.status,
                "riskLevel": r.risk_level,
                "allowedTools": sorted(r.allowed_tools or ()),
                "version": r.version,
                "expiresAt": r.expires_at,
            }
            for r in rows
        ]

    async def set_platform_status(self, key: str, status: str, reason: str) -> bool:
        if status not in STATUSES:
            raise ValueError(f"status must be one of {STATUSES}")
        if not reason.strip():
            raise ValueError("a reason is required for an agent status change")
        stmt = (
            update(AgentRecord)
            .where(AgentRecord.key == key, AgentRecord.tenant_id.is_(None))
            .values(status=status, status_reason=reason[:300], status_changed_at=datetime.now(UTC))
        )
        async with self.db.session() as session:
            result = await session.execute(stmt)
        return bool(getattr(result, "rowcount", 0))
