"""Prompt and template provenance (ADR-047, CLAUDE.md capability 17).

Every system prompt or template that reaches a model is listed here by a stable name. Its
SHA-256 and version are pinned in ``evaluation/prompts.lock.json``: a test fails when a prompt's
text changes without a version bump (``uv run python -m scripts.prompts --bump``). Evaluation
runs record the versions they used, so any result can be traced to the exact prompts.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path

from src.config.settings import REPO_ROOT

LOCK_FILE = REPO_ROOT / "evaluation" / "prompts.lock.json"


def _rag_answer() -> str:
    from src.rag.answer import SYSTEM  # noqa: PLC0415 - imported lazily (heavy modules)

    return SYSTEM


def _rerank_judge() -> str:
    from src.rag.reranking import _JUDGE  # noqa: PLC0415

    return _JUDGE


def _synthesis() -> str:
    from src.orchestration.graph import SYNTH_SYSTEM  # noqa: PLC0415

    return SYNTH_SYSTEM


def _router() -> str:
    from src.orchestration.routing import classifier_prompt  # noqa: PLC0415

    return classifier_prompt()


def _agent_template() -> str:
    from src.agents.base import AGENT_SYSTEM_TEMPLATE  # noqa: PLC0415

    return AGENT_SYSTEM_TEMPLATE


def _agent_descriptions() -> str:
    import importlib  # noqa: PLC0415

    names = ("compliance", "fraud", "market", "portfolio", "prediction", "research", "risk")
    return json.dumps(
        {n: importlib.import_module(f"src.agents.{n}.prompts").DESCRIPTION for n in names},
        sort_keys=True,
    )


def _eval_judge() -> str:
    from src.evaluation.suites import JUDGE_PROMPT  # noqa: PLC0415

    return JUDGE_PROMPT


def _mcp_instructions() -> str:
    from src.mcp.server_factory import INSTRUCTIONS  # noqa: PLC0415

    return json.dumps(INSTRUCTIONS, sort_keys=True)


PROMPTS: dict[str, Callable[[], str]] = {
    "rag.answer": _rag_answer,
    "rag.rerank_judge": _rerank_judge,
    "orchestration.synthesis": _synthesis,
    "orchestration.router": _router,
    "agents.system_template": _agent_template,
    "agents.descriptions": _agent_descriptions,
    "evaluation.judge": _eval_judge,
    "mcp.instructions": _mcp_instructions,
}


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def current() -> dict[str, str]:
    """name → SHA-256 of the prompt text in this code."""
    return {name: fingerprint(text()) for name, text in sorted(PROMPTS.items())}


def load_lock(path: Path = LOCK_FILE) -> dict[str, dict[str, object]]:
    data: dict[str, dict[str, object]] = json.loads(path.read_text(encoding="utf-8"))["prompts"]
    return data


def versions(path: Path = LOCK_FILE) -> dict[str, str]:
    """name → "v<version>+<sha prefix>" for provenance records."""
    lock = load_lock(path)
    return {
        name: f"v{lock[name]['version']}+{sha[:12]}" if name in lock else f"unlocked+{sha[:12]}"
        for name, sha in current().items()
    }


def drift(path: Path = LOCK_FILE) -> list[str]:
    """Prompts whose text no longer matches the lock (changed without a version bump)."""
    lock = load_lock(path)
    problems = [
        f"{name}: changed without a version bump"
        for name, sha in current().items()
        if name in lock and lock[name]["sha256"] != sha
    ]
    problems += [f"{name}: not in the lock file" for name in PROMPTS if name not in lock]
    problems += [
        f"{name}: in the lock but no longer exists" for name in lock if name not in PROMPTS
    ]
    return problems


def bump(path: Path = LOCK_FILE) -> list[str]:
    """Record new versions for changed or new prompts; returns what changed."""
    lock = load_lock(path) if path.exists() else {}
    changed = []
    for name, sha in current().items():
        entry = lock.get(name)
        if entry is None:
            lock[name] = {"version": 1, "sha256": sha}
            changed.append(f"{name}: new (v1)")
        elif entry["sha256"] != sha:
            version = int(str(entry["version"])) + 1
            lock[name] = {"version": version, "sha256": sha}
            changed.append(f"{name}: v{version}")
    for name in [n for n in lock if n not in PROMPTS]:
        del lock[name]
        changed.append(f"{name}: removed")
    payload = {"prompts": dict(sorted(lock.items()))}
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return changed
