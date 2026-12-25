"""Signed delegation tokens for MCP servers: forgery, audience, expiry, replay (ADR-051)."""

from __future__ import annotations

import time
from dataclasses import replace

import pytest

from src.core.domain import Role
from src.core.errors import Unauthorized
from src.core.kv import MemoryKV
from src.security.delegation import ContextSigner, ContextVerifier, KvReplayGuard
from src.tools.base import ToolContext

KEY = b"s" * 32
T = "0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01"
CTX = ToolContext(role=Role.RISK_MANAGER, tenant_id=T, user_id="u-1", agent="risk",
                  request_id="req_1")  # fmt: skip


def _verifier(audience: str = "mcp:risk") -> ContextVerifier:
    return ContextVerifier(KEY, audience, KvReplayGuard(MemoryKV()))


async def test_valid_token_yields_exactly_the_signed_context() -> None:
    ctx = await _verifier().verify(ContextSigner(KEY).sign(CTX, "mcp:risk"))
    assert (ctx.tenant_id, ctx.role, ctx.user_id, ctx.agent, ctx.request_id) == (
        T,
        Role.RISK_MANAGER,
        "u-1",
        "risk",
        "req_1",
    )


@pytest.mark.parametrize("token", [None, "", "plain", "v1.a.b.c", "v2.e30.AAAA", 42])
async def test_missing_or_malformed_tokens_are_refused(token: object) -> None:
    with pytest.raises(Unauthorized):
        await _verifier().verify(token)


async def test_wrong_key_is_refused() -> None:
    with pytest.raises(Unauthorized, match="signature"):
        await _verifier().verify(ContextSigner(b"x" * 32).sign(CTX, "mcp:risk"))


async def test_token_for_another_server_is_refused() -> None:
    with pytest.raises(Unauthorized, match="audience"):
        await _verifier("mcp:finance").verify(ContextSigner(KEY).sign(CTX, "mcp:risk"))


async def test_replayed_token_is_refused() -> None:
    verifier, token = _verifier(), ContextSigner(KEY).sign(CTX, "mcp:risk")
    await verifier.verify(token)
    with pytest.raises(Unauthorized, match="already used"):
        await verifier.verify(token)


async def test_expired_token_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    token = ContextSigner(KEY, ttl_seconds=1).sign(CTX, "mcp:risk")
    later = time.time() + 30
    monkeypatch.setattr(time, "time", lambda: later)
    with pytest.raises(Unauthorized, match="expired"):
        await _verifier().verify(token)


async def test_tampered_claims_are_refused() -> None:
    token = ContextSigner(KEY).sign(CTX, "mcp:risk")
    version, _, signature = token.split(".")
    other = ContextSigner(KEY).sign(replace(CTX, tenant_id="other"), "mcp:risk")
    with pytest.raises(Unauthorized, match="signature"):  # body swapped, signature kept
        await _verifier().verify(f"{version}.{other.split('.')[1]}.{signature}")


def test_weak_keys_are_rejected() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        ContextSigner(b"short")
