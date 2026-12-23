"""A project lead hands a request's part to another open session, hears back from it, and waits for all its parts.

Owner: the lead-side handoff and wait records for one lead inbox request (`hand`, `report`, `wait` of
agent_sub_run.py). Allowed imports: standard library, agent_sub_run, read-only native probe.
Forbidden imports: lifecycle gates, ledgers, provider runtimes; this never starts an agent. Sending into the session
goes through the Moru app's own `moru-ade session send`.
Callers/tests: agent_sub_run.main; tests/test_agent_sub_run.py.
Verification: tests/test_agent_sub_run.py.

Files under <project>/.moru/hq/lead-inbox/: .<id>.hand-<session>.json (written by `hand`) and
.<id>.report-<session>.json (written by `report` from that session). `wait` returns one compact line per part so
the lead reads results in one call instead of polling each run.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

import agent_lead_delegate as delegate
import agent_sub_run as sub
from support.native_probe_transport import NativeProbe

REPORT_CHARS = 4000
WAIT_SUMMARY_CHARS = 400
MAX_FILES = 20


def _report_line(project: Path, item_id: str, session: str) -> str:
    script = Path(sub.__file__).resolve()
    return (f"\n\n끝나면 결과(무엇을 했고 어떻게 확인했는지)를 이 명령으로 보고해 주세요 — HQ 요청 {item_id}: "
            f"`python3 {script} --project {project} report --for {item_id} --session {session} --summary-file -` "
            "(요약은 표준 입력으로). 보고해야 대표가 확인하고 CEO에게 넘겨요.")


def hand_session(project: Path, item_id: str, session_id: str, brief: str, *, environ: dict[str, str] | None = None,
                 run: Callable[..., Any] = subprocess.run) -> dict[str, Any]:
    """Send one part of a lead inbox request to another open session of the project and record the handoff, so the
    request cannot close as done before that session reports."""
    environ = dict(os.environ) if environ is None else environ
    folder = sub._hq(project) / "lead-inbox"
    sub._require_inbox_item(project, item_id)
    if not sub._id_or_none(session_id):
        raise ValueError("invalid session id")
    if session_id == sub._assigned_session(folder, item_id):
        raise ValueError("hand the work to another open session, not to the one the request was handed to")
    if not brief.strip() or len(brief) > sub.MAX_PROMPT_CHARS:
        raise ValueError("brief must be non-empty and at most 20000 characters")
    meta = sub._read(folder / f".{item_id}.hq.json") or {}
    project_id = sub._id_or_none(meta.get("projectId")) or sub._id_or_none(environ.get("MORU_PROJECT_ID"))
    # A session older than the app's MORU_ADE_BIN / MORU_ADE_CATALOG_PATH variables uses what Moru Control recorded.
    ade = (environ.get("MORU_ADE_BIN") or str(meta.get("ade") or "")).strip()
    catalog = (environ.get("MORU_ADE_CATALOG_PATH") or str(meta.get("catalogPath") or "")).strip()
    if not project_id or not ade.startswith("/"):
        raise ValueError("this runs inside a Moru session (moru-ade and the Project id are needed)")
    prompt = brief.rstrip() + _report_line(project, item_id, session_id)
    where = ["--catalog-path", catalog] if catalog.startswith("/") else []
    done = run([ade, *where, "session", "send", "--project", project_id, "--session", session_id, "--submit",
                "--prompt-file", "-"], input=prompt.encode("utf-8"), capture_output=True, timeout=60)
    if done.returncode != 0:
        raise RuntimeError(f"the session did not take it: {done.stderr.decode('utf-8', 'replace').strip()[:300]}")
    sub._write_atomic(folder / f".{item_id}.hand-{session_id}.json",
                      {"schema": 1, "sessionId": session_id, "handedAt": sub._now()})
    return {"id": item_id, "handedTo": session_id}


def report(project: Path, item_id: str, summary: str, *, session: str | None = None,
           environ: dict[str, str] | None = None) -> dict[str, Any]:
    """The session a part was handed to reports its result for the lead."""
    environ = dict(os.environ) if environ is None else environ
    sub._require_inbox_item(project, item_id)
    folder = sub._hq(project) / "lead-inbox"
    session = sub._id_or_none(session) or sub._id_or_none(environ.get("MORU_SESSION_ID"))
    if not sub._id_or_none(item_id) or not session or not (folder / f".{item_id}.hand-{session}.json").is_file():
        raise ValueError("no part of that request was handed to this session")
    if not summary.strip():
        raise ValueError("say what was done and how it was checked")
    text = summary if len(summary) <= REPORT_CHARS else summary[:REPORT_CHARS - 1] + "…"
    sub._write_atomic(folder / f".{item_id}.report-{session}.json",
                      {"schema": 1, "sessionId": session, "summary": text, "reportedAt": sub._now()})
    return {"id": item_id, "reported": True, "session": session}


def _changed_files(status: dict[str, Any]) -> list[str]:
    work = Path(str(status.get("workDir") or ""))
    if not status.get("workDir") or not work.is_dir():
        return []
    try:
        out = sub._git(work, "status", "--short", "--untracked-files=all", "--", ".", ":(exclude).moru").decode()
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return []
    return [line.strip() for line in out.splitlines() if line.strip()][:MAX_FILES]


def _clip(text: Any) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= WAIT_SUMMARY_CHARS else text[:WAIT_SUMMARY_CHARS - 1] + "…"


def snapshot(project: Path, item_id: str) -> dict[str, Any]:
    state, _, finished_runs = _observe(project, item_id)
    _attach_files(finished_runs)
    return state


def _attach_files(finished_runs: list[tuple[dict, dict]]) -> None:
    for row, status in finished_runs:
        row["files"] = _changed_files(status)


def _observe_permission(project: Path, folder: Path, summary: Any) -> tuple[dict, str]:
    response = NativeProbe.request("--completion-probe", "hq-lead-wait-observe", {
        "project": str(project),
        "tail": folder.name,
        "summary": str(summary or ""),
    })
    if response is not None:
        permission, clipped = response.get("permission"), response.get("summary")
        if isinstance(permission, dict) and isinstance(clipped, str) and len(clipped) <= WAIT_SUMMARY_CHARS:
            return permission, clipped
    return sub._read(folder / "permission.json") or {}, _clip(summary)


def _permission_batch(project: Path, rows: list[dict], metrics: bool) -> dict[str, tuple[dict, str]]:
    """One fresh native observation per poll. An empty result selects direct Python reads for every row."""
    if (not 2 <= len(rows) <= 32 or len({row["tail"] for row in rows}) != len(rows)
            or sum(len(row["summary"]) for row in rows) > 1024 * 1024):
        return {}
    poll = os.urandom(16).hex()
    response = NativeProbe.request("--completion-probe", "hq-lead-wait-observe", {
        "project": str(project), "poll": poll, "metrics": metrics, "rows": rows,
    })
    if type(response) is not dict or set(response) != {"poll", "rows"} or response["poll"] != poll:
        return {}
    observed = response["rows"]
    if type(observed) is not list or len(observed) != len(rows):
        return {}
    result = {}
    keys = {"tail", "summary", "permission" if metrics else "waiting"}
    for source, item in zip(rows, observed):
        if (type(item) is not dict or set(item) != keys or item["tail"] != source["tail"]
                or item["summary"] != _clip(source["summary"])):
            return {}
        if metrics:
            permission = item["permission"]
            if type(permission) is not dict:
                return {}
        else:
            if type(item["waiting"]) is not bool:
                return {}
            permission = {"state": "waiting"} if item["waiting"] else {}
        result[source["tail"]] = permission, item["summary"]
    return result


def _observe(project: Path, item_id: str, *, poll_metrics: bool = False) -> tuple[dict, dict, list[tuple[dict, dict]]]:
    runs = []
    live = {}
    finished_runs = []
    parts = sub._sub_runs_for(project, item_id)
    rows = [{"tail": chain[-1], "summary": str(status.get("summary") or "")}
            for chain, status in parts.values() if chain and status]
    batch = _permission_batch(project, rows, poll_metrics)
    for run_id, (chain, status) in parts.items():
        if not chain:
            runs.append({"reqId": run_id, "state": "pending"})
            continue
        identity = {"runId": chain[-1]}
        if len(chain) > 1:
            identity["firstRunId"] = chain[0]
        if not status:
            runs.append({**identity, "state": "accepted"})
            continue
        folder = sub._hq(project) / "runs" / chain[-1]
        if len(rows) == 1:
            permission, summary = _observe_permission(project, folder, status.get("summary"))
        elif batch:
            permission, summary = batch[chain[-1]]
        else:
            permission, summary = sub._read(folder / "permission.json") or {}, _clip(status.get("summary"))
        asking = permission.get("state") == "waiting"
        row = {**identity, "state": status.get("state"), "summary": summary}
        if status.get("closeout"):
            row["closeout"] = status["closeout"]
        if row["state"] == "permission_needed" or asking:
            row["waitingFor"] = "CEO"
        if row["state"] == "done":
            finished_runs.append((row, status))
        if poll_metrics and (row["state"] in ("running", "permission_needed") or asking):
            verdict = sub._read(folder / "verdict.json") if asking else None
            live[run_id] = (chain, status, permission, verdict)
        runs.append(row)
    sessions = [{"sessionId": hand["sessionId"], "reported": "report" in hand,
                 **({"report": _clip(hand["report"])} if "report" in hand else {})}
                for hand in sub.handoffs(project, item_id)]
    projects = [
        {
            "delId": d["delId"],
            **({"serviceId": d["serviceId"]} if d.get("serviceId") else {"to": d.get("to")}),
            **({"childInboxId": d["childInboxId"]} if d.get("childInboxId") else {}),
            "state": d.get("state"),
            **({"summary": _clip(d["summary"])} if "summary" in d else {}),
        }
        for d in delegate.delegations(project, item_id)
    ]
    finished = (all(run.get("state") in sub.TERMINAL_STATES for run in runs)
                and all(session["reported"] for session in sessions)
                and all(proj.get("state") in sub.TERMINAL_STATES for proj in projects))
    return {"id": item_id, "finished": finished, "runs": runs, "sessions": sessions, "projects": projects}, live, finished_runs


def wait_for(project: Path, item_id: str, *, timeout: float = 540.0, poll: float = 5.0, poll_metrics: bool = False,
             sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """Wait until every sub run for the request ended and every handed session reported; one compact result.

    A run waiting for the CEO's permission answer keeps the wait going. The default timeout stays under a tool call's
    10-minute limit; on timeout the result says so and the lead waits again.
    """
    sub._require_inbox_item(project, item_id)
    deadline = clock() + max(0.0, timeout)
    previous: dict = {}
    metrics = {"polls": 0, "unchangedLiveObservations": 0, "deferredCompletedFileListings": 0}
    while True:
        state, live, finished_runs = _observe(project, item_id, poll_metrics=poll_metrics)
        if poll_metrics:
            metrics["polls"] += 1
            metrics["unchangedLiveObservations"] += sum(previous.get(key) == value for key, value in live.items())
            previous = live
            state["pollMetrics"] = metrics
        if not state["runs"] and not state["sessions"] and not state.get("projects"):
            return {**state, "finished": False, "note": "nothing was handed out for this request yet"}
        if state["finished"] or clock() >= deadline:
            _attach_files(finished_runs)
            return state if state["finished"] else {**state, "timedOut": True}
        if poll_metrics:
            metrics["deferredCompletedFileListings"] += len(finished_runs)
        sleep(poll)


def read_text(path: str) -> str:
    return sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
