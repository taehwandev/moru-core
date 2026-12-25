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
import time
from pathlib import Path
from typing import Any

from agent_os_maintenance import run_maintenance
from support.native_probe_transport import NativeProbe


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
