"""Read native owner messages for destructive checkout admission.

Owner: owner-message provenance; allowed imports: stdlib and checkout Git reads;
forbidden imports: mutation, ticket/inbox text, provider calls.
Callers/tests: agent-hook start, agent_checkout_judgment, checkout removal tests.
Verification: exercise the gate with isolated runtime JSONL and HQ status fixtures.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

_SESSION = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_HQ_RUN = re.compile(r"hqrun-[0-9a-fA-F-]{36}")
_COMMON_DIR = ("rev-parse", "--path-format=absolute", "--git-common-dir")
_RUNTIMES = ("claude", "codex", "antigravity", "grok")
_AGY_REQUEST = re.compile(r"\A<USER_REQUEST>\n(.*?)\n</USER_REQUEST>(?=\n|\Z)", re.S)


def _runtime_name(value) -> str:
    return "antigravity" if value == "agy" else str(value or "")


def parse_owner_message(value: str) -> dict:
    """Parse a claim. Only the retirement gate can verify its provenance."""
    try:
        claim = json.loads(value)
        if (isinstance(claim, dict)
                and set(claim) in ({"session_id", "message_id", "quote"},
                                   {"session_id", "timestamp", "quote"})
                and all(isinstance(item, str) and item for item in claim.values())
                and _SESSION.fullmatch(claim["session_id"])):
            return claim
    except ValueError:
        pass
    raise ValueError("Owner message evidence requires a session_id, a message_id or timestamp, and an exact quote.")


def _source_runtimes(root: Path, project: Path, identity: dict, source_id: str) -> tuple[str, ...]:
    if source_id == identity.get("session_id"):
        return (_runtime_name(identity.get("runtime")),)
    # Only the orchestrator's status can link a worker to a parent. An inbox,
    # ticket, environment-supplied parent ID or request brief cannot do so.
    run = os.environ.get("MORU_HQ_ATTEMPT_RUN_ID", "")
    if not _HQ_RUN.fullmatch(run):
        return ()
    path = root / ".moru" / "hq" / "runs" / run / "status.json"
    status = json.loads(path.read_text(encoding="utf-8"))
    if (status.get("runId") == run and status.get("origin") == "lead_sub"
            and status.get("sessionId") == identity.get("session_id")
            and _runtime_name(status.get("runtime")) == _runtime_name(identity.get("runtime"))
            and status.get("parentSessionId") == source_id
            and Path(status["workDir"]).resolve() == project.resolve()
            and Path(status["targetRepo"]).resolve() == root.resolve()):
        return _RUNTIMES
    return ()


def _native_file(path: Path) -> bool:
    """A runtime's own record is a regular file reached without any symlink."""
    return path.resolve() == path and path.is_file()


def _transcript(runtime: str, session_id: str) -> Path | None:
    if runtime == "claude":
        base = Path.home() / ".claude" / "projects"
        pattern = f"*/{session_id}.jsonl"
    elif runtime == "codex":
        base = Path.home() / ".codex" / "sessions"
        pattern = f"*/*/*/rollout-*-{session_id}.jsonl"
    elif runtime == "antigravity":
        base = Path.home() / ".gemini" / "antigravity-cli" / "brain"
        pattern = f"{session_id}/.system_generated/logs/transcript.jsonl"
    elif runtime == "grok":
        base = Path.home() / ".grok" / "sessions"
        pattern = f"*/{session_id}/updates.jsonl"
    else:
        return None
    paths = [path for path in base.glob(pattern) if _native_file(path)]
    return paths[0] if len(paths) == 1 else None


def _claude_text(row: dict, session_id: str) -> tuple[str, str]:
    if (row.get("type") != "user" or row.get("sessionId") != session_id
            or row.get("isSidechain") or row.get("isMeta") or row.get("isCompactSummary")
            or row.get("promptSource") != "typed" or row.get("turnOrigin") != "human"
            or row.get("origin") != {"kind": "human"}):
        return "", ""
    content = row["message"]["content"]
    if isinstance(content, list) and len(content) == 1 and content[0].get("type") == "text":
        content = content[0].get("text")
    return row.get("uuid", ""), content if isinstance(content, str) else ""


def _codex_text(row: dict) -> tuple[str, str]:
    if row.get("type") != "event_msg":
        return "", ""
    payload = row["payload"]
    if payload.get("type") == "user_message":
        if any(payload.get(key) for key in ("images", "local_images", "text_elements")):
            return "", ""
        return "", payload.get("message", "")
    item = payload.get("item", {})
    if payload.get("type") == "item_completed" and item.get("type") == "UserMessage":
        content = item["content"]
        if len(content) == 1 and content[0].get("type") == "text" and not content[0].get("text_elements"):
            return item["id"], content[0]["text"]
    return "", ""


def _agy_typed(session_id: str) -> dict[str, str]:
    """Prompts a person entered in AGY's TUI, mapped to the workspace of each.

    The transcript names no directory, and print-mode or subagent input never
    reaches this history, so it is both the provenance and the project binding.
    """
    path = Path.home() / ".gemini" / "antigravity-cli" / "history.jsonl"
    typed: dict[str, str] = {}
    if not _native_file(path):
        return typed
    with path.open(encoding="utf-8") as rows:
        for line in rows:
            if not line.endswith("\n"):
                break
            row = json.loads(line)
            if row.get("conversationId") == session_id and not row.get("type"):
                typed[row["display"]] = row.get("workspace", "")
    return typed


def _agy_text(row: dict) -> tuple[str, str]:
    if row.get("type") != "USER_INPUT" or row.get("source") != "USER_EXPLICIT":
        return "", ""
    request = _AGY_REQUEST.match(row.get("content", ""))
    return (str(row.get("step_index", "")), request[1]) if request else ("", "")


def _grok_cwd(path: Path, session_id: str) -> str:
    """The workspace of an interactive Grok session; headless and subagent ones have none."""
    summary = path.with_name("summary.json")
    if not _native_file(summary):
        return ""
    data = json.loads(summary.read_text(encoding="utf-8"))
    if data.get("session_kind") or data["info"].get("id") != session_id:
        return ""
    return data["info"].get("cwd", "")


def _grok_text(row: dict, session_id: str) -> tuple[str, str]:
    params = row.get("params", {})
    update = params.get("update", {})
    content = update.get("content", {})
    # Extra metadata marks synthetic (hidden) prompts and attached images.
    if (row.get("method") != "session/update" or params.get("sessionId") != session_id
            or update.get("sessionUpdate") != "user_message_chunk" or content.get("type") != "text"
            or "promptIndex" not in update.get("_meta", {})
            or set(update["_meta"]) - {"modelId", "promptIndex"}):
        return "", ""
    return params.get("_meta", {}).get("eventId", ""), content.get("text", "")


def _record_matches(path: Path, runtime: str, claim: dict, common: str) -> bool:
    from agent_checkout_judgment import _read_git

    # A Moru launcher brief is another agent's message, never the owner's.
    if runtime in ("antigravity", "grok") and claim["quote"].startswith("[Moru "):
        return False
    typed = _agy_typed(claim["session_id"]) if runtime == "antigravity" else {}
    with path.open(encoding="utf-8") as rows:
        cwd = _grok_cwd(path, claim["session_id"]) if runtime == "grok" else ""
        if runtime == "codex":
            metadata = json.loads(next(rows, "{}"))
            session = metadata.get("payload", {})
            if (metadata.get("type") != "session_meta" or session.get("id") != claim["session_id"]
                    or session.get("source") != "cli" or session.get("parent_thread_id")):
                return False
            cwd = session.get("cwd", "")
        for line in rows:
            if not line.endswith("\n"):
                break  # The runtime may still be appending this line.
            row = json.loads(line)
            if runtime == "codex":
                if row.get("type") == "turn_context":
                    cwd = row["payload"].get("cwd", "")
                message_id, quote = _codex_text(row)
            elif runtime == "antigravity":
                message_id, quote = _agy_text(row)
                cwd = typed.get(quote, "")
            elif runtime == "grok":
                message_id, quote = _grok_text(row, claim["session_id"])
            else:
                cwd = row.get("cwd", "")
                message_id, quote = _claude_text(row, claim["session_id"])
            matches_reference = (message_id == claim["message_id"] if "message_id" in claim
                                 else str(row.get("created_at" if runtime == "antigravity" else "timestamp"))
                                 == claim["timestamp"])
            if (quote == claim["quote"] and matches_reference
                    and cwd and Path(cwd).is_absolute()
                    and _read_git(Path(cwd), *_COMMON_DIR) == common):
                return True
    return False


def owner_message_matches(root, project, identity, claim, targets, direct_lines) -> bool:
    """Require exact native text, provenance and target in unquoted prose."""
    from agent_checkout_judgment import _read_git

    try:
        if not claim:
            return False
        claim = parse_owner_message(json.dumps(claim))
        quote = claim["quote"]
        if re.search(r"(?im)^\s*(?:<|\[Pasted\b|(?:Assistant|Tool output|Ticket):)", quote):
            return False
        lines = direct_lines(quote)
        # Keep every punctuation character in an unwrapped name. Only paired
        # prose delimiters and inline code mark a separate name.
        tokens = {word for line in lines for word in line.split()}
        names = tokens | {word[1:-1] for word in tokens if (word[0], word[-1]) in {
            ("(", ")"), ('"', '"'), ("'", "'"),
        }}
        names.update(name for line in lines for name in re.findall(r"`([^`\s]+)`", line))
        if not any(target and target in names for target in targets):
            return False
        common = _read_git(root, *_COMMON_DIR)
        return bool(common and any(
            _record_matches(path, runtime, claim, common)
            for runtime in _source_runtimes(root, project, identity, claim["session_id"])
            if (path := _transcript(runtime, claim["session_id"])) is not None
        ))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False
