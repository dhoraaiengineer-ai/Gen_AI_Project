"""Audit integrity, AI risk register and incidents (ADR-053, capabilities 14, 16, 19).

Platform risks and incidents (no tenant) are visible to every tenant and changed only by
operators (``scripts.incident`` on the admin connection). Tenant risks and incidents are created
and updated in the tenant's own scope (RLS). Incident actions are append-only.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import or_, select, text

from src.core.errors import Conflict, NotFound, ValidationFailed
from src.core.tenancy import current_tenant
from src.db.models import AiRisk, Incident, IncidentAction
from src.db.session import Database

INCIDENT_FLOW = {
    "open": ("contained", "resolved"),
    "contained": ("resolved",),
    "resolved": ("closed",),
    "closed": (),
}


def _risk_view(r: AiRisk) -> dict[str, Any]:
    return {
        "id": str(r.id), "key": r.key, "scope": "platform" if r.tenant_id is None else "tenant",
        "title": r.title, "description": r.description, "affectedSystem": r.affected_system,
        "owner": r.owner, "likelihood": r.likelihood, "impact": r.impact, "score": r.score,
        "treatment": r.treatment, "status": r.status, "controls": r.controls,
        "reviewDate": r.review_date, "reviewOverdue": r.review_date < date.today()
        and r.status != "closed", "updatedAt": r.updated_at,
    }  # fmt: skip


def _incident_view(i: Incident, actions: list[IncidentAction] | None = None) -> dict[str, Any]:
    view: dict[str, Any] = {
        "id": str(i.id), "scope": "platform" if i.tenant_id is None else "tenant",
        "severity": i.severity, "title": i.title, "summary": i.summary, "status": i.status,
        "openedBy": i.opened_by, "openedAt": i.opened_at, "containedAt": i.contained_at,
        "resolvedAt": i.resolved_at, "closedAt": i.closed_at, "review": i.review,
        "riskId": str(i.risk_id) if i.risk_id else None,
    }  # fmt: skip
    if actions is not None:
        view["actions"] = [
            {"action": a.action, "target": a.target, "actor": a.actor, "note": a.note,
             "at": a.created_at}
            for a in actions
        ]  # fmt: skip
    return view


class OversightRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------------ audit integrity
    async def verify_audit_chain(self) -> dict[str, Any]:
        """Recompute the current tenant's audit hash chain in the database."""
        async with self.db.session() as session:
            checked, bad = (
                await session.execute(text("SELECT * FROM public.verify_audit_chain()"))
            ).one()
        return {"rowsChecked": int(checked), "intact": bad is None, "firstBadId": bad}

    # ------------------------------------------------------------------ risks
    async def risks(self) -> list[dict[str, Any]]:
        stmt = select(AiRisk).order_by(AiRisk.likelihood * AiRisk.impact * -1, AiRisk.key)
        async with self.db.session() as session:
            return [_risk_view(r) for r in await session.scalars(stmt)]

    async def save_risk(self, fields: dict[str, Any], *, tenant: str | None) -> dict[str, Any]:
        """Create or update (by key) a risk in ``tenant`` (None: platform, operators only)."""
        tid = uuid.UUID(str(tenant)) if tenant else None
        async with self.db.session() as session:
            risk = await session.scalar(
                select(AiRisk).where(
                    AiRisk.key == fields["key"],
                    AiRisk.tenant_id.is_(None) if tid is None else AiRisk.tenant_id == tid,
                )
            )
            if risk is None:
                risk = AiRisk(tenant_id=tid, **fields)
                session.add(risk)
            else:
                for name, value in fields.items():
                    setattr(risk, name, value)
                risk.updated_at = datetime.now(UTC)
            await session.flush()
            await session.refresh(risk)
            return _risk_view(risk)

    # ------------------------------------------------------------------ incidents
    async def incidents(self, *, status: str | None = None) -> list[dict[str, Any]]:
        stmt = select(Incident).order_by(Incident.opened_at.desc()).limit(100)
        if status:
            stmt = stmt.where(Incident.status == status)
        async with self.db.session() as session:
            return [_incident_view(i) for i in await session.scalars(stmt)]

    async def incident(self, incident_id: str) -> dict[str, Any]:
        async with self.db.session() as session:
            row = await session.get(Incident, uuid.UUID(incident_id))
            if row is None:
                raise NotFound("incident not found")
            actions = list(
                await session.scalars(
                    select(IncidentAction)
                    .where(IncidentAction.incident_id == row.id)
                    .order_by(IncidentAction.id)
                )
            )
            return _incident_view(row, actions)

    async def open_incident(
        self, *, severity: str, title: str, summary: str, opened_by: str,
        tenant: str | None, risk_id: str | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        tid = uuid.UUID(str(tenant)) if tenant else None
        async with self.db.session() as session:
            row = Incident(
                tenant_id=tid, severity=severity, title=title[:160], summary=summary[:2000],
                opened_by=opened_by[:160], risk_id=uuid.UUID(risk_id) if risk_id else None,
            )  # fmt: skip
            session.add(row)
            await session.flush()
            session.add(IncidentAction(incident_id=row.id, tenant_id=tid, action="opened",
                                       actor=opened_by[:160], note=severity))  # fmt: skip
            await session.flush()
            await session.refresh(row)
            return _incident_view(row)

    async def record_action(
        self, incident_id: str, *, action: str, target: str | None, actor: str, note: str | None
    ) -> None:
        async with self.db.session() as session:
            row = await session.get(Incident, uuid.UUID(incident_id))
            if row is None:
                raise NotFound("incident not found")
            if row.status == "closed":
                raise Conflict("the incident is closed")
            session.add(IncidentAction(
                incident_id=row.id, tenant_id=row.tenant_id, action=action[:40],
                target=(target or None) and target[:200], actor=actor[:160],
                note=(note or None) and note[:1000],
            ))  # fmt: skip

    async def transition(
        self, incident_id: str, status: str, *, actor: str, review: str | None = None
    ) -> dict[str, Any]:
        async with self.db.session() as session:
            row = await session.scalar(
                select(Incident).where(Incident.id == uuid.UUID(incident_id)).with_for_update()
            )
            if row is None:
                raise NotFound("incident not found")
            if status not in INCIDENT_FLOW[row.status]:
                raise Conflict(f"an incident cannot go from {row.status} to {status}")
            if status == "closed" and not (review or row.review):
                raise ValidationFailed("closing an incident needs its post-incident review")
            now = datetime.now(UTC)
            row.status, row.updated_at = status, now
            setattr(row, f"{status}_at", now)
            if review:
                row.review = review[:4000]
            session.add(IncidentAction(incident_id=row.id, tenant_id=row.tenant_id,
                                       action=status, actor=actor[:160]))  # fmt: skip
            await session.flush()
            await session.refresh(row)
            return _incident_view(row)

    async def open_count(self) -> int:
        """Open/contained incidents visible to the current scope (platform + own tenant)."""
        tid = current_tenant()
        stmt = select(Incident.id).where(Incident.status.in_(("open", "contained")))
        if tid is not None:
            stmt = stmt.where(or_(Incident.tenant_id.is_(None), Incident.tenant_id == tid))
        async with self.db.session() as session:
            return len(list(await session.scalars(stmt)))
