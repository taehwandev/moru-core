#!/usr/bin/env python3
"""Print the content-free Moru Core runtime status snapshot."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def _native_cli(argv: list[str]) -> int | None:
    if (os.environ.get("MORU_LAUNCHER_BACKEND") == "python"
            or os.environ.get("MORU_STATUS_NATIVE_DECLINED") == "1"):
        return None
    launcher = Path.home() / ".moru/bin/moru-hook"
    binary = launcher.with_name("moru-hook-native")
    if not binary.is_file():
        return None
    env = {**os.environ, "MORU_HOME": str(Path(__file__).resolve().parents[1])}
    env["MORU_HOOK_SOFT_FAIL"] = "0"
    try:
        done = subprocess.run(
            [str(binary), str(launcher), "agent-os-status", "--native-probe", *argv],
            env=env, capture_output=True, timeout=10,
        )
        if done.returncode == 0 and done.stdout and not done.stderr:
            output = done.stdout.decode("utf-8")
        else:
            return None
    except (OSError, UnicodeDecodeError, subprocess.TimeoutExpired):
        return None
    sys.stdout.write(output)
    return done.returncode


def _native_goal_report(rollout: Path, work_type: str) -> dict | None:
    if os.environ.get("MORU_LAUNCHER_BACKEND", "auto") not in {"auto", "rust"}:
        return None
    launcher = Path.home() / ".moru/bin/moru-hook"
    binary = launcher.with_name("moru-hook-native")
    if not binary.is_file():
        return None
    env = {**os.environ, "MORU_HOME": str(Path(__file__).resolve().parents[1]),
           "MORU_HOOK_SOFT_FAIL": "0"}
    try:
        result = subprocess.run(
            [binary, launcher, "--goal-rollout-usage-probe", rollout, work_type],
            env=env, capture_output=True, timeout=10,
        )
        if result.returncode == 0 and not result.stderr:
            report = json.loads(result.stdout)
            if isinstance(report, dict) and report.get("schemaVersion") == 1:
                return report
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Show Moru Core runtime status")
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--validate", action="store_true", help="validate the external status contract")
    reports = parser.add_mutually_exclusive_group()
    reports.add_argument("--efficiency-trends", action="store_true", help="report content-free run efficiency and cohort trends")
    reports.add_argument("--goal-usage", type=Path, metavar="ROLLOUT", help="report aggregate Codex Goal turn usage from one local rollout")
    parser.add_argument("--work-type", choices=("unknown", "fix", "feature", "refactor", "review", "validation"), default="unknown",
                        help="operator-supplied cohort for --goal-usage")
    parser.add_argument("--all-projects", action="store_true", help="aggregate across governed projects under --workspace-root")
    parser.add_argument("--workspace-root", type=Path, default=Path.home() / "git", help="workspace root for --all-projects")
    parser.add_argument("--month", default="", help="optional YYYY-MM prefix filter for efficiency trends")
    parser.add_argument("--spill-db", type=Path, default=None, help="override Spill events.sqlite3 path")
    parser.add_argument("--codex-db", type=Path, default=None, help="override Codex state_5.sqlite path")
    args = parser.parse_args()
    if args.goal_usage is not None:
        from agent_goal_usage import goal_usage

        report = _native_goal_report(args.goal_usage, args.work_type)
        if report is None:
            try:
                with args.goal_usage.open(encoding="utf-8", errors="replace") as rollout:
                    report = goal_usage(rollout, work_type=args.work_type)
            except OSError:
                parser.exit(1, "Could not read the Codex rollout.\n")
        print(json.dumps(report, sort_keys=True))
        return 0
    if not args.efficiency_trends or args.all_projects:
        native = _native_cli(sys.argv[1:])
        if native is not None:
            return native
    from agent_observability import discover_governed_projects, efficiency_trend_snapshot, status_snapshot

    if args.efficiency_trends:
        projects = discover_governed_projects(args.workspace_root) if args.all_projects else [args.project]
        trends = efficiency_trend_snapshot(
            projects,
            spill_db=args.spill_db,
            codex_db=args.codex_db,
            month=args.month,
        )
        print(json.dumps(trends, ensure_ascii=False, sort_keys=True))
        return 0
    snapshot = status_snapshot(args.project)
    if args.validate:
        from agent_os_api import validate_status_snapshot

        failures = validate_status_snapshot(snapshot)
        print(json.dumps({"valid": not failures, "failures": failures, "snapshot": snapshot}, ensure_ascii=False, sort_keys=True))
        return 0 if not failures else 1
    print(json.dumps(snapshot, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
