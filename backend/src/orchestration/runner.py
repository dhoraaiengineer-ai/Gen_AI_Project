"""Supervisor runner: run the graph for one question, returning the report or streaming events.

Every run is governed (ADR-048): the kill switch is checked first; the run gets a
server-generated checkpoint thread (never the caller's request id); it executes under a
wall-clock budget and step limit and can be cancelled from any instance; its outcome is recorded
in ``workflow_runs``; and its checkpoints are deleted when it finishes, unless it is paused
waiting for a human decision.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Protocol

from langgraph.errors import GraphRecursionError
from langgraph.types import Command

from src.core.context import new_request_id, new_trace_id
from src.core.data_ceiling import data_ceiling
from src.core.errors import AppError, Conflict, RunCancelled, RunTimedOut
from src.core.metrics import TTFE, TTFT
from src.core.tokens import start_meter, stop_meter
from src.orchestration.control import RunControl, new_thread_id
from src.security.rbac import readable_ceiling

logger = logging.getLogger(__name__)

_DONE = object()


@dataclass(frozen=True)
class Caller:
    tenant_id: str
    role: str
    user_id: str | None = None


class ApprovalDecider(Protocol):
    async def decide(
        self,
        approval_id: str,
        *,
        approve: bool,
        decided_by: str | None,
        note: str | None,
        role: str | None = None,
    ) -> dict[str, Any]: ...


def _status(state: dict[str, Any], paused: bool) -> str:
    if paused:
        return "paused"
    return "blocked" if state.get("blocked") else "completed"


class SupervisorRunner:
    def __init__(
        self,
        graph: Any,
        token_budget: int = 12_000,
        approvals: ApprovalDecider | None = None,
        control: RunControl | None = None,
    ) -> None:
        self.graph = graph
        self.token_budget = token_budget
        self.approvals = approvals
        self.control = control or RunControl()

    def config(self, thread_id: str) -> dict[str, Any]:
        return {
            "configurable": {"thread_id": thread_id},
            "recursion_limit": self.control.max_steps,
        }

    # ------------------------------------------------------------------ checkpoints
    async def _is_paused(self, thread_id: str) -> bool:
        if getattr(self.graph, "checkpointer", None) is None:
            return False
        snapshot = await self.graph.aget_state(self.config(thread_id))
        return "await_decision" in (snapshot.next or ())

    async def _discard(self, thread_id: str) -> None:
        """Retention: a finished run keeps no checkpoint state."""
        saver = getattr(self.graph, "checkpointer", None)
        if saver is None:
            return
        try:
            await saver.adelete_thread(thread_id)
        except Exception:
            logger.exception("checkpoint cleanup failed", extra={"thread_id": thread_id})

    async def pending_approval(
        self, thread_id: str, tenant_id: str | None = None
    ) -> dict[str, Any] | None:
        """The approval a paused run is waiting for (None if not paused or another tenant's)."""
        snapshot = await self.graph.aget_state(self.config(thread_id))
        if "await_decision" not in (snapshot.next or ()):
            return None
        if tenant_id is not None and str(snapshot.values.get("tenant_id")) != str(tenant_id):
            return None
        approval: dict[str, Any] = snapshot.values["report"]["approval"]
        return approval

    async def resume(
        self, thread_id: str, decision: dict[str, Any], *, tenant_id: str | None = None
    ) -> dict[str, Any]:
        """Record the approver's decision, then continue the paused run with the outcome.

        ``decide`` raises (Forbidden: requester approving their own proposal; Conflict: already
        decided or expired) before the graph is touched, so the run stays paused for a valid
        approver. Decision: {"approve": bool, "decidedBy": str, "note": str | None}.
        """
        if self.approvals is None:
            raise Conflict("approvals are not configured")
        pending = await self.pending_approval(thread_id, tenant_id)
        if pending is None:
            raise Conflict("this run is not waiting for an approval")
        result = await self.approvals.decide(
            pending["approvalId"],
            approve=bool(decision.get("approve")),
            decided_by=decision.get("decidedBy"),
            note=decision.get("note"),
            role=decision.get("role"),
        )
        outcome = {
            "status": result["status"],
            "decidedBy": result.get("decidedBy"),
            "decidedAt": str(result["decidedAt"]) if result.get("decidedAt") else None,
            "note": decision.get("note"),
            "draftOrders": result.get("draftOrders", []),
        }
        started = time.monotonic()
        tenant = str(tenant_id or "")
        snapshot = await self.graph.aget_state(self.config(thread_id))
        try:
            with data_ceiling(readable_ceiling(str(snapshot.values.get("role", "")))):
                state = await self.control.supervise(
                    self.graph.ainvoke(Command(resume=outcome), self.config(thread_id)),
                    tenant_id=tenant, thread_id=thread_id, started=started,
                )  # fmt: skip
        except (RunTimedOut, RunCancelled) as exc:
            await self.control.record_end(thread_id, status=_interrupted(exc), started=started,
                                          usage={}, error=exc.message)  # fmt: skip
            await self._discard(thread_id)
            raise
        await self.control.record_end(thread_id, status="completed", started=started, usage={})
        await self._discard(thread_id)
        report: dict[str, Any] = state["report"]
        return report

    async def close_paused(self, thread_id: str, status: str, *, tenant_id: str) -> None:
        """End a paused run whose approval was cancelled or expired: resume it with that
        outcome (the report records it), then purge its checkpoints (ADR-048, ADR-052)."""
        if not await self._is_paused(thread_id):
            await self._discard(thread_id)
            return
        started = time.monotonic()
        outcome: dict[str, Any] = {
            "status": status, "decidedBy": None, "decidedAt": None, "note": None,
            "draftOrders": [],
        }  # fmt: skip
        try:
            await self.control.supervise(
                self.graph.ainvoke(Command(resume=outcome), self.config(thread_id)),
                tenant_id=tenant_id, thread_id=thread_id, started=started,
            )  # fmt: skip
        finally:
            await self.control.record_end(thread_id, status="cancelled", started=started,
                                          usage={}, error=f"approval {status}")  # fmt: skip
            await self._discard(thread_id)

    # ------------------------------------------------------------------ runs
    def _initial(
        self,
        question: str,
        caller: Caller,
        *,
        request_id: str | None,
        trace_id: str | None,
        thread_id: str,
        history: list[dict[str, Any]] | None = None,
        forced: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "history": history or [],
            "forced": forced or {},
            "request_id": request_id or new_request_id(),
            "trace_id": trace_id or new_trace_id(),
            "thread_id": thread_id,
            "tenant_id": caller.tenant_id,
            "role": caller.role,
            "user_id": caller.user_id,
            "question": question,
            "agent_results": {},
            "errors": [],
            "assumptions": [],
        }

    async def _begin(
        self,
        question: str,
        caller: Caller,
        *,
        request_id: str | None,
        trace_id: str | None,
        history: list[dict[str, Any]] | None,
        forced: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        await self.control.ensure_enabled(caller.tenant_id)  # kill switch before any work
        initial = self._initial(
            question, caller, request_id=request_id, trace_id=trace_id,
            thread_id=new_thread_id(), history=history, forced=forced,
        )  # fmt: skip
        await self.control.record_start(
            request_id=initial["request_id"], thread_id=initial["thread_id"],
            user_id=caller.user_id, role=caller.role,
        )  # fmt: skip
        return initial

    async def _finish(
        self, thread_id: str, state: dict[str, Any], started: float, usage: dict[str, Any]
    ) -> None:
        paused = await self._is_paused(thread_id)
        await self.control.record_end(
            thread_id, status=_status(state, paused), started=started, usage=usage
        )
        if not paused:
            await self._discard(thread_id)

    async def run(
        self,
        question: str,
        caller: Caller,
        *,
        request_id: str | None = None,
        trace_id: str | None = None,
        history: list[dict[str, Any]] | None = None,
        forced: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        started = time.monotonic()
        initial = await self._begin(question, caller, request_id=request_id, trace_id=trace_id,
                                    history=history, forced=forced)  # fmt: skip
        thread = initial["thread_id"]
        meter, token = start_meter(self.token_budget)
        try:
            with data_ceiling(readable_ceiling(caller.role)):  # ADR-049
                state = await self.control.supervise(
                    self.graph.ainvoke(initial, self.config(thread)),
                    tenant_id=caller.tenant_id, thread_id=thread, started=started,
                )  # fmt: skip
        except (RunTimedOut, RunCancelled, GraphRecursionError, AppError, Exception) as exc:
            await self._failed(thread, exc, started, meter.summary())
            raise _public(exc) from exc
        finally:
            stop_meter(token)
        await self._finish(thread, state, started, meter.summary())
        report: dict[str, Any] = state["report"]
        report["durationMs"] = round((time.monotonic() - started) * 1000)
        report["usage"] = meter.summary()
        return report

    async def _failed(
        self, thread: str, exc: BaseException, started: float, usage: dict[str, Any]
    ) -> None:
        status = _interrupted(exc)
        message = exc.message if isinstance(exc, AppError) else type(exc).__name__
        await self.control.record_end(thread, status=status, started=started, usage=usage,
                                      error=message)  # fmt: skip
        await self._discard(thread)
        if status == "failed":
            logger.warning(
                "supervisor run failed", extra={"thread_id": thread, "error": type(exc).__name__}
            )

    async def stream(
        self,
        question: str,
        caller: Caller,
        *,
        request_id: str | None = None,
        trace_id: str | None = None,
        history: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield progress events (start, step, plan, agent_start/end, token, report, error, done).

        The graph runs in a producer task under the same budget and cancellation as ``run``;
        this generator only relays its events."""
        started = time.monotonic()
        initial = await self._begin(
            question, caller, request_id=request_id, trace_id=trace_id, history=history
        )
        thread = initial["thread_id"]
        meter, token = start_meter(self.token_budget)
        queue: asyncio.Queue[Any] = asyncio.Queue()
        final: dict[str, Any] = {}

        async def produce() -> None:
            try:
                async for mode, chunk in self.graph.astream(
                    initial, self.config(thread), stream_mode=["custom", "values"]
                ):
                    if mode == "values":
                        final.clear()
                        final.update(chunk)
                    else:
                        await queue.put(chunk)
            finally:
                await queue.put(_DONE)

        yield {"event": "start", "requestId": initial["request_id"], "traceId": initial["trace_id"]}
        with data_ceiling(readable_ceiling(caller.role)):  # copied into the task (ADR-049)
            supervised = asyncio.ensure_future(
                self.control.supervise(
                    produce(), tenant_id=caller.tenant_id, thread_id=thread, started=started
                )
            )
        clock = _StreamClock(started)
        failure: BaseException | None = None
        try:
            async for chunk in _relay(queue, supervised):
                yield clock.stamp(chunk, meter.summary)
            await supervised  # surface a failure raised after the last event
        except Exception as exc:
            failure = exc
        finally:
            stop_meter(token)
            if not supervised.done():
                supervised.cancel()
                await asyncio.wait({supervised})
        if failure is None:
            await self._finish(thread, final, started, meter.summary())
        else:
            await self._failed(thread, failure, started, meter.summary())
            yield _error_event(failure, initial["request_id"])
        yield {
            "event": "done",
            "durationMs": round((time.monotonic() - started) * 1000),
            "usage": meter.summary(),
        }


async def _relay(queue: asyncio.Queue[Any], producer: asyncio.Future[Any]) -> AsyncIterator[Any]:
    """Chunks from ``queue`` until the producer is done; the producer's failure is raised."""
    while True:
        getter = asyncio.ensure_future(queue.get())
        done, _ = await asyncio.wait({getter, producer}, return_when=asyncio.FIRST_COMPLETED)
        if getter not in done:
            getter.cancel()
            if producer.exception() is not None:
                raise producer.exception()  # type: ignore[misc]
            continue
        chunk = getter.result()
        if chunk is _DONE:
            return
        yield chunk


class _StreamClock:
    """Time-to-first-event/token metrics and run timing on the report event."""

    def __init__(self, started: float) -> None:
        self.started, self.first_event, self.first_token = started, True, True

    def stamp(self, chunk: dict[str, Any], usage: Any) -> dict[str, Any]:
        elapsed = time.monotonic() - self.started
        if self.first_event:
            TTFE.observe(elapsed)
            self.first_event = False
        if chunk.get("event") == "token" and self.first_token:
            TTFT.observe(elapsed)
            self.first_token = False
        if chunk.get("event") == "report":
            chunk["report"]["durationMs"] = round(elapsed * 1000)
            chunk["report"]["usage"] = usage()
        return chunk


def _error_event(failure: BaseException, request_id: str) -> dict[str, Any]:
    public = _public(failure)
    if not isinstance(failure, AppError):
        logger.error("supervisor stream failed", exc_info=failure)
    return {"event": "error", "message": public.message, "code": public.code,
            "requestId": request_id}  # fmt: skip


def _interrupted(exc: BaseException) -> str:
    if isinstance(exc, RunTimedOut):
        return "timed_out"
    if isinstance(exc, RunCancelled):
        return "cancelled"
    return "failed"


def _public(exc: BaseException) -> AppError:
    """What the caller sees: governed errors as they are, anything else without details."""
    if isinstance(exc, AppError):
        return exc
    if isinstance(exc, GraphRecursionError):
        return RunTimedOut("the run exceeded its step limit")
    return AppError("The analysis failed.")
