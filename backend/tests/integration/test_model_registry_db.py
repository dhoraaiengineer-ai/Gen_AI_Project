"""Model registry and evaluation evidence on a real database (ADR-047, MT-13 Phase 9).

As the application role: the registry is read-only, evaluation runs are append-only and
tenant-isolated. As the operator: approval needs a passed run that covered the model, and every
change lands in the history. Operator changes run on throwaway rows and are cleaned up.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import psycopg
import pytest

from src.core.errors import Conflict, ValidationFailed
from src.core.tenancy import DEMO_TENANT_ID, SECOND_TENANT_ID, tenant_scope
from src.data.repositories.evaluations import EvaluationRepository
from src.data.repositories.model_registry import ModelRegistry, ModelRegistryRepository
from src.db.session import Database

URL = os.environ.get("TEST_DATABASE_URL")
APP_URL = os.environ.get("TEST_APP_DATABASE_URL")
pytestmark = pytest.mark.skipif(not (URL and APP_URL), reason="TEST_(APP_)DATABASE_URL not set")

NW, CT = str(DEMO_TENANT_ID), str(SECOND_TENANT_ID)
DENIED = psycopg.errors.InsufficientPrivilege


@pytest.fixture
def app() -> Iterator[psycopg.Connection[Any]]:
    assert APP_URL
    with psycopg.connect(APP_URL.replace("+psycopg", ""), prepare_threshold=None) as conn:
        yield conn


@pytest.fixture
async def app_db() -> AsyncIterator[Database]:
    assert APP_URL
    db = Database.from_url(APP_URL)
    try:
        yield db
    finally:
        await db.dispose()


@pytest.fixture
async def admin_db() -> AsyncIterator[Database]:
    assert URL
    db = Database.from_url(URL)
    try:
        yield db
    finally:
        await db.dispose()


def _scope(conn: psycopg.Connection[Any], tenant: str) -> None:
    conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))


# ---------------------------------------------------------------- application role
def test_registry_is_readable_but_not_writable(app: psycopg.Connection[Any]) -> None:
    row = app.execute("SELECT count(*) FROM model_registry WHERE status = 'approved'").fetchone()
    assert row is not None and row[0] >= 7
    for sql in (
        "UPDATE model_registry SET status = 'approved' WHERE provider = 'anthropic'",
        "INSERT INTO model_registry (provider, model, purposes, hosting) "
        "VALUES ('evil', 'm', '{answer}', 'external')",
        "DELETE FROM model_registry_history",
    ):
        with pytest.raises(DENIED), app.transaction():
            app.execute(sql)


async def test_loaded_registry_approves_the_baseline_only(app_db: Database) -> None:
    registry = ModelRegistry(app_db)
    await registry.load()
    assert registry.denial("euri:gpt-4.1-mini", "agent") is None
    assert registry.denial("local:BAAI/bge-small-en-v1.5", "embedding") is None
    assert "proposed" in (registry.denial("anthropic:claude-haiku-5-5", "answer") or "")
    assert "not approved for agent" in (registry.denial("gemini:gemini-3.8-flash", "agent") or "")


async def _record(db: Database, tenant: str, *, status: str = "passed",
                  models: list[str] | None = None) -> str:  # fmt: skip
    with tenant_scope(tenant):
        return await EvaluationRepository(db).record(
            suite="rag", status=status, metrics={"recall_at_5": 1.0}, thresholds={},
            failures=[], models=models or [], provenance={"dataset": None},
            started_by="test",
        )  # fmt: skip


async def test_evaluation_runs_are_tenant_isolated(app_db: Database) -> None:
    run = await _record(app_db, NW)
    with tenant_scope(NW):
        assert run in {r["id"] for r in await EvaluationRepository(app_db).recent()}
    with tenant_scope(CT):
        assert run not in {r["id"] for r in await EvaluationRepository(app_db).recent()}


def test_evaluation_runs_are_append_only(app: psycopg.Connection[Any]) -> None:
    for sql in ("UPDATE evaluation_runs SET status = 'passed'", "DELETE FROM evaluation_runs"):
        with pytest.raises(DENIED), app.transaction():
            _scope(app, NW)
            app.execute(sql)


def test_cannot_record_a_run_for_another_tenant(app: psycopg.Connection[Any]) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege), app.transaction():
        _scope(app, NW)
        app.execute(
            "INSERT INTO evaluation_runs (tenant_id, suite, status, metrics, provenance, "
            "started_by) VALUES (%s, 'rag', 'passed', '{}', '{}', 'x')",
            (CT,),
        )


# ---------------------------------------------------------------- operator approvals
async def test_approval_requires_a_passed_run_that_covered_the_model(
    app_db: Database, admin_db: Database
) -> None:
    repo = ModelRegistryRepository(admin_db)
    key = f"testprov:model-{uuid.uuid4().hex[:8]}"
    await repo.register(key, purposes=["answer"], hosting="external",
                        max_classification="internal", actor="test")  # fmt: skip
    try:
        with pytest.raises(ValidationFailed):
            await repo.set_status(key, "approved", actor="test", reason="no evidence")
        failed = await _record(app_db, NW, status="failed", models=[key])
        with pytest.raises(Conflict, match="passed"):
            await repo.set_status(key, "approved", actor="t", reason="r", evaluation_run_id=failed)
        other = await _record(app_db, NW, models=["euri:gpt-4.1-mini"])
        with pytest.raises(Conflict, match="did not evaluate"):
            await repo.set_status(key, "approved", actor="t", reason="r", evaluation_run_id=other)
        good = await _record(app_db, NW, models=[key])
        view = await repo.set_status(key, "approved", actor="t", reason="passed",
                                     evaluation_run_id=good)  # fmt: skip
        assert view["status"] == "approved" and view["evaluationRunId"] == good
        await repo.set_status(key, "suspended", actor="t", reason="INC-1")
        history = [(h["from"], h["to"]) for h in await repo.history(key)]
        assert history == [(None, "proposed"), ("proposed", "approved"), ("approved", "suspended")]
    finally:
        assert URL
        with psycopg.connect(URL.replace("+psycopg", ""), autocommit=True) as conn:
            provider, _, model = key.partition(":")
            conn.execute("DELETE FROM model_registry WHERE provider = %s AND model = %s",
                         (provider, model))  # fmt: skip
