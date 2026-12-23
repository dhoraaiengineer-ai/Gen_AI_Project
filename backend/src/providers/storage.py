"""Supabase Storage adapter for the private ``documents`` bucket (ADR-046).

Server-side only: authenticates with the Storage service key (from Vault), which never reaches the
browser. Uploads never overwrite (``x-upsert: false``) so an object cannot be silently replaced;
new versions get new paths. Failures raise ``StorageUnavailable``; object paths are validated so
nothing outside ``tenant/<uuid>/…`` can be addressed.
"""

from __future__ import annotations

import re

import httpx

from src.core.errors import NotFound, ProviderUnavailable


class StorageUnavailable(ProviderUnavailable):
    code = "storage_unavailable"


class ObjectExists(StorageUnavailable):
    """An object already exists at this path (uploads never overwrite)."""

    code = "object_exists"


_PATH = re.compile(r"^tenant/[0-9a-f-]{36}/documents/[0-9a-f-]{36}/[1-9][0-9]{0,5}/source$")


def check_path(path: str) -> str:
    """Only backend-built, id-only paths (no traversal, no user-supplied names)."""
    if not _PATH.match(path):
        raise ValueError("invalid object path")
    return path


class SupabaseStorage:
    def __init__(
        self,
        base_url: str,
        service_key: str,
        bucket: str = "documents",
        *,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.bucket = bucket
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {service_key}", "apikey": service_key},
            timeout=timeout,
            transport=transport,
        )

    async def _send(self, method: str, url: str, **kwargs: object) -> httpx.Response:
        try:
            response = await self._http.request(method, url, **kwargs)  # type: ignore[arg-type]
        except httpx.HTTPError as exc:
            raise StorageUnavailable(
                f"document storage unreachable ({type(exc).__name__})"
            ) from exc
        body = response.text.lower()
        if response.status_code == 409 or "already exists" in body or "duplicate" in body:
            raise ObjectExists("an object already exists at this path")
        if response.status_code == 404 or (response.status_code == 400 and "not_found" in body):
            raise NotFound("document object not found")
        if response.status_code >= 400:
            raise StorageUnavailable(
                f"document storage refused {method} (HTTP {response.status_code})"
            )
        return response

    async def put(self, path: str, data: bytes, content_type: str) -> None:
        await self._send(
            "POST",
            f"/object/{self.bucket}/{check_path(path)}",
            content=data,
            headers={"Content-Type": content_type, "x-upsert": "false"},
        )

    async def get(self, path: str) -> bytes:
        response = await self._send("GET", f"/object/{self.bucket}/{check_path(path)}")
        return response.content

    async def delete(self, paths: list[str]) -> None:
        if paths:
            await self._send(
                "DELETE",
                f"/object/{self.bucket}",
                json={"prefixes": [check_path(p) for p in paths]},
            )

    async def signed_url(self, path: str, expires_in: int) -> str:
        response = await self._send(
            "POST",
            f"/object/sign/{self.bucket}/{check_path(path)}",
            json={"expiresIn": int(expires_in)},
        )
        signed = str(response.json().get("signedURL") or "")
        if not signed:
            raise StorageUnavailable("document storage returned no signed URL")
        return f"{self.base_url}{signed}" if signed.startswith("/") else signed

    async def ping(self) -> None:
        await self._send("GET", f"/bucket/{self.bucket}")

    async def aclose(self) -> None:
        await self._http.aclose()
