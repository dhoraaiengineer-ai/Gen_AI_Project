"""LangGraph Postgres checkpointer: tenant-isolated and encrypted (ADR-045, ADR-048).

Runs paused for human approval are stored here so a decision can resume them after a restart or
on another API instance. Tables come from the migrations; ``start`` only verifies they are at the
version LangGraph expects. With Vault, each new pooled connection logs in with the current
short-lived credentials.

Security (capability 9, MT-13):

* **Tenant isolation in the database.** Every checkpoint row carries ``tenant_id`` (column
  default from the connection's trusted scope) and RLS confines reads and writes to it.
  ``TenantScopedSaver`` sets that scope from the request's tenant on each connection it uses and
  clears it afterwards (the pool also clears it on return). No tenant in context → refused.
* **Encryption.** Every serialized value (channel blobs, pending writes) is AES-256-GCM
  encrypted with the run's tenant id as associated data, so a row copied into another tenant
  does not decrypt. Unencrypted data is refused on load (no downgrade). Primitive channel values
  that LangGraph stores inline (ids, role, the PII-redacted question) are protected by RLS, the
  least-privilege role and retention: the runner deletes a thread once its run finishes, so
  only runs waiting for a decision keep checkpoints.
"""

from __future__ import annotations

import base64
import binascii
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.encrypted import EncryptedSerializer
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

from src.core.errors import Forbidden
from src.core.tenancy import current_tenant
from src.db.session import CredentialSource

logger = logging.getLogger(__name__)

CIPHER = "aes-256-gcm"
NONCE_BYTES = 12


def _libpq_url(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def _tenant_bytes() -> bytes:
    tenant = current_tenant()
    if tenant is None:
        raise Forbidden("checkpoint access without a tenant in context")
    return str(tenant).encode()


def decode_key(value: str) -> bytes:
    try:
        key = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("CHECKPOINT_ENCRYPTION_KEY must be base64") from exc
    if len(key) != 32:
        raise ValueError("CHECKPOINT_ENCRYPTION_KEY must decode to 32 bytes (AES-256)")
    return key


class TenantBoundCipher:
    """LangGraph ``CipherProtocol``: AES-256-GCM, random nonce, tenant id as associated data."""

    def __init__(self, key: bytes) -> None:
        self._aead = AESGCM(key)

    def encrypt(self, plaintext: bytes) -> tuple[str, bytes]:
        nonce = os.urandom(NONCE_BYTES)
        return CIPHER, nonce + self._aead.encrypt(nonce, plaintext, _tenant_bytes())

    def decrypt(self, ciphername: str, ciphertext: bytes) -> bytes:
        if ciphername != CIPHER:
            raise ValueError(f"unsupported checkpoint cipher {ciphername!r}")
        try:
            return self._aead.decrypt(
                ciphertext[:NONCE_BYTES], ciphertext[NONCE_BYTES:], _tenant_bytes()
            )
        except InvalidTag as exc:  # wrong tenant, wrong key or tampered
            raise Forbidden("checkpoint data does not belong to this tenant") from exc


class StrictEncryptedSerializer(EncryptedSerializer):
    """Like LangGraph's ``EncryptedSerializer`` but never loads unencrypted data."""

    def loads_typed(self, data: tuple[str, bytes]) -> Any:
        if "+" not in data[0]:
            raise ValueError("unencrypted checkpoint data refused")
        return super().loads_typed(data)


class TenantScopedSaver(AsyncPostgresSaver):
    """Sets ``app.tenant_id`` from the request's tenant for every statement it runs, so RLS
    applies to checkpoints exactly as to every other tenant table."""

    @asynccontextmanager
    async def _cursor(self, *, pipeline: bool = False) -> AsyncIterator[Any]:
        tenant = _tenant_bytes().decode()
        async with super()._cursor(pipeline=pipeline) as cur:
            await cur.execute("SELECT set_config('app.tenant_id', %s, false)", (tenant,))
            try:
                yield cur
            finally:
                await cur.execute("SELECT set_config('app.tenant_id', '', false)")


async def _clear_scope(conn: AsyncConnection[DictRow]) -> None:
    """Pool reset: a returned connection never keeps a tenant scope."""
    await conn.execute("SELECT set_config('app.tenant_id', '', false)")


def _connection_class(credentials: CredentialSource) -> type[AsyncConnection[Any]]:
    class CredentialedConnection(AsyncConnection[Any]):
        @classmethod
        async def connect(cls, conninfo: str = "", **kwargs: Any) -> CredentialedConnection:
            kwargs["user"], kwargs["password"] = credentials.current()
            conn: CredentialedConnection = await super().connect(conninfo, **kwargs)
            return conn

    return CredentialedConnection


class Checkpointer:
    """Owns the connection pool; ``saver`` is what ``StateGraph.compile`` takes."""

    def __init__(
        self,
        url: str,
        *,
        encryption_key: bytes | None,
        max_size: int = 4,
        credentials: CredentialSource | None = None,
    ) -> None:
        if encryption_key is None:  # fail closed: no plaintext checkpoints
            raise RuntimeError("CHECKPOINT_ENCRYPTION_KEY is required to store paused runs")
        extra: dict[str, Any] = {}
        if credentials is not None:
            extra["connection_class"] = _connection_class(credentials)
        self._pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
            _libpq_url(url),
            min_size=1,
            max_size=max_size,
            open=False,
            kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row},
            reset=_clear_scope,
            **extra,
        )
        self.saver = TenantScopedSaver(
            self._pool, serde=StrictEncryptedSerializer(TenantBoundCipher(encryption_key))
        )

    async def start(self) -> AsyncPostgresSaver:
        await self._pool.open(wait=True, timeout=30)
        # Not saver.setup(): it issues CREATE TABLE IF NOT EXISTS, which needs CREATE on the
        # schema even when the tables exist, and the application role has no DDL (ADR-044). The
        # tables come from the migrations; here we only check they are at LangGraph's version.
        expected = len(self.saver.MIGRATIONS) - 1
        async with self._pool.connection() as conn:
            row = await (
                await conn.execute("SELECT max(v) AS v FROM checkpoint_migrations")
            ).fetchone()
        applied = row["v"] if row else None
        if applied is None or applied < expected:
            raise RuntimeError(
                f"checkpoint tables at version {applied}, LangGraph needs {expected}: "
                "add a migration with the new checkpoint SQL"
            )
        logger.info("checkpointer ready", extra={"checkpoint_version": applied})
        return self.saver

    async def aclose(self) -> None:
        await self._pool.close()
