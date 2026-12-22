"""Keycloak access tokens and server-side tenant resolution (ADR-042, CLAUDE.md §13, MT-2, MT-12).

Covers invalid, expired, wrong-issuer, wrong-audience, wrong-type and wrong-client tokens; that
tenant and role come only from memberships (never from token claims or headers alone); explicit
tenant selection for multi-tenant users; and denial of suspended/revoked/foreign tenants.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from src.core.domain import Role
from src.core.errors import Forbidden, TenantSelectionRequired, Unauthorized
from src.core.request_context import current_context, require_context
from src.security.auth import JwtVerifier, TenantResolver, VerifiedToken, require_user

ISSUER = "http://127.0.0.1:8180/realms/auronexa"
NW = "0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01"
CT = "0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a02"
SUBJECT = "11111111-1111-1111-1111-111111111111"
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
EC_KEY = ec.generate_private_key(ec.SECP256R1())


# ---------------------------------------------------------------- token verification


def _verifier(key: Any = RSA_KEY) -> JwtVerifier:
    verifier = JwtVerifier(
        f"{ISSUER}/protocol/openid-connect/certs",
        ISSUER,
        audience="auronexa-api",
        allowed_clients=frozenset({"auronexa-web", "auronexa-dev-cli"}),
    )
    signing = SimpleNamespace(key=key.public_key())
    verifier._jwks = SimpleNamespace(get_signing_key_from_jwt=lambda token: signing)  # type: ignore[assignment]
    return verifier


def _token(alg: str = "RS256", key: Any = RSA_KEY, **overrides: Any) -> str:
    now = int(time.time())
    claims = {
        "sub": SUBJECT,
        "aud": ["auronexa-api", "account"],
        "iss": ISSUER,
        "iat": now,
        "exp": now + 300,
        "typ": "Bearer",
        "azp": "auronexa-web",
        "email": "risk@northwind.example.com",
        # Claims an attacker might hope to be trusted — all must be ignored:
        "tenant_id": CT,
        "realm_access": {"roles": ["admin"]},
        "app_metadata": {"app_role": "admin", "tenant_id": CT},
    } | overrides
    return jwt.encode(claims, key, algorithm=alg, headers={"kid": "k1"})


async def test_valid_access_token() -> None:
    token = await _verifier().verify(_token())
    assert token == VerifiedToken(ISSUER, SUBJECT, "auronexa-web", "risk@northwind.example.com")


async def test_es256_is_accepted() -> None:
    assert (await _verifier(EC_KEY).verify(_token(alg="ES256", key=EC_KEY))).subject == SUBJECT


async def test_small_clock_skew_is_tolerated() -> None:
    issued_ahead = int(time.time()) + 10
    assert (await _verifier().verify(_token(iat=issued_ahead, nbf=issued_ahead))).subject


@pytest.mark.parametrize(
    "overrides",
    [
        {"exp": int(time.time()) - 120},  # expired
        {"iss": "http://127.0.0.1:8180/realms/master"},  # wrong issuer (other realm)
        {"iss": "https://evil.example.com/realms/auronexa"},  # wrong issuer
        {"aud": "account"},  # wrong audience
        {"iat": int(time.time()) + 3600, "nbf": int(time.time()) + 3600},  # not yet valid
        {"typ": "ID"},  # an ID token, not an access token
        {"typ": "Refresh"},  # a refresh token
        {"azp": "some-other-client"},  # issued to a client this API does not accept
    ],
)
async def test_rejected_tokens(overrides: dict[str, Any]) -> None:
    with pytest.raises(Unauthorized):
        await _verifier().verify(_token(**overrides))


async def test_token_without_client_is_rejected() -> None:
    with pytest.raises(Unauthorized):
        await _verifier().verify(_token_without("azp"))


def _token_without(claim: str) -> str:
    now = int(time.time())
    claims = {"sub": SUBJECT, "aud": "auronexa-api", "iss": ISSUER, "iat": now, "exp": now + 300,
              "typ": "Bearer", "azp": "auronexa-web"}  # fmt: skip
    claims.pop(claim)
    return jwt.encode(claims, RSA_KEY, algorithm="RS256")


@pytest.mark.parametrize("claim", ["exp", "iat", "sub", "aud", "iss"])
async def test_required_claims(claim: str) -> None:
    with pytest.raises(Unauthorized):
        await _verifier().verify(_token_without(claim))


async def test_symmetric_and_none_algorithms_rejected() -> None:
    with pytest.raises(Unauthorized):
        await _verifier().verify(_token(alg="HS256", key="x" * 32))
    unsigned = jwt.encode({"sub": SUBJECT}, None, algorithm="none")
    with pytest.raises(Unauthorized):
        await _verifier().verify(unsigned)


async def test_token_signed_by_another_key_rejected() -> None:
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(Unauthorized):
        await _verifier().verify(_token(key=other))


async def test_garbage_is_rejected() -> None:
    with pytest.raises(Unauthorized):
        await _verifier().verify("not-a-jwt")


# ---------------------------------------------------------------- tenant resolution


@dataclass(frozen=True)
class FakeIdentity:
    user_id: str
    email: str | None
    status: str = "active"


@dataclass(frozen=True)
class FakeMembership:
    membership_id: str
    tenant_id: str
    role: str
    status: str = "active"
    tenant_status: str = "active"

    @property
    def usable(self) -> bool:
        return self.status == "active" and self.tenant_status == "active"


class FakeIdentities:
    def __init__(self, memberships: list[FakeMembership], status: str = "active") -> None:
        self.user = FakeIdentity("u-1", "risk@northwind.example.com", status)
        self._memberships = memberships

    async def find_identity(self, issuer: str, subject: str) -> FakeIdentity | None:
        return self.user if (issuer, subject) == (ISSUER, SUBJECT) else None

    async def memberships(self, user_id: str) -> list[FakeMembership]:
        return list(self._memberships) if user_id == self.user.user_id else []

    async def active_membership(self, user_id: str, tenant_id: str) -> FakeMembership | None:
        return next(
            (m for m in self._memberships if m.tenant_id == tenant_id and m.usable),
            None,
        )


TOKEN = VerifiedToken(ISSUER, SUBJECT, "auronexa-web", "risk@northwind.example.com")
NW_RISK = FakeMembership("m-1", NW, "risk_manager")
CT_VIEWER = FakeMembership("m-2", CT, "viewer")


async def test_role_and_tenant_come_from_the_membership() -> None:
    principal = await TenantResolver(FakeIdentities([NW_RISK])).resolve(TOKEN, None)
    assert principal.tenant_id == NW and principal.role == Role.RISK_MANAGER
    assert principal.user_id == "u-1" and principal.membership_id == "m-1"


async def test_unknown_identity_is_denied() -> None:
    stranger = VerifiedToken(ISSUER, "someone-else", "auronexa-web", None)
    with pytest.raises(Forbidden):
        await TenantResolver(FakeIdentities([NW_RISK])).resolve(stranger, None)


async def test_disabled_identity_is_denied() -> None:
    with pytest.raises(Forbidden):
        await TenantResolver(FakeIdentities([NW_RISK], status="disabled")).resolve(TOKEN, None)


async def test_no_usable_membership_is_denied() -> None:
    suspended = FakeMembership("m-1", NW, "risk_manager", status="suspended")
    offboarding = FakeMembership("m-2", CT, "viewer", tenant_status="offboarding")
    with pytest.raises(Forbidden):
        await TenantResolver(FakeIdentities([suspended, offboarding])).resolve(TOKEN, None)


async def test_multi_tenant_user_must_choose_explicitly() -> None:
    resolver = TenantResolver(FakeIdentities([NW_RISK, CT_VIEWER]))
    with pytest.raises(TenantSelectionRequired):
        await resolver.resolve(TOKEN, None)
    chosen = await resolver.resolve(TOKEN, CT)
    assert chosen.tenant_id == CT and chosen.role == Role.VIEWER


@pytest.mark.parametrize("requested", [CT, str(uuid.uuid4()), "not-a-uuid", "northwind"])
async def test_requested_tenant_outside_memberships_is_denied(requested: str) -> None:
    with pytest.raises(Forbidden, match="do not have access"):
        await TenantResolver(FakeIdentities([NW_RISK])).resolve(TOKEN, requested)


async def test_unknown_role_in_database_is_denied_not_defaulted() -> None:
    odd = FakeMembership("m-1", NW, "superuser")
    with pytest.raises(Forbidden):
        await TenantResolver(FakeIdentities([odd])).resolve(TOKEN, None)


# ---------------------------------------------------------------- the FastAPI dependency


def _request(token: str, memberships: list[FakeMembership], tenant: str | None = None) -> Any:
    container = SimpleNamespace(
        jwt_verifier=_verifier(), tenant_resolver=TenantResolver(FakeIdentities(memberships))
    )
    headers = {"authorization": f"Bearer {token}"}
    if tenant is not None:
        headers["x-tenant-id"] = tenant
    return SimpleNamespace(
        headers=headers, app=SimpleNamespace(state=SimpleNamespace(container=container))
    )


async def test_require_user_binds_trusted_context_for_the_request_only() -> None:
    gen = require_user(_request(_token(), [NW_RISK]))
    principal = await anext(gen)
    ctx = require_context()
    assert str(ctx.tenant_id) == NW == principal.tenant_id
    assert ctx.issuer == ISSUER and ctx.subject == SUBJECT
    assert ctx.roles == frozenset({"risk_manager"}) and ctx.membership_id == "m-1"
    with pytest.raises(StopAsyncIteration):
        await anext(gen)
    assert current_context() is None


async def test_browser_supplied_tenant_cannot_override_membership() -> None:
    # Token claims and the header both name Contoso; the caller is only a Northwind member.
    with pytest.raises(Forbidden):
        await anext(require_user(_request(_token(), [NW_RISK], tenant=CT)))


async def test_missing_or_malformed_bearer_is_unauthorized() -> None:
    request = _request(_token(), [NW_RISK])
    request.headers["authorization"] = "Basic abc"
    with pytest.raises(Unauthorized):
        await anext(require_user(request))


async def test_unconfigured_authentication_fails_closed() -> None:
    request = _request(_token(), [NW_RISK])
    request.app.state.container = SimpleNamespace(jwt_verifier=None, tenant_resolver=None)
    with pytest.raises(Unauthorized, match="not configured"):
        await anext(require_user(request))
