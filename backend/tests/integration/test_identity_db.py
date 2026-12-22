"""Identity and membership resolution on a real database (MT-2, MT-12). Needs TEST_DATABASE_URL.

``active_membership`` must answer only when user, membership and tenant are all active, and never
for a tenant the user does not belong to — whatever IDs the caller guesses.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import psycopg
import pytest

from src.core.tenancy import DEMO_TENANT_ID, SECOND_TENANT_ID
from src.data.repositories.identity import IdentityRepository
from src.db.session import Database

URL = os.environ.get("TEST_DATABASE_URL")
# Repositories run as the least-privilege application role when available (ADR-044).
APP_URL = os.environ.get("TEST_APP_DATABASE_URL") or URL
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")

ISSUER = "http://127.0.0.1:8180/realms/test"
NW, CT = str(DEMO_TENANT_ID), str(SECOND_TENANT_ID)


@pytest.fixture
def sql() -> Iterator[psycopg.Connection[Any]]:
    assert URL
    with psycopg.connect(URL.replace("+psycopg", ""), prepare_threshold=None, autocommit=True) as c:
        yield c


@pytest.fixture
async def repo() -> AsyncIterator[IdentityRepository]:
    assert URL
    db = Database.from_url(APP_URL)
    try:
        yield IdentityRepository(db)
    finally:
        await db.dispose()


@pytest.fixture
def user(sql: psycopg.Connection[Any]) -> Iterator[str]:
    """A fresh identity with an active Northwind membership (removed afterwards)."""
    subject = f"test-{uuid.uuid4().hex[:12]}"
    row = sql.execute(
        "INSERT INTO app_users (idp_issuer, idp_subject, email) VALUES (%s, %s, %s) RETURNING id",
        (ISSUER, subject, f"{subject}@example.com"),
    ).fetchone()
    assert row is not None
    user_id = str(row[0])
    sql.execute(
        "INSERT INTO tenant_memberships (tenant_id, user_id, role) VALUES (%s, %s, 'analyst')",
        (NW, user_id),
    )
    try:
        yield user_id
    finally:
        sql.execute("DELETE FROM app_users WHERE id = %s", (user_id,))


async def test_identity_lookup_is_by_issuer_and_subject(
    repo: IdentityRepository, sql: psycopg.Connection[Any], user: str
) -> None:
    row = sql.execute("SELECT idp_subject FROM app_users WHERE id = %s", (user,)).fetchone()
    assert row is not None
    found = await repo.find_identity(ISSUER, row[0])
    assert found is not None and found.user_id == user
    assert await repo.find_identity("http://evil.example.com/realms/test", row[0]) is None


async def test_active_member_of_active_tenant_resolves(repo: IdentityRepository, user: str) -> None:
    membership = await repo.active_membership(user, NW)
    assert membership is not None
    assert membership.tenant_slug == "northwind" and membership.role == "analyst"


async def test_other_tenant_is_never_resolved(repo: IdentityRepository, user: str) -> None:
    assert await repo.active_membership(user, CT) is None
    assert await repo.active_membership(user, str(uuid.uuid4())) is None
    assert await repo.active_membership(user, "not-a-uuid") is None
    assert [m.tenant_id for m in await repo.memberships(user)] == [NW]


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE tenant_memberships SET status = 'suspended' WHERE user_id = %(u)s",
        "UPDATE tenant_memberships SET status = 'revoked', revoked_at = now() "
        "WHERE user_id = %(u)s",
        "UPDATE app_users SET status = 'disabled' WHERE id = %(u)s",
    ],
)
async def test_inactive_user_or_membership_is_denied(
    repo: IdentityRepository, sql: psycopg.Connection[Any], user: str, change: str
) -> None:
    sql.execute(change, {"u": user})
    assert await repo.active_membership(user, NW) is None


async def test_suspended_tenant_is_denied(
    repo: IdentityRepository, sql: psycopg.Connection[Any], user: str
) -> None:
    sql.execute("UPDATE tenants SET status = 'suspended' WHERE id = %s", (NW,))
    try:
        assert await repo.active_membership(user, NW) is None
        memberships = await repo.memberships(user)
        assert len(memberships) == 1 and not memberships[0].usable
    finally:
        sql.execute("UPDATE tenants SET status = 'active' WHERE id = %s", (NW,))


def test_revoked_membership_needs_a_revocation_time(
    sql: psycopg.Connection[Any], user: str
) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        sql.execute("UPDATE tenant_memberships SET status = 'revoked' WHERE user_id = %s", (user,))


def test_membership_cannot_move_to_another_tenant(sql: psycopg.Connection[Any], user: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation, match="tenant_id is immutable"):
        sql.execute("UPDATE tenant_memberships SET tenant_id = %s WHERE user_id = %s", (CT, user))


async def test_tenant_policy_defaults_when_missing(repo: IdentityRepository) -> None:
    unknown = str(uuid.uuid4())
    policy = await repo.tenant_policy(unknown)
    assert policy.tenant_id == unknown and policy.limits == {} and policy.model_policy == {}
    assert (await repo.tenant_policy(NW)).tenant_id == NW
