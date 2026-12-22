"""Trusted, immutable request context (CLAUDE.md MT-2, ADR-041).

A ``RequestContext`` is built **once per request, only by the authentication layer**, after the
identity token has been verified and the active tenant resolved from a trusted source. Nothing
from the browser (tenant id, role, user id, agent id) is copied in unverified. Code reads it with
:func:`require_context`; it never builds or modifies one.

Phase 3 fills it from the legacy Supabase verifier; Phase 4 replaces the source with Keycloak +
``tenant_memberships`` through a :class:`ContextResolver`, without changing readers.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Protocol

from src.core.errors import Forbidden


@dataclass(frozen=True, slots=True)
class RequestContext:
    tenant_id: uuid.UUID
    user_id: str  # application user id (Phase 4: app_users.id)
    subject: str  # identity-provider subject
    issuer: str  # identity-provider issuer, e.g. the Keycloak realm URL
    roles: frozenset[str]
    membership_id: str | None = None  # tenant_memberships.id once Phase 4 resolves it
    request_id: str | None = None
    trace_id: str | None = None
    agent_id: str | None = None  # set only for verified agent identities (Phase 4)
    attributes: Mapping[str, str] = field(default_factory=dict)  # ABAC inputs, read-only

    def __post_init__(self) -> None:
        if not isinstance(self.tenant_id, uuid.UUID):
            raise TypeError("tenant_id must be a UUID")
        if not (self.user_id and self.subject and self.issuer):
            raise ValueError("user_id, subject and issuer are required")
        # Freeze the mapping too: a private copy behind a read-only view.
        object.__setattr__(self, "attributes", MappingProxyType(dict(self.attributes)))

    def has_role(self, role: str) -> bool:
        return role in self.roles


class ContextResolver(Protocol):
    """Turns verified identity claims plus a requested tenant into a trusted context.

    Implementations must verify membership server-side and fail closed (raise) when the tenant
    is missing, suspended or not a tenant the subject belongs to.
    """

    async def resolve(
        self, claims: Mapping[str, Any], requested_tenant: str | None, request_id: str | None
    ) -> RequestContext: ...


_current: ContextVar[RequestContext | None] = ContextVar("request_context", default=None)


def current_context() -> RequestContext | None:
    return _current.get()


def require_context() -> RequestContext:
    ctx = _current.get()
    if ctx is None:
        raise Forbidden("no trusted request context")
    return ctx


@contextmanager
def bound_context(ctx: RequestContext) -> Iterator[RequestContext]:
    """Bind ``ctx`` for the duration of a block (the auth dependency, system jobs, tests)."""
    token = _current.set(ctx)
    try:
        yield ctx
    finally:
        _current.reset(token)
