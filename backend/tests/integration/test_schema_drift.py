"""The SQL migrations and the SQLAlchemy models describe the same schema (ADR-041).

Migrations are the source of truth; models must follow. Any column, type, index, unique or
foreign-key difference fails here. Needs ``TEST_DATABASE_URL`` (a migrated database).
"""

from __future__ import annotations

import os
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

import src.db.models  # noqa: F401  (registers tables)
from src.db.base import Base

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")

# Owned by LangGraph's checkpointer, not by our models.
NOT_MODELLED = {"checkpoint_migrations", "checkpoints", "checkpoint_blobs", "checkpoint_writes"}


def _include(obj: Any, name: str | None, type_: str, reflected: bool, compare_to: Any) -> bool:
    table = name if type_ == "table" else getattr(getattr(obj, "table", None), "name", None)
    return table not in NOT_MODELLED


def test_models_match_migrated_schema() -> None:
    assert URL
    engine = create_engine(URL, connect_args={"prepare_threshold": None})
    try:
        with engine.connect() as conn:
            ctx = MigrationContext.configure(
                conn, opts={"compare_type": True, "include_object": _include}
            )
            diffs = compare_metadata(ctx, Base.metadata)
    finally:
        engine.dispose()
    assert diffs == []
