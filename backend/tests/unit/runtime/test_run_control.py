"""Supervisor runs under governance: kill switch, wall-clock and step budgets, cancellation from
another instance, outcome records and checkpoint retention (ADR-048, capability 9)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

from src.core.errors import RunCancelled, RuntimeDisabled, RunTimedOut
from src.core.kv import MemoryKV
from src.core.tenancy import tenant_scope
from src.orchestration.control import RunControl, cancel_key
from src.orchestration.runner import Caller, SupervisorRunner
from tests.agents.test_stage7_agents import PM, FakeApprovals
from tests.agents.test_supervisor_graph import TENANT, FakeTools, make_runner

CALLER = Caller(tenant_id=TENANT, role="analyst", user_id="u-1")


class Store:
    """In-memory ``RunStore``."""

    def __init__(self) -> None:
        self.runs: list[dict[str, Any]] = []
        self.ended: dict[str, dict[str, Any]] = {}

    async def started(self, **kw: Any) -> None:
        self.runs.append(kw)

    async def finished(self, thread_id: str, **kw: Any) -> None:
        self.ended[thread_id] = kw


class S(TypedDict, total=False):
    report: dict[str, Any]
    n: int


def _graph(node: Any, checkpointer: Any = None, loop: bool = False) -> Any:
    g = StateGraph(S)
    g.add_node("work", node)
    g.add_edge(START, "work")
    if loop:
        g.add_conditional_edges("work", lambda s: "work", ["work"])
    else:
        g.add_edge("work", END)
    return g.compile(checkpointer=checkpointer)


async def _slow(state: S) -> dict[str, Any]:
    await asyncio.sleep(30)
    return {"report": {}}


def _runner(graph: Any, **control: Any) -> tuple[SupervisorRunner, Store, MemoryKV]:
    store, kv = Store(), MemoryKV()
    ctl = RunControl(kv=kv, store=store, poll_seconds=0.02, **control)  # type: ignore[arg-type]
    return SupervisorRunner(graph, control=ctl), store, kv


# ---------------------------------------------------------------- kill switch
async def test_disabled_runtime_refuses_before_any_work() -> None:
    calls: list[str] = []

    async def node(state: S) -> dict[str, Any]:
        calls.append("ran")
        return {"report": {}}

    async def suspended(tenant: str) -> str | None:
        return "agent 'supervisor' is suspended"

    runner, store, _ = _runner(_graph(node), availability=suspended)
    with pytest.raises(RuntimeDisabled, match="suspended"):
        await runner.run("q", CALLER)
    assert calls == [] and store.runs == []


# ---------------------------------------------------------------- budgets
async def test_wall_clock_budget_stops_the_run_and_records_it() -> None:
    runner, store, _ = _runner(_graph(_slow), timeout_seconds=0.2)
    with pytest.raises(RunTimedOut):
        await runner.run("q", CALLER)
    (thread,) = store.ended
    assert store.ended[thread]["status"] == "timed_out"


async def test_step_limit_stops_a_looping_graph() -> None:
    async def again(state: S) -> dict[str, Any]:
        return {"n": state.get("n", 0) + 1}

    runner, store, _ = _runner(_graph(again, loop=True), max_steps=10)
    with pytest.raises(RunTimedOut, match="step limit"):
        await runner.run("q", CALLER)
    assert next(iter(store.ended.values()))["status"] == "failed"


# ---------------------------------------------------------------- cancellation
async def test_cancel_flag_set_by_another_instance_stops_the_run() -> None:
    runner, store, kv = _runner(_graph(_slow), timeout_seconds=30)
    task = asyncio.create_task(runner.run("q", CALLER))
    for _ in range(500):  # bounded: a regression fails instead of hanging
        if store.runs:
            break
        await asyncio.sleep(0.01)
    other_instance = RunControl(kv=kv)
    await other_instance.request_cancel(TENANT, store.runs[0]["thread_id"])
    with pytest.raises(RunCancelled):
        await task
    assert store.ended[store.runs[0]["thread_id"]]["status"] == "cancelled"


async def test_cancel_flags_are_per_tenant_and_thread() -> None:
    assert cancel_key("t1", "run_a") != cancel_key("t2", "run_a")


async def test_stream_reports_cancellation_as_an_error_event() -> None:
    runner, store, kv = _runner(_graph(_slow), timeout_seconds=30)
    events: list[dict[str, Any]] = []

    async def consume() -> None:
        async for event in runner.stream("q", CALLER):
            events.append(event)
            if event["event"] == "start":
                await kv.set(cancel_key(TENANT, store.runs[0]["thread_id"]), "1", 60)

    await asyncio.wait_for(consume(), timeout=10)
    assert [e["event"] for e in events] == ["start", "error", "done"]
    assert events[1]["code"] == "run_cancelled"


# ---------------------------------------------------------------- records and retention
async def test_finished_run_is_recorded_and_its_checkpoints_deleted() -> None:
    saver = InMemorySaver()

    async def node(state: S) -> dict[str, Any]:
        return {"report": {"ok": True}}

    runner, store, _ = _runner(_graph(node, checkpointer=saver))
    with tenant_scope(TENANT):
        report = await runner.run("q", CALLER)
    (thread,) = store.ended
    assert report["ok"] is True and store.ended[thread]["status"] == "completed"
    assert store.runs[0]["thread_id"] == thread and thread.startswith("run_")
    assert await saver.aget_tuple({"configurable": {"thread_id": thread}}) is None


async def test_paused_run_keeps_its_checkpoint_until_decided() -> None:
    approvals, saver = FakeApprovals(), InMemorySaver()
    runner, _ = make_runner(FakeTools(), approvals=approvals, checkpointer=saver)
    store = Store()
    runner.control = RunControl(store=store)  # type: ignore[arg-type]
    report = await runner.run("Propose a rebalance for Portfolio A", PM)
    thread = approvals.items[report["approval"]["approvalId"]]["threadId"]
    assert store.ended[thread]["status"] == "paused"
    assert await saver.aget_tuple({"configurable": {"thread_id": thread}}) is not None
    await runner.resume(thread, {"approve": False, "decidedBy": "u-cco"}, tenant_id=TENANT)
    assert store.ended[thread]["status"] == "completed"
    assert await saver.aget_tuple({"configurable": {"thread_id": thread}}) is None
