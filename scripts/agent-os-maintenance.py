#!/usr/bin/env python3
"""Run bounded Moru Core recovery and retention maintenance."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agent_os_maintenance import (
    DEFAULT_RETENTION_SECONDS,
    evaluate_maintenance_retention_options,
    format_batch_report,
    plan_maintenance_checkout_sweep,
    run_all_maintenance,
    run_maintenance,
    summarize_maintenance_batch,
    validate_maintenance_cli_args,
)
from agent_run_evidence import DEFAULT_ORPHAN_AFTER_SECONDS


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Maintain Moru Core runtime state")
    parser.add_argument(
        "--project",
        type=Path,
        default=Path.cwd(),
        help="the checkout to maintain; with --all-projects, the Moru root",
    )
    parser.add_argument(
        "--all-projects",
        action="store_true",
        help=(
            "maintain the Moru root, every project in ~/.moru/projects.json, every "
            "checkout with Moru run state directly under a search root, and their "
            "linked worktrees under .moru/worktrees"
        ),
    )
    parser.add_argument(
        "--projects-registry",
        type=Path,
        default=None,
        help="projects registry to read instead of ~/.moru/projects.json",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report per-project counts and change nothing",
    )
    parser.add_argument("--stale-after-seconds", type=int, default=3600)
    parser.add_argument("--retention-seconds", type=int, default=DEFAULT_RETENTION_SECONDS)
    parser.add_argument(
        "--orphan-after-seconds", type=int, default=DEFAULT_ORPHAN_AFTER_SECONDS
    )
    parser.add_argument("--max-records", type=int, default=100)
    args = parser.parse_args(argv)
    options = {
        "retention_seconds": args.retention_seconds,
        "stale_after_seconds": args.stale_after_seconds,
        "max_records": args.max_records,
        "orphan_after_seconds": args.orphan_after_seconds,
    }
    if not args.all_projects:
        raw = sys.argv[1:] if argv is None else argv
        if isinstance(raw, list) and all(type(item) is str for item in raw):
            validate_maintenance_cli_args(raw, default_project=str(Path.cwd()))
        print(json.dumps(
            run_maintenance(args.project, dry_run=args.dry_run, **options),
            sort_keys=True,
        ))
        return 0

    summary = run_all_maintenance(
        args.project,
        projects_registry=args.projects_registry,
        dry_run=args.dry_run,
        **options,
    )
    projects = summary["projects"]
    failed = sum("error" in result for result in projects.values())
    for line in format_batch_report(projects, dry_run=args.dry_run, failed=failed):
        print(line)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
