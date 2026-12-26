#!/usr/bin/env python3
"""Delegated work as a visible agent terminal in the caller's Moru Task (`moru-hook worker`).

owner: LabWorker; allowed imports: Python stdlib and NativeProbe; forbidden imports: workflow mutators, network;
callers/tests: launcher alias `worker`, tests/test_agent_lab_worker.py;
verification: python3 -m unittest tests.test_agent_lab_worker.

`start` opens a terminal agent session of the runtime (claude, codex, agy or grok) in this session's Task through the
app's own `moru-ade task run --runtime <runtime>` and prints its runId. It first reuses an idle worker terminal it
opened with the same runtime (and the same model or folder when one is given), preferring the one that did the most
similar work, so that work keeps its context; it opens a new terminal only when no such worker is idle. `--fresh`
opens a new one anyway; `--once` opens a new one for a one-off check that is never reused. A worker stays open and
idle after its answer, so the next `start` takes it up again, until the app quits: a quit keeps a worker that is
still at work or waits for the user (the app reattaches it and still names its Run) and ends one whose turn is over,
so finished workers do not come back as panes on the next launch. `wait` follows `moru-ade session list` until that terminal ends a turn and prints its
whole answer (`moru-ade session read`; the list's `reply` is cut at about 12,000 characters and is only the fallback
for an app without that command), then closes only a `--once` terminal with `moru-ade task close-run` so finished
one-off workers do not fill the Task; `send` types a follow-up into the same open terminal and submits it
(continuing a session costs less than a new one, so unfinished work stays in its terminal); `status` prints the
worker's row. Only a session the Moru app started (MORU_ADE_BIN, MORU_PROJECT_ID, MORU_TASK_ID) can use it.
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
    from .support import bg_worker
    from .support.bg_worker_protocol import moru_launcher, require_moru_launcher
    from .support.native_probe_transport import NativeProbe
else:
    from support import bg_worker
    from support.bg_worker_protocol import moru_launcher, require_moru_launcher
    from support.native_probe_transport import NativeProbe

RUNTIMES = ("claude", "codex", "agy", "grok")
BACKGROUND_RUNTIMES = frozenset({"claude", "codex", "agy", "grok"})
POLL_SECONDS = 5.0
GONE_AFTER_SECONDS = 60.0


class WorkerError(Exception):
    pass


def _exact_policy_reply(operation: str, payload: dict, expected: dict) -> dict:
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


def _context(environ: dict[str, str]) -> dict[str, str]:
    needed = {"ade": "MORU_ADE_BIN", "project": "MORU_PROJECT_ID", "task": "MORU_TASK_ID"}
    found = {key: environ.get(name, "").strip() for key, name in needed.items()}
    missing = [needed[key] for key, value in found.items() if not value]
    found["catalog"] = environ.get("MORU_ADE_CATALOG_PATH", "").strip()
    expected = (
        {"valid": False, "error": "Not a Moru app session (missing " + ", ".join(missing) + "); run the work directly."}
        if missing
        else {"valid": True, "context": found}
    )
    verdict = _exact_policy_reply(
        "lab-worker-context-policy",
        {
            "ade": environ.get("MORU_ADE_BIN", ""),
            "project": environ.get("MORU_PROJECT_ID", ""),
            "task": environ.get("MORU_TASK_ID", ""),
            "catalog": environ.get("MORU_ADE_CATALOG_PATH", ""),
        },
        expected,
    )
    if not verdict["valid"]:
        raise WorkerError(verdict["error"])
    return dict(verdict["context"])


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
    if not 0 < len(tasks) <= 4096 or type(limit) is not int or not 0 < limit < 2**63:
        return None
    rows = [(_task_title(task), _task_session_count(task)) for task in tasks]
    if any(len(title) > 256 or (title and not title.isprintable()) or not -(2**63) <= count < 2**63
           for title, count in rows):
        return None
    result = NativeProbe.request("--completion-probe", "lab-continuation-task", {
        "rows": rows, "base": base, "limit": limit,
    })
    if type(result) is not dict:
        return None
    if set(result) == {"task_index"}:
        index = result["task_index"]
        if type(index) is int and 0 <= index < len(rows):
            title, count = rows[index]
            numbered = _NUMBERED.match(title)
            if count < limit and numbered and numbered.group(1).strip() == base:
                # An available row can still be stale or behind an earlier equal title.
                for other, (name, used) in enumerate(rows):
                    if used < limit and (name, other) < (title, index):
                        match = _NUMBERED.match(name)
                        if match and match.group(1).strip() == base:
                            return None
                return index, 2
    if set(result) == {"next_number"}:
        number = result["next_number"]
        if type(number) is int and 2 <= number < 2**64:
            # Never create a task solely on the authority of a probe reply.
            following = 2
            for title, count in rows:
                numbered = _NUMBERED.match(title)
                if numbered and numbered.group(1).strip() == base:
                    if count < limit:
                        return None
                    following = max(following, int(numbered.group(2)) + 1)
            if number == following:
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


_WORD = re.compile(r"\w{2,}", re.UNICODE)


def _words(text: str) -> set[str]:
    return {w.lower() for w in _WORD.findall(text)}


def similarity(prompt: str, earlier: list[str]) -> float:
    """Word overlap (Jaccard) between a new prompt and what a worker was asked before."""

    new, old = _words(prompt), _words(" ".join(earlier))
    score = len(new & old) / len(new | old) if new and old else 0.0
    reply = NativeProbe.request("--completion-probe", "lab-worker-reuse-rank", {
        "mode": "similarity", "prompt": prompt, "earlier": list(earlier),
    })
    if (isinstance(reply, dict) and set(reply) == {"score"}
            and type(reply["score"]) in (int, float) and not isinstance(reply["score"], bool)
            and abs(float(reply["score"]) - score) <= 1e-12):
        return float(reply["score"])
    return score


def _registry_path(context: dict[str, str], environ: dict[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    base = Path(env.get("MORU_LAB_WORKER_HOME") or Path.home() / ".moru" / "lab-workers")
    return base / f"{re.sub(r'[^A-Za-z0-9._-]', '_', context['project'])}.json"


class _Registry:
    """The sessions this worker opened in a Project (never the user's own), with what each was asked; held under a
    lock. Keyed by runId (the key is still `labs` so older files load); a worker terminal is marked `terminal` and
    remembers its sessionId once seen, so it is found again even when a list row briefly lacks its runId."""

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
             once: bool = False, terminal: bool = True) -> None:
        lab = self.labs.setdefault(run_id, {"runtime": runtime, "model": model, "folder": folder, "prompts": []})
        lab["prompts"] = (lab["prompts"] + [prompt[:4000]])[-5:]
        lab["usedAt"] = time.time()
        if terminal:
            lab["terminal"] = True
        if once:
            lab["once"] = True

    def link(self, rows: list[dict]) -> dict[str, dict] | None:
        """Remembers each worker's sessionId from the rows and forgets the workers no longer open. An empty list (an
        app still restoring its sessions) forgets nothing. Return a complete verified batch for the reuse pass."""

        if not rows:
            return None
        batch = _native_worker_rows(rows, self.labs)
        for run_id, lab in list(self.labs.items()):
            row = batch[run_id] if batch is not None else _row_for(rows, run_id, lab)
            if row is None:
                del self.labs[run_id]
            elif row.get("sessionId"):
                lab["sessionId"] = str(row["sessionId"])
        return batch


_RUN_ID = re.compile(r"[A-Za-z0-9._:-]{1,96}")


def _native_worker_rows(rows: list[dict], labs: dict[str, dict]) -> dict[str, dict] | None:
    """Replace two nested scans only for large, complete and unambiguous run ID matches."""
    if len(labs) > len(rows) or len(rows) > 4096 or len(labs) * len(rows) < 65536:
        return None
    if any(type(row) is not dict for row in rows):
        return None
    row_ids = [row.get("runId") for row in rows]
    if (any(type(key) is not str or not _RUN_ID.fullmatch(key) for key in (*labs, *row_ids))
            or len(set(row_ids)) != len(row_ids)):
        return None
    reply = NativeProbe.request("--completion-probe", "lab-continuation-task", {
        "run_ids": list(labs), "row_ids": row_ids,
    })
    if type(reply) is not dict or set(reply) != {"indices"}:
        return None
    indices = reply["indices"]
    if type(indices) is not list or len(indices) != len(labs):
        return None
    # A native hint cannot transfer ownership or prune a missing worker. Validate
    # every match against the original session list before changing the registry.
    batch = {}
    for run_id, index in zip(labs, indices):
        if type(index) is not int or not 0 <= index < len(rows) or rows[index].get("runId") != run_id:
            return None
        batch[run_id] = rows[index]
    return batch


def _row_for(rows: list[dict], run_id: str, lab: dict | None = None) -> dict | None:
    """The row of the session `run_id` opened; else the row with the sessionId this worker remembered for it, when
    that row names no other Run."""

    for row in rows:
        if row.get("runId") == run_id:
            return row
    session = (lab or {}).get("sessionId")
    if session:
        for row in rows:
            if row.get("sessionId") == session and row.get("runId") in (None, "", run_id):
                return row
    return None


def _reusable_from_rows(rows: list[dict], registry: _Registry, runtime: str, model: str | None,
                        folder: str | None) -> list[tuple[str, dict]]:
    """Idle worker terminals this worker opened with `runtime`, in any Task of the project (a full Task sends new
    workers to its continuation "Title (n)") whose agent still runs. A given model or folder must match; never the
    user's own sessions, a Lab from before workers became terminals, or a one-off worker."""

    batch = registry.link(rows)
    candidates: list[tuple[str, dict]] = []
    # Keep the verified link batch on its single-probe path.
    project_flags = batch is None and 2 <= len(registry.labs) <= 256
    flags, indices = [], []
    for run_id, lab in registry.labs.items():
        if not lab.get("terminal") or lab.get("once") or lab.get("runtime") != runtime:
            continue
        if (model and lab.get("model") != model) or (folder and lab.get("folder") != folder):
            continue
        row = batch[run_id] if batch is not None else _row_for(rows, run_id, lab)
        # A terminal whose agent exited lists as "terminal": typing the prompt there would run it in the shell.
        if row is None:
            continue
        legacy, typing = bool(row.get("lab")), bool(row.get("typing"))
        matches, idle = row.get("agent") == runtime, row.get("state") == "idle"
        eligible = not legacy and matches and idle and not typing
        if project_flags:
            if eligible:
                indices.append(len(flags))
            flags.append({"lab": legacy, "agent_matches": matches, "idle": idle, "typing": typing})
        if project_flags or eligible:
            candidates.append((run_id, lab))
    if not project_flags:
        return candidates
    if len(flags) >= 2:
        plan = _exact_policy_reply("lab-worker-eligibility", {"rows": flags}, {"indices": indices})
        if all(type(i) is int for i in plan["indices"]):
            indices = plan["indices"]
    return [candidates[i] for i in indices]


def _best_reusable(candidates: list[tuple[str, dict]], prompt: str, model: str | None,
                   folder: str | None) -> str | None:
    """The worker that fits best: the same model and folder first, then the most similar earlier work, then the most
    recently used."""

    if not candidates:
        return None
    scored = sorted(
        ((lab.get("model") == model and lab.get("folder") == folder, similarity(prompt, lab.get("prompts", [])),
          float(lab.get("usedAt", 0)), run_id) for run_id, lab in candidates),
        reverse=True,
    )
    winner = scored[0][3]
    verdict = _exact_policy_reply(
        "lab-worker-reuse-rank",
        {
            "mode": "best_reusable",
            "prompt": prompt,
            "model": model,
            "folder": folder,
            "candidates": [
                {
                    "run_id": run_id,
                    "model": lab.get("model"),
                    "folder": lab.get("folder"),
                    "prompts": [str(p) for p in lab.get("prompts", [])],
                    "used_at": float(lab.get("usedAt", 0)),
                }
                for run_id, lab in candidates
            ],
        },
        {"run_id": winner},
    )
    return verdict["run_id"]


def caller_folder(cwd: str | None = None) -> str:
    """The checkout the caller works in: the git top level of `cwd` (a linked worktree stays itself), else `cwd`.
    A visible worker opens there, so it never silently runs in the parent session's Project root instead."""

    here = str(Path(cwd or os.getcwd()).resolve())
    try:
        done = subprocess.run(["git", "-C", here, "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                              timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return here
    top = done.stdout.strip() if done.returncode == 0 else ""
    return str(Path(top).resolve()) if top else here


_OUTSIDE_PROJECT = "session folder must be the Project folder"


def start(context: dict[str, str], runtime: str, prompt: str, folder: str | None, model: str | None = None,
          fresh: bool = False, once: bool = False, sleep=time.sleep, clock=time.monotonic,
          poll_seconds: float = POLL_SECONDS) -> str:
    return start_or_reuse(context, runtime, prompt, folder, model, fresh, once,
                          sleep=sleep, clock=clock, poll_seconds=poll_seconds)[0]


def start_or_reuse(context: dict[str, str], runtime: str, prompt: str, folder: str | None, model: str | None = None,
                   fresh: bool = False, once: bool = False, limit: int = PANE_LIMIT,
                   sleep=time.sleep, clock=time.monotonic, poll_seconds: float = POLL_SECONDS) -> tuple[str, bool]:
    """The worker terminal that takes `prompt`, as (runId, reused).
    - Unless `fresh` or `once`: reuses an idle worker terminal of the same runtime (see `_reusable_from_rows`), in
      this Task or a continuation, however full the Task is and however different the work.
    - Only when none is idle: opens a new terminal in this Task while it has room (< `limit`), else in its
      continuation "Title (n)" that has room (`task_with_room`), creating one only when none has room.
    User-opened sessions are never reused. `once` always opens a new terminal and `wait` closes it after its answer."""

    if runtime not in RUNTIMES:
        raise WorkerError(f"--runtime takes one of {', '.join(RUNTIMES)}")
    if not prompt.strip():
        raise WorkerError("The prompt is empty.")
    place = str(Path(folder).resolve()) if folder else None
    with _Registry(_registry_path(context)) as registry:
        rows = _list_rows(context)
        if not once and not fresh:
            chosen = _best_reusable(_reusable_from_rows(rows, registry, runtime, model, place), prompt, model, place)
            if chosen:
                send(context, chosen, prompt, sleep=sleep, clock=clock, lab=registry.labs.get(chosen))
                registry.note(chosen, runtime, model, place, prompt)
                return chosen, True
        full = _task_pane_count(rows, context["task"]) >= limit
        task = task_with_room(context, limit) if full else context["task"]
        run_id = _open(context, runtime, prompt, place, model, task=task)
        registry.note(run_id, runtime, model, place, prompt, once=once)
        return run_id, False


def _open(context: dict[str, str], runtime: str, prompt: str, folder: str | None, model: str | None,
          task: str | None = None) -> str:
    target = task or context["task"]
    args = ["task", "run", "--project", context["project"], "--task", target,
            "--runtime", runtime, "--prompt-file", "-", "--submit"]
    if folder:
        args += ["--folder", folder]
    if model:
        args += ["--model", model]
    args = _exact_policy_reply(
        "lab-worker-launch-argv",
        {"project": context["project"], "task": target, "runtime": runtime,
         "folder": folder or "", "model": model or ""},
        {"argv": args},
    )["argv"]
    try:
        result = _ade(context, args, stdin=prompt)
    except WorkerError as error:
        err_text = str(error)
        rewritten = bool(folder and _OUTSIDE_PROJECT in err_text)
        expected_err = (
            f"{folder} is not part of this session's Moru Project, so a visible worker cannot open there. "
            "Run it in the background (drop --visible), or start it from a session of that folder's Project."
        ) if rewritten else err_text
        verdict = _exact_policy_reply(
            "lab-worker-turn-policy",
            {"kind": "open_error", "folder": folder, "error_text": err_text},
            {"rewritten": rewritten, "error": expected_err},
        )
        if verdict["rewritten"]:
            raise WorkerError(verdict["error"]) from error
        raise
    run_id = ((result or {}).get("resolved") or {}).get("runId") if isinstance(result, dict) else None
    if not run_id:
        raise WorkerError("The app opened no worker terminal.")
    return str(run_id)


def worker_row(context: dict[str, str], run_id: str, lab: dict | None = None) -> dict | None:
    """The open session `run_id` started (a worker terminal, or a Lab an older worker opened)."""

    if lab is None:
        try:
            with _Registry(_registry_path(context)) as registry:
                lab = dict(registry.labs.get(run_id) or {})
        except OSError:
            lab = {}
    return _row_for(_list_rows(context), run_id, lab)



def send(context: dict[str, str], run_id: str, prompt: str, timeout: float = 30.0,
         sleep=time.sleep, clock=time.monotonic, lab: dict | None = None) -> str:
    """Type a follow-up into the same open worker terminal and submit it; its earlier turns stay in context. Returns
    once it shows the new turn (working, or a different answer), so a following `wait` never takes the previous
    answer. `lab` is the registry entry when the caller already holds the registry lock."""

    row = worker_row(context, run_id, lab) if prompt.strip() else None
    session = (row or {}).get("sessionId")
    pending = str((row.get("attention") or {}).get("text") or "") if (row or {}).get("state") == "waiting" else ""
    state = str((row or {}).get("state") or "")
    guard_error = None
    if not prompt.strip():
        guard_error = "The prompt is empty."
    elif not session:
        guard_error = "That worker is not open in this Project; start a new one."
    elif state == "waiting" or pending:
        guard_error = (
            "The worker waits for an answer" + (f" ({pending})" if pending else "")
            + "; answer it in its terminal or the CEO Room first, so the follow-up is not typed into that question."
        )
    verdict = _exact_policy_reply(
        "lab-worker-turn-policy",
        {"kind": "send_guard", "prompt": prompt, "has_session": bool(session), "state": state, "attention_text": pending},
        {"allowed": guard_error is None, "error": guard_error},
    )
    if not verdict["allowed"]:
        raise WorkerError(verdict["error"])
    before = (row or {}).get("reply")
    _ade(context, ["session", "send", "--project", context["project"], "--session", str(session),
                   "--prompt-file", "-", "--submit", "--wait-seconds", "30"], stdin=prompt)
    began = clock()
    while clock() - began < timeout:
        now = worker_row(context, run_id, lab) or {}
        if now.get("state") != "idle" or now.get("reply") != before:
            return str(run_id)
        sleep(1.0)
    raise WorkerError("The follow-up was typed but the worker shows no new turn; look at its terminal.")


def full_reply(context: dict[str, str], row: dict) -> str:
    """The worker's whole last answer through `session read`; the row's own `reply` (cut by the list at about 12,000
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
    valid_whole = isinstance(whole, str) and bool(whole.strip())
    truncated = bool(read.get("replyTruncated")) if isinstance(read, dict) else False
    verdict = _exact_policy_reply(
        "lab-worker-turn-policy",
        {"kind": "full_reply", "listed": listed, "whole": whole if isinstance(whole, str) else None, "reply_truncated": truncated},
        {"reply": whole if valid_whole else listed, "warn_truncated": valid_whole and truncated},
    )
    if verdict["warn_truncated"]:
        print("The worker's answer is longer than the app returns; its end is cut (read the rest in its terminal).",
              file=sys.stderr)
    return verdict["reply"]


def close_if_once(context: dict[str, str], run_id: str, row: dict) -> bool:
    """Closes the worker when `start --once` opened it, now that its answer is in hand; every other worker stays open
    and idle for its next turn. A failed close is only reported: the answer is still returned and the worker stays
    open (and marked one-off) for the next `wait` or the user."""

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
        print(f"The one-off worker stays open (close it in the app): {error}", file=sys.stderr)
        return False


def _wait_action(row: dict, told: str) -> tuple[str, str]:
    state = row.get("state")
    if state not in ("idle", "waiting"):
        return "poll", ""
    attention = (row.get("attention") or {}).get("text") if state == "waiting" else ""
    has_reply = bool(row.get("reply"))
    has_question = bool(attention)
    repeated = has_question and attention == told
    action = "poll"
    if state == "idle" and has_reply:
        action = "read"
    elif has_question and not repeated:
        action = "notify"
    if not has_reply and not has_question:
        return action, ""
    plan = _exact_policy_reply("lab-worker-wait-action", {
        "state": state, "has_reply": has_reply, "has_question": has_question, "repeated": repeated,
    }, {"action": action})
    return plan["action"], attention or ""


def wait(context: dict[str, str], run_id: str, timeout: float, sleep=time.sleep, clock=time.monotonic) -> str:
    """The worker's whole answer once a turn ends; a pending question is reported once and waited out. A one-off
    worker (`start --once`) is closed right after its answer is read; any other stays open and idle."""

    began = clock()
    missing_since: float | None = None
    told = ""
    while clock() - began < timeout:
        row = worker_row(context, run_id)
        if row is None:
            missing_since = missing_since if missing_since is not None else clock()
            if clock() - missing_since >= GONE_AFTER_SECONDS:
                raise WorkerError("The worker is no longer open in this Project.")
        else:
            missing_since = None
            action, attention = _wait_action(row, told)
            if action == "read":
                reply = full_reply(context, row)
                close_if_once(context, run_id, row)
                return reply
            if action == "notify":
                print(f"The worker waits for an answer (answer it in its terminal or the CEO Room): {attention}",
                      file=sys.stderr)
                told = attention
        sleep(POLL_SECONDS)
    raise WorkerError(f"No answer within {int(timeout)} seconds; the worker keeps working (run wait again).")


def validate_background_launcher(runtime: str, environ: dict[str, str]) -> None:
    if not environ.get(f"MORU_WORKER_BIN_{runtime.upper()}", "").strip():
        require_moru_launcher(environ)


def open_worker(run_id: str, environ: dict[str, str] | None = None) -> dict:
    """Inspect a tracked background worker and report how to open its conversation in a terminal."""
    doc = bg_worker.status(run_id, environ=environ)
    if doc is None:
        raise WorkerError("That background worker was not found.")
    cid = doc.get("conversationId") or doc.get("sessionId")
    runtime = str(doc.get("runtime") or "")
    env = os.environ if environ is None else environ
    resume_cmd = bg_worker.resume_command(runtime, cid, moru_launcher(env))
    expected = {
        "runId": run_id,
        "runtime": runtime,
        "conversationId": cid,
        "folder": doc.get("folder"),
        "state": doc.get("state"),
        "resumeCommand": resume_cmd,
        "openedInApp": False,
        "note": (
            "moru-ade task run does not yet support --resume <conversation-id>; "
            "run resumeCommand in a terminal in folder to continue this conversation visibly."
            if resume_cmd else "No conversationId recorded yet; wait for the worker to initialize."
        ),
    }
    return _exact_policy_reply(
        "lab-worker-open-report",
        {
            "run_id": run_id,
            "runtime": runtime,
            "conversation_id": cid,
            "folder": doc.get("folder"),
            "state": doc.get("state"),
            "resume_command": resume_cmd,
        },
        expected,
    )


def main(argv: list[str] | None = None, environ: dict[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="moru-hook worker", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="action", required=True)
    begin = sub.add_parser("start", help="start a tracked background worker (--visible opens a terminal instead)")
    begin.add_argument("--runtime", required=True, choices=RUNTIMES)
    begin.add_argument("--prompt-file", required=True, help="a file, or - for stdin")
    begin.add_argument("--folder", help="a folder inside the Project for the worker to work in (default with --visible: "
                                        "the caller's checkout)")
    begin.add_argument("--model", help="the worker's model, e.g. claude-fable-5-2, gpt-6.2-astra, gemini-4-neon-high")
    begin.add_argument("--visible", action="store_true", help="open a visible agent terminal in the Moru Task instead of running in the background")
    begin.add_argument("--fresh", action="store_true", help="with --visible: open a new worker terminal instead of reusing an idle one")
    begin.add_argument("--once", action="store_true",
                       help="a one-off worker (a check, an analysis): always new, never reused, closed once wait returns "
                            "its answer")
    follow = sub.add_parser("wait", help="print the worker's answer once it ends a turn")
    follow.add_argument("--run", required=True)
    follow.add_argument("--timeout", type=float, default=3600.0)
    more = sub.add_parser("send", help="give the same worker a follow-up (resumes its conversation)")
    more.add_argument("--run", required=True)
    more.add_argument("--prompt-file", required=True, help="a file, or - for stdin")
    look = sub.add_parser("status", help="print the worker's status row")
    look.add_argument("--run", required=True)
    vis = sub.add_parser("open", help="show how to open a background worker's conversation in a terminal")
    vis.add_argument("--run", required=True)
    args = parser.parse_args(argv)
    env = dict(os.environ if environ is None else environ)
    try:
        if args.action == "start":
            prompt = sys.stdin.read() if args.prompt_file == "-" else Path(args.prompt_file).read_text(encoding="utf-8")
            # Every runtime runs in the background; only an explicit --visible opens a terminal in the Task.
            if args.visible or args.runtime not in BACKGROUND_RUNTIMES:
                context = _context(env)
                folder = args.folder or caller_folder()
                run_id, reused = start_or_reuse(context, args.runtime, prompt, folder, args.model, args.fresh,
                                                args.once)
                print(json.dumps({"runId": run_id, "runtime": args.runtime, "reused": reused, "once": args.once,
                                  "mode": "visible"}))
            else:
                validate_background_launcher(args.runtime, env)
                run_id = bg_worker.start(args.runtime, prompt, folder=args.folder, model=args.model, once=args.once,
                                         environ=env)
                print(json.dumps({"runId": run_id, "runtime": args.runtime, "reused": False, "once": args.once,
                                  "mode": "background"}))
        elif args.action == "send":
            prompt = sys.stdin.read() if args.prompt_file == "-" else Path(args.prompt_file).read_text(encoding="utf-8")
            if bg_worker.is_bg_run(args.run, env):
                validate_background_launcher(str((bg_worker.status(args.run, environ=env) or {}).get("runtime") or ""), env)
                run_id = bg_worker.send(args.run, prompt, environ=env)
                print(json.dumps({"runId": run_id, "sent": True, "mode": "background"}))
            else:
                context = _context(env)
                run_id = send(context, args.run, prompt)
                with _Registry(_registry_path(context)) as registry:
                    if run_id in registry.labs:
                        lab = registry.labs[run_id]
                        registry.note(run_id, lab["runtime"], lab.get("model"), lab.get("folder"), prompt)
                print(json.dumps({"runId": run_id, "sent": True, "mode": "visible"}))
        elif args.action == "wait":
            if bg_worker.is_bg_run(args.run, env):
                print(bg_worker.wait(args.run, args.timeout, environ=env))
            else:
                context = _context(env)
                print(wait(context, args.run, args.timeout))
        elif args.action == "open":
            print(json.dumps(open_worker(args.run, environ=env), ensure_ascii=False))
        else:
            if bg_worker.is_bg_run(args.run, env):
                print(json.dumps(bg_worker.status(args.run, environ=env), ensure_ascii=False))
            else:
                context = _context(env)
                print(json.dumps(worker_row(context, args.run), ensure_ascii=False))
    except (WorkerError, ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"moru-hook worker: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
