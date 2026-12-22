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
        self._cache: dict[str, tuple[float, list[AgentEntry]]] = {}

    async def _entries(self, key: str) -> list[AgentEntry]:
        cached = self._cache.get(key)
        now = time.monotonic()
        if cached and cached[0] > now:
            return cached[1]
        async with self.db.sessions() as session:
            rows = list(await session.scalars(select(AgentRecord).where(AgentRecord.key == key)))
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
        self._cache[key] = (now + self.ttl_seconds, entries)
        return entries

    def invalidate(self, key: str | None = None) -> None:
        if key is None:
            self._cache.clear()
        else:
            self._cache.pop(key, None)

    async def check(self, agent: str, tenant_id: str, tool: str) -> str | None:
        entries = await self._entries(agent)
        own = [e for e in entries if e.tenant_id == str(tenant_id)]
        platform = [e for e in entries if e.tenant_id is None]
        candidates = own or platform  # a tenant's own record overrides the platform one
        if not candidates:
            return f"agent {agent!r} is not registered"
        entry = candidates[0]
        if entry.status != ACTIVE:
            return f"agent {agent!r} is {entry.status}"
        if entry.expires_at is not None and entry.expires_at <= datetime.now(UTC):
            return f"agent {agent!r} registration has expired"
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
