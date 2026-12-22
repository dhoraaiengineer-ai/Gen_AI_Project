"""Provision the local Keycloak realm and demo identities â€” idempotent (ADR-042).

1. Creates or updates realm ``auronexa`` from ``infrastructure/keycloak/realm-auronexa.json``
   (clients, PKCE, token lifetimes, brute-force protection; no secrets in the file).
2. Creates or updates the demo users with KEYCLOAK_DEMO_USER_PASSWORD (from .env, never printed).
3. Links each Keycloak subject to an app identity and its tenant membership(s) in the database â€”
   the server-side source of truth for tenant access (MT-2). Token claims grant nothing.

Uses the bootstrap admin (KEYCLOAK_ADMIN_USER / KEYCLOAK_ADMIN_PASSWORD). Local stack only.

Usage: uv run python -m scripts.keycloak_bootstrap
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

import httpx

from src.config.settings import REPO_ROOT, get_settings
from src.core.tenancy import DEMO_TENANT_ID, SECOND_TENANT_ID
from src.data.repositories.identity import IdentityRepository
from src.db.session import Database

REALM_FILE = REPO_ROOT / "infrastructure" / "keycloak" / "realm-auronexa.json"
DEFAULT_ISSUER = "http://127.0.0.1:8180/realms/auronexa"
NORTHWIND, CONTOSO = str(DEMO_TENANT_ID), str(SECOND_TENANT_ID)

# (email, display name, [(tenant, role), ...]). The last user belongs to two tenants and must
# choose one explicitly on every request (MT-2.6).
DEMO_USERS: list[tuple[str, str, list[tuple[str, str]]]] = [
    ("admin@northwind.example.com", "Northwind Admin", [(NORTHWIND, "admin")]),
    ("pm@northwind.example.com", "Northwind Portfolio Manager", [(NORTHWIND, "portfolio_manager")]),
    ("risk@northwind.example.com", "Northwind Risk Manager", [(NORTHWIND, "risk_manager")]),
    (
        "compliance@northwind.example.com",
        "Northwind Compliance",
        [(NORTHWIND, "compliance_officer")],
    ),
    ("analyst@northwind.example.com", "Northwind Analyst", [(NORTHWIND, "analyst")]),
    ("fraud@northwind.example.com", "Northwind Fraud Analyst", [(NORTHWIND, "fraud_analyst")]),
    ("viewer@northwind.example.com", "Northwind Viewer", [(NORTHWIND, "viewer")]),
    ("pm@contoso.example.com", "Contoso Portfolio Manager", [(CONTOSO, "portfolio_manager")]),
    (
        "consultant@shared.example.com",
        "Shared Consultant",
        [(NORTHWIND, "analyst"), (CONTOSO, "viewer")],
    ),
]


def _split(issuer: str) -> tuple[str, str]:
    base, sep, realm = issuer.rstrip("/").partition("/realms/")
    if not sep or not realm:
        raise SystemExit(f"KEYCLOAK_ISSUER_URL must look like <base>/realms/<realm>: {issuer}")
    return base, realm


def _check(response: httpx.Response, what: str) -> None:
    if response.status_code >= 400:
        raise SystemExit(f"{what} failed: HTTP {response.status_code} {response.text[:300]}")


def _admin_client(base: str, user: str, password: str) -> httpx.Client:
    token = httpx.post(
        f"{base}/realms/master/protocol/openid-connect/token",
        data={"grant_type": "password", "client_id": "admin-cli", "username": user,
              "password": password},
        timeout=60,
    )  # fmt: skip
    _check(token, "admin sign-in")
    headers = {"Authorization": f"Bearer {token.json()['access_token']}"}
    return httpx.Client(base_url=f"{base}/admin/realms", headers=headers, timeout=60)


def _sync_realm(http: httpx.Client, realm: str, spec: dict[str, Any]) -> str:
    if http.get(f"/{realm}").status_code == 404:
        _check(http.post("", json=spec), "create realm")
        return "created"
    settings = {k: v for k, v in spec.items() if k != "clients"}
    _check(http.put(f"/{realm}", json=settings), "update realm")
    for client in spec["clients"]:
        found = http.get(f"/{realm}/clients", params={"clientId": client["clientId"]})
        _check(found, "find client")
        if not found.json():
            _check(http.post(f"/{realm}/clients", json=client), f"create {client['clientId']}")
            continue
        cid = found.json()[0]["id"]
        mappers = client.get("protocolMappers", [])
        body = {k: v for k, v in client.items() if k != "protocolMappers"}
        _check(http.put(f"/{realm}/clients/{cid}", json=body), f"update {client['clientId']}")
        existing = http.get(f"/{realm}/clients/{cid}/protocol-mappers/models")
        _check(existing, "list mappers")
        names = {m["name"] for m in existing.json()}
        for mapper in mappers:
            if mapper["name"] not in names:
                _check(
                    http.post(f"/{realm}/clients/{cid}/protocol-mappers/models", json=mapper),
                    f"add mapper {mapper['name']}",
                )
    return "updated"


def _ensure_user(http: httpx.Client, realm: str, email: str, name: str, password: str) -> str:
    found = http.get(f"/{realm}/users", params={"email": email, "exact": "true"})
    _check(found, "find user")
    first, _, last = name.partition(" ")
    body = {"username": email, "email": email, "emailVerified": True, "enabled": True,
            "firstName": first, "lastName": last or "User", "requiredActions": []}  # fmt: skip
    if found.json():
        user_id = str(found.json()[0]["id"])
        _check(http.put(f"/{realm}/users/{user_id}", json=body), f"update {email}")
    else:
        created = http.post(f"/{realm}/users", json=body)
        _check(created, f"create {email}")
        user_id = created.headers["location"].rstrip("/").rsplit("/", 1)[-1]
    reset = http.put(
        f"/{realm}/users/{user_id}/reset-password",
        json={"type": "password", "value": password, "temporary": False},
    )
    _check(reset, f"set password for {email}")
    return user_id


async def _link(db_url: str, issuer: str, linked: list[tuple[str, str, str, list[Any]]]) -> None:
    db = Database.from_url(db_url, pool_size=1)
    repo = IdentityRepository(db)
    try:
        for subject, email, name, grants in linked:
            user_id = await repo.ensure_identity(issuer, subject, email=email, display_name=name)
            for tenant, role in grants:
                await repo.ensure_membership(user_id, tenant, role)
    finally:
        await db.dispose()


def main() -> int:
    s = get_settings()
    if s.keycloak_admin_password is None or s.keycloak_demo_user_password is None:
        print("KEYCLOAK_ADMIN_PASSWORD and KEYCLOAK_DEMO_USER_PASSWORD must be set in .env")
        return 2
    issuer = s.keycloak_issuer_url or DEFAULT_ISSUER
    base, realm = _split(issuer)
    spec = json.loads(REALM_FILE.read_text(encoding="utf-8"))
    if spec["realm"] != realm:
        raise SystemExit(f"realm file defines {spec['realm']!r}, issuer names {realm!r}")
    password = s.keycloak_demo_user_password.get_secret_value()
    with _admin_client(
        base, s.keycloak_admin_user, s.keycloak_admin_password.get_secret_value()
    ) as http:
        print(f"realm {realm}: {_sync_realm(http, realm, spec)}")
        linked = []
        for email, name, grants in DEMO_USERS:
            subject = _ensure_user(http, realm, email, name, password)
            linked.append((subject, email, name, grants))
            roles = ", ".join(
                f"{'northwind' if t == NORTHWIND else 'contoso'}:{r}" for t, r in grants
            )
            print(f"  user {email:36} {roles}")
    if sys.platform == "win32":  # async psycopg cannot use the Proactor loop
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined,unused-ignore]
    asyncio.run(_link(s.session_database_url, issuer, linked))
    print(
        f"{len(linked)} identities linked to tenant memberships; password = KEYCLOAK_DEMO_USER_PASSWORD"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
