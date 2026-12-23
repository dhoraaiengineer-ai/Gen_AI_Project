"""The cross-tenant job claim function on a real database (ADR-046, CLAUDE.md MT-8).

``claim_ingestion_job`` is the worker's one narrow path across tenants. It must hand out only
due, queued jobs of *active* tenants, respect the per-tenant concurrency cap, re-queue stale
running jobs, and be callable by the application role only. Everything runs in one transaction
on fresh throwaway tenants and is rolled back.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")

CLAIM = "SELECT job_id, tenant_id FROM claim_ingestion_job(%s, %s)"


@pytest.fixture
def db() -> Iterator[psycopg.Connection[Any]]:
    assert URL
    with psycopg.connect(URL.replace("+psycopg", ""), prepare_threshold=None) as conn:
        # Our jobs are due in 2000, so they sort ahead of any real queued work.
        yield conn
        conn.rollback()


def _tenant(db: psycopg.Connection[Any], status: str = "active") -> str:
    tid = str(uuid.uuid4())
    db.execute(
        "INSERT INTO tenants (id, slug, name, status, plan, settings) "
        "VALUES (%s, %s, 'Queue test', %s, 'demo', '{}')",
        (tid, f"qt-{tid[:8]}", status),
    )
    return tid


def _job(db: psycopg.Connection[Any], tenant: str, *, status: str = "queued",
         run_after: str = "2000-01-01", locked_at: str | None = None) -> str:  # fmt: skip
    doc = str(uuid.uuid4())
    db.execute(
        "INSERT INTO documents (id, tenant_id, source, source_type, title, doc_type, "
        "classification, content_hash, status, strategy, embedding_model, chunk_count, metadata) "
        "VALUES (%s, %s, %s, 'md', 't', 'internal', 'internal', 'h', 'queued', 'recursive', "
        "'local:m', 0, '{}')",
        (doc, tenant, f"{doc}.md"),
    )
    row = db.execute(
        "INSERT INTO ingestion_jobs (tenant_id, document_id, version, status, run_after, "
        "locked_at, locked_by) VALUES (%s, %s, 1, %s, %s, %s, %s) RETURNING id",
        (tenant, doc, status, run_after, locked_at, "old-worker" if locked_at else None),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _claim(db: psycopg.Connection[Any], per_tenant: int = 2) -> tuple[str, str] | None:
    row = db.execute(CLAIM, ("test-worker", per_tenant)).fetchone()
    return (str(row[0]), str(row[1])) if row else None


def _claim_ours(db: psycopg.Connection[Any], ours: set[str], per_tenant: int = 2) -> list[str]:
    """Claim until nothing of ours is left to hand out (real queued work is skipped over)."""
    got: list[str] = []
    while (c := _claim(db, per_tenant)) is not None:
        if c[0] in ours:
            got.append(c[0])
    return got


def test_claim_marks_the_job_running_and_counts_the_attempt(db: psycopg.Connection[Any]) -> None:
    job = _job(db, _tenant(db))
    assert _claim(db) is not None
    row = db.execute(
        "SELECT status, attempts, locked_by FROM ingestion_jobs WHERE id = %s", (job,)
    ).fetchone()
    assert row == ("running", 1, "test-worker")


def test_per_tenant_cap_limits_concurrent_jobs(db: psycopg.Connection[Any]) -> None:
    busy, other = _tenant(db), _tenant(db)
    mine = {_job(db, busy) for _ in range(3)}
    theirs = _job(db, other)
    claimed = _claim_ours(db, mine | {theirs}, per_tenant=2)
    assert len([j for j in claimed if j in mine]) == 2  # the third waits for a free slot
    assert theirs in claimed  # one busy tenant never starves another


def test_suspended_tenant_jobs_are_not_handed_out(db: psycopg.Connection[Any]) -> None:
    job = _job(db, _tenant(db, status="suspended"))
    assert job not in _claim_ours(db, {job})


def test_jobs_not_yet_due_wait(db: psycopg.Connection[Any]) -> None:
    job = _job(db, _tenant(db), run_after="2999-01-01")
    assert job not in _claim_ours(db, {job})


def test_stale_running_job_is_requeued_and_reclaimed(db: psycopg.Connection[Any]) -> None:
    tenant = _tenant(db)
    stale = _job(db, tenant, status="running", locked_at="2000-01-01")
    fresh = _job(db, tenant, status="running", locked_at="now")
    claimed = _claim_ours(db, {stale, fresh}, per_tenant=5)
    assert stale in claimed and fresh not in claimed


def test_only_the_application_role_may_call_it(db: psycopg.Connection[Any]) -> None:
    sig = "claim_ingestion_job(text, integer)"
    for role, allowed in (("auronexa_app", True), ("anon", False), ("authenticated", False)):
        exists = db.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        if exists:
            row = db.execute("SELECT has_function_privilege(%s, %s, 'EXECUTE')",
                             (role, sig)).fetchone()  # fmt: skip
            assert row == (allowed,), role
