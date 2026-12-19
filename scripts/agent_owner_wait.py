"""Owner waits: a lead request that cannot move until the owner decides or does something.

`inbox-wait` writes `<project>/.moru/hq/owner-waits/<waitId>.json`. Moru Control reads it, stops reminding the leader
about that request, lists it (numbered) in the CEO Room and hands the answer back once. A wait is over when
`<waitId>.resolved.json` exists (written by Moru Control on an answer, or here with `--cancel`).
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

KINDS = ("decision", "action")
MAX_QUESTION_CHARS = 300
MAX_WHY_CHARS = 200
MAX_OPTION_CHARS = 120
MAX_OPTIONS = 6


def _line(value: str, name: str, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if not text or len(text) > limit or "\x00" in text:
        raise ValueError(f"{name} must be one non-empty line of at most {limit} characters")
    return text


def _open_waits(project: Path, item_id: str) -> list[dict[str, Any]]:
    import agent_sub_run as sub

    folder = sub._hq(project) / "owner-waits"
    if not folder.is_dir() or folder.is_symlink():
        return []
    found = []
    for path in sorted(folder.glob("wait-*.json")):
        if path.name.endswith(".resolved.json") or (folder / f"{path.stem}.resolved.json").exists():
            continue
        record = sub._read(path) or {}
        if record.get("requestId") == item_id and record.get("id") == path.stem:
            found.append(record)
    return found


def wait(project: Path, item_id: str, question: str, *, options: list[str] | None = None, kind: str = "decision",
         why: str | None = None, issue: int | None = None) -> dict[str, Any]:
    """Record one question or owner action for `item_id`; the request may already be closed."""
    import agent_sub_run as sub

    item = sub._require_inbox_item(project, item_id)
    if kind not in KINDS:
        raise ValueError(f"--kind must be one of {', '.join(KINDS)}")
    if len(options or []) > MAX_OPTIONS:
        raise ValueError(f"at most {MAX_OPTIONS} options")
    if issue is not None and issue <= 0:
        raise ValueError("--issue must be a positive Madang issue number")
    record = {
        "schema": 1, "id": f"wait-{uuid.uuid4()}", "requestId": item_id, "title": str(item.get("title") or item_id),
        "kind": kind, "question": _line(question, "--question", MAX_QUESTION_CHARS),
        "options": [_line(option, "--option", MAX_OPTION_CHARS) for option in options or []],
        "createdAt": sub._now(),
    }
    if why:
        record["why"] = _line(why, "--why", MAX_WHY_CHARS)
    if issue is not None:
        record["issue"] = issue
    for existing in _open_waits(project, item_id):
        if existing.get("question") == record["question"]:
            return {"waitId": existing["id"], "requestId": item_id, "alreadyWaiting": True}
    sub._write_atomic(sub._hq(project) / "owner-waits" / f"{record['id']}.json", record, exclusive=True)
    return {"waitId": record["id"], "requestId": item_id, "kind": kind}


def cancel(project: Path, item_id: str) -> dict[str, Any]:
    """Withdraw every open wait of `item_id` (the owner's answer is no longer needed)."""
    import agent_sub_run as sub

    cancelled = []
    for record in _open_waits(project, item_id):
        resolved = sub._hq(project) / "owner-waits" / f"{record['id']}.resolved.json"
        sub._write_atomic(resolved, {"schema": 1, "id": record["id"], "cancelled": True, "at": sub._now()})
        cancelled.append(record["id"])
    return {"requestId": item_id, "cancelled": cancelled}


def add_parser(subparsers: Any) -> None:
    """The `inbox-wait` arguments of the lead helper."""
    waiting = subparsers.add_parser("inbox-wait", help="a request waits for the owner: list it in the CEO Room, stop "
                                                "reminders, and get the answer back once")
    waiting.add_argument("--id", required=True, help="the lead inbox request (open or already closed)")
    asked = waiting.add_mutually_exclusive_group(required=True)
    asked.add_argument("--question", help="one sentence the owner can answer")
    asked.add_argument("--cancel", action="store_true", help="withdraw this request's open waits")
    waiting.add_argument("--option", action="append", default=[], help="a choice, recommended first (repeatable)")
    waiting.add_argument("--kind", choices=("decision", "action"), default="decision",
                         help="action: something only the owner can do (a device, a restart)")
    waiting.add_argument("--why", help="one line: why this is needed")
    waiting.add_argument("--issue", type=int, help="the Madang ticket that already discusses it")
