"""LangGraph Postgres checkpointer on the session pooler (5432).

Runs paused for human approval are stored here so a decision can resume them after a restart or
on another API instance. Tables come from the migrations (RLS enabled); ``start`` only verifies
they are at the version LangGraph expects. With Vault, each new pooled connection logs in with
the current short-lived credentials (ADR-045).
"""

from __future__ import annotations

import logging
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from src.db.session import CredentialSource

logger = logging.getLogger(__name__)


def _libpq_url(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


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
        self, url: str, *, max_size: int = 4, credentials: CredentialSource | None = None
    ) -> None:
        extra: dict[str, Any] = {}
        if credentials is not None:
            extra["connection_class"] = _connection_class(credentials)
        self._pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
            _libpq_url(url),
            min_size=1,
            max_size=max_size,
            open=False,
            kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row},
            **extra,
        )
        self.saver = AsyncPostgresSaver(self._pool)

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
