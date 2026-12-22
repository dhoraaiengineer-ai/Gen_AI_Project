"""OPA policy decision point adapter (ADR-043).

``POST {OPA_URL}/v1/data/auronexa/authz/decision`` with ``{"input": ...}``. A timeout, a
transport error, a non-200 answer, an undefined decision or a malformed result all raise
``PolicyUnavailable`` — the caller denies. OPA's own HTTP API only accepts decision queries
(``infrastructure/opa/system``), so this client cannot be used to change policy.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from src.core.errors import PolicyUnavailable
from src.core.metrics import POLICY_DECISIONS, POLICY_LATENCY
from src.policies.pdp import PolicyDecision

logger = logging.getLogger(__name__)

DECISION_PATH = "/v1/data/auronexa/authz/decision"


class OpaPdp:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 2.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=timeout, transport=transport
        )

    async def decide(self, policy_input: dict[str, Any]) -> PolicyDecision:
        started = time.perf_counter()
        try:
            response = await self._client.post(DECISION_PATH, json={"input": policy_input})
            if response.status_code != 200:
                raise PolicyUnavailable(f"policy engine answered HTTP {response.status_code}")
            body = response.json()
            if "result" not in body:  # undefined decision: never treat as allow
                raise PolicyUnavailable("policy decision is undefined")
            decision = PolicyDecision.from_result(body["result"])
        except PolicyUnavailable:
            POLICY_DECISIONS.labels(outcome="unavailable").inc()
            raise
        except (httpx.HTTPError, ValueError) as exc:
            POLICY_DECISIONS.labels(outcome="unavailable").inc()
            logger.warning("policy engine unavailable", extra={"error": type(exc).__name__})
            raise PolicyUnavailable("policy engine unavailable") from exc
        finally:
            POLICY_LATENCY.observe(time.perf_counter() - started)
        POLICY_DECISIONS.labels(outcome="allow" if decision.allow else "deny").inc()
        return decision

    async def aclose(self) -> None:
        await self._client.aclose()
