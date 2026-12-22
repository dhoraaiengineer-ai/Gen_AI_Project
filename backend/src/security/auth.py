"""Keycloak authentication, trusted tenant resolution and the FastAPI auth dependencies (ADR-042).

* Access tokens are verified against the realm's JWKS — **RS256/ES256 only** — with issuer,
  audience (``auronexa-api``), expiry and issued-at enforced, ``typ == "Bearer"`` (no ID or
  refresh tokens) and an allowed ``azp`` client.
* The identity is (issuer, subject). Tenant and role come **only** from the server-side
  ``tenant_memberships`` table (CLAUDE.md MT-2): roles, groups or tenant ids inside the token
  grant nothing.
* A caller with several usable memberships must choose one with ``X-Tenant-Id`` on every
  request (409 ``tenant_selection_required`` otherwise). The header is verified against the
  caller's memberships, never trusted; an unknown or foreign tenant gets the same 403 as a
  revoked one, so tenant existence is not revealed.
* Suspended or revoked memberships, disabled identities and non-active tenants are denied on the
  next request, even while the token is still valid.
* ``require_user`` binds the tenant scope and the trusted ``RequestContext``; every route declares
  it (or ``require_permission`` / ``require_role``), or ``require_identity`` for the few routes
  that work before a tenant is chosen. Enforced by the architecture test.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Annotated, Any, Protocol

import jwt
from fastapi import Depends, Request
from jwt import PyJWKClient

from src.core.context import request_id_var, trace_id_var, user_id_var
from src.core.domain import Role
from src.core.errors import Forbidden, PolicyUnavailable, TenantSelectionRequired, Unauthorized
from src.core.metrics import AUTH_FAILURES
from src.core.request_context import RequestContext, bound_context
from src.core.tenancy import reset_tenant, set_tenant
from src.policies.pdp import PolicyDecisionPoint, Resource, decision_input
from src.security.audit import AuditEvent
from src.security.rbac import has_permission

logger = logging.getLogger(__name__)

ALLOWED_ALGORITHMS = ["RS256", "ES256"]
CLOCK_SKEW_SECONDS = 30  # tolerate small clock differences (iat/nbf/exp) between hosts
TENANT_HEADER = "x-tenant-id"
NO_ACCESS = "you do not have access to this tenant"


@dataclass(frozen=True)
class VerifiedToken:
    issuer: str
    subject: str
    client: str
    email: str | None


@dataclass(frozen=True)
class Principal:
    user_id: str  # app_users.id
    email: str | None
    role: Role  # from the membership, never from the token
    tenant_id: str
    membership_id: str | None = None

    def can(self, permission: str) -> bool:
        return has_permission(self.role, permission)


class JwtVerifier:
    """Verifies Keycloak access tokens for one realm."""

    def __init__(
        self,
        jwks_url: str,
        issuer: str,
        audience: str = "auronexa-api",
        allowed_clients: frozenset[str] = frozenset(),
    ) -> None:
        self._jwks = PyJWKClient(jwks_url, cache_keys=True, lifespan=600, timeout=10)
        self.issuer = issuer
        self.audience = audience
        self.allowed_clients = allowed_clients

    async def verify(self, token: str) -> VerifiedToken:
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") not in ALLOWED_ALGORITHMS:
                raise Unauthorized("unsupported token algorithm")
            key = await asyncio.to_thread(self._jwks.get_signing_key_from_jwt, token)
            claims: dict[str, Any] = jwt.decode(
                token,
                key.key,
                algorithms=ALLOWED_ALGORITHMS,
                audience=self.audience,
                issuer=self.issuer,
                leeway=CLOCK_SKEW_SECONDS,
                options={"require": ["exp", "iat", "sub", "aud", "iss"]},
            )
        except Unauthorized:
            AUTH_FAILURES.labels(reason="algorithm").inc()
            raise
        except jwt.ExpiredSignatureError as exc:
            AUTH_FAILURES.labels(reason="expired").inc()
            raise Unauthorized("token expired") from exc
        except (jwt.PyJWTError, ValueError) as exc:
            AUTH_FAILURES.labels(reason="invalid").inc()
            raise Unauthorized("invalid token") from exc
        if str(claims.get("typ", "")).lower() != "bearer":
            AUTH_FAILURES.labels(reason="token_type").inc()
            raise Unauthorized("not an access token")
        client = str(claims.get("azp") or "")
        if client not in self.allowed_clients:
            AUTH_FAILURES.labels(reason="client").inc()
            raise Unauthorized("token was issued to a client this API does not accept")
        email = claims.get("email")
        return VerifiedToken(
            issuer=str(claims["iss"]),
            subject=str(claims["sub"]),
            client=client,
            email=str(email) if email else None,
        )


class IdentityLookup(Protocol):
    """The slice of ``IdentityRepository`` the resolver needs (fakes in unit tests)."""

    async def find_identity(self, issuer: str, subject: str) -> Any: ...

    async def memberships(self, user_id: str) -> list[Any]: ...

    async def active_membership(self, user_id: str, tenant_id: str) -> Any: ...


class TenantResolver:
    """Maps a verified token plus an optional tenant choice to a trusted principal."""

    def __init__(self, identities: IdentityLookup) -> None:
        self.identities = identities

    async def identity(self, token: VerifiedToken) -> Any:
        found = await self.identities.find_identity(token.issuer, token.subject)
        if found is None or found.status != "active":
            AUTH_FAILURES.labels(reason="no_identity").inc()
            raise Forbidden("your account has no access to this platform")
        return found

    async def resolve(self, token: VerifiedToken, requested_tenant: str | None) -> Principal:
        identity = await self.identity(token)
        if requested_tenant:
            try:
                tenant = str(uuid.UUID(requested_tenant.strip()))
            except ValueError as exc:
                AUTH_FAILURES.labels(reason="tenant").inc()
                raise Forbidden(NO_ACCESS) from exc
            membership = await self.identities.active_membership(identity.user_id, tenant)
        else:
            usable = [m for m in await self.identities.memberships(identity.user_id) if m.usable]
            if len(usable) > 1:
                raise TenantSelectionRequired(
                    "you belong to several tenants: choose one with the X-Tenant-Id header",
                    details={"tenants": [m.tenant_id for m in usable]},
                )
            membership = usable[0] if usable else None
        if membership is None:
            AUTH_FAILURES.labels(reason="tenant").inc()
            raise Forbidden(NO_ACCESS)
        try:
            role = Role(membership.role)
        except ValueError as exc:  # unknown role in the database: deny, never default upward
            raise Forbidden(NO_ACCESS) from exc
        return Principal(
            user_id=identity.user_id,
            email=identity.email or token.email,
            role=role,
            tenant_id=membership.tenant_id,
            membership_id=membership.membership_id,
        )


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        AUTH_FAILURES.labels(reason="missing").inc()
        raise Unauthorized("missing bearer token")
    return token.strip()


def _auth_parts(request: Request) -> tuple[JwtVerifier, TenantResolver]:
    container = request.app.state.container
    verifier: JwtVerifier | None = getattr(container, "jwt_verifier", None)
    resolver: TenantResolver | None = getattr(container, "tenant_resolver", None)
    if verifier is None or resolver is None:
        raise Unauthorized("authentication is not configured")  # fail closed
    return verifier, resolver


async def require_identity(request: Request) -> Any:
    """A verified, active identity — no tenant yet (tenant picker only)."""
    verifier, resolver = _auth_parts(request)
    return await resolver.identity(await verifier.verify(_bearer(request)))


async def require_user(request: Request) -> AsyncIterator[Principal]:
    """Authenticate the caller, resolve the tenant server-side and bind the request scope."""
    verifier, resolver = _auth_parts(request)
    token = await verifier.verify(_bearer(request))
    principal = await resolver.resolve(token, request.headers.get(TENANT_HEADER))
    ctx = RequestContext(
        tenant_id=uuid.UUID(principal.tenant_id),
        user_id=principal.user_id,
        subject=token.subject,
        issuer=token.issuer,
        roles=frozenset({principal.role.value}),
        membership_id=principal.membership_id,
        request_id=request_id_var.get(),
        trace_id=trace_id_var.get(),
    )
    tenant_token = set_tenant(principal.tenant_id)
    user_token = user_id_var.set(principal.user_id)
    try:
        with bound_context(ctx):
            yield principal
    finally:
        user_id_var.reset(user_token)
        reset_tenant(tenant_token)


CurrentUser = Annotated[Principal, Depends(require_user)]


def require_role(*roles: Role) -> Callable[..., Any]:
    """Dependency: the caller must have one of ``roles``."""

    async def dependency(principal: CurrentUser) -> Principal:
        if principal.role not in roles:
            raise Forbidden("your role cannot use this endpoint")
        return principal

    dependency.required_role = roles  # type: ignore[attr-defined]  # marker for the architecture test
    return dependency


def require_permission(*permissions: str) -> Callable[..., Any]:
    """Dependency (request PEP, ADR-043): the policy decision point must allow one of
    ``permissions`` for the caller. Denials are audited with reasons and policy version; an
    unreachable or malformed PDP raises ``PolicyUnavailable`` (503) — never an allow."""

    async def dependency(request: Request, principal: CurrentUser) -> Principal:
        container = request.app.state.container
        pdp: PolicyDecisionPoint | None = getattr(container, "pdp", None)
        if pdp is None:
            raise PolicyUnavailable("policy decision point is not configured")
        decision = None
        for permission in permissions:
            decision = await pdp.decide(
                decision_input(
                    action=permission,
                    tenant_id=principal.tenant_id,
                    roles=[principal.role.value],
                    user_id=principal.user_id,
                    tenant_status="active",  # just verified through the membership
                )
            )
            if decision.allow:
                return principal
        await _audit_denial(container, principal, permissions, decision)
        raise Forbidden(f"your role lacks the {' or '.join(map(repr, permissions))} permission")

    dependency.required_role = permissions  # type: ignore[attr-defined]
    return dependency


async def authorize(
    container: Any, principal: Principal, action: str, resource: Resource | None = None
) -> None:
    """Resource-level PEP (ADR-043/044): ask the PDP about ``action`` on ``resource`` (e.g. a
    document and its classification). Raises Forbidden (audited) or PolicyUnavailable."""
    pdp: PolicyDecisionPoint | None = getattr(container, "pdp", None)
    if pdp is None:
        raise PolicyUnavailable("policy decision point is not configured")
    decision = await pdp.decide(
        decision_input(
            action=action,
            tenant_id=principal.tenant_id,
            roles=[principal.role.value],
            user_id=principal.user_id,
            tenant_status="active",
            resource=resource,
        )
    )
    if not decision.allow:
        await _audit_denial(container, principal, (action,), decision)
        raise Forbidden("; ".join(decision.reasons) or "not allowed")


async def _audit_denial(
    container: Any, principal: Principal, permissions: tuple[str, ...], decision: Any
) -> None:
    audit = getattr(container, "audit", None)
    if audit is None:
        return
    await audit.record(
        AuditEvent(
            action="policy.decision",
            decision="deny",
            reason="; ".join(decision.reasons)[:500] if decision else "denied",
            resource=f"permission:{'|'.join(permissions)}"[:120],
            user_id=principal.user_id,
            user_role=principal.role.value,
            details={"policy_version": decision.policy_version if decision else None},
        )
    )
