"""Migration discovery: strict file names, timestamp order, no duplicates; repo files are valid."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.db.migrate import MIGRATIONS_DIR, discover, libpq_url


def _touch(directory: Path, *names: str) -> None:
    for name in names:
        (directory / name).write_text("select 1;", encoding="utf-8")


def test_sorted_by_version(tmp_path: Path) -> None:
    _touch(tmp_path, "20261222000300_c.sql", "20261222000100_a.sql", "20261222000200_b.sql")
    assert [m.name for m in discover(tmp_path)] == ["a", "b", "c"]


@pytest.mark.parametrize("bad", ["baseline.sql", "2026_x.sql", "20261222000100_.sql"])
def test_bad_names_are_rejected(tmp_path: Path, bad: str) -> None:
    _touch(tmp_path, bad)
    with pytest.raises(ValueError, match="migration file name"):
        discover(tmp_path)


def test_duplicate_versions_are_rejected(tmp_path: Path) -> None:
    _touch(tmp_path, "20261222000100_a.sql", "20261222000100_b.sql")
    with pytest.raises(ValueError, match="duplicate"):
        discover(tmp_path)


def test_repository_migrations_are_valid_and_start_with_the_baseline() -> None:
    migrations = discover(MIGRATIONS_DIR)
    assert migrations[0].name == "baseline"
    assert {"lock_down_data_api_roles", "tenancy_foundation"} <= {m.name for m in migrations}


def test_sqlalchemy_urls_are_accepted() -> None:
    assert libpq_url("postgresql+psycopg://u:p@h/d") == "postgresql://u:p@h/d"
