#!/usr/bin/env python3
"""Opt into bounded attempts under an existing Moru writable run."""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import sys
from pathlib import Path

from agent_loop_state import LoopRun
from support.native_probe_transport import NativeProbe


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "status", "begin", "reserve", "check", "accept", "reject", "pause", "resume", "cancel"):
        command = commands.add_parser(name)
        command.add_argument("--project", type=Path, default=Path.cwd())
        command.add_argument("--run-id", help="exact existing run; never transfers ownership")
        if name == "start":
            command.add_argument("--objective", required=True)
            command.add_argument("--path", dest="owned", action="append", required=True)
            command.add_argument("--verifier-path", dest="verifiers", action="append", required=True)
            command.add_argument("--test-directory", default="tests")
            command.add_argument("--goal-pattern", required=True)
            command.add_argument("--regression-pattern", required=True)
            command.add_argument("--max-iterations", type=int, required=True)
            command.add_argument("--max-seconds", type=int, required=True)
            command.add_argument("--max-model-calls", type=int, required=True)
            command.add_argument("--direction", choices=("min", "max"))
            command.add_argument("--min-delta", type=float)
        elif name == "begin":
            command.add_argument("--hypothesis", required=True)
            command.add_argument("--calls", type=int, default=1)
        elif name == "reserve":
            command.add_argument("--calls", type=int, required=True)
    return parser


def _build_start_config(args) -> dict:
    mismatch = (args.direction is None) != (args.min_delta is None)
    finite_delta = args.min_delta is None or (
        type(args.min_delta) in (int, float) and math.isfinite(args.min_delta)
    )
    if finite_delta and isinstance(args.owned, list) and isinstance(args.verifiers, list):
        reply = NativeProbe.request("--completion-probe", "loop-cli-policy", {
            "kind": "start_config",
            "objective": args.objective,
            "owned": args.owned,
            "verifiers": args.verifiers,
            "directory": args.test_directory,
            "goal_pattern": args.goal_pattern,
            "regression_pattern": args.regression_pattern,
            "max_iterations": args.max_iterations,
            "max_seconds": args.max_seconds,
            "max_model_calls": args.max_model_calls,
            "direction": args.direction,
            "min_delta": args.min_delta,
        })
        if (
            isinstance(reply, dict) and set(reply) == {"ok", "error", "config"}
            and type(reply["ok"]) is bool and type(reply["error"]) is str
            and reply["ok"] == (reply["error"] == "")
            and (not mismatch or not reply["ok"])
        ):
            if not reply["ok"]:
                raise ValueError(reply["error"])
            if (
                isinstance(reply["config"], dict)
                and reply["config"].get("directory") == args.test_directory
                and (reply["config"].get("metric") is not None) == (args.direction is not None)
            ):
                return reply["config"]
    if mismatch:
        raise ValueError("direction and min-delta must be declared together")
    config = {key: getattr(args, key) for key in
              ("objective", "owned", "verifiers", "goal_pattern", "regression_pattern",
               "max_iterations", "max_seconds", "max_model_calls")}
    config["directory"] = args.test_directory
    config["metric"] = ({"direction": args.direction, "min_delta": args.min_delta}
                        if args.direction else None)
    return config


def _exit_code_for_status(status: str) -> int:
    expected = 4 if status == "exhausted" else 0
    if isinstance(status, str):
        reply = NativeProbe.request("--completion-probe", "loop-cli-policy", {
            "kind": "exit_code",
            "status": status,
        })
        if (
            isinstance(reply, dict) and set(reply) == {"exit_code"}
            and type(reply["exit_code"]) is int and reply["exit_code"] == expected
        ):
            return reply["exit_code"]
    return expected


def _dispatch(loop: LoopRun, args) -> dict:
    if args.command == "start":
        return loop.start(_build_start_config(args))
    if args.command == "begin":
        return loop.begin(args.hypothesis, args.calls)
    if args.command == "reserve":
        return loop.reserve(args.calls)
    if args.command == "check":
        return loop.evaluate()
    if args.command in {"accept", "reject"}:
        return loop.resolve(args.command == "accept")
    return getattr(loop, args.command)()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        loop = LoopRun(args.project, args.run_id)
        with contextlib.redirect_stdout(sys.stderr):
            result = _dispatch(loop, args)
        print(json.dumps(result, sort_keys=True, allow_nan=False))
        return _exit_code_for_status(result["status"])
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
        print(f"FAIL loop: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
