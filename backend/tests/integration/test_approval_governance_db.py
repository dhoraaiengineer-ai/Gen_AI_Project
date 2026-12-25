"""Approval governance on a real database, as the application role (ADR-052, capability 15)."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator

import psycopg
import pytest

from src.core.errors import Conflict, Forbidden
from src.core.tenancy import DEMO_TENANT_ID, SECOND_TENANT_ID, tenant_scope
from src.data.repositories.approvals import ApprovalRepository
from src.db.session import Database

APP_URL = os.environ.get("TEST_APP_DATABASE_URL")
ADMIN_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not (APP_URL and ADMIN_URL), reason="test databases not set")

NW, CT = str(DEMO_TENANT_ID), str(SECOND_TENANT_ID)


@pytest.fixture
async def repo() -> AsyncIterator[ApprovalRepository]:
    assert APP_URL
    db = Database.from_url(APP_URL)
    try:
        yield ApprovalRepository(db)
    finally:
        await db.dispose()


def _user() -> str:
    return str(uuid.uuid4())


async def _create(repo: ApprovalRepository, value: float, requester: str) -> dict[str, object]:
    proposal = {"orders": [{"ticker": "NVTK", "side": "BUY", "quantity": 1, "price": value,
                            "value": value}], "question": f"q {uuid.uuid4().hex}"}  # fmt: skip
    return await repo.create(
        request_id=f"req_{uuid.uuid4().hex[:10]}",
        thread_id=f"run_{uuid.uuid4().hex}",
        portfolio_code=None,
        proposal=proposal,
        reasons=["test"],
        requested_by=requester,
    )


async def test_large_proposals_need_a_compliance_officer(repo: ApprovalRepository) -> None:
    requester = _user()
    with tenant_scope(NW):  # Northwind escalates at 1,000,000
        small = await _create(repo, 300_000, requester)
        large = await _create(repo, 1_500_000, requester)
        assert small["requiredRole"] == "portfolio_manager"
        assert large["requiredRole"] == "compliance_officer"
        with pytest.raises(Forbidden, match="compliance officer"):
            await repo.decide(str(large["approvalId"]), approve=True, decided_by=_user(),
                              note=None, role="portfolio_manager")  # fmt: skip
        decided = await repo.decide(str(large["approvalId"]), approve=False, decided_by=_user(),
                                    note="too big", role="compliance_officer")  # fmt: skip
        assert decided["status"] == "rejected"


async def test_escalation_then_only_compliance_decides(repo: ApprovalRepository) -> None:
    with tenant_scope(NW):
        approval = await _create(repo, 300_000, _user())
        aid = str(approval["approvalId"])
        pm = _user()
        escalated = await repo.escalate(aid, by=pm, role="portfolio_manager", note="unusual size")
        assert escalated["requiredRole"] == "compliance_officer"
        with pytest.raises(Conflict):
            await repo.escalate(aid, by=pm, role="portfolio_manager", note=None)
        with pytest.raises(Forbidden):
            await repo.decide(aid, approve=True, decided_by=pm, note=None, role="portfolio_manager")
        await repo.refused(aid, actor=pm, role="portfolio_manager", reason="needs compliance")
        history = [e["action"] for e in await repo.events(aid)]
    assert history == ["requested", "escalated", "refused"]


async def test_only_the_requester_or_an_admin_cancels(repo: ApprovalRepository) -> None:
    requester = _user()
    with tenant_scope(NW):
        approval = await _create(repo, 100_000, requester)
        aid = str(approval["approvalId"])
        with pytest.raises(Forbidden):
            await repo.cancel(aid, by=_user(), role="analyst", note=None)
        cancelled = await repo.cancel(aid, by=requester, role="portfolio_manager", note="stale")
        assert cancelled["status"] == "cancelled"
        with pytest.raises(Conflict):
            await repo.decide(aid, approve=True, decided_by=_user(), note=None,
                              role="compliance_officer")  # fmt: skip
        other = await _create(repo, 100_000, _user())
        admin = await repo.cancel(str(other["approvalId"]), by=_user(), role="admin", note=None,
                                  is_admin=True)  # fmt: skip
        assert admin["status"] == "cancelled"


async def test_expiry_sweep_covers_every_tenant(repo: ApprovalRepository) -> None:
    assert ADMIN_URL
    with tenant_scope(NW):
        nw = await _create(repo, 100_000, _user())
    with tenant_scope(CT):
        ct = await _create(repo, 100_000, _user())
    ids = (str(nw["approvalId"]), str(ct["approvalId"]))
    with psycopg.connect(ADMIN_URL.replace("+psycopg", ""), autocommit=True) as admin:
        admin.execute("UPDATE approvals SET expires_at = now() - interval '1 minute' "
                      "WHERE id = ANY(%s::uuid[])", (list(ids),))  # fmt: skip
    swept = {a: (t, th) for a, t, th in await repo.expire_due()}
    assert swept[ids[0]][0] == NW and swept[ids[1]][0] == CT
    with tenant_scope(NW):
        assert (await repo.get(ids[0]))["status"] == "expired"
        assert [e["action"] for e in await repo.events(ids[0])][-1] == "expired"
        assert await repo.events(ids[1]) == ()  # another tenant's history is invisible


@pytest.mark.parametrize(
    "sql", ["UPDATE approval_events SET note = 'x'", "DELETE FROM approval_events"]
)
def test_approval_history_is_append_only(sql: str) -> None:
    assert APP_URL
    with (
        pytest.raises(psycopg.errors.InsufficientPrivilege),
        psycopg.connect(APP_URL.replace("+psycopg", "")) as conn,
        conn.transaction(),
    ):
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (NW,))
        conn.execute(sql)
