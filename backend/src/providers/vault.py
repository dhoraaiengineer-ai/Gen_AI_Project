"""HashiCorp Vault HTTP adapter (ADR-045): AppRole login, KV v2 reads, database credentials,
lease and token renewal/revocation. No other module talks to Vault.

Every failure (transport, non-2xx, missing data) raises ``SecretsUnavailable``; secret values are
never logged or put into exception messages.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx

from src.core.errors import SecretsUnavailable

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Lease:
    lease_id: str
    duration: int  # seconds
    renewable: bool


@dataclass(frozen=True)
class DbCredentials:
    username: str
    password: str
    lease: Lease

    def __repr__(self) -> str:  # never print the password
        return f"DbCredentials(username={self.username!r}, lease={self.lease!r})"


class VaultClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=timeout, transport=transport
        )
        self._token: str | None = None

    async def _call(self, method: str, path: str, json: Any = None) -> dict[str, Any]:
        headers = {"X-Vault-Token": self._token} if self._token else {}
        try:
            response = await self._http.request(method, f"/v1/{path}", json=json, headers=headers)
        except httpx.HTTPError as exc:
            raise SecretsUnavailable(f"vault unreachable ({type(exc).__name__})") from exc
        if response.status_code == 204:
            return {}
        if response.status_code >= 400:
            # Vault error bodies hold messages, never secret values; keep only the status.
            raise SecretsUnavailable(f"vault refused {method} {path} (HTTP {response.status_code})")
        try:
            body: dict[str, Any] = response.json()
        except ValueError as exc:
            raise SecretsUnavailable("vault returned malformed JSON") from exc
        return body

    # ------------------------------------------------------------------ auth
    async def login_approle(self, role_id: str, secret_id: str) -> Lease:
        body = await self._call(
            "POST", "auth/approle/login", {"role_id": role_id, "secret_id": secret_id}
        )
        auth = body.get("auth") or {}
        if not auth.get("client_token"):
            raise SecretsUnavailable("vault login returned no token")
        self._token = str(auth["client_token"])
        return Lease("token", int(auth.get("lease_duration", 0)), bool(auth.get("renewable")))

    async def renew_self(self, increment: int) -> int:
        body = await self._call("POST", "auth/token/renew-self", {"increment": f"{increment}s"})
        return int((body.get("auth") or {}).get("lease_duration", 0))

    async def revoke_self(self) -> None:
        if self._token:
            await self._call("POST", "auth/token/revoke-self")
            self._token = None

    # ------------------------------------------------------------------ secrets
    async def read_kv(self, mount: str, path: str) -> dict[str, str]:
        """KV v2: ``{mount}/data/{path}``. Missing secret → empty mapping."""
        try:
            body = await self._call("GET", f"{mount}/data/{path}")
        except SecretsUnavailable as exc:
            if "HTTP 404" in str(exc):
                return {}
            raise
        data = (body.get("data") or {}).get("data") or {}
        return {str(k): str(v) for k, v in data.items() if v not in (None, "")}

    async def database_credentials(self, role: str) -> DbCredentials:
        body = await self._call("GET", f"database/creds/{role}")
        data = body.get("data") or {}
        if not (data.get("username") and data.get("password") and body.get("lease_id")):
            raise SecretsUnavailable("vault returned incomplete database credentials")
        lease = Lease(
            str(body["lease_id"]), int(body.get("lease_duration", 0)), bool(body.get("renewable"))
        )
        return DbCredentials(str(data["username"]), str(data["password"]), lease)

    async def renew_lease(self, lease_id: str, increment: int) -> int:
        body = await self._call(
            "PUT", "sys/leases/renew", {"lease_id": lease_id, "increment": increment}
        )
        return int(body.get("lease_duration", 0))

    async def revoke_lease(self, lease_id: str) -> None:
        await self._call("PUT", "sys/leases/revoke", {"lease_id": lease_id})

    async def aclose(self) -> None:
        await self._http.aclose()
