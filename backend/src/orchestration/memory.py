"""Governed conversation memory (ADR-050, capability 11).

* **Short-term** (key-value store: Redis, in-process fallback): the last few turns of a
  conversation as small JSON records (question, intent, portfolio, tickers, headline) — enough to
  resolve follow-ups such as "and what about its VaR?" without re-sending whole reports.
* **Long-term** (``conversations`` / ``messages`` tables): the chat history per user.

Rules on every read and write:

* **Owner-scoped.** Keys and rows name tenant *and* user; a conversation id from the caller is
  used only after the store confirms this user owns it. If the store cannot confirm it, the turn
  runs without memory (never on the caller's id).
* **Minimized.** Only the PII-redacted question the run actually used is kept; blocked input
  (it may hold a secret) is never remembered.
* **Classified.** A turn records the classification of the data behind it; reads drop turns
  above the reader's current clearance.
* **Provenance.** Each turn keeps its request id, intent, cited documents and models.
* **Expiry and deletion.** Short-term turns expire after 24 h; conversations follow the tenant's
  retention and can be deleted by their owner (``forget``).

Agents keep no memory of their own beyond a run (their state lives in the run's encrypted
checkpoint, deleted when the run ends — ADR-048). Memory never raises into a request: failures
are logged and the turn continues without memory.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any, Protocol

from src.core.ports import KeyValueStore

logger = logging.getLogger(__name__)

TURNS_KEPT = 6
TTL_SECONDS = 24 * 3600


@dataclass(frozen=True)
class MemoryOwner:
    tenant_id: str
    user_id: str | None
    cleared: Collection[str]  # classifications the user may read now
    ceiling: str  # classification of what this user's runs may carry


class ConversationStore(Protocol):
    async def ensure(self, conversation_id: str | None, user_id: str, title: str) -> str: ...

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
    ) -> None: ...

    async def delete(self, conversation_id: str, user_id: str) -> bool: ...


def _documents(report: dict[str, Any]) -> list[str]:
    """Knowledge-base documents the answer cites ("source, location" citations)."""
    return sorted(
        {
            str(e.get("citation", "")).split(",")[0]
            for e in report.get("evidence") or []
            if e.get("source") == "knowledge_base" and e.get("citation")
        }
    )


def _classification(report: dict[str, Any], ceiling: str) -> str:
    """Document-grounded answers carry up to the user's ceiling; others are internal data."""
    return ceiling if _documents(report) else "internal"


def turn_from_report(report: dict[str, Any], classification: str) -> dict[str, Any]:
    usage = report.get("usage") or {}
    return {
        "question": str(report.get("question") or "")[:500],  # the PII-redacted question
        "intent": report.get("intent"),
        "portfolio": report.get("portfolio"),
        "tickers": list(report.get("tickers") or [])[:10],
        "headline": str(report.get("headline") or "")[:300],
        "requestId": report.get("requestId"),
        "classification": classification,
        "sources": _documents(report)[:10],
        "models": list(usage.get("models") or [])[:5],
    }


class ConversationMemory:
    def __init__(self, kv: KeyValueStore, store: ConversationStore | None = None) -> None:
        self.kv, self.store = kv, store

    @staticmethod
    def _key(owner: MemoryOwner, conversation_id: str) -> str:
        return f"mem:{owner.tenant_id}:{owner.user_id}:{conversation_id}"

    async def start(self, owner: MemoryOwner, conversation_id: str | None, question: str) -> str:
        """A conversation id this user owns, or "" (no memory for this turn)."""
        if not owner.user_id or self.store is None:
            return ""
        try:
            return await self.store.ensure(conversation_id, owner.user_id, question[:80])
        except Exception:
            logger.exception("conversation store failed; this turn runs without memory")
            return ""

    async def history(
        self, owner: MemoryOwner, conversation_id: str | None
    ) -> list[dict[str, Any]]:
        if not conversation_id or not owner.user_id:
            return []
        try:
            raw = await self.kv.items(self._key(owner, conversation_id))
        except Exception:
            logger.exception("memory read failed")
            return []
        turns = []
        for item in raw:
            try:
                turn = json.loads(item)
            except ValueError:
                continue
            if turn.get("classification", "internal") in owner.cleared:
                turns.append(turn)
        return turns

    async def remember(
        self, owner: MemoryOwner, conversation_id: str | None, report: dict[str, Any]
    ) -> None:
        if not conversation_id or not owner.user_id:
            return
        if (report.get("guard") or {}).get("input") == "blocked":
            return  # never remember blocked input
        classification = _classification(report, owner.ceiling)
        turn = turn_from_report(report, classification)
        try:
            await self.kv.push(
                self._key(owner, conversation_id),
                json.dumps(turn, default=str),
                keep=TURNS_KEPT,
                ttl_seconds=TTL_SECONDS,
            )
        except Exception:
            logger.exception("memory write failed")
        if self.store is None:
            return
        provenance = {k: turn[k] for k in ("intent", "portfolio", "sources", "models")}
        request_id = report.get("requestId")
        try:
            await self.store.add(
                conversation_id, owner.user_id, "user", turn["question"],
                request_id=request_id, classification="internal",
            )  # fmt: skip
            await self.store.add(
                conversation_id, owner.user_id, "assistant", turn["headline"],
                request_id=request_id, meta=provenance, classification=classification,
            )  # fmt: skip
        except Exception:
            logger.exception("conversation store write failed")

    async def forget(self, owner: MemoryOwner, conversation_id: str) -> bool:
        """Delete the user's own conversation everywhere (history and short-term memory)."""
        if not owner.user_id:
            return False
        deleted = False
        if self.store is not None:
            deleted = await self.store.delete(conversation_id, owner.user_id)
        try:
            await self.kv.delete(self._key(owner, conversation_id))
        except Exception:
            logger.exception("short-term memory not deleted")
        return deleted
