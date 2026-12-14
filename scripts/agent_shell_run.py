#!/usr/bin/env python3
"""Run a local command with a private log and a project-visible heartbeat.

Owner: shell command lifecycle; allowed imports: stdlib and local state helpers;
forbidden imports: workflow admission, providers, HQ control;
callers/tests: terminal users, tests/test_agent_shell_run.py;
verification: real command exits, heartbeat, phases, timeout and notification.
"""

import argparse
import os
import re
import signal
import subprocess
import sys
import time
import uuid
from contextlib import suppress
from pathlib import Path

from agent_state_lock import state_lock
from agent_sub_run import _now, _read, _safe_dir, _write_atomic

HEARTBEAT_SECONDS = 15


def label(value):
    if not re.fullmatch(r"[\w-][\w .-]{0,47}", value):
        raise argparse.ArgumentTypeError("use a short public label (letters, digits, spaces, dot, dash, underscore)")
    return value


def update(path, **fields):
    with state_lock(path):
        record = _read(path)
        if not record or record.get("state") not in ("starting", "running"):
            raise ValueError("shell run is missing or already finished")
        _write_atomic(path, {**record, **fields, "updatedAt": _now()})


def notify(name, state, log):
    if sys.platform != "darwin":
        return
    title = {"done": "완료", "failed": "실패", "stopped": "중단", "timed_out": "시간 초과",
             "quota_limited": "사용 한도 중단"}[state]
    script = 'on run argv\n display notification (item 1 of argv) with title "Moru"\nend run'
    try:
        result = subprocess.run(["/usr/bin/osascript", "-e", script, f"{name} · {title}"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=5)
        outcome = f"exit={result.returncode}"
    except (OSError, subprocess.TimeoutExpired) as error:
        outcome = type(error).__name__
    print(f"\n[moru] osascript display notification {outcome}", file=log, flush=True)


def execute(args, path, log):
    deadline = time.monotonic() + args.timeout if args.timeout else None
    env = {**os.environ, "MORU_SHELL_RUN_DIR": str(path.parent)}
    try:
        child = subprocess.Popen(args.command, stdout=log, stderr=subprocess.STDOUT,
                                 env=env, start_new_session=True)
    except OSError as error:
        print(f"[moru] launch failed (errno={error.errno})", file=log, flush=True)
        return "failed", 127 if isinstance(error, FileNotFoundError) else 126
    try:
        update(path, state="running")
        next_heartbeat = time.monotonic() + HEARTBEAT_SECONDS
        while True:
            control = _read(path.with_name("control.json")) if os.environ.get("MORU_HQ_ATTEMPT_RUN_ID") else None
            if control and control.get("schema") == 1 and control.get("action") == "stop":
                return "stopped", 130
            wait = 1 if os.environ.get("MORU_HQ_ATTEMPT_RUN_ID") else HEARTBEAT_SECONDS
            if deadline is not None:
                wait = min(wait, max(0, deadline - time.monotonic()))
            try:
                code = child.wait(timeout=wait)
                if code == args.quota_exit_code:
                    return "quota_limited", code
                return ("done" if code == 0 else "failed"), (128 - code if code < 0 else code)
            except subprocess.TimeoutExpired:
                if deadline is not None and time.monotonic() >= deadline:
                    return "timed_out", 124
                if time.monotonic() >= next_heartbeat:
                    update(path)
                    next_heartbeat = time.monotonic() + HEARTBEAT_SECONDS
    finally:
        if child.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)
            child.wait()


def run(args):
    folder = _safe_dir(args.project.resolve() / ".moru/shell-runs" / uuid.uuid4().hex)
    path = folder / "status.json"
    now = _now()
    with os.fdopen(os.open(folder / "output.log", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as log:
        _write_atomic(path, {"name": args.name, "state": "starting", "startedAt": now, "updatedAt": now,
                             "log": "output.log", "ownerPid": os.getpid(),
                             "hqRunId": os.environ.get("MORU_HQ_ATTEMPT_RUN_ID")})
        print(f"{args.name} · {folder}", flush=True)
        try:
            state, code = execute(args, path, log)
        except KeyboardInterrupt:
            state, code = "failed", 130
        update(path, state=state, exitCode=code)
        notify(args.name, state, log)
        return code


def start_detached():
    # The supervisor prints its receipt only after the initial status is durable.
    process = subprocess.Popen([sys.executable, __file__, "run", *sys.argv[2:]],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, start_new_session=True, text=True)
    with process.stdout as output:
        receipt = output.readline()
    if not receipt:
        print("Could not start shell run.", file=sys.stderr)
        return process.wait() or 1
    print(receipt, end="")
    return 0


def execute_native(argv):
    """Replace the Python process only after an effect-free capability check."""
    if os.environ.get("MORU_LAUNCHER_BACKEND", "auto") not in {"auto", "rust"}:
        return
    launcher = Path.home() / ".moru/bin/moru-hook"
    binary = launcher.with_name("moru-hook-native")
    if not binary.is_file():
        return
    command = [str(binary), str(launcher), "--shell-run-v1"]
    try:
        pointer = launcher.parents[1] / "moru-root"
        if Path(pointer.read_text().strip()).resolve() != Path(__file__).resolve().parents[1]:
            return
        probe = subprocess.run([*command, f"{argv[0]}-capability"], stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=5)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        return
    if probe.returncode == 0 and probe.stdout == b"shell-run-v1\n" and not probe.stderr:
        os.execv(binary, [*command, *argv])


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="action", required=True)
    start = commands.add_parser("run", aliases=["start"], help="run in the foreground, or use start to detach")
    start.add_argument("--project", type=Path, default=Path.cwd(), help="project status directory root")
    start.add_argument("--name", required=True, type=label, help="short public display name, free of secrets")
    start.add_argument("--timeout", type=int, metavar="SECONDS")
    start.add_argument("--quota-exit-code", type=int, metavar="CODE", help="child-specific quota stop code (1..255)")
    start.add_argument("command", nargs=argparse.REMAINDER, help="-- COMMAND [ARG ...]")
    commands.add_parser("step", help="publish a public phase from the wrapped process").add_argument("name", type=label)
    args = parser.parse_args()
    try:
        if args.action == "step":
            folder = Path(os.environ.get("MORU_SHELL_RUN_DIR", ""))
            if (not re.fullmatch("[0-9a-f]{32}", folder.name)
                    or folder.parent.parts[-2:] != (".moru", "shell-runs") or folder.resolve() != folder):
                parser.error("step must run inside a wrapped command")
            execute_native(["step", str(folder), args.name])
            update(folder / "status.json", phase=args.name)
            return 0
        if args.command[:1] == ["--"]:
            args.command = args.command[1:]
        if not args.command or (args.timeout is not None and args.timeout < 1):
            parser.error("provide a command and a positive timeout if used")
        if args.quota_exit_code is not None and not 1 <= args.quota_exit_code <= 255:
            parser.error("quota exit code must be in 1..255")
        if args.project.is_dir() and (args.timeout or 0) <= 0xffffffff:
            if not os.environ.get("MORU_HQ_ATTEMPT_RUN_ID"):
                execute_native([args.action, str(args.project), args.name, str(args.timeout or 0),
                                str(args.quota_exit_code or 0), *args.command])
        return start_detached() if args.action == "start" else run(args)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    sys.exit(main())
