"""Conversations and messages: long-term chat history, per user and tenant (ADR-050).

Every read and write names its owner: a conversation is only ever found together with the
user who owns it (and RLS confines it to the tenant). Messages record the classification of the
data that produced them; reads hide messages above the reader's current clearance. A
conversation expires ``retention.conversation_days`` after its last activity (tenant setting,
default 90) and is purged with its messages.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, text

from src.core.data_ceiling import highest
from src.core.errors import NotFound
from src.core.tenancy import require_tenant
from src.db.models import Conversation, Message, TenantSettings
from src.db.session import Database

DEFAULT_RETENTION_DAYS = 90
HIDDEN = "[hidden: above your current clearance]"


def _uuid(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(value) if value else None
    except ValueError:
        return None


class ConversationRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def _expiry(self, session: Any) -> datetime:
        settings = await session.get(TenantSettings, require_tenant())
        days = (settings.retention or {}).get("conversation_days") if settings else None
        if not isinstance(days, int) or not 1 <= days <= 3650:
            days = DEFAULT_RETENTION_DAYS
        return datetime.now(UTC) + timedelta(days=days)

    async def ensure(self, conversation_id: str | None, user_id: str, title: str) -> str:
        """Return an existing conversation owned by this user, or create one."""
        uid = _uuid(user_id)
        if uid is None:
            raise NotFound("conversation owner unknown")
        async with self.db.session() as session:
            cid = _uuid(conversation_id)
            if cid is not None:
                row = await session.scalar(
                    select(Conversation).where(Conversation.id == cid, Conversation.user_id == uid)
                )
                if row is not None:
                    return str(row.id)
            row = Conversation(
                user_id=uid, title=title[:200] or "Conversation",
                expires_at=await self._expiry(session),
            )  # fmt: skip
            session.add(row)
            await session.flush()
            return str(row.id)

    async def add(
        self,
        conversation_id: str,
        user_id: str,
        role: str,
        content: str,
        *,
        request_id: str | None,
        meta: dict[str, Any] | None = None,
        classification: str = "internal",
    ) -> None:
        """Append a message to the user's own conversation; refreshes its expiry."""
        async with self.db.session() as session:
            convo = await session.scalar(
                select(Conversation).where(
                    Conversation.id == _uuid(conversation_id),
                    Conversation.user_id == _uuid(user_id),
                )
            )
            if convo is None:
                raise NotFound("conversation not found")
            session.add(
                Message(
                    conversation_id=convo.id, role=role, content=content,
                    request_id=request_id, meta=meta or {}, classification=classification,
                )
            )  # fmt: skip
            convo.updated_at = datetime.now(UTC)
            convo.expires_at = await self._expiry(session)
            convo.classification = highest([convo.classification, classification])

    async def recent(self, user_id: str, limit: int = 30) -> list[dict[str, Any]]:
        async with self.db.sessions() as session:
            rows = await session.scalars(
                select(Conversation)
                .where(Conversation.user_id == _uuid(user_id))
                .order_by(Conversation.updated_at.desc())
                .limit(limit)
            )
            return [
                {
                    "conversationId": str(r.id),
                    "title": r.title,
                    "classification": r.classification,
                    "createdAt": r.created_at,
                    "updatedAt": r.updated_at,
                    "expiresAt": r.expires_at,
                }
                for r in rows
            ]

    async def messages(
        self, conversation_id: str, user_id: str, cleared: Collection[str]
    ) -> list[dict[str, Any]]:
        """The user's own conversation; messages above ``cleared`` are hidden, not returned."""
        async with self.db.sessions() as session:
            owner = await session.scalar(
                select(Conversation.id).where(
                    Conversation.id == _uuid(conversation_id),
                    Conversation.user_id == _uuid(user_id),
                )
            )
            if owner is None:
                raise NotFound("conversation not found")
            rows = await session.scalars(
                select(Message).where(Message.conversation_id == owner).order_by(Message.id)
            )
            return [
                {
                    "role": m.role,
                    "content": m.content if m.classification in cleared else HIDDEN,
                    "classification": m.classification,
                    "hidden": m.classification not in cleared,
                    "requestId": m.request_id,
                    "meta": m.meta if m.classification in cleared else {},
                    "createdAt": m.created_at,
                }
                for m in rows
            ]

    async def delete(self, conversation_id: str, user_id: str) -> bool:
        """Delete the user's own conversation and its messages (right to erasure)."""
        async with self.db.session() as session:
            result = await session.execute(
                delete(Conversation).where(
                    Conversation.id == _uuid(conversation_id),
                    Conversation.user_id == _uuid(user_id),
                )
            )
        return bool(getattr(result, "rowcount", 0))

    async def purge_expired(self) -> int:
        """Remove every tenant's expired conversations (narrow SECURITY DEFINER function)."""
        async with self.db.sessions() as session:
            removed = await session.scalar(text("SELECT public.purge_expired_conversations()"))
            await session.commit()
        return int(removed or 0)

    async def count_messages(self, conversation_id: str) -> int:  # tests and diagnostics
        async with self.db.sessions() as session:
            n = await session.scalar(
                select(func.count())
                .select_from(Message)
                .where(Message.conversation_id == _uuid(conversation_id))
            )
        return int(n or 0)
