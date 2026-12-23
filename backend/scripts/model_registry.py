"""Model registry operations (ADR-047). Operator tool on the admin connection.

    uv run python -m scripts.model_registry list
    uv run python -m scripts.model_registry history euri:gpt-4.1-mini
    uv run python -m scripts.model_registry register anthropic:claude-opus-5-5 \\
        --purposes answer,agent --hosting external --max-classification internal
    uv run python -m scripts.model_registry approve anthropic:claude-haiku-5-5 \\
        --evidence <evaluation run id> --reason "passed rag answers + judge"
    uv run python -m scripts.model_registry suspend groq:openai/gpt-oss-20b --reason "INC-31"
    uv run python -m scripts.model_registry retire gemini:gemini-3.8-flash --reason "replaced"

Approval needs a *passed* evaluation run that covered the model (``scripts.evaluate
--candidate``). Suspension is the model kill switch: every API and MCP process stops calling the
model within the registry refresh window (about 15 seconds) and falls back to the next approved
model or a deterministic answer. Every change is kept in model_registry_history.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys

from src.config.settings import get_settings
from src.core.domain import MODEL_HOSTING
from src.core.errors import AppError
from src.data.repositories.model_registry import EVALUATION_TENANT, ModelRegistryRepository
from src.db.session import Database, use_selector_event_loop_on_windows

STATUS_FOR = {"approve": "approved", "suspend": "suspended", "retire": "retired",
              "propose": "proposed"}  # fmt: skip


async def run(args: argparse.Namespace) -> int:
    db = Database.from_url(get_settings().admin_database_url, pool_size=1)
    repo = ModelRegistryRepository(db)
    actor = args.actor
    try:
        if args.command == "list":
            for m in await repo.list_models():
                print(f"{m['key']:44} {m['status']:9} {','.join(m['purposes']):22} "
                      f"{m['hosting']:8} max={m['maxClassification']:12} "
                      f"by={m['approvedBy'] or '-'}")  # fmt: skip
            return 0
        if args.command == "history":
            for h in await repo.history(args.model):
                print(f"{h['at']:%Y-%m-%d %H:%M} {h['from'] or '-':9} -> {h['to']:9} "
                      f"{h['actor']}: {h['reason']}"
                      + (f" (evidence {h['evaluationRunId']})" if h["evaluationRunId"] else ""))  # fmt: skip
            return 0
        if args.command == "register":
            model_id = await repo.register(
                args.model,
                purposes=[p.strip() for p in args.purposes.split(",") if p.strip()],
                hosting=args.hosting,
                max_classification=args.max_classification,
                actor=actor,
                version=args.version,
                notes=args.notes,
            )
            print(f"{args.model}: registered as proposed ({model_id})")
            return 0
        view = await repo.set_status(
            args.model,
            STATUS_FOR[args.command],
            actor=actor,
            reason=args.reason,
            evaluation_run_id=getattr(args, "evidence", None),
            evidence_tenant=getattr(args, "evidence_tenant", None) or EVALUATION_TENANT,
        )
        print(f"{view['key']}: now {view['status']}")
        return 0
    except AppError as exc:
        print(f"refused: {exc.message}", file=sys.stderr)
        return 1
    finally:
        await db.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--actor", default=f"operator:{getpass.getuser()}")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    history = sub.add_parser("history")
    history.add_argument("model")
    register = sub.add_parser("register")
    register.add_argument("model")
    register.add_argument("--purposes", required=True)
    register.add_argument("--hosting", choices=MODEL_HOSTING, required=True)
    register.add_argument(
        "--max-classification",
        choices=("public", "internal", "restricted", "confidential"),
        default="internal",
    )
    register.add_argument("--version", default="provider-managed")
    register.add_argument("--notes")
    for command in STATUS_FOR:
        change = sub.add_parser(command)
        change.add_argument("model")
        change.add_argument("--reason", required=True)
        if command == "approve":
            change.add_argument("--evidence", required=True, help="passed evaluation run id")
            change.add_argument("--evidence-tenant", help="tenant that recorded the run")
    use_selector_event_loop_on_windows()
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
