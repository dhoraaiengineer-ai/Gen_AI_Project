"""Governance-service readiness probes: 200 → ready, anything else → raises (fail closed)."""

from __future__ import annotations

import httpx
import pytest

from src.providers.probes import keycloak_probe, opa_probe, vault_probe


def _transport(status: int, seen: list[str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        assert "authorization" not in request.headers  # probes never send credentials
        return httpx.Response(status, json={})

    return httpx.MockTransport(handler)


@pytest.mark.parametrize(
    ("factory", "base", "expected"),
    [
        (opa_probe, "http://opa:8181/", "http://opa:8181/health"),
        (
            keycloak_probe,
            "http://kc:8180/realms/auronexa",
            "http://kc:8180/realms/auronexa/.well-known/openid-configuration",
        ),
        (vault_probe, "http://vault:8200", "http://vault:8200/v1/sys/health"),
    ],
)
async def test_probe_hits_health_endpoint(factory: object, base: str, expected: str) -> None:
    seen: list[str] = []
    await factory(base, _transport(200, seen))()  # type: ignore[operator]
    assert seen == [expected]


@pytest.mark.parametrize("status", [401, 429, 500, 503])
async def test_non_200_fails_closed(status: int) -> None:
    with pytest.raises(RuntimeError):
        await vault_probe("http://vault:8200", _transport(status, []))()


async def test_unreachable_service_fails_closed() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(httpx.ConnectError):
        await opa_probe("http://opa:8181", httpx.MockTransport(refuse))()
