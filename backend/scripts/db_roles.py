"""Enable the least-privilege application login `auronexa_app` (ADR-044). Idempotent.

The role and its grants come from the migrations (NOLOGIN). This sets LOGIN with the password
in DB_APP_PASSWORD (.env, never printed) using the admin connection. Roles are cluster-wide, so
one run covers every database on the server (main and test). Local stack only: Phase 7 replaces
the static password with short-lived Vault credentials.

Usage: uv run python -m scripts.db_roles
"""

from __future__ import annotations

import sys

import psycopg
from psycopg import sql

from src.config.settings import get_settings
from src.db.migrate import libpq_url

ROLE = "auronexa_app"


def main() -> int:
    s = get_settings()
    if s.db_app_password is None:
        print("DB_APP_PASSWORD must be set in .env")
        return 2
    password = s.db_app_password.get_secret_value()
    if len(password) < 24:
        print("DB_APP_PASSWORD must be at least 24 characters")
        return 2
    with psycopg.connect(libpq_url(s.admin_database_url), autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ROLE,)).fetchone()
        if not exists:
            print(f"role {ROLE} does not exist yet: apply the migrations first")
            return 1
        conn.execute(
            sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {} CONNECTION LIMIT 40").format(
                sql.Identifier(ROLE), sql.Literal(password)
            )
        )
        flags = conn.execute(
            "SELECT rolcanlogin, rolsuper, rolbypassrls, rolcreaterole FROM pg_roles "
            "WHERE rolname = %s",
            (ROLE,),
        ).fetchone()
    if flags is None:
        print(f"role {ROLE} disappeared while configuring it")
        return 1
    print(
        f"{ROLE}: login={flags[0]} superuser={flags[1]} bypassrls={flags[2]} createrole={flags[3]}"
    )
    return 0 if flags[0] and not (flags[1] or flags[2] or flags[3]) else 1


if __name__ == "__main__":
    sys.exit(main())
