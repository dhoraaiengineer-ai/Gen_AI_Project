"""Agent kill switch: suspend, revoke or reactivate a platform agent (ADR-042).

    uv run python -m scripts.agent_status list
    uv run python -m scripts.agent_status set market suspended --reason "INC-12: unexpected tool use"
    uv run python -m scripts.agent_status set market active --reason "INC-12 resolved"

A reason is mandatory and stored with the record. Every API and MCP process denies the agent's
tool calls within the registry cache window (about 10 seconds). Operator tool: it acts on
platform-scoped agents for every tenant.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from src.config.settings import get_settings
from src.core.tenancy import DEMO_TENANT_ID
from src.data.repositories.agent_registry import STATUSES, AgentRegistryRepository
from src.db.session import Database, use_selector_event_loop_on_windows


async def run(args: argparse.Namespace) -> int:
    db = Database.from_url(get_settings().session_database_url, pool_size=1)
    repo = AgentRegistryRepository(db)
    try:
        if args.command == "list":
            for a in await repo.list_visible(str(DEMO_TENANT_ID)):
                print(f"{a['key']:12} {a['scope']:9} {a['status']:10} risk={a['riskLevel']:7} "
                      f"tools={len(a['allowedTools'])}")  # fmt: skip
            return 0
        changed = await repo.set_platform_status(args.agent, args.status, args.reason)
        print(f"{args.agent}: {'now ' + args.status if changed else 'not found (no change)'}")
        return 0 if changed else 1
    finally:
        await db.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    setter = sub.add_parser("set")
    setter.add_argument("agent")
    setter.add_argument("status", choices=STATUSES)
    setter.add_argument("--reason", required=True)
    use_selector_event_loop_on_windows()
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
