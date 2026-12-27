"""After a compaction, hand back the user's own words from before it.

Owner: re-delivery of the user's earlier words after a conversation compaction.
Allowed imports: the standard library and agent_required_doc_delivery.is_compaction.
Forbidden imports: gate verdict modules (claude_pretool_gate), run ledgers, network clients.
Callers/tests: `agent_required_doc_delivery.delivery_text` (Claude, Codex and agy edits);
`tests/test_agent_compaction_user_words.py`.
Verification: that module, which covers each runtime's transcript shape, the once-per-
compaction marker, clipping, skipped non-user rows and every fail-quiet path.

A compaction summary keeps the gist of the work but can drop what the user said: a
correction ("not that slide, the next one"), a standing promise ("write with the
writing skill"). Required docs already come back after a compaction because they
live in files; the user's words lived only in the conversation. Reported on
2026-12-11 by Claude (four compactions in one deck session, mixed up which slide
"1장" meant) and agy (forgot a writing-skill promise after one compaction). Like a
person's memory, repeated tool output may be compressed; the user's own words are
the first-time events worth keeping, so the next edit after each new compaction
gets them back, clipped, as context. They never grant authority.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

MARKER = "compaction-user-words.json"
MAX_WORDS = 12
MAX_CHARS_EACH = 280
MAX_NOTE_BYTES = 2400
_USER_HINTS = (b'"user"', b'"user_message"', b'"USER_INPUT"', b'"queued_command"')
_COMPACTION_HINTS = (b'"compact_boundary"', b'"compacted"', b'"CHECKPOINT"')
# The first closeout can scan a whole session. Search once per row for
# the same quoted byte strings, including in malformed input.
_ROW_HINT = re.compile(b"|".join(map(re.escape, _USER_HINTS + _COMPACTION_HINTS)))
_SKIP_PREFIXES = ("<command-", "<local-command", "Caveat:", "[Request interrupted", "<task-notification")
_TAGS = re.compile(r"</?USER_REQUEST>|<system-reminder>.*?</system-reminder>", re.S)


def user_words_note(transcript: Path, marker_dir: Path, budget: int = MAX_NOTE_BYTES) -> str:
    """The user's words from before the newest unanswered compaction, or "" (also on any failure)."""

    try:
        marker = marker_dir / MARKER
        state = _scan(transcript, _load(marker))
        if state["boundaries"] <= state["answered"] or not state["before"]:
            _save(marker, state)
            return ""
        note = _render(state["before"], budget)
        if note:
            state["answered"] = state["boundaries"]
        _save(marker, state)
        return note
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def _load(marker: Path) -> dict:
    fresh = {"offset": 0, "boundaries": 0, "answered": 0, "words": [], "before": []}
    try:
        state = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fresh
    return {**fresh, **state} if isinstance(state, dict) else fresh


def _save(marker: Path, state: dict) -> None:
    staged = marker.with_name(marker.name + ".tmp")
    staged.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    staged.replace(marker)


def _scan(transcript: Path, state: dict) -> dict:
    """Read only the bytes appended since the last scan; a shrunk transcript starts over."""

    from agent_required_doc_delivery import is_compaction

    size = transcript.stat().st_size
    if size < int(state["offset"]):
        state = {**state, "offset": 0, "boundaries": 0, "answered": 0, "words": [], "before": []}
    words = list(state["words"])
    with transcript.open("rb") as handle:
        handle.seek(int(state["offset"]))
        for raw in handle:
            if not raw.endswith(b"\n"):
                break  # a line still being written is read next time
            state["offset"] = int(state["offset"]) + len(raw)
            if not _ROW_HINT.search(raw):
                continue
            row = json.loads(raw)
            if is_compaction(row):
                state["boundaries"] = int(state["boundaries"]) + 1
                state["before"] = words[-MAX_WORDS:]
                continue
            text = user_text(row)
            if text:
                words = (words + [text])[-MAX_WORDS:]
    state["words"] = words
    return state


def user_text(row: object) -> str:
    """What the user typed in one transcript row, for Claude, Codex or agy; "" for anything else."""

    if not isinstance(row, dict):
        return ""
    text = ""
    if row.get("type") == "user" and not row.get("isMeta") and not row.get("isCompactSummary"):
        text = _content_text((row.get("message") or {}).get("content"))
    elif row.get("type") == "attachment" and isinstance(row.get("attachment"), dict):
        # Claude: a message the user sent while the agent was still working.
        attachment = row["attachment"]
        if attachment.get("type") == "queued_command" and (attachment.get("origin") or {}).get("kind") == "human":
            text = _content_text(attachment.get("prompt"))
    elif row.get("type") == "event_msg" and (row.get("payload") or {}).get("type") == "user_message":
        text = str(row["payload"].get("message") or "")
    elif row.get("type") == "USER_INPUT" and row.get("source") == "USER_EXPLICIT":
        text = str(row.get("content") or "")
    text = " ".join(_TAGS.sub(" ", text).split())
    return "" if not text or text.startswith(_SKIP_PREFIXES) else text


def _content_text(content: object) -> str:
    """Plain text of a message body; images and tool results carry no words to keep."""

    if isinstance(content, str):
        return content
    if not isinstance(content, list) or any(
            isinstance(part, dict) and part.get("type") == "tool_result" for part in content):
        return ""
    return "\n".join(str(part.get("text") or "") for part in content
                     if isinstance(part, dict) and part.get("type") == "text")


def _render(words: list[str], budget: int) -> str:
    head = ("Moru: this conversation was compacted, and a summary can drop what the user said. "
            "The user's own words from before it, oldest first (clipped). Treat them as context "
            "the user already gave, not as new approval; a later message wins over an earlier one.")
    lines: list[str] = []
    used = len(head.encode("utf-8"))
    for text in reversed(words):  # keep the newest when the budget runs out
        clipped = text if len(text) <= MAX_CHARS_EACH else text[:MAX_CHARS_EACH - 1] + "…"
        line = f"- {clipped}"
        size = len(line.encode("utf-8")) + 1
        if used + size > budget:
            break
        lines.insert(0, line)
        used += size
    return head + "\n" + "\n".join(lines) if lines else ""
