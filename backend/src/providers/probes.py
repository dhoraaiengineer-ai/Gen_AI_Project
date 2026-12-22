"""Readiness probes for the governance services (OPA, Keycloak, Vault).

Each probe is an unauthenticated GET of a public health/metadata endpoint: no credentials are
sent and nothing from the response is returned to callers. A probe raises on any failure, so
``/health/ready`` reports the service ``unavailable`` and the API is not ready (fail closed,
CLAUDE.md §3.11).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import httpx

Probe = Callable[[], Awaitable[None]]

TIMEOUT_SECONDS = 2.0


Transport = httpx.AsyncBaseTransport | None  # tests pass httpx.MockTransport


def _get_ok(url: str, transport: Transport) -> Probe:
    async def probe() -> None:
        async with httpx.AsyncClient(
            timeout=TIMEOUT_SECONDS, follow_redirects=False, transport=transport
        ) as client:
            response = await client.get(url)
        if response.status_code != 200:
            raise RuntimeError(f"unexpected status {response.status_code}")

    return probe


def url_probe(url: str, transport: Transport = None) -> Probe:
    """Any public endpoint that must answer 200 (e.g. a JWKS document)."""
    return _get_ok(url, transport)


def opa_probe(base_url: str, transport: Transport = None) -> Probe:
    return _get_ok(f"{base_url.rstrip('/')}/health", transport)


def keycloak_probe(issuer_url: str, transport: Transport = None) -> Probe:
    """The realm's OIDC discovery document (the backend needs it to verify tokens)."""
    return _get_ok(f"{issuer_url.rstrip('/')}/.well-known/openid-configuration", transport)


def vault_probe(base_url: str, transport: Transport = None) -> Probe:
    """``/v1/sys/health`` answers 200 only when Vault is initialized, unsealed and active."""
    return _get_ok(f"{base_url.rstrip('/')}/v1/sys/health", transport)
