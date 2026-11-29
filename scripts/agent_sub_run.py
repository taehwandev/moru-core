"""Let a project lead start, watch and stop sub runs through Moru Control.

Owner: lead-side request writer for sub runs and the lead inbox. With the Moru
app, Moru Control shows each sub run as a visible terminal beside the owner.
Allowed imports: standard library only.
Forbidden imports: lifecycle gates, ledgers, provider runtimes; this never
spawns an agent itself. Moru Control owns the process (it also recovers
orphans), so a sub run survives the lead session closing.
Callers/tests: a lead agent per
workflows/skills/multi-agent-collaboration/references/on-demand-orchestration.md;
tests/test_agent_sub_run.py.
Verification: tests/test_agent_sub_run.py.

Files (contract shared with Moru Control and the Moru app), under
<project>/.moru/hq/: sub-requests/<reqId>.json (written here) ->
<reqId>.processed.json {runId} or <reqId>.failed.json {error};
runs/<runId>/status.json and control.json; lead.json; lead-inbox/<id>.json
with <id>.done.json markers.

A request records where the requester runs: MORU_PROJECT_ID and MORU_TASK_ID
(set by the Moru app for each Task session) become moruProjectId/moruTaskId so
Moru Control opens the sub run as a terminal in that same Task. A caller that
is itself an HQ-started run (MORU_HQ_ATTEMPT_RUN_ID or MORU_HQ_SUB_REQUEST_ID
set) cannot start an agy sub run, because agy always runs with permission
bypass; its MORU_HQ_ATTEMPT_RUN_ID is recorded as parentHqRunId.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RUNTIMES = ("claude", "codex", "agy")
_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._:-]{0,127}$")
MAX_JSON_BYTES = 256 * 1024
MAX_PROMPT_CHARS = 20000
ISOLATIONS = ("worktree", "readonly", "shared")
DONE_STATES = ("done", "failed")
MAX_SUMMARY_CHARS = 4000
BYPASS_RUNTIMES = ("agy",)
HQ_RUN_ENV = ("MORU_HQ_ATTEMPT_RUN_ID", "MORU_HQ_SUB_REQUEST_ID")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _hq(project: Path) -> Path:
    return project / ".moru" / "hq"


def _safe_dir(path: Path) -> Path:
    """Create a 0700 directory chain under .moru/hq, refusing symlinks."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink() or path.resolve() != path.absolute().resolve():
        raise ValueError(f"refusing symlinked directory: {path}")
    return path


def _write_atomic(path: Path, payload: dict[str, Any]) -> None:
    _safe_dir(path.parent)
    temp = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def _read(path: Path) -> dict[str, Any] | None:
    try:
        if path.is_symlink() or path.stat().st_size > MAX_JSON_BYTES:
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def resolve_project(explicit: Path | None) -> Path:
    if explicit is not None:
        project = explicit.resolve()
    else:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=10)
        if top.returncode != 0:
            raise ValueError("not inside a Git checkout; pass --project")
        project = Path(top.stdout.strip()).resolve()
    if not project.is_dir():
        raise ValueError("--project must be an existing directory")
    return project


def _id_or_none(value: str | None) -> str | None:
    value = (value or "").strip()
    return value if value and _ID_RE.fullmatch(value) else None


def request_sub_run(project: Path, runtime: str, prompt: str, *, environ: dict[str, str] | None = None,
                    wait_seconds: float = 10.0, poll: float = 0.2, isolation: str = "worktree") -> dict[str, Any]:
    """Write one sub request and wait briefly for Moru Control to accept it.

    `isolation` only records the choice; Moru Control creates any worktree.
    """
    environ = dict(os.environ) if environ is None else environ
    if runtime not in RUNTIMES:
        raise ValueError(f"runtime must be one of {', '.join(RUNTIMES)}")
    if isolation not in ISOLATIONS:
        raise ValueError(f"isolation must be one of {', '.join(ISOLATIONS)}")
    if not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
        raise ValueError("brief must be non-empty and at most 20000 characters")
    if runtime in BYPASS_RUNTIMES and any((environ.get(name) or "").strip() for name in HQ_RUN_ENV):
        raise ValueError(f"an HQ-started run cannot start an {runtime} sub run (it always bypasses permissions); "
                         "use claude or codex")
    lead = _read(_hq(project) / "lead.json") or {}
    req_id = f"subreq-{uuid.uuid4()}"
    request = {
        "schema": 1, "reqId": req_id, "runtime": runtime, "prompt": prompt, "isolation": isolation,
        "parentSessionId": _id_or_none(environ.get("MORU_SESSION_ID")) or _id_or_none(lead.get("sessionId")),
        "parentRunId": _id_or_none(environ.get("MORU_RUN_ID")),
        "moruTaskId": _id_or_none(environ.get("MORU_TASK_ID")) or _id_or_none(lead.get("taskId")),
        "requestedAt": _now(),
    }
    optional = {"moruProjectId": _id_or_none(environ.get("MORU_PROJECT_ID")),
                "parentHqRunId": _id_or_none(environ.get("MORU_HQ_ATTEMPT_RUN_ID"))}
    request.update({key: value for key, value in optional.items() if value})
    if not request["moruTaskId"]:
        del request["moruTaskId"]
    folder = _safe_dir(_hq(project) / "sub-requests")
    _write_atomic(folder / f"{req_id}.json", request)
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        done = _read(folder / f"{req_id}.processed.json")
        if done and _id_or_none(done.get("runId")):
            return {"reqId": req_id, "runId": done["runId"], "state": "accepted"}
        failed = _read(folder / f"{req_id}.failed.json")
        if failed:
            raise RuntimeError(f"Moru Control refused the sub run: {str(failed.get('error') or 'unknown')[:300]}")
        time.sleep(poll)
    return {"reqId": req_id, "runId": None, "state": "pending",
            "note": "Moru Control has not picked it up yet; check `status --req-id` later or confirm the HQ dispatcher is running."}


def run_status(project: Path, run_id: str) -> dict[str, Any]:
    if not _id_or_none(run_id):
        raise ValueError("invalid run id")
    status = _read(_hq(project) / "runs" / run_id / "status.json")
    if status is None:
        raise ValueError("no such run in this project")
    return {key: status.get(key) for key in ("runId", "runtime", "state", "lastStep", "summary", "sessionId",
                                             "origin", "parentSessionId", "permissionBypass")}


def request_status(project: Path, req_id: str) -> dict[str, Any]:
    if not _id_or_none(req_id):
        raise ValueError("invalid request id")
    folder = _hq(project) / "sub-requests"
    done = _read(folder / f"{req_id}.processed.json")
    if done:
        return run_status(project, str(done.get("runId")))
    failed = _read(folder / f"{req_id}.failed.json")
    if failed:
        return {"reqId": req_id, "state": "refused", "error": str(failed.get("error") or "")[:300]}
    return {"reqId": req_id, "state": "pending"}


def stop_run(project: Path, run_id: str) -> dict[str, Any]:
    run_status(project, run_id)  # validates the id and that the run exists here
    _write_atomic(_hq(project) / "runs" / run_id / "control.json",
                  {"schema": 1, "action": "stop", "requestedAt": _now()})
    return {"runId": run_id, "stopRequested": True}


def _assigned_session(folder: Path, item_id: str) -> str | None:
    """The open session HQ handed this request to (`.<id>.hq.json`), or None when it is the project owner's."""
    meta = _read(folder / f".{item_id}.hq.json")
    return _id_or_none(meta.get("sessionId")) if meta else None


def open_inbox(project: Path, *, session: str | None = None) -> list[dict[str, Any]]:
    """Open requests; with `session`, only those HQ handed to that session (or to nobody in particular), so two open
    sessions of one project never both work on the same request."""
    folder = _hq(project) / "lead-inbox"
    if not folder.is_dir() or folder.is_symlink():
        return []
    items = []
    for path in sorted(folder.glob("*.json")):
        if path.name.endswith(".done.json") or (folder / f"{path.stem}.done.json").exists():
            continue
        item = _read(path)
        if item and _id_or_none(item.get("id")) == path.stem:
            assigned = _assigned_session(folder, path.stem) if session else None
            if assigned and assigned != session:
                continue
            items.append({key: item.get(key) for key in ("id", "title", "request", "createdAt")})
    return items


def mark_inbox_done(project: Path, item_id: str, *, summary: str = "", state: str = "done") -> dict[str, Any]:
    """Close one lead inbox request with its outcome for Moru Control to relay."""
    if not _id_or_none(item_id) or not (_hq(project) / "lead-inbox" / f"{item_id}.json").is_file():
        raise ValueError("no such lead inbox item")
    if state not in DONE_STATES:
        raise ValueError(f"state must be one of {', '.join(DONE_STATES)}")
    # Kept exactly as written (line breaks included); only an over-long summary is cut, at its end.
    if len(summary) > MAX_SUMMARY_CHARS:
        summary = summary[:MAX_SUMMARY_CHARS - 1] + "\u2026"
    _write_atomic(_hq(project) / "lead-inbox" / f"{item_id}.done.json",
                  {"schema": 1, "id": item_id, "state": state, "summary": summary, "doneAt": _now()})
    return {"id": item_id, "done": True, "state": state}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sub runs and inbox for a Moru project lead.")
    parser.add_argument("--project", type=Path)
    sub = parser.add_subparsers(dest="action", required=True)
    start = sub.add_parser("start", help="start one sub run through Moru Control (shown in the requester's Task; "
                                         "an HQ-started run cannot choose agy)")
    start.add_argument("--runtime", required=True, choices=RUNTIMES)
    start.add_argument("--isolation", choices=ISOLATIONS, default="worktree",
                       help="recorded for Moru Control, which creates any worktree (default worktree)")
    start.add_argument("--brief-file", required=True, help="brief file, or - for stdin")
    start.add_argument("--wait", type=float, default=10.0)
    status = sub.add_parser("status", help="state of a sub run or request")
    group = status.add_mutually_exclusive_group(required=True)
    group.add_argument("--run-id")
    group.add_argument("--req-id")
    stop = sub.add_parser("stop", help="stop one sub run")
    stop.add_argument("--run-id", required=True)
    inbox = sub.add_parser("inbox", help="open requests the secretary handed to this lead")
    inbox.add_argument("--session", help="only requests handed to this open session (its id from the HQ line)")
    done = sub.add_parser("inbox-done", help="mark a lead inbox request handled")
    done.add_argument("--id", required=True)
    summary = done.add_mutually_exclusive_group()
    summary.add_argument("--summary", help="what was done (up to 4000 characters)")
    summary.add_argument("--summary-file", help="summary file, or - for stdin")
    done.add_argument("--state", choices=DONE_STATES, default="done")
    args = parser.parse_args(argv)
    try:
        project = resolve_project(args.project)
        if args.action == "start":
            brief = sys.stdin.read() if args.brief_file == "-" else Path(args.brief_file).read_text(encoding="utf-8")
            result: Any = request_sub_run(project, args.runtime, brief, wait_seconds=max(0.0, args.wait),
                                          isolation=args.isolation)
        elif args.action == "status":
            result = run_status(project, args.run_id) if args.run_id else request_status(project, args.req_id)
        elif args.action == "stop":
            result = stop_run(project, args.run_id)
        elif args.action == "inbox":
            result = open_inbox(project, session=_id_or_none(args.session))
        else:
            if args.summary_file:
                text = sys.stdin.read() if args.summary_file == "-" else Path(args.summary_file).read_text(encoding="utf-8")
            else:
                text = args.summary or ""
            result = mark_inbox_done(project, args.id, summary=text, state=args.state)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(f"sub run {args.action} failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
