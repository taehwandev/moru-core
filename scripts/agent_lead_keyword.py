#!/usr/bin/env python3
"""Keyword contract and once-per-session project-lead guidance injection.

A running HQ leader gets the same guidance for a direct prompt without the keyword.

Owner: parsing/formatting `[moru:lead <serviceId>] <leadreq id>` prompts and
delivering condensed `common/skills/project-lead/SKILL.md` guidance once per
runtime session (deduped by SHA-256 digest).
Allowed imports: stdlib, support.global_state, moru_project_leader, agent_inprocess.prompt_receipt.
Forbidden imports: workflow route builders, gate policy, lifecycle writers.
Callers/tests: workflow.py, agy_hook_adapter.py, grok_hook_adapter.py,
agent_mailbox_hook.py; tests/test_agent_lead_keyword.py.
Verification: python3 -m pytest tests/test_agent_lead_keyword.py.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Sequence

from agent_inprocess import prompt_receipt
from moru_project_leader import leader_project
from support.global_state import global_state_dir, project_state_dir_target, user_store_write_error

MORU_ROOT = Path(__file__).resolve().parents[1]
SKILL_PATH = MORU_ROOT / "common" / "skills" / "project-lead" / "SKILL.md"
MAX_REMEMBERED_SESSIONS = 32
SCHEMA_VERSION = 1

_KEYWORD_RE = re.compile(
    r"\[moru:lead\s+([^\s\]]+)\]\s+(leadreq-[^\s,;\]\)]+)(?:\s+\+(\d+))?"
)


@dataclass(frozen=True)
class LeadKeyword:
    service_id: str
    leadreq_id: str
    extra_count: int = 0


def format_keyword(service_id: str, leadreq_ids: Sequence[str] | str) -> str:
    """Format one-line HQ leader prompt keyword: `[moru:lead <serviceId>] <id>[ +N]`."""

    svc = str(service_id or "").strip()
    if not svc or any(ch.isspace() or ch in "[]" for ch in svc):
        raise ValueError("service_id must be a single non-empty token without brackets")
    raw_ids = [leadreq_ids] if isinstance(leadreq_ids, str) else list(leadreq_ids)
    ids = [str(item).strip() for item in raw_ids if str(item or "").strip()]
    if not ids:
        raise ValueError("at least one leadreq id is required")
    head = ids[0]
    extra = len(ids) - 1
    return f"[moru:lead {svc}] {head}" if extra == 0 else f"[moru:lead {svc}] {head} +{extra}"


def parse_keyword(prompt: str) -> LeadKeyword | None:
    """Extract the `[moru:lead <serviceId>] <leadreq id>` keyword from prompt text."""

    if not isinstance(prompt, str) or "[moru:lead" not in prompt:
        return None
    match = _KEYWORD_RE.search(prompt)
    if not match:
        return None
    return LeadKeyword(
        service_id=match.group(1),
        leadreq_id=match.group(2),
        extra_count=int(match.group(3) or 0),
    )


def hook_prompt(payload_text: str) -> str:
    """Read the user prompt string out of a JSON hook stdin payload."""

    try:
        payload = json.loads(payload_text)
    except (ValueError, TypeError):
        return ""
    if not isinstance(payload, dict):
        return ""
    for key in ("prompt", "userPrompt", "user_prompt", "lastUserInput"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def hook_cwd(payload_text: str) -> Path | None:
    """Read the working directory out of a JSON hook stdin payload, if valid."""

    try:
        payload = json.loads(payload_text)
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    raw = str(payload.get("cwd") or payload.get("workspaceRoot") or "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    return path if path.is_dir() else None


def inbox_command(project_root: Path, moru_root: Path | None = None) -> str:
    """Return the concrete `agent_sub_run.py inbox` command for a project."""

    root = moru_root or MORU_ROOT
    return f"python3 {root / 'scripts' / 'agent_sub_run.py'} --project {project_root} inbox"


def _resolve_safe(path: Path) -> Path:
    try:
        return path.expanduser().resolve()
    except (OSError, RuntimeError):
        return path


def read_group_brief(project_root: Path, service_id: str = "") -> str:
    """Read group member summary from `<repo>/.moru/hq/lead-context.json` or registry."""

    context_path = project_root / ".moru" / "hq" / "lead-context.json"
    try:
        if context_path.is_file():
            data = json.loads(context_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                brief = str(data.get("groupBrief") or "").strip()
                if brief:
                    return brief
    except (OSError, ValueError):
        pass
    return _group_brief_from_registry(project_root, service_id)


def _group_brief_from_registry(project_root: Path, service_id: str = "") -> str:
    reg_override = os.environ.get("MORU_PROJECTS_REGISTRY", "").strip()
    reg_path = Path(reg_override).expanduser() if reg_override else (Path.home() / ".moru" / "projects.json")
    try:
        data = json.loads(reg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    groups = data.get("workspace_groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        return ""
    target = _resolve_safe(project_root)
    for group in groups:
        if not isinstance(group, dict) or group.get("disabled") is True:
            continue
        gid = str(group.get("id") or group.get("name") or "").strip()
        lead_role = str(group.get("lead_role") or "").strip()
        raw_members = [m for m in (group.get("members") or []) if isinstance(m, dict) and m.get("disabled") is not True]
        if not gid or not raw_members:
            continue
        base = next((m for m in raw_members if str(m.get("role") or "").strip() == lead_role), raw_members[0])
        base_root = str(base.get("root") or base.get("path") or "").strip()
        if not base_root or _resolve_safe(Path(base_root)) != target:
            continue
        parts: list[str] = []
        for idx, member in enumerate(raw_members):
            role = str(member.get("role") or member.get("name") or f"member_{idx + 1}").strip()
            mroot = str(member.get("root") or member.get("path") or "").strip()
            name = Path(mroot).name if mroot else role
            if member is base:
                parts.append(f"{role}={service_id or name}(베이스)")
            else:
                parts.append(f"{role}={name}")
        return f'그룹 "{gid}" 멤버: ' + ", ".join(parts)
    return ""


def _condense_skill(text: str, project_root: Path, moru_root: Path) -> str:
    body = text
    if body.startswith("---\n"):
        end = body.find("\n---\n", 4)
        if end != -1:
            body = body[end + 5:]
    if "\n## Verification\n" in body:
        body = body.split("\n## Verification\n", 1)[0]
    body = body.replace("<MORU_ROOT>", str(moru_root)).replace("<REPO>", str(project_root))
    return body.strip()


def render_guidance(
    project_root: Path,
    service_id: str,
    *,
    moru_root: Path | None = None,
    skill_path: Path | None = None,
) -> str:
    """Build the session-stable project-lead guidance text (hashed for dedupe)."""

    root = moru_root or MORU_ROOT
    source = skill_path or SKILL_PATH
    try:
        raw = source.read_text(encoding="utf-8")
    except OSError:
        raw = "# Project Lead Playbook\n\nDirect work through agent_sub_run.py inbox, start/hand/delegate, wait, land, inbox-done."
    body = _condense_skill(raw, project_root, root)
    header = f"[Moru project-lead guidance for `{service_id}` ({project_root})]"
    group_brief = read_group_brief(project_root, service_id)
    parts = [header]
    if group_brief:
        parts.append(group_brief)
    parts.append(body)
    from agent_context_budget import LEAD_BYTES, bounded_context

    return bounded_context("\n\n".join(parts), project_root / ".moru" / "hq" / "context", LEAD_BYTES)


def _state_path(root: Path) -> Path | None:
    state = project_state_dir_target(root)
    if state.is_dir():
        return state / "cache" / "project-lead.json"
    if not user_store_write_error():
        return global_state_dir() / "cache" / "project-lead.json"
    return None


def _read_deliveries(root: Path) -> list[dict[str, str]]:
    path = _state_path(root)
    if path is None:
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(payload, dict) or payload.get("schema_version") != SCHEMA_VERSION:
        return []
    deliveries = payload.get("deliveries")
    if not isinstance(deliveries, list):
        return []
    return [entry for entry in deliveries if isinstance(entry, dict)]


def already_delivered(root: Path, session_id: str, digest: str) -> bool:
    """Whether this session already received this exact project-lead guidance."""

    if not session_id or not digest:
        return False
    return any(
        entry.get("session_id") == session_id and entry.get("digest") == digest
        for entry in _read_deliveries(root)
    )


def record_delivery(root: Path, session_id: str, digest: str, *, direct_digest: str = "") -> None:
    """Remember the playbook and the direct instruction separately in one session slot."""

    path = _state_path(root)
    if path is None or not session_id or not digest:
        return
    deliveries = _read_deliveries(root)
    previous = next((item for item in deliveries if item.get("session_id") == session_id), {})
    entry = {"session_id": session_id, "digest": digest}
    if note := direct_digest or previous.get("direct_digest"):
        entry["direct_digest"] = note
    deliveries = [item for item in deliveries if item.get("session_id") != session_id]
    deliveries.append(entry)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "deliveries": deliveries[-MAX_REMEMBERED_SESSIONS:],
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        temporary.replace(path)
    except OSError:
        return


def _lead_service_id(project_root: Path) -> str:
    try:
        data = json.loads((project_root / ".moru" / "hq" / "lead-context.json").read_text(encoding="utf-8"))
        service_id = str(data.get("serviceId") or "").strip() if isinstance(data, dict) else ""
    except (OSError, ValueError):
        service_id = ""
    return service_id or project_root.name


def _direct_instruction_note(project_root: Path, moru_root: Path) -> str:
    cli = shlex.join(["python3", str(moru_root / "scripts" / "agent_sub_run.py"), "--project", str(project_root)])
    return (
        "Direct instruction to this leader. Answer questions directly. For authorized changes, delegate via Moru "
        "and do not ask again just to delegate. Do not open a writing run here. Reuse the related request and "
        "run (`followup --run <ID> --brief-file -`). To switch a stopped worker, use "
        "`followup --run <ID> --runtime <claude|codex|agy> --brief-file -` "
        "and give only the remaining subtask. The new worker rechecks the retained worktree and may complete "
        "explicitly approved local main integration. For new work use "
        f"`{cli} intake --request-file -` then `{cli} start --for <ID> --runtime <claude|codex|agy|grok> --brief-file -`. "
        "For a local-only start add `--no-madang-ticket`. Only for explicitly approved local Git writes add "
        "`--requested-effect git_write --approved-effect git_write`. Preserve target and delegation limits. "
        "Push, deployment, login changes and extra paid use require separate authorization."
    )


def _leader_prompt_guidance(
    project: Path, session_id: str, prompt: str, moru_root: Path, skill_path: Path | None,
) -> str:
    """HQ notifications can deliver the playbook, but cannot consume a user's first direct hint."""

    if not session_id or not prompt.strip():
        return ""
    leader = leader_project(os.environ, project)
    if leader is None or _resolve_safe(leader) != _resolve_safe(project):
        return ""
    previous = next((item for item in _read_deliveries(project) if item.get("session_id") == session_id), {})
    digest = previous.get("digest")
    notice = prompt.lstrip().startswith(("[moru:", "HQ: 요청 leadreq-"))
    note = "" if notice else _direct_instruction_note(project, moru_root)
    direct_digest = hashlib.sha256(note.encode()).hexdigest() if note else ""
    if digest and (notice or previous.get("direct_digest") == direct_digest):
        return ""
    guidance = ""
    if not digest:
        guidance = render_guidance(project, _lead_service_id(project), moru_root=moru_root, skill_path=skill_path)
        digest = hashlib.sha256(guidance.encode()).hexdigest()
    prompt_receipt(partial(record_delivery, direct_digest=direct_digest), project, session_id, digest)
    return "\n\n".join(part for part in (guidance, note) if part)


def deliver_lead_guidance(
    project_root: Path,
    session_id: str,
    prompt: str,
    *,
    moru_root: Path | None = None,
    skill_path: Path | None = None,
) -> str:
    """Return project-lead guidance once per session and guidance revision.

    Without the keyword only this project's running HQ leader gets it, once per session.
    """

    kw = parse_keyword(prompt)
    if kw is None:
        return _leader_prompt_guidance(project_root, session_id, str(prompt or ""), moru_root or MORU_ROOT, skill_path)
    guidance = render_guidance(project_root, kw.service_id, moru_root=moru_root, skill_path=skill_path)
    digest = hashlib.sha256(guidance.encode("utf-8")).hexdigest()
    if session_id and already_delivered(project_root, session_id, digest):
        return ""
    cmd = inbox_command(project_root, moru_root=moru_root)
    extra = f" (+{kw.extra_count} more)" if kw.extra_count > 0 else ""
    prompt_receipt(record_delivery, project_root, session_id, digest)
    return (f"{guidance}\n\nOpen request: {kw.leadreq_id}{extra} — read it with `{cmd} show --id {kw.leadreq_id}`; "
            f"`{cmd}` lists open requests one row each")
