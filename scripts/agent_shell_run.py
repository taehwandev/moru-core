#!/usr/bin/env python3
"""Run a local command with a private log and a project-visible heartbeat.

Owner: shell command lifecycle; allowed imports: stdlib, local state helpers, and NativeProbe;
forbidden imports: workflow admission, providers, HQ control;
callers/tests: terminal users, tests/test_agent_shell_run.py;
verification: real command exits, heartbeat, phases, timeout and notification.
"""

import argparse
import json
import math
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
from agent_state_lock import state_lock
from agent_sub_run import MAX_JSON_BYTES, _now, _read, _write_atomic

if __package__:
    from .support.native_probe_transport import NativeProbe
else:
    from support.native_probe_transport import NativeProbe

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


def _same_json(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same_json(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_shell_policy(operation, payload, expected):
    native = NativeProbe.request("--completion-probe", operation, payload)
    return native if isinstance(native, dict) and _same_json(native, expected) else expected


def _plan_admission(workload, detected_lane, heavy):
    slot = None if workload == "single" else ("build" if workload in {"build", "suite"} else (detected_lane or None))
    expected = {
        "slot_kind": slot, "needs_memory_limit": bool(workload or slot or heavy),
        "memory_test_mode": workload in {"single", "suite"},
        "ticket_env": ("MORU_CHECK_TICKET" if slot == "check" else "MORU_BUILD_TICKET") if slot else None,
    }
    payload = {"kind": "plan", "workload": workload, "detected_lane": detected_lane, "heavy": bool(heavy)}
    return _exact_shell_policy("shell-run-admission-plan", payload, expected)


def _format_wait_phase(slot_kind, position, limit, reason, disk):
    detail = {"queue": f"queue #{position - limit}", "memory_low": "low memory", "disk_low": "disk_low"}[reason]
    disk_free = disk["freeBytes"] if reason == "disk_low" else None
    disk_status = disk["status"] if disk else None
    if reason == "disk_low":
        detail += f", {disk_free} bytes free" + (", disk_emergency" if disk_status == "disk_emergency" else "")
    expected = {"phase": f"Waiting for {slot_kind} slot ({detail})", "log_on_change": reason == "disk_low"}
    payload = {
        "kind": "wait_phase", "slot_kind": slot_kind, "position": position, "limit": limit,
        "reason": reason, "disk_free_bytes": disk_free, "disk_status": disk_status,
    }
    return _exact_shell_policy("shell-run-admission-plan", payload, expected)


def _classify_child_exit(code, quota_exit_code):
    if code == quota_exit_code:
        expected = {"state": "quota_limited", "exit_code": code}
    else:
        expected = {"state": "done" if code == 0 else "failed", "exit_code": 128 - code if code < 0 else code}
    payload = {"kind": "child_exit", "code": code, "quota_exit_code": quota_exit_code}
    decision = _exact_shell_policy("shell-run-exit-classify", payload, expected)
    return decision["state"], decision["exit_code"]


def _evaluate_memory_sample(sample, limit):
    exceeded = sample["footprintBytes"] > limit
    reason = "memory limit exceeded" if exceeded else "memory"
    message = (f"{reason}: {sample['footprintBytes']} / {limit} bytes, "
               f"largest PID {sample['largestPid']} ({sample['largestBytes']} bytes)")
    expected = {"exceeded": exceeded, "message": message, "exit_code": 137 if exceeded else 0}
    payload = {
        "kind": "memory_sample", "footprint_bytes": sample["footprintBytes"], "limit_bytes": limit,
        "largest_pid": sample["largestPid"], "largest_bytes": sample["largestBytes"],
    }
    return _exact_shell_policy("shell-run-exit-classify", payload, expected)


def _validate_step_env(folder):
    name_ok = bool(SHELL_RUN_ID_RE.fullmatch(folder.name))
    tail = list(folder.parent.parts[-2:])
    same = (folder.resolve() == folder) if (name_ok and tail == [".moru", "shell-runs"]) else False
    valid = name_ok and tail == [".moru", "shell-runs"] and same
    expected = {"valid": valid, "error": None if valid else "step must run inside a wrapped command"}
    payload = {"kind": "step_env", "name": folder.name, "parent_parts_tail": tail, "is_resolved_same": same}
    return _exact_shell_policy("shell-run-cli-validate", payload, expected)


def _validate_stop_wait_args(action, value):
    finite_val = value if math.isfinite(value) else None
    kind = "finite" if finite_val is not None else ("nan" if math.isnan(value) else ("pos_inf" if value > 0 else "neg_inf"))
    valid = (not (value < 0)) if action == "stop" else bool(0 <= value < float("inf"))
    msg = "wait must be non-negative" if action == "stop" else "timeout must be finite and non-negative"
    payload = {"kind": "stop_wait_args", "action": action, "value": finite_val, "classification": kind}
    return _exact_shell_policy("shell-run-cli-validate", payload, {"valid": valid, "error": None if valid else msg})


def _validate_run_args(args):
    stripped = args.command[1:] if args.command[:1] == ["--"] else list(args.command)
    error = None
    if args.action == "start" and args.passthrough:
        error = "--passthrough requires a foreground run"
    elif not stripped or (args.timeout is not None and args.timeout < 1):
        error = "provide a command and a positive timeout if used"
    elif args.quota_exit_code is not None and not 1 <= args.quota_exit_code <= 255:
        error = "quota exit code must be in 1..255"
    detected_lane = lane(stripped, False) if error is None else None
    workload = command_kind(stripped) if error is None else None
    project_is_dir = args.project.is_dir() if error is None else False
    has_hq = bool(os.environ.get("MORU_HQ_ATTEMPT_RUN_ID")) if error is None else False
    can_exec = (error is None and not args.heavy and not args.passthrough and not detected_lane
                and not workload and project_is_dir and (args.timeout or 0) <= 0xffffffff and not has_hq)
    expected = {"valid": error is None, "error": error, "command": stripped, "can_exec_native": can_exec}
    payload = {
        "kind": "run_args", "action": args.action, "passthrough": bool(args.passthrough),
        "heavy": bool(args.heavy), "command": list(args.command), "timeout": args.timeout,
        "quota_exit_code": args.quota_exit_code, "detected_lane": detected_lane, "workload": workload,
        "project_is_dir": project_is_dir, "has_hq_run_id": has_hq,
    }
    return _exact_shell_policy("shell-run-cli-validate", payload, expected)


def label(value):
    valid = bool(re.fullmatch(r"[\w-][\w .-]{0,47}", value))
    error = None if valid else "use a short public label (letters, digits, spaces, dot, dash, underscore)"
    decision = _exact_shell_policy("shell-run-label-validate", {"value": value}, {"valid": valid, "error": error})
    if not decision["valid"]:
        raise argparse.ArgumentTypeError(decision["error"])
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
    heavy = bool(getattr(args, "heavy", False))
    plan = _plan_admission(command_kind(args.command), lane(args.command, heavy), heavy)
    kind = plan["slot_kind"]
    args.memory_limit = memory.limit_bytes(test=plan["memory_test_mode"]) if plan["needs_memory_limit"] else 0
    if kind:
        heartbeat = 0
        last_reason = None

        def waiting(position, limit, reason, disk):
            nonlocal heartbeat, last_reason
            state = (reason, disk["status"] if disk else None)
            if state != last_reason or time.monotonic() >= heartbeat:
                formatted = _format_wait_phase(kind, position, limit, reason, disk)
                phase = formatted["phase"]
                update(path, phase=phase, waitReason=reason, diskHeadroom=disk)
                if formatted["log_on_change"] and state != last_reason:
                    print(phase, file=log, flush=True)
                print(phase, file=sys.stderr, flush=True)
                heartbeat = time.monotonic() + HEARTBEAT_SECONDS
                last_reason = state
            return not _stop_requested(control_path)

        with admission(waiting, check=kind == "check") as token:
            if token is None or _stop_requested(control_path):
                return "stopped", 130
            env[plan["ticket_env"]] = token
            update(path, phase="Running build or tests", waitReason=None, diskHeadroom=None)
            return _launch(args, path, log, env)
    return _launch(args, path, log, env)


def _launch(args, path, log, env):
    control_path = path.with_name("control.json")
    limit = args.memory_limit
    next_sample = time.monotonic() + memory.SAMPLE_SECONDS
    deadline = time.monotonic() + args.timeout if args.timeout else None
    try:
        stream = getattr(args, "passthrough", False)
        child = subprocess.Popen(args.command, stdout=None if stream else log,
                                 stderr=None if stream else subprocess.STDOUT,
                                 env=env, start_new_session=True)
    except OSError as error:
        print(f"[moru] launch failed (errno={error.errno})", file=log, flush=True)
        return "failed", 127 if isinstance(error, FileNotFoundError) else 126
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
                return _classify_child_exit(code, args.quota_exit_code)
            except subprocess.TimeoutExpired:
                if deadline is not None and time.monotonic() >= deadline:
                    return "timed_out", 124
                if limit and time.monotonic() >= next_sample:
                    sample = memory.sample_group(child.pid)
                    next_sample = time.monotonic() + memory.SAMPLE_SECONDS
                    if sample and child.poll() is None:
                        evaluated = _evaluate_memory_sample(sample, limit)
                        exceeded = evaluated["exceeded"]
                        message = evaluated["message"]
                        print(f"[moru] {message}", file=log, flush=True)
                        update(path, memory={**sample, "limitBytes": limit},
                               **({"failureReason": message} if exceeded else {}))
                        if exceeded:
                            print(message, file=sys.stderr, flush=True)
                            return "failed", evaluated["exit_code"]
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
    with os.fdopen(os.open(folder / "output.log", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as log:
        _write_atomic(path, {"name": args.name, "state": "starting", "startedAt": now, "updatedAt": now,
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


def _stop_admission(recorded_hq, state, supported):
    valid = recorded_hq is None or isinstance(recorded_hq, str)
    same = valid and (recorded_hq or None) == _current_hq_run_id()
    active = state in ("starting", "running")
    if not valid:
        action = "invalid_owner"
    elif not same:
        action = "foreign_owner"
    elif not active:
        action = "finished"
    elif not supported:
        action = "unsupported"
    else:
        action = "stop"
    facts = {"valid_owner": valid, "matches_owner": same,
             "state": state if active else "", "supported": supported}
    try:
        return _exact_shell_policy("shell-run-stop-admission", facts, {"action": action})["action"]
    except (OSError, subprocess.TimeoutExpired):
        return action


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
    state = status.get("state")
    action = _stop_admission(recorded_hq, state, status.get("controlSupported") is True)
    if action == "invalid_owner":
        raise ValueError("tracked shell run has invalid HQ run ownership")
    if action == "foreign_owner":
        raise ValueError("tracked shell run belongs to a different HQ run")
    if action == "finished":
        return {"id": shell_id, "state": state, "exitCode": status.get("exitCode"),
                "stopRequested": False, "alreadyFinished": True}
    if action != "stop":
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


def _log_tail(path):
    if path.is_symlink() or not path.is_file():
        return ""
    with path.open("rb") as log:
        log.seek(max(0, path.stat().st_size - WAIT_TAIL_BYTES))
        return log.read().decode("utf-8", "replace").strip()


def _wait_record(path):
    try:
        data = _regular_bytes(path, MAX_JSON_BYTES)
        record = json.loads(data.decode("utf-8")) if data else None
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _wait_outcome(status, gone):
    state = status.get("state")
    active = state in ("starting", "running")
    if active and not gone:
        return None
    code = status.get("exitCode")
    if type(code) is not int:
        code = None
    # A recorded terminal result outranks a vanished owner.
    exit_code = code if code is not None else int(state != "done")
    expected = {"lost": active, "code": 1 if active else exit_code}
    try:
        return _exact_shell_policy("shell-wait-outcome", {
            "state": "active" if active else "done" if state == "done" else "other",
            "gone": gone, "code": code,
        }, expected)
    except (OSError, ValueError, RuntimeError):
        return expected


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
        if status.get("state") not in ("starting", "running") or gone:
            summary["outputTail"] = _log_tail(folder / "output.log")
            outcome = _wait_outcome(status, gone)
            if outcome["lost"]:
                summary["state"] = "lost"
            return summary, outcome["code"]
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
    start = commands.add_parser("run", aliases=["start"], help="run in the foreground, or use start to detach")
    start.add_argument("--project", type=Path, default=Path.cwd(), help="project status directory root")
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
            checked = _validate_step_env(folder)
            if not checked["valid"]:
                parser.error(checked["error"])
            execute_native(["step", str(folder), args.name])
            update(folder / "status.json", phase=args.name)
            return 0
        if args.action == "stop":
            checked = _validate_stop_wait_args("stop", args.wait)
            if not checked["valid"]:
                parser.error(checked["error"])
            print(json.dumps(stop_run(args.project, args.shell_id, wait=args.wait), sort_keys=True))
            return 0
        if args.action == "wait":
            checked = _validate_stop_wait_args("wait", args.timeout)
            if not checked["valid"]:
                parser.error(checked["error"])
            summary, code = wait_run(args.project, args.shell_id, timeout=args.timeout)
            print(json.dumps(summary, ensure_ascii=False))
            return code
        checked = _validate_run_args(args)
        if not checked["valid"]:
            parser.error(checked["error"])
        args.command = checked["command"]
        if checked["can_exec_native"]:
            execute_native([args.action, str(args.project), args.name, str(args.timeout or 0),
                            str(args.quota_exit_code or 0), *args.command])
        return start_detached() if args.action == "start" else run(args)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    sys.exit(main())
