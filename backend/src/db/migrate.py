"""Apply ``supabase/migrations/*.sql`` to any PostgreSQL database (ADR-041).

The Supabase CLI applies migrations to the local Supabase stack (``npm run db:migrate``). This
runner applies the same files to databases the CLI does not manage — the integration-test
database, CI's plain PostgreSQL and, later, Azure Database for PostgreSQL. Both record applied
versions in ``supabase_migrations.schema_migrations`` so they agree on what is applied.

Each file runs in its own transaction; already-applied versions are skipped; files are applied in
filename (timestamp) order. Migration files are trusted, reviewed repository content.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg

from src.config.settings import REPO_ROOT

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = REPO_ROOT / "supabase" / "migrations"

_BOOKKEEPING = """
CREATE SCHEMA IF NOT EXISTS supabase_migrations;
CREATE TABLE IF NOT EXISTS supabase_migrations.schema_migrations (
  version text PRIMARY KEY,
  statements text[],
  name text
);
"""


@dataclass(frozen=True)
class Migration:
    version: str
    name: str
    path: Path

    @classmethod
    def from_path(cls, path: Path) -> Migration:
        version, _, name = path.stem.partition("_")
        if not (version.isdigit() and len(version) == 14 and name):
            raise ValueError(f"migration file name must be <14-digit timestamp>_<name>.sql: {path}")
        return cls(version=version, name=name, path=path)


def discover(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    migrations = sorted(
        (Migration.from_path(p) for p in directory.glob("*.sql")), key=lambda m: m.version
    )
    versions = [m.version for m in migrations]
    if len(set(versions)) != len(versions):
        raise ValueError("duplicate migration versions")
    return migrations


def libpq_url(url: str) -> str:
    """Accept SQLAlchemy-style URLs (``postgresql+psycopg://``) as well as libpq ones."""
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def applied_versions(conn: psycopg.Connection[Any]) -> set[str]:
    conn.execute(_BOOKKEEPING)
    rows = conn.execute("SELECT version FROM supabase_migrations.schema_migrations").fetchall()
    return {str(r[0]) for r in rows}


def apply(url: str, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply pending migrations; returns the versions applied in this run."""
    pending: list[str] = []
    with psycopg.connect(libpq_url(url), prepare_threshold=None, autocommit=True) as conn:
        done = applied_versions(conn)
        for migration in discover(directory):
            if migration.version in done:
                continue
            sql = migration.path.read_text(encoding="utf-8")
            with conn.transaction():
                conn.execute(sql)  # no parameters: the simple protocol runs the whole file
                conn.execute(
                    "INSERT INTO supabase_migrations.schema_migrations (version, name) "
                    "VALUES (%s, %s)",
                    (migration.version, migration.name),
                )
            logger.info("migration applied", extra={"version": migration.version})
            pending.append(migration.version)
    return pending
