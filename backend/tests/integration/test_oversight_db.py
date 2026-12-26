"""Audit integrity, risk register and incidents on a real database (ADR-053)."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import date

import psycopg
import pytest

from src.core.errors import Conflict, ValidationFailed
from src.core.tenancy import DEMO_TENANT_ID, SECOND_TENANT_ID, tenant_scope
from src.data.repositories.audit import AuditRepository
from src.data.repositories.oversight import OversightRepository
from src.db.session import Database
from src.security.audit import AuditEvent

APP_URL = os.environ.get("TEST_APP_DATABASE_URL")
ADMIN_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not (APP_URL and ADMIN_URL), reason="test databases not set")

NW, CT = str(DEMO_TENANT_ID), str(SECOND_TENANT_ID)


@pytest.fixture
async def db() -> AsyncIterator[Database]:
    assert APP_URL
    database = Database.from_url(APP_URL)
    try:
        yield database
    finally:
        await database.dispose()


def _admin() -> psycopg.Connection[tuple[object, ...]]:
    assert ADMIN_URL
    return psycopg.connect(ADMIN_URL.replace("+psycopg", ""), autocommit=True)


# ---------------------------------------------------------------- audit chain
async def test_audit_chain_detects_tampering_even_by_an_administrator(db: Database) -> None:
    marker = f"chain-{uuid.uuid4().hex[:8]}"
    with tenant_scope(NW):
        audit = AuditRepository(db)
        for i in range(3):
            event = AuditEvent(action="test.chain", decision="allow", reason=f"{marker}-{i}")
            await audit.add(event)
        assert (await OversightRepository(db).verify_audit_chain())["intact"] is True
    with _admin() as admin:
        row_id, reason = admin.execute(
            "SELECT id, reason FROM audit_logs WHERE reason = %s", (f"{marker}-1",)
        ).fetchone()  # type: ignore[misc]
        admin.execute("ALTER TABLE audit_logs DISABLE TRIGGER audit_logs_no_update_delete")
        try:
            tamper = "UPDATE audit_logs SET reason = 'nothing happened' WHERE id = %s"
            admin.execute(tamper, (row_id,))
            with tenant_scope(NW):
                result = await OversightRepository(db).verify_audit_chain()
            assert result["intact"] is False and result["firstBadId"] == row_id
            admin.execute("UPDATE audit_logs SET reason = %s WHERE id = %s", (reason, row_id))
        finally:
            admin.execute("ALTER TABLE audit_logs ENABLE TRIGGER audit_logs_no_update_delete")
    with tenant_scope(NW):
        assert (await OversightRepository(db).verify_audit_chain())["intact"] is True


async def test_each_tenant_has_its_own_chain(db: Database) -> None:
    with tenant_scope(CT):
        await AuditRepository(db).add(AuditEvent(action="test.chain", decision="allow"))
        result = await OversightRepository(db).verify_audit_chain()
    assert result["intact"] is True and result["rowsChecked"] >= 1


# ---------------------------------------------------------------- risk register
async def test_platform_risks_are_shared_tenant_risks_are_not(db: Database) -> None:
    key = f"T-{uuid.uuid4().hex[:6].upper()}"
    fields = {"key": key, "title": "Tenant risk", "description": "test", "owner": "risk-team",
              "affected_system": "reports", "likelihood": 2, "impact": 3, "treatment": "mitigate",
              "status": "open", "controls": None, "review_date": date(2027, 1, 31)}  # fmt: skip
    with tenant_scope(NW):
        saved = await OversightRepository(db).save_risk(fields, tenant=NW)
        assert saved["score"] == 6 and saved["scope"] == "tenant"
        nw_keys = {r["key"] for r in await OversightRepository(db).risks()}
    with tenant_scope(CT):
        ct_keys = {r["key"] for r in await OversightRepository(db).risks()}
    assert {"AIR-MALWARE", "AIR-METEORJSON"} <= nw_keys & ct_keys  # platform risks: everyone
    assert key in nw_keys and key not in ct_keys


def test_the_application_cannot_edit_platform_risks() -> None:
    assert APP_URL
    with psycopg.connect(APP_URL.replace("+psycopg", "")) as conn, conn.transaction():
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (NW,))
        changed = conn.execute("UPDATE ai_risks SET status = 'closed' WHERE tenant_id IS NULL")
        assert changed.rowcount == 0  # invisible to UPDATE under RLS


# ---------------------------------------------------------------- incidents
async def test_incident_lifecycle_and_review(db: Database) -> None:
    with tenant_scope(NW):
        repo = OversightRepository(db)
        incident = await repo.open_incident(severity="sev3", title="Wrong citations",
                                            summary="Answers cite the wrong policy",
                                            opened_by="user:test", tenant=NW)  # fmt: skip
        iid = incident["id"]
        await repo.record_action(iid, action="model.suspend", target="euri:gpt-4.1-mini",
                                 actor="user:test", note="drill")  # fmt: skip
        await repo.transition(iid, "contained", actor="user:test")
        with pytest.raises(Conflict):
            await repo.transition(iid, "contained", actor="user:test")
        await repo.transition(iid, "resolved", actor="user:test")
        with pytest.raises(ValidationFailed):
            await repo.transition(iid, "closed", actor="user:test")
        closed = await repo.transition(iid, "closed", actor="user:test", review="root cause: x")
        assert closed["status"] == "closed"
        actions = [a["action"] for a in (await repo.incident(iid))["actions"]]
        assert actions == ["opened", "model.suspend", "contained", "resolved", "closed"]
        with pytest.raises(Conflict):
            await repo.record_action(iid, action="note", target=None, actor="x", note="late")
    with tenant_scope(CT):
        assert iid not in {i["id"] for i in await OversightRepository(db).incidents()}


@pytest.mark.parametrize("sql", ["UPDATE incident_actions SET note = 'x'",
                                 "DELETE FROM incident_actions"])  # fmt: skip
def test_incident_record_is_append_only(sql: str) -> None:
    assert APP_URL
    with (
        pytest.raises(psycopg.errors.InsufficientPrivilege),
        psycopg.connect(APP_URL.replace("+psycopg", "")) as conn,
        conn.transaction(),
    ):
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (NW,))
        conn.execute(sql)
