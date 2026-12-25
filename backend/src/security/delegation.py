"""Signed delegation of the caller's identity to MCP tool servers (ADR-051, capability 12).

Over HTTP, an MCP server cannot see the user's JWT; until now it trusted tenant, role and user
read from the request ``_meta`` once the shared service token matched — anyone holding that
token could act for any tenant. Now the API signs the ``ToolContext`` for each call:

    v1.<base64url(claims)>.<base64url(HMAC-SHA256(key, "v1." + claims))>

Claims: ``iss`` (the API), ``aud`` (one server, e.g. ``mcp:risk``), ``iat``/``exp`` (60 s),
``jti`` (single use) and ``ctx`` (tenant, user, role, agent, request, trace). The server verifies
the signature in constant time, the audience, the expiry (small leeway) and that the ``jti`` was
never seen (shared key-value store), then builds the context from the claims only. Any failure
refuses the call. The signing key lives in Vault (``mcp_context_signing_key``).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import uuid
from typing import Any, Protocol

from src.core.errors import Unauthorized
from src.tools.base import ToolContext

CTX_META_KEY = "auronexa_ctx"
VERSION = "v1"
ISSUER = "auronexa-api"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _mac(key: bytes, signed: str) -> bytes:
    return hmac.new(key, signed.encode(), hashlib.sha256).digest()


def _check_key(key: bytes) -> bytes:
    if len(key) < 32:
        raise ValueError("the MCP context signing key must be at least 32 bytes")
    return key


class ContextSigner:
    def __init__(self, key: bytes, *, ttl_seconds: int = 60) -> None:
        self.key, self.ttl_seconds = _check_key(key), ttl_seconds

    def sign(self, ctx: ToolContext, audience: str) -> str:
        now = int(time.time())
        claims = {
            "iss": ISSUER, "aud": audience, "iat": now, "exp": now + self.ttl_seconds,
            "jti": uuid.uuid4().hex, "ctx": ctx.to_meta(),
        }  # fmt: skip
        body = _b64(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode())
        signed = f"{VERSION}.{body}"
        return f"{signed}.{_b64(_mac(self.key, signed))}"


class ReplayGuard(Protocol):
    async def first_use(self, jti: str, ttl_seconds: int) -> bool: ...


class KvReplayGuard:
    """``jti`` seen-set in the shared key-value store (works across server replicas)."""

    def __init__(self, kv: Any) -> None:
        self.kv = kv

    async def first_use(self, jti: str, ttl_seconds: int) -> bool:
        return int(await self.kv.incr(f"mcp-jti:{jti}", ttl_seconds)) == 1


class ContextVerifier:
    def __init__(
        self, key: bytes, audience: str, replay: ReplayGuard, *, leeway_seconds: int = 5
    ) -> None:
        self.key, self.audience, self.replay = _check_key(key), audience, replay
        self.leeway_seconds = leeway_seconds

    async def verify(self, token: object) -> ToolContext:
        if not isinstance(token, str) or token.count(".") != 2:
            raise Unauthorized("missing or malformed delegated context")
        version, body, signature = token.split(".")
        if version != VERSION:
            raise Unauthorized("unsupported delegated context version")
        try:
            supplied = _unb64(signature)
        except ValueError as exc:
            raise Unauthorized("malformed delegated context signature") from exc
        if not hmac.compare_digest(supplied, _mac(self.key, f"{version}.{body}")):
            raise Unauthorized("delegated context signature is invalid")
        try:
            claims = json.loads(_unb64(body))
        except ValueError as exc:
            raise Unauthorized("malformed delegated context") from exc
        now = int(time.time())
        if claims.get("iss") != ISSUER or claims.get("aud") != self.audience:
            raise Unauthorized("delegated context is for another audience")
        exp, iat = claims.get("exp"), claims.get("iat")
        if not isinstance(exp, int) or not isinstance(iat, int):
            raise Unauthorized("delegated context has no validity window")
        if exp + self.leeway_seconds < now or iat - self.leeway_seconds > now:
            raise Unauthorized("delegated context has expired")
        jti = claims.get("jti")
        if not isinstance(jti, str) or not await self.replay.first_use(jti, exp - now + 60):
            raise Unauthorized("delegated context was already used")
        ctx = claims.get("ctx")
        if not isinstance(ctx, dict) or not ctx.get("tenant_id"):
            raise Unauthorized("delegated context has no tenant")
        return ToolContext.from_meta(ctx)
