"""Configure the local Vault for Auronexa GovernAI — idempotent (ADR-045).

Uses the dev root token (VAULT_DEV_ROOT_TOKEN) once, then verifies everything as the API would,
with its own AppRole. Secret values are read from .env and never printed.

1. KV v2 at `auronexa/`: `platform/llm` (provider API keys), `platform/services` (Tavily,
   TypeSafe, MCP service token, metrics token, LangSmith, the Supabase Storage service key —
   taken from the local Storage container when not in .env).
2. Database secrets engine: connection `supabase` (admin login from DATABASE_ADMIN_URL, reached
   through VAULT_DB_HOST) and role `auronexa-app` (infrastructure/vault/database-role.json):
   short-lived Postgres logins that are members of `auronexa_app`.
3. Policy `auronexa-api` (infrastructure/vault/policies/auronexa-api.hcl) and AppRole
   `auronexa-api` with the role id / secret id from .env (VAULT_ROLE_ID / VAULT_SECRET_ID).
4. Verification as the AppRole: login, read the platform secrets, be refused elsewhere, obtain a
   database login, connect with it, then revoke it.

Vault dev mode is in-memory: run this again after Vault restarts.

Usage: uv run python -m scripts.vault_bootstrap
"""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx
import psycopg
import psycopg.sql

from src.config.settings import REPO_ROOT, get_settings
from src.secrets.runtime import LLM_FIELDS, LLM_PATH, SERVICE_FIELDS, SERVICES_PATH, with_db_login

VAULT_DIR = REPO_ROOT / "infrastructure" / "vault"
APPROLE = "auronexa-api"
DB_ROLE = "auronexa-app"
STORAGE_CONTAINER = "supabase_storage_auronexa-governai"


class Vault:
    def __init__(self, addr: str, token: str | None = None) -> None:
        headers = {"X-Vault-Token": token} if token else {}
        self.http = httpx.Client(base_url=f"{addr.rstrip('/')}/v1", headers=headers, timeout=30)

    def call(self, method: str, path: str, body: Any = None, ok: tuple[int, ...] = ()) -> Any:
        response = self.http.request(method, f"/{path}", json=body)
        if response.status_code >= 400 and response.status_code not in ok:
            # Error bodies carry Vault messages, never our secret values.
            raise SystemExit(f"{method} {path}: HTTP {response.status_code} {response.text[:300]}")
        return response.json() if response.content else {}


def _local_storage_key() -> str | None:
    """The local Supabase Storage service key, read from its container (never printed)."""
    try:
        out = subprocess.run(  # noqa: S603 - fixed command, no user input
            ["docker", "exec", STORAGE_CONTAINER, "printenv", "SERVICE_KEY"],  # noqa: S607
            capture_output=True, text=True, check=True, timeout=30,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        print("  storage key: local Supabase Storage container not reachable (skipped)")
        return None
    return out.stdout.strip() or None


def _secrets(settings: Any, fields: tuple[str, ...]) -> dict[str, str]:
    values = {}
    for field in fields:
        secret = getattr(settings, field)
        if secret is not None and secret.get_secret_value().strip():
            values[field] = secret.get_secret_value()
    return values


def configure(vault: Vault, settings: Any) -> None:
    mounts = vault.call("GET", "sys/mounts")
    if "auronexa/" not in mounts:
        vault.call("POST", "sys/mounts/auronexa", {"type": "kv", "options": {"version": "2"}})
    for path, fields in ((LLM_PATH, LLM_FIELDS), (SERVICES_PATH, SERVICE_FIELDS)):
        values = _secrets(settings, fields)
        if path == SERVICES_PATH and "supabase_service_role_key" not in values:
            key = _local_storage_key()
            if key:
                values["supabase_service_role_key"] = key
        vault.call("POST", f"auronexa/data/{path}", {"data": values})
        print(f"  kv auronexa/{path}: {len(values)} value(s) ({', '.join(sorted(values))})")

    if "database/" not in mounts:
        vault.call("POST", "sys/mounts/database", {"type": "database"})
    admin = urlsplit(settings.admin_database_url.replace("postgresql+psycopg://", "postgresql://"))
    vault.call(
        "POST",
        "database/config/supabase",
        {
            "plugin_name": "postgresql-database-plugin",
            "connection_url": (
                f"postgresql://{{{{username}}}}:{{{{password}}}}@{settings.vault_db_host}:"
                f"{admin.port or 5432}{admin.path}?sslmode=disable"
            ),
            "username": unquote(admin.username or ""),
            "password": unquote(admin.password or ""),
            "allowed_roles": [DB_ROLE],
            "verify_connection": True,
        },
    )
    role = json.loads((VAULT_DIR / "database-role.json").read_text(encoding="utf-8"))
    vault.call("POST", f"database/roles/{DB_ROLE}", role)
    print(f"  database role {DB_ROLE}: ttl={role['default_ttl']} max={role['max_ttl']}")

    policy = (VAULT_DIR / "policies" / f"{APPROLE}.hcl").read_text(encoding="utf-8")
    vault.call("PUT", f"sys/policies/acl/{APPROLE}", {"policy": policy})
    if "approle/" not in vault.call("GET", "sys/auth"):
        vault.call("POST", "sys/auth/approle", {"type": "approle"})
    vault.call(
        "POST",
        f"auth/approle/role/{APPROLE}",
        {"token_policies": [APPROLE], "token_ttl": "1h", "token_max_ttl": "24h",
         "secret_id_ttl": "0", "secret_id_num_uses": 0, "bind_secret_id": True},
    )  # fmt: skip
    vault.call("POST", f"auth/approle/role/{APPROLE}/role-id", {"role_id": settings.vault_role_id})
    secret_id = settings.vault_secret_id.get_secret_value()
    known = vault.call(
        "POST", f"auth/approle/role/{APPROLE}/secret-id/lookup", {"secret_id": secret_id},
        ok=(404,),
    )  # fmt: skip
    if not known.get("data"):
        vault.call(
            "POST", f"auth/approle/role/{APPROLE}/custom-secret-id", {"secret_id": secret_id}
        )
    print(f"  policy + approle {APPROLE}: ready")


def drop_orphaned_logins(settings: Any) -> None:
    """Dev-mode Vault forgets its leases on restart, so it never revokes logins issued before.
    They are already unusable (VALID UNTIL passed); remove them."""
    with psycopg.connect(
        settings.admin_database_url.replace("postgresql+psycopg://", "postgresql://"),
        autocommit=True,
    ) as conn:
        expired = [
            r[0]
            for r in conn.execute(
                "SELECT rolname FROM pg_roles WHERE rolname LIKE 'v-approle-auronexa-%' "
                "AND rolvaliduntil < now()"
            ).fetchall()
        ]
        for name in expired:
            conn.execute(
                psycopg.sql.SQL("DROP ROLE IF EXISTS {}").format(psycopg.sql.Identifier(name))
            )
    print(f"  expired vault logins removed: {len(expired)}")


def verify(settings: Any) -> int:
    """Everything the API does, as the API: least privilege included."""
    anon = Vault(settings.vault_addr)
    login = anon.call(
        "POST", "auth/approle/login",
        {"role_id": settings.vault_role_id, "secret_id": settings.vault_secret_id.get_secret_value()},
    )["auth"]  # fmt: skip
    app = Vault(settings.vault_addr, login["client_token"])
    checks: list[tuple[str, bool]] = [("approle login", True)]
    checks.append(("read platform/llm", bool(app.call("GET", f"auronexa/data/{LLM_PATH}"))))
    for path in ("auronexa/data/admin", "sys/mounts", "auronexa/metadata/platform/llm",
                 "database/config/supabase"):  # fmt: skip
        response = app.http.get(f"/{path}")
        checks.append((f"refused {path}", response.status_code == 403))
    write = app.http.post(f"/auronexa/data/{LLM_PATH}", json={"data": {"x": "y"}})
    checks.append(("refused writing secrets", write.status_code == 403))
    creds = app.call("GET", f"database/creds/{DB_ROLE}")
    user, password = creds["data"]["username"], creds["data"]["password"]
    url = with_db_login(
        settings.database_url.get_secret_value().replace("postgresql+psycopg://", "postgresql://"),
        user, password,
    )  # fmt: skip
    with psycopg.connect(url, connect_timeout=10) as conn:
        row = conn.execute(
            "SELECT current_user, pg_has_role(current_user, 'auronexa_app', 'MEMBER'), "
            "(SELECT rolbypassrls OR rolsuper FROM pg_roles WHERE rolname = current_user), "
            "(SELECT count(*) FROM portfolios)"
        ).fetchone()
    row = row or (None, False, None, None)
    checks.append(("database login is a member of auronexa_app", bool(row[1])))
    checks.append(("database login cannot bypass RLS", row[2] is False))
    checks.append(("RLS applies (no scope -> no tenant rows)", row[3] == 0))
    app.call("PUT", "sys/leases/revoke", {"lease_id": creds["lease_id"]})
    with psycopg.connect(
        settings.admin_database_url.replace("postgresql+psycopg://", "postgresql://")
    ) as admin:
        gone = admin.execute("SELECT count(*) FROM pg_roles WHERE rolname = %s", (user,))
        result = gone.fetchone()
    checks.append(
        ("revoked login is dropped from the database", result is not None and result[0] == 0)
    )
    app.call("POST", "auth/token/revoke-self")
    for name, ok in checks:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    return 0 if all(ok for _, ok in checks) else 1


def main() -> int:
    s = get_settings()
    missing = [n for n, v in (("VAULT_ADDR", s.vault_addr), ("VAULT_DEV_ROOT_TOKEN", s.vault_dev_root_token),
               ("VAULT_ROLE_ID", s.vault_role_id), ("VAULT_SECRET_ID", s.vault_secret_id),
               ("DATABASE_ADMIN_URL", s.database_admin_url), ("DATABASE_URL", s.database_url)) if not v]  # fmt: skip
    if missing:
        print(f"set in .env: {', '.join(missing)}")
        return 2
    if not (s.vault_addr and s.vault_dev_root_token):  # narrowed for the type checker
        return 2
    print("configuring vault")
    configure(Vault(s.vault_addr, s.vault_dev_root_token.get_secret_value()), s)
    drop_orphaned_logins(s)
    print("verifying as the API (AppRole)")
    return verify(s)


if __name__ == "__main__":
    sys.exit(main())
