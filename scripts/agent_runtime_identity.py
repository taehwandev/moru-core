"""Select the executing tool before reading its session ID.

Owner: runtime identity selection. Allowed imports: OS metadata, run owner and the
Grok and AGY hook adapters' process-session records (read only).
Forbidden imports: registry, lifecycle writers and tool adapters.
Callers/tests: session, preflight and Spill. Verification: test_nested_runtime_start,
test_grok_hook_adapter, test_agy_hook_adapter.
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Mapping

import agent_run_owner
from support.native_probe_transport import NativeProbe


STRICT_SESSION_ENV_VARS = (("claude", "CLAUDE_CODE_SESSION_ID"), ("codex", "CODEX_THREAD_ID"))
SESSION_ENV_VARS = (
    *STRICT_SESSION_ENV_VARS,
    ("antigravity", "ANTIGRAVITY_CONVERSATION_ID"),
    ("grok", "GROK_SESSION_ID"),
    ("muse", "MUSE_SESSION_ID"),
)
# Runtimes whose process can be named by PID plus birth time when no ID reaches a child shell.
PROCESS_IDENTITY_RUNTIMES = ("antigravity", "grok")
# The Grok hook adapter records which session a Grok process is running here, keyed by
# that process identity, so a Grok shell resolves the same ID its hooks receive.
GROK_PROCESS_SESSION_DIR = (".moru", "grok-hook", "process")


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(
            k in right and _same_json(v, right[k]) for k, v in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_identity_policy(payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", "next-runtime-identity-policy", payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def grok_process_session(process_id: str) -> str:
    """The Grok session ID last recorded for this process identity, or empty."""
    safe_ref = "".join(ch for ch in process_id if ch.isalnum() or ch in "-_.")
    safe = _exact_identity_policy(
        {"kind": "sanitize_process_id", "process_id": process_id, "allow_dot": True},
        {"safe": safe_ref},
    )["safe"]
    if not safe:
        return ""
    try:
        text = Path.home().joinpath(*GROK_PROCESS_SESSION_DIR, safe).read_text(encoding="utf-8")
    except (OSError, UnicodeError, RuntimeError):
        return ""
    return text.strip() if len(text) <= 256 else ""


# The AGY adapter marks each conversation that is mid-turn in a process. One AGY process can
# run several conversations, so only an unambiguous one may name its shells.
AGY_PROCESS_SESSION_DIR = (".moru", "agy-hook", "process")
AGY_ACTIVE_SECONDS = 3600


def agy_process_session(process_id: str) -> str:
    """The only conversation this AGY process is running now, or empty when none or several are."""
    safe_ref = "".join(ch for ch in process_id if ch.isalnum() or ch in "-_")
    safe = _exact_identity_policy(
        {"kind": "sanitize_process_id", "process_id": process_id, "allow_dot": False},
        {"safe": safe_ref},
    )["safe"]
    if not safe:
        return ""
    try:
        cutoff = time.time() - AGY_ACTIVE_SECONDS
        active = [mark.name for mark in Path.home().joinpath(*AGY_PROCESS_SESSION_DIR, safe).iterdir()
                  if not mark.is_symlink() and mark.stat().st_mtime >= cutoff]
    except (OSError, RuntimeError):
        return ""
    expected = active[0] if len(active) == 1 else ""
    return _exact_identity_policy(
        {"kind": "select_agy_active_session", "active_names": active},
        {"session_id": expected},
    )["session_id"]


def _detect_runtime_ref(
    ids: dict[str, str], explicit: str, agy_marker: bool, codex_marker: bool,
    gemini_cli: bool, spill_labels: list[str], *, has_ancestor: bool,
    ancestor: str, process_id: str, grok_proc: str, agy_proc: str,
) -> tuple[str, str]:
    if explicit in ids and ids[explicit]:
        return explicit, ids[explicit]
    if has_ancestor:
        if ancestor == "grok" and not ids["grok"]:
            return ancestor, grok_proc or process_id
        if ancestor == "antigravity" and not ids["antigravity"]:
            return ancestor, agy_proc or process_id
        if ancestor and (ids.get(ancestor) or ancestor in PROCESS_IDENTITY_RUNTIMES):
            return ancestor, ids[ancestor] or process_id
    if explicit in (*ids, "openai", "gemini"):
        return explicit, ids.get(explicit, "")
    for name in ("muse", "antigravity", "grok", "codex"):
        if ids[name]:
            return name, ids[name]
    if agy_marker and not codex_marker:
        return "antigravity", ""
    if ids["claude"]:
        return "claude", ids["claude"]
    if codex_marker:
        return "codex", ""
    if gemini_cli:
        return "gemini", ""
    for raw_label in spill_labels:
        label = raw_label.strip().lower()
        if label in (*ids, "agy", "gemini", "openai"):
            return ("antigravity" if label == "agy" else label), ""
    return "", ""


def detect_runtime(env: Mapping[str, str] | None = None) -> tuple[str, str]:
    """Return the tool and only its own ID. Child tool shells inherit parent IDs."""
    values = os.environ if env is None else env
    raw_ids = {name: values.get(key, "").strip() for name, key in SESSION_ENV_VARS}
    muse_thread = values.get("MUSE_THREAD_ID", "").strip()
    ids = dict(raw_ids)
    if ids["muse"] and muse_thread:
        ids["muse"] = muse_thread
    explicit_raw = values.get("MORU_AI_TOOL", "").strip()
    explicit = explicit_raw.lower()
    if explicit == "agy":
        explicit = "antigravity"
    agy_marker = any(values.get(key, "").strip() for key in
                     ("ANTIGRAVITY_AGENT", "ANTIGRAVITY_CLI_ALIAS", "ANTIGRAVITY_TRAJECTORY_ID"))
    codex_marker = any(values.get(key, "").strip() for key in ("CODEX_SANDBOX", "CODEX_CI"))
    gemini_cli = bool(values.get("GEMINI_CLI", "").strip())
    spill_labels = [values.get(k, "") for k in ("SPILL_TOKEN_USAGE_AI_TOOL", "SPILL_AI_TOOL")]
    has_ancestor = env is None and not (explicit in ids and ids[explicit])
    ancestor, process_id, grok_proc, agy_proc = "", "", "", ""
    if has_ancestor:
        ancestor, process_id = agent_run_owner.runtime_ancestor()
        if ancestor == "grok" and not ids["grok"]:
            grok_proc = grok_process_session(process_id)
        elif ancestor == "antigravity" and not ids["antigravity"]:
            agy_proc = agy_process_session(process_id)
    rt, sid = _detect_runtime_ref(
        ids, explicit, agy_marker, codex_marker, gemini_cli, spill_labels,
        has_ancestor=has_ancestor, ancestor=ancestor, process_id=process_id,
        grok_proc=grok_proc, agy_proc=agy_proc,
    )
    verdict = _exact_identity_policy(
        {
            "kind": "detect_runtime", "ids": raw_ids, "muse_thread_id": muse_thread,
            "moru_ai_tool": explicit_raw, "agy_marker": agy_marker,
            "codex_marker": codex_marker, "gemini_cli": gemini_cli,
            "spill_tool_labels": spill_labels, "has_ancestor_context": has_ancestor,
            "ancestor": ancestor, "process_id": process_id,
            "grok_process_session": grok_proc, "agy_process_session": agy_proc,
        },
        {"runtime": rt, "session_id": sid},
    )
    return verdict["runtime"], verdict["session_id"]
