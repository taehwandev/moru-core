#!/usr/bin/env python3
"""Run a local command with a private log and a project-visible heartbeat.

Owner: shell command lifecycle; allowed imports: stdlib and local state helpers;
forbidden imports: workflow admission, providers, HQ control;
callers/tests: terminal users, tests/test_agent_shell_run.py;
verification: real command exits, heartbeat, phases, timeout and notification.
"""

import argparse
import json
import os
import re
import signal
import stat
import subprocess
import sys
import time
import uuid
from contextlib import suppress
from pathlib import Path

import agent_build_memory as memory
from agent_build_queue import admission, lane
from agent_build_guard import command_kind
from agent_observed_tests import is_direct_test_argv
from agent_shell_observation import ShellTestObservation
from agent_state_lock import state_lock
from agent_sub_run import MAX_JSON_BYTES, _now, _read, _write_atomic

HEARTBEAT_SECONDS = 15
CONTROL_POLL_SECONDS = 0.25
TERMINATE_GRACE_SECONDS = 2.0
WAIT_POLL_SECONDS = 1.0
# Below the ten minutes an agent's foreground shell call may last.
WAIT_SECONDS = 540.0
WAIT_TAIL_BYTES = 2000
SHELL_RUN_ID_RE = re.compile(r"[0-9a-f]{32}")


def _current_hq_run_id():
    return os.environ.get("MORU_HQ_ATTEMPT_RUN_ID") or None


def _stop_requested(control_path):
    if control_path.is_symlink():
        return False
    control = _read(control_path)
    return bool(control and control.get("schema") == 1 and control.get("action") == "stop")


def _terminate_group(child, pgid):
    if child.poll() is not None:
        return
    with suppress(ProcessLookupError):
        os.killpg(pgid, signal.SIGTERM)
    # Pin the leader PID until escalation, even if the leader exits on TERM.
    # Reaping it earlier would allow reuse by an unrelated group.
    time.sleep(TERMINATE_GRACE_SECONDS)
    # A leader that exits on SIGTERM can leave descendants that ignored it.
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGKILL)
    child.wait()


def label(value):
    if not re.fullmatch(r"[\w-][\w .-]{0,47}", value):
        raise argparse.ArgumentTypeError("use a short public label (letters, digits, spaces, dot, dash, underscore)")
    return value


def update(path, **fields):
    with state_lock(path, create_parent=False):
        record = _read(path)
        if not record or record.get("state") not in ("starting", "running"):
            raise ValueError("shell run is missing or already finished")
        _write_atomic(path, {**record, **fields, "updatedAt": _now()}, create_parent=False)


def execute(args, path, log):
    control_path = path.with_name("control.json")
    if _stop_requested(control_path):
        return "stopped", 130
    env = {**os.environ, "MORU_SHELL_RUN_DIR": str(path.parent)}
    observation = ShellTestObservation.begin(args.project, getattr(args, "cwd", None), args.command)
    workload = command_kind(args.command)
    kind = lane(args.command, getattr(args, "heavy", False))
    if workload == "single":
        kind = None
    elif workload in {"build", "suite"}:
        kind = "build"
    args.memory_limit = memory.limit_bytes(test=workload in {"single", "suite"}) if (
        workload or kind or getattr(args, "heavy", False)) else 0
    if kind:
        heartbeat = 0
        last_reason = None

        def waiting(position, limit, reason, disk):
            nonlocal heartbeat, last_reason
            state = (reason, disk["status"] if disk else None)
            if state != last_reason or time.monotonic() >= heartbeat:
                detail = {
                    "queue": f"queue #{position - limit}",
                    "memory_low": "low memory",
                    "disk_low": "disk_low",
                }[reason]
                if reason == "disk_low":
                    detail += f", {disk['freeBytes']} bytes free"
                    if disk["status"] == "disk_emergency":
                        detail += ", disk_emergency"
                phase = f"Waiting for {kind} slot ({detail})"
                update(path, phase=phase, waitReason=reason, diskHeadroom=disk)
                if reason == "disk_low" and state != last_reason:
                    print(phase, file=log, flush=True)
                print(phase, file=sys.stderr, flush=True)
                heartbeat = time.monotonic() + HEARTBEAT_SECONDS
                last_reason = state
            return not _stop_requested(control_path)

        with admission(waiting, check=kind == "check") as token:
            if token is None or _stop_requested(control_path):
                return "stopped", 130
            env["MORU_CHECK_TICKET" if kind == "check" else "MORU_BUILD_TICKET"] = token
            update(path, phase="Running build or tests", waitReason=None, diskHeadroom=None)
            return _launch(args, path, log, env, observation)
    return _launch(args, path, log, env, observation)


def _launch(args, path, log, env, observation):
    control_path = path.with_name("control.json")
    limit = args.memory_limit
    next_sample = time.monotonic() + memory.SAMPLE_SECONDS
    deadline = time.monotonic() + args.timeout if args.timeout else None
    try:
        stream = getattr(args, "passthrough", False)
        cwd = getattr(args, "cwd", None)
        if cwd:
            env["PWD"] = cwd
        # unittest writes its summary to stderr; a passthrough run must relay it to see it.
        relay = stream and observation is not None and observation.reads_summary
        child = subprocess.Popen(args.command, stdout=None if stream else log,
                                 stderr=subprocess.PIPE if relay else None if stream else subprocess.STDOUT,
                                 cwd=cwd, env=env, start_new_session=True)
    except OSError as error:
        print(f"[moru] launch failed (errno={error.errno})", file=log, flush=True)
        return "failed", 127 if isinstance(error, FileNotFoundError) else 126
    collected = observation.forward_stderr(child.stderr) if relay else None
    try:
        pgid = os.getpgid(child.pid)
    except ProcessLookupError:
        pgid = child.pid
    try:
        update(path, state="running", childPid=child.pid, pgid=pgid, controlSupported=True)
        next_heartbeat = time.monotonic() + HEARTBEAT_SECONDS
        while True:
            if _stop_requested(control_path):
                return "stopped", 130
            wait = CONTROL_POLL_SECONDS
            if deadline is not None:
                wait = min(wait, max(0, deadline - time.monotonic()))
            try:
                code = child.wait(timeout=wait)
                if code == args.quota_exit_code:
                    return "quota_limited", code
                exit_code = 128 - code if code < 0 else code
                if observation:
                    observation.complete(
                        exit_code, collected() if collected else _log_tail(path.with_name("output.log"), 65536))
                return ("done" if code == 0 else "failed"), exit_code
            except subprocess.TimeoutExpired:
                if deadline is not None and time.monotonic() >= deadline:
                    return "timed_out", 124
                if limit and time.monotonic() >= next_sample:
                    sample = memory.sample_group(child.pid)
                    next_sample = time.monotonic() + memory.SAMPLE_SECONDS
                    if sample and child.poll() is None:
                        exceeded = sample["footprintBytes"] > limit
                        reason = "memory limit exceeded" if exceeded else "memory"
                        message = (f"{reason}: {sample['footprintBytes']} / {limit} bytes, "
                                   f"largest PID {sample['largestPid']} ({sample['largestBytes']} bytes)")
                        print(f"[moru] {message}", file=log, flush=True)
                        update(path, memory={**sample, "limitBytes": limit},
                               **({"failureReason": message} if exceeded else {}))
                        if exceeded:
                            print(message, file=sys.stderr, flush=True)
                            return "failed", 137
                if time.monotonic() >= next_heartbeat:
                    update(path)
                    next_heartbeat = time.monotonic() + HEARTBEAT_SECONDS
    finally:
        _terminate_group(child, pgid)


def run(args, notifier=None):
    # A delayed launch must not reconstruct an already retired checkout.
    folder = args.project.resolve(strict=True)
    for name in (".moru", "shell-runs"):
        folder = folder / name
        folder.mkdir(mode=0o700, exist_ok=True)
        if folder.resolve(strict=True) != folder:
            raise ValueError("refusing redirected shell run directory")
    folder = folder / uuid.uuid4().hex
    folder.mkdir(mode=0o700)
    path = folder / "status.json"
    now = _now()
    location = {"executionCwd": args.cwd, "shellRunId": folder.name} if getattr(args, "cwd", None) else {}
    with os.fdopen(os.open(folder / "output.log", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as log:
        _write_atomic(path, {**location, "name": args.name, "state": "starting", "startedAt": now, "updatedAt": now,
                             "log": "output.log", "ownerPid": os.getpid(),
                             "hqRunId": _current_hq_run_id(), "controlSupported": True}, create_parent=False)
        try:
            if not getattr(args, "passthrough", False):
                print(f"{args.name} · {folder}", flush=True)
            state, code = execute(args, path, log)
        except KeyboardInterrupt:
            state, code = "failed", 130
        except Exception:
            # Preserve the launch error even if the checkout has since disappeared.
            with suppress(OSError, ValueError):
                update(path, state="failed", exitCode=1)
            raise
        update(path, state=state, exitCode=code)
        # The desktop owns notifications. Without an app receiver, the durable
        # status is the only completion receipt. Tests may inject a local callback.
        if notifier is not None and not os.environ.get("CI"):
            with suppress(OSError):
                notifier(path)
        return code


def _validated_run_folder(project, shell_id):
    if not SHELL_RUN_ID_RE.fullmatch(shell_id):
        raise ValueError("invalid tracked shell run id")
    project_root = project.resolve(strict=True)
    moru_dir = project_root / ".moru"
    if moru_dir.is_symlink() or not moru_dir.is_dir() or moru_dir.resolve() != moru_dir:
        raise ValueError("project shell-runs directory is missing or invalid")
    runs_root = moru_dir / "shell-runs"
    if runs_root.is_symlink() or not runs_root.is_dir() or runs_root.resolve() != runs_root:
        raise ValueError("project shell-runs directory is missing or invalid")
    folder = runs_root / shell_id
    if (folder.is_symlink() or not folder.is_dir()
            or folder.resolve() != folder or folder.resolve().parent != runs_root):
        raise ValueError("tracked shell run path is missing or escapes project shell-runs")
    return folder


def stop_run(project, shell_id, wait=10.0):
    folder = _validated_run_folder(project, shell_id)
    original = folder.lstat()
    status_path = folder / "status.json"
    control_path = folder / "control.json"
    if status_path.is_symlink() or control_path.is_symlink():
        raise ValueError("tracked shell run state file must not be a symlink")
    status = _read(status_path)
    if not isinstance(status, dict):
        raise ValueError("tracked shell run status is missing or unreadable")
    recorded_hq = status.get("hqRunId")
    if recorded_hq is not None and not isinstance(recorded_hq, str):
        raise ValueError("tracked shell run has invalid HQ run ownership")
    if (recorded_hq or None) != _current_hq_run_id():
        raise ValueError("tracked shell run belongs to a different HQ run")
    state = status.get("state")
    if state not in ("starting", "running"):
        return {"id": shell_id, "state": state, "exitCode": status.get("exitCode"),
                "stopRequested": False, "alreadyFinished": True}
    if status.get("controlSupported") is not True:
        raise ValueError("tracked shell run does not support control stop")
    if not os.path.samestat(original, folder.lstat()):
        raise ValueError("tracked shell run path changed before stop")
    _write_atomic(control_path, {"schema": 1, "action": "stop", "requestedAt": _now()}, create_parent=False)
    if wait <= 0:
        return {"id": shell_id, "state": state, "stopRequested": True}
    deadline = time.monotonic() + wait
    owner = status.get("ownerPid")
    tried_native = False
    current = status
    while True:
        current = _wait_record(status_path) or current
        if not os.path.samestat(original, folder.lstat()):
            raise ValueError("tracked shell run path changed while waiting")
        if (current.get("hqRunId") != recorded_hq or type(current.get("ownerPid")) is not type(owner)
                or current.get("ownerPid") != owner):
            raise ValueError("tracked shell run ownership changed while waiting")
        if current.get("state") not in ("starting", "running"):
            return {"id": shell_id, "state": current.get("state"),
                    "exitCode": current.get("exitCode"), "stopRequested": True}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("timed out waiting for tracked shell run to stop")
        if not tried_native and wait <= WAIT_SECONDS and remaining > 0.2:
            tried_native = True
            if _native_active_wait(folder, owner, deadline, stopping=True):
                if _validated_run_folder(project, shell_id) != folder:
                    raise ValueError("tracked shell run path changed while waiting")
                continue
            remaining = max(0, deadline - time.monotonic())
        time.sleep(min(0.1, remaining))


def _supervisor_gone(status):
    pid = status.get("ownerPid")
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def _log_tail(path, limit=WAIT_TAIL_BYTES):
    if path.is_symlink() or not path.is_file():
        return ""
    with path.open("rb") as log:
        log.seek(max(0, path.stat().st_size - limit))
        return log.read().decode("utf-8", "replace").strip()


def _wait_record(path):
    try:
        data = _regular_bytes(path, MAX_JSON_BYTES)
        record = json.loads(data.decode("utf-8")) if data else None
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def wait_run(project, shell_id, timeout=WAIT_SECONDS):
    """Block until a tracked run ends, so an agent spends one call instead of re-reading its status.

    Read-only. Returns (summary, exit code): the run's own code, 124 while it is still going, 1 when its
    supervisor died without recording a result.
    """
    folder = _validated_run_folder(project, shell_id)
    path = folder / "status.json"
    if path.is_symlink():
        raise ValueError("tracked shell run state file must not be a symlink")
    deadline = time.monotonic() + timeout
    tried_native = False
    original = folder.lstat()
    while True:
        # Check the supervisor first: a run that ends in between has already written its final state.
        gone = _supervisor_gone(_wait_record(path) or {})
        status = _wait_record(path)
        if not os.path.samestat(original, folder.lstat()):
            raise ValueError("tracked shell run path changed while waiting")
        if not isinstance(status, dict):
            raise ValueError("tracked shell run status is missing or unreadable")
        summary = {key: status.get(key) for key in ("name", "state", "exitCode", "phase", "failureReason")
                   if status.get(key) is not None}
        if status.get("state") not in ("starting", "running"):
            code = status.get("exitCode")
            if type(code) is not int:
                code = 0 if status.get("state") == "done" else 1
            return {**summary, "outputTail": _log_tail(folder / "output.log")}, code
        if gone:
            return {**summary, "state": "lost", "outputTail": _log_tail(folder / "output.log")}, 1
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {**summary, "next": "still going; run the same wait again"}, 124
        if not tried_native and remaining > 2 * WAIT_POLL_SECONDS:
            tried_native = True
            if _native_active_wait(folder, status.get("ownerPid"), deadline):
                # Only the authoritative status and log can supply the result.
                if _validated_run_folder(project, shell_id) != folder:
                    raise ValueError("tracked shell run path changed while waiting")
                continue
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(WAIT_POLL_SECONDS, remaining))


def start_detached():
    # Keep project resolution and queue disk checks in the caller's cwd. Only the payload moves.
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


def _regular_bytes(path, limit):
    # Opening an unexpected pipe as a text file could outlive a wait deadline.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_size > limit:
            return None
        data = stream.read(limit + 1)
        return data if len(data) <= limit else None


def _native_root(pointer):
    data = _regular_bytes(pointer, 4096)
    return data.decode("utf-8").strip() if data else None


def _native_command():
    if os.environ.get("MORU_LAUNCHER_BACKEND", "auto") not in {"auto", "rust"}:
        return None
    launcher = Path.home() / ".moru/bin/moru-hook"
    binary = launcher.with_name("moru-hook-native")
    if not binary.is_file():
        return None
    root = _native_root(launcher.parents[1] / "moru-root")
    if not root or Path(root).resolve() != Path(__file__).resolve().parents[1]:
        return None
    return [str(binary), str(launcher), "--shell-run-v1"]


def _native_active_wait(folder, owner, deadline, *, stopping=False):
    """Wait once for a possible change. Never interpret a worker exit as the run outcome."""
    if type(owner) is not int or not 0 < owner <= 0x7fffffff:
        return False
    try:
        command = _native_command()
        if command is None:
            return False
        remaining = min(WAIT_SECONDS, deadline - time.monotonic())
        if remaining > 0:
            action = "wait-stop-active" if stopping else "wait-active"
            subprocess.run([*command, action, str(folder), str(owner), str(int(remaining * 1000))],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=remaining)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        pass
    return True


def execute_native(argv):
    """Replace the Python process only after an effect-free capability check."""
    try:
        command = _native_command()
        if command is None:
            return
        probe = subprocess.run([*command, f"{argv[0]}-capability"], stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=5)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        return
    if probe.returncode == 0 and probe.stdout == b"shell-run-v1\n" and not probe.stderr:
        os.execv(command[0], [*command, *argv])


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="action", required=True)
    start = commands.add_parser(
        "run", aliases=["start"], help="run in the foreground, or use start to detach",
        epilog="For Xcode or simulator tools, invoke from the worktree with --cwd / before --. "
               "Pass absolute project, workspace and output paths. Shell text is passed unchanged. "
               "Use wait or stop from the original project. Its status.json records executionCwd and shellRunId.")
    start.add_argument("--project", type=Path, default=Path.cwd(), help="project status directory root")
    # A fixed root cannot be redirected into a disposable checkout by a symlink or a queued rename.
    start.add_argument("--cwd", choices=["/"], help="launch from the filesystem root (default inherits cwd)")
    start.add_argument("--name", required=True, type=label, help="short public display name, free of secrets")
    start.add_argument("--heavy", action="store_true", help="queue builds and suites; unknown scripts use check slots; trivial probes skip both")
    start.add_argument("--passthrough", action="store_true", help="inherit foreground stdout and stderr")
    start.add_argument("--timeout", type=int, metavar="SECONDS")
    start.add_argument("--quota-exit-code", type=int, metavar="CODE", help="child-specific quota stop code (1..255)")
    start.add_argument("command", nargs=argparse.REMAINDER, help="-- COMMAND [ARG ...]")
    commands.add_parser("step", help="publish a public phase from the wrapped process").add_argument("name", type=label)
    stop = commands.add_parser("stop", help="request graceful stop of a tracked shell run")
    stop.add_argument("--project", type=Path, default=Path.cwd(), help="project status directory root")
    stop.add_argument("--id", required=True, dest="shell_id", help="32-hex tracked shell run id")
    stop.add_argument("--wait", type=float, default=10.0, metavar="SECONDS",
                      help="seconds to wait for the run to stop (0 to return immediately)")
    wait = commands.add_parser("wait", help="block until a tracked shell run ends, then print its result once")
    wait.add_argument("--project", type=Path, default=Path.cwd(), help="project status directory root")
    wait.add_argument("--id", required=True, dest="shell_id", help="32-hex tracked shell run id")
    wait.add_argument("--timeout", type=float, default=WAIT_SECONDS, metavar="SECONDS",
                      help="give up waiting after this long (exit 124); the run keeps going")
    args = parser.parse_args()
    try:
        if args.action == "step":
            folder = Path(os.environ.get("MORU_SHELL_RUN_DIR", ""))
            if (not SHELL_RUN_ID_RE.fullmatch(folder.name)
                    or folder.parent.parts[-2:] != (".moru", "shell-runs") or folder.resolve() != folder):
                parser.error("step must run inside a wrapped command")
            execute_native(["step", str(folder), args.name])
            update(folder / "status.json", phase=args.name)
            return 0
        if args.action == "stop":
            if args.wait < 0:
                parser.error("wait must be non-negative")
            print(json.dumps(stop_run(args.project, args.shell_id, wait=args.wait), sort_keys=True))
            return 0
        if args.action == "wait":
            if not 0 <= args.timeout < float("inf"):
                parser.error("timeout must be finite and non-negative")
            summary, code = wait_run(args.project, args.shell_id, timeout=args.timeout)
            print(json.dumps(summary, ensure_ascii=False))
            return code
        if args.action == "start" and args.passthrough:
            parser.error("--passthrough requires a foreground run")
        if args.command[:1] == ["--"]:
            args.command = args.command[1:]
        if not args.command or (args.timeout is not None and args.timeout < 1):
            parser.error("provide a command and a positive timeout if used")
        if args.quota_exit_code is not None and not 1 <= args.quota_exit_code <= 255:
            parser.error("quota exit code must be in 1..255")
        # shell-run-v1 has no execution directory separate from its evidence root.
        if (not args.cwd and not args.heavy and not args.passthrough and not lane(args.command, False)
                and not command_kind(args.command) and not is_direct_test_argv(args.command)
                and args.project.is_dir() and (args.timeout or 0) <= 0xffffffff):
            if not os.environ.get("MORU_HQ_ATTEMPT_RUN_ID"):
                execute_native([args.action, str(args.project), args.name, str(args.timeout or 0),
                                str(args.quota_exit_code or 0), *args.command])
        return start_detached() if args.action == "start" else run(args)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    sys.exit(main())
