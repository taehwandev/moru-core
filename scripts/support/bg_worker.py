#!/usr/bin/env python3
"""Tracked background worker runner for `moru-hook worker`.

owner: BgWorker; allowed imports: Python stdlib and bg_worker_protocol;
forbidden imports: workflow mutators, network;
callers/tests: scripts/agent_lab_worker.py, tests/test_agent_lab_worker.py;
verification: python3 -m unittest tests.test_agent_lab_worker.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

if __package__:
    from .bg_worker_protocol import (RUNTIMES, build_command, clip, parse_stream_line,
                                     resume_command)
    from .native_probe_transport import NativeProbe
else:
    from bg_worker_protocol import (RUNTIMES, build_command, clip, parse_stream_line,
                                    resume_command)
    from native_probe_transport import NativeProbe

BG_PREFIX = "bgw-"
ACTIVE_STATES = frozenset({"starting", "running"})
_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
# The parent agent session's identity stays with the parent: a background worker is its own session, never a
# child bound to the caller's messaging socket, run claim or Moru session token.
_PARENT_SESSION_ENV = (
    "CLAUDECODE", "CLAUDE_PID", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_BRIDGE_SESSION_ID",
    "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_CHILD_NOTES_DIR", "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_EXECPATH",
    "MORU_SESSION_TOKEN",
    "MORU_PROJECT_ROOT",
)


def _exact_bg_policy(operation: str, payload: dict, expected: dict) -> dict:
    try:
        reply = NativeProbe.request("--completion-probe", operation, payload)
    except (TypeError, ValueError, OSError, subprocess.TimeoutExpired):
        return expected
    if (
        isinstance(reply, dict) and reply == expected
        and all(type(reply[key]) is type(expected[key]) for key in expected)
    ):
        return reply
    return expected


def child_environment(environ: dict[str, str]) -> dict[str, str]:
    keys = list(environ.keys())
    expected = {
        "strip": [key for key in keys if key in _PARENT_SESSION_ENV],
        "clear": ["MORU_SESSION_ID", "MORU_RUN_ID", "MORU_HQ_ATTEMPT_RUN_ID"],
    }
    verdict = _exact_bg_policy("bg-worker-child-env", {"keys": keys}, expected)
    strip_set = set(verdict["strip"])
    env = {key: value for key, value in environ.items() if key not in strip_set}
    for key in verdict["clear"]:
        env[key] = ""
    return env


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _pid_alive(pid: object) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def worker_home(environ: dict[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    return Path(env.get("MORU_LAB_WORKER_HOME") or Path.home() / ".moru" / "lab-workers")


def run_dir(run_id: str, environ: dict[str, str] | None = None) -> Path:
    if not _RUN_ID.match(run_id or ""):
        raise ValueError("That is not a worker run id.")
    return worker_home(environ) / "bg" / run_id


def is_bg_run(run_id: str, environ: dict[str, str] | None = None) -> bool:
    if not _RUN_ID.match(run_id or ""):
        return False
    return run_id.startswith(BG_PREFIX) or (run_dir(run_id, environ) / "status.json").is_file()


def _runner_failure(event: str, state: str) -> dict:
    if event == "launch_failed" and state == "starting":
        summary, step = "Unable to start background worker runner", "Failed to start"
    elif event == "process_exited" and state in ACTIVE_STATES:
        summary, step = "Background worker process exited unexpectedly", "Process exited unexpectedly"
    else:
        return {}
    return _exact_bg_policy(
        "bg-worker-runner-failure", {"event": event, "state": state},
        {"state": "failed", "summary": summary, "lastStep": step},
    )


def _spawn_runner(run_id: str, environ: dict[str, str] | None = None, *, starting: dict | None = None) -> None:
    env = dict(os.environ if environ is None else environ)
    env["MORU_LAB_WORKER_HOME"] = str(worker_home(env))
    command = [sys.executable, str(Path(__file__).resolve()), run_id]
    try:
        runner = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=env,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        # Only settle the exact attempt we published, never a newer turn or a live runner.
        path = run_dir(run_id, env) / "status.json"
        if (starting is not None and starting.get("runId") == run_id
                and starting.get("state") == "starting" and starting.get("pid") is None
                and (failure := _runner_failure("launch_failed", starting["state"]))
                and _read_json(path) == starting):
            finished = _now_iso()
            _write_json_atomic(path, {
                **starting, **failure, "updatedAt": finished, "finishedAt": finished,
            })
        raise
    # Keep the handle alive and reap this child without delaying CLI exit.
    try:
        threading.Thread(target=runner.wait, name="moru-bg-reaper", daemon=True).start()
    except RuntimeError:
        # The detached runner is already live. A failed launch report could start it twice.
        pass


def _start_plan(runtime: str, prompt: str, once: bool) -> dict:
    supported = runtime in RUNTIMES
    has_prompt = supported and bool(prompt.strip())
    if not supported:
        expected = {"error": "runtime"}
    elif not has_prompt:
        expected = {"error": "prompt"}
    else:
        expected = {
            "schema": 1, "runtime": runtime, "mode": "background", "state": "starting",
            "conversationId": None, "sessionId": None, "once": bool(once), "turn": 1,
            "pid": None, "lastStep": "Starting", "summary": "", "finishedAt": None,
        }
    return _exact_bg_policy("bg-worker-start-plan", {
        "runtime": runtime if supported else "", "has_prompt": has_prompt, "once": bool(once),
    }, expected)


def start(
    runtime: str,
    prompt: str,
    *,
    folder: str | None = None,
    model: str | None = None,
    once: bool = False,
    environ: dict[str, str] | None = None,
) -> str:
    plan = _start_plan(runtime, prompt, once)
    if plan.get("error") == "runtime":
        raise ValueError(f"--runtime takes one of {', '.join(RUNTIMES)}")
    if plan.get("error") == "prompt":
        raise ValueError("The prompt is empty.")
    place = str(Path(folder).resolve()) if folder else str(Path.cwd())
    run_id = f"{BG_PREFIX}{uuid.uuid4().hex[:12]}"
    folder_path = run_dir(run_id, environ)
    folder_path.mkdir(parents=True, exist_ok=True)
    now = _now_iso()
    starting = {
        "schema": plan["schema"], "runId": run_id, "runtime": plan["runtime"],
        "mode": plan["mode"], "state": plan["state"], "conversationId": plan["conversationId"],
        "sessionId": plan["sessionId"], "folder": place, "model": model, "once": plan["once"],
        "turn": plan["turn"], "pid": plan["pid"], "lastStep": plan["lastStep"], "summary": plan["summary"],
        "startedAt": now, "updatedAt": now, "finishedAt": plan["finishedAt"],
    }
    _write_json_atomic(folder_path / "status.json", starting)
    prompt_path = folder_path / "prompt.txt"
    prompt_path.write_text(prompt, encoding="utf-8")
    os.chmod(prompt_path, 0o600)
    _spawn_runner(run_id, environ, starting=starting)
    return run_id


def _resume_status(current: dict, now: str) -> dict:
    turn = int(current.get("turn") or 1)
    plan = {"state": "starting", "turn": turn + 1, "pid": None,
            "lastStep": "Resuming", "finishedAt": None, "drop_reply": True}
    if -(2**63) <= turn < 2**63 - 1:
        plan = _exact_bg_policy("bg-worker-resume-turn", {"turn": turn}, plan)
    # Preserve receipt ordering regardless of native JSON map order.
    updated = {
        **current, "state": plan["state"], "turn": plan["turn"],
        "pid": plan["pid"], "lastStep": plan["lastStep"], "updatedAt": now, "finishedAt": plan["finishedAt"],
    }
    if plan["drop_reply"]:
        updated.pop("reply", None)
    return updated


def send(run_id: str, prompt: str, *, environ: dict[str, str] | None = None) -> str:
    folder_path = run_dir(run_id, environ) if prompt.strip() else None
    current = status(run_id, environ=environ) if folder_path is not None else None
    state = str((current or {}).get("state") or "")
    conversation_id = (current or {}).get("conversationId") or (current or {}).get("sessionId")
    error = None
    if not prompt.strip():
        error = "The prompt is empty."
    elif current is None:
        error = "That background worker was not found."
    elif state in ACTIVE_STATES:
        error = "That background worker is still running; wait for it to finish before sending a follow-up."
    elif not conversation_id:
        error = "That background worker has no conversationId to resume; start a new one."
    verdict = _exact_bg_policy(
        "bg-worker-turn-summary",
        {
            "kind": "send_guard",
            "prompt": prompt,
            "found": current is not None,
            "state": state,
            "has_conversation_id": bool(conversation_id),
        },
        {"allowed": error is None, "error": error},
    )
    if not verdict["allowed"]:
        raise ValueError(verdict["error"])
    updated = _resume_status(current, _now_iso())
    _write_json_atomic(folder_path / "status.json", updated)
    (folder_path / "final.json").unlink(missing_ok=True)
    prompt_path = folder_path / "prompt.txt"
    prompt_path.write_text(prompt, encoding="utf-8")
    os.chmod(prompt_path, 0o600)
    _spawn_runner(run_id, environ, starting=updated)
    return run_id


def status(run_id: str, *, environ: dict[str, str] | None = None) -> dict | None:
    folder_path = run_dir(run_id, environ)
    doc = _read_json(folder_path / "status.json")
    if doc is None:
        return None
    if doc.get("state") in ACTIVE_STATES and doc.get("pid") and not _pid_alive(doc.get("pid")):
        failure = _runner_failure("process_exited", doc["state"])
        # A newer turn may have replaced this receipt while the probe ran.
        current = _read_json(folder_path / "status.json")
        if current is None:
            return None
        if current == doc:
            now = _now_iso()
            doc = {**doc, **failure, "updatedAt": now, "finishedAt": now}
            _write_json_atomic(folder_path / "status.json", doc)
        else:
            doc = current
    final = _read_json(folder_path / "final.json")
    if final and isinstance(final.get("answer"), str):
        doc = {**doc, "reply": final["answer"]}
    return doc


def wait(
    run_id: str,
    timeout: float,
    *,
    sleep=time.sleep,
    clock=time.monotonic,
    poll_seconds: float = 0.25,
    environ: dict[str, str] | None = None,
) -> str:
    began = clock()
    while clock() - began < timeout:
        doc = status(run_id, environ=environ)
        if doc is None:
            raise ValueError("That background worker was not found.")
        state = doc.get("state")
        if state == "done":
            return _with_denials(str(doc.get("reply") or doc.get("summary") or ""), doc.get("denials"))
        if state in ("failed", "stopped", "superseded"):
            raise ValueError(str(doc.get("summary") or f"Background worker {state}"))
        sleep(poll_seconds)
    raise ValueError(f"No answer within {int(timeout)} seconds; the background worker keeps running (run wait again).")


def _with_denials(answer: str, denials: object) -> str:
    """A permission the worker could not ask for is part of its answer, never dropped."""
    tools = [str(item.get("tool_name") or "?") for item in denials if isinstance(item, dict)] if isinstance(denials, list) else []
    if not isinstance(denials, list) or not denials:
        expected_text = answer
    else:
        names = ", ".join(sorted(set(tools)))
        expected_text = (
            f"{answer}\n\n[moru-hook worker] Permission was refused in the background for: {names}. "
            "Approve it and `send` a follow-up, or rerun the worker with --visible."
        )
    verdict = _exact_bg_policy(
        "bg-worker-turn-summary",
        {"kind": "with_denials", "answer": answer, "denial_tools": tools if isinstance(denials, list) and denials else []},
        {"text": expected_text},
    )
    return verdict["text"]


def _finalize_turn_summary(code: int, parsed_state: dict, stderr_text: str) -> dict:
    answer = parsed_state["result"] if parsed_state["result"] is not None else parsed_state["lastText"]
    if answer is None and parsed_state["plain"]:
        answer = "\n".join(parsed_state["plain"])
    answer = str(answer or "").strip()
    final_state = "done" if code == 0 else "failed"
    summary = (clip(answer, 500) or "Finished") if code == 0 else (clip(answer or stderr_text, 500) or f"Exited with code {code}")
    expected = {"answer": answer, "state": final_state, "summary": summary, "last_step": clip(summary, 120)}
    return _exact_bg_policy(
        "bg-worker-turn-summary",
        {
            "kind": "finalize_turn",
            "exit_code": code,
            "result": parsed_state["result"] if isinstance(parsed_state["result"], str) else None,
            "last_text": parsed_state["lastText"] if isinstance(parsed_state["lastText"], str) else None,
            "plain": [str(item) for item in parsed_state["plain"]],
            "stderr_tail": stderr_text,
        },
        expected,
    )


def _execute_turn(run_id: str) -> int:
    folder_path = run_dir(run_id)
    doc = _read_json(folder_path / "status.json")
    if not doc:
        return 1
    prompt_path = folder_path / "prompt.txt"
    prompt = prompt_path.read_text(encoding="utf-8") if prompt_path.is_file() else ""
    runtime = str(doc.get("runtime") or "claude")
    conversation_id = doc.get("conversationId") or doc.get("sessionId")
    cwd = doc.get("folder") or str(Path.cwd())
    doc.update({"state": "running", "pid": os.getpid(), "lastStep": f"Running {runtime}", "updatedAt": _now_iso()})
    _write_json_atomic(folder_path / "status.json", doc)

    try:
        cmd, stdin_text = build_command(runtime, prompt, model=doc.get("model"), conversation_id=conversation_id)
        doc["launcher"] = cmd[0] if cmd[1:4] == [runtime, "--harness", "--"] else None
        doc.pop("hint", None)
        # stderr goes to a file: an undrained pipe would block the runtime while stdout is still being read.
        stderr_file = (folder_path / "stderr.log").open("w+", encoding="utf-8")
        proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=stderr_file, text=True, env=child_environment(dict(os.environ)))
    except OSError as error:
        finished = _now_iso()
        doc.update({"state": "failed", "summary": f"Unable to start {runtime}: {error}", "lastStep": "Failed to start",
                    "updatedAt": finished, "finishedAt": finished})
        _write_json_atomic(folder_path / "status.json", doc)
        return 1

    if proc.stdin is not None:
        try:
            if stdin_text is not None:
                proc.stdin.write(stdin_text)
        except OSError:
            pass
        finally:
            proc.stdin.close()

    parsed_state: dict = {"conversationId": conversation_id, "lastText": None, "result": None, "plain": [],
                          "denials": []}
    if proc.stdout is not None:
        with (folder_path / "events.jsonl").open("a", encoding="utf-8") as log_file:
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                log_file.write(line + "\n")
                log_file.flush()
                step = parse_stream_line(runtime, line, parsed_state)
                changed = False
                if parsed_state["conversationId"] and parsed_state["conversationId"] != doc.get("conversationId"):
                    doc["conversationId"] = parsed_state["conversationId"]
                    doc["sessionId"] = parsed_state["conversationId"]
                    changed = True
                if step and step != doc.get("lastStep"):
                    doc["lastStep"] = step
                    changed = True
                if changed:
                    doc["updatedAt"] = _now_iso()
                    _write_json_atomic(folder_path / "status.json", doc)

    code = proc.wait()
    stderr_file.seek(0)
    stderr_text = stderr_file.read()[-2048:]
    stderr_file.close()
    finished = _now_iso()
    finalized = _finalize_turn_summary(code, parsed_state, stderr_text)
    answer = finalized["answer"]
    if answer:
        _write_json_atomic(folder_path / "final.json", {"answer": answer})
    doc.update({
        "state": finalized["state"], "summary": finalized["summary"], "lastStep": finalized["last_step"],
        "conversationId": parsed_state["conversationId"], "sessionId": parsed_state["conversationId"],
        "denials": parsed_state["denials"], "updatedAt": finished, "finishedAt": finished,
    })
    _write_json_atomic(folder_path / "status.json", doc)
    return 0 if code == 0 else 1


if __name__ == "__main__":
    raise SystemExit(_execute_turn(sys.argv[1]))
