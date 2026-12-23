"""Provenance and pass/fail for evaluation runs (ADR-047, capabilities 8 and 17).

A run records what produced its numbers: models, prompt versions, dataset hash, code commit,
dependency lock hashes and runtime. ``check_thresholds`` turns metrics into a verdict against
``evaluation/thresholds.json``; only passed runs can back a model approval.
"""

from __future__ import annotations

import hashlib
import json
import platform
import subprocess
from collections.abc import Mapping, Sequence
from importlib import metadata
from pathlib import Path
from typing import Any

from src.config.settings import BACKEND_ROOT, REPO_ROOT
from src.governance import prompts

THRESHOLDS_FILE = REPO_ROOT / "evaluation" / "thresholds.json"
LOCK_FILES = {
    "backend/uv.lock": BACKEND_ROOT / "uv.lock",
    "frontend/package-lock.json": REPO_ROOT / "frontend" / "package-lock.json",
}
PACKAGES = ("langchain-core", "langgraph", "sentence-transformers", "transformers", "torch")


def file_sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def code_version() -> str:
    """Git commit of the working tree, with ``-dirty`` when it has uncommitted changes."""
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"],  # noqa: S607
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=10, check=True,
        ).stdout.strip()  # fmt: skip
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],  # noqa: S607
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=10, check=True,
        ).stdout.strip()  # fmt: skip
        return f"{sha}-dirty" if dirty else sha
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _package_versions() -> dict[str, str]:
    found = {}
    for name in PACKAGES:
        try:
            found[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            continue
    return found


def build_provenance(
    *,
    suite: str,
    models: Sequence[str],
    dataset: Path | None,
    config: Mapping[str, Any],
    candidate: str | None = None,
) -> dict[str, Any]:
    return {
        "suite": suite,
        "models": sorted(models),
        "candidate": candidate,
        "config": dict(config),
        "prompts": prompts.versions(),
        "dataset": (
            {"path": dataset.relative_to(REPO_ROOT).as_posix(), "sha256": file_sha256(dataset)}
            if dataset is not None
            else None
        ),
        "code_version": code_version(),
        "dependency_locks": {name: file_sha256(path) for name, path in LOCK_FILES.items()},
        "packages": _package_versions(),
        "python": platform.python_version(),
    }


def load_thresholds(path: Path = THRESHOLDS_FILE) -> dict[str, dict[str, float]]:
    raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def check_thresholds(metrics: Mapping[str, Any], thresholds: Mapping[str, float]) -> list[str]:
    """Failures as readable lines; an empty list means the run passed. Metrics a run did not
    produce are skipped; a suite with no thresholds cannot pass (nothing was verified)."""
    if not thresholds:
        return ["no thresholds defined for this suite"]
    failures = []
    for name, minimum in thresholds.items():
        value = metrics.get(name)
        if isinstance(value, bool) or not isinstance(value, int | float):
            continue
        if value < minimum:
            failures.append(f"{name} {value} < {minimum}")
    return failures
