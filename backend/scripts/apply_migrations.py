"""Apply supabase/migrations/*.sql to a database (test DB, CI, Azure). See src/db/migrate.py.

Usage: uv run python -m scripts.apply_migrations [--url postgresql://...]
The local Supabase stack uses `npm run db:migrate` (Supabase CLI) instead.
"""

from __future__ import annotations

import argparse

from src.config.settings import get_settings
from src.core.logging import configure_logging
from src.db.migrate import apply


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", help="database URL (default: session database URL from settings)")
    args = parser.parse_args()
    configure_logging("INFO")
    applied = apply(args.url or get_settings().session_database_url)
    print(f"applied {len(applied)} migration(s): {', '.join(applied) or 'none pending'}")


if __name__ == "__main__":
    main()
