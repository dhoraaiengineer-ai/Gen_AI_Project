"""A2A server: the HTTP face of the in-process transport (docs/a2a-protocol.md).

``GET /.well-known/agent-card/{agent}`` describes an agent; ``POST /a2a/{agent}`` accepts a
request envelope and returns the response or error envelope. Both transports run the same
handlers, so behaviour is identical.

The envelope's ``context`` is **never trusted from the wire**: tenant, role and user are replaced
by the authenticated caller's (JWT), so an external client cannot act for another tenant or role.

Wire controls (ADR-051): a strict envelope schema (unknown fields refused), a payload size limit,
the timeout clamped to the platform maximum, the agent card's accepted roles, the agent
registry's kill switch, and no ``upstream`` results from outside: only the in-process supervisor
may hand one agent's findings to another (they reach model prompts).
"""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable

from src.a2a.client import A2ARecorder, InProcessTransport, NullA2ARecorder
from src.a2a.messages import A2AEnvelope, A2AErrorBody, AgentCard
from src.core.errors import NotFound

MAX_PAYLOAD_BYTES = 64 * 1024
MAX_TIMEOUT_MS = 60_000
SUPERVISOR_ONLY = ("upstream", "upstream_data")
Availability = Callable[[str, str], Awaitable[str | None]]  # (agent, tenant) -> denial


class A2AServer:
    def __init__(
        self,
        transport: InProcessTransport,
        recorder: A2ARecorder | None = None,
        availability: Availability | None = None,
    ) -> None:
        self.transport = transport
        self.recorder: A2ARecorder = recorder or NullA2ARecorder()
        self.availability = availability

    async def _refusal(self, agent: str, envelope: A2AEnvelope, tenant_id: str,
                       role: str) -> A2AErrorBody | None:  # fmt: skip
        card = self.card(agent)
        if envelope.target_agent != agent:
            return A2AErrorBody(
                code="invalid_request", message="target_agent does not match the URL"
            )
        if len(json.dumps(envelope.payload, default=str)) > MAX_PAYLOAD_BYTES:
            return A2AErrorBody(code="invalid_request", message="payload is too large")
        if card.accepts_roles and role not in card.accepts_roles:
            return A2AErrorBody(code="unauthorized", message=f"{agent} does not accept this role")
        if self.availability is not None:
            reason = await self.availability(agent, tenant_id)
            if reason is not None:
                return A2AErrorBody(code="unavailable", message=reason)
        return None

    def cards(self) -> list[AgentCard]:
        return sorted(self.transport.cards(), key=lambda c: c.name)

    def card(self, agent: str) -> AgentCard:
        card = self.transport.card(agent)
        if card is None:
            raise NotFound(f"agent {agent!r} not found")
        return card

    async def handle(
        self,
        agent: str,
        envelope: A2AEnvelope,
        *,
        tenant_id: str,
        role: str,
        user_id: str | None,
    ) -> A2AEnvelope:
        refusal = await self._refusal(agent, envelope, tenant_id, role)
        context = envelope.context.model_copy(
            update={"tenant_id": tenant_id, "role": role, "user_id": user_id, "upstream": []}
        )
        payload = {k: v for k, v in envelope.payload.items() if k not in SUPERVISOR_ONLY}
        request = envelope.model_copy(
            update={
                "target_agent": agent, "context": context, "type": "request", "error": None,
                "payload": payload, "timeout_ms": min(envelope.timeout_ms, MAX_TIMEOUT_MS),
            }
        )  # fmt: skip
        started = time.perf_counter()
        if refusal is not None:
            reply = request.fail(refusal)
        else:
            reply = await self.transport.deliver(request)
        await self.recorder.record(request, None)
        await self.recorder.record(reply, (time.perf_counter() - started) * 1000)
        return reply
