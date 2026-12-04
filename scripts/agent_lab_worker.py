#!/usr/bin/env python3
"""Delegated work as a visible Lab in the caller's Moru Task (`moru-hook worker`).

owner: LabWorker; allowed imports: Python stdlib and NativeProbe; forbidden imports: workflow mutators, network;
callers/tests: launcher alias `worker`, tests/test_agent_lab_worker.py;
verification: python3 -m unittest tests.test_agent_lab_worker.

`start` opens a Lab of the runtime (claude, codex, agy or grok) in this session's Task through the app's own
`moru-ade task run --runtime lab-<runtime>` and prints its runId (it first reuses the finished Lab it opened for the
most similar work, with the same runtime, model and folder, so that work keeps its context; `--fresh` opens a new
one; `--once` opens a new one for a one-off check that is never reused); `wait` follows `moru-ade session list`
until that Lab ends a turn and prints its whole answer (`moru-ade session read`; the list's `reply` is cut at about
12,000 characters and is only the fallback for an app without that command), then closes a `--once` Lab with
`moru-ade task close-run` so finished one-off Labs do not fill the Task; `send` gives the same open Lab a follow-up
(continuing a session costs less than a new one, so unfinished work stays in its Lab); `status` prints the Lab's row.
Only a session the Moru app started (MORU_ADE_BIN, MORU_PROJECT_ID, MORU_TASK_ID) can use it.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

if __package__:
    from .support.native_probe_transport import NativeProbe
else:
    from support.native_probe_transport import NativeProbe

RUNTIMES = ("claude", "codex", "agy", "grok")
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


def _list_rows(context: dict[str, str]) -> list[dict]:
    rows = _ade(context, ["session", "list", "--project", context["project"]])
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _task_pane_count(rows: list[dict], task_id: str) -> int:
    return sum(1 for row in rows if row.get("taskId") == task_id)


def task_is_full(context: dict[str, str], limit: int = PANE_LIMIT) -> bool:
    """Whether this session's Task already shows `limit` sessions (looks only; creates nothing)."""

    return _task_pane_count(_list_rows(context), context["task"]) >= limit


_NUMBERED = re.compile(r"^(.*?)\s*\((\d+)\)$")


def _native_continuation(tasks: list[dict], base: str, limit: int) -> tuple[int | None, int] | None:
    if not 0 < len(tasks) <= 256 or type(limit) is not int or not 0 < limit < 2**63:
        return None
    rows = [(_task_title(task), _task_session_count(task)) for task in tasks]
    if any(len(title) > 256 or (title and not title.isprintable()) or not -(2**63) <= count < 2**63
           for title, count in rows):
        return None
    result = NativeProbe.request("--completion-probe", "lab-continuation-task", {
        "rows": rows, "base": base, "limit": limit,
    })
    if result is None:
        return None
    if set(result) == {"task_index"}:
        index = result["task_index"]
        if type(index) is int and 0 <= index < len(rows):
            title, count = rows[index]
            numbered = _NUMBERED.match(title)
            if count < limit and numbered and numbered.group(1).strip() == base:
                return index, 2
    if set(result) == {"next_number"}:
        number = result["next_number"]
        if type(number) is int and 2 <= number < 2**64:
            return None, number
    return None


def _task_title(task: dict) -> str:
    return str(task.get("title") or "")


def _task_session_count(task: dict) -> int:
    value = task.get("sessionCount")
    return int(value) if isinstance(value, int) else 0


def _python_continuation(tasks: list[dict], base: str, limit: int) -> tuple[int | None, int]:
    following = 2
    for index, task in sorted(enumerate(tasks), key=lambda row: _task_title(row[1])):
        numbered = _NUMBERED.match(_task_title(task))
        if not numbered or numbered.group(1).strip() != base:
            continue
        if _task_session_count(task) < limit:
            return index, following
        following = max(following, int(numbered.group(2)) + 1)
    return None, following


def task_with_room(context: dict[str, str], limit: int = PANE_LIMIT) -> str:
    """This session's Task while it holds fewer than `limit` sessions; else its continuation "Title (n)" that still has
    room, and only when none has room a new one. Read from `task list`, which also shows empty Tasks, so a
    continuation just created is reused instead of piling up more."""

    listed = _ade(context, ["task", "list", "--project", context["project"]])
    tasks = [t for t in listed if isinstance(t, dict)] if isinstance(listed, list) else []

    own = next((t for t in tasks if str(t.get("id") or t.get("taskId")) == context["task"]), None)
    if own is None or _task_session_count(own) < limit:
        return context["task"]
    title = _task_title(own) or "Task"
    match = _NUMBERED.match(title)
    base = (match.group(1) if match else title).strip() or "Task"
    index, following = _native_continuation(tasks, base, limit) or _python_continuation(tasks, base, limit)
    if index is not None:
        return str(tasks[index].get("id") or tasks[index].get("taskId"))
    created = _ade(context, ["task", "create", "--project", context["project"], "--keep-selection",
                             "--title", f"{base} ({following})"])
    task_id = ((created or {}).get("resolved") or {}).get("taskId") if isinstance(created, dict) else None
    if not task_id:
        raise WorkerError("This Task is full and the app opened no continuation Task.")
    return str(task_id)


SIMILAR_AT = 0.15
_WORD = re.compile(r"\w{2,}", re.UNICODE)


def _words(text: str) -> set[str]:
    return {w.lower() for w in _WORD.findall(text)}


def similarity(prompt: str, earlier: list[str]) -> float:
    """Word overlap (Jaccard) between a new prompt and what a Lab was asked before."""

    new, old = _words(prompt), _words(" ".join(earlier))
    return len(new & old) / len(new | old) if new and old else 0.0


def _registry_path(context: dict[str, str], environ: dict[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    base = Path(env.get("MORU_LAB_WORKER_HOME") or Path.home() / ".moru" / "lab-workers")
    return base / f"{re.sub(r'[^A-Za-z0-9._-]', '_', context['project'])}.json"


class _Registry:
    """The Labs this worker opened in a Project (never the user's own), with what each was asked; held under a lock."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def __enter__(self) -> "_Registry":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = open(self.path.with_suffix(".lock"), "w")
        fcntl.flock(self._lock, fcntl.LOCK_EX)
        try:
            self.labs: dict[str, dict] = json.loads(self.path.read_text(encoding="utf-8")).get("labs", {})
        except (OSError, ValueError):
            self.labs = {}
        return self

    def __exit__(self, *_: object) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"labs": self.labs}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)
        fcntl.flock(self._lock, fcntl.LOCK_UN)
        self._lock.close()

    def note(self, run_id: str, runtime: str, model: str | None, folder: str | None, prompt: str,
             once: bool = False) -> None:
        lab = self.labs.setdefault(run_id, {"runtime": runtime, "model": model, "folder": folder, "prompts": []})
        lab["prompts"] = (lab["prompts"] + [prompt[:4000]])[-5:]
        lab["usedAt"] = time.time()
        if once:
            lab["once"] = True


def _reusable_from_rows(rows: list[dict], task_id: str, registry: _Registry, runtime: str, model: str | None,
                        folder: str | None, *, runtime_only: bool = False) -> list[tuple[str, dict]]:
    """Finished Labs this worker opened, still open and idle (never user-opened Labs, terminals, or one-off Labs), in
    `task_id` or in any other Task of the project: a full Task sends new Labs to its continuation "Title (n)", and those
    idle Labs must be reused instead of opening more. When `runtime_only` is False, matches runtime, model and folder;
    when True, matches runtime only."""

    open_ids = {row.get("runId") for row in rows if row.get("runId")}
    for gone in [run_id for run_id in registry.labs if run_id not in open_ids]:
        del registry.labs[gone]
    idle = {row.get("runId") for row in rows if row.get("lab")
            and row.get("state") == "idle" and not row.get("typing") and row.get("runId")}
    matched: list[tuple[str, dict]] = []
    for run_id, lab in registry.labs.items():
        if run_id not in idle or lab.get("once") or lab.get("runtime") != runtime:
            continue
        if not runtime_only and (lab.get("model") != model or lab.get("folder") != folder):
            continue
        matched.append((run_id, lab))
    return matched


def _best_reusable(candidates: list[tuple[str, dict]], prompt: str) -> tuple[float, str] | None:
    if not candidates:
        return None
    scored = sorted(
        ((similarity(prompt, lab.get("prompts", [])), -float(lab.get("usedAt", 0)), run_id)
         for run_id, lab in candidates),
        reverse=True,
    )
    return scored[0][0], scored[0][2]


def start(context: dict[str, str], runtime: str, prompt: str, folder: str | None, model: str | None = None,
          fresh: bool = False, once: bool = False, sleep=time.sleep, clock=time.monotonic,
          poll_seconds: float = POLL_SECONDS) -> str:
    return start_or_reuse(context, runtime, prompt, folder, model, fresh, once,
                          sleep=sleep, clock=clock, poll_seconds=poll_seconds)[0]


def start_or_reuse(context: dict[str, str], runtime: str, prompt: str, folder: str | None, model: str | None = None,
                   fresh: bool = False, once: bool = False, limit: int = PANE_LIMIT,
                   sleep=time.sleep, clock=time.monotonic, poll_seconds: float = POLL_SECONDS) -> tuple[str, bool]:
    """The Lab that takes `prompt`: in this session's Task, or its continuation Task once this one is full.
    - While the Task has room (< `limit`): reuses a similar finished delegated Lab (same runtime, model, folder),
      otherwise opens a new Lab.
    - When the Task is full (>= `limit`):
      (1) reuses the most similar idle delegated Lab in this Task (same runtime+model+folder first, else same runtime);
      (2) if none is idle, opens the Lab in the Task's continuation "Title (n)" that has room (`task_with_room`),
          creating one only when none has room.
    User-opened Labs and terminals are never reused. `once` always opens a new Lab (in a continuation Task if full) and `wait`
    closes it after its answer. Answers (runId, reused)."""

    if runtime not in RUNTIMES:
        raise WorkerError(f"--runtime takes one of {', '.join(RUNTIMES)}")
    if not prompt.strip():
        raise WorkerError("The prompt is empty.")
    place = str(Path(folder).resolve()) if folder else None
    with _Registry(_registry_path(context)) as registry:
        rows = _list_rows(context)
        full = _task_pane_count(rows, context["task"]) >= limit
        if not once:
            exact = _reusable_from_rows(rows, context["task"], registry, runtime, model, place, runtime_only=False)
            best_exact = _best_reusable(exact, prompt)
            chosen = None
            if not fresh and best_exact and best_exact[0] >= SIMILAR_AT:
                chosen = best_exact[1]
            elif full and not fresh:
                if best_exact:
                    chosen = best_exact[1]
                else:
                    same_rt = _reusable_from_rows(rows, context["task"], registry, runtime, model, place,
                                                  runtime_only=True)
                    best_rt = _best_reusable(same_rt, prompt)
                    if best_rt:
                        chosen = best_rt[1]
            if chosen:
                send(context, chosen, prompt, sleep=sleep, clock=clock)
                registry.note(chosen, runtime, model, place, prompt)
                return chosen, True
        # A full Task with no idle delegated Lab to reuse: open in its continuation Task that has room, creating one
        # only when none does, instead of waiting for a pane to free up.
        task = task_with_room(context, limit) if full else context["task"]
        run_id = _open(context, runtime, prompt, place, model, task=task)
        registry.note(run_id, runtime, model, place, prompt, once=once)
        return run_id, False

def _open(context: dict[str, str], runtime: str, prompt: str, folder: str | None, model: str | None,
          task: str | None = None) -> str:
    args = ["task", "run", "--project", context["project"], "--task", task or context["task"],
            "--runtime", f"lab-{runtime}", "--prompt-file", "-", "--submit"]
    if folder:
        args += ["--folder", folder]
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


def full_reply(context: dict[str, str], row: dict) -> str:
    """The Lab's whole last answer through `session read`; the row's own `reply` (cut by the list at about 12,000
    characters) when the app has no such command yet or the read gives nothing."""

    listed = str(row.get("reply") or "")
    session = row.get("sessionId")
    if not session:
        return listed
    try:
        read = _ade(context, ["session", "read", "--project", context["project"], "--session", str(session)])
    except (WorkerError, OSError, subprocess.SubprocessError):
        return listed
    whole = read.get("reply") if isinstance(read, dict) else None
    if not isinstance(whole, str) or not whole.strip():
        return listed
    if read.get("replyTruncated"):
        print("The Lab's answer is longer than the app returns; its end is cut (read the rest in the Lab).",
              file=sys.stderr)
    return whole


def close_if_once(context: dict[str, str], run_id: str, row: dict) -> bool:
    """Closes the Lab when `start --once` opened it, now that its answer is in hand. A failed close is only reported:
    the answer is still returned and the Lab stays open (and marked one-off) for the next `wait` or the user."""

    try:
        with _Registry(_registry_path(context)) as registry:
            if not (registry.labs.get(run_id) or {}).get("once"):
                return False
        _ade(context, ["task", "close-run", "--project", context["project"],
                       "--task", str(row.get("taskId") or context["task"]), "--run", run_id])
        with _Registry(_registry_path(context)) as registry:
            registry.labs.pop(run_id, None)
        return True
    except (WorkerError, OSError, subprocess.SubprocessError) as error:
        print(f"The one-off Lab stays open (close it in the app): {error}", file=sys.stderr)
        return False


def wait(context: dict[str, str], run_id: str, timeout: float, sleep=time.sleep, clock=time.monotonic) -> str:
    """The Lab's whole answer once a turn ends; a pending question is reported once and waited out. A one-off Lab
    (`start --once`) is closed right after its answer is read."""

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
                reply = full_reply(context, row)
                close_if_once(context, run_id, row)
                return reply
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
    begin.add_argument("--fresh", action="store_true", help="open a new Lab instead of reusing a finished one")
    begin.add_argument("--once", action="store_true",
                       help="a one-off Lab (a check, an analysis): always new, never reused, closed once wait returns "
                            "its answer")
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
            run_id, reused = start_or_reuse(context, args.runtime, prompt, args.folder, args.model, args.fresh,
                                            args.once)
            print(json.dumps({"runId": run_id, "runtime": args.runtime, "reused": reused, "once": args.once}))
        elif args.action == "send":
            prompt = sys.stdin.read() if args.prompt_file == "-" else Path(args.prompt_file).read_text(encoding="utf-8")
            run_id = send(context, args.run, prompt)
            with _Registry(_registry_path(context)) as registry:
                if run_id in registry.labs:
                    lab = registry.labs[run_id]
                    registry.note(run_id, lab["runtime"], lab.get("model"), lab.get("folder"), prompt)
            print(json.dumps({"runId": run_id, "sent": True}))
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
