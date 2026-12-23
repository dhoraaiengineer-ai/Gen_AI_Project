"""Prompt version lock (ADR-047).

uv run python -m scripts.prompts            # check: exit 1 if a prompt changed without a bump
uv run python -m scripts.prompts --bump     # record new versions in evaluation/prompts.lock.json
"""

from __future__ import annotations

import argparse
import sys

from src.governance.prompts import LOCK_FILE, bump, drift, versions


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bump", action="store_true", help="record changed prompts")
    args = parser.parse_args()
    if args.bump:
        changes = bump()
        print("\n".join(changes) if changes else "no prompt changes")
        print(f"updated {LOCK_FILE.name}: commit it with the prompt change")
        return 0
    problems = drift()
    for name, version in versions().items():
        print(f"{name:26s} {version}")
    if problems:
        print("\n" + "\n".join(problems) + "\nrun: uv run python -m scripts.prompts --bump")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
