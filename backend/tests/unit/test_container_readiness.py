"""Readiness includes the governance services exactly when they are configured (fail closed)."""

from __future__ import annotations

from src.config.settings import Settings
from src.container import Container


def make(**kwargs: object) -> Settings:
    return Settings(_env_file=None, **kwargs)  # type: ignore[call-arg]


def test_unconfigured_services_are_not_probed() -> None:
    assert set(Container.build(make()).health_checks) == set()


def test_configured_services_are_required_for_readiness() -> None:
    container = Container.build(
        make(
            opa_url="http://127.0.0.1:8181",
            keycloak_issuer_url="http://127.0.0.1:8180/realms/auronexa",
            vault_addr="http://127.0.0.1:8200",
        )
    )
    assert set(container.health_checks) == {"opa", "keycloak", "vault"}


def test_blank_urls_count_as_unconfigured() -> None:
    assert Container.build(make(opa_url=" ", vault_addr="")).health_checks == {}
