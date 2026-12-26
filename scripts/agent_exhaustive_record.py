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

from agent_exhaustive_scope import (
    VALID_STATUSES,
    _NATIVE_MAX_ENTRIES,
    _exact_exhaustive_policy,
    load_manifest,
    record_item_status,
    unexamined_batch,
)

SCRIPT = Path(__file__).resolve()
RESOLVED = tuple(status for status in VALID_STATUSES if status != "unexamined")


def _validate_cli_options(items: list[str], status: str | None, *, use_probe: bool = True) -> dict:
    missing = bool(items) and not status
    expected = {"valid": not missing, "error": "--item needs --status" if missing else None}
    if not use_probe:
        return expected
    return _exact_exhaustive_policy(
        "exhaustive-record-policy",
        {"kind": "validate_cli", "has_items": bool(items), "status": status},
        expected,
    )


def _plan_record_updates(
    explicit_items: list[str], remaining: str | None, status: str | None, unexamined: list[str],
    *, use_probe: bool = True,
) -> dict:
    explicit = set(explicit_items)
    updates = [[item, status] for item in explicit_items]
    if remaining:
        updates.extend([item, remaining] for item in unexamined if item not in explicit)
    if not updates:
        expected = {"valid": False, "error": "name items with --item, or pass --remaining", "updates": []}
    else:
        expected = {"valid": True, "error": None, "updates": updates}
    if not use_probe:
        return expected
    payload = {
        "kind": "plan_and_count", "explicit_items": list(explicit_items),
        "remaining": remaining, "status": status, "unexamined": list(unexamined),
    }
    return _exact_exhaustive_policy("exhaustive-record-policy", payload, expected)


def _remaining_plan(manifest: dict, items: list[str], remaining: str, status: str | None) -> dict:
    # Keep reasons and other manifest metadata out of the completion request.
    entries = [[key, entry["status"]] for key, entry in manifest.items()
               if isinstance(entry, dict) and isinstance(entry.get("status"), str)]
    pending = [key for key, state in entries if state == "unexamined"]
    expected = _plan_record_updates(items, remaining, status, pending, use_probe=False)
    if not entries or len(manifest) > _NATIVE_MAX_ENTRIES or len(items) > _NATIVE_MAX_ENTRIES:
        return expected
    return _exact_exhaustive_policy("exhaustive-remaining-plan", {
        "entries": entries, "explicit_items": items, "remaining": remaining, "status": status,
    }, expected)


def _count_manifest_statuses(items: dict, *, use_probe: bool = True) -> dict[str, int]:
    statuses = [entry.get("status") if isinstance(entry, dict) and isinstance(entry.get("status"), str) else None
                for entry in items.values()]
    counts: dict[str, int] = {}
    for state in statuses:
        label = state if state is not None else "unexamined"
        counts[label] = counts.get(label, 0) + 1
    if not use_probe:
        return counts
    return _exact_exhaustive_policy(
        "exhaustive-record-policy",
        {"kind": "count_statuses", "statuses": statuses},
        {"counts": counts},
    )["counts"]


def record_command(evidence: Path) -> str:
    """The command a finish failure names, for this run's manifest."""
    return (f"python3 {SCRIPT} --evidence {evidence} --item <ID> --status verified_done|preserved|blocked "
            f"[--reason \"...\"], or --remaining preserved --reason \"outside this request\"")


def record(evidence: Path, *, items: list[str], remaining: str | None, status: str | None, reason: str) -> dict:
    """Apply the states and return the manifest's item counts."""
    data = load_manifest(evidence)
    if data is None:
        raise FileNotFoundError(f"no exhaustive manifest beside {evidence}")
    large = len(data["items"]) > 16
    if large and remaining:
        planned = _remaining_plan(data["items"], items, remaining, status)
    else:
        pending = unexamined_batch(data["items"]) if remaining else []
        planned = _plan_record_updates(items, remaining, status, pending, use_probe=large or (not items and not remaining))
    if not planned["valid"]:
        raise ValueError(planned["error"])
    for item, target_status in planned["updates"]:
        data = record_item_status(evidence, item, target_status, reason)
    counts = _count_manifest_statuses(data["items"], use_probe=large)
    return {"recorded": len(planned["updates"]), "counts": counts}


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
        checked = _validate_cli_options(args.item, args.status, use_probe=True)
        parser.error(checked["error"] or "--item needs --status")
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
