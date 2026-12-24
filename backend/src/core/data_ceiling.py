"""The most sensitive data classification a model call may carry (ADR-049, capability 10).

Code that puts tenant data into a prompt declares its classification with ``data_ceiling``;
the model registry then refuses models whose ``max_classification`` is lower, so confidential
context never reaches a model approved only for internal data. Scopes nest and can only raise
the level, never lower it. Without a declaration a call is treated as carrying ``internal``
data: business data is never public by default.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

ORDER = ("public", "internal", "restricted", "confidential")
DEFAULT = "internal"

_ceiling: ContextVar[str] = ContextVar("data_ceiling", default=DEFAULT)


def rank(level: str) -> int:
    """Unknown labels rank highest (fail closed)."""
    return ORDER.index(level) if level in ORDER else len(ORDER)


def highest(levels: Iterable[str]) -> str:
    return max(levels, key=rank, default=DEFAULT)


def current_ceiling() -> str:
    return _ceiling.get()


def allows(model_max: str, data_level: str | None = None) -> bool:
    """May a model cleared up to ``model_max`` receive data at ``data_level``?"""
    return rank(model_max) >= rank(data_level or current_ceiling())


@contextmanager
def data_ceiling(level: str) -> Iterator[str]:
    effective = highest([current_ceiling(), level])
    token = _ceiling.set(effective)
    try:
        yield effective
    finally:
        _ceiling.reset(token)
