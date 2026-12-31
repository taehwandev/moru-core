#!/usr/bin/env python3
"""Claude Code PreToolUse gate for Moru Core.

This gate enforces three things a purely advisory bridge cannot, at the only point
that actually stops the model -- the moment it calls a mutating tool:

1. Workflow entry. Nothing otherwise stops a file edit when the agent skipped the
   ``start`` hook, so the workflow is easy to ignore. The gate denies a file-edit
   tool call when an Moru Core project has no fresh preflight evidence, which
   forces ``start`` (route + preflight) before mutating files.
2. Structural proportionality. Skill docs and the post-hoc review gate cannot
   stop a task from ballooning into many new files/layers -- by review time the
   tokens and analysis are already spent. This gate counts new source files a
   session creates and denies the one past the budget, so sprawl has to be
   collapsed or justified per file before more files are written. A recorded
   justification (the ack file) unlocks the rest of the session; the gate never
   hard-bricks and always fails open.
3. Repo-declared worktree isolation. A project can track
   ``.agents/shared/worktree-policy.json`` to require a linked worktree and
   protect integration branches. The same rule applies to discrete edit tools
   and to Bash commands that are not provably read-only or worktree bootstrap
   commands.

Contract (Claude Code PreToolUse hook):
- Reads a JSON payload from stdin with ``tool_name``, ``cwd``, ``session_id``,
  and ``tool_input`` (``file_path`` for Write).
- Prints a ``permissionDecision`` JSON object to allow or deny.
- File-edit tools and potentially mutating Bash calls are gated; everything else
  and every unexpected error fails open (exit 0, no output) so the gate can never
  brick ordinary editing.

Requires a Claude Code that puts ``CLAUDE_CODE_SESSION_ID`` in the Bash
subprocess environment (v2.1.128-v2.1.136, Week 19 2026), because that is what
lets the ``start`` hook stamp the session the gate checks. On an older build the
stamp is always absent and every edit is denied; set ``MORU_CLAUDE_GATE=0``
to turn the gate off there.
"""

from __future__ import annotations


import contextlib
import io
import json
import os
import re
import shlex
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, NamedTuple
from types import ModuleType

try:  # The gate must never fail to load; the import is only used for a message.
    from support.stable_launcher import stable_launcher_path
    from support.global_state import (
        OPT_IN_FILES,
        global_state_dir,
        project_state_dir_target,
        is_host_config_dir,
        is_project_state_dir,
        marks_moru_project,
        prefer_git_root,
    )
    from claude_bash_git import git_subcommand
    import claude_pretool_publication as _publication
    import claude_pretool_finished_admission as _admission
    import claude_pretool_worktree_integration as _integration
    from claude_pretool_git_hazards import (
        discards_only_worktree_files,
        shared_repository_hazard,
    )
    from claude_pretool_protected_checkout import (
        deletes_protected_remote_branch,
        is_git_deletion as _is_git_deletion,
        protected_checkout_verdict,
    )
    from claude_command_effect import INTERPRETER_REASON, command_effect, unknown_recovery
    from claude_hq_lead_command import HQ_RECEIPT_KINDS, hq_lead_effect, unproven_worktree_retirement
    from claude_scratch_checkout import scratch_command, scratch_script_command, throwaway_checkout
    from agent_checkout_discard import discard_denial
    from claude_pretool_checkout_removal import (
        checkout_removal_denial, merged_worktree_removal, worktree_removal_targets,
    )
    from claude_pretool_cli_worker import foreground_cli_worker_denial
    from claude_bash_syntax import (
        command_segments, is_runtime_scratchpad, resolve_target, scratch_write_target, shell_keyword_command,
    )
    from claude_bash_readonly import is_moru_control_new_project, simple_command_kind
    from claude_worktree_gate import (
        BASH_TOOLS,
        MAIN_CHECKOUT_OVERRIDE_ENV,
        REQUIRE_LINKED_WORKTREE_ENV,
        WORKTREE_POLICY_PATH,
        bash_command,
        bash_command_kind,
        RUNTIME_CONTROL_KIND,
        bash_invocation,
        contains_workflow_start,
        declared_worktree_policy,
        git_common_dir,
        has_unresolvable_expansion,
        path_arguments,
        raw_path_arguments,
        read_only_path_token_indices,
        policy_requires_workflow_entry,
        ticketed_product_branch_denial,
        worktree_denial,
        worktree_policy,
        CHAINED_START_REMEDY,
        COMPUTED_TEXT,
        NAMED_TARGET,
        AUTHORING_GIT,
        UNREADABLE_SYNTAX,
        UNREAD_STEP,
        WORKFLOW_START_REMEDY,
        WORKFLOW_START_TARGET,
    )
    # Empty on a sound install. On a broken one it holds the failure's type
    # name, and every gated call warns and records it: the stubs below keep
    # work moving, but they also switch worktree policy off, which nobody
    # would otherwise notice.
    _BROKEN_INSTALL = ""
except ImportError as _import_failure:  # pragma: no cover - exercised only on a broken install
    _BROKEN_INSTALL = type(_import_failure).__name__
    # Without the publication reader nothing is held or admitted, which is
    # what the stubs below already answered for every Git command.
    _publication = _admission = _integration = None

    def stable_launcher_path() -> Path:
        return Path.home() / ".moru" / "bin" / "moru-hook"

    def is_project_state_dir(path: Path) -> bool:
        return path.is_dir() and path.resolve() != (Path.home() / ".moru").resolve()

    def global_state_dir() -> Path:
        import os
        override = os.environ.get("MORU_STATE_HOME", "").strip()
        return Path(override).expanduser() if override else Path.home() / ".moru"

    def project_state_dir_target(project: Path) -> Path:
        return project / ".moru"

    def is_host_config_dir(path: Path) -> bool:
        resolved = path.expanduser().resolve()
        return resolved.parent == Path.home().resolve() and resolved.name.startswith(".")

    def prefer_git_root(candidates: "list[Path]") -> "Path | None":
        for candidate in candidates:
            if (candidate / ".git").exists():
                return candidate
        return candidates[0] if candidates else None

    def marks_moru_project(path: Path) -> bool:
        if is_host_config_dir(path):
            return False
        if is_project_state_dir(path / ".moru"):
            return True
        for name in ("AGENTS.md", "CLAUDE.md", "CODEX.md"):
            try:
                head = (path / name).read_text(encoding="utf-8", errors="ignore")[:8192]
            except OSError:
                continue
            if "moru" in head.lower():
                return True
        return False

    BASH_TOOLS = {"Bash"}
    MAIN_CHECKOUT_OVERRIDE_ENV = "MORU_ALLOW_MAIN_CHECKOUT_EDIT"
    REQUIRE_LINKED_WORKTREE_ENV = "MORU_REQUIRE_LINKED_WORKTREE"
    WORKTREE_POLICY_PATH = Path(".agents/shared/worktree-policy.json")

    def bash_command(payload: dict) -> str:
        return ""

    def bash_invocation(payload: dict, cwd: Path) -> tuple[Path, list[str], bool]:
        return cwd, [], False

    def raw_path_arguments(command: str) -> "list[Path]":
        return []

    def read_only_path_token_indices(
        tokens: list[str], cwd: "Path | None" = None
    ) -> "frozenset[int]":
        # A broken install claims no operand is read-only, so every path stays
        # a target and the gate keeps its strictest reading.
        return frozenset()

    def has_unresolvable_expansion(command: str) -> bool:
        return False

    def contains_workflow_start(tokens: list[str]) -> bool:
        # A broken install recognises no hook, so no refusal claims one was
        # chained and the generic remedy stands.
        return False

    def git_common_dir(root: Path) -> "Path | None":
        return None

    def bash_command_kind(tokens: list[str], syntax_is_simple: bool, cwd: Path | None = None) -> str:
        return "mutating"

    def command_effect(tokens, simple, kind):
        return kind, ""

    def unknown_recovery(reason, **_kwargs):
        return "Command effect could not be verified."

    RUNTIME_CONTROL_KIND = "runtime_control"

    def worktree_policy(root: Path) -> dict | None:
        return None

    declared_worktree_policy = worktree_policy

    def policy_requires_workflow_entry(root: Path) -> bool:
        # A broken install has read no declaration, so it cannot claim the
        # repository asked for the stricter path.
        return False

    def ticketed_product_branch_denial(root: Path, target: Path) -> str | None:
        return None

    def worktree_denial(
        root: Path, cause: str = "", named: str = "", *, remedy: str = ""
    ) -> str | None:
        return None

    COMPUTED_TEXT = "computed_text"
    NAMED_TARGET = "named_target"
    AUTHORING_GIT = "authoring_git"
    UNREADABLE_SYNTAX = "unreadable_syntax"
    UNREAD_STEP = "unread_step"
    WORKFLOW_START_TARGET = "workflow_start_target"
    WORKFLOW_START_REMEDY = ""
    CHAINED_START_REMEDY = ""

    def command_segments(tokens: list[str]) -> "list[list[str]] | None":
        # A broken install splits nothing, so no refusal names a step.
        return None

    def shell_keyword_command(segment: list[str]) -> list[str]:
        return segment

    def simple_command_kind(command: list[str]) -> "str | None":
        return "mutating"

    def git_subcommand(tokens: list[str]) -> tuple[str | None, list[str]]:
        # A broken install is not a policy violation, and the stubs around this
        # one all answer "nothing to report" for that reason. Returning "cannot
        # tell" here instead would make every Git command prompt on an install
        # that is already failing, which is the shape of gate the operator
        # switches off.
        return "", []

    # With `git_subcommand` stubbed to read no subcommand, the hazard module
    # answered "nothing to report" for every command; these say the same.
    def _is_git_deletion(tokens: list[str]) -> bool:
        return False

    def deletes_protected_remote_branch(tokens: list[str], protected: "frozenset[str] | None") -> bool:
        return False

    def protected_checkout_verdict(tokens: list[str], protected: "frozenset[str] | None" = None,
                                   cwd: "Path | None" = None) -> str:
        return "defer" if tokens and Path(tokens[0]).name != "git" else ""

    def shared_repository_hazard(tokens: list[str], protected: "frozenset[str] | None" = None) -> str:
        return ""

    def discards_only_worktree_files(tokens: list[str]) -> bool:
        return False

    # A broken install releases no checkout: every governed root stays one.
    def throwaway_checkout(root: Path) -> bool:
        return False

    def scratch_write_target(raw: str, cwd: Path | None) -> bool:
        return False

    def is_runtime_scratchpad(path: Path) -> bool:
        return False

    def resolve_target(path: Path) -> Path | None:
        return path.resolve()

    def scratch_command(command: str, root: Path, cwd: Path, project_of=None) -> bool:
        return False

    def scratch_script_command(command: str, root: Path, cwd: Path, project_of=None) -> bool:
        return False

    def checkout_removal_denial(tokens: list[str], cwd: Path, *, session: dict | None = None,
                               run_cwd: Path | None = None) -> str:
        return ""

    def merged_worktree_removal(tokens: list[str], cwd: Path, *, session: dict | None = None,
                                run_cwd: Path | None = None) -> bool:
        return False

    def worktree_removal_targets(tokens: list[str], cwd: Path) -> list[Path]:
        return []


def __getattr__(name: str):
    """Load the continuation adapter the first time anything asks for it.

    Importing it at module load cost every gated call the checkpoint, drift
    and worktree-fingerprint chain behind it -- about 15 ms of the 38 ms a
    tool call spends in this process -- although only a file edit ever calls
    it, and a session runs far more Bash calls than edits.

    It stays a module attribute rather than a private accessor because that is
    the surface the gate is tested through: a broken install shows up as this
    attribute being ``None``, and that must remain something a caller can see
    and set. An import failure is still not a policy violation, so it resolves
    to ``None`` here exactly as the module-level fallback did.
    """

    if name != "ClaudeContinuationAdapter":
        raise AttributeError(name)
    try:
        from claude_continuation_hook import ClaudeContinuationAdapter as adapter
    except ImportError:  # pragma: no cover - exercised only on a broken install
        adapter = None
    globals()[name] = adapter
    return adapter


_UNLOADED = object()


def continuation_adapter():
    """Resolve the adapter through this module's own namespace.

    One loading path and one patch point: a caller that replaces the module
    attribute changes what the gate uses, which a direct import inside this
    function would silently bypass. The lookup is by namespace rather than
    through ``sys.modules``, because this gate is also loaded under a
    synthetic name that was never registered there.
    """

    cached = globals().get("ClaudeContinuationAdapter", _UNLOADED)
    if cached is not _UNLOADED:
        return cached
    return __getattr__("ClaudeContinuationAdapter")


PATCH_TOOLS = {"ApplyPatch", "apply_patch"}
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"} | PATCH_TOOLS
GATED_TOOLS = EDIT_TOOLS | BASH_TOOLS
# Only Write creates a file from nothing; Edit/MultiEdit require an existing
# file, so new-file sprawl flows through Write.
NEW_FILE_TOOLS = {"Write"}
STATE_DIR = ".moru"
SESSION_MARKER_DIR = "claude-pretool-gate"
NEW_FILE_STATE_SUFFIX = ".newfiles"
SPRAWL_ACK_SUFFIX = ".sprawl-ack"
# Shared with claude_stop_gate.py, which blocks a stop when an editing session
# has no passing finish.
EDIT_ACTIVITY_SUFFIX = ".edited"
# User-global, because the Stop gate must find projects outside its own cwd.
SESSION_PROJECT_DIR = "claude-session-projects"
# A day, because the window says how long workflow entry and a finished run
# stay good, which does not depend on which runtime is typing. Eight hours left
# Codex stale while Claude ran on the day-long value its own settings file set,
# and the per-runtime variable name meant raising Claude's changed nothing
# there. Either runtime can still narrow or widen it with
# MORU_<RUNTIME>_GATE_MAX_AGE_SECONDS.
DEFAULT_MAX_AGE_SECONDS = 24 * 60 * 60
# New source files past this count in one session must be collapsed or justified.
# Matches the review-time signal in
# agent_review_structure.REVIEW_NEW_SOURCE_FILE_PRESSURE_LIMIT. Only code source
# files count, so doc/content work (e.g. a writing workspace full of .md drafts)
# is never blocked. A git work tree with no commit yet is an initial full build
# and is not budgeted either (see is_initial_full_build).
DEFAULT_NEW_FILE_BUDGET = 20
# A session's own runs that are unfinished but not active: paused by a turn
# boundary, or left by a failed finish. Each is resumed, not restarted.
RESUMABLE_SESSION_RUN_STATES = frozenset({"interrupted", "blocked", "failed"})
ORDINARY_GIT_SUBCOMMANDS = frozenset(
    {
        "add",
        "am",
        "apply",
        "branch",
        "checkout",
        "cherry-pick",
        "clean",
        "commit",
        "config",
        "fetch",
        "gc",
        "merge",
        "mv",
        "pull",
        "push",
        "rebase",
        "reflog",
        "remote",
        "reset",
        "restore",
        "revert",
        "rm",
        "stash",
        "submodule",
        "switch",
        "tag",
        "worktree",
    }
)
SOURCE_SUFFIXES = {
    ".c", ".cc", ".cpp", ".cs", ".css", ".cjs", ".dart", ".go", ".h", ".hpp",
    ".java", ".js", ".jsx", ".kt", ".kts", ".m", ".mjs", ".mm", ".php", ".py",
    ".rb", ".rs", ".sass", ".scss", ".svelte", ".swift", ".ts", ".tsx", ".vue",
}


def runtime_name() -> str:
    runtime = os.environ.get("MORU_PRETOOL_RUNTIME", "claude").strip().lower()
    return runtime if runtime in {"claude", "codex", "antigravity", "grok", "muse"} else "claude"


def runtime_setting(name: str) -> str:
    return f"MORU_{runtime_name().upper()}_GATE{name}"


def gate_enabled() -> bool:
    """Escape hatch for runtimes that cannot supply a session id."""
    return os.environ.get(runtime_setting(""), "").strip() != "0"


def allow() -> int:
    """Defer to Claude's normal permission flow without changing it.

    Silent unless an internal error left a warning for this call, which then
    travels alone: a warning never turns the deferral into an approval.
    """
    return _emit(None)


# Warnings this call owes the agent, emitted with whatever verdict it reaches.
_PENDING_WARNINGS: list[str] = []
# Model-only context (unread required docs). Unlike a warning it is not shown
# to the user, and Codex accepts it too (verified with codex-cli 0.160).
_PENDING_CONTEXT: list[str] = []
# What this call changed on the way to its verdict, appended to the verdict's
# reason (or sent as context when there is none) so the change is not silent.
_PENDING_NOTES: list[str] = []
_PENDING_BUILD: dict = {}
_PENDING_STAGE: list = []
_EXCEPTION_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")


def _emit(decision: "dict | None") -> int:
    """Print one hook answer: an optional decision plus any pending warning.

    Every verdict goes through here so that a warning can never become a
    second JSON document on stdout. Claude shows ``systemMessage`` to the user
    and ``additionalContext`` to the model; Codex rejects Claude-only output,
    so there the warning goes to stderr and the verdict keeps its Codex shape.
    """

    warning = " ".join(dict.fromkeys(_PENDING_WARNINGS))
    _PENDING_WARNINGS.clear()
    codex = runtime_name() == "codex"
    if warning and codex:
        print(warning, file=sys.stderr, flush=True)
    output: dict = {}
    notes = " ".join(_PENDING_NOTES)
    _PENDING_NOTES.clear()
    if _PENDING_BUILD and (decision or {}).get("permissionDecision") != "deny":
        decision = _PENDING_BUILD.copy()
    _PENDING_BUILD.clear()
    if _PENDING_STAGE and (decision or {}).get("permissionDecision") not in {"deny", "ask"}:
        from claude_pretool_guard_layers import run_optional_advisory
        run_optional_advisory("stage_advice", lambda: _queue_stage_advice(*_PENDING_STAGE))
    _PENDING_STAGE.clear()
    if decision is not None:
        if notes and decision.get("permissionDecisionReason") and "\n" not in decision["permissionDecisionReason"]:
            decision = {**decision, "permissionDecisionReason":
                        f"{decision['permissionDecisionReason']} {notes}"}
            notes = ""
        output["hookSpecificOutput"] = {"hookEventName": "PreToolUse", **decision}
    context = [warning] if warning and not codex else []
    if notes:
        context.append(notes)
    context.extend(_PENDING_CONTEXT)
    _PENDING_CONTEXT.clear()
    if context:
        output.setdefault("hookSpecificOutput", {"hookEventName": "PreToolUse"})[
            "additionalContext"
        ] = "\n\n".join(context)
    if warning and not codex:
        output["systemMessage"] = warning
    if output:
        print(json.dumps(output), flush=True)
    return 0


def _gate_internal_error(error: "BaseException | str", outcome: str) -> None:
    """Record a failure of the gate itself, and owe the agent a warning.

    The gate still fails open -- its own bugs must not stop work -- but no
    longer silently: the warning names the exception type and nothing else,
    and the lesson carries only the fixed reason code, never the message, a
    path or the command. The recorder's per-session window keeps a repeating
    crash to one record.
    """

    name = error if isinstance(error, str) else type(error).__name__
    if not _EXCEPTION_NAME.fullmatch(name):
        name = "Exception"
    _PENDING_WARNINGS.append(
        f"Moru gate hit an internal error ({name}); {outcome}; "
        "this was recorded for repair."
    )
    _learn_block("gate_internal_error")


def _approve(reason: str) -> int:
    """Skip a prompt when the active runtime supports an explicit approval.

    A successful hook with no output is only a deferral. Claude may still ask
    about the Bash command, which turned the worktree policy into an Enter-only
    machine even after the gate itself stopped denying ordinary work. Emit the
    actual ``allow`` decision there only for a simple Git invocation whose
    remaining effects have been classified below; arbitrary Bash keeps its
    normal permission flow.

    Codex 0.154 rejects Claude's ``permissionDecision: allow`` value. A clean
    exit with no output is Codex's successful deferral path, so emitting the
    Claude value there turns an approved command into a hook error and may make
    the agent retry or rediscover the workflow. Denials remain explicit; native
    review requests also defer without Claude-only output in Codex.
    """

    if runtime_name() == "codex":
        return allow()
    return _emit({"permissionDecision": "allow", "permissionDecisionReason": reason})


_BLOCK_SESSION: dict[str, str] = {"session_id": ""}
# Automatic workflow entry (claude_pretool_auto_start): while the first,
# silent judgement runs, the denial code and project it names are kept here;
# the started run's note is handed to the second judgement.
_AUTO_START: dict = {"probing": False, "code": "", "root": None, "note": "", "bash_kind": ""}


def _learn_block(code: str) -> None:
    """Count this denial as a content-free lesson, after the verdict is final.

    Only the fixed reason code and the session reach the store -- never the
    command, a path or the reason text -- and the recorder rate-limits per
    session and swallows every error, so it cannot change or delay a verdict
    beyond one small file read and at most one write.
    """

    if _AUTO_START["probing"]:
        return  # The silent first judgement; the final verdict is the one learned.
    try:
        from agent_block_lessons import record_block

        record_block("pretool_gate", code, session_id=_BLOCK_SESSION["session_id"])
    except Exception:  # noqa: BLE001 - learning never changes the verdict
        pass


def deny(reason: str, code: str = "workflow_entry_missing") -> int:
    """Stop a policy violation the agent can repair without the operator.

    Use it only where the agent has a remedy of its own -- enter the workflow,
    move to a permitted worktree, or reduce/justify the edit. When the remedy is
    the operator's decision or the gate cannot read the command, call
    ``deny_or_ask`` with a code in ``OPERATOR_DECIDES`` instead, so Claude asks.

    ``code`` names which denial branch fired, as a fixed slug for the lesson
    store; it never alters the decision printed here.
    """

    if _AUTO_START["probing"] and not _AUTO_START["code"]:
        _AUTO_START["code"] = code
    from workflow_core_profile import compact_pretool_reason, is_compact_output

    rendered = compact_pretool_reason("deny", reason, code) if is_compact_output() else reason
    _emit({"permissionDecision": "deny", "permissionDecisionReason": rendered})
    _learn_block(code)
    return 0


def _protected_remote_deletion_ask() -> int:
    """The one deletion this hook still asks about: a protected branch on the remote."""

    if runtime_name() == "codex":
        return allow()
    return _emit({"permissionDecision": "ask", "permissionDecisionReason": (
        "This Git command deletes a protected branch on the remote, which other "
        "people depend on and a local checkout cannot restore. Allow it only if "
        "that is what you meant.")})


def _entered_worktree_hazard_verdict(root: Path, tokens: list[str]) -> int | None:
    """The question a shared-state Git hazard raises in a worktree whose entry is required.

    `None` lets the command continue to workflow validation; deletions other
    than a protected remote branch stay with the runtime's permission flow.
    """

    protected = protected_branch_names(root)
    hazard = shared_repository_hazard(tokens, protected)
    if hazard and deletes_protected_remote_branch(tokens, protected):
        return _protected_remote_deletion_ask()
    if hazard and not (_is_git_deletion(tokens) or discards_only_worktree_files(tokens)):
        return ask(
            "This worktree isolates ordinary file edits, but this Git command "
            f"{hazard}. Allow it only if that is what you meant."
        )
    return None


def ask(reason: str, tokens: list[str] | None = None) -> int:
    """Request native review, without re-asking for deletion authorization.

    A hook cannot observe settled conversational approval. Deletion decisions
    therefore remain with Claude's permission layer, rather than a hook ask
    that overrides that layer on every invocation. Isolation and workflow
    refusals are evaluated separately and remain in force.
    """

    # Codex does not support PreToolUse `ask`. A silent success leaves native
    # sandbox/approval decisions with the runtime; it grants no permission.
    if runtime_name() == "codex" or (tokens and _is_git_deletion(tokens)):
        return allow()
    from workflow_core_profile import compact_pretool_reason, is_compact_output

    rendered = compact_pretool_reason("ask", reason) if is_compact_output() else reason
    return _emit({"permissionDecision": "ask", "permissionDecisionReason": rendered})


# Denials the operator decides instead of the gate. A ticketless branch cannot
# be repaired by the agent, a command the gate cannot read is the gate's own
# limit rather than a proven violation, and a session's own paused run that its
# automatic resume could not reclaim (drift, a live owner) needs a judgement the
# gate cannot make; a hard deny there leaves nothing to do. Claude defers to its
# own permission flow (see `deny_or_ask`). Codex pauses and delegates the
# question to its conversation runtime; only a separately attested user answer
# permits replay.
OPERATOR_DECIDES = frozenset(
    {
        "ticketed_product_branch",
        "unreadable_command_effect",
        "paused_run_refused",
        "hq_new_project_confirmation",
    }
)


def _queue_stage_advice(payload, root, cwd, tokens):
    from claude_stage_advice import stage_advice
    note = stage_advice(root, cwd, tokens)
    if note and not _noted_this_session(payload, "stage-" + note[0]):
        _PENDING_CONTEXT.append(note[1])


def _noted_this_session(payload: dict | None, code: str) -> bool:
    """Whether this session already read the note; marks it read otherwise.

    The unknown-effect note fired on about 3,600 calls in 30 days, mostly
    lookup pipelines, and never changed a verdict. Once a session has read it,
    repeating it was noise. The session is the transcript Claude names in the
    payload; without an existing transcript, or when the marker cannot be
    written, the note is shown.
    """

    transcript = str((payload or {}).get("transcript_path") or "")
    if not transcript or not Path(transcript).is_file():
        return False
    import hashlib
    digest = hashlib.sha256(f"{transcript}\0{code}".encode()).hexdigest()[:32]
    marker = global_state_dir() / "policy-notes" / digest
    if marker.exists():
        return True
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
    except OSError:
        pass
    return False


def deny_or_ask(reason: str, code: str, payload: dict | None = None,
                *, continue_on_approval: bool = False) -> int | None:
    """Refuse, or hand an operator decision to the runtime that owns it.

    On Claude a hook `ask` overrides the operator's allow rules and its prompt
    offers no "don't ask again", so forcing it asked again for work already
    allowed and could never be answered once for good. Deferring lets an
    allowed call through, prompts natively (with "always allow") for the rest,
    and still tells the agent the policy reason.
    """

    if code not in OPERATOR_DECIDES:
        return deny(reason, code)
    if runtime_name() != "codex":
        if code == "unreadable_command_effect" and _noted_this_session(payload, code):
            return _emit(None)
        return _emit({"additionalContext": f"Moru policy note: {reason}"})
    try:
        from codex_operator_review import OperatorReview
        approved, question = OperatorReview.request(payload or {}, reason, code)
    except Exception:
        # Approval-state failure must not reach decide's general fail-open path.
        return deny(reason + " Operator approval state is unavailable; stop for repair.", code)
    if approved:
        return None if continue_on_approval else allow()
    return deny(reason + " " + question, code)


def _read_only_verdict(reason: str, unknown_reason: str) -> int:
    if unknown_reason and runtime_name() != "codex":
        return deny_or_ask(unknown_recovery(unknown_reason), "unreadable_command_effect")
    # Codex operator consent cannot widen a frozen read-only run. Asking first used
    # to consume an answer only to refuse the same call on its next attempt.
    detail = " " + unknown_recovery(unknown_reason) if unknown_reason else ""
    return deny(reason + detail, "read_only_run_mutation")


def max_age_seconds() -> int:
    raw = os.environ.get(runtime_setting("_MAX_AGE_SECONDS"), "").strip()
    if not raw:
        return DEFAULT_MAX_AGE_SECONDS
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_MAX_AGE_SECONDS
    return value if value >= 0 else DEFAULT_MAX_AGE_SECONDS


def opts_in(path: Path) -> bool:
    """True when this directory marks a project that uses Moru Core.

    The global install lives in a ``.moru`` too, so directory existence alone
    would classify ``$HOME`` as a project -- see support.global_state.

    The tracked worktree policy counts because it is the one opt-in signal that
    a linked worktree carries. The state directory is written by a run, so a
    fresh worktree has none until it has already complied, and the marker-file
    token depends on the runtime's product name appearing in prose, so an
    ordinary documentation edit can drop it. A repository that declares the
    policy has declared governance in a tracked file, and every worktree of it
    checks that file out.
    """
    if (path / WORKTREE_POLICY_PATH).is_file():
        # Both exclusions require the absence of a Git marker. A tracked
        # policy in a checkout is the common case for Bash operands.
        if not _BROKEN_INSTALL and (path / ".git").exists():
            return True
        return not is_host_config_dir(path) and not is_runtime_scratchpad(path)
    # Most named operands and their ancestors have no marker at all.
    # Only a definite miss can avoid the host and scratchpad resolution.
    if not _BROKEN_INSTALL:
        for name in (".moru", *OPT_IN_FILES):
            try:
                os.lstat(path / name)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                pass
            break
        else:
            return False
    # The marker reader already checks host configuration.
    return not is_runtime_scratchpad(path) and marks_moru_project(path)


def find_project_root(cwd: Path) -> Path | None:
    """The repository that owns cwd, preferring a Git root over a marker.

    Keep the Stop gate's nearest opted-in Git root, falling back to the
    nearest marker. Recheck the filesystem for every lookup.
    """
    candidates: list[Path] = []
    for candidate in (cwd, *cwd.parents):
        if opts_in(candidate):
            # No ancestor can outrank this first candidate if it is a
            # checkout. A marker alone still needs the full Git selection.
            if not candidates and (candidate / ".git").exists():
                return candidate
            candidates.append(candidate)
        if candidate == candidate.parent:
            break
    return prefer_git_root(candidates)


def evidence_mtime(evidence: Path | None) -> float | None:
    if evidence is None:
        return None
    try:
        return evidence.stat().st_mtime
    except OSError:
        return None


def evidence_is_fresh(evidence: Path | None) -> bool:
    mtime = evidence_mtime(evidence)
    if mtime is None:
        return False
    return (time.time() - mtime) <= max_age_seconds()


def finished_evidence_is_fresh(evidence: Path | None) -> bool:
    """Post-finish admission is as fresh as its finish, never its start.

    Preflight mtime is the start time, so a long run finished just now read as
    stale and its commit needed a second lifecycle. The finish time is the
    publication receipt's write, else the registry's completion time.
    """
    if evidence is None:
        return False
    finished = evidence_mtime(evidence.with_name("publication.json"))
    if finished is None:
        finished = _registry_completion_time(evidence)
    return finished is not None and (time.time() - finished) <= max_age_seconds()


def _registry_completion_time(evidence: Path) -> float | None:
    try:
        registry = json.loads((evidence.parents[2] / "run-registry.json").read_text(encoding="utf-8"))
        for run in registry.get("runs") or []:
            if run.get("run_id") == evidence.parent.name and run.get("state") == "completed":
                return datetime.fromisoformat(str(run.get("updated_at"))).timestamp()
    except (OSError, ValueError, AttributeError, TypeError, IndexError):
        return None
    return None


def safe_session_id(session_id: str) -> str:
    cleaned = "".join(ch for ch in session_id if ch.isalnum() or ch in "-_")
    return cleaned or "unknown-session"


def stopped_action(tool: str) -> tuple[str, str]:
    """Name what was stopped, and what retrying it means.

    The gate covered edits when this message was written and has covered
    commands since. It kept saying "before editing files" and "retry the edit"
    while stopping `git commit`, `git push` and `git checkout -b`, so a reader
    whose commit was stopped was told about a file they had not touched.

    Each phrase carries "this project" itself rather than leaving it to the
    sentence around it, because a command is stopped for changing the project
    and an edit for touching files in it -- two different places for the same
    words, and a shared suffix produced "this project in this project".
    """

    if tool in BASH_TOOLS:
        return (
            "running a command not verified read-only for this project",
            "retry the command",
        )
    return ("editing files in this project", "retry the edit")


def governed_because(root: Path, cwd_roots: "list[Path] | None") -> str:
    """Say why this project is the one being asked for evidence.

    A command is governed by the project it runs in *and* by every project a
    path in it writes into, and those are usually different projects. Naming
    only the root left the reader to guess which one it was, and the guess that
    costs most is "the environment is blocking me": a reader who believes the
    gate means their own directory concludes the command cannot run at all,
    rather than that a second project needs its own `start`.
    """

    if cwd_roots is None:
        return ""
    if root in cwd_roots:
        return f" `{root}` is where the command runs."
    return (
        f" `{root}` is not where the command runs: a path in this command "
        "writes into it, so that project needs its own workflow entry. Running "
        "the command from somewhere else does not change this; the path does."
    )


# A start given only `--request` is classified read-only, so the commands this
# gate suggests must carry the compact authority arguments a work route needs.
WORK_START_ARGS = (
    '--intent <SAFE_SLUG> --target-summary "<BOUNDED_TARGET>"'
)
WORK_START_NOTE = (
    " A start with only --request opens a read-only route; for a write add "
    "--requested-effect local_write --approved-effect local_write when the "
    "user's request authorizes it."
)


def paused_run_reason(
    root: Path, evidence: Path, tool: str, cwd_roots: "list[Path] | None"
) -> str:
    """The denial for a session whose own run a turn boundary paused.

    The run is intact, so the remedy is `resume`. A new `start` would supersede
    it and drop its recorded gates, which is what the generic message invited.
    """

    run_id = evidence.parent.name
    launcher = stable_launcher_path()
    action, retry = stopped_action(tool)
    refusal = _RESUME_REFUSALS.get(run_id)
    if refusal:
        return (
            f"Moru Core: this session's run {run_id} was paused when its turn "
            f"ended or its finish failed, and resuming it automatically was refused: {refusal}. "
            f"Approve to continue {action} without that run, or reconcile it with "
            f"`{launcher} checkpoint --checkpoint-kind reconcile --phase acting "
            f"--work-stdin` and `{launcher} resume --last --run-id {run_id} "
            f"--project {root} --rules <MORU_ROOT>`, then {retry}; a new start "
            f"would supersede the paused run and drop its gates. For unrelated new "
            f"work, run `{launcher} start --project {root} --rules <MORU_ROOT> "
            f"--command <route> --request \"<user request>\" {WORK_START_ARGS}`."
            f"{WORK_START_NOTE}{governed_because(root, cwd_roots)}"
        )
    return (
        f"Moru Core: this session's run {run_id} was paused when its turn ended "
        f"or its finish failed, so it no longer covers {action}. To continue that task run "
        f"`{launcher} resume --last --run-id {run_id} --project {root} --rules "
        f"<MORU_ROOT>`, then {retry}; a new start would supersede the paused run "
        f"and drop its gates. For unrelated new work, run `{launcher} start "
        f"--project {root} --rules <MORU_ROOT> --command <route> --request "
        f"\"<user request>\" {WORK_START_ARGS}`."
        f"{WORK_START_NOTE}{governed_because(root, cwd_roots)}"
    )


def deny_reason(
    root: Path,
    session_id: str = "",
    tool: str = "",
    cwd_roots: "list[Path] | None" = None,
) -> str:
    """Explain the denial in terms of what is actually wrong with the evidence.

    Reporting "no fresh evidence" when a stamped-but-foreign or unstamped
    preflight is sitting right there sends the reader looking for a missing
    file. Each cause has a different fix, so each gets its own sentence.
    """
    evidence = session_evidence(root, session_id)
    paused = paused_session_evidence(root, session_id) if evidence is None else None
    if paused is not None:
        return paused_run_reason(root, paused, tool, cwd_roots)
    if evidence is None:
        cause = (
            "No exact registered preflight evidence is bound to this runtime session. "
            "Fresh or default-path evidence from another session is not reusable."
        ) + _sibling_run_sentence(root, session_id)
    elif not evidence_is_fresh(evidence):
        cause = f"Preflight evidence at {evidence} is older than the freshness window."
    else:
        cause = f"Preflight evidence at {evidence} does not satisfy the workflow entry gate."
    action, retry = stopped_action(tool)
    if tool in BASH_TOOLS:
        cause += (
            " The command was not verified read-only; this is not proof of a write. "
            "For HTTP reads use curl -q with GET/HEAD and stdout. For an already "
            "approved write, reuse the user's exact scope in writable workflow entry."
        )
        if cwd_roots and root not in cwd_roots:
            cause += "\nFor sibling cleanup, request destructive approval with --approved-path and use one literal rm -r -- PATH.\n"
    cause = f"{cause}{governed_because(root, cwd_roots)}"
    return (
        f"Moru Core: run the workflow start hook before {action}. {cause} "
        f"Run `{stable_launcher_path()} start --project "
        f"{root} --rules <MORU_ROOT> --command <route> --request \"<user "
        f"request>\" {WORK_START_ARGS}`.{WORK_START_NOTE} Read the route "
        f"required_docs, then {retry}. Set "
        f"{runtime_setting('_MAX_AGE_SECONDS')} to tune the freshness window."
    )


def _sibling_run_sentence(root: Path, session_id: str) -> str:
    """Name this session's open run in another checkout of `root`'s repository."""

    try:
        from claude_pretool_sibling_run import sibling_open_run, sibling_run_sentence

        index = session_projects_index(session_id) if session_id else None
        recorded = (
            [Path(line) for line in index.read_text(encoding="utf-8").splitlines() if line.strip()]
            if index is not None and index.is_file() else []
        )
        sibling = sibling_open_run(
            root, session_id, recorded,
            main_checkout_for=_main_checkout_for, session_evidence=session_evidence,
        )
    except Exception:  # noqa: BLE001 - a better reason must never break the denial
        return ""
    return sibling_run_sentence(root, sibling) if sibling is not None else ""


def workflow_entry_allows(
    root: Path, session_id: str, *, check_finish_on_denial: bool = False,
) -> bool:
    """Gate 1: the workflow ``start`` hook must have run this session.

    The gate only reads, except that it reclaims this session's own paused run
    through ``resume_paused_run``. ``start`` stamps its own session into the preflight
    evidence, so proof of workflow entry has exactly one writer. Two earlier
    designs failed because the gate wrote that proof itself: first by promoting
    any fresh evidence into a session marker (which let a previous session's
    file unlock this one), then by comparing timestamps (which denied the
    correct ``start`` -> edit order outright, because evidence written before
    the first edit attempt can never be newer than it).

    Freshness stays as a second condition so an abandoned session cannot be
    resumed days later on its original evidence. A stale claim is refused, not
    turned into an operator prompt; the agent must refresh workflow entry.
    """
    if not session_id:
        # Nothing to attribute the evidence to. Falling back to freshness here
        # would reopen the original bypass on any payload missing a session.
        return False
    evidence = session_evidence(root, session_id)
    if evidence is None:
        paused = paused_session_evidence(root, session_id)
        # An unknown command gets a live finish check at the refusal below.
        # Only a paused run needs that proof earlier, before possible resume.
        if paused is not None or not check_finish_on_denial:
            if _finish_supersedes(paused, finished_session_evidence(root, session_id)):
                return False
        if not resume_paused_run(root, session_id):
            return False
        evidence = session_evidence(root, session_id)
    return evidence is not None and evidence_is_fresh(evidence)


def _settle_paused_runs_before_publication(
    payload: dict, roots: "list[Path]", cwd: Path
) -> None:
    """Settle this session's paused runs a later finish superseded, before publishing.

    Only a publication: there the resumed run is refused as "still open" with
    no close path, while an ordinary call that resumes it can still finish or
    cancel it. A settle that fails leaves the verdict exactly as it was.
    """

    command = bash_command(payload)
    session_id = str(payload.get("session_id") or "")
    if not command or not session_id:
        return
    for root in roots:
        try:
            if publication_hold(command, root=root, cwd=cwd) != "publishes":
                continue
            reader = _run_evidence_reader()
            settled = reader.settle_paused_runs_finished_later(
                root, runtime=runtime_name(), session_id=session_id
            ) if reader is not None else []
        except Exception:  # noqa: BLE001 - settling never changes the verdict path
            continue
        _PENDING_NOTES.extend(
            f"Moru lifecycle: settled this session's paused run {old} in {root} as "
            f"superseded by its later finished run {new}."
            for old, new in settled
        )


def finished_run_supersedes_paused(root: Path, session_id: str) -> bool:
    paused = paused_session_evidence(root, session_id)
    return paused is not None and _finish_supersedes(paused, finished_session_evidence(root, session_id))


def _finish_supersedes(paused: Path | None, finished: Path | None) -> bool:
    """Whether this session finished a run after its paused one last moved.

    A paused run older than a finished one is leftover, not work in progress.
    Reclaiming it re-opened the session on every gated command, so a publication
    covered by the finished run was refused as "run still open", and cancelling
    the reclaimed run only exposed the next older one.
    """

    if paused is None or finished is None:
        return False
    finished_at = evidence_mtime(finished.with_name("publication.json"))
    if finished_at is None:
        finished_at = _registry_completion_time(finished)
    moved = [
        at
        for at in (
            evidence_mtime(paused),
            evidence_mtime(paused.with_name("continuation.json")),
        )
        if at is not None
    ]
    return finished_at is not None and bool(moved) and finished_at > max(moved)


# Why the last automatic resume of a paused run was refused, keyed by run id,
# so the refusal names it instead of telling the reader to run `resume` again.
_RESUME_REFUSALS: dict[str, str] = {}


def resume_paused_run(root: Path, session_id: str) -> bool:
    """Reclaim this session's own run that a turn boundary paused.

    This is the one write `workflow_entry_allows` makes, and it is not proof
    the gate forges: it goes through the same generation-checked claim the
    `resume` hook makes, so another session's run is still refused. A refusal
    is kept for `paused_run_reason` and the call is then decided as before.
    """

    paused = paused_session_evidence(root, session_id)
    if paused is None:
        return False
    try:
        from agent_paused_run_resume import resume_own_paused_run

        result = resume_own_paused_run(root, paused)
    except Exception:  # noqa: BLE001 - a failed resume falls back to the refusal
        return False
    if result.get("result") == "ready":
        return True
    signals = ", ".join(result.get("changed_signals") or [])
    _RESUME_REFUSALS[paused.parent.name] = str(result.get("result") or "refused") + (
        f" (changed: {signals})" if signals else ""
    )
    return False


def entry_denial(
    root: Path,
    session_id: str,
    tool: str,
    cwd_roots: "list[Path] | None" = None,
    suffix: str = "",
    *,
    payload: dict,
) -> int:
    """Refuse a call that has no workflow entry, or ask about a paused run."""

    if _AUTO_START["probing"] and _AUTO_START["root"] is None:
        _AUTO_START["root"] = root
    command = bash_command(payload) if tool in BASH_TOOLS else ""
    command_cwd = Path(str(payload.get("cwd") or root))
    if (
        command
        and finished_run_supersedes_paused(root, session_id)
        and finished_evidence_is_fresh(finished_session_evidence(root, session_id))
        and (
            _admission.has_finished_publication(root, command, command_cwd)
            or publication_hold(command, root=root, cwd=command_cwd) == "publishes"
        )
    ):
        # A newer finish supersedes the old pause. Keep the refusal, but name
        # the current receipt/effect/input failure instead of reopening old work.
        return deny(
            finished_publication_denial(root, session_id, command, command_cwd),
            "publication_after_finish_mismatch",
        )
    paused_evidence = paused_session_evidence(root, session_id)
    # A turn-paused run whose resume was refused is the operator's call. A
    # failed finish's run is not: it never passed, so when it cannot be
    # resumed the call stays refused rather than falling to allow rules.
    paused = paused_evidence is not None and paused_evidence != _failed_session_evidence(
        root, session_id
    )
    if command and _integration is not None:
        suffix += _integration.fast_forward_head_hint(
            bash_invocation(payload, command_cwd)[1], command_cwd
        )
    reason = _project_bootstrap_entry_reason(root, payload, command_cwd) if command else ""
    return deny_or_ask(
        (reason or deny_reason(root, session_id, tool, cwd_roots))
        + suffix + _start_after_write_note(command),
        "paused_run_refused" if paused else "workflow_entry_missing",
        payload,
    )


def _failed_session_evidence(root: Path, session_id: str) -> Path | None:
    reader = _run_evidence_reader() if session_id else None
    if reader is None:
        return None
    return reader.resolve_runtime_evidence(
        root,
        {"runtime": runtime_name(), "session_id": session_id},
        frozenset({"failed"}),
        latest_of_several=True,
    )


_WORKFLOW_START_WORD = re.compile(r"(?:moru-hook|agent-hook\.py[\"']?)\s+start\b")


def _project_bootstrap_entry_reason(root: Path, payload: dict, cwd: Path) -> str:
    """Point a chained project bootstrap at the future project, before any writes run."""
    from shlex import quote

    from claude_project_bootstrap import project_directory_bootstrap

    _, tokens, simple = bash_invocation(payload, cwd)
    if simple or (root / ".git").exists():
        return ""
    for segment in command_segments(tokens) or []:
        command = shell_keyword_command(segment)
        if project_directory_bootstrap(command):
            target = Path(command[-1])
            try:
                owned = _owning_project(target) == root
            except UnresolvableTarget:
                continue
            if root in target.parents and owned:
                mkdir = " ".join(quote(token) for token in command)
                return (
                    "Moru Core: the new project does not exist and this command also "
                    f"does work that requires workflow entry. Run `{mkdir}` by itself. "
                    f"Then run `{quote(str(stable_launcher_path()))} start "
                    f"--project {quote(str(target))} --rules <MORU_ROOT> "
                    f"--command <route> --request \"<user request>\" {WORK_START_ARGS}` "
                    "with the approved scope before copying files or committing."
                )
    return ""


def _start_after_write_note(command: str) -> str:
    """Say why `git add ...; moru-hook start ...` is refused although it starts.

    The gate judges the whole line before any of it runs, so the write in front
    is checked while no run exists yet. Every such line in a week of
    transcripts was a commit step chained ahead of its own start.
    """

    match = _WORKFLOW_START_WORD.search(command)
    if not match:
        return ""
    # Everything before the word that holds the launcher path, minus leading
    # `NAME=value` assignments, which run nothing.
    before = re.sub(r"\S*$", "", command[: match.start()])
    before = re.sub(r"^(?:\s*[A-Za-z_][A-Za-z0-9_]*=\S*)*", "", before)
    if not before.strip(" \t\n;&|"):
        return ""
    return (
        " This line runs the workflow start after other commands, and the whole "
        "line is judged before any of it runs, so those commands are checked with "
        "no run yet. Run the start on its own first, then the rest."
    )


def _run_evidence_reader() -> "ModuleType | None":
    """Import the run-evidence reader on first use, or None on a broken install.

    Reading run evidence pulls in the run registry, the execution capsule and
    the worktree fingerprints: 24.6ms of imports, against 1.0ms of decision, on
    a hook that runs before every Bash, Edit and Write call.  Nothing on the
    allow path asks it a question -- a read-only command is classified from its
    own text -- so it is loaded where it is answered instead of at module load.

    A broken install still has to fail open rather than fail to load, which is
    why the ImportError is answered here with None and not raised.
    """

    try:
        import agent_runtime_session
    except ImportError:  # pragma: no cover - exercised only on a broken install
        return None
    return agent_runtime_session


def session_evidence(root: Path, session_id: str) -> Path | None:
    if not session_id:
        return None
    reader = _run_evidence_reader()
    if reader is None:
        return None
    return reader.resolve_runtime_evidence(
        root,
        {"runtime": runtime_name(), "session_id": session_id},
    )


def paused_session_evidence(root: Path, session_id: str) -> Path | None:
    """Evidence of this session's run that a turn boundary paused, if any.

    The Stop hook moves an open run to `interrupted` when a turn ends, so the
    next turn's first edit finds no active binding although the run is intact.
    Only the session's own paused runs count, and the newest wins.

    A failed finish leaves `failed` the same way: finish records a resumable
    checkpoint first, and the fix it asks for is an edit to this run. Leaving
    `failed` out denied that repair as "no workflow entry", and the agent
    started a second run for its own unfinished work.
    """

    if not session_id:
        return None
    reader = _run_evidence_reader()
    if reader is None:
        return None
    return reader.resolve_runtime_evidence(
        root,
        {"runtime": runtime_name(), "session_id": session_id},
        RESUMABLE_SESSION_RUN_STATES,
        latest_of_several=True,
    )


def finished_session_evidence(root: Path, session_id: str) -> Path | None:
    """Evidence of a run this session finished successfully.

    A run reaches ``completed`` from exactly one place: a ``finish`` that
    passed. So this is not "some old run existed", it is "this session's work
    was attested" -- which is the state the lifecycle puts a session in right
    before it commits.

    A session finishes more than one run in a repository over a day's work, so
    this asks for the latest of them rather than for the only one. Requiring a
    single match let the first publication through and refused every one after
    it, which reads as the gate failing at random. Freshness below still
    decides whether that finish is recent enough to publish on.
    """

    if not session_id:
        return None
    reader = _run_evidence_reader()
    if reader is None:
        return None
    return reader.resolve_runtime_evidence(
        root,
        {"runtime": runtime_name(), "session_id": session_id},
        frozenset({"completed"}),
        latest_of_several=True,
    )


# What a command publishes while its run is open, and what a finished run
# admits afterwards, live in claude_pretool_publication,
# claude_pretool_finished_admission and claude_pretool_worktree_integration.
# These keep the gate's names, and hand those modules this one's run-evidence
# lookups, so that a caller
# patching `finished_session_evidence` here still decides the admission.
def _finished_runs() -> "_integration.FinishedRuns":
    return _integration.FinishedRuns(
        evidence=lambda root, session_id: finished_session_evidence(root, session_id),
        is_fresh=lambda evidence: finished_evidence_is_fresh(evidence),
        protected_branches=lambda root: protected_branch_names(root),
    )


def _open_run_holds(root: Path, session_id: str, cwd: Path, held: str) -> bool:
    """An untouched run cannot hold opaque commands executing elsewhere.

    Known publications and commands executing here keep the usual gates. This
    exemption grants neither workflow entry nor publication authority elsewhere.
    """
    if held != "unreadable" or is_relative_to(cwd.resolve(), root.resolve()):
        return bool(held)
    evidence = session_evidence(root, session_id)
    if evidence is None:
        return True
    from agent_continuation_mutation_state import no_mutation_evidence
    return no_mutation_evidence(root, evidence.parent.name) is not True


def publication_before_finish_reason(root: Path, *, unreadable: bool = False) -> str:
    if _publication is None:
        return f"Moru lifecycle: this session's run in {root} is still open."
    return _publication.publication_before_finish_reason(root, unreadable=unreadable)


def publishes_before_finish(tokens: list[str]) -> str:
    return _publication.publishes_before_finish(tokens) if _publication else ""


def publication_hold(
    command: str,
    depth: int = 0,
    root: Path | None = None,
    cwd: Path | None = None,
) -> str:
    if _publication is None:
        return ""
    return _publication.publication_hold(command, depth, root, cwd)


def open_run_publication_hold(command: str, root: Path | None = None, cwd: Path | None = None) -> str:
    if _publication is None:
        return ""
    return _publication.open_run_publication_hold(command, root, cwd)


def integrates_finished_worktree(
    root: Path, session_id: str, tokens: list[str], cwd: Path | None = None
) -> bool:
    if _publication is None:
        return False
    return _integration.integrates_finished_worktree(
        root, session_id, tokens, _finished_runs(), cwd
    )


def publishes_finished_work(
    root: Path, session_id: str, tokens: list[str], cwd: Path | None = None
) -> bool:
    if _publication is None:
        return False
    return _admission.publishes_finished_work(
        root, session_id, tokens, _finished_runs(), cwd
    )


def finished_publication_denial(root: Path, session_id: str, command: str, cwd: Path) -> str:
    if _publication is None:
        return "Moru lifecycle: a completed run exists for this session, but it cannot admit this publication."
    return _admission.finished_publication_denial(
        root, session_id, command, cwd, _finished_runs()
    )


def publishes_finished_command(root: Path, session_id: str, command: str, cwd: Path) -> bool:
    if _publication is None:
        return False
    return _admission.publishes_finished_command(
        root, session_id, command, cwd, _finished_runs()
    )


def _leader_read_run_reason(root: Path, evidence: Path, command: str) -> str:
    """The way out for an HQ leader, who must not be told to open a writing run."""

    launcher = shlex.quote(str(stable_launcher_path()))
    target = (
        f"--project {shlex.quote(str(root))} --rules "
        f"{shlex.quote(str(Path(__file__).resolve().parents[1]))} "
        f"--evidence {shlex.quote(str(evidence))}"
    )
    return (
        f"Active route `{command}` is read-only, so this HQ leader session cannot record or "
        "control work while that run is open. Do not start a writing run: close this one with "
        f"`{launcher} finish {target}`, or, if it cannot finish, `{launcher} cancel {target} "
        "--abandon-reason \"<reason>\"`, then retry. If the user asked for read-only work, "
        "record and hand out nothing."
    )


def _read_run_mutation_denial(
    roots: list[Path], session_id: str, kind: str, cwd: Path | None = None
) -> str | None:
    """Honor an active read contract even when isolation waives workflow entry.

    The lifecycle hooks are exempt alongside `start`, because they write run
    evidence rather than the project, and they are how a run records what it
    found, closes, or escalates. Refusing them made this refusal's own remedy
    unreachable: escalating needs `fingerprint` before `start` will accept an
    intent envelope, and ending needs `finish` or `cancel`, so a read-only run
    could neither reach a writable route nor close itself.
    """
    if kind in {"workflow_start", RUNTIME_CONTROL_KIND}:
        return None  # Reaching an authorized route, or ending this one, is the remedy.
    from workflow_effect_policy import route_minimum_effect

    for root in roots:
        evidence = session_evidence(root, session_id)
        if evidence is None:
            continue  # Existing entry policy still decides runs without evidence.
        try:
            payload = json.loads(evidence.read_text(encoding="utf-8"))
            command = str(payload.get("route", {}).get("command") or "")
            explicit = payload.get("execution_mode", {}).get("read_only")
        except (OSError, ValueError, AttributeError, TypeError):
            return "Active run evidence cannot be read; refresh workflow entry before writing."
        if explicit or route_minimum_effect(command) == "read":
            if _AUTO_START["probing"] and _AUTO_START["root"] is None:
                _AUTO_START["root"] = root
            from moru_project_leader import leader_project

            if leader_project(os.environ, cwd) == root.resolve():
                return _leader_read_run_reason(root, evidence, command)
            return (
                f"Active route `{command}` is read-only; start an authorized writable "
                "route for an approved write, e.g. `start --command <route> --request "
                f"\"<user request>\" {WORK_START_ARGS} --requested-effect local_write "
                "--approved-effect local_write` when the user's request authorizes it. "
                "This call was not verified read-only; "
                "that is not proof it changes data. For HTTP inspection, use explicit "
                "curl -q with GET/HEAD and stdout, without config/output/upload options. "
                "If the user already authorized a write, carry that exact scope into "
                "the writable route rather than asking for the same approval again. "
                "Worktree isolation does not waive the read-only contract."
            )
    return None


def is_run_local_continuation_evidence(project: Path, evidence: Path | None) -> bool:
    reader = _run_evidence_reader()
    if reader is None:
        return False
    return reader.is_run_local_continuation_evidence(project, evidence)


def record_edit_activity(root: Path, session_id: str) -> None:
    """Note that this session actually mutated files.

    This is an activity record, not gate-passing proof -- the distinction that
    matters here. Writing proof is what let an earlier version of this gate
    fabricate its own workflow entry; writing "this session edited something" is
    only what the Stop gate needs to know a missing finish is worth blocking on.
    A read-only session never gets this marker and is never blocked at Stop.
    """
    marker = project_state_dir_target(root) / SESSION_MARKER_DIR / (safe_session_id(session_id) + EDIT_ACTIVITY_SUFFIX)
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("", encoding="utf-8")
    except OSError:
        pass


def session_projects_index(session_id: str) -> Path:
    """Per-session list of every project this session edited.

    The Stop gate runs once, with one cwd, but a session can edit files in
    several projects. Without this index it only ever checks the cwd project and
    lets an edited-but-unverified project stop silently.
    """
    return global_state_dir() / SESSION_PROJECT_DIR / safe_session_id(session_id)


def record_session_project(root: Path, session_id: str) -> None:
    index = session_projects_index(session_id)
    line = str(root)
    try:
        existing = index.read_text(encoding="utf-8").splitlines()
    except OSError:
        existing = []
    if line in existing:
        return
    try:
        index.parent.mkdir(parents=True, exist_ok=True)
        with index.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def new_file_budget() -> int:
    raw = os.environ.get(runtime_setting("_NEW_FILE_BUDGET"), "").strip()
    if not raw:
        return DEFAULT_NEW_FILE_BUDGET
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_NEW_FILE_BUDGET
    return value if value >= 0 else DEFAULT_NEW_FILE_BUDGET


def write_target_path(payload: dict, cwd: Path) -> Path | None:
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    # NotebookEdit names its target `notebook_path`; every other edit tool uses
    # `file_path`. Reading only the latter made a notebook edit look like a tool
    # with no target, so it was judged by the working directory alone and could
    # rewrite a notebook inside a protected checkout from outside it.
    raw = next(
        (
            tool_input[key]
            for key in ("file_path", "notebook_path")
            if isinstance(tool_input.get(key), str)
        ),
        None,
    )
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        target = Path(raw)
    except ValueError:
        return None
    if not target.is_absolute():
        target = cwd / target
    return target


def _patch_target_paths(payload: dict, cwd: Path) -> list[tuple[Path, bool]] | None:
    """Read patch targets and whether the operation follows the final symlink."""
    body = payload.get("tool_input")
    if isinstance(body, dict):
        candidates = [body[key] for key in ("patch", "input", "command") if key in body]
        if len(candidates) != 1:
            return None
        body = candidates[0]
    if not isinstance(body, str):
        return None
    lines = body.strip().splitlines()
    if not lines or lines[0] != "*** Begin Patch" or lines[-1] != "*** End Patch":
        return None
    targets = []
    prefixes = ("*** Add File: ", "*** Update File: ", "*** Delete File: ", "*** Move to: ")
    for line in lines[1:-1]:
        prefix = next((item for item in prefixes if line.startswith(item)), None)
        if prefix:
            name = line[len(prefix):]
            if not name.strip() or "\x00" in name:
                return None
            target = Path(name)
            targets.append((target if target.is_absolute() else cwd / target,
                            prefix != "*** Delete File: "))
        elif line.startswith("*** ") and line != "*** End of File":
            return None
    return targets or None


def find_edit_project_root(payload: dict, cwd: Path) -> Path | None:
    """Resolve the project that owns the file being edited, not just the cwd.

    A session's working directory and the file it edits are often different
    projects: this gate let a whole article get rewritten in a writing workspace
    while the cwd sat in another repo, so the writing project's own `start` was
    never required and its edits were recorded against the wrong project. The
    Stop gate then asked the cwd project for a finish, found one, and allowed a
    stop that left the edited project unverified.

    The target path decides. cwd stays as the fallback for tools that report no
    file path -- and only for those. A named target that belongs to no project
    used to fall through to the working directory as well, which judged a file
    by a checkout it is not in: with the shell standing in a protected checkout,
    writing a scratch note under `/tmp` was refused for being *near* that
    repository. Once the last worktree of a session is removed the shell returns
    there, so the session could no longer write anywhere at all.

    An Edit or Write names exactly the one path it changes, so when that path is
    outside every governed project there is nothing here to protect.
    """
    target = write_target_path(payload, cwd)
    if target is not None:
        return find_project_root(target.parent)
    return find_project_root(cwd)


def is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def sprawl_state_file(root: Path, session_id: str) -> Path:
    return project_state_dir_target(root) / SESSION_MARKER_DIR / (safe_session_id(session_id) + NEW_FILE_STATE_SUFFIX)


def sprawl_ack_file(root: Path, session_id: str) -> Path:
    return project_state_dir_target(root) / SESSION_MARKER_DIR / (safe_session_id(session_id) + SPRAWL_ACK_SUFFIX)


def read_new_files(state: Path) -> list[str]:
    try:
        text = state.read_text(encoding="utf-8")
    except OSError:
        return []
    return [line for line in text.splitlines() if line.strip()]


def record_new_file(state: Path, key: str) -> None:
    try:
        state.parent.mkdir(parents=True, exist_ok=True)
        with state.open("a", encoding="utf-8") as handle:
            handle.write(key + "\n")
    except OSError:
        pass


def sprawl_deny_reason(count: int, budget: int, ack: Path, target: Path, root: Path) -> str:
    return (
        f"Moru Core proportionality gate: this task has already created {count} new "
        f"source file(s) in {root.name} (budget {budget}); creating {target.name} would exceed "
        "it. Turning a task into many files, layers, or abstractions burns tokens and review "
        "time. Collapse the change into fewer files, or -- if each new file protects a concrete "
        f"present risk -- record the per-file justification by writing it to {ack}, then retry. "
        f"Tune with {runtime_setting('_NEW_FILE_BUDGET')}."
    )


def is_initial_full_build(root: Path) -> bool:
    """True for a git work tree with no commit yet.

    Building a project from nothing creates many files by design, so the
    new-file budget stays out of the way until the first commit exists. This is
    the same signal the review-time structure check uses (no Git HEAD). A
    directory that is not a git work tree is not an initial build.
    """
    import subprocess  # lazy: only an over-budget Write ever reaches this

    def git(*args: str) -> "subprocess.CompletedProcess[str]":
        return subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, timeout=5, check=False
        )

    try:
        inside = git("rev-parse", "--is-inside-work-tree")
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            return False
        return git("rev-parse", "--verify", "--quiet", "HEAD").returncode != 0
    except (OSError, subprocess.SubprocessError):
        return False


def sprawl_deny(tool: str, payload: dict, root: Path, cwd: Path, session_id: str) -> str | None:
    """Gate 2: deny the new source file that pushes a task past its budget."""
    if tool not in NEW_FILE_TOOLS:
        return None
    budget = new_file_budget()
    if budget <= 0:
        return None
    try:
        target = write_target_path(payload, cwd)
        if target is None or target.exists():
            # No path, or editing/overwriting an existing file -- not new-file sprawl.
            return None
        if any(name in target.parts for name in (STATE_DIR, ".moru")):
            return None  # agent state (including the ack file itself) never counts
        if not is_relative_to(target, root):
            return None  # outside the project
        if target.suffix.lower() not in SOURCE_SUFFIXES:
            return None  # docs/config/content are not code sprawl

        state = sprawl_state_file(root, session_id)
        recorded = read_new_files(state)
        key = str(target)
        if sprawl_ack_file(root, session_id).exists():
            if key not in recorded:
                record_new_file(state, key)
            return None
        if key in recorded:
            return None  # idempotent retry of an already-counted file
        if len(recorded) + 1 > budget:
            if is_initial_full_build(root):
                record_new_file(state, key)
                return None  # no commit yet: a from-scratch build is not sprawl
            return sprawl_deny_reason(len(recorded), budget, sprawl_ack_file(root, session_id), target, root)
        record_new_file(state, key)
        return None
    except Exception as error:  # noqa: BLE001 - the count never blocks on its own bug
        _gate_internal_error(error, "the new-file count was skipped")
        return None


def workflow_start_target_root(tokens: list[str], effective_cwd: Path) -> Path | None:
    """The project a start hook will claim, whose policy judges that start.

    Only argv-shaped values are visible; the caller has already required the
    whole command to classify as ``workflow_start``, so a write smuggled next
    to the start keeps its own ``mutating`` verdict and never reaches here.
    """

    projects = _start_option_values(tokens, "--project")
    # argparse uses the last occurrence, including the --project=PATH spelling.
    target = effective_cwd / Path(projects[-1]).expanduser() if projects else effective_cwd
    try:
        resolved = target.resolve()
    except OSError:
        return None
    return find_project_root(resolved)


def _ungoverned_project_verdict(cwd: Path, tokens: list[str]) -> int:
    """Answer a call whose target belongs to no governed project.

    Lifted out of `decide` for the block limit. It is its own question:
    everything here is about a command that has left every governed root,
    where the gate keeps only the one thing it alone knows.
    """

    # Not an Moru Core project; never block ordinary editing.
    #
    # `-C <elsewhere>` moves the command's target out of every governed
    # root and landed here, so `git -C /tmp/other branch -D main` from a
    # governed session was silent while the same deletion spelled
    # `--git-dir=/tmp/other/.git` was asked about -- the same act, decided
    # two ways by which flag named the repository. Destroying another
    # repository is not "ordinary editing", so a session working inside a
    # compliant worktree is still asked. Only hazards, and only `ask`: a
    # session that is not in a governed project keeps this gate out of its
    # way entirely.
    session_root = find_project_root(cwd)
    if session_root is not None and worktree_policy_satisfied(session_root):
        hazard = shared_repository_hazard(
            tokens, protected_branch_names(session_root)
        )
        if hazard:
            return ask(
                "This command leaves the worktree to reach another "
                f"repository, and there it {hazard}. Allow it only if that "
                "is what you meant."
            )
    return allow()


def _isolated_checkout_verdict(
    payload: dict,
    tool: str,
    root: Path,
    cwd: Path,
    tokens: list[str] | None = None,
    syntax_is_simple: bool = False,
    governed_roots: "list[Path] | None" = None,
    cwd_roots: "list[Path] | None" = None,
    unknown_reason: str = "",
    effective_cwd: Path | None = None,
) -> int:
    """Answer a call the worktree policy has already cleared.

    Isolation is one question and workflow entry is another: this one asks
    whether the session has entered the workflow, stayed inside its file
    budget, and still holds the evidence its edit will be checkpointed
    against. Lifted out of `decide` for the block limit, and it reads as its
    own question rather than as the tail of the dispatcher.
    """

    session_id = str(payload.get("session_id") or "")
    target = write_target_path(payload, cwd)
    if target is not None:
        for governed in governed_roots or [root]:
            ticket_reason = ticketed_product_branch_denial(governed, target)
            if ticket_reason:
                verdict = deny_or_ask(ticket_reason, "ticketed_product_branch", payload,
                                      continue_on_approval=True)
                if verdict is not None:
                    return verdict
    # Every governed project, for the same reason the mutation and worktree
    # checks already use all of them: a command writing into a second project
    # is governed by that project's workflow entry too, and reading only the
    # first let the project the shell happens to sit in authorize a write
    # anywhere else.
    finish_authorized = False
    for governed in governed_roots or [root]:
        if workflow_entry_allows(governed, session_id, check_finish_on_denial=bool(unknown_reason)):
            # Not behind `syntax_is_simple`: a chain is the shape a
            # publication most often takes, and requiring a lone command let
            # `git push && echo done` through.
            held = (
                open_run_publication_hold(
                    bash_command(payload), root=governed, cwd=effective_cwd or cwd
                )
                if tool in BASH_TOOLS
                else ""
            )
            if held and _open_run_holds(governed, session_id, effective_cwd or cwd, held):
                return deny(
                    publication_before_finish_reason(
                        governed, unreadable=held == "unreadable"
                    ),
                    "publication_before_finish",
                )
            continue
        if (
            tool in BASH_TOOLS
            and publishes_finished_command(
                governed,
                session_id,
                bash_command(payload),
                effective_cwd or cwd,
            )
        ):
            finish_authorized = True
            continue
        if (
            tool in BASH_TOOLS
            and (
                _admission.has_finished_publication(
                    governed, bash_command(payload), effective_cwd or cwd
                )
                or publication_hold(
                    bash_command(payload), root=governed, cwd=effective_cwd or cwd
                )
            )
            and finished_evidence_is_fresh(finished_session_evidence(governed, session_id))
        ):
            return deny(finished_publication_denial(
                governed, session_id, bash_command(payload), effective_cwd or cwd),
                "publication_after_finish_mismatch")
        after_finish = bool(unknown_reason) and finished_evidence_is_fresh(
            finished_session_evidence(governed, session_id)
        )
        if after_finish and unknown_reason == INTERPRETER_REASON and os.environ.get("MORU_SUB_RUN_EVIDENCE"):
            # The generic script remedy suggests starting over in this checkout.
            # A worker has one immutable HQ binding. Keep the runtime's deny/ask decision below.
            recovery = (
                "Moru command effect: unknown. This project script has no verified effect contract. "
                "Keep the finished HQ run closed. Do not retry or start another workflow here. "
                "Return the pending action to the lead. For an upload, only with explicit owner approval "
                "for the exact repo, app, destination and build, request a separate HQ release run "
                "(--command release, requested and approved external_write) in a fresh isolated worktree. "
                "Preserve the original checkout and artifacts. Verify the revision, artifact and target "
                "before execution. A commit receipt grants no upload authority."
            )
        elif unknown_reason:
            recovery = unknown_recovery(unknown_reason, after_finish=after_finish)
        if unknown_reason and runtime_name() != "codex":
            return deny_or_ask(recovery
                               + governed_because(governed, cwd_roots),
                               "unreadable_command_effect", payload)
        if unknown_reason and after_finish:
            return deny(recovery
                        + governed_because(governed, cwd_roots), "unreadable_command_effect")
        publishes = tool in BASH_TOOLS and publication_hold(
            bash_command(payload), root=governed, cwd=effective_cwd or cwd
        ) == "publishes"
        # Missing workflow entry is repaired by a scoped start, not by an
        # operator exception for the parser. Native execution permissions still
        # decide the unchanged command after that entry succeeds.
        detail = " " + unknown_recovery(unknown_reason) if unknown_reason else ""
        return entry_denial(governed, session_id, tool, cwd_roots, (
            " This command publishes: when the user's request authorizes it, start "
            "that run with --approved-effect external_write so its finish admits it."
            if publishes else ""
        ) + detail, payload=payload)
    if finish_authorized:
        return _approve(
            "This is a publication command that a successful finish "
            f"authorized for this session{_admission.cross_checkout_note()}."
        )
    return _entered_mutation_verdict(payload, tool, root, cwd, session_id)


def _entered_mutation_verdict(
    payload: dict, tool: str, root: Path, cwd: Path, session_id: str,
) -> int:
    """Recheck the live claim before checkpointing an admitted mutation."""
    from claude_pretool_guard_layers import run_optional_denial, should_skip_optional_sprawl

    sprawl_reason = (
        None
        if should_skip_optional_sprawl(root)
        else run_optional_denial(
            "file_sprawl_budget",
            lambda: sprawl_deny(tool, payload, root, cwd, session_id),
            on_error=_gate_internal_error,
        )
    )
    if sprawl_reason:
        return deny(sprawl_reason, "file_sprawl_budget")
    # A missing adapter module is a broken install, not a policy violation. This
    # gate promises never to fail to load; denying every edit because an import
    # failed breaks that promise and removes the means of repairing the install.
    evidence = session_evidence(root, session_id)
    if evidence is None:
        # The active claim can disappear between the workflow-entry check and
        # the mutation checkpoint. Do not turn that registry race into an
        # uncheckpointed edit.
        return entry_denial(root, session_id, tool, payload=payload)
    if (
        runtime_name() == "claude"
        and tool in EDIT_TOOLS
        and is_run_local_continuation_evidence(root, evidence)
    ):
        adapter = continuation_adapter()
        if adapter is not None:
            continuation_reason = adapter.pre_mutation(
                payload, root=root, cwd=cwd, session_id=session_id
            )
            if continuation_reason:
                return deny(continuation_reason, "continuation_pre_mutation")
    if not _subagent_call(payload):
        record_edit_activity(root, session_id)
        record_session_project(root, session_id)
    return allow()


def _subagent_call(payload: dict) -> bool:
    """Whether a subagent, not the session's main thread, made this call.

    Claude Code sends a subagent's tool calls with the parent's session id and
    adds ``agent_id``. Indexing them under that session made the parent's Stop
    hook treat each worker's worktree as its own edited project: it marked the
    workers' runs interrupted and demanded a finish for them. A worker closes
    its own run; the parent's index holds only what the parent edited.
    """

    agent_id = payload.get("agent_id")
    return isinstance(agent_id, str) and bool(agent_id.strip())


def _is_one_of(root: Path, others: "list[Path] | None") -> bool:
    """Whether this is one of those directories, through a symlinked path.

    `/var` and `/private/var` name one directory on this platform, and the
    project root a command resolves to is not always spelled the way the
    governed-root scan spelled it. Comparing the spellings said two names for
    the same checkout were two different projects.
    """

    for other in others or []:
        if root == other:
            return True
        try:
            if root.resolve() == other.resolve():
                return True
        except OSError:
            continue
    return False


def _project_needing_its_own_entry(
    payload: dict,
    tool: str,
    roots: list[Path],
    cwd_roots: "list[Path] | None",
    tokens: list[str] | None,
    *,
    syntax_is_simple: bool,
) -> "Path | None":
    """A project this command writes into that has not had its own ``start``.

    Only projects the command reaches into, never the one it runs in: that one
    is the subject of the verdict being qualified, and re-asking it here would
    answer with the wrong gate.
    """

    session_id = str(payload.get("session_id") or "")
    for candidate in roots:
        if _is_one_of(candidate, cwd_roots):
            continue
        if workflow_entry_allows(candidate, session_id):
            continue
        # A successful finish authorizes the ordinary Git command that
        # publishes it, including into a root the session is not standing in.
        if (
            tool in BASH_TOOLS
            and syntax_is_simple
            and publishes_finished_work(candidate, session_id, tokens or [])
        ):
            continue
        return candidate
    return None


def _worktree_policy_verdict(
    payload: dict,
    tool: str,
    root: Path,
    roots: list[Path],
    tokens: list[str],
    command_cwd: Path,
    worktree_reason: str,
    *,
    syntax_is_simple: bool,
    cwd_roots: "list[Path] | None" = None,
) -> int | None:
    """Answer a call that a governed root refuses, once one of them does.

    Lifted out of `decide`, which had grown to 199 lines against a 120-line
    limit and was most of one branch. The branch decides one question --
    whether a refusing root leaves the caller anywhere else to work -- and
    reads better as the answer to that question than as the middle of the
    function that dispatches every tool.
    """

    # Reaching a protected checkout from outside it is a different act from
    # standing in one. A session with a worktree that names the protected
    # checkout has somewhere else to be, and the remedy is deterministic --
    # work there -- which is what `deny` is for. A session whose shell is
    # simply in the protected checkout has nowhere else to run, so a refusal
    # leaves no route and the operator is asked instead.
    cwd_root = find_project_root(command_cwd) if tool in BASH_TOOLS else None
    denying = [candidate for candidate in roots if worktree_denial(candidate)]
    defaulted = all(declared_worktree_policy(found) is None for found in denying)
    # Standing in the protected checkout, and only there. Two other shapes
    # keep their refusal because each has a deterministic remedy, which is
    # what `deny` is for:
    #
    #   - reaching in from somewhere else. A session with a worktree that
    #     names the protected checkout has another place to work, and the
    #     remedy is to work there.
    #   - a linked worktree sitting on a protected branch. The remedy is to
    #     leave the branch, and the checkout is not the problem.
    standing_in_the_protected_checkout = (
        bool(denying)
        and all(candidate == cwd_root for candidate in denying)
        and (cwd_root / ".git").is_dir()
    )
    if standing_in_the_protected_checkout and _requests_main_checkout_override(tokens):
        if defaulted:
            return None  # See the landing below: the run-entry checks decide.
        return ask(
            "The command explicitly requests the documented main-checkout exception. "
            "Defer that exceptional write to the runtime's native permission review.",
            tokens=tokens,
        )
    # Text the shell computes is text this gate cannot read, and a prompt
    # cannot describe what it would do. `eval $(echo rm -rf build)` parses
    # as a simple command line and says nothing about the command that
    # actually runs, so it keeps the refusal rather than becoming a question
    # the operator has no way to answer.
    readable = tool in BASH_TOOLS and not has_unresolvable_expansion(
        bash_command(payload)
    )
    landing = (
        protected_checkout_verdict(tokens, protected_branch_names(root), command_cwd)
        if readable
        and syntax_is_simple
        and standing_in_the_protected_checkout
        else ""
    )
    # Ordinary non-Git commands defer to the runtime because a build or test
    # may be read-only. A single `touch` has a known write target, so it must
    # not author a file in the protected checkout merely because it is not Git.
    if landing == "defer" and len(tokens) == 2 and tokens[0] == "touch":
        landing = ""
    # An opaque local runner is not a proven source write. Keep the same native
    # permission deferral as a declared protected checkout; falling through
    # here demanded a start which itself could not bind to this checkout.
    # Known writes and Git administration still need their ordinary entry.
    local_runner = (
        landing == "defer"
        and Path(tokens[0]).name not in {"git", "gh"}
        and command_effect(tokens, True, "mutating")[1] == INTERPRETER_REASON
    )
    if landing and defaulted and not local_runner:
        return None
    # A landing that lets the command through speaks for the protected
    # checkout, and only for it. The same command can write into a second
    # governed project, and that project's workflow entry is a separate
    # question this branch skipped entirely: the operator was asked about the
    # checkout the command does not touch, while the project it does touch was
    # never asked. Run from that project's own directory the identical write
    # was denied, so where the shell sat decided the verdict.
    if landing in {"allow", "defer", "ask"}:
        unentered = _project_needing_its_own_entry(
            payload, tool, roots, cwd_roots, tokens, syntax_is_simple=syntax_is_simple
        )
        if unentered is not None:
            return entry_denial(
                unentered, str(payload.get("session_id") or ""), tool, cwd_roots, payload=payload
            )
    # The routine tier answers for the checkout, and publishing asks a second
    # question it never asked: whether anything has attested the work. Reaching
    # here with an open run means no gate ledger is closed, exactly as in the
    # isolated-checkout branch, which never saw this command because this
    # function returns first.
    held = (
        open_run_publication_hold(bash_command(payload), root=root, cwd=command_cwd)
        if landing in {"allow", "defer", "ask"} and tool in BASH_TOOLS
        else ""
    )
    if held:
        session_id = str(payload.get("session_id") or "")
        open_run = next(
            (
                candidate
                for candidate in (roots or [root])
                if workflow_entry_allows(candidate, session_id)
                and _open_run_holds(candidate, session_id, command_cwd, held)
            ),
            None,
        )
        if open_run is not None:
            return deny(
                publication_before_finish_reason(
                    open_run, unreadable=held == "unreadable"
                ),
                "publication_before_finish",
            )
    if landing and deletes_protected_remote_branch(tokens, protected_branch_names(root)):
        return _protected_remote_deletion_ask()
    # A push leaves this machine, so it is not local reference maintenance.
    # Only this session's verified finish answers for it; otherwise the user
    # does. Deleting an unprotected topic branch keeps its routine approval.
    if (
        landing == "allow"
        and git_subcommand(tokens)[0] == "push"
        and not _is_git_deletion(tokens)
        and not publishes_finished_work(
            root, str(payload.get("session_id") or ""), tokens, command_cwd
        )
    ):
        return ask(
            "This publishes commits from the protected checkout, and this session "
            "has no finished Moru run that covers them. Allow it only if you asked "
            "for this push.",
            tokens=tokens,
        )
    if landing == "allow":
        return _approve(
            "This authors nothing in the protected checkout: it moves or "
            "removes references that already exist."
        )
    if landing == "defer":
        return allow()
    if landing == "ask":
        return ask(
            "This writes a commit into the protected checkout, discards "
            "uncommitted work there, or reaches shared state. Allow it only "
            "if that is what you meant.",
            tokens=tokens,
        )
    # In Codex, unparsed syntax cannot grant a main-checkout exception. The
    # agent has an isolation remedy; an additional human answer only duplicated
    # native permission review and could conceal the unresolved boundary.
    reason = _worktree_reason_naming_its_cause(
        roots,
        worktree_reason,
        is_bash=tool in BASH_TOOLS,
        standing_in_the_protected_checkout=standing_in_the_protected_checkout,
        readable=readable,
        syntax_is_simple=syntax_is_simple,
        payload=payload,
        tokens=tokens,
        command_cwd=command_cwd,
    )
    reason += _sibling_run_sentence(root, str(payload.get("session_id") or ""))
    if runtime_name() == "codex":
        return deny(reason, "worktree_isolation")
    unreadable = tool in BASH_TOOLS and not (syntax_is_simple and readable)
    if unreadable and defaulted:
        return None
    return deny_or_ask(
        reason, "unreadable_command_effect" if unreadable else "worktree_isolation", payload
    )


def _user_approved_main_checkout_write(payload: dict, tokens: list[str]) -> bool:
    """A readable, non-publishing Bash line that carries the override prefix.

    A Codex session asked the user whether to save a draft in the writing
    folder, the user allowed it, and the gate refused anyway: the override was
    honoured only from inside the checkout and only for isolation, so the
    missing-run check still denied it and the agent told the user it could
    not be done. The user's approval is the exception; the runtime's own
    permission prompt carries it. Publication and text the gate cannot read
    keep their own checks.
    """

    if not _requests_main_checkout_override(tokens):
        return False
    command = bash_command(payload)
    return not has_unresolvable_expansion(command) and not publishes_before_finish(tokens)


def _requests_main_checkout_override(tokens: list[str]) -> bool:
    """Recognize the exact documented override only in the assignment prefix."""

    expected = f"{MAIN_CHECKOUT_OVERRIDE_ENV}=1"
    for token in tokens:
        if "=" not in token or token.startswith("-"):
            return False
        if token == expected:
            return True
    return False


def _protected_path_named(
    payload: dict, tokens: list[str], cwd: Path, root: Path
) -> str:
    """The path this command names inside `root`, or "" when none can be shown.

    An edit names its target outright. A Bash line names it among its arguments,
    and the one that matters is the one the gate found inside the protected
    checkout -- not necessarily the operand a reader would call the target, since
    a path is read wherever it appears, a `sed` expression included. Reporting
    the path the gate actually acted on is what makes the two distinguishable.

    Only the denial path calls this, so the second pass over the arguments costs
    nothing on any call that is allowed.
    """

    target = write_target_path(payload, cwd)
    if target is not None:
        return str(target)
    source_indices = read_only_path_token_indices(tokens)
    # The command word is dropped. `path_arguments` reads a bare word as a
    # possible relative target, which is right for finding roots -- `sed x note`
    # may create `note` -- but the word in slot zero is the program being run.
    # Keeping it made `python3 scripts/x.py` report `<checkout>/python3`, a file
    # that does not exist, as the path putting the command in the checkout.
    candidates = [
        token
        for index, token in enumerate(tokens)
        if index and index not in source_indices
    ]
    # The first owned candidate, in the order the roots were discovered in. No
    # preference is applied among them: a rule that favoured a spelling with a
    # separator picked the `s/a/b/` out of `sed -i s/a/b/ note.md` over the file
    # being written, which is the confusion this sentence exists to end. What
    # the gate matched first is what put the command here, and the sentence
    # around it already says a path is read wherever it appears.
    for path in path_arguments(candidates):
        absolute = path if path.is_absolute() else cwd / path
        try:
            owner = _owning_project(absolute)
        except UnresolvableTarget:
            continue
        if owner == root:
            return str(absolute)
    return ""


def _first_unread_step(tokens: list[str]) -> str:
    """The program of the first compound step that is not a recognised read.

    Empty when the line cannot be split into plain steps (a write redirection,
    for one), or when every step reads -- the generic sentence then stands.
    """

    segments = command_segments(tokens) if tokens else None
    if not segments or len(segments) < 2:
        return ""
    for segment in segments:
        command = shell_keyword_command(segment)
        if command and simple_command_kind(command) != "read_only":
            name = Path(command[0]).name
            # `git` alone could not tell `git show` from `git patch-id`; the
            # agent then dropped the whole pipeline instead of the one step.
            if name in {"git", "gh"}:
                word = next((arg for arg in command[1:] if not arg.startswith("-")), "")
                if word.replace("-", "").isalnum():
                    return f"{name} {word}"
            return name
    return ""


def _worktree_reason_naming_its_cause(
    roots: list[Path],
    fallback: str | None,
    *,
    is_bash: bool,
    standing_in_the_protected_checkout: bool,
    readable: bool,
    syntax_is_simple: bool,
    payload: dict,
    tokens: list[str],
    command_cwd: Path,
) -> str:
    """Rebuild the refusal so it says which of its four conditions fired.

    All four end here and every one of them printed the same sentence, whose
    remedy -- go work in a linked worktree -- only fits the last two. A reader
    already standing in a worktree, refused because their line was a pipeline,
    read that remedy, concluded the gate had blocked something else, and went
    looking for the cause in the wrong place. Twice, in one session, by the
    agent maintaining this file.

    The verdict does not move. Only the sentence that explains it does.
    """

    if is_bash and not syntax_is_simple and "\n" in bash_command(payload) and "<<" in bash_command(payload):
        return (
            f"Moru worktree gate: command syntax unresolved for {', '.join(str(root) for root in roots)}. "
            "Multiline heredoc input is unsupported by the command parser. "
            "This is not evidence of a write into the named repository. "
            "Next: save the literal input with the file-edit tool inside the authorized task scope, "
            "then run the command with `< input-file` from the explicit task directory. "
            # Followed literally with an interpreter, this remedy was unresolved
            # again: the redirect fixes the syntax, not an unclassified program.
            "That clears the syntax only: a program the gate does not classify, such as "
            "`python3`, stays unresolved and goes to the runtime's permission prompt. "
            "Keep the existing run and authority; changing worktrees or requesting broader permission "
            "does not resolve this syntax limitation."
        )
    if is_bash and not syntax_is_simple:
        cause = UNREADABLE_SYNTAX
    elif is_bash and not readable:
        cause = COMPUTED_TEXT
    elif is_bash and standing_in_the_protected_checkout:
        cause = AUTHORING_GIT
    else:
        # An Edit or a Write, or a Bash command reaching in from outside: in
        # every one of them the target path is what put this here.
        cause = NAMED_TARGET
    # A line that chained a workflow start with something else is refused for
    # the chaining, and the remedy for that is to unchain it. Sending the
    # reader to a worktree instead was advice about a different problem, and
    # the one session that followed it spent three more calls before it found
    # the semicolon.
    remedy = (
        CHAINED_START_REMEDY
        if cause == UNREADABLE_SYNTAX and contains_workflow_start(tokens)
        else ""
    )
    unread_step = ""
    if cause == UNREADABLE_SYNTAX and not remedy:
        unread_step = _first_unread_step(tokens)
        if unread_step:
            cause = UNREAD_STEP
    if is_bash and cause == NAMED_TARGET:
        remedy = (
            "Next: a protected path reference can be an input, executable, or write target. "
            "For a lookup, use a recognized reader on that path. For a task-local command, "
            "run it directly in the bound task directory without the wrapper. "
            "For a write, target the authorized worktree path."
        )
    reason = next(
        (
            refusal
            for refusal in (
                worktree_denial(
                    root,
                    cause,
                    _protected_path_named(payload, tokens, command_cwd, root)
                    if cause == NAMED_TARGET
                    else unread_step,
                    remedy=remedy,
                )
                for root in roots
            )
            if refusal
        ),
        None,
    )
    # The policy can only have loosened between the two reads -- an override set
    # mid-command, say -- and a refusal with no reason left to give is still a
    # refusal, so the original stands.
    return reason or (fallback or "")


def bash_governed_roots(
    tokens: list[str], *cwds: Path, command: str = ""
) -> list[Path]:
    """Every protected project this command runs in or writes into.

    Taking the first root and stopping let a session inside a linked worktree
    write into the protected main checkout by naming it: the worktree is a
    project, it answers the worktree policy, and the named target was never
    reached. A command is governed by all of them, so each is returned and the
    caller denies if any one denies.

    Callers supply the directory where the command actually executes. A
    recognised `cd <worktree> && ...` prefix must not keep the launch checkout
    as a fictitious write target; explicit paths back into that checkout are
    still discovered below and remain denied.
    """

    roots: list[Path] = []
    for cwd in cwds:
        root = find_project_root(cwd)
        if root is not None and root not in roots:
            roots.append(root)
    for cwd in cwds:
        for root in bash_target_project_roots(tokens, cwd):
            if root not in roots:
                roots.append(root)
    # A command that could not be tokenised leaves no arguments to inspect, so
    # its raw text is read for absolute paths instead. Without this a heredoc
    # or a substitution carried its `cd <protected>` prefix past the gate.
    if not tokens and command:
        for path in raw_path_arguments(command):
            try:
                root = _owning_project(path)
            except UnresolvableTarget:
                for unclaimable in _unclaimable_command_roots():
                    if unclaimable not in roots:
                        roots.append(unclaimable)
                continue
            if root is not None and root not in roots:
                roots.append(root)
    # When the shell will compute text this module cannot reproduce, no reading
    # of that text locates the command. Enumerating spellings has no last move
    # -- a quoted space, an escaped space, `${VAR%/}`, `$(echo ...)` each
    # arrived after the previous was closed -- so the question becomes whether
    # the targets can be claimed at all. They cannot, and the session's own
    # declared project is the checkout such a command is most able to reach.
    if command and has_unresolvable_expansion(command):
        for root in _unclaimable_command_roots():
            if root not in roots:
                roots.append(root)
    return roots


def _git_effective_cwd(tokens: list[str], cwd: Path) -> Path:
    """Resolve Git's global ``-C`` options without running Git.

    Claude commonly stays launched in the protected checkout and runs
    ``git -C <linked-worktree> ...``. Judging that command by the launch cwd
    denies the isolated work it names. Multiple ``-C`` options are relative to
    the result of the previous one, matching Git's own command-line contract.
    Unknown global syntax stays at the conservative cwd and is already turned
    into a hazard by ``git_subcommand``.
    """

    if not tokens or Path(tokens[0]).name != "git":
        return cwd
    subcommand, arguments = git_subcommand(tokens)
    if subcommand is None:
        return cwd
    subcommand_index = len(tokens) - len(arguments) - 1
    resolved = cwd
    index = 1
    while index < subcommand_index:
        token = tokens[index]
        raw = ""
        if token == "-C" and index + 1 < subcommand_index:
            raw = tokens[index + 1]
            index += 2
        elif token.startswith("-C="):
            raw = token.split("=", 1)[1]
            index += 1
        else:
            index += 1
            continue
        if not raw:
            continue
        target = Path(raw).expanduser()
        if not target.is_absolute():
            target = resolved / target
        try:
            resolved = target.resolve()
        except OSError:
            resolved = target
    return resolved


def _ordinary_git_invocation(tokens: list[str]) -> bool:
    subcommand, _arguments = git_subcommand(tokens)
    return subcommand in ORDINARY_GIT_SUBCOMMANDS


def _declared_project_root() -> Path | None:
    """The project the runtime says this session belongs to."""

    declared = os.environ.get(
        "CLAUDE_PROJECT_DIR" if runtime_name() == "claude" else "CODEX_PROJECT_DIR",
        "",
    ).strip()
    if not declared:
        return None
    try:
        return find_project_root(Path(declared).expanduser().resolve())
    except OSError:
        return None


def _unclaimable_command_roots() -> list[Path]:
    """Every protected checkout an unlocatable command could reach.

    Naming only the declared project answered for a session working inside a
    linked worktree, which its own policy permits, and stopped there -- so a
    command whose target could not be read was cleared by the one checkout that
    was never at risk. A linked worktree and the main checkout it branched from
    are the same repository, and the main checkout is the protected one, so an
    unlocatable command is judged against both.
    """

    roots: list[Path] = []
    declared = _declared_project_root()
    if declared is not None:
        roots.append(declared)
    for root in list(roots):
        main = _main_checkout_for(root)
        if main is not None and main not in roots:
            roots.append(main)
    return roots


def _main_checkout_for(root: Path) -> Path | None:
    """The repository's main checkout, given any of its worktrees.

    `git rev-parse` answers this when it can run, but it cannot when the
    worktree's admin directory is missing -- and a worktree that git refuses to
    describe is precisely the one whose main checkout still needs protecting.
    The `.git` file states the link in text, so it is read directly when the
    command gives no answer.
    """

    common = git_common_dir(root)
    if common is not None:
        try:
            return find_project_root(common.parent.resolve())
        except OSError:
            return None
    marker = root / ".git"
    try:
        link = marker.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return None
    if not link.startswith("gitdir:"):
        return None
    gitdir = link.split(":", 1)[1].strip()
    separator = "/.git/worktrees/"
    if separator not in gitdir:
        return None
    candidate = Path(gitdir.split(separator, 1)[0])
    if not candidate.is_absolute():
        candidate = (root / candidate).resolve()
    try:
        return find_project_root(candidate.resolve())
    except OSError:
        return None


def bash_target_project_roots(tokens: list[str], cwd: Path) -> list[Path]:
    """Protected projects named by the command's own path arguments.

    A trusted plain `cp` only reads from every operand but its last, so those
    exact token positions name no target. Dropping them is what lets a linked
    worktree be seeded with the gitignored local files the main checkout alone
    holds -- the move this gate's own denial message asks for, and one no other
    source can supply, since an ignored file is not in the object store. The
    destination and any identical spelling in a later segment are still judged.

    The same reader now answers for the other operands a command's own text
    proves it only reads: `gh pr create --body-file <path>` and the Moru
    installer's `--target` under `--dry-run` or `--check`. Both were read as
    writing into the project they named, so writing a PR body inside the
    worktree being published, and checking another project's hooks without
    touching them, were each refused as a write.
    """

    source_indices = read_only_path_token_indices(tokens, cwd)
    targets = [
        token for index, token in enumerate(tokens) if index not in source_indices
    ]
    roots: list[Path] = []
    for path in path_arguments(targets):
        try:
            root = _owning_project(path if path.is_absolute() else cwd / path)
        except UnresolvableTarget:
            # Cannot answer where this writes, so it is judged like text the
            # shell computes rather than skipped into an allow.
            for unclaimable in _unclaimable_command_roots():
                if unclaimable not in roots:
                    roots.append(unclaimable)
            continue
        if root is not None and root not in roots:
            roots.append(root)
    workspace = _checkout_rename_workspace_root(tokens, cwd)
    if workspace is not None:
        roots = [root for root in roots if root != workspace]
    return roots


def _checkout_rename_workspace_root(tokens: list[str], cwd: Path) -> Path | None:
    """An exact sibling checkout rename belongs to its source repository."""

    if len(tokens) != 3 or tokens[0] != "mv":
        return None
    source = Path(tokens[1]).expanduser()
    destination = Path(tokens[2]).expanduser()
    source = source if source.is_absolute() else cwd / source
    destination = destination if destination.is_absolute() else cwd / destination
    try:
        if source.is_symlink() or os.path.lexists(destination):
            return None
        source = source.resolve()
        destination = destination.resolve()
        workspace = source.parent
        if (
            not source.is_dir()
            or not (source / ".git").exists()
            or source == destination
            or destination.parent != workspace
            or find_project_root(source) != source
            or find_project_root(workspace) != workspace
            or (workspace / ".git").exists()
        ):
            return None
        return workspace
    except (OSError, ValueError):
        return None


class UnresolvableTarget(Exception):
    """A named target the filesystem refused to answer questions about."""


def _owning_project(path: Path) -> Path | None:
    """The project owning a named path, or a refusal to say.

    A path too long for the filesystem, or one carrying a null byte, made
    `resolve` and `exists` raise. Those errors escaped to `main`, whose whole
    job is to fail open, so a crafted target turned a crash into an allow --
    the one direction this gate must never move in. Raising a distinct error
    lets the caller treat "cannot answer" as "cannot claim the target", which
    is the same reading it already gives to text the shell computes.
    """

    try:
        candidate = resolve_target(path)
        if candidate is None:
            # A symlink loop has no location, whatever the interpreter says.
            raise UnresolvableTarget(str(path)[:64])
        while not _target_is_present(candidate) and candidate != candidate.parent:
            candidate = candidate.parent
    except (OSError, ValueError) as error:
        raise UnresolvableTarget(str(path)[:64]) from error
    return find_project_root(candidate)


def _target_is_present(candidate: Path) -> bool:
    """Whether this path is there, refusing to guess when asking is an error.

    `Path.exists` answers False both for "not there" and for "the filesystem
    would not say", and the two mean opposite things here. A component longer
    than the filesystem accepts therefore read as an ordinary absent file, the
    walk above stepped up to its parent, and the refusal this reader exists to
    surface became a confident claim about where the command writes. Which of
    the two it is depended on the interpreter as well: `exists` used to let the
    null-byte and over-long spellings through, and each release that catches
    one more of them silently removes a check here. `os.lstat` reports absence
    and refusal apart, so neither reading is left to the caller's version.
    """

    try:
        os.lstat(candidate)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except (OSError, ValueError) as error:
        raise UnresolvableTarget(str(candidate)[:64]) from error
    return True



def worktree_policy_satisfied(root: Path) -> bool:
    """Whether this checkout has already proved its isolation.

    A repository declares that every task runs in its own linked worktree so
    two tasks cannot collide in one checkout. Where that policy is declared and
    this root is a compliant worktree, the isolation the gate exists to protect
    is already in place, and the run-evidence check below has nothing left to
    add.

    Requiring both made the policy unusable: a compliant worktree still could
    not be written to until preflight evidence existed, so the cheapest way to
    get work done was to turn the whole gate off -- taking the protection with
    it. The waiver is earned by the declared policy, never by its absence: a
    repository that declares nothing has proved nothing, and still needs the
    run. The isolation default a governed repository receives without a
    policy file is therefore not a declaration and earns no waiver.
    """

    return declared_worktree_policy(root) is not None and worktree_denial(root) is None


def protected_branch_names(root: Path) -> frozenset[str] | None:
    """The branches this project protects, or `None` when that cannot be read."""

    policy = worktree_policy(root)
    if not policy:
        return None
    names = policy.get("protected_branches")
    if not isinstance(names, list):
        return None
    return frozenset(str(name) for name in names)


class _CallScope(NamedTuple):
    """What this call is, and which projects it touches.

    `bash_kind` is empty for an Edit or a Write, which have no command line.
    `roots` is every governed project the call reaches, `cwd_roots` only the
    ones it runs in; keeping them apart is what lets a verdict say whether a
    project is in it because the shell is there or because a path put it there.
    """

    bash_kind: str
    tokens: list[str]
    syntax_is_simple: bool
    command_cwd: Path
    effective_cwd: Path
    roots: "list[Path]"
    cwd_roots: "list[Path]"
    unknown_reason: str = ""

    @property
    def root(self) -> "Path | None":
        return self.roots[0] if self.roots else None


# A Bash line that only runs a scratch helper script; see _call_scope.
SCRATCH_SCRIPT_KIND = "scratch_script"
MERGED_WORKTREE_REMOVAL_KIND = "merged_worktree_removal"


def _call_scope(payload: dict, tool: str, cwd: Path) -> _CallScope:
    """Read the call once, so every verdict below reads the same answer."""

    if tool in PATCH_TOOLS:
        targets = _patch_target_paths(payload, cwd)
        if targets is not None:
            roots = _edit_target_roots(targets)
            return _CallScope("", [], True, cwd, cwd, roots, list(roots))
    if tool not in BASH_TOOLS:
        target = write_target_path(payload, cwd) if tool not in PATCH_TOOLS else None
        if target is not None:
            found = _edit_target_roots([(target, True)])
        else:
            # Unreadable targets cannot prove a scratch-only effect.
            root = find_project_root(cwd)
            found = [root] if root is not None else []
        return _CallScope("", [], True, cwd, cwd, found, list(found))
    effective_cwd, tokens, syntax_is_simple = bash_invocation(payload, cwd)
    command_cwd = _git_effective_cwd(tokens, effective_cwd)
    command = bash_command(payload)
    # Judged on the text as typed: the leader proof is stricter than the
    # tokeniser and reads its own here-document or pipe.
    typed = (payload.get("tool_input") or {}).get("command")
    hq_cwd = Path(payload["cwd"]) if payload.get("cwd") else None
    hq_effect = hq_lead_effect(typed, cwd=hq_cwd) if isinstance(typed, str) and not _BROKEN_INSTALL else None
    if hq_effect is not None:
        kind, project = hq_effect
        cwd_root = find_project_root(cwd)
        roots = list(dict.fromkeys(root for root in (project, cwd_root) if root is not None))
        return _CallScope(kind, tokens, True, command_cwd, effective_cwd, roots, [cwd_root] if cwd_root else [])
    kind, detail = command_effect(tokens, syntax_is_simple, bash_command_kind(tokens, syntax_is_simple, effective_cwd))
    if syntax_is_simple and merged_worktree_removal(tokens, effective_cwd, run_cwd=cwd, session={
            "runtime": runtime_name(), "session_id": str(payload.get("session_id") or "")}):
        kind = "bootstrap" if {"-f", "--force"}.intersection(tokens) else MERGED_WORKTREE_REMOVAL_KIND
        detail = ""
    # What stays after proven scratch writes decides: `cat > <scratch>/x` followed
    # by a read is that read, and a program of unknown effect stays unknown.
    # Read as typed: `command` has already lost the text a saved script would run.
    if kind == "mutating" and isinstance(typed, str) and not _BROKEN_INSTALL:
        from claude_scratch_effect import effect_beyond_scratch

        kind, detail = effect_beyond_scratch(typed, cwd) or (kind, detail)
    # A helper script kept in the session scratchpad lands in no project, so
    # running it needs no run in any project -- unless the line visibly
    # reaches one (an argument, assignment or redirect), which keeps its verdict.
    if kind in {"mutating", "unknown"} and scratch_script_command(
        command, find_project_root(cwd) or cwd, cwd, find_project_root
    ):
        kind, detail = SCRATCH_SCRIPT_KIND, ""
    # A single absolute `touch` operand, or a plain `cp`'s absolute last
    # operand, is the complete write target; a copy's sources are only read.
    # The launcher checkout is only where the command was issued, not a
    # target. Resolve both the parent and final path before dropping that
    # checkout so a symlink into a protected project still keeps its owner
    # governed. A path first held in a shell variable is read the same way
    # once each `$NAME` is replaced by its literal value.
    if kind in {"mutating", "unknown"}:
        if syntax_is_simple:
            target = _single_write_target(tokens) if kind == "mutating" else None
            targets = [target] if target is not None else None
        else:
            target = _single_heredoc_write_target(tokens) if kind == "mutating" else None
            targets = [target] if target is not None else _assigned_write_targets(command, tokens)
        if targets:
            try:
                for target in targets:
                    target.parent.resolve(strict=True)
                    target.resolve(strict=False)
            except (OSError, ValueError, RuntimeError):
                pass
            else:
                target_roots = _edit_target_roots([(target, True) for target in targets])
                return _CallScope("mutating", tokens, True, command_cwd, effective_cwd,
                                  target_roots, list(target_roots))
    named = bash_governed_roots(tokens, command_cwd, command=command)
    governed = _governed_only(named, command, cwd)
    roots = governed
    # A checkout `git worktree remove` deletes was judged by the removal guard
    # before any verdict; it needs no run of its own, which would block it.
    removed = {target.resolve() for target in worktree_removal_targets(tokens, effective_cwd)}
    if removed:
        roots = [root for root in roots if root.resolve() not in removed]
    # Reuse this command's scratch classification, before removal filtering.
    # A preceding cd or Git -C may put the launch checkout outside that set.
    current = find_project_root(command_cwd)
    launch = current if command_cwd == cwd else find_project_root(cwd)
    cwd_roots = [owner for owner in (current, launch) if owner is not None]
    if all(owner in named for owner in cwd_roots):
        cwd_roots = [owner for owner in cwd_roots if owner in governed]
    else:
        cwd_roots = _governed_only(cwd_roots, command, cwd)
    return _CallScope(
        kind,
        tokens,
        syntax_is_simple,
        command_cwd,
        effective_cwd,
        roots,
        cwd_roots,
        detail if kind == "unknown" else "",
    )


# `cp` options that keep the copy a plain write at its last operand. `-l` and
# `-s` link instead of copying, so a later write through the copy would reach
# a source inside a project; `-t` and long options can name the destination
# elsewhere. Any of them leaves the command's ordinary verdict in place.
COPY_FLAG_LETTERS = frozenset("acfHiLnpPrRvX")


def _single_heredoc_write_target(tokens: list[str]) -> "Path | None":
    """The one absolute path `cat > /abs/path` or `cat >> /abs/path` writes, else None."""
    if len(tokens) == 3 and Path(tokens[0]).name == "cat" and tokens[1] in {">", ">>"}:
        target = Path(tokens[2])
        return target if target.is_absolute() else None
    return None


def _single_write_target(tokens: list[str]) -> "Path | None":
    """The one absolute path `touch`, `mkdir [-p]` or `cp ... <dest>` writes, else None.

    A user's screen recording copied into the session scratchpad was refused
    as an unverified write to the project the command ran from, though no
    project file was touched; this lets the destination decide instead.
    """

    from claude_archive_paths import archive_operands

    archive = archive_operands(tokens)
    if archive is not None:
        target = Path(tokens[archive[1]]).expanduser()
        return target if target.is_absolute() else None
    if len(tokens) == 2 and tokens[0] == "touch":
        operands = tokens[1:]
    elif tokens[:1] == ["mkdir"] and len([t for t in tokens[1:] if t != "-p"]) == 1:
        operands = [t for t in tokens[1:] if t != "-p"]
        if operands[0].startswith("-"):
            return None
    elif tokens[:1] == ["cp"]:
        operands = []
        options_done = False
        for token in tokens[1:]:
            if not options_done and token == "--":
                options_done = True
            elif not options_done and token.startswith("-") and token != "-":
                if token.startswith("--") or set(token[1:]) - COPY_FLAG_LETTERS:
                    return None
            else:
                operands.append(token)
        if len(operands) < 2:
            return None
    else:
        return None
    target = Path(operands[-1])
    return target if target.is_absolute() else None


_ASSIGNMENT_TOKEN_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(/[^\n$`~\\]*)")
# Characters that make an unquoted `$NAME` split into several words or glob.
_SPLIT_PRONE_RE = re.compile(r"[ \t*?\[]")
# Only these run the next command in the same shell after the assignment; a
# pipe or `&` assigns in a subshell, and `||` may skip the write entirely.
_SEQUENCE_TOKENS = frozenset({";", "&&"})


def _assigned_write_targets(command: str, tokens: list[str]) -> "list[Path] | None":
    """Write targets of `NAME=/abs; ... <write $NAME/...>`, else None.

    An agent that keeps the scratchpad path in a variable
    (`S=/…/scratchpad; cp "<recording>" "$S/rec.mov"`) was refused although
    the same copy spelled out in full is admitted. Leading assignments of a
    literal absolute path are substituted, and every following step must be a
    write `_single_write_target` reads. Anything the token stream cannot show
    exactly -- single quotes or an escaped `$` (which keep `$NAME` literal), a
    value with a space or glob character referenced outside double quotes
    (where the shell would split or glob it), an unassigned or computed
    expansion, redirections and other separators -- returns None and keeps
    the verdict.
    """

    if "'" in command or "\\$" in command or has_unresolvable_expansion(command):
        return None
    steps: list[list[str]] = [[]]
    for token in tokens:
        if token in _SEQUENCE_TOKENS:
            steps.append([])
        elif token in {"&", "|", "||", ">", ">>", "<", "<<"}:
            return None
        else:
            steps[-1].append(token)
    values: dict[str, str] = {}
    while steps and len(steps[0]) == 1 and (match := _ASSIGNMENT_TOKEN_RE.fullmatch(steps[0][0])):
        values[match.group(1)] = match.group(2)
        steps.pop(0)
    if not values or not steps:
        return None
    reference = re.compile(
        r"\$(?:\{(" + "|".join(values) + r")\}|(" + "|".join(values) + r")(?![A-Za-z0-9_]))"
    )
    split_prone = {name for name, value in values.items() if _SPLIT_PRONE_RE.search(value)}
    if split_prone and _references_outside_double_quotes(command, reference, split_prone):
        return None
    targets: list[Path] = []
    for step in steps:
        expanded = [reference.sub(lambda m: values[m.group(1) or m.group(2)], token) for token in step]
        if any("$" in token for token in expanded):
            return None
        target = _single_write_target(expanded)
        if target is None:
            return None
        targets.append(target)
    return targets


def _references_outside_double_quotes(command: str, reference: "re.Pattern[str]", names: "set[str]") -> bool:
    """Whether any `$NAME` of `names` in `command` stands outside double quotes."""

    quoted = False
    index = 0
    while index < len(command):
        char = command[index]
        if char == "\\":
            index += 2
            continue
        if char == '"':
            quoted = not quoted
        elif char == "$" and not quoted:
            match = reference.match(command, index)
            if match and (match.group(1) or match.group(2)) in names:
                return True
        index += 1
    return False


def _edit_target_roots(targets: list[tuple[Path, bool]]) -> list[Path]:
    """Keep lexical and actual owners; an unlink only resolves its parent."""
    roots = list(dict.fromkeys(
        root for target, _follow in targets
        if (root := find_project_root(target.parent)) is not None
    ))
    unresolved = False
    for target, follow in targets:
        try:
            root = _owning_project(target if follow else target.parent)
            if root is not None and root not in roots:
                roots.append(root)
        except (UnresolvableTarget, OSError, ValueError, RuntimeError):
            unresolved = True
    try:
        roots = list(dict.fromkeys(root.resolve() for root in roots))
    except (OSError, ValueError, RuntimeError):
        unresolved = True
    return roots if unresolved else _governed_only(roots)


def _governed_only(
    roots: "list[Path]", command: "str | None" = None, cwd: "Path | None" = None
) -> "list[Path]":
    """Drop throwaway temp checkouts the call leaves real projects alone in.

    A worktree parked under the OS temp directory for a measurement is
    scratch: editing, deleting or removing it lands in no project anyone
    keeps. Any program may run there; a Bash command keeps the checkout
    governed only when it visibly reaches a real project (a path, option
    value, assignment value, `cd` or redirect into one) or the repository it
    shares (a commit, a ref write, a publication), or cannot be read. The
    passed cwd is the shell's starting directory; scratch_command follows a
    `cd` in the command text itself.
    """

    return [
        root
        for root in roots
        if not (
            throwaway_checkout(root)
            and scratch_write_target(str(root), root)
            and (
                command is None
                or scratch_command(command, root, cwd or root, find_project_root)
            )
        )
    ]


def _start_option_values(tokens: list[str], option: str) -> list[str]:
    values = []
    for index, token in enumerate(tokens):
        if token == option:
            values.append(tokens[index + 1] if index + 1 < len(tokens) else "")
        elif token.startswith(option + "="):
            values.append(token.partition("=")[2])
    return values


def _administrative_workflow_start(tokens: list[str]) -> bool:
    """Admit lifecycle metadata for Git administration, never a source edit.

    The caller already classified the complete command as a workflow start.
    Ambiguous/duplicate route options do not receive this narrow exception.
    """
    routes = _start_option_values(tokens, "--command")
    return len(routes) == 1 and routes[0] in {
        "cleanup", "commit", "git_commit", "pr", "pull-request", "test"
    }


def _read_only_workflow_start(tokens: list[str]) -> bool:
    """Admit a whole-run read-only claim: it writes only its own run evidence.

    A read-floor route or an explicit `--read-only` claim, with no declared or
    approved effect above `read`. The run's own read contract then refuses any
    project write, so the protected checkout gains no writer.
    """
    from workflow_effect_policy import route_minimum_effect

    routes = _start_option_values(tokens, "--command")
    if len(routes) != 1:
        return False
    for option in ("--requested-effect", "--approved-effect"):
        if any(value != "read" for value in _start_option_values(tokens, option)):
            return False
    return "--read-only" in tokens or route_minimum_effect(routes[0]) == "read"


def _workflow_start_verdict(
    tokens: list[str],
    effective_cwd: Path,
    worktree_reason: str | None,
) -> int:
    """Answer a workflow start by the policy of the project it would claim.

    The start hook claims only the project it names, and the denial that sends
    a session here instructs it to run start in the linked worktree. Judging
    that start by every governed root kept the protected launch checkout in the
    verdict, so the gate denied its own remedy. The named target's policy is
    the whole question.

    Its refusal carries a start-shaped remedy rather than the location advice
    the other verdicts use: what binds a run is `--project`, and no amount of
    moving the shell changes that.
    """

    if ("-h" in tokens or "--help" in tokens) and tokens.count("start") == 1:
        # argparse prints usage and exits before start touches any project, so
        # asking for help cannot claim the protected checkout it names. A line
        # carrying a second start keeps the ordinary verdict.
        return allow()
    target_root = workflow_start_target_root(tokens, effective_cwd)
    if target_root is None:
        return deny(worktree_reason, "workflow_start_worktree") if worktree_reason else allow()
    if _administrative_workflow_start(tokens) or _read_only_workflow_start(tokens):
        # Cleanup/publication needs a run in the checkout it administers. The
        # route still validates user authority, and later commands still pass
        # ordinary isolation, effect, and publication-before-finish checks.
        return allow()
    reason = worktree_denial(
        target_root,
        WORKFLOW_START_TARGET,
        remedy=WORKFLOW_START_REMEDY,
    )
    if reason and _requests_main_checkout_override(tokens):
        return ask(
            "The workflow start explicitly requests the documented "
            "main-checkout exception. Defer it to the runtime's native "
            "permission review.",
            tokens=tokens,
        )
    return deny(reason, "workflow_start_worktree") if reason else allow()


def _emitted_decision(raw_output: str) -> str:
    if not raw_output.strip():
        return ""
    try:
        parsed = json.loads(raw_output)
    except ValueError:
        return ""
    if not isinstance(parsed, dict):
        return ""
    hook_out = parsed.get("hookSpecificOutput")
    if not isinstance(hook_out, dict):
        return ""
    return str(hook_out.get("permissionDecision") or "")


def _scope_firewall_denial(payload: dict) -> tuple[str, str] | None:
    """Evaluate opt-in ScopeFirewall for the call; return (reason, code) on deny."""

    try:
        from claude_pretool_scope_firewall import READ_TOOLS, WRITE_TOOLS, ScopeFirewall
    except ImportError:
        from scripts.claude_pretool_scope_firewall import READ_TOOLS, WRITE_TOOLS, ScopeFirewall

    tool_name = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    cwd = Path(str(payload.get("cwd") or os.getcwd())).resolve()
    env_root = os.environ.get("MORU_PROJECT_ROOT", "").strip()
    project_root = Path(env_root) if env_root else (find_project_root(cwd) or cwd)
    rules_env = os.environ.get("MORU_RULES_ROOT", "").strip()
    rules_root = Path(rules_env) if rules_env else None
    owned = [p.strip() for p in os.environ.get("MORU_OWNED_SCOPE", "").split(",") if p.strip()]
    forbidden = [p.strip() for p in os.environ.get("MORU_FORBIDDEN_SCOPE", "").split(",") if p.strip()]

    checks: list[tuple[str, str]] = []
    if tool_name in BASH_TOOLS:
        checks.append(("Bash", bash_command(payload)))
    elif tool_name in PATCH_TOOLS:
        checks.extend(("Edit", str(path)) for path, _ in _patch_target_paths(payload, cwd))
    elif tool_name in WRITE_TOOLS or tool_name in READ_TOOLS:
        target = str(
            tool_input.get("file_path")
            or tool_input.get("notebook_path")
            or tool_input.get("path")
            or ""
        )
        if target:
            checks.append((tool_name, target))

    for check_tool, target_path in checks:
        verdict = ScopeFirewall.evaluate(
            tool_name=check_tool,
            target_path=target_path,
            project_root=project_root,
            owned_scope=owned,
            forbidden_scope=forbidden,
            rules_root=rules_root,
        )
        if not verdict.get("allowed"):
            code = str(verdict.get("code") or "denied")
            reason = str(verdict.get("reason") or "Blocked by scope firewall")
            return reason, f"scope_firewall_{code}"
    return None


def _decide_with_scope_firewall(payload: dict) -> int:
    """Run existing gate checks first, then apply opt-in ScopeFirewall on non-denied calls."""
    from claude_pretool_guard_layers import run_optional_denial

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        verdict = _decide(payload)
    raw_output = buffer.getvalue()
    if _emitted_decision(raw_output) == "deny":
        sys.stdout.write(raw_output)
        sys.stdout.flush()
        return verdict
    denial = run_optional_denial(
        "scope_firewall",
        lambda: _scope_firewall_denial(payload),
        on_error=_gate_internal_error,
    )
    if denial is not None:
        reason, code = denial
        return deny(reason, code=code)
    if raw_output:
        sys.stdout.write(raw_output)
        sys.stdout.flush()
    return verdict


def decide(payload: dict) -> int:
    """Answer one tool call; hard safety guards never fail-open on optional-layer crashes.

    Optional/advisory layers (`hidden_worker`, `unread_required_docs`,
    `scope_firewall`) are fault-isolated via `claude_pretool_guard_layers` so
    an exception in them skips only that optional layer and still runs `_decide`.
    """
    from claude_pretool_guard_layers import run_optional_advisory, run_optional_denial

    _PENDING_BUILD.clear()
    _PENDING_WARNINGS.clear()
    _PENDING_CONTEXT.clear()
    _PENDING_STAGE.clear()
    _PENDING_NOTES.clear()
    if _AUTO_START["note"]:
        _PENDING_NOTES.append(_AUTO_START["note"])
        _AUTO_START["note"] = ""
    try:
        payload = _with_codex_exec_workdir(payload)
        if payload.get("tool_name") in BASH_TOOLS and gate_enabled():
            try:
                from claude_process_guard import DENIAL, unsafe_termination

                if unsafe_termination(bash_command(payload)):
                    return deny(DENIAL, code="broad_process_termination")
            except Exception as error:  # Preserve existing guards even on a broken install.
                _gate_internal_error(error, "process guard unavailable, continuing other checks")
            try:
                from agent_build_guard import replacement

                # All permission checks see the original. Only an existing denial takes precedence.
                _PENDING_BUILD.update(replacement(payload, bash_command(payload), runtime_name()) or {})
            except Exception as error:
                _gate_internal_error(error, "build guard unavailable, continuing other checks")
        hidden = run_optional_denial(
            "hidden_worker",
            lambda: _hidden_worker_denial(payload),
            on_error=_gate_internal_error,
        )
        if hidden:
            return deny(hidden, code="moru_hidden_worker")
        leader = run_optional_denial(
            "project_leader",
            lambda: _project_leader_denial(payload),
            on_error=_gate_internal_error,
        )
        if leader:
            return deny(leader, code="moru_project_leader")
        run_optional_advisory(
            "unread_required_docs",
            lambda: _queue_unread_required_docs(payload),
            on_error=_gate_internal_error,
        )
        if os.environ.get("MORU_SCOPE_FIREWALL") == "1":
            return _decide_with_scope_firewall(payload)
        return _decide(payload)
    except Exception as error:  # noqa: BLE001 - the gate fails open, never silently
        _gate_internal_error(error, "the command was allowed")
        return allow()


def _hidden_worker_denial(payload: dict) -> str | None:
    """Inside the Moru app a delegated agent opens as a visible agent terminal (``moru_visible_workers``)."""

    try:
        from moru_visible_workers import denial
    except ImportError:
        from scripts.moru_visible_workers import denial
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    cwd = Path(str(payload["cwd"])) if payload.get("cwd") else None
    return denial(
        str(payload.get("tool_name") or ""),
        tool_input,
        os.environ,
        cwd,
        session_id=str(payload.get("session_id") or ""),
    )


def _project_leader_denial(payload: dict) -> str | None:
    """An HQ project leader delegates: its own edits and state-changing commands are refused (``moru_project_leader``)."""

    try:
        from moru_project_leader import denial
    except ImportError:
        from scripts.moru_project_leader import denial
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    cwd = Path(str(payload["cwd"])) if payload.get("cwd") else None
    return denial(str(payload.get("tool_name") or ""), tool_input, os.environ, cwd)


def _queue_unread_required_docs(payload: dict) -> None:
    """Owe the model the run's unread required docs at its first file edit.

    A Moru closeout command (review, finish, gate-batch) is the same moment for
    a run that ends without another edit: the docs that rule its last step are
    the ones a late compaction drops.
    """

    if not gate_enabled():
        return
    from agent_closeout_command import closeout_project

    closeout = closeout_project(payload) if payload.get("tool_name") in BASH_TOOLS else None
    if payload.get("tool_name") not in EDIT_TOOLS and closeout is None:
        return
    from agent_required_doc_delivery import delivery_text

    if closeout is not None:
        payload = {**payload, "tool_input": {"file_path": str(closeout)}}

    session_id = str(payload.get("session_id") or "")
    reader = _run_evidence_reader()
    if not session_id or reader is None:
        return
    identity = {"runtime": runtime_name(), "session_id": session_id}
    try:
        # The reader directly, not `session_evidence`: the verdict's own
        # lookups must stay exactly as they were without this delivery.
        text = delivery_text(payload, lambda project: reader.resolve_runtime_evidence(project, identity),
                             closeout=closeout is not None)
    except Exception:  # noqa: BLE001 - delivery is advisory and must never change a verdict
        return
    if text:
        _PENDING_CONTEXT.append(text)


def _with_codex_exec_workdir(payload: dict) -> dict:
    """Judge a Codex Bash call where it runs; the hook payload names only the session cwd."""

    if runtime_name() != "codex" or payload.get("tool_name") not in BASH_TOOLS:
        return payload
    from codex_exec_workdir import exec_workdir

    workdir = exec_workdir(payload)
    return {**payload, "cwd": workdir} if workdir else payload


def _bootstrap_verdict(
    root: Path, roots: list[Path], tokens: list[str], syntax_is_simple: bool, command_cwd: Path
) -> int:
    """Answer a bootstrap or runtime-control Bash command in a governed project.

    The hazard list is consulted here too. Nothing Git classifies as
    bootstrap is destructive today -- `fetch` and `worktree add` are the
    whole set -- so this changes no verdict now. It is the ordering that
    matters: approving first and checking second means the day one more
    subcommand becomes bootstrap, it is approved without ever being read.
    """

    if (
        syntax_is_simple
        and tokens
        and Path(tokens[0]).name == "git"
        and worktree_policy_satisfied(root)
        and _ordinary_git_invocation(tokens)
        and not shared_repository_hazard(tokens, protected_branch_names(root))
    ):
        return _approve(
            "This is an ordinary Git command inside the isolated linked worktree."
        )
    if (
        syntax_is_simple
        and tokens
        and git_subcommand(tokens)[0] in {"branch", "remote"}
        and any(worktree_denial(found) for found in roots)
        and protected_checkout_verdict(
            tokens, protected_branch_names(root), command_cwd
        ) == "allow"
    ):
        # Self-protecting ref cleanup: keep the protected checkout's
        # existing outright approval rather than demoting it to a prompt.
        return _approve("This is routine reference maintenance in the protected checkout.")
    return allow()


def _foreground_cli_worker_verdict(
    tool: str, payload: dict, otherwise: Callable[[], int] | None = None
) -> int | None:
    """Hold a Claude foreground `codex exec`/`claude -p`; the Bash timeout would cut it off.

    Without a hold this returns ``otherwise()``, or None when no fallback verdict is given.
    """

    reason = (
        foreground_cli_worker_denial(payload)
        if tool in BASH_TOOLS and runtime_name() == "claude"
        else ""
    )
    if reason:
        return deny(reason, code="foreground_cli_worker")
    return otherwise() if otherwise else None


def _isolated_no_workflow_verdict(
    tool: str, root: Path, tokens: list[str], syntax_is_simple: bool,
) -> int:
    protected = protected_branch_names(root)
    hazard = shared_repository_hazard(tokens, protected)
    if hazard and deletes_protected_remote_branch(tokens, protected):
        return _protected_remote_deletion_ask()
    if hazard and discards_only_worktree_files(tokens):
        return allow()  # This worktree's own files: native permissions decide.
    if hazard:
        return ask(
            "This worktree isolates ordinary file edits, but this Git command "
            f"{hazard}. Allow it only if that is what you meant.",
            tokens=tokens,
        )
    if (
        tool in BASH_TOOLS
        and syntax_is_simple
        and tokens
        and Path(tokens[0]).name == "git"
        and _ordinary_git_invocation(tokens)
    ):
        return _approve("This is an ordinary Git command inside the isolated linked worktree.")
    return allow()


def _cleanup_verdict(payload: dict, cwd: Path, scope: _CallScope) -> int | None:
    """Apply cleanup authority only after checkout loss and read-only guards."""
    command = (payload.get("tool_input") or {}).get("command")
    if not isinstance(command, str) or _BROKEN_INSTALL:
        return None
    tokens = scope.tokens
    if (scope.syntax_is_simple and len(tokens) == 5 and tokens[-1] == "--local-only"
            and _integration.admits_local_retirement(
                cwd, str(payload.get("session_id") or ""), command, tokens, _finished_runs())):
        return _approve("Verified local retirement of the integrated checkout from this session.")
    if tokens[:1] == ["rm"] and scope.syntax_is_simple:
        from agent_cleanup_path import approved_removal
        removal = approved_removal(cwd, str(payload.get("session_id") or ""), command, tokens,
                                   session_evidence, evidence_is_fresh)
        if removal == "external":
            return ask(f"Confirm removal of only the approved external cleanup target: {tokens[-1]}")
        if removal:
            return _approve("Verified exact destructive cleanup in a sibling worktree.")
    if tokens[:1] == ["rm"]:
        from agent_cleanup_path import has_cleanup_binding
        if has_cleanup_binding(os.environ.get("MORU_SUB_RUN_EVIDENCE")):
            return deny("Use only the exact --approved-path in this cleanup session. Check scope, links and activity.",
                        "cleanup_path_mismatch")
    if tokens[:1] in (["mv"], ["rm"], ["git"]) and scope.syntax_is_simple:
        from agent_approved_recovery import approved_recovery
        recovered = approved_recovery(cwd, str(payload.get("session_id") or ""), command, tokens,
                                      session_evidence, evidence_is_fresh)
        if recovered:
            return _approve(recovered)
    if len(tokens) >= 3 and scope.syntax_is_simple and Path(tokens[1]).name == "agent_retire_archives.py":
        from agent_approved_recovery import approved_archive_retirement
        retired = approved_archive_retirement(cwd, str(payload.get("session_id") or ""), command, tokens,
                                              session_evidence, evidence_is_fresh)
        if retired:
            return _approve(retired)
    if tokens:
        if not (("worktree" in tokens and "remove" in tokens)
                or ("branch" in tokens and {"-d", "-D", "--delete"}.intersection(tokens))):
            return None
    elif not re.search(r"\b(?:worktree\s+remove|branch\s+-(?:d|D|-delete))\b", command):
        return None
    from agent_checkout_judgment import cleanup_command_verdict

    cleanup = cleanup_command_verdict(
        cwd, {"runtime": runtime_name(), "session_id": str(payload.get("session_id") or "")},
        command, tokens, scope.syntax_is_simple,
    )
    if cleanup == "deny" and tokens[0:2] == ["git", "branch"] and scope.syntax_is_simple:
        from agent_approved_recovery import approved_discard
        from agent_linked_checkout import require_owned
        try:
            if approval := approved_discard(cwd, str(payload.get("session_id") or ""), command, tokens,
                                             session_evidence, evidence_is_fresh):
                from agent_approved_recovery import _primary
                require_owned(_primary(cwd), tokens[-1])
                return _approve(approval)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            pass
    if cleanup == "deny":
        return deny("Cleanup requires destructive approval and one literal Git command in the same "
                    "repository. Remove a verified, owned Git linked checkout, then delete its branch "
                    "in a separate call.", code="cleanup_scope")
    if cleanup == "allow":
        return _approve("Verified local Git cleanup in the session's approved repository.")
    return None


def _removal_verdict(payload: dict, cwd: Path, scope: _CallScope) -> int | None:
    """Refuse a removal that loses work unless the owner approved that exact worktree."""
    tokens = scope.tokens
    if not _BROKEN_INSTALL and scope.bash_kind not in HQ_RECEIPT_KINDS and (
            reason := unproven_worktree_retirement(tokens)):
        return deny(reason, code="lead_worktree_retirement")
    removal = checkout_removal_denial(tokens, scope.effective_cwd, run_cwd=cwd, session={
        "runtime": runtime_name(), "session_id": str(payload.get("session_id") or "")})
    if not _BROKEN_INSTALL and (("worktree" in tokens and "remove" in tokens)
                                or ("branch" in tokens and {"-d", "-D", "--delete"}.intersection(tokens))):
        call = (cwd, _BLOCK_SESSION["session_id"], payload["tool_input"]["command"], tokens)
        loses_work = removal
        removal = discard_denial(removal, *call, scope.syntax_is_simple, session_evidence, evidence_is_fresh)
        if loses_work and not removal:
            # Exact grant, identity, idleness and archive are proven. The
            # ordinary cleanup check below only ever admits clean checkouts.
            return _approve("Verified discard of the exact archived worktree the owner approved.")
        if removal and scope.syntax_is_simple:
            from agent_approved_recovery import approved_discard
            if approval := approved_discard(*call, session_evidence, evidence_is_fresh):
                return _approve(approval)
    return deny(removal, code="checkout_removal_loses_work") if removal else None


def _finished_recovery_verdict(payload: dict, scope: _CallScope) -> int | None:
    if _BROKEN_INSTALL or not _integration.recovery_invocation(scope.tokens):
        return None
    if scope.syntax_is_simple and publishes_finished_command(
        scope.root, str(payload.get("session_id") or ""), bash_command(payload), scope.command_cwd,
    ):
        return _approve("A successful finish with git_write authority admits this exact recovery.")
    return deny("Duplicate-change recovery requires the clean task checkout's exact commit and a "
                "successful finish with git_write authority in this session.",
                code="finished_recovery_required")


def _decide(payload: dict) -> int:
    if not gate_enabled():
        return allow()
    _BLOCK_SESSION["session_id"] = str(payload.get("session_id") or "")
    tool = payload.get("tool_name")
    if tool not in GATED_TOOLS:
        return allow()
    if _BROKEN_INSTALL:
        _gate_internal_error(
            _BROKEN_INSTALL, "worktree policy is off until the install is repaired"
        )
    # An unresolvable cwd raises into `decide`, which allows it visibly.
    cwd = Path(payload.get("cwd") or os.getcwd()).resolve()
    scope = _call_scope(payload, tool, cwd)
    bash_kind = scope.bash_kind
    if _AUTO_START["probing"]:
        _AUTO_START["bash_kind"] = bash_kind
    tokens = scope.tokens
    syntax_is_simple = scope.syntax_is_simple
    command_cwd = scope.command_cwd
    effective_cwd = scope.effective_cwd
    roots = scope.roots
    cwd_roots = scope.cwd_roots
    root = scope.root
    if tool in BASH_TOOLS and tokens:
        # Before every approval below, governed project or not: a forced
        # removal is otherwise deferred to a permission flow that cannot see
        # uncommitted work or an open Moru run in the checkout it deletes.
        if (verdict := _removal_verdict(payload, cwd, scope)) is not None:
            return verdict
    if root is None:
        return _foreground_cli_worker_verdict(tool, payload, lambda: _ungoverned_project_verdict(cwd, tokens))
    if tool in BASH_TOOLS and bash_kind == "read_only":
        return _foreground_cli_worker_verdict(tool, payload, allow)
    read_denial = _read_run_mutation_denial(
        roots, str(payload.get("session_id") or ""), bash_kind, cwd
    )
    if read_denial:
        return _read_only_verdict(read_denial, scope.unknown_reason)
    if tool in BASH_TOOLS and (verdict := _finished_recovery_verdict(payload, scope)) is not None:
        return verdict
    if tool in BASH_TOOLS and (verdict := _cleanup_verdict(payload, cwd, scope)) is not None:
        return verdict
    if not _BROKEN_INSTALL and bash_kind in HQ_RECEIPT_KINDS:
        return allow()
    if (held := _foreground_cli_worker_verdict(tool, payload)) is not None:
        return held
    if tool in BASH_TOOLS and _user_approved_main_checkout_write(payload, tokens):
        return ask(
            "The command carries the documented main-checkout exception "
            f"(`{MAIN_CHECKOUT_OVERRIDE_ENV}=1`), which the agent uses only after "
            "the user explicitly approved working outside a task worktree. "
            "Allow it if that is what you approved.",
            tokens=tokens,
        )
    if tool in BASH_TOOLS and syntax_is_simple and is_moru_control_new_project(tokens):
        reason = (
            "Moru Control `new-project` creates a new repository under ~/git/<name>, "
            "registers it in Moru HQ, and enqueues the initial request. "
            "Allow if you approved creating this new project."
        )
        if runtime_name() == "codex":
            return deny_or_ask(reason, "hq_new_project_confirmation", payload)
        return ask(reason, tokens=tokens)
    if tool in BASH_TOOLS and bash_kind == SCRATCH_SCRIPT_KIND:
        return allow()
    if tool in BASH_TOOLS:
        _settle_paused_runs_before_publication(payload, roots, command_cwd)
    if tool in BASH_TOOLS and bash_kind == MERGED_WORKTREE_REMOVAL_KIND:
        return _approve("This removes a verified clean, settled, merged linked worktree.")
    if tool in BASH_TOOLS and bash_kind in {"bootstrap", RUNTIME_CONTROL_KIND}:
        if bash_kind == RUNTIME_CONTROL_KIND:
            from claude_pretool_finish_readiness import finish_readiness_denial

            finish_reason = finish_readiness_denial(
                tokens, command_cwd, str(payload.get("session_id") or ""),
                lambda project, session: session_evidence(project, session) or paused_session_evidence(project, session),
            )
            if finish_reason:
                return deny(finish_reason, code="finish_before_gates")
        return _bootstrap_verdict(root, roots, tokens, syntax_is_simple, command_cwd)
    # Every governed project, not just the first: a session inside a linked
    # worktree satisfies its own policy while naming the protected checkout it
    # was branched from, and taking the first answer let that through.
    worktree_reason = next(
        (reason for reason in map(worktree_denial, roots) if reason), None
    )
    if tool in BASH_TOOLS and bash_kind == "workflow_start":
        return _workflow_start_verdict(tokens, effective_cwd, worktree_reason)
    if worktree_reason:
        if scope.unknown_reason:
            worktree_reason = f"{unknown_recovery(scope.unknown_reason)} {worktree_reason}"
        # `None` hands a governed-default checkout back to the run-entry checks.
        verdict = _worktree_policy_verdict(
            payload, tool, root, roots, tokens, command_cwd, worktree_reason,
            syntax_is_simple=syntax_is_simple, cwd_roots=cwd_roots,
        )
        if verdict is not None:
            return verdict
    if tool in EDIT_TOOLS and _staged_skill_maintenance_edit_allowed(payload, tool, cwd, roots):
        return allow()
    if tool in BASH_TOOLS and "git" in tokens and ("add" in tokens or "commit" in tokens):
        _PENDING_STAGE[:] = [payload, root, effective_cwd, tokens]
    if worktree_policy_satisfied(root) and not policy_requires_workflow_entry(root):
        return _isolated_no_workflow_verdict(tool, root, tokens, syntax_is_simple)
    # Only Git can have a shared_repository_hazard. Keep the live isolation
    # recheck for every such invocation, including an absolute executable.
    if tokens and Path(tokens[0]).name == "git" and worktree_policy_satisfied(root):
        verdict = _entered_worktree_hazard_verdict(root, tokens)
        if verdict is not None:
            return verdict
    return _isolated_checkout_verdict(
        payload, tool, root, cwd, tokens, syntax_is_simple, roots, cwd_roots,
        scope.unknown_reason, effective_cwd,
    )


def _patch_contains_move(payload: dict) -> bool:
    body = payload.get("tool_input")
    if isinstance(body, dict):
        for key in ("patch", "input", "command"):
            if isinstance(body.get(key), str):
                body = body[key]
                break
    return isinstance(body, str) and any(
        line.startswith("*** Move to: ") for line in body.splitlines()
    )


def _staged_skill_maintenance_edit_allowed(
    payload: dict, tool: str, cwd: Path, roots: list[Path]
) -> bool:
    """Allow an active writable run to edit a canonical skill file that has a valid staged_patch."""

    session_id = str(payload.get("session_id") or "")
    if not session_id:
        return False
    if tool in PATCH_TOOLS:
        patched = _patch_target_paths(payload, cwd)
        if not patched or any(not keep for _, keep in patched) or _patch_contains_move(payload):
            return False
        targets = [path for path, _ in patched]
    else:
        target = write_target_path(payload, cwd)
        targets = [target] if target is not None else []
    staged_dir = global_state_dir() / "skill-learning" / "staged"
    if not targets or not staged_dir.is_dir():
        return False
    staged_files = list(staged_dir.glob("*.json"))
    if not staged_files:
        return False
    from agent_skill_draft import read_draft
    from agent_skill_maintenance import _load_staged_candidate, _target_scope_is_allowed
    from agent_skill_state import opaque_key
    from agent_verification_command import resolve_skill_bundle_target

    candidates: list[Path] = []
    cwd_root = find_project_root(cwd)
    if cwd_root is not None:
        candidates.append(cwd_root)
    candidates.extend(roots)
    try:
        for line in session_projects_index(session_id).read_text(encoding="utf-8").splitlines():
            if line.strip():
                candidates.append(Path(line.strip()))
    except OSError:
        pass
    seen: set[Path] = set()
    for project_root in candidates:
        try:
            project_root = project_root.resolve()
        except OSError:
            continue
        if project_root in seen or not workflow_entry_allows(project_root, session_id):
            continue
        seen.add(project_root)
        if _read_run_mutation_denial([project_root], session_id, "edit"):
            continue
        evidence = session_evidence(project_root, session_id)
        try:
            preflight = json.loads(evidence.read_text(encoding="utf-8")) if evidence else {}
            run_id = str(preflight.get("agent_run_id") or "")
            run_key = opaque_key(run_id) if run_id else ""
            rules_raw = str(preflight.get("rules") or "")
            rules_root = Path(rules_raw).resolve() if rules_raw else Path(__file__).resolve().parents[1]
        except (OSError, ValueError):
            continue
        if not run_key:
            continue
        for candidate_file in staged_files:
            staged, err = _load_staged_candidate(global_state_dir(), candidate_file.stem)
            if err or not staged:
                continue
            draft = read_draft(global_state_dir(), candidate_file.stem) or {}
            if run_key not in set(draft.get("occurrence_keys") or []):
                continue
            promotion_target = str(staged.get("promotion_target") or "")
            resolved_all = [
                resolve_skill_bundle_target(project_root, rules_root, str(target_path))
                for target_path in targets
            ]
            if all(
                res is not None
                and not worktree_denial(res[3])
                and _target_scope_is_allowed(
                    project=project_root,
                    rules=rules_root,
                    target_path=res[0],
                    target_scope=res[1],
                    target_relative=res[2],
                    promotion_target=promotion_target,
                )
                for res in resolved_all
            ):
                for owner_root in {project_root, *(res[3] for res in resolved_all if res is not None)}:
                    record_edit_activity(owner_root, session_id)
                    record_session_project(owner_root, session_id)
                return True
    return False


def main() -> int:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            return allow()
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return allow()
    except Exception as error:  # noqa: BLE001 - an unreadable payload fails open, visibly
        _gate_internal_error(error, "the command was allowed")
        return allow()
    tool = payload.get("tool_name")
    if (tool in ("Edit", "Write") and runtime_name() in ("claude", "codex")) or (
        tool in ("apply_patch", "ApplyPatch") and runtime_name() == "codex"
    ):
        # Python owns this replay. Keep the full decision, including session
        # binding, document delivery and checkpoint validation, in process.
        try:
            from support.native_probe_transport import NativeProbe
        except ImportError:
            pass  # Preserve the gate's existing broken-install handling.
        else:
            with NativeProbe.python_only():
                return decide_with_auto_start(payload)
    return decide_with_auto_start(payload)


def _auto_start_target(payload: dict) -> tuple[str, str]:
    tool = str(payload.get("tool_name") or "")
    if tool in BASH_TOOLS:
        return tool, ""
    cwd = Path(str(payload.get("cwd") or "."))
    try:
        target = write_target_path(payload, cwd)
    except Exception:  # noqa: BLE001 - only a label
        target = None
    return tool, target.name if target is not None else ""


def decide_with_auto_start(payload: dict) -> int:
    """Judge the call; if only a missing writable run stops it, start one and judge again.

    The first judgement is silent. Its verdict is printed unchanged unless its
    denial code is one whose sole remedy is a writable start
    (``claude_pretool_auto_start.AUTO_START_CODES``) and that start succeeds for
    the session's recorded work request. The call is then judged again from the
    beginning, so every other rule still applies to it.
    """

    try:
        import claude_pretool_auto_start as auto
    except Exception:  # noqa: BLE001 - automatic entry is optional
        return decide(payload)
    if not auto.enabled():
        return decide(payload)
    buffer = io.StringIO()
    _AUTO_START.update(probing=True, code="", root=None, note="", bash_kind="")
    try:
        with contextlib.redirect_stdout(buffer):
            verdict = decide(payload)
    finally:
        _AUTO_START["probing"] = False
    code, root, bash_kind = _AUTO_START["code"], _AUTO_START["root"], _AUTO_START["bash_kind"]
    session_id = str(payload.get("session_id") or "")
    run_id = ""
    if code in auto.AUTO_START_CODES and root is not None and session_id:
        tool, target = _auto_start_target(payload)
        # Only auto-start a writable `small-change` run on an actual write (edit tool
        # or verified mutating Bash command), never on unclassified/read-only commands.
        is_real_write = tool in EDIT_TOOLS or (tool in BASH_TOOLS and bash_kind == "mutating")
        command = bash_command(payload) if tool in BASH_TOOLS else ""
        publishes = bool(command) and publication_hold(
            command, root=root, cwd=Path(str(payload.get("cwd") or root))
        ) == "publishes"
        if is_real_write and not publishes:
            try:
                run_id = auto.start_run(root, session_id, runtime_name(), tool, target)
            except Exception as error:  # noqa: BLE001 - fall back to the first verdict
                _gate_internal_error(error, "the automatic workflow start was skipped")
    if not run_id:
        if code:
            _learn_block(code)
        sys.stdout.write(buffer.getvalue())
        sys.stdout.flush()
        return verdict
    _AUTO_START["note"] = (
        f"Moru started `{auto.AUTO_ROUTE}` run {run_id} ({auto.AUTO_EFFECT}) automatically "
        "for this session's work request. Record its gates and run review and finish "
        "before reporting completion; commit, push and other effects above "
        "local_write still need their own approval."
    )
    return decide(payload)


if __name__ == "__main__":
    sys.exit(main())
