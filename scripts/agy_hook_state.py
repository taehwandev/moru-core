"""Per-conversation state for the Antigravity hook adapter: identity, delivery markers and round counters.

State lives under MARKER_DIR, or in the judge service when one is configured, so the session being checked
cannot read or edit what it is checked against.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent


def workspace(payload: dict) -> str:
    paths = payload.get("workspacePaths")
    if isinstance(paths, list) and paths:
        return str(paths[0])
    return os.getcwd()


def session_id(payload: dict) -> str:
    return str(payload.get("conversationId") or "")


MARKER_DIR = Path.home() / ".moru" / "agy-hook"
MARKER_MAX_AGE_SECONDS = 7 * 24 * 3600
MAX_SEEN_DIGESTS = 16
_CANDIDATE_SCORE_RE = re.compile(r"^(-\s+.+?)\s+\(\d+\)\s*$")


def canonical_project_entry(entry: str) -> str:
    """Normalize prompt-dependent candidate scores in ``agent-entry.py`` output for stable dedupe.

    When ``status: ambiguous``, candidate confidence scores (and score-induced ordering)
    vary with every user prompt even when the exact same workspace candidates are listed.
    Normalizing only the dedupe key keeps the first delivery intact while preventing
    per-turn re-injection of identical candidate sets.
    """

    lines = entry.splitlines()
    ambiguous = any(line.strip() == "status: ambiguous" for line in lines[:4])
    out: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        out.append(line)
        if line.strip() == "candidates:":
            index += 1
            cand_lines: list[str] = []
            while index < len(lines) and lines[index].startswith("- "):
                match = _CANDIDATE_SCORE_RE.match(lines[index])
                cand_lines.append(match.group(1) if match else lines[index])
                index += 1
            if ambiguous:
                cand_lines.sort()
            out.extend(cand_lines)
            continue
        index += 1
    return "\n".join(out)


def _marker_path(conversation: str, kind: str) -> Path | None:
    safe = "".join(ch for ch in conversation if ch.isalnum() or ch in "-_")
    return MARKER_DIR / f"{safe}.{kind}.digest" if safe else None


def _marker_target(conversation: str, text: str, kind: str) -> tuple[Path | None, str]:
    marker = _marker_path(conversation, kind)
    if marker is None:
        return None, ""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return marker, digest


def _read_digests(marker: Path) -> list[str]:
    try:
        return [line.strip() for line in marker.read_text(encoding="utf-8").splitlines() if line.strip()]
    except OSError:
        return []


def has_any_delivered(conversation: str, kind: str = "route") -> bool:
    """Whether this conversation has already recorded at least one digest under ``kind``."""

    marker = _marker_path(conversation, kind)
    return bool(marker is not None and _read_digests(marker))


def has_delivered(conversation: str, text: str, kind: str = "route") -> bool:
    """Whether this conversation already recorded ``text`` under ``kind`` without mutating state."""

    marker, digest = _marker_target(conversation, text, kind)
    if marker is None:
        return False
    return digest in _read_digests(marker)


def already_delivered(conversation: str, text: str, kind: str = "route") -> bool:
    """Whether this conversation already holds ``text`` under ``kind``; record it if not.

    Retains up to MAX_SEEN_DIGESTS recent digests per (conversation, kind) so alternating
    payloads (e.g. normal vs answer_first turns, or switching projects) do not evict and
    re-inject previously cached context.
    """

    marker, digest = _marker_target(conversation, text, kind)
    if marker is None:
        return False
    seen = _read_digests(marker)
    if digest in seen:
        return True
    try:
        MARKER_DIR.mkdir(parents=True, exist_ok=True)
        updated = [*seen, digest][-MAX_SEEN_DIGESTS:]
        marker.write_text("\n".join(updated), encoding="utf-8")
        cutoff = time.time() - MARKER_MAX_AGE_SECONDS
        for old in MARKER_DIR.glob("*.digest"):
            if old.stat().st_mtime < cutoff:
                old.unlink()
    except OSError:
        pass
    return False


def _process_mark(payload: dict) -> Path | None:
    """This AGY process's mark for the payload's conversation; agent_runtime_identity reads it."""

    sid = session_id(payload)
    # A real hook names the conversation's own transcript; a hand-made payload does not.
    if (not sid or not all(ch.isalnum() or ch in "-_" for ch in sid)
            or sid not in Path(str(payload.get("transcriptPath") or "")).parts):
        return None
    import agent_run_owner

    runtime, process_id = agent_run_owner.runtime_ancestor()
    safe = "".join(ch for ch in process_id if ch.isalnum() or ch in "-_")
    return MARKER_DIR / "process" / safe / sid if runtime == "antigravity" and safe else None


def record_process_session(payload: dict) -> None:
    """Mark this conversation as running in this AGY process, so its shells resolve the same ID."""

    try:
        mark = _process_mark(payload)
        if mark is None:
            return
        if not mark.exists():
            # A subagent works for its parent conversation and must not rename the parent's shells.
            brain = Path.home() / ".gemini" / "antigravity-cli" / "brain"
            if next(brain.glob(f"*/.system_generated/subagents/{mark.name}.json"), None):
                return
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.touch()
        cutoff = time.time() - MARKER_MAX_AGE_SECONDS
        for old in mark.parent.parent.glob("*/*"):
            if old.stat().st_mtime < cutoff:
                old.unlink()
                if not any(old.parent.iterdir()):
                    old.parent.rmdir()
    except Exception:  # noqa: BLE001 - identity hints are best-effort
        return


def release_process_session(payload: dict) -> None:
    """The conversation's turn ended, so it no longer competes for this process's shells."""

    try:
        mark = _process_mark(payload)
        if mark is not None:
            mark.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 - an unreleased mark only expires later
        return


def _verifier():
    sys.path.insert(0, str(SCRIPTS / "page_verify"))
    import verify

    return verify


STATE_TTL_SECONDS = 3600


def load_state(path: Path, kind: str) -> dict:
    """Hook state. With a judge service it lives there, out of reach of the session being checked.

    State untouched for STATE_TTL_SECONDS is dropped, so repeating an identical request much later
    starts clean instead of inheriting the earlier request's rounds.
    """

    state = _load_state(path, kind)
    if time.time() - float(state.get("at", 0) or 0) > STATE_TTL_SECONDS:
        return {}
    return state


def _load_state(path: Path, kind: str) -> dict:
    if os.environ.get("MORU_VERIFY_JUDGE_URL"):
        try:
            value = _verifier().remote_call("/state", {"op": "get", "key": f"{path.stem.split('.')[0]}.{kind}"}).get("value")
            return value if isinstance(value, dict) else {}
        except Exception:  # noqa: BLE001 - an unreachable service means no state, not a trapped stop
            return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(path: Path, kind: str, state: dict | None) -> None:
    """Persist ``state`` stamped with the time; None forgets it."""

    if state is not None:
        state = {**state, "at": time.time()}

    if os.environ.get("MORU_VERIFY_JUDGE_URL"):
        try:
            _verifier().remote_call("/state", {"op": "put", "key": f"{path.stem.split('.')[0]}.{kind}", "value": state})
        except Exception:  # noqa: BLE001
            pass
        return
    try:
        if state is None:
            path.unlink(missing_ok=True)
        else:
            MARKER_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(state), encoding="utf-8")
    except OSError:
        pass


def verification_state_path(conversation: str) -> Path | None:
    safe = "".join(ch for ch in conversation if ch.isalnum() or ch in "-_")
    return MARKER_DIR / f"{safe}.verify.json" if safe else None


def continuations_for(payload: dict) -> tuple[Path | None, dict]:
    """How many times a stop hook already continued this conversation for the current user input.

    Claude tells its Stop hooks so through ``stop_hook_active``; Antigravity's ``executionNum`` does
    not accumulate, which let the finish gate block again after every edit (ten blocks in one run).
    """

    safe = "".join(ch for ch in session_id(payload) if ch.isalnum() or ch in "-_")
    if not safe:
        return None, {}
    path = MARKER_DIR / f"{safe}.stop.json"
    digest = hashlib.sha256(str(payload.get("lastUserInput") or "").encode("utf-8")).hexdigest()
    state = load_state(path, "stop")
    if state.get("input") != digest:
        state = {"input": digest, "continuations": 0}
    return path, state


def count_continuation(path: Path | None, state: dict) -> None:
    if path is None:
        return
    state["continuations"] = int(state.get("continuations", 0)) + 1
    save_state(path, "stop", state)


_MAX_TRANSCRIPT_TAIL_BYTES = 4 * 1024 * 1024
_BG_TASK_RUNNING_RE = re.compile(r"(?:^|\n)Tool is running as a background task with task id:\s*(\S+)")
_BG_TASK_DONE_RE = re.compile(r'Task id "([^"]+)" (?:finished|was cancel(?:l)?ed) with result:')
_BG_TASK_KILLED_RE = re.compile(r'(?:^|\n)Task "([^"]+)" cancel(?:l)?ed\.')
_SYS_TASK_SENDER_RE = re.compile(r"\[Message\]\s+timestamp=\S+\s+sender=(\S*?/task-\S+)")
_SERVER_RESTART_NOTICE = "[Notice] All your subagents and background tasks have been stopped"


def _call_is_daemon(call: dict) -> bool:
    if str(call.get("name") or "") != "run_command":
        return False
    args = call.get("args")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = {}
    if not isinstance(args, dict):
        return False
    flag = args.get("IsDaemon")
    return flag is True or str(flag or "").strip().lower() == "true"


def _read_latest_transcript_steps(transcript: Path) -> list[dict]:
    size = transcript.stat().st_size
    if size <= 0:
        return []
    start = max(0, size - _MAX_TRANSCRIPT_TAIL_BYTES)
    with transcript.open("rb") as handle:
        handle.seek(start)
        text = handle.read().decode("utf-8", errors="replace")
    if start > 0:
        newline = text.find("\n")
        text = text[newline + 1 :] if newline >= 0 else ""
    order: list[int] = []
    latest: dict[int, dict] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            step = json.loads(line)
        except ValueError:
            continue
        idx = step.get("step_index") if isinstance(step, dict) else None
        if isinstance(idx, int) and not isinstance(idx, bool):
            if idx not in latest:
                order.append(idx)
            latest[idx] = step
    return [latest[idx] for idx in order]


def has_inflight_background_task(payload: dict) -> bool:
    """Whether AGY is yielding the turn only to wait on a non-daemon background task."""

    raw_path = str(payload.get("transcriptPath") or "").strip()
    if not raw_path:
        return False
    transcript = Path(raw_path)
    if not transcript.is_file():
        return False
    try:
        steps = _read_latest_transcript_steps(transcript)
    except OSError:
        return False
    events = _task_events(steps)
    if not any(kind == "result" and data is not None for kind, data in events):
        return False
    if len(events) <= 4096:
        try:
            from support.native_probe_transport import NativeProbe

            reply = NativeProbe.request("--completion-probe", "agy-inflight", {"events": events})
            if type(reply) is dict and set(reply) == {"running"}:
                running = reply["running"]
                if (type(running) is list and running and all(type(i) is int for i in running)
                        and _live_task(events, running[-1])):
                    return True
        except Exception:  # noqa: BLE001 - a declined probe must not change Stop handling
            pass
    return bool(_running_tasks(events))


def _live_task(events: list, task: int) -> bool:
    """One live result proves deferral. Replay only back to its planner, else fall back."""
    slot = None
    for kind, data in reversed(events):
        if slot is None:
            if kind == "reset" or (kind == "done" and data == task):
                return False
            if kind == "result" and data == task:
                slot = 0
        elif kind == "result":
            slot += 1
        elif kind == "plan":
            return slot >= len(data) or not data[slot]
    return slot is not None


def _task_events(steps: list[dict]) -> list:
    """Latest steps have unique indices. Intern identifiers locally and omit transcript text."""
    ids = {}
    events = []

    def settle(content: str) -> None:
        if _SERVER_RESTART_NOTICE in content:
            events.append(["reset", None])
            return
        for pattern in (_BG_TASK_DONE_RE, _SYS_TASK_SENDER_RE):
            for match in pattern.finditer(content):
                task = match.group(1).strip()
                if task in ids:
                    events.append(["done", ids[task]])

    for step in steps:
        step_type = str(step.get("type") or "")
        content = str(step.get("content") or "")
        if step_type == "PLANNER_RESPONSE":
            calls = [item for item in (step.get("tool_calls") or []) if isinstance(item, dict)]
            events.append(["plan", [_call_is_daemon(call) for call in calls]])
        elif step_type == "SYSTEM_MESSAGE":
            settle(content)
        elif step_type not in {"USER_INPUT", "CHECKPOINT", "CONVERSATION_HISTORY"}:
            if str(step.get("source") or "") in {"USER_EXPLICIT", "SYSTEM", "SYSTEM_SDK"}:
                continue
            if str(step.get("status") or "DONE") in {"RUNNING", "ACTIVE"}:
                match = _BG_TASK_RUNNING_RE.search(content)
                task = ids.setdefault(match.group(1).strip(), len(ids)) if match else None
                events.append(["result", task])
            else:
                events.append(["result", None])
                for match in _BG_TASK_KILLED_RE.finditer(content):
                    task = match.group(1).strip()
                    if task in ids:
                        events.append(["done", ids[task]])
                if "<SYSTEM_MESSAGE>" in content:
                    settle(content)
    return events


def _running_tasks(events: list) -> set[int]:
    """Python reference for replay and for unsupported native profiles."""
    pending = iter(())
    running = set()
    for kind, data in events:
        if kind == "plan":
            pending = iter(data)
        elif kind == "result":
            if not next(pending, False) and data is not None:
                running.add(data)
        elif kind == "done":
            running.discard(data)
        elif kind == "reset":
            running.clear()
    return running
