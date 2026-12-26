"""Run control: wall-clock budget, step limit, cancellation and the runtime kill switch (ADR-048).

A supervisor run executes as its own task, supervised here:

* **Kill switch.** Before a run starts, the ``supervisor`` agent must be available for the
  tenant in the agent registry. Suspending the platform record stops new runs for every tenant;
  a tenant-scoped record stops them for that tenant only (``scripts.agent_status``).
* **Budgets.** ``timeout_seconds`` bounds the whole run (wall clock) and ``max_steps`` is the
  LangGraph recursion limit. Per-agent timeouts, A2A retries, tool timeouts, the per-request
  token budget and the agents' tool-loop iterations stay as they are (ADR-029).
* **Cancellation** works across API instances: the request sets a short-lived flag in the shared
  key-value store; the instance running the task polls it and cancels the task.

``RunControl`` keeps no per-run state, so one instance serves every request.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Protocol, TypeVar

from src.core.errors import RunCancelled, RuntimeDisabled, RunTimedOut
from src.core.metrics import RUN_OUTCOMES
from src.core.ports import KeyValueStore

logger = logging.getLogger(__name__)

T = TypeVar("T")
CANCEL_TTL_SECONDS = 3_600
Availability = Callable[[str], Awaitable[str | None]]  # tenant -> denial reason or None


class RunStore(Protocol):
    async def started(
        self, *, request_id: str, thread_id: str, user_id: str | None, role: str
    ) -> None: ...

    async def finished(
        self,
        thread_id: str,
        *,
        status: str,
        duration_ms: int,
        usage: dict[str, Any],
        error: str | None = None,
    ) -> None: ...


def new_thread_id() -> str:
    """Server-generated checkpoint thread: never derived from caller input (X-Request-ID)."""
    return f"run_{uuid.uuid4().hex}"


def cancel_key(tenant_id: str, thread_id: str) -> str:
    return f"run-cancel:{tenant_id}:{thread_id}"


class RunControl:
    def __init__(
        self,
        *,
        kv: KeyValueStore | None = None,
        store: RunStore | None = None,
        availability: Availability | None = None,
        timeout_seconds: float = 180.0,
        max_steps: int = 60,
        poll_seconds: float = 1.0,
    ) -> None:
        self.kv, self.store, self.availability = kv, store, availability
        self.timeout_seconds, self.max_steps, self.poll_seconds = (
            timeout_seconds, max_steps, poll_seconds,
        )  # fmt: skip

    async def ensure_enabled(self, tenant_id: str) -> None:
        if self.availability is None:
            return
        reason = await self.availability(str(tenant_id))
        if reason is not None:
            raise RuntimeDisabled(f"agent runs are disabled: {reason}")

    async def request_cancel(self, tenant_id: str, thread_id: str) -> None:
        if self.kv is None:
            raise RuntimeDisabled("cancellation needs the shared key-value store")
        await self.kv.set(cancel_key(tenant_id, thread_id), "1", CANCEL_TTL_SECONDS)

    async def _cancel_requested(self, tenant_id: str, thread_id: str) -> bool:
        if self.kv is None:
            return False
        try:
            return await self.kv.get(cancel_key(tenant_id, thread_id)) is not None
        except Exception:  # an unreachable store must not kill healthy runs
            logger.warning("cancel flag unreadable", extra={"thread_id": thread_id})
            return False

    async def supervise(
        self, work: Awaitable[T], *, tenant_id: str, thread_id: str, started: float | None = None
    ) -> T:
        """Run ``work`` as a task; cancel it on timeout or on a cancel request."""
        task = asyncio.ensure_future(work)
        deadline = (started or time.monotonic()) + self.timeout_seconds
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RunTimedOut(f"the run exceeded {self.timeout_seconds:.0f} s")
                done, _ = await asyncio.wait({task}, timeout=min(self.poll_seconds, remaining))
                if done:
                    return task.result()
                if await self._cancel_requested(tenant_id, thread_id):
                    raise RunCancelled("the run was cancelled")
        finally:
            if not task.done():
                task.cancel()
                await asyncio.wait({task})  # let it unwind; outer cancellation still propagates

    async def record_start(
        self, *, request_id: str, thread_id: str, user_id: str | None, role: str
    ) -> None:
        if self.store is None:
            return
        try:
            await self.store.started(request_id=request_id, thread_id=thread_id,
                                     user_id=user_id, role=role)  # fmt: skip
        except Exception:  # bookkeeping must not block the answer; logged for operators
            logger.exception("workflow run not recorded", extra={"thread_id": thread_id})

    async def record_end(
        self,
        thread_id: str,
        *,
        status: str,
        started: float,
        usage: dict[str, Any],
        error: str | None = None,
    ) -> None:
        RUN_OUTCOMES.labels(status=status).inc()
        if self.store is None:
            return
        try:
            await self.store.finished(
                thread_id, status=status, usage=usage, error=error,
                duration_ms=round((time.monotonic() - started) * 1000),
            )  # fmt: skip
        except Exception:
            logger.exception("workflow run end not recorded", extra={"thread_id": thread_id})
