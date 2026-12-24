"""Governed conversation memory: owner-scoped, minimized, classified, erasable (ADR-050)."""

from __future__ import annotations

from typing import Any

from src.core.kv import MemoryKV
from src.orchestration.memory import ConversationMemory, MemoryOwner

T = "0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01"
INTERNAL = frozenset({"public", "internal"})
ALL = frozenset({"public", "internal", "restricted", "confidential"})


class Store:
    """In-memory store that, like the repository, only finds a conversation with its owner."""

    def __init__(self) -> None:
        self.owner_of: dict[str, str] = {}
        self.messages: list[dict[str, Any]] = []

    async def ensure(self, conversation_id: str | None, user_id: str, title: str) -> str:
        if conversation_id and self.owner_of.get(conversation_id) == user_id:
            return conversation_id
        cid = f"c{len(self.owner_of) + 1}"
        self.owner_of[cid] = user_id
        return cid

    async def add(self, conversation_id: str, user_id: str, role: str, content: str,
                  **kw: Any) -> None:  # fmt: skip
        assert self.owner_of[conversation_id] == user_id
        self.messages.append({"role": role, "content": content, **kw})

    async def delete(self, conversation_id: str, user_id: str) -> bool:
        if self.owner_of.get(conversation_id) != user_id:
            return False
        del self.owner_of[conversation_id]
        return True


def _owner(user: str, cleared: frozenset[str] = ALL, ceiling: str = "confidential") -> MemoryOwner:
    return MemoryOwner(T, user, cleared, ceiling)


GROUNDED = {
    "requestId": "r1", "intent": "knowledge_question", "question": "limit for <email>?",
    "headline": "The hard limit is 25% of NAV.", "guard": {"input": "passed"},
    "evidence": [{"source": "knowledge_base", "citation": "risk_policy.md, section Limits"}],
    "usage": {"models": ["euri:gpt-4.1-mini"]},
}  # fmt: skip


async def test_another_users_conversation_id_is_never_used() -> None:
    memory, store = ConversationMemory(MemoryKV(), Store()), None
    alice, bob = _owner("alice"), _owner("bob")
    cid = await memory.start(alice, None, "q")
    await memory.remember(alice, cid, GROUNDED)
    assert await memory.history(alice, cid)
    bobs = await memory.start(bob, cid, "q")  # Bob sends Alice's id
    assert bobs != cid and await memory.history(bob, bobs) == []
    assert await memory.history(bob, cid) == []  # even Alice's id read directly: Bob's key
    assert store is None


async def test_only_the_redacted_question_is_kept_and_blocked_input_never() -> None:
    store = Store()
    memory, owner = ConversationMemory(MemoryKV(), store), _owner("alice")
    cid = await memory.start(owner, None, "raw question with jane@example.com")
    await memory.remember(owner, cid, GROUNDED)
    assert store.messages[0]["content"] == "limit for <email>?"  # the run's redacted question
    blocked = {"requestId": "r2", "question": "", "guard": {"input": "blocked"}}
    await memory.remember(owner, cid, blocked)
    assert len(store.messages) == 2 and len(await memory.history(owner, cid)) == 1


async def test_turns_record_classification_and_provenance() -> None:
    store = Store()
    memory, owner = ConversationMemory(MemoryKV(), store), _owner("alice")
    cid = await memory.start(owner, None, "q")
    await memory.remember(owner, cid, GROUNDED)
    (turn,) = await memory.history(owner, cid)
    assert turn["classification"] == "confidential"  # document-grounded: the user's ceiling
    assert turn["sources"] == ["risk_policy.md"] and turn["models"] == ["euri:gpt-4.1-mini"]
    assistant = store.messages[1]
    assert assistant["classification"] == "confidential"
    assert assistant["meta"]["sources"] == ["risk_policy.md"]
    plain = {"requestId": "r3", "intent": "market", "question": "price?", "headline": "x",
             "evidence": [{"source": "news", "citation": "feed"}]}  # fmt: skip
    await memory.remember(owner, cid, plain)
    assert (await memory.history(owner, cid))[-1]["classification"] == "internal"


async def test_lowered_clearance_hides_remembered_sensitive_turns() -> None:
    kv = MemoryKV()
    memory = ConversationMemory(kv, Store())
    cleared = _owner("alice")
    cid = await memory.start(cleared, None, "q")
    await memory.remember(cleared, cid, GROUNDED)
    downgraded = _owner("alice", cleared=INTERNAL, ceiling="internal")
    assert await memory.history(downgraded, cid) == []


async def test_forget_erases_history_and_short_term_memory() -> None:
    store = Store()
    memory, owner = ConversationMemory(MemoryKV(), store), _owner("alice")
    cid = await memory.start(owner, None, "q")
    await memory.remember(owner, cid, GROUNDED)
    assert await memory.forget(_owner("bob"), cid) is False  # not Bob's
    assert await memory.forget(owner, cid) is True
    assert await memory.history(owner, cid) == [] and cid not in store.owner_of


async def test_no_user_no_memory() -> None:
    memory = ConversationMemory(MemoryKV(), Store())
    anonymous = MemoryOwner(T, None, ALL, "internal")
    assert await memory.start(anonymous, "c1", "q") == ""
