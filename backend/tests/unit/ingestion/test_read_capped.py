"""Uploads are read in pieces and refused as soon as they pass the cap (ADR-046)."""

from __future__ import annotations

import pytest

from src.core.errors import ValidationFailed
from src.presenters.knowledge import READ_CHUNK, read_capped


class Body:
    def __init__(self, size: int) -> None:
        self.left, self.reads = size, 0

    async def read(self, size: int = -1) -> bytes:
        self.reads += 1
        n = min(self.left, size)
        self.left -= n
        return b"a" * n


async def test_body_within_the_cap_is_returned_whole() -> None:
    assert len(await read_capped(Body(READ_CHUNK * 2 + 5), READ_CHUNK * 3)) == READ_CHUNK * 2 + 5


async def test_oversized_body_stops_at_the_first_piece_past_the_cap() -> None:
    body = Body(READ_CHUNK * 50)
    with pytest.raises(ValidationFailed, match="larger than"):
        await read_capped(body, READ_CHUNK * 2)
    assert body.reads == 3  # never read the remaining 47 MB
