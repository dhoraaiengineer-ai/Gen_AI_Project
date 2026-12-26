"""LLM Gateway: tenant model policy, quotas and cost attribution for every model call (ADR-049).

Every chat model the platform builds carries this gateway, and its async generation and
streaming paths call ``admit`` before the provider request and ``account`` after it, so no model
call can skip it. Together with the model registry (approved models, data ceiling) this is the
single LLM Gateway of ``CLAUDE.md`` capability 10:

* **Tenant scope.** A call without a tenant in context is refused (fail closed).
* **Tenant allowlist.** ``tenant_settings.model_policy.allowed_models`` narrows the approved
  models for that tenant (a tenant can never widen platform policy).
* **Budgets.** Daily tokens, daily estimated cost (UTC day) and requests per minute from
  ``tenant_settings.limits``. Counters live in the shared key-value store; when a day counter is
  missing (Redis restart, new instance) it is rebuilt from the durable ledger first.
* **Cost attribution.** Every outcome is written to ``llm_usage`` with tenant, user, request,
  model, purpose, tokens, estimated cost and latency. Prompts and completions are never stored
  (minimization); keys never leave the provider adapters.

Refusals raise ``AppError`` subclasses, so model fallback chains try the next model and callers
keep their deterministic fallbacks.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from src.core.context import request_id_var
from src.core.errors import Forbidden, ProviderUnavailable, QuotaExceeded, RateLimited
from src.core.metrics import GATEWAY_REFUSALS
from src.core.ports import KeyValueStore
from src.core.request_context import current_context
from src.core.tenancy import current_tenant

logger = logging.getLogger(__name__)

MICRO = 1_000_000  # cost counters are integer micro-USD
DAY_TTL = 2 * 86_400
MINUTE_TTL = 120


class ModelNotAllowed(ProviderUnavailable):
    """The tenant's model policy does not allow this (approved) model."""

    code = "model_not_allowed"


@dataclass(frozen=True)
class TenantLlmPolicy:
    allowed_models: frozenset[str] = frozenset()  # empty = every approved model
    daily_tokens: int | None = None
    daily_cost_usd: float | None = None
    requests_per_minute: int | None = None

    @classmethod
    def from_settings(cls, model_policy: dict[str, Any], limits: dict[str, Any]) -> TenantLlmPolicy:
        def number(name: str) -> float | None:
            value = limits.get(name)
            return float(value) if isinstance(value, int | float) and value >= 0 else None

        tokens, rpm = number("llm_daily_tokens"), number("llm_requests_per_minute")
        return cls(
            allowed_models=frozenset(str(m) for m in model_policy.get("allowed_models") or ()),
            daily_tokens=int(tokens) if tokens is not None else None,
            daily_cost_usd=number("llm_daily_cost_usd"),
            requests_per_minute=int(rpm) if rpm is not None else None,
        )


SettingsLoader = Callable[[str], Awaitable[tuple[dict[str, Any], dict[str, Any]]]]


class UsageLedger(Protocol):
    async def record(
        self,
        *,
        model: str,
        purpose: str,
        tokens_in: int,
        tokens_out: int,
        cost_usd: float,
        latency_ms: int | None,
        status: str,
        request_id: str | None,
        user_id: str | None,
    ) -> None: ...

    async def today(self) -> tuple[int, float]: ...


def _day() -> str:
    return datetime.now(UTC).strftime("%Y%m%d")


class LlmGateway:
    def __init__(
        self,
        kv: KeyValueStore,
        settings: SettingsLoader,
        ledger: UsageLedger | None,
        *,
        policy_ttl_seconds: float = 30.0,
    ) -> None:
        self.kv, self.settings, self.ledger = kv, settings, ledger
        self.policy_ttl_seconds = policy_ttl_seconds
        self._policies: dict[str, tuple[float, TenantLlmPolicy]] = {}

    # ------------------------------------------------------------------ policy
    @staticmethod
    def _tenant() -> str:
        tenant = current_tenant()
        if tenant is None:
            raise Forbidden("model calls need a tenant in context")
        return str(tenant)

    async def policy(self, tenant: str) -> TenantLlmPolicy:
        cached = self._policies.get(tenant)
        now = time.monotonic()
        if cached and cached[0] > now:
            return cached[1]
        policy = TenantLlmPolicy.from_settings(*await self.settings(tenant))
        self._policies[tenant] = (now + self.policy_ttl_seconds, policy)
        return policy

    # ------------------------------------------------------------------ counters
    async def _day_totals(self, tenant: str) -> tuple[int, int]:
        """(tokens, micro-USD) today; rebuilt from the ledger when the counters are gone."""
        day = _day()
        tokens_key, cost_key = f"llm:tok:{tenant}:{day}", f"llm:usd:{tenant}:{day}"
        tokens, cost = await self.kv.get(tokens_key), await self.kv.get(cost_key)
        if tokens is not None and cost is not None:
            return int(tokens), int(cost)
        used_tokens, used_cost = await self.ledger.today() if self.ledger else (0, 0.0)
        micro = round(used_cost * MICRO)
        await self.kv.set(tokens_key, str(used_tokens), DAY_TTL)
        await self.kv.set(cost_key, str(micro), DAY_TTL)
        return used_tokens, micro

    async def admit(self, model_key: str, purpose: str) -> None:
        """Refuse before the provider is called: tenant policy, daily budgets, rate."""
        tenant = self._tenant()
        policy = await self.policy(tenant)
        if policy.allowed_models and model_key not in policy.allowed_models:
            GATEWAY_REFUSALS.labels(reason="model_not_allowed").inc()
            raise ModelNotAllowed(f"model {model_key} is not allowed for this tenant")
        if policy.daily_tokens is not None or policy.daily_cost_usd is not None:
            tokens, micro = await self._day_totals(tenant)
            if policy.daily_tokens is not None and tokens >= policy.daily_tokens:
                GATEWAY_REFUSALS.labels(reason="daily_tokens").inc()
                raise QuotaExceeded("the tenant's daily LLM token budget is used up",
                                    retry_after=_seconds_to_midnight())  # fmt: skip
            if policy.daily_cost_usd is not None and micro >= policy.daily_cost_usd * MICRO:
                GATEWAY_REFUSALS.labels(reason="daily_cost").inc()
                raise QuotaExceeded("the tenant's daily LLM cost budget is used up",
                                    retry_after=_seconds_to_midnight())  # fmt: skip
        if policy.requests_per_minute is not None:
            minute = int(time.time() // 60)
            count = await self.kv.incr(f"llm:rpm:{tenant}:{minute}", MINUTE_TTL)
            if count > policy.requests_per_minute:
                GATEWAY_REFUSALS.labels(reason="rate").inc()
                raise RateLimited("the tenant's LLM request rate is exceeded",
                                  retry_after=60 - time.time() % 60)  # fmt: skip

    async def account(
        self,
        model_key: str,
        purpose: str,
        *,
        tokens_in: int,
        tokens_out: int,
        cost_usd: float,
        latency_ms: int | None,
        status: str,
    ) -> None:
        """Record one call's outcome. Never raises: accounting must not fail an answer."""
        tenant = current_tenant()
        if tenant is None:
            return
        try:
            day = _day()
            if tokens_in or tokens_out:
                await self.kv.incr(f"llm:tok:{tenant}:{day}", DAY_TTL, tokens_in + tokens_out)
            if cost_usd:
                await self.kv.incr(f"llm:usd:{tenant}:{day}", DAY_TTL, round(cost_usd * MICRO))
            if self.ledger is not None:
                ctx = current_context()
                await self.ledger.record(
                    model=model_key, purpose=purpose, tokens_in=tokens_in, tokens_out=tokens_out,
                    cost_usd=cost_usd, latency_ms=latency_ms, status=status,
                    request_id=request_id_var.get(), user_id=ctx.user_id if ctx else None,
                )  # fmt: skip
        except Exception:
            logger.exception("llm usage not recorded", extra={"model": model_key})


def _seconds_to_midnight() -> float:
    now = datetime.now(UTC)
    return 86_400 - (now.hour * 3600 + now.minute * 60 + now.second)
