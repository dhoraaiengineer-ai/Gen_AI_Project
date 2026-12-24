"""LLM Gateway: tenant policy, budgets, cost ledger, data ceiling, no bypass (ADR-049)."""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from src.core.data_ceiling import allows, current_ceiling, data_ceiling, highest
from src.core.errors import Forbidden, ProviderError, QuotaExceeded, RateLimited
from src.core.kv import MemoryKV
from src.core.tenancy import tenant_scope
from src.data.repositories.model_registry import ModelEntry, ModelRegistry
from src.providers.llm import make_resilient
from src.providers.llm_gateway import LlmGateway, ModelNotAllowed, TenantLlmPolicy
from src.security.rbac import readable_ceiling

T1, T2 = "0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01", "0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a02"


class Ledger:
    def __init__(self, today: tuple[int, float] = (0, 0.0), fail: bool = False) -> None:
        self.rows: list[dict[str, Any]] = []
        self._today, self.fail = today, fail

    async def record(self, **row: Any) -> None:
        if self.fail:
            raise RuntimeError("db down")
        self.rows.append(row)

    async def today(self) -> tuple[int, float]:
        return self._today


def _gateway(policies: dict[str, tuple[dict[str, Any], dict[str, Any]]],
             ledger: Ledger | None = None) -> tuple[LlmGateway, MemoryKV, Ledger]:  # fmt: skip
    kv, ledger = MemoryKV(), ledger or Ledger()

    async def settings(tenant: str) -> tuple[dict[str, Any], dict[str, Any]]:
        return policies.get(tenant, ({}, {}))

    return LlmGateway(kv, settings, ledger), kv, ledger


# ---------------------------------------------------------------- policy and budgets
async def test_no_tenant_no_model_call() -> None:
    gateway, _, _ = _gateway({})
    with pytest.raises(Forbidden):
        await gateway.admit("euri:gpt-4.1-mini", "answer")


async def test_tenant_allowlist_narrows_models_per_tenant() -> None:
    gateway, _, _ = _gateway({T2: ({"allowed_models": ["euri:gpt-4.1-mini"]}, {})})
    with tenant_scope(T2):
        await gateway.admit("euri:gpt-4.1-mini", "answer")
        with pytest.raises(ModelNotAllowed):
            await gateway.admit("groq:openai/gpt-oss-120b", "answer")
    with tenant_scope(T1):  # no allowlist: every approved model
        await gateway.admit("groq:openai/gpt-oss-120b", "answer")


async def test_daily_token_budget_is_enforced_per_tenant() -> None:
    gateway, _, ledger = _gateway({T1: ({}, {"llm_daily_tokens": 1_000})})
    with tenant_scope(T1):
        await gateway.admit("euri:m", "answer")
        await gateway.account("euri:m", "answer", tokens_in=700, tokens_out=300, cost_usd=0.001,
                              latency_ms=5, status="ok")  # fmt: skip
        with pytest.raises(QuotaExceeded, match="token budget"):
            await gateway.admit("euri:m", "answer")
    with tenant_scope(T2):  # another tenant's budget is untouched
        await gateway.admit("euri:m", "answer")
    assert ledger.rows[0]["tokens_in"] == 700 and ledger.rows[0]["purpose"] == "answer"


async def test_daily_cost_budget_is_enforced() -> None:
    gateway, _, _ = _gateway({T1: ({}, {"llm_daily_cost_usd": 0.01})})
    with tenant_scope(T1):
        await gateway.account("euri:m", "agent", tokens_in=1, tokens_out=1, cost_usd=0.02,
                              latency_ms=1, status="ok")  # fmt: skip
        with pytest.raises(QuotaExceeded, match="cost budget"):
            await gateway.admit("euri:m", "agent")


async def test_request_rate_per_minute() -> None:
    gateway, _, _ = _gateway({T1: ({}, {"llm_requests_per_minute": 2})})
    with tenant_scope(T1):
        await gateway.admit("euri:m", "answer")
        await gateway.admit("euri:m", "answer")
        with pytest.raises(RateLimited):
            await gateway.admit("euri:m", "answer")


async def test_lost_counters_are_rebuilt_from_the_ledger() -> None:
    """A Redis restart must not reset a tenant's spend for the day."""
    gateway, _, _ = _gateway({T1: ({}, {"llm_daily_tokens": 1_000})}, Ledger(today=(5_000, 1.0)))
    with tenant_scope(T1), pytest.raises(QuotaExceeded):
        await gateway.admit("euri:m", "answer")


async def test_accounting_never_fails_an_answer() -> None:
    gateway, _, _ = _gateway({}, Ledger(fail=True))
    with tenant_scope(T1):
        await gateway.account("euri:m", "answer", tokens_in=1, tokens_out=1, cost_usd=0.0,
                              latency_ms=1, status="ok")  # fmt: skip


def test_policy_parsing_ignores_bad_values() -> None:
    bad_limits = {"llm_daily_tokens": -5, "llm_daily_cost_usd": "x"}
    p = TenantLlmPolicy.from_settings({"allowed_models": ["a:b"]}, bad_limits)
    assert p.allowed_models == {"a:b"} and p.daily_tokens is None and p.daily_cost_usd is None


# ---------------------------------------------------------------- no bypass
FakeResilient = make_resilient(FakeListChatModel)


async def test_every_async_call_is_admitted_and_accounted() -> None:
    gateway, _, ledger = _gateway({T1: ({"allowed_models": ["fake:m"]}, {})})
    model = FakeResilient(responses=["hello"], resilience_key="fake:m", gateway=gateway,
                          purpose="answer")  # fmt: skip
    with tenant_scope(T1):
        assert (await model.ainvoke("hi")).content == "hello"
    assert [(r["model"], r["purpose"], r["status"]) for r in ledger.rows] == [
        ("fake:m", "answer", "ok")
    ]
    other = FakeResilient(responses=["x"], resilience_key="fake:other", gateway=gateway)
    with tenant_scope(T1), pytest.raises(ModelNotAllowed):
        await other.ainvoke("hi")


def test_synchronous_calls_cannot_bypass_the_gateway() -> None:
    gateway, _, _ = _gateway({})
    model = FakeResilient(responses=["x"], resilience_key="fake:m", gateway=gateway)
    with pytest.raises(ProviderError, match="bypass"):
        model.invoke("hi")


# ---------------------------------------------------------------- data ceiling
def _entry(key: str, max_classification: str) -> ModelEntry:
    provider, _, model = key.partition(":")
    return ModelEntry(provider, model, "v", frozenset({"answer"}), "external",
                      max_classification, "approved")  # fmt: skip


def test_confidential_context_never_reaches_a_model_cleared_for_internal() -> None:
    registry = ModelRegistry.static([_entry("anthropic:claude", "internal"),
                                     _entry("euri:gpt", "confidential")])  # fmt: skip
    assert registry.denial("anthropic:claude", "answer") is None  # default: internal data
    with data_ceiling("confidential"):
        assert "at most internal" in (registry.denial("anthropic:claude", "answer") or "")
        assert registry.denial("euri:gpt", "answer") is None


def test_ceilings_only_rise_and_unknown_labels_fail_closed() -> None:
    with data_ceiling("restricted"), data_ceiling("public"):
        assert current_ceiling() == "restricted"
    assert current_ceiling() == "internal"
    assert highest(["public", "confidential", "internal"]) == "confidential"
    assert not allows("confidential", "top-secret")


def test_run_ceiling_follows_what_the_role_may_read() -> None:
    assert readable_ceiling("compliance_officer") == "confidential"
    assert readable_ceiling("analyst") == "internal"
    assert readable_ceiling("not-a-role") == "public"
