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
from typing import Mapping

import agent_run_owner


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


def grok_process_session(process_id: str) -> str:
    """The Grok session ID last recorded for this process identity, or empty."""
    safe = "".join(ch for ch in process_id if ch.isalnum() or ch in "-_.")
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
    safe = "".join(ch for ch in process_id if ch.isalnum() or ch in "-_")
    if not safe:
        return ""
    try:
        cutoff = time.time() - AGY_ACTIVE_SECONDS
        active = [mark.name for mark in Path.home().joinpath(*AGY_PROCESS_SESSION_DIR, safe).iterdir()
                  if not mark.is_symlink() and mark.stat().st_mtime >= cutoff]
    except (OSError, RuntimeError):
        return ""
    return active[0] if len(active) == 1 else ""


def detect_runtime(env: Mapping[str, str] | None = None) -> tuple[str, str]:
    """Return the tool and only its own ID. Child tool shells inherit parent IDs.

    Prefer the nearest recognizable runtime for conflicting signals. If ancestry
    is hidden, a launcher can declare the child with MORU_AI_TOOL. Native child
    IDs take precedence over the Claude ID commonly exported to child shells.
    A marker-only AGY process can span separate hooks without a conversation ID:
    its PID plus birth time identifies that invocation without borrowing a parent ID.
    Grok exports GROK_SESSION_ID to its hooks; a Grok shell without it reads the ID
    the hook adapter recorded for its Grok process, else the PID-plus-birth identity.
    An AGY shell without a conversation ID resolves the same way, from the AGY adapter's record.
    """
    values = os.environ if env is None else env
    ids = {name: values.get(key, "").strip() for name, key in SESSION_ENV_VARS}
    if ids["muse"]:
        ids["muse"] = values.get("MUSE_THREAD_ID", "").strip() or ids["muse"]
    explicit = values.get("MORU_AI_TOOL", "").strip().lower()
    if explicit == "agy":
        explicit = "antigravity"
    if explicit in ids and ids[explicit]:
        return explicit, ids[explicit]
    agy_marker = any(values.get(key, "").strip() for key in
                     ("ANTIGRAVITY_AGENT", "ANTIGRAVITY_CLI_ALIAS", "ANTIGRAVITY_TRAJECTORY_ID"))
    codex_marker = any(values.get(key, "").strip() for key in ("CODEX_SANDBOX", "CODEX_CI"))
    # A supplied env is an offline description, independent of this process tree.
    if env is None:
        ancestor, process_id = agent_run_owner.runtime_ancestor()
        if ancestor == "grok" and not ids["grok"]:
            return ancestor, grok_process_session(process_id) or process_id
        if ancestor == "antigravity" and not ids["antigravity"]:
            return ancestor, agy_process_session(process_id) or process_id
        if ancestor and (ids.get(ancestor) or ancestor in PROCESS_IDENTITY_RUNTIMES):
            return ancestor, ids[ancestor] or process_id
    if explicit in (*ids, "openai", "gemini"):
        return explicit, ids.get(explicit, "")
    if ids["muse"]:
        return "muse", ids["muse"]
    if ids["antigravity"]:
        return "antigravity", ids["antigravity"]
    if ids["grok"]:
        return "grok", ids["grok"]
    if ids["codex"]:
        return "codex", ids["codex"]
    if agy_marker and not codex_marker:
        return "antigravity", ""
    if ids["claude"]:
        return "claude", ids["claude"]
    if codex_marker:
        return "codex", ""
    if values.get("GEMINI_CLI", "").strip():
        return "gemini", ""
    for key in ("SPILL_TOKEN_USAGE_AI_TOOL", "SPILL_AI_TOOL"):
        label = values.get(key, "").strip().lower()
        if label in (*ids, "agy", "gemini", "openai"):
            return ("antigravity" if label == "agy" else label), ""
    return "", ""
