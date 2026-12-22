"""Agent registry on a real database: seeded grants match code, kill switch, expiry, tenant scope.
Needs TEST_DATABASE_URL."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from typing import Any

import psycopg
import pytest

from src.core.tenancy import DEMO_TENANT_ID, SECOND_TENANT_ID
from src.data.repositories.agent_registry import AgentRegistryRepository, DbAgentDirectory
from src.db.session import Database
from src.tools.permissions import AGENT_TOOLS

URL = os.environ.get("TEST_DATABASE_URL")
# Repositories run as the least-privilege application role when available (ADR-044).
APP_URL = os.environ.get("TEST_APP_DATABASE_URL") or URL
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")

NW, CT = str(DEMO_TENANT_ID), str(SECOND_TENANT_ID)


@pytest.fixture
def sql() -> Iterator[psycopg.Connection[Any]]:
    assert URL
    with psycopg.connect(URL.replace("+psycopg", ""), prepare_threshold=None, autocommit=True) as c:
        yield c


@pytest.fixture
async def db() -> AsyncIterator[Database]:
    """What the API uses to read the registry (application role)."""
    assert URL
    database = Database.from_url(APP_URL)
    try:
        yield database
    finally:
        await database.dispose()


@pytest.fixture
async def admin_db() -> AsyncIterator[Database]:
    """What the operator kill switch uses (admin role): the application cannot change agents."""
    assert URL
    database = Database.from_url(URL)
    try:
        yield database
    finally:
        await database.dispose()


def test_every_code_agent_is_registered_with_the_same_grants(
    sql: psycopg.Connection[Any],
) -> None:
    rows = dict(
        sql.execute("SELECT key, allowed_tools FROM agents WHERE tenant_id IS NULL").fetchall()
    )
    assert set(rows) == set(AGENT_TOOLS)
    assert {k: set(v) for k, v in rows.items()} == {k: set(v) for k, v in AGENT_TOOLS.items()}


async def test_active_agent_with_granted_tool_is_allowed(db: Database) -> None:
    assert await DbAgentDirectory(db).check("risk", NW, "calculate_var") is None


@pytest.mark.parametrize(
    ("agent", "tool", "reason"),
    [
        ("risk", "get_customer_profile", "not granted"),
        ("ghost", "calculate_var", "not registered"),
        ("supervisor", "calculate_var", "not granted"),
    ],
)
async def test_unregistered_or_ungranted_is_denied(
    db: Database, agent: str, tool: str, reason: str
) -> None:
    denial = await DbAgentDirectory(db).check(agent, NW, tool)
    assert denial is not None and reason in denial


async def test_kill_switch_suspends_then_restores(db: Database, admin_db: Database) -> None:
    repo, directory = AgentRegistryRepository(admin_db), DbAgentDirectory(db, ttl_seconds=0)
    assert await repo.set_platform_status("market", "suspended", "test: kill switch")
    try:
        denial = await directory.check("market", NW, "get_stock_price")
        assert denial is not None and "suspended" in denial
        assert await directory.check("market", CT, "get_stock_price") is not None  # every tenant
    finally:
        assert await repo.set_platform_status("market", "active", "test: restore")
    assert await directory.check("market", NW, "get_stock_price") is None


async def test_status_change_requires_a_reason(admin_db: Database) -> None:
    with pytest.raises(ValueError, match="reason"):
        await AgentRegistryRepository(admin_db).set_platform_status("market", "suspended", " ")


async def test_expired_registration_is_denied(db: Database, sql: psycopg.Connection[Any]) -> None:
    sql.execute(
        "UPDATE agents SET expires_at = now() - interval '1 minute' WHERE key = 'prediction'"
    )
    try:
        denial = await DbAgentDirectory(db, ttl_seconds=0).check("prediction", NW, "predict_risk")
        assert denial is not None and "expired" in denial
    finally:
        sql.execute("UPDATE agents SET expires_at = NULL WHERE key = 'prediction'")


async def test_tenant_override_stays_inside_its_tenant(
    db: Database, sql: psycopg.Connection[Any]
) -> None:
    sql.execute(
        "INSERT INTO agents (key, tenant_id, scope, display_name, purpose, owner, status, "
        "risk_level, allowed_tools) VALUES ('research', %s, 'tenant', 'Contoso research', "
        "'tenant override', 'contoso-admin', 'suspended', 'low', '{search_documents}')",
        (CT,),
    )
    try:
        directory = DbAgentDirectory(db, ttl_seconds=0)
        assert "suspended" in (await directory.check("research", CT, "search_documents") or "")
        assert await directory.check("research", NW, "search_documents") is None
        visible = {a["scope"] for a in await AgentRegistryRepository(db).list_visible(NW)}
        assert visible == {"platform"}  # Northwind never sees Contoso's agent records
        own = {a["scope"] for a in await AgentRegistryRepository(db).list_visible(CT)}
        assert own == {"platform", "tenant"}
    finally:
        sql.execute("DELETE FROM agents WHERE key = 'research' AND tenant_id = %s", (CT,))


async def test_cached_view_of_one_tenant_never_answers_for_another(
    db: Database, sql: psycopg.Connection[Any]
) -> None:
    """Regression: the cache was keyed by agent only, so Northwind's view (no Contoso override
    visible under RLS) could answer Contoso's check for the whole cache window."""
    sql.execute(
        "INSERT INTO agents (key, tenant_id, scope, display_name, purpose, owner, status, "
        "risk_level, allowed_tools) VALUES ('research', %s, 'tenant', 'Contoso research', "
        "'tenant override', 'contoso-admin', 'suspended', 'low', '{search_documents}')",
        (CT,),
    )
    try:
        directory = DbAgentDirectory(db, ttl_seconds=300)  # long cache on purpose
        assert await directory.check("research", NW, "search_documents") is None
        assert "suspended" in (await directory.check("research", CT, "search_documents") or "")
    finally:
        sql.execute("DELETE FROM agents WHERE key = 'research' AND tenant_id = %s", (CT,))


def test_platform_scope_requires_no_tenant(sql: psycopg.Connection[Any]) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        sql.execute(
            "INSERT INTO agents (key, tenant_id, scope, display_name, purpose, owner, risk_level) "
            "VALUES ('rogue', %s, 'platform', 'x', 'x', 'x', 'low')",
            (NW,),
        )
