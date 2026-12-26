#!/usr/bin/env python3
"""Bounded watchdog for stale Moru Core runs and tasks.

The default is one pass so callers can schedule it from launchd/cron. A bounded
multi-pass mode is available for an operator process; this script never creates
an unbounded background daemon by itself.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import time
from pathlib import Path
from typing import Any

from agent_os_maintenance import run_maintenance
from support.native_probe_transport import NativeProbe

_WATCHDOG_CLI_FLAGS = (
    "--help", "--project", "--stale-after-seconds", "--retention-seconds",
    "--max-records", "--interval-seconds", "--max-cycles",
)
_NEG_NUM_RE = re.compile(r"^-\d+$|^-\d*\.\d+$")


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(
            k in right and _same_json(v, right[k]) for k, v in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_cli_health_policy(payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", "watchdog-cli-health-policy", payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _validate_watchdog_cli_args(
    argv: list[str], *, default_project: str | None = None,
) -> dict[str, Any]:
    def _res(status: str, *, project: str | None = None, stale_after_seconds: int = 3600,
             retention_seconds: int = 30 * 24 * 60 * 60, max_records: int = 100,
             interval_seconds: float = 60.0, max_cycles: int = 1, exit_code: int = 0,
             error_kind: str | None = None, error_detail: str | None = None) -> dict[str, Any]:
        return {
            "status": status, "project": project, "stale_after_seconds": stale_after_seconds,
            "retention_seconds": retention_seconds, "max_records": max_records,
            "interval_seconds": float(interval_seconds), "max_cycles": max_cycles,
            "exit_code": exit_code, "error_kind": error_kind, "error_detail": error_detail,
        }

    def _ref() -> dict[str, Any]:
        project, stale, ret, max_rec = default_project, 3600, 30 * 24 * 60 * 60, 100
        interval, max_cyc, extras, after_dd, idx = 60.0, 1, [], False, 0
        while idx < len(argv):
            tok = argv[idx]
            idx += 1
            if after_dd or tok == "--":
                after_dd = True
                extras.append(tok)
                continue
            if tok == "-h":
                return _res("help")
            if tok.startswith("-h"):
                return _res("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
            name, sep, inline = tok.partition("=")
            matches = ([name] if name in _WATCHDOG_CLI_FLAGS
                       else [f for f in _WATCHDOG_CLI_FLAGS if len(name) >= 3 and f.startswith(name)])
            if len(matches) > 1:
                return _res("error", exit_code=2, error_kind="ambiguous_option", error_detail=name)
            if not matches:
                extras.append(tok)
                continue
            flag = matches[0]
            if flag == "--help":
                return _res("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help") if sep else _res("help")
            if sep:
                val = inline
            elif idx < len(argv) and (not argv[idx].startswith("-") or argv[idx] == "-" or bool(_NEG_NUM_RE.match(argv[idx]))):
                val = argv[idx]
                idx += 1
            else:
                return _res("error", exit_code=2, error_kind="expected_argument", error_detail=flag)
            if flag == "--project":
                project = val
            elif flag == "--interval-seconds":
                try:
                    parsed_f = float(val.strip())
                except ValueError:
                    return _res("error", exit_code=2, error_kind="invalid_float", error_detail=val)
                if not math.isfinite(parsed_f):
                    return _res("error", exit_code=2, error_kind="non_finite_float", error_detail=val)
                interval = parsed_f
            else:
                try:
                    parsed_i = int(val.strip())
                except ValueError:
                    return _res("error", exit_code=2, error_kind="invalid_int", error_detail=val)
                if flag == "--stale-after-seconds":
                    stale = parsed_i
                elif flag == "--retention-seconds":
                    ret = parsed_i
                elif flag == "--max-records":
                    max_rec = parsed_i
                elif flag == "--max-cycles":
                    max_cyc = parsed_i
        if extras:
            return _res("error", exit_code=2, error_kind="unrecognized_arguments", error_detail=" ".join(extras))
        if max_cyc < 1 or interval < 0.0:
            return _res("error", exit_code=2, error_kind="invalid_bounds",
                        error_detail="max-cycles must be positive and interval-seconds cannot be negative")
        return _res("ok", project=project, stale_after_seconds=stale, retention_seconds=ret,
                    max_records=max_rec, interval_seconds=interval, max_cycles=max_cyc)

    fallback = _ref()
    if not isinstance(argv, list) or not all(type(item) is str for item in argv):
        return fallback
    return _exact_cli_health_policy(
        {"kind": "validate_cli", "argv": list(argv), "default_project": default_project}, fallback,
    )


def _classify_watchdog_health(cycles: list[dict[str, Any]], expected_cycles: int) -> dict[str, Any]:
    rr = rt = rq = sr = pruned_runs = removed_ev = 0
    for row in cycles:
        rr += int(row.get("recovered_runs") or 0)
        rt += int(row.get("recovered_tasks") or 0)
        rq += int(row.get("requeued_tasks") or 0)
        sr += int(row.get("settled_runs") or 0)
        pruned_runs += int((row.get("pruned") or {}).get("runs") or 0)
        removed_ev += int((row.get("pruned_run_evidence") or {}).get("removed") or 0)
    failed_req = max(0, rt - rq)
    completed = len(cycles)
    incomplete = completed < expected_cycles
    health = ("empty" if completed == 0 else "degraded" if failed_req > 0 or incomplete
              else "recovered" if rr > 0 or rt > 0 or sr > 0 else "healthy")
    action = ("inspect_failed_tasks" if failed_req > 0 else "investigate_incomplete_run" if incomplete
              else "monitor" if rr > 0 or rt > 0 or sr > 0 else "none")
    fallback = {
        "health": health, "escalation_needed": failed_req > 0 or incomplete,
        "recommended_action": action, "cycles_completed": completed,
        "expected_cycles": expected_cycles, "total_recovered_runs": rr,
        "total_recovered_tasks": rt, "total_requeued_tasks": rq,
        "failed_requeues": failed_req, "total_settled_runs": sr,
        "total_pruned_runs": pruned_runs, "total_removed_evidence": removed_ev,
    }
    return _exact_cli_health_policy(
        {"kind": "classify_health", "expected_cycles": expected_cycles, "cycles": cycles}, fallback,
    )


def _plan_watchdog_cycles(
    *,
    max_cycles: int,
    interval_seconds: float,
    stale_after_seconds: int,
    retention_seconds: int,
    max_records: int,
) -> tuple[bool, str, dict[str, Any] | None]:
    invalid = max_cycles < 1 or interval_seconds < 0
    expected_error = "max-cycles must be positive and interval-seconds cannot be negative" if invalid else ""
    expected_plan = None if invalid else {
        "max_cycles": max_cycles,
        "sleep_count": max_cycles - 1,
        "interval_seconds": float(interval_seconds),
        "stale_after_seconds": stale_after_seconds,
        "retention_seconds": retention_seconds,
        "max_records": max_records,
        "thresholds_valid": stale_after_seconds >= 1 and retention_seconds >= 1 and max_records >= 1,
    }
    if (
        all(type(v) is int for v in (max_cycles, stale_after_seconds, retention_seconds, max_records))
        and isinstance(interval_seconds, (int, float))
        and type(interval_seconds) is not bool
        and math.isfinite(interval_seconds)
    ):
        reply = NativeProbe.request("--completion-probe", "watchdog-cycle-plan", {
            "max_cycles": max_cycles,
            "interval_seconds": float(interval_seconds),
            "stale_after_seconds": stale_after_seconds,
            "retention_seconds": retention_seconds,
            "max_records": max_records,
        })
        if (
            isinstance(reply, dict)
            and set(reply) == {"ok", "error", "plan"}
            and reply["ok"] is (not invalid)
            and reply["error"] == expected_error
            and reply["plan"] == expected_plan
        ):
            return reply["ok"], reply["error"], reply["plan"]
    return not invalid, expected_error, expected_plan


def _build_cycles_envelope(results: list[dict[str, Any]], expected_cycles: int) -> dict[str, Any]:
    if results and len(results) == expected_cycles and len(results) <= 1024:
        reply = NativeProbe.request("--completion-probe", "watchdog-cycle-summary", {
            "kind": "cycles_envelope",
            "expected_cycles": expected_cycles,
            "cycles": results,
        })
        if (
            isinstance(reply, dict)
            and set(reply) == {"cycles", "health", "totals"}
            and reply["cycles"] == results
            and reply["health"] in {"healthy", "recovered", "degraded"}
        ):
            return {"cycles": reply["cycles"]}
    return {"cycles": results}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run bounded Moru Core stale-state watchdog")
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--stale-after-seconds", type=int, default=3600)
    parser.add_argument("--retention-seconds", type=int, default=30 * 24 * 60 * 60)
    parser.add_argument("--max-records", type=int, default=100)
    parser.add_argument("--interval-seconds", type=float, default=60)
    parser.add_argument("--max-cycles", type=int, default=1)
    args = parser.parse_args(argv)
    ok, error, plan = _plan_watchdog_cycles(
        max_cycles=args.max_cycles,
        interval_seconds=args.interval_seconds,
        stale_after_seconds=args.stale_after_seconds,
        retention_seconds=args.retention_seconds,
        max_records=args.max_records,
    )
    if not ok or plan is None:
        parser.error(error)
    results = []
    for index in range(plan["max_cycles"]):
        results.append(run_maintenance(
            args.project,
            stale_after_seconds=plan["stale_after_seconds"],
            retention_seconds=plan["retention_seconds"],
            max_records=plan["max_records"],
        ))
        if index < plan["sleep_count"]:
            time.sleep(plan["interval_seconds"])
    print(json.dumps(_build_cycles_envelope(results, plan["max_cycles"]), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
