"""Lock-file guards (ADR-047, capability 17): every dependency comes from an approved index and
no denylisted package can enter through a transitive upgrade."""

from __future__ import annotations

import tomllib

from src.config.settings import BACKEND_ROOT

APPROVED_REGISTRIES = {"https://pypi.org/simple", "https://download.pytorch.org/whl/cpu"}
# Reviewed and refused. meteorjson: appeared on 2026-12-09 as a new dependency of
# langgraph-checkpoint-postgres 3.3.0, copying orjson's version number; not adopted.
DENYLIST = {"meteorjson"}


def _packages() -> list[dict[str, object]]:
    lock = tomllib.loads((BACKEND_ROOT / "uv.lock").read_text(encoding="utf-8"))
    packages: list[dict[str, object]] = lock["package"]
    return packages


def test_no_denylisted_package_is_locked() -> None:
    assert {str(p["name"]) for p in _packages()} & DENYLIST == set()


def test_every_package_comes_from_an_approved_index() -> None:
    foreign = []
    for p in _packages():
        source = p.get("source")
        if not isinstance(source, dict) or "virtual" in source or "editable" in source:
            continue  # the project itself
        registry = source.get("registry")
        if registry not in APPROVED_REGISTRIES:
            foreign.append(f"{p['name']}: {source}")
    assert foreign == []
