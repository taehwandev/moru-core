#!/usr/bin/env python3
"""Delegated work as a visible Lab in the caller's Moru Task (`moru-hook worker`).

owner: LabWorker; allowed imports: Python stdlib only; forbidden imports: workflow mutators, network;
callers/tests: launcher alias `worker`, tests/test_agent_lab_worker.py;
verification: python3 -m unittest tests.test_agent_lab_worker.

`start` opens a Lab of the runtime (claude, codex or agy) in this session's Task through the app's own
`moru-ade task run --runtime lab-<runtime>` and prints its runId; `wait` follows `moru-ade session list`
until that Lab ends a turn and prints its answer; `send` gives the same open Lab a follow-up (continuing a
session costs less than a new one, so unfinished work stays in its Lab); `status` prints the Lab's row. Only a session the Moru
app started (MORU_ADE_BIN, MORU_PROJECT_ID, MORU_TASK_ID) can use it.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

RUNTIMES = ("claude", "codex", "agy")
POLL_SECONDS = 5.0
GONE_AFTER_SECONDS = 60.0


class WorkerError(Exception):
    pass


def _context(environ: dict[str, str]) -> dict[str, str]:
    needed = {"ade": "MORU_ADE_BIN", "project": "MORU_PROJECT_ID", "task": "MORU_TASK_ID"}
    found = {key: environ.get(name, "").strip() for key, name in needed.items()}
    missing = [needed[key] for key, value in found.items() if not value]
    if missing:
        raise WorkerError("Not a Moru app session (missing " + ", ".join(missing) + "); run the work directly.")
    found["catalog"] = environ.get("MORU_ADE_CATALOG_PATH", "").strip()
    return found


def _ade(context: dict[str, str], args: list[str], stdin: str | None = None) -> object:
    command = [context["ade"], *(["--catalog-path", context["catalog"]] if context["catalog"] else []), *args]
    done = subprocess.run(command, input=stdin, capture_output=True, text=True, timeout=120, check=False)
    try:
        parsed = json.loads(done.stdout or "null")
    except json.JSONDecodeError as error:
        raise WorkerError(f"moru-ade answered no JSON: {(done.stderr or done.stdout).strip()[:300]}") from error
    if done.returncode != 0 or (isinstance(parsed, dict) and parsed.get("state") == "failed"):
        message = parsed.get("message") if isinstance(parsed, dict) else None
        raise WorkerError(f"moru-ade refused: {message or (done.stderr or done.stdout).strip()[:300]}")
    return parsed


PANE_LIMIT = 6
_NUMBERED = re.compile(r"^(.*?)\s*\((\d+)\)$")


def task_with_room(context: dict[str, str], limit: int = PANE_LIMIT) -> str:
    """This session's Task while it shows fewer than `limit` sessions, else its continuation "Title (n)" (reused while it
    has room, created otherwise): a Task with more panes is too small to read and slow to change."""

    rows = _ade(context, ["session", "list", "--project", context["project"]])
    rows = [row for row in rows if isinstance(row, dict) and row.get("taskId")] if isinstance(rows, list) else []
    counts: dict[str, int] = {}
    titles: dict[str, str] = {}
    for row in rows:
        counts[row["taskId"]] = counts.get(row["taskId"], 0) + 1
        if row.get("taskTitle"):
            titles[row["taskId"]] = str(row["taskTitle"])
    if counts.get(context["task"], 0) < limit:
        return context["task"]
    own = titles.get(context["task"], "Task")
    match = _NUMBERED.match(own)
    base = (match.group(1) if match else own).strip() or "Task"
    following = 2
    for task_id, title in titles.items():
        numbered = _NUMBERED.match(title)
        if not numbered or numbered.group(1).strip() != base:
            continue
        if counts.get(task_id, 0) < limit:
            return task_id
        following = max(following, int(numbered.group(2)) + 1)
    created = _ade(context, ["task", "create", "--project", context["project"], "--keep-selection",
                             "--title", f"{base} ({following})"])
    task_id = ((created or {}).get("resolved") or {}).get("taskId") if isinstance(created, dict) else None
    if not task_id:
        raise WorkerError("This Task is full and the app opened no continuation Task.")
    return str(task_id)


def start(context: dict[str, str], runtime: str, prompt: str, folder: str | None, model: str | None = None) -> str:
    if runtime not in RUNTIMES:
        raise WorkerError(f"--runtime takes one of {', '.join(RUNTIMES)}")
    if not prompt.strip():
        raise WorkerError("The prompt is empty.")
    task = task_with_room(context)
    args = ["task", "run", "--project", context["project"], "--task", task,
            "--runtime", f"lab-{runtime}", "--prompt-file", "-", "--submit"]
    if folder:
        args += ["--folder", str(Path(folder).resolve())]
    if model:
        args += ["--model", model]
    result = _ade(context, args, stdin=prompt)
    run_id = ((result or {}).get("resolved") or {}).get("runId") if isinstance(result, dict) else None
    if not run_id:
        raise WorkerError("The app opened no Lab.")
    return str(run_id)


def lab_row(context: dict[str, str], run_id: str) -> dict | None:
    rows = _ade(context, ["session", "list", "--project", context["project"]])
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and row.get("lab") and row.get("runId") == run_id:
            return row
    return None


def send(context: dict[str, str], run_id: str, prompt: str, timeout: float = 30.0,
         sleep=time.sleep, clock=time.monotonic) -> str:
    """Type a follow-up into the same open Lab and submit it; its earlier turns stay in context. Returns once the
    Lab shows the new turn (working, or a different answer), so a following `wait` never takes the previous answer."""

    if not prompt.strip():
        raise WorkerError("The prompt is empty.")
    row = lab_row(context, run_id)
    session = (row or {}).get("sessionId")
    if not session:
        raise WorkerError("That Lab is not open in this Project; start a new one.")
    before = (row or {}).get("reply")
    _ade(context, ["session", "send", "--project", context["project"], "--session", str(session),
                   "--prompt-file", "-", "--submit", "--wait-seconds", "30"], stdin=prompt)
    began = clock()
    while clock() - began < timeout:
        now = lab_row(context, run_id) or {}
        if now.get("state") != "idle" or now.get("reply") != before:
            return str(run_id)
        sleep(1.0)
    raise WorkerError("The follow-up was typed but the Lab shows no new turn; look at the Lab.")


def wait(context: dict[str, str], run_id: str, timeout: float, sleep=time.sleep, clock=time.monotonic) -> str:
    """The Lab's answer once a turn ends; a pending question is reported once and waited out."""

    began = clock()
    missing_since: float | None = None
    told = ""
    while clock() - began < timeout:
        row = lab_row(context, run_id)
        if row is None:
            missing_since = missing_since if missing_since is not None else clock()
            if clock() - missing_since >= GONE_AFTER_SECONDS:
                raise WorkerError("The Lab is no longer open in this Task.")
        else:
            missing_since = None
            if row.get("state") == "idle" and row.get("reply"):
                return str(row["reply"])
            attention = (row.get("attention") or {}).get("text") if row.get("state") == "waiting" else ""
            if attention and attention != told:
                print(f"The Lab waits for an answer (answer it in the Lab or the CEO Room): {attention}",
                      file=sys.stderr)
                told = attention
        sleep(POLL_SECONDS)
    raise WorkerError(f"No answer within {int(timeout)} seconds; the Lab keeps working (run wait again).")


def main(argv: list[str] | None = None, environ: dict[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="moru-hook worker", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="action", required=True)
    begin = sub.add_parser("start", help="open a Lab with the prompt and print its runId")
    begin.add_argument("--runtime", required=True, choices=RUNTIMES)
    begin.add_argument("--prompt-file", required=True, help="a file, or - for stdin")
    begin.add_argument("--folder", help="a folder inside the Project for the Lab to work in")
    begin.add_argument("--model", help="the Lab's model, e.g. claude-fable-5-2, gpt-6.2-astra, gemini-4-neon-high")
    follow = sub.add_parser("wait", help="print the Lab's answer once it ends a turn")
    follow.add_argument("--run", required=True)
    follow.add_argument("--timeout", type=float, default=3600.0)
    more = sub.add_parser("send", help="give the same open Lab a follow-up (cheaper than a new Lab)")
    more.add_argument("--run", required=True)
    more.add_argument("--prompt-file", required=True, help="a file, or - for stdin")
    look = sub.add_parser("status", help="print the Lab's session row")
    look.add_argument("--run", required=True)
    args = parser.parse_args(argv)
    try:
        context = _context(dict(os.environ if environ is None else environ))
        if args.action == "start":
            prompt = sys.stdin.read() if args.prompt_file == "-" else Path(args.prompt_file).read_text(encoding="utf-8")
            print(json.dumps({"runId": start(context, args.runtime, prompt, args.folder, args.model), "runtime": args.runtime}))
        elif args.action == "send":
            prompt = sys.stdin.read() if args.prompt_file == "-" else Path(args.prompt_file).read_text(encoding="utf-8")
            print(json.dumps({"runId": send(context, args.run, prompt), "sent": True}))
        elif args.action == "wait":
            print(wait(context, args.run, args.timeout))
        else:
            print(json.dumps(lab_row(context, args.run), ensure_ascii=False))
    except (WorkerError, OSError, subprocess.SubprocessError) as error:
        print(f"moru-hook worker: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
