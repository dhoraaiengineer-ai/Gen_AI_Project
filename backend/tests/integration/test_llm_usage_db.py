"""LLM usage ledger and tenant model policy on a real database (ADR-049, MT-13 Phase 11).

As the application role: usage rows are tenant-isolated and append-only, tenant policies are
readable only in their own tenant's scope and never writable, and the daily totals that quota
reconciliation relies on add up. Needs TEST_APP_DATABASE_URL.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator

import psycopg
import pytest

from src.core.tenancy import DEMO_TENANT_ID, SECOND_TENANT_ID, tenant_scope
from src.data.repositories.llm_usage import LlmUsageRepository, TenantLlmPolicyRepository
from src.db.session import Database

APP_URL = os.environ.get("TEST_APP_DATABASE_URL")
pytestmark = pytest.mark.skipif(not APP_URL, reason="TEST_APP_DATABASE_URL not set")

NW, CT = str(DEMO_TENANT_ID), str(SECOND_TENANT_ID)


@pytest.fixture
async def db() -> AsyncIterator[Database]:
    assert APP_URL
    database = Database.from_url(APP_URL)
    try:
        yield database
    finally:
        await database.dispose()


def _raw(sql: str, tenant: str) -> None:
    assert APP_URL
    url = APP_URL.replace("+psycopg", "")
    with psycopg.connect(url, prepare_threshold=None) as conn, conn.transaction():
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
        conn.execute(sql)


async def test_usage_is_attributed_to_its_tenant_only(db: Database) -> None:
    request = f"req_{uuid.uuid4().hex[:12]}"
    with tenant_scope(NW):
        repo = LlmUsageRepository(db)
        before_tokens, before_cost = await repo.today()
        await repo.record(model="euri:gpt-4.1-mini", purpose="answer", tokens_in=120,
                          tokens_out=30, cost_usd=0.0001, latency_ms=900, status="ok",
                          request_id=request, user_id=None)  # fmt: skip
        tokens, cost = await repo.today()
        assert tokens == before_tokens + 150 and cost == pytest.approx(before_cost + 0.0001)
        models = {m["model"] for m in (await repo.summary(1))["models"]}
        assert "euri:gpt-4.1-mini" in models
    with tenant_scope(CT):
        other = LlmUsageRepository(db)
        assert request not in str(await other.summary(1))


@pytest.mark.parametrize("sql", ["UPDATE llm_usage SET cost_usd = 0", "DELETE FROM llm_usage"])
def test_usage_ledger_is_append_only(sql: str) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _raw(sql, NW)


def test_tenant_policy_is_not_writable_by_the_application() -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _raw("UPDATE tenant_settings SET limits = '{}'", NW)


async def test_policies_are_read_in_their_own_tenant_scope(db: Database) -> None:
    repo = TenantLlmPolicyRepository(db)
    nw_policy, nw_limits = await repo.settings(NW)
    ct_policy, _ = await repo.settings(CT)
    assert "euri:gpt-4.1-mini" in nw_policy["allowed_models"]
    assert ct_policy["allowed_models"] == ["euri:gpt-4.1-mini"]
    assert nw_limits["llm_daily_tokens"] == 500_000
