"""Run evaluation suites; save, record (with provenance) and log them to MLflow (ADR-047).

    uv run python -m scripts.evaluate                          # offline: routing (keywords) + chunking
    uv run python -m scripts.evaluate --suite rag              # retrieval only (local embeddings)
    uv run python -m scripts.evaluate --suite rag --answers --judge   # + answers and LLM judge
    uv run python -m scripts.evaluate --suite routing --live   # Jev/LLM routing (1 LLM call each)
    uv run python -m scripts.evaluate --suite tools            # deterministic agents on the DB
    uv run python -m scripts.evaluate --suite tools --live     # agents with LLM tool loops
    uv run python -m scripts.evaluate --suite rag --answers --candidate anthropic:claude-haiku-5-5

Every run is checked against evaluation/thresholds.json and recorded in ``evaluation_runs`` for
the demo tenant with its models, prompt versions, dataset hash and code version (``--no-record``
skips that). ``--candidate`` evaluates one registered but unapproved model in place of the
approved chain, in this process only: a passed run is the evidence ``scripts.model_registry
approve`` requires.

Cost (live, approx.): routing 32 calls / ~8k tokens · rag answers 13 calls / ~20k tokens, judge
+12 calls / ~25k · tools --live ~45 calls / ~45k tokens. Offline suites make no network calls;
``--suite tools`` without ``--live`` uses the database and one RAG answer call.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import sys
import time
from pathlib import Path
from typing import Any

from src.config.settings import BACKEND_ROOT, REPO_ROOT, ModelSpec, get_settings
from src.core.decisions import DecisionService
from src.core.logging import configure_logging
from src.core.tenancy import DEMO_TENANT_ID, tenant_scope
from src.evaluation.provenance import build_provenance, check_thresholds, load_thresholds
from src.evaluation.suites import (
    EVAL_DIR,
    GOLDEN_RAG,
    JUDGE_PROMPT,
    JudgeScore,
    chunking_suite,
    load_golden,
    rag_suite,
    routing_suite,
    tools_suite,
)
from src.orchestration.routing import PortfolioRef, Router
from src.orchestration.runner import Caller
from src.rag.chunking import STRATEGIES
from src.rag.loaders import load_bytes
from src.rag.types import DocumentMeta

RESULTS = REPO_ROOT / "evaluation" / "results"
DATASETS = {
    "routing": EVAL_DIR / "routing_golden.json",
    "chunking": GOLDEN_RAG,
    "rag": GOLDEN_RAG,
    "tools": EVAL_DIR / "tools_golden.json",
}
PORTFOLIOS = [
    PortfolioRef("PF-A", "Portfolio A — Technology Growth"),
    PortfolioRef("PF-B", "Portfolio B — Balanced Multi-Asset"),
    PortfolioRef("PF-C", "Portfolio C — Dividend Income"),
]


class _NoOcr:
    def available(self) -> bool:
        return False

    def image_text(self, data: bytes) -> str:
        raise RuntimeError("OCR disabled for evaluation")

    def pdf_page_text(self, data: bytes, page_index: int) -> str:
        raise RuntimeError("OCR disabled for evaluation")


async def _container(live: bool, candidate: str | None = None) -> Any:
    from src.container import Container  # noqa: PLC0415 - heavy import only when needed

    settings = get_settings()
    if not live:  # no LLM anywhere in agents/routing/narrative (RAG answers still use the chain)
        settings = settings.model_copy(
            update={
                "agent_llm_tool_loop": False,
                "llm_narrative": False,
                "llm_routing": False,
                "typesafe_api_key": None,
            }
        )
    if candidate:  # the candidate replaces both chains for this run only
        spec = ModelSpec.parse(candidate)
        settings = settings.model_copy(update={"llm_provider": spec.provider,
                                               "llm_model": spec.model})  # fmt: skip
    container = Container.build(settings)
    await container.start_model_registry(background=False)  # approved models only (ADR-047)
    if candidate:
        container.model_registry = container.model_registry.with_candidate(
            candidate, ("answer", "agent", "judge")
        )
    return container


def _models(container: Any, *, chains: tuple[str, ...], retrieval: bool) -> list[str]:
    """The models this run actually exercised (recorded as provenance and approval scope)."""
    s = container.settings
    keys: set[str] = set()
    for chain in chains:
        specs = s.answer_chain if chain == "answer" else s.agent_chain
        keys |= {m.key for m in container.llm.approved(specs, chain)}
    if retrieval:
        keys.add(f"{s.embedding_provider}:{s.embedding_model}")
        if s.reranker == "cross_encoder":
            keys.add(f"local:{s.reranker_model}")
    return sorted(keys)


async def run_routing(live: bool, candidate: str | None) -> tuple[dict[str, Any], list[str]]:
    items = load_golden("routing")
    if not live:
        return await routing_suite(Router(DecisionService(None)), items, PORTFOLIOS), []
    container = await _container(True, candidate)
    try:
        with tenant_scope(DEMO_TENANT_ID):
            result = await routing_suite(await container.router(), items, PORTFOLIOS)
        return result, _models(container, chains=("answer",), retrieval=False)
    finally:
        await container.aclose()


def run_chunking() -> tuple[dict[str, Any], list[str]]:
    from src.providers.tokenizer import token_counter  # noqa: PLC0415

    manifest = json.loads((REPO_ROOT / "knowledge" / "manifest.json").read_text(encoding="utf-8"))
    corpus = {}
    for path in sorted((REPO_ROOT / "knowledge" / "samples").iterdir()):
        raw = manifest.get(path.name, {})
        meta = DocumentMeta(
            doc_type=str(raw.get("doc_type", "internal")),
            classification=str(raw.get("classification", "internal")),
            ticker=raw.get("ticker"),
            fiscal_period=raw.get("fiscal_period"),
        )
        corpus[path.name] = (load_bytes(path.read_bytes(), path.name, _NoOcr()), meta)
    return chunking_suite(corpus, load_golden("rag"), STRATEGIES, count=token_counter()), []


async def run_rag(
    answers: bool, judge: bool, candidate: str | None
) -> tuple[dict[str, Any], list[str]]:
    container = await _container(True, candidate)
    s = container.settings
    try:
        judge_fn = None
        if judge:
            model = container.llm.structured_model(JudgeScore, chain="answer", max_tokens=200)

            async def judge_fn(question: str, context: str, answer: str) -> JudgeScore | None:
                try:
                    result: JudgeScore = await model.ainvoke(
                        [
                            ("system", JUDGE_PROMPT),
                            (
                                "human",
                                f"Question: {question}\n\nContext:\n{context}\n\nAnswer: {answer}",
                            ),
                        ]
                    )
                    return result
                except Exception as exc:  # a failed judge call must not fail the suite
                    print(f"  judge failed: {type(exc).__name__}", file=sys.stderr)
                    return None

        with tenant_scope(DEMO_TENANT_ID):
            result = await rag_suite(
                container.knowledge, load_golden("rag"), answers=answers, judge=judge_fn
            )
        result["config"] = {
            "reranker": s.reranker,
            "embedding": f"{s.embedding_provider}:{s.embedding_model}",
        }
        chains = ("answer",) if answers or judge else ()
        return result, _models(container, chains=chains, retrieval=True)
    finally:
        await container.aclose()


async def run_tools(live: bool, candidate: str | None) -> tuple[dict[str, Any], list[str]]:
    container = await _container(live, candidate)
    try:
        await container.warm_up()  # as the API does at startup: no cold-load timeouts
        with tenant_scope(DEMO_TENANT_ID):
            runner = await container.build_runner(persist_approvals=False)

            async def run(question: str, role: str) -> dict[str, Any]:
                caller = Caller(tenant_id=str(DEMO_TENANT_ID), role=role, user_id=None)
                report: dict[str, Any] = await runner.run(question, caller)
                return report

            result = await tools_suite(run, load_golden("tools"))
        chains = ("answer", "agent") if live else ("answer",)
        return result, _models(container, chains=chains, retrieval=True)
    finally:
        await container.aclose()


async def record(
    suite: str,
    result: dict[str, Any],
    *,
    models: list[str],
    dataset: Path,
    params: dict[str, Any],
    candidate: str | None,
    actor: str,
    mlflow_run_id: str | None,
) -> str:
    """Store the run (pass/fail + provenance) for the demo tenant; returns the run id."""
    from src.container import Container  # noqa: PLC0415
    from src.data.repositories.evaluations import EvaluationRepository  # noqa: PLC0415

    base = suite.removesuffix("-live")
    thresholds = load_thresholds().get(base, {})
    failures = check_thresholds(result["metrics"], thresholds)
    provenance = build_provenance(
        suite=suite, models=models, dataset=dataset,
        config=params | result.get("config", {}), candidate=candidate,
    )  # fmt: skip
    container = Container.build(get_settings())
    try:
        with tenant_scope(DEMO_TENANT_ID):
            return await EvaluationRepository(container._require_db()).record(
                suite=suite,
                status="failed" if failures else "passed",
                metrics=result["metrics"],
                thresholds=thresholds,
                failures=failures,
                models=models,
                provenance=provenance,
                started_by=actor,
                mlflow_run_id=mlflow_run_id,
            )
    finally:
        await container.aclose()


def save_and_log(suite: str, result: dict[str, Any], params: dict[str, Any], mlflow: bool) -> str:
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"{suite}.json"
    payload = {"suite": suite, "params": params, "at": time.strftime("%Y-%m-%dT%H:%M:%S")} | result
    path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"\n[{suite}] " + "  ".join(f"{k}={v}" for k, v in result["metrics"].items()))
    for name, values in result.get("strategies", {}).items():
        print(f"  {name:16s} {values}")
    for row in result.get("items", []):
        flag = row.get("correct", row.get("rank", row.get("tool_recall")))
        if row.get("refusal"):
            flag = row.get("refused")  # refusal items have no rank; a correct refusal passes
        failed = "failed" in row.get("status", [])
        if flag in (False, None, 0, 0.0) or row.get("missing_tools") or failed:
            print(f"  ✗ {row}")
    print(f"  saved {path.relative_to(REPO_ROOT)}")
    run_id = ""
    if mlflow:
        from src.evaluation.tracking import log_suite  # noqa: PLC0415
        from src.ml.registry import tracking_uri_for  # noqa: PLC0415

        uri = tracking_uri_for(get_settings().mlflow_url, BACKEND_ROOT)
        run_id = log_suite(uri, suite, result, params, path)
        print(f"  mlflow run {run_id}")
    return run_id


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]  # Windows console
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--suite", choices=["routing", "chunking", "rag", "tools", "offline"], default="offline"
    )
    parser.add_argument("--live", action="store_true", help="use the LLM chains (spends quota)")
    parser.add_argument("--answers", action="store_true", help="rag: also generate answers")
    parser.add_argument(
        "--judge", action="store_true", help="rag: LLM-as-judge (implies --answers)"
    )
    parser.add_argument("--candidate", help="evaluate a registered, unapproved provider:model")
    parser.add_argument("--no-mlflow", action="store_true")
    parser.add_argument("--no-record", action="store_true", help="do not store the run")
    parser.add_argument(
        "--actor", default=f"cli:{getpass.getuser()}", help="recorded as started_by"
    )
    args = parser.parse_args()
    configure_logging("WARNING")
    loop = asyncio.SelectorEventLoop
    suites = ["routing", "chunking"] if args.suite == "offline" else [args.suite]
    failed = False
    for suite in suites:
        params = {
            "live": args.live, "answers": args.answers or args.judge, "judge": args.judge,
            "candidate": args.candidate,
        }  # fmt: skip
        if suite == "routing":
            result, models = asyncio.run(run_routing(args.live, args.candidate), loop_factory=loop)
        elif suite == "chunking":
            result, models = run_chunking()
        elif suite == "rag":
            result, models = asyncio.run(
                run_rag(args.answers or args.judge, args.judge, args.candidate), loop_factory=loop
            )
        else:
            result, models = asyncio.run(run_tools(args.live, args.candidate), loop_factory=loop)
        name = suite if not args.live else f"{suite}-live"
        mlflow_id = save_and_log(name, result, params, not args.no_mlflow)
        if args.no_record:
            continue
        base = name.removesuffix("-live")
        failures = check_thresholds(result["metrics"], load_thresholds().get(base, {}))
        run_id = asyncio.run(
            record(name, result, models=models, dataset=DATASETS[suite], params=params,
                   candidate=args.candidate, actor=args.actor,
                   mlflow_run_id=mlflow_id or None),
            loop_factory=loop,
        )  # fmt: skip
        verdict = "FAILED: " + "; ".join(failures) if failures else "passed"
        print(f"  evaluation run {run_id} {verdict} (models: {', '.join(models) or 'none'})")
        failed = failed or bool(failures)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
