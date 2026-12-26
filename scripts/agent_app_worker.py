"""Start and stop delegated workers as visible sessions inside the Moru app.

Owner: lead-side launcher for app-hosted worker sessions through `moru-ade`.
Allowed imports: standard library and the read-only native probe transport.
Forbidden imports: lifecycle gates, ledgers, provider runtimes; this never
records gates or grants authority, it only opens and stops app sessions.
Callers/tests: the lead agent per
workflows/skills/multi-agent-collaboration/references/on-demand-orchestration.md;
tests/test_agent_app_worker.py.
Verification: tests/test_agent_app_worker.py with a stub moru-ade.

A background subagent cannot be watched or interrupted by the lead in every
runtime. A worker started here runs in its own Moru app session the operator
can see, and `stop` ends only that session, so the lead can halt writers when
a shared contract changes.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from support.native_probe_transport import NativeProbe

APP_HELPER = Path("/Applications/Moru.app/Contents/Helpers/moru-ade")
RUNTIMES = ("claude", "codex", "agy", "terminal")
_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._:-]{0,199}$")
TIMEOUT_SECONDS = 30


def resolve_binary(environ: dict[str, str] | None = None) -> Path | None:
    """The app's moru-ade: MORU_ADE_BIN set by the app, else the standard install."""
    environ = os.environ if environ is None else environ
    override = environ.get("MORU_ADE_BIN", "")
    for candidate in ([Path(override)] if override else []) + [APP_HELPER]:
        if candidate.is_absolute() and candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same_json(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_app_worker_policy(operation: str, payload: dict[str, Any], expected: dict[str, Any]) -> dict[str, Any]:
    native = NativeProbe.request("--completion-probe", operation, payload)
    return native if isinstance(native, dict) and _same_json(native, expected) else expected


def _validate_start(runtime: str, prompt: str | None, project_is_dir: bool | None = None) -> None:
    error: str | None = None
    if project_is_dir is False:
        error = "--project must be an existing directory"
    elif runtime not in RUNTIMES:
        error = f"runtime must be one of {', '.join(RUNTIMES)}"
    elif prompt is not None and not prompt.strip():
        error = "worker brief is empty"
    payload = {"runtime": runtime, "prompt": prompt, "project_is_dir": project_is_dir}
    decision = _exact_app_worker_policy("app-worker-validate-start", payload, {"valid": error is None, "error": error})
    if not decision["valid"]:
        raise ValueError(decision["error"])


def _plan_command(step: str, **fields: str) -> list[str]:
    error: str | None = None
    argv: list[str] = []
    if step == "open":
        if not fields["project"]:
            error = "--project must be an existing directory"
        else:
            argv = ["open", fields["project"]]
    elif step == "task_create":
        if not _ID_RE.fullmatch(fields["project_id"]):
            error = "moru-ade open returned no project id"
        else:
            argv = ["task", "create", "--project", fields["project_id"]]
    elif step == "task_run":
        if not _ID_RE.fullmatch(fields["project_id"]):
            error = "moru-ade open returned no project id"
        elif not _ID_RE.fullmatch(fields["task_id"]):
            error = "moru-ade task create returned no task id"
        elif fields["runtime"] not in RUNTIMES:
            error = f"runtime must be one of {', '.join(RUNTIMES)}"
        else:
            argv = ["task", "run", "--project", fields["project_id"], "--task", fields["task_id"],
                    "--runtime", fields["runtime"], "--prompt-file", "-", "--submit"]
    elif step == "stop_run":
        if not all(_ID_RE.fullmatch(fields[k]) for k in ("project_id", "task_id", "run_id")):
            error = "project, task and run ids must be the ids start printed"
        else:
            argv = ["task", "stop-run", "--project", fields["project_id"],
                    "--task", fields["task_id"], "--run", fields["run_id"]]
    expected = {"valid": error is None, "error": error, "argv": argv}
    decision = _exact_app_worker_policy("app-worker-plan-command", {"step": step, **fields}, expected)
    if not decision["valid"]:
        raise (ValueError if step == "stop_run" else RuntimeError)(decision["error"])
    return decision["argv"]


def _call(binary: Path, args: list[str], stdin: str | None = None) -> dict[str, Any]:
    result = subprocess.run([str(binary), *args], input=stdin, capture_output=True, text=True,
                            timeout=TIMEOUT_SECONDS, check=False)
    stdout = result.stdout or ""
    stderr = result.stderr or ""
    if result.returncode != 0:
        detail = " ".join((stderr or stdout).split())[:300]
        expected: dict[str, Any] = {
            "ok": False,
            "error": f"moru-ade {' '.join(args[:2])} failed (exit {result.returncode}): {detail}",
            "parsed": None,
        }
    else:
        text = stdout.strip()
        try:
            parsed = json.loads(text) if text else {}
        except json.JSONDecodeError:
            parsed = {"raw": text}
        expected = {"ok": True, "error": None, "parsed": parsed if isinstance(parsed, dict) else {"raw": parsed}}
    payload = {"args": args, "returncode": result.returncode, "stdout": stdout, "stderr": stderr}
    decision = _exact_app_worker_policy("app-worker-parse-output", payload, expected)
    if not decision["ok"]:
        raise RuntimeError(decision["error"])
    return decision["parsed"]


def _pick_reference(parsed: dict[str, Any], *keys: str) -> str:
    resolved = parsed.get("resolved") if isinstance(parsed.get("resolved"), dict) else {}
    matched = ""
    for key in keys:
        value = resolved.get(key) or parsed.get(key)
        if isinstance(value, str) and _ID_RE.fullmatch(value.strip()):
            matched = value.strip()
            break
    return matched


def _pick(parsed: dict[str, Any], *keys: str) -> str:
    matched = _pick_reference(parsed, *keys)
    decision = _exact_app_worker_policy(
        "app-worker-pick-id",
        {"kind": "pick", "parsed": parsed, "keys": list(keys)},
        {"id": matched},
    )
    return decision["id"]


def start_worker(binary: Path, project: Path, runtime: str, prompt: str) -> dict[str, str]:
    """Open the project, create a task and start one visible session with the brief."""
    _validate_start(runtime, prompt)
    project_id = _pick(_call(binary, _plan_command("open", project=str(project))), "projectId")
    if not project_id:
        raise RuntimeError("moru-ade open returned no project id")
    task_id = _pick(_call(binary, _plan_command("task_create", project_id=project_id)), "taskId")
    if not task_id:
        raise RuntimeError("moru-ade task create returned no task id")
    run_argv = _plan_command("task_run", project_id=project_id, task_id=task_id, runtime=runtime)
    run = _call(binary, run_argv, stdin=prompt)
    return _start_result(run, project_id, task_id, runtime)


def _start_result(run: dict[str, Any], project_id: str, task_id: str, runtime: str) -> dict[str, str]:
    keys = ("runId", "moruRunId", "run_id", "id")
    run_id = _pick_reference(run, *keys)
    result = {"projectId": project_id, "taskId": task_id, "runId": run_id, "runtime": runtime}
    expected = {
        "valid": bool(run_id), "error": None if run_id else "moru-ade task run returned no run id",
        "result": result if run_id else None,
    }
    def aliases(record):
        # Non-string IDs only affect resolved-versus-top-level truthiness.
        return {key: value if isinstance(value, str) else bool(value)
                for key, value in record.items() if key in keys}

    fields = aliases(run)
    if isinstance(run.get("resolved"), dict):
        fields["resolved"] = aliases(run["resolved"])
    payload = {"run": fields, "project_id": project_id, "task_id": task_id, "runtime": runtime}
    try:
        decision = _exact_app_worker_policy("app-worker-start-result", payload, expected)
    except (OSError, ValueError, TypeError, RuntimeError, subprocess.TimeoutExpired):
        decision = expected
    if not decision["valid"]:
        raise RuntimeError(decision["error"])
    return {key: decision["result"][key] for key in result}


def stop_worker(binary: Path, project_id: str, task_id: str, run_id: str) -> dict[str, Any]:
    """Stop only the session that run started."""
    _call(binary, _plan_command("stop_run", project_id=project_id, task_id=task_id, run_id=run_id))
    expected = {"valid": True, "error": None, "result": {"stopped": run_id}}
    return _exact_app_worker_policy("app-worker-pick-id", {"kind": "stop_result", "run_id": run_id}, expected)["result"]


def _emit_response(action: str, result: dict[str, Any] | None, detail: str = "") -> int:
    # Keep exception text local. A failed projection must never retry an app action.
    if result is None:
        expected = {"stream": "stderr", "exit_code": 1, "text": f"app worker {action} failed: "}
    else:
        expected = {"stream": "stdout", "exit_code": 0, "text": json.dumps(result, ensure_ascii=False)}
    try:
        reply = _exact_app_worker_policy(
            "app-worker-cli-response", {"action": action, "result": result}, expected,
        )
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        reply = expected
    print(reply["text"] + detail, file=sys.stderr if reply["stream"] == "stderr" else sys.stdout)
    return reply["exit_code"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Visible Moru app worker sessions for a lead agent.")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("available", help="exit 0 when the Moru app launcher is usable")
    start = sub.add_parser("start", help="start one worker session in the Moru app")
    start.add_argument("--project", required=True, type=Path)
    start.add_argument("--runtime", default="claude", choices=RUNTIMES)
    start.add_argument("--brief-file", required=True, help="worker brief file, or - for stdin")
    stop = sub.add_parser("stop", help="stop one worker session started by start")
    for name in ("--project-id", "--task-id", "--run-id"):
        stop.add_argument(name, required=True)
    args = parser.parse_args(argv)
    if args.action == "available":
        override = os.environ.get("MORU_ADE_BIN")
        candidates = [str(Path(override)), str(APP_HELPER)] if override else [str(APP_HELPER)]
        result = NativeProbe.request("--completion-probe", "app-worker-available",
                                     {"candidates": candidates})
        available = result["available"] if result is not None and set(result) == {"available"} else None
        if type(available) is not bool:
            available = resolve_binary() is not None
        if available:
            print(json.dumps({"available": True}))
            return 0

    binary = resolve_binary() if args.action != "available" else None
    if binary is None:
        print("Moru app launcher unavailable; use the runtime's own worker instead.", file=sys.stderr)
        return 3
    try:
        if args.action == "start":
            project = args.project.resolve()
            _validate_start(args.runtime, None, project_is_dir=project.is_dir())
            brief = sys.stdin.read() if args.brief_file == "-" else Path(args.brief_file).read_text(encoding="utf-8")
            result = start_worker(binary, project, args.runtime, brief)
        else:
            result = stop_worker(binary, args.project_id, args.task_id, args.run_id)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        return _emit_response(args.action, None, str(error))
    return _emit_response(args.action, result)


if __name__ == "__main__":
    sys.exit(main())
