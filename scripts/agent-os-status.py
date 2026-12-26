#!/usr/bin/env python3
"""Print the content-free Moru Core runtime status snapshot."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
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


def _goal_report_matches_reference(report: object, work_type: str) -> bool:
    if (not isinstance(report, dict) or report.keys() != {"schemaVersion", "workType", "goal", "coverage"}
            or type(report["schemaVersion"]) is not int or report["schemaVersion"] != 1
            or report["workType"] != work_type):
        return False
    goal, coverage = report["goal"], report["coverage"]
    counters = {"turns", "zeroUsageRecordTurns", "usageRecords", "freshInput", "cachedInput",
                "cacheWriteInput", "output"}
    percentiles = {"freshInputPlusOutputP90", "usageRecordsP90"}
    medians = {"freshInputPlusOutputMedian", "usageRecordsMedian"}
    if (not isinstance(goal, dict)
            or goal.keys() != counters | percentiles | medians | {"topDecileTokenShare"}
            or not isinstance(coverage, dict)
            or coverage.keys() != {"invalidLines", "duplicateRecords", "orphanUsageRecords",
                                   "unkeyedUsageRecords", "usageWithoutTotals", "supersededTurns", "openTurns",
                                   "manualTurns", "manualUsageRecords", "unknownTurns", "unknownUsageRecords"}):
        return False
    for count in (*coverage.values(), *(goal[key] for key in counters)):
        if type(count) is not int or not 0 <= count < 2**64:
            return False
    for key in percentiles | medians:
        value = goal[key]
        if not goal["turns"]:
            if value is not None:
                return False
            continue
        expected = float if key in medians and goal["turns"] % 2 == 0 else int
        if type(value) is not expected or not 0 <= value < 2**64:
            return False
    share = goal["topDecileTokenShare"]
    if goal["freshInput"] or goal["output"]:
        return type(share) is float and 0 <= share <= 1
    return share is None


def _goal_report_matches(report: object, work_type: str) -> bool:
    """Only the aggregate schema may cross from a local rollout into stdout."""
    expected = _goal_report_matches_reference(report, work_type)
    from support.native_probe_transport import NativeProbe

    try:
        reply = NativeProbe.request("--completion-probe", "os-status-goal-schema", {
            "report": report, "work_type": work_type,
        })
    except (TypeError, ValueError):
        reply = None
    if isinstance(reply, dict) and set(reply) == {"valid"} and reply["valid"] is expected:
        return reply["valid"]
    return expected


def _native_goal_report(rollout: Path, work_type: str) -> dict | None:
    # The status launcher already attempted the same rollout reader. Do not
    # replay a possibly long prefix just to reach the same unsupported record.
    if (os.environ.get("MORU_STATUS_NATIVE_DECLINED") == "1"
            or os.environ.get("MORU_LAUNCHER_BACKEND", "auto") not in {"auto", "rust"}):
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
        if result.returncode == 0 and not result.stderr and len(result.stdout) <= 4096:
            report = json.loads(result.stdout)
            if _goal_report_matches(report, work_type):
                return report
    except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired):
        pass
    return None


def _exact_cli_policy(payload: dict, expected: dict) -> dict:
    from support.native_probe_transport import NativeProbe

    reply = NativeProbe.request("--completion-probe", "os-status-cli-policy", payload)
    if isinstance(reply, dict) and reply == expected and all(type(reply[k]) is type(expected[k]) for k in expected):
        return reply
    return expected


def _long_runs_roots(project: Path) -> list[tuple[str, Path, int]]:
    is_git_file, common_dir_name, common_parent = (project / ".git").is_file(), None, None
    expected_rows: list[list] = [["셸", f"{project}/.moru/shell-runs", 45], ["HQ", f"{project}/.moru/hq/runs", 300]]
    if is_git_file:
        from claude_worktree_gate import git_common_dir
        common = git_common_dir(project)
        if common:
            common_dir_name, common_parent = common.name, str(common.parent)
            if common.name == ".git" and common.parent != project:
                expected_rows.append(["HQ", f"{common.parent}/.moru/hq/runs", 300])
    plan = _exact_cli_policy({"kind": "long_runs_roots_plan", "project": str(project), "is_git_file": is_git_file,
                              "common_dir_name": common_dir_name, "common_parent": common_parent},
                             {"roots": expected_rows})
    return [(src, Path(path), int(stale)) for src, path, stale in plan["roots"]]


def _render_long_runs_table(rows: list[tuple[str, str]], *, use_native: bool = True) -> list[str]:
    expected = (["종류\t상태\t실행 / 단계\t시작\t마지막 갱신\t로그", *(ln for _, ln in sorted(rows, reverse=True))]
                if rows else ["기록된 긴 실행이 없습니다."])
    if use_native and len(rows) <= 512:
        return _exact_cli_policy({"kind": "long_runs_table_render", "rows": [[w, ln] for w, ln in rows]},
                                 {"lines": expected})["lines"]
    return expected


def _long_run_snapshot(rows, observations):
    from support.native_probe_transport import NativeProbe

    expected = _render_long_runs_table(rows, use_native=not rows)
    if not rows or len(rows) > 512 or len(rows) != len(observations):
        return expected
    try:
        reply = NativeProbe.request("--completion-probe", "os-status-long-runs", {"rows": observations})
    except (OSError, RuntimeError, ValueError):
        return expected
    if type(reply) is dict and reply == {"lines": expected}:
        return reply["lines"]
    return expected


def show_long_runs(project: Path) -> None:
    from agent_sub_run import _read

    project = project.resolve()
    labels = {"starting": "시작 중", "running": "실행 중", "done": "완료", "failed": "실패",
              "timed_out": "시간 초과", "quota_limited": "사용 한도 중단", "stopped": "중단",
              "permission_needed": "권한 필요", "decision_needed": "결정 필요"}
    rows = []
    observations = []
    now = datetime.now(timezone.utc)
    roots = _long_runs_roots(project)
    for source, root, stale_seconds in roots:
        if not root.is_dir() or root.resolve() != root:
            continue
        for folder in root.iterdir():
            if folder.is_symlink() or not folder.is_dir() or not folder.name.isprintable():
                continue
            doc = _read(folder / "status.json") or {}
            state = doc.get("state")
            status = labels.get(state, "확인 필요") if isinstance(state, str) else "확인 필요"
            stamp = doc.get("updatedAt") or doc.get("startedAt")
            try:
                updated = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                age = (now - updated).total_seconds()
            except (AttributeError, TypeError, ValueError, OverflowError):
                updated, age = None, float("inf")
            if state == "failed" and doc.get("quotaLimited") is True:
                status = "사용 한도 중단"
            elif source == "HQ" and state == "superseded":
                status = "교체됨"
            elif source == "HQ" and state == "paused" and doc.get("usagePause") is True:
                status = "사용량 일시 중지"
            elif state in ("starting", "running") and age >= stale_seconds:
                status = "확인 필요"
            name = folder.name
            if source == "셸":
                name = " · ".join(s for s in (doc.get("name"), doc.get("phase"))
                                  if isinstance(s, str) and s.isprintable()) or name
            log = folder / ("output.log" if source == "셸" else "events.ndjson")
            when = updated.astimezone(timezone.utc).isoformat(timespec="seconds") if updated else "—"
            started = doc.get("startedAt")
            started = started if isinstance(started, str) and started.isprintable() else "—"
            log_rel = os.path.relpath(log, project)
            expected_line = f"{source}\t{status}\t{name}\t{started}\t{when}\t{log_rel}"
            rows.append((when, expected_line))
            if len(rows) > 512:
                continue
            doc_name = doc.get("name") if isinstance(doc.get("name"), str) and doc.get("name").isprintable() else None
            doc_phase = doc.get("phase") if isinstance(doc.get("phase"), str) and doc.get("phase").isprintable() else None
            observations.append({
                "source": source, "folder_name": folder.name,
                "state": state if isinstance(state, str) else None,
                "quota_limited": doc.get("quotaLimited") is True,
                "usage_pause": doc.get("usagePause") is True,
                "age_seconds": None if updated is None else float(age),
                "stale_seconds": float(stale_seconds),
                "doc_name": doc_name, "doc_phase": doc_phase,
                "started_at": started, "when_iso": when, "log_relpath": log_rel,
            })
    for line in _long_run_snapshot(rows, observations):
        print(line)


def _cli_dispatch_plan(args: argparse.Namespace) -> dict:
    mode = ("long_runs" if args.long_runs else "goal_usage" if args.goal_usage is not None
            else "efficiency_trends" if args.efficiency_trends
            else "status_validate" if args.validate else "status")
    allow_native = mode in {"long_runs", "status", "status_validate"} or (mode == "efficiency_trends" and bool(args.all_projects))
    return _exact_cli_policy(
        {"kind": "cli_dispatch_plan", "long_runs": bool(args.long_runs), "efficiency_trends": bool(args.efficiency_trends),
         "has_goal_usage": args.goal_usage is not None, "work_type": str(args.work_type),
         "validate": bool(args.validate), "all_projects": bool(args.all_projects), "month": str(args.month)},
        {"valid": True, "mode": mode, "allow_native_cli": allow_native, "month_trimmed": str(args.month).strip(), "error": ""},
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Show Moru Core runtime status")
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--validate", action="store_true", help="validate the external status contract")
    reports = parser.add_mutually_exclusive_group()
    reports.add_argument("--long-runs", action="store_true", help="list shell and HQ runs, flagging stale updates")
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
    plan = _cli_dispatch_plan(args)
    if plan["mode"] == "long_runs":
        native = _native_cli(sys.argv[1:]) if plan["allow_native_cli"] else None
        if native is not None:
            return native
        show_long_runs(args.project)
        return 0
    if plan["mode"] == "goal_usage":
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
    if plan["allow_native_cli"]:
        native = _native_cli(sys.argv[1:])
        if native is not None:
            return native
    from agent_observability import discover_governed_projects, efficiency_trend_snapshot, status_snapshot

    if plan["mode"] == "efficiency_trends":
        projects = discover_governed_projects(args.workspace_root) if args.all_projects else [args.project]
        trends = efficiency_trend_snapshot(
            projects,
            spill_db=args.spill_db,
            codex_db=args.codex_db,
            month=plan["month_trimmed"],
        )
        print(json.dumps(trends, ensure_ascii=False, sort_keys=True))
        return 0
    snapshot = status_snapshot(args.project)
    if plan["mode"] == "status_validate":
        from agent_os_api import validate_status_snapshot

        failures = validate_status_snapshot(snapshot)
        env = _exact_cli_policy(
            {"kind": "validate_output_envelope", "failures": failures, "has_snapshot": isinstance(snapshot, dict)},
            {"valid": not failures, "exit_code": 0 if not failures else 1},
        )
        print(json.dumps({"valid": env["valid"], "failures": failures, "snapshot": snapshot}, ensure_ascii=False, sort_keys=True))
        return env["exit_code"]
    print(json.dumps(snapshot, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
