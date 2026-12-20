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
        return (identity.get("runtime", ""),)
    # Only the orchestrator's status can link a worker to a parent. An inbox,
    # ticket, environment-supplied parent ID or request brief cannot do so.
    run = os.environ.get("MORU_HQ_ATTEMPT_RUN_ID", "")
    if not _HQ_RUN.fullmatch(run):
        return ()
    path = root / ".moru" / "hq" / "runs" / run / "status.json"
    status = json.loads(path.read_text(encoding="utf-8"))
    if (status.get("runId") == run and status.get("origin") == "lead_sub"
            and status.get("sessionId") == identity.get("session_id")
            and status.get("runtime") == identity.get("runtime")
            and status.get("parentSessionId") == source_id
            and Path(status["workDir"]).resolve() == project.resolve()
            and Path(status["targetRepo"]).resolve() == root.resolve()):
        return ("claude", "codex")
    return ()


def _transcript(runtime: str, session_id: str) -> Path | None:
    if runtime == "claude":
        base = Path.home() / ".claude" / "projects"
        pattern = f"*/{session_id}.jsonl"
    elif runtime == "codex":
        base = Path.home() / ".codex" / "sessions"
        pattern = f"*/*/*/rollout-*-{session_id}.jsonl"
    else:
        return None
    paths = [path for path in base.glob(pattern) if path.resolve() == path and path.is_file()]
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


def _record_matches(path: Path, runtime: str, claim: dict, common: str) -> bool:
    from agent_checkout_judgment import _read_git

    with path.open(encoding="utf-8") as rows:
        cwd = ""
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
            else:
                cwd = row.get("cwd", "")
                message_id, quote = _claude_text(row, claim["session_id"])
            matches_reference = (message_id == claim["message_id"] if "message_id" in claim
                                 else row.get("timestamp") == claim["timestamp"])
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
