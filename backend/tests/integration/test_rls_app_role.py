"""Row-level security under the real application role (ADR-044, CLAUDE.md MT-4, MT-12).

Connects as `auronexa_app` (TEST_APP_DATABASE_URL) and proves the database itself — not the
application code — confines every query to the trusted scope set for the transaction:
no scope → no tenant rows; Tenant A scope → never Tenant B; no cross-tenant writes, no tenant
moves, no writes to reference/identity/registry tables, no audit tampering, no DDL.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from src.core.tenancy import DEMO_TENANT_ID, SECOND_TENANT_ID

APP_URL = os.environ.get("TEST_APP_DATABASE_URL")
pytestmark = pytest.mark.skipif(not APP_URL, reason="TEST_APP_DATABASE_URL not set")

NW, CT = str(DEMO_TENANT_ID), str(SECOND_TENANT_ID)
DENIED = (psycopg.errors.InsufficientPrivilege, psycopg.errors.CheckViolation)


@pytest.fixture
def app() -> Iterator[psycopg.Connection[Any]]:
    assert APP_URL
    with psycopg.connect(APP_URL.replace("+psycopg", ""), prepare_threshold=None) as conn:
        yield conn


def _scope(conn: psycopg.Connection[Any], **settings: str) -> None:
    for key, value in settings.items():
        conn.execute("SELECT set_config(%s, %s, true)", (f"app.{key}", value))


def _count(conn: psycopg.Connection[Any], sql: str, params: tuple[Any, ...] = ()) -> int:
    row = conn.execute(sql, params).fetchone()
    assert row is not None
    return int(row[0])


def test_role_is_least_privilege(app: psycopg.Connection[Any]) -> None:
    row = app.execute(
        "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb FROM pg_roles "
        "WHERE rolname = current_user"
    ).fetchone()
    assert row == (False, False, False, False)


@pytest.mark.parametrize(
    "table",
    ["portfolios", "holdings", "transactions", "customers", "documents", "audit_logs",
     "conversations", "tenant_memberships", "tenant_settings", "app_users", "tenants"],
)  # fmt: skip
def test_without_scope_no_tenant_rows_are_visible(app: psycopg.Connection[Any], table: str) -> None:
    assert _count(app, f"SELECT count(*) FROM {table}") == 0  # noqa: S608 - fixed names


def test_reference_data_is_readable(app: psycopg.Connection[Any]) -> None:
    assert _count(app, "SELECT count(*) FROM instruments") > 0
    assert _count(app, "SELECT count(*) FROM agents WHERE tenant_id IS NULL") >= 9


def test_tenant_scope_sees_only_its_own_rows(app: psycopg.Connection[Any]) -> None:
    with app.transaction():
        _scope(app, tenant_id=NW)
        assert _count(app, "SELECT count(*) FROM portfolios") > 0
        assert _count(app, "SELECT count(*) FROM portfolios WHERE tenant_id <> %s", (NW,)) == 0
        assert _count(app, "SELECT count(*) FROM transactions WHERE tenant_id = %s", (CT,)) == 0
    with app.transaction():
        _scope(app, tenant_id=CT)
        assert _count(app, "SELECT count(*) FROM portfolios WHERE tenant_id = %s", (NW,)) == 0


def test_scope_does_not_outlive_the_transaction(app: psycopg.Connection[Any]) -> None:
    with app.transaction():
        _scope(app, tenant_id=NW)
        assert _count(app, "SELECT count(*) FROM portfolios") > 0
    assert _count(app, "SELECT count(*) FROM portfolios") == 0


def test_cannot_insert_rows_for_another_tenant(app: psycopg.Connection[Any]) -> None:
    with pytest.raises(DENIED), app.transaction():
        _scope(app, tenant_id=NW)
        app.execute(
            "INSERT INTO audit_logs (tenant_id, action, decision, details) "
            "VALUES (%s, 'test', 'allow', '{}')",
            (CT,),
        )


def test_cannot_move_rows_to_another_tenant(app: psycopg.Connection[Any]) -> None:
    with pytest.raises(DENIED), app.transaction(force_rollback=True):
        _scope(app, tenant_id=NW)
        app.execute("UPDATE portfolios SET tenant_id = %s", (CT,))


def test_cannot_touch_another_tenants_rows_even_by_id(app: psycopg.Connection[Any]) -> None:
    with app.transaction(force_rollback=True):
        _scope(app, tenant_id=CT)
        row = app.execute("SELECT id FROM portfolios LIMIT 1").fetchone()
        assert row is not None
        _scope(app, tenant_id=NW)
        updated = app.execute("UPDATE portfolios SET name = name WHERE id = %s", (row[0],)).rowcount
        deleted = app.execute("DELETE FROM holdings WHERE portfolio_id = %s", (row[0],)).rowcount
    assert updated == 0 and deleted == 0


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE tenants SET status = 'active'",
        "INSERT INTO app_users (idp_issuer, idp_subject) VALUES ('x', 'y')",
        "UPDATE tenant_memberships SET role = 'admin'",
        "UPDATE agents SET status = 'active'",
        "UPDATE instruments SET name = name",
        "DELETE FROM audit_logs",
        "CREATE TABLE public.rogue (id int)",
    ],
)
def test_application_cannot_change_governance_data_or_schema(
    app: psycopg.Connection[Any], statement: str
) -> None:
    with pytest.raises(DENIED), app.transaction(force_rollback=True):
        _scope(app, tenant_id=NW)
        app.execute(statement)


def test_identity_visible_only_while_being_resolved(app: psycopg.Connection[Any]) -> None:
    with app.transaction():
        _scope(app, idp_issuer="http://127.0.0.1:8180/realms/auronexa", idp_subject="no-such")
        assert _count(app, "SELECT count(*) FROM app_users") == 0


def test_user_scope_sees_own_memberships_and_their_tenants_only(
    app: psycopg.Connection[Any],
) -> None:
    with app.transaction():
        _scope(app, user_id="00000000-0000-0000-0000-000000000000")
        assert _count(app, "SELECT count(*) FROM tenant_memberships") == 0
        assert _count(app, "SELECT count(*) FROM tenants") == 0
