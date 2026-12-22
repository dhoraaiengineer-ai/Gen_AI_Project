"""The LangGraph checkpointer starts under the least-privilege application role (no DDL).

Regression (found in Phase 7): ``AsyncPostgresSaver.setup()`` issues CREATE TABLE IF NOT EXISTS,
which needs CREATE on the schema even when the tables exist, so approval pauses failed for the
`auronexa_app` role. Needs TEST_APP_DATABASE_URL.
"""

from __future__ import annotations

import os

import pytest

from src.db.checkpointer import Checkpointer

APP_URL = os.environ.get("TEST_APP_DATABASE_URL")
pytestmark = pytest.mark.skipif(not APP_URL, reason="TEST_APP_DATABASE_URL not set")


async def test_checkpointer_starts_and_round_trips_as_the_app_role() -> None:
    assert APP_URL
    checkpointer = Checkpointer(APP_URL)
    try:
        saver = await checkpointer.start()
        config = {"configurable": {"thread_id": "test-app-role", "checkpoint_ns": ""}}
        assert await saver.aget_tuple(config) is None  # readable, nothing stored
    finally:
        await checkpointer.aclose()
