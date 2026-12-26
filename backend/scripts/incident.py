"""Incident response (ADR-053, capability 19). Operator tool on the admin connection.

    uv run python -m scripts.incident open --severity sev2 --title "Model output drift" \\
        --summary "Answers cite the wrong policy" [--tenant <tenant id>] [--risk <risk id>]
    uv run python -m scripts.incident contain <id> --suspend-model euri:gpt-4.1-mini \\
        [--suspend-agent research] [--stop-runs] --note "INC: contain"
    uv run python -m scripts.incident restore <id> --activate-agent research [--resume-runs] \\
        [--approve-model euri:gpt-4.1-mini --evidence <passed evaluation run id>]
    uv run python -m scripts.incident resolve <id> --note "fixed"
    uv run python -m scripts.incident close <id> --review "root cause, impact, follow-ups"
    uv run python -m scripts.incident list | show <id>

Containment uses the platform's kill switches and records every action on the incident:
suspending a model (registry: every process stops calling it within ~15 s), suspending an
agent (its tool calls are denied within ~10 s), stopping all runs (the supervisor is suspended:
new runs get 503). Credentials are revoked with Vault (``vault lease revoke -prefix
database/creds/auronexa-app``) and recorded with ``--note``. Closing needs the post-incident
review. Without --tenant an incident is platform-wide (visible to every tenant's auditors).
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys

from src.config.settings import get_settings
from src.core.errors import AppError
from src.data.repositories.agent_registry import AgentRegistryRepository
from src.data.repositories.model_registry import ModelRegistryRepository
from src.data.repositories.oversight import OversightRepository
from src.db.session import Database, use_selector_event_loop_on_windows


async def _contain(args: argparse.Namespace, db: Database, actor: str) -> None:
    repo = OversightRepository(db)
    reason = f"incident {args.id}: {args.note or 'containment'}"
    if args.suspend_model:
        await ModelRegistryRepository(db).set_status(args.suspend_model, "suspended",
                                                     actor=actor, reason=reason)  # fmt: skip
        await repo.record_action(args.id, action="model.suspend", target=args.suspend_model,
                                 actor=actor, note=args.note)  # fmt: skip
    agents = AgentRegistryRepository(db)
    for agent in [a for a in (args.suspend_agent, "supervisor" if args.stop_runs else None) if a]:
        if not await agents.set_platform_status(agent, "suspended", reason):
            raise AppError(f"agent {agent} not found")
        await repo.record_action(args.id, action="agent.suspend", target=agent, actor=actor,
                                 note=args.note)  # fmt: skip
    if args.note and not (args.suspend_model or args.suspend_agent or args.stop_runs):
        await repo.record_action(args.id, action="note", target=None, actor=actor, note=args.note)
    current = await repo.incident(args.id)
    if current["status"] == "open":
        await repo.transition(args.id, "contained", actor=actor)


async def _restore(args: argparse.Namespace, db: Database, actor: str) -> None:
    repo = OversightRepository(db)
    reason = f"incident {args.id}: {args.note or 'restore'}"
    if args.approve_model:
        await ModelRegistryRepository(db).set_status(
            args.approve_model, "approved", actor=actor, reason=reason,
            evaluation_run_id=args.evidence,
        )  # fmt: skip
        await repo.record_action(args.id, action="model.approve", target=args.approve_model,
                                 actor=actor, note=args.evidence)  # fmt: skip
    agents = AgentRegistryRepository(db)
    for agent in [
        a for a in (args.activate_agent, "supervisor" if args.resume_runs else None) if a
    ]:
        await agents.set_platform_status(agent, "active", reason)
        await repo.record_action(args.id, action="agent.activate", target=agent, actor=actor,
                                 note=args.note)  # fmt: skip


async def run(args: argparse.Namespace) -> int:
    db = Database.from_url(get_settings().admin_database_url, pool_size=1)
    repo, actor = OversightRepository(db), args.actor
    try:
        if args.command == "list":
            for i in await repo.incidents():
                print(f"{i['id']}  {i['severity']}  {i['status']:9}  {i['scope']:8}  {i['title']}")
        elif args.command == "show":
            incident = await repo.incident(args.id)
            print(f"{incident['severity']} {incident['status']}: {incident['title']}")
            for a in incident["actions"]:
                print(f"  {a['at']:%Y-%m-%d %H:%M}  {a['action']:15} {a['target'] or '':30} "
                      f"{a['actor']}  {a['note'] or ''}")  # fmt: skip
        elif args.command == "open":
            incident = await repo.open_incident(
                severity=args.severity, title=args.title, summary=args.summary,
                opened_by=actor, tenant=args.tenant, risk_id=args.risk,
            )  # fmt: skip
            print(f"opened {incident['id']} ({incident['severity']}, {incident['scope']})")
        elif args.command == "contain":
            await _contain(args, db, actor)
            print(f"{args.id}: contained")
        elif args.command == "restore":
            await _restore(args, db, actor)
            print(f"{args.id}: restored")
        elif args.command == "resolve":
            if args.note:
                await repo.record_action(args.id, action="note", target=None, actor=actor,
                                         note=args.note)  # fmt: skip
            await repo.transition(args.id, "resolved", actor=actor)
            print(f"{args.id}: resolved")
        elif args.command == "close":
            await repo.transition(args.id, "closed", actor=actor, review=args.review)
            print(f"{args.id}: closed with review")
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
    show = sub.add_parser("show")
    show.add_argument("id")
    op = sub.add_parser("open")
    op.add_argument("--severity", choices=("sev1", "sev2", "sev3", "sev4"), required=True)
    op.add_argument("--title", required=True)
    op.add_argument("--summary", required=True)
    op.add_argument("--tenant")
    op.add_argument("--risk")
    contain = sub.add_parser("contain")
    contain.add_argument("id")
    contain.add_argument("--suspend-model")
    contain.add_argument("--suspend-agent")
    contain.add_argument("--stop-runs", action="store_true")
    contain.add_argument("--note")
    restore = sub.add_parser("restore")
    restore.add_argument("id")
    restore.add_argument("--approve-model")
    restore.add_argument("--evidence")
    restore.add_argument("--activate-agent")
    restore.add_argument("--resume-runs", action="store_true")
    restore.add_argument("--note")
    resolve = sub.add_parser("resolve")
    resolve.add_argument("id")
    resolve.add_argument("--note")
    close = sub.add_parser("close")
    close.add_argument("id")
    close.add_argument("--review", required=True)
    use_selector_event_loop_on_windows()
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
