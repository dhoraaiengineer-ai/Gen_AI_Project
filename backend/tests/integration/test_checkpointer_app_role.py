"""Checkpoints under the application role: no DDL, tenant-isolated by RLS, encrypted (ADR-048).

Regression (found in Phase 7): ``AsyncPostgresSaver.setup()`` issues CREATE TABLE IF NOT EXISTS,
which needs CREATE on the schema even when the tables exist, so approval pauses failed for the
`auronexa_app` role. Phase 10: a paused run written for tenant A is invisible to tenant B through
the saver *and* through raw SQL, rows carry the writer's tenant, blobs are ciphertext, and the
application cannot touch the migration ledger or delete run records. Needs TEST_APP_DATABASE_URL.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from typing import Any

import psycopg
import pytest
from langgraph.checkpoint.base import empty_checkpoint

from src.core.errors import Forbidden
from src.core.tenancy import DEMO_TENANT_ID, SECOND_TENANT_ID, tenant_scope
from src.data.repositories.runs import WorkflowRunRepository
from src.db.checkpointer import Checkpointer
from src.db.session import Database

APP_URL = os.environ.get("TEST_APP_DATABASE_URL")
pytestmark = pytest.mark.skipif(not APP_URL, reason="TEST_APP_DATABASE_URL not set")

NW, CT = str(DEMO_TENANT_ID), str(SECOND_TENANT_ID)
KEY = os.urandom(32)


@pytest.fixture
async def saver() -> AsyncIterator[Any]:
    assert APP_URL
    checkpointer = Checkpointer(APP_URL, encryption_key=KEY)
    try:
        yield await checkpointer.start()
    finally:
        await checkpointer.aclose()


def _raw(sql: str, params: tuple[Any, ...], tenant: str | None) -> list[tuple[Any, ...]]:
    assert APP_URL
    with psycopg.connect(APP_URL.replace("+psycopg", ""), prepare_threshold=None) as conn:
        with conn.transaction():
            if tenant:
                conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            return list(conn.execute(sql, params).fetchall())


async def _put(saver: Any, thread: str) -> None:
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"] = {"report": {"orders": ["NVTK +10"]}, "tenant_id": NW}
    checkpoint["channel_versions"] = {"report": "1", "tenant_id": "1"}
    config = {"configurable": {"thread_id": thread, "checkpoint_ns": ""}}
    await saver.aput(config, checkpoint, {"source": "input", "step": 0}, {"report": "1"})


async def test_checkpointer_starts_and_round_trips_as_the_app_role(saver: Any) -> None:
    thread = f"run_{uuid.uuid4().hex}"
    config = {"configurable": {"thread_id": thread, "checkpoint_ns": ""}}
    with tenant_scope(NW):
        assert await saver.aget_tuple(config) is None
        await _put(saver, thread)
        stored = await saver.aget_tuple(config)
        assert stored is not None
        assert stored.checkpoint["channel_values"]["report"] == {"orders": ["NVTK +10"]}
        await saver.adelete_thread(thread)
        assert await saver.aget_tuple(config) is None


async def test_paused_run_is_invisible_to_another_tenant(saver: Any) -> None:
    thread = f"run_{uuid.uuid4().hex}"
    config = {"configurable": {"thread_id": thread, "checkpoint_ns": ""}}
    with tenant_scope(NW):
        await _put(saver, thread)
    try:
        with tenant_scope(CT):
            assert await saver.aget_tuple(config) is None  # through the saver
            await saver.adelete_thread(thread)  # deletes nothing of tenant A's
        count = "SELECT count(*) FROM checkpoints WHERE thread_id = %s"
        assert _raw(count, (thread,), CT) == [(0,)]  # through raw SQL
        assert _raw(count, (thread,), None) == [(0,)]  # no scope, no rows
        rows = _raw("SELECT tenant_id::text FROM checkpoints WHERE thread_id = %s", (thread,), NW)
        assert rows == [(NW,)]  # the writer's tenant, from the trusted scope
        blobs = _raw("SELECT type, blob FROM checkpoint_blobs WHERE thread_id = %s", (thread,), NW)
        assert blobs and all(t.endswith("+aes-256-gcm") and b"NVTK" not in bytes(b)
                             for t, b in blobs)  # fmt: skip
    finally:
        with tenant_scope(NW):
            await saver.adelete_thread(thread)


async def test_no_tenant_in_context_no_checkpoint_access(saver: Any) -> None:
    config = {"configurable": {"thread_id": "run_x", "checkpoint_ns": ""}}
    with pytest.raises(Forbidden):
        await saver.aget_tuple(config)


def test_cannot_insert_a_checkpoint_for_another_tenant() -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _raw(
            "INSERT INTO checkpoints (thread_id, checkpoint_ns, checkpoint_id, checkpoint, "
            "metadata, tenant_id) VALUES ('t', '', 'c', '{}', '{}', %s) RETURNING 1",
            (CT,),
            NW,
        )


def test_migration_ledger_is_read_only() -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _raw("DELETE FROM checkpoint_migrations RETURNING v", (), NW)


async def test_run_records_are_tenant_isolated_and_never_deleted() -> None:
    assert APP_URL
    db = Database.from_url(APP_URL)
    thread = f"run_{uuid.uuid4().hex}"
    try:
        with tenant_scope(NW):
            repo = WorkflowRunRepository(db)
            await repo.started(request_id="req_isolation", thread_id=thread, user_id=None,
                               role="analyst")  # fmt: skip
            await repo.finished(thread, status="completed", duration_ms=5, usage={})
            assert (await repo.by_request("req_isolation") or {}).get("status") == "completed"
        with tenant_scope(CT):
            assert await WorkflowRunRepository(db).by_request("req_isolation") is None
    finally:
        await db.dispose()
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _raw("DELETE FROM workflow_runs WHERE thread_id = %s RETURNING 1", (thread,), NW)
