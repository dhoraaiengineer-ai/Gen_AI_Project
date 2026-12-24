"""Governed conversation history on a real database, as the application role (ADR-050)."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from src.core.errors import NotFound
from src.core.tenancy import DEMO_TENANT_ID, SECOND_TENANT_ID, tenant_scope
from src.data.repositories.conversations import HIDDEN, ConversationRepository
from src.db.session import Database

APP_URL = os.environ.get("TEST_APP_DATABASE_URL")
ADMIN_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not (APP_URL and ADMIN_URL), reason="test databases not set")

NW, CT = str(DEMO_TENANT_ID), str(SECOND_TENANT_ID)
INTERNAL = frozenset({"public", "internal"})
ALL = frozenset({"public", "internal", "restricted", "confidential"})


@pytest.fixture
async def repo() -> AsyncIterator[ConversationRepository]:
    assert APP_URL
    db = Database.from_url(APP_URL)
    try:
        yield ConversationRepository(db)
    finally:
        await db.dispose()


def _user() -> str:
    return str(uuid.uuid4())


async def test_conversations_are_found_only_with_their_owner(repo: ConversationRepository) -> None:
    alice, bob = _user(), _user()
    with tenant_scope(NW):
        cid = await repo.ensure(None, alice, "risk")
        await repo.add(cid, alice, "user", "q", request_id="r1")
        assert await repo.ensure(cid, bob, "x") != cid  # Bob gets his own conversation
        with pytest.raises(NotFound):
            await repo.messages(cid, bob, ALL)
        with pytest.raises(NotFound):
            await repo.add(cid, bob, "user", "injected", request_id="r2")
        assert await repo.delete(cid, bob) is False
    with tenant_scope(CT), pytest.raises(NotFound):  # and never from another tenant
        await repo.messages(cid, alice, ALL)


async def test_messages_above_current_clearance_are_hidden(repo: ConversationRepository) -> None:
    alice = _user()
    with tenant_scope(NW):
        cid = await repo.ensure(None, alice, "policy")
        await repo.add(cid, alice, "assistant", "confidential detail", request_id="r1",
                       meta={"sources": ["memo.pdf"]}, classification="confidential")  # fmt: skip
        full = await repo.messages(cid, alice, ALL)
        limited = await repo.messages(cid, alice, INTERNAL)
        recent = {c["conversationId"]: c for c in await repo.recent(alice)}
    assert full[0]["content"] == "confidential detail"
    assert limited[0]["content"] == HIDDEN and limited[0]["hidden"] and limited[0]["meta"] == {}
    assert recent[cid]["classification"] == "confidential"


async def test_expiry_follows_the_tenants_retention(repo: ConversationRepository) -> None:
    user = _user()
    with tenant_scope(CT):  # Contoso keeps conversations 30 days
        cid = await repo.ensure(None, user, "short retention")
        expires = {c["conversationId"]: c["expiresAt"] for c in await repo.recent(user)}[cid]
    assert timedelta(days=29) < expires - datetime.now(UTC) <= timedelta(days=30, minutes=5)


async def test_owner_can_erase_a_conversation(repo: ConversationRepository) -> None:
    alice = _user()
    with tenant_scope(NW):
        cid = await repo.ensure(None, alice, "erase me")
        await repo.add(cid, alice, "user", "q", request_id="r1")
        assert await repo.delete(cid, alice) is True
        assert await repo.count_messages(cid) == 0


async def test_purge_removes_only_expired_conversations(repo: ConversationRepository) -> None:
    assert ADMIN_URL
    alice = _user()
    with tenant_scope(NW):
        keep = await repo.ensure(None, alice, "active")
        gone = await repo.ensure(None, alice, "expired")
    with psycopg.connect(ADMIN_URL.replace("+psycopg", ""), autocommit=True) as admin:
        admin.execute("UPDATE conversations SET expires_at = now() - interval '1 day' "
                      "WHERE id = %s", (gone,))  # fmt: skip
    assert await repo.purge_expired() >= 1
    with tenant_scope(NW):
        ids = {c["conversationId"] for c in await repo.recent(alice)}
    assert keep in ids and gone not in ids


def test_messages_cannot_be_rewritten() -> None:
    assert APP_URL
    url = APP_URL.replace("+psycopg", "")
    with (
        pytest.raises(psycopg.errors.InsufficientPrivilege),
        psycopg.connect(url) as conn,
        conn.transaction(),
    ):
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (NW,))
        conn.execute("UPDATE messages SET content = 'rewritten'")
