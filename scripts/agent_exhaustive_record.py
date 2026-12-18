#!/usr/bin/env python3
"""Record how each item of a run's exhaustive manifest was resolved.

Owner: the command line for `exhaustive-manifest.json` item states (a worker resolves items it examined, or marks
the items outside its request as preserved, so finish no longer waits on them).
Allowed imports: Python standard library, `agent_exhaustive_scope`.
Forbidden imports: network, provider SDKs, Git mutation.
Callers/tests: finish failures from `agent_exhaustive_scope.exhaustive_completion_failures`;
`tests/test_agent_exhaustive_record.py`.
Verification: `PYTHONPATH=tests:scripts python3 -m unittest test_agent_exhaustive_record`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agent_exhaustive_scope import VALID_STATUSES, load_manifest, record_item_status

SCRIPT = Path(__file__).resolve()
RESOLVED = tuple(status for status in VALID_STATUSES if status != "unexamined")


def record_command(evidence: Path) -> str:
    """The command a finish failure names, for this run's manifest."""
    return (f"python3 {SCRIPT} --evidence {evidence} --item <ID> --status verified_done|preserved|blocked "
            f"[--reason \"...\"], or --remaining preserved --reason \"outside this request\"")


def record(evidence: Path, *, items: list[str], remaining: str | None, status: str | None, reason: str) -> dict:
    """Apply the states and return the manifest's item counts."""
    data = load_manifest(evidence)
    if data is None:
        raise FileNotFoundError(f"no exhaustive manifest beside {evidence}")
    targets = list(items)
    if remaining:
        targets += [item for item, entry in data["items"].items()
                    if isinstance(entry, dict) and entry.get("status") == "unexamined" and item not in targets]
    if not targets:
        raise ValueError("name items with --item, or pass --remaining")
    for item in targets:
        data = record_item_status(evidence, item, remaining if remaining and item not in items else status, reason)
    counts: dict[str, int] = {}
    for entry in data["items"].values():
        state = entry.get("status") if isinstance(entry, dict) else "unexamined"
        counts[state] = counts.get(state, 0) + 1
    return {"recorded": len(targets), "counts": counts}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--evidence", required=True, help="the run's preflight.json")
    parser.add_argument("--item", action="append", default=[], help="a manifest item id (repeatable)")
    parser.add_argument("--status", choices=RESOLVED, help="state for every --item")
    parser.add_argument("--remaining", choices=("preserved", "blocked"),
                        help="state for every item still unexamined (items outside this request)")
    parser.add_argument("--reason", default="", help="why; required for preserved and blocked")
    args = parser.parse_args(argv)
    if args.item and not args.status:
        parser.error("--item needs --status")
    try:
        result = record(Path(args.evidence), items=args.item, remaining=args.remaining, status=args.status,
                        reason=args.reason)
    except (OSError, ValueError, KeyError) as error:
        print(f"exhaustive record failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
