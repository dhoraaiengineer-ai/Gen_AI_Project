"""Prompt version lock, run provenance, thresholds and citation metrics (ADR-047)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.evaluation.metrics import citation_source_accuracy, citation_validity, cited
from src.evaluation.provenance import build_provenance, check_thresholds
from src.evaluation.suites import GOLDEN_RAG
from src.governance import prompts


def test_every_prompt_matches_its_locked_version() -> None:
    """A prompt edited without ``scripts.prompts --bump`` fails here (provenance, cap. 17)."""
    assert prompts.drift() == []


def test_a_changed_prompt_gets_a_new_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = tmp_path / "prompts.lock.json"
    prompts.bump(lock)
    assert all(v["version"] == 1 for v in prompts.load_lock(lock).values())
    monkeypatch.setitem(prompts.PROMPTS, "rag.answer", lambda: "a different answer prompt")
    assert prompts.drift(lock) == ["rag.answer: changed without a version bump"]
    assert prompts.bump(lock) == ["rag.answer: v2"]
    assert prompts.drift(lock) == []
    assert prompts.versions(lock)["rag.answer"].startswith("v2+")


def test_provenance_pins_models_prompts_dataset_and_code() -> None:
    p = build_provenance(suite="rag", models=["local:b", "euri:a"], dataset=GOLDEN_RAG,
                         config={"k": 5})  # fmt: skip
    assert p["models"] == ["euri:a", "local:b"]
    assert len(p["dataset"]["sha256"]) == 64 and p["dataset"]["path"] == "knowledge/golden_qa.json"
    assert set(p["prompts"]) == set(prompts.PROMPTS)
    assert p["code_version"] and p["python"]
    assert len(p["dependency_locks"]["backend/uv.lock"]) == 64
    json.dumps(p)  # storable as JSONB


def test_thresholds_verdict() -> None:
    limits = {"recall_at_5": 0.9, "faithfulness": 0.85}
    assert check_thresholds({"recall_at_5": 1.0, "faithfulness": 0.9}, limits) == []
    assert check_thresholds({"recall_at_5": 0.8}, limits) == ["recall_at_5 0.8 < 0.9"]
    assert check_thresholds({"recall_at_5": 1.0}, {}) == ["no thresholds defined for this suite"]


def test_citation_metrics() -> None:
    answer = "The limit is 25% of NAV [1]. Breaches are escalated [3]. Reviews are weekly [7]."
    labels = ['risk_policy.md, section "Limits"', "memo.pdf, p. 2", "risk_policy.md, rows 3-4"]
    assert cited(answer) == [1, 3, 7]
    assert citation_validity(answer, len(labels)) == pytest.approx(2 / 3)
    assert citation_source_accuracy(answer, labels, "risk_policy.md") == 1.0
    assert citation_source_accuracy(answer, labels, "memo.pdf") == 0.0  # [2] never cited
    assert citation_validity("No citations here.", 3) == 1.0
