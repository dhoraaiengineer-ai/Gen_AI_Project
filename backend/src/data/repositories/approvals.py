"""Human-in-the-loop approvals and the draft orders they unlock (ADR-052, capability 15).

* ``create`` is idempotent per (request, proposal) — safe when a resumed graph node re-runs. It
  sets the approver authority: proposals at or above the tenant's escalation value need a
  compliance officer.
* ``decide`` enforces: pending, not expired, approver ≠ requester (segregation of duties), and the
  approver's role meets the required authority.
* ``escalate`` raises a pending approval to compliance; ``cancel`` lets the requester (or an
  administrator) withdraw it; ``expire_due`` sweeps overdue approvals in every tenant.
* Every action, including refused attempts, is appended to ``approval_events``.
* Draft orders are written **only** when an approval is granted; nothing is ever executed.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select, text

from src.core.errors import Conflict, Forbidden, NotFound
from src.core.tenancy import require_tenant
from src.db.models import Approval, ApprovalEvent, Instrument, Order, Portfolio, TenantSettings
from src.db.session import Database

# Which roles may decide an approval that requires the given authority.
AUTHORITY: dict[str, frozenset[str]] = {
    "portfolio_manager": frozenset({"portfolio_manager", "compliance_officer"}),
    "compliance_officer": frozenset({"compliance_officer"}),
}
DEFAULT_ESCALATION_VALUE = 1_000_000.0


def _uuid(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(value) if value else None
    except ValueError:
        return None


def approval_view(a: Approval, portfolio_code: str | None = None) -> dict[str, Any]:
    return {
        "approvalId": str(a.id),
        "threadId": a.thread_id,
        "requestId": a.request_id,
        "portfolio": portfolio_code,
        "status": a.status,
        "reasons": a.reasons,
        "proposal": a.proposal,
        "totalValue": float(a.total_value),
        "requestedBy": str(a.requested_by) if a.requested_by else None,
        "decidedBy": str(a.decided_by) if a.decided_by else None,
        "decidedAt": a.decided_at,
        "decisionNote": a.decision_note,
        "expiresAt": a.expires_at,
        "createdAt": a.created_at,
        "requiredRole": a.required_role,
        "escalatedAt": a.escalated_at,
    }


def _event(approval: Approval, action: str, actor: str | None, role: str | None,
           note: str | None = None) -> ApprovalEvent:  # fmt: skip
    return ApprovalEvent(
        tenant_id=approval.tenant_id, approval_id=approval.id, action=action,
        actor=_uuid(actor), actor_role=(role or None) and role[:30],
        note=(note or None) and note[:500],
    )  # fmt: skip


class ApprovalRepository:
    def __init__(self, db: Database, ttl_hours: int = 24) -> None:
        self.db, self.ttl_hours = db, ttl_hours

    async def create(
        self,
        *,
        request_id: str,
        thread_id: str,
        portfolio_code: str | None,
        proposal: dict[str, Any],
        reasons: list[str],
        requested_by: str | None,
    ) -> dict[str, Any]:
        key = hashlib.sha256(
            f"{request_id}:{json.dumps(proposal, sort_keys=True, default=str)}".encode()
        ).hexdigest()
        async with self.db.session() as session:
            existing = await session.scalar(select(Approval).where(Approval.idempotency_key == key))
            pid = (
                await session.scalar(select(Portfolio.id).where(Portfolio.code == portfolio_code))
                if portfolio_code
                else None
            )
            if existing is not None:
                return approval_view(existing, portfolio_code)
            orders = proposal.get("orders", [])
            total = round(sum(float(o["value"]) for o in orders), 2)
            settings = await session.get(TenantSettings, require_tenant())
            limit = (settings.limits or {}).get("approval_escalation_value") if settings else None
            escalation = (
                float(limit) if isinstance(limit, int | float) else DEFAULT_ESCALATION_VALUE
            )
            approval = Approval(
                idempotency_key=key,
                thread_id=thread_id,
                request_id=request_id,
                portfolio_id=pid,
                status="pending",
                reasons=reasons,
                proposal=proposal,
                total_value=Decimal(str(total)),
                requested_by=_uuid(requested_by),
                expires_at=datetime.now(UTC) + timedelta(hours=self.ttl_hours),
                required_role="compliance_officer" if total >= escalation else "portfolio_manager",
            )
            session.add(approval)
            await session.flush()
            session.add(_event(approval, "requested", requested_by, None))
            await session.refresh(approval)
            return approval_view(approval, portfolio_code)

    async def get(self, approval_id: str) -> dict[str, Any]:
        async with self.db.sessions() as session:
            row = (
                await session.execute(
                    select(Approval, Portfolio.code.label("code"))
                    .outerjoin(Portfolio, Portfolio.id == Approval.portfolio_id)
                    .where(Approval.id == _uuid(approval_id))
                )
            ).first()
        if row is None:
            raise NotFound("approval not found")
        return approval_view(row[0], row.code)

    async def list(self, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        stmt = (
            select(Approval, Portfolio.code.label("code"))
            .outerjoin(Portfolio, Portfolio.id == Approval.portfolio_id)
            .order_by(Approval.created_at.desc())
            .limit(limit)
        )
        if status:
            stmt = stmt.where(Approval.status == status)
        async with self.db.sessions() as session:
            return [approval_view(r[0], r.code) for r in (await session.execute(stmt)).all()]

    async def _locked(self, session: Any, approval_id: str) -> Approval:
        approval: Approval | None = await session.scalar(
            select(Approval).where(Approval.id == _uuid(approval_id)).with_for_update()
        )
        if approval is None:
            raise NotFound("approval not found")
        return approval

    async def refused(
        self, approval_id: str, *, actor: str | None, role: str | None, reason: str
    ) -> None:
        """Record a refused attempt (own proposal, insufficient authority, closed approval)."""
        async with self.db.session() as session:
            approval = await session.get(Approval, _uuid(approval_id))
            if approval is not None:
                session.add(_event(approval, "refused", actor, role, reason))

    async def events(self, approval_id: str) -> tuple[dict[str, Any], ...]:
        stmt = (
            select(ApprovalEvent)
            .where(ApprovalEvent.approval_id == _uuid(approval_id))
            .order_by(ApprovalEvent.id)
        )
        async with self.db.sessions() as session:
            return tuple(
                {"action": e.action, "actor": str(e.actor) if e.actor else None,
                 "actorRole": e.actor_role, "note": e.note, "at": e.created_at}
                for e in await session.scalars(stmt)
            )  # fmt: skip

    async def escalate(
        self, approval_id: str, *, by: str | None, role: str | None, note: str | None
    ) -> dict[str, Any]:
        async with self.db.session() as session:
            approval = await self._locked(session, approval_id)
            if approval.status != "pending":
                raise Conflict(f"approval already {approval.status}")
            if approval.required_role == "compliance_officer":
                raise Conflict("approval already requires a compliance officer")
            approval.required_role = "compliance_officer"
            approval.escalated_at, approval.escalated_by = datetime.now(UTC), _uuid(by)
            session.add(_event(approval, "escalated", by, role, note))
            return approval_view(approval)

    async def cancel(
        self, approval_id: str, *, by: str | None, role: str | None, note: str | None,
        is_admin: bool = False,
    ) -> dict[str, Any]:  # fmt: skip
        """The requester (or an administrator) withdraws a pending approval."""
        async with self.db.session() as session:
            approval = await self._locked(session, approval_id)
            if approval.status != "pending":
                raise Conflict(f"approval already {approval.status}")
            if not is_admin and (approval.requested_by is None
                                 or approval.requested_by != _uuid(by)):  # fmt: skip
                raise Forbidden("only the requester or an administrator can cancel an approval")
            approval.status = "cancelled"
            approval.decided_by, approval.decided_at = _uuid(by), datetime.now(UTC)
            approval.decision_note = (note or "")[:2000] or None
            session.add(_event(approval, "cancelled", by, role, note))
            return approval_view(approval)

    async def expire_due(self) -> tuple[tuple[str, str, str], ...]:
        """Expire overdue approvals in every tenant: (approval, tenant, thread) each."""
        async with self.db.sessions() as session:
            rows = (
                await session.execute(text("SELECT * FROM public.expire_due_approvals()"))
            ).all()
            await session.commit()
        return tuple((str(a), str(t), str(th)) for a, t, th in rows)

    async def decide(
        self,
        approval_id: str,
        *,
        approve: bool,
        decided_by: str | None,
        note: str | None,
        role: str | None = None,
    ) -> dict[str, Any]:
        async with self.db.session() as session:
            approval = await self._locked(session, approval_id)
            if approval.status != "pending":
                raise Conflict(f"approval already {approval.status}")
            now = datetime.now(UTC)
            if approval.expires_at <= now:
                approval.status = "expired"  # committed below, then reported as a conflict
                expired = True
            else:
                expired = False
            if (
                not expired
                and decided_by
                and approval.requested_by
                and _uuid(decided_by) == approval.requested_by
            ):
                raise Forbidden("the requester cannot approve their own proposal")
            if not expired and role is not None and role not in AUTHORITY[approval.required_role]:
                raise Forbidden(
                    f"this approval requires a {approval.required_role.replace('_', ' ')}"
                )
            created: list[dict[str, Any]] = []
            if not expired:
                approval.status = "approved" if approve else "rejected"
                approval.decided_by = _uuid(decided_by)
                approval.decided_at = now
                approval.decision_note = (note or "")[:2000] or None
                session.add(_event(approval, approval.status, decided_by, role, note))
            if not expired and approve and approval.portfolio_id is not None:
                orders = approval.proposal.get("orders", [])
                ids = dict(
                    (
                        await session.execute(
                            select(Instrument.ticker, Instrument.id).where(
                                Instrument.ticker.in_([o["ticker"] for o in orders])
                            )
                        )
                    ).all()
                )
                for o in orders:
                    if o["ticker"] not in ids or float(o["quantity"]) <= 0:
                        continue
                    order = Order(
                        portfolio_id=approval.portfolio_id,
                        instrument_id=ids[o["ticker"]],
                        approval_id=approval.id,
                        side=str(o["side"]).upper(),
                        quantity=Decimal(str(o["quantity"])),
                        est_price=Decimal(str(round(float(o["price"]), 4))),
                        est_value=Decimal(str(round(float(o["value"]), 2))),
                        status="draft",
                        rationale="Approved rebalance proposal (draft; not executed).",
                        request_id=approval.request_id,
                        created_by=_uuid(decided_by),
                    )
                    session.add(order)
                    created.append(
                        {k: o[k] for k in ("ticker", "side", "quantity", "price", "value")}
                    )
            view = approval_view(approval)
        if expired:
            raise Conflict("approval expired; ask the agents for a fresh proposal")
        return view | {"draftOrders": created}
