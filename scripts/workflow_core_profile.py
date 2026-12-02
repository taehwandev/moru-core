"""Core / Optional / Advanced workflow profile separation for small-model reliability.

Owner: workflow profile selection, 3-tier Core route collapsing, and
deterministic 2-line STATUS/NEXT hook verdicts.
Allowed imports: stdlib only.
Forbidden imports: subprocess execution, network access, project file mutation,
or runtime adapter side effects.
Callers/tests: workflow_gate_policy.automatic_gates, agent-finish-check,
tests/test_workflow_core_profile.py.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path


WORKFLOW_PROFILE_ENV = "MORU_WORKFLOW_PROFILE"
COMPACT_HOOKS_ENV = "MORU_COMPACT_HOOKS"
MANAGED_ROUTING_BEGIN = "<!-- BEGIN MANAGED MORU CORE ROUTING -->"
MANAGED_ROUTING_END = "<!-- END MANAGED MORU CORE ROUTING -->"
_PROFILE_MARKER_RE = re.compile(r"<!--\s*moru-profile:\s*(core|standard|advanced)\s*-->", re.IGNORECASE)
_MAX_PARENT_HOPS = 6
_MAX_AGENTS_READ_BYTES = 65536

VALID_PROFILES = frozenset({"core", "standard", "advanced"})
CORE_TIERS = ("lookup", "change", "publish")

# Optional and Advanced layers separated from the always-on Core path.
OPTIONAL_LAYERS = ("profiles", "platform_skills", "structure_budget", "docs_freshness")
ADVANCED_LAYERS = ("learning", "collab", "native", "self_repair")

LOOKUP_COMMANDS = frozenset({
    "analysis",
    "triage",
    "review",
    "docs-review",
    "ambiguity",
})
PUBLISH_COMMANDS = frozenset({
    "commit",
    "git_commit",
    "release",
    "ship",
})
SOURCE_DOCS_CORE_COMMANDS = frozenset({"cleanup", "ambiguity", "writing", "editorial"})
NON_TEST_CHANGE_COMMANDS = frozenset({
    "docs",
    "prd",
    "spec",
    "plan",
    "planning",
    "product",
    "retrospective",
})
CORE_TEST_GATE = "tests"
CORE_SOURCE_DOCS_GATE = "source docs"


def _extract_managed_profile_marker(text: str) -> str | None:
    """Read `<!-- moru-profile: ... -->` only inside the managed Moru routing block."""
    start = text.find(MANAGED_ROUTING_BEGIN)
    if start == -1:
        return None
    end = text.find(MANAGED_ROUTING_END, start + len(MANAGED_ROUTING_BEGIN))
    if end == -1:
        return None
    match = _PROFILE_MARKER_RE.search(text[start:end])
    if not match:
        return None
    candidate = match.group(1).strip().lower()
    return candidate if candidate in VALID_PROFILES else None


def detect_project_workflow_profile(project: Path | str | None = None) -> str | None:
    """Detect repo-local profile marker from `<repo>/AGENTS.md` without escaping `.git`."""
    try:
        current = Path(project).expanduser().resolve() if project is not None else Path.cwd().resolve()
    except OSError:
        return None
    if current.is_file():
        current = current.parent
    if not current.is_dir():
        return None
    for _ in range(_MAX_PARENT_HOPS):
        agents_file = current / "AGENTS.md"
        if agents_file.is_file():
            try:
                with agents_file.open("rb") as handle:
                    raw = handle.read(_MAX_AGENTS_READ_BYTES).decode("utf-8", errors="ignore")
            except OSError:
                raw = ""
            found = _extract_managed_profile_marker(raw)
            if found:
                return found
        if (current / ".git").exists() or current.parent == current:
            break
        current = current.parent
    return None


def _infer_cli_project(argv: list[str] | None = None) -> str | None:
    """Extract `--project <path>` from CLI argv for cross-cwd hook invocations."""
    args = sys.argv[1:] if argv is None else argv
    for index, token in enumerate(args):
        if token == "--project" and index + 1 < len(args):
            return args[index + 1]
        if token.startswith("--project="):
            value = token.split("=", 1)[1].strip()
            if value:
                return value
    return None


def active_workflow_profile(
    env: Mapping[str, str] | None = None,
    *,
    project: Path | str | None = None,
) -> str:
    """Return active profile (`core`, `standard`, or `advanced`); default `standard`.

    Precedence: explicit `MORU_WORKFLOW_PROFILE` env > repo `AGENTS.md` marker > `standard`.
    """
    source = os.environ if env is None else env
    raw = str(source.get(WORKFLOW_PROFILE_ENV) or "").strip().lower()
    if raw in VALID_PROFILES:
        return raw
    if project is not None:
        detected = detect_project_workflow_profile(project)
        if detected:
            return detected
    elif env is None:
        detected = detect_project_workflow_profile(_infer_cli_project())
        if detected:
            return detected
    return "standard"


def is_core_profile(
    env: Mapping[str, str] | None = None,
    *,
    project: Path | str | None = None,
) -> bool:
    return active_workflow_profile(env, project=project) == "core"


def is_compact_output(
    env: Mapping[str, str] | None = None,
    *,
    project: Path | str | None = None,
) -> bool:
    if is_core_profile(env, project=project):
        return True
    source = os.environ if env is None else env
    raw = str(source.get(COMPACT_HOOKS_ENV) or "").strip().lower()
    return raw in {"1", "true", "yes"}


def core_tier_for_command(command: str) -> str:
    """Collapse any legacy route command onto the 3 Core tiers."""
    name = command.strip().lower()
    if name in LOOKUP_COMMANDS:
        return "lookup"
    if name in PUBLISH_COMMANDS:
        return "publish"
    return "change"


def core_automatic_gates(command: str) -> list[str]:
    """Return minimal always-on gates for the Core profile.

    - lookup: 0 ceremony gates (except ambiguity keeps source docs for valid phases)
    - cleanup: source docs (preserves branch-deletion safety contract)
    - prose/planning: 0 extra test gates (no bogus tests on writing/editorial)
    - code change: observed `tests` only (no mandatory retrospective or manual ledger)
    - publish: 0 extra ceremony gates (review + commit readiness + strict audit)
    """
    name = command.strip().lower()
    if name in SOURCE_DOCS_CORE_COMMANDS:
        return [CORE_SOURCE_DOCS_GATE]
    if name in NON_TEST_CHANGE_COMMANDS:
        return []
    tier = core_tier_for_command(name)
    if tier == "change":
        return [CORE_TEST_GATE]
    return []


def format_compact_verdict(status: str, next_action: str, *, detail: str = "") -> str:
    """Render deterministic 2-line STATUS/NEXT output for small models."""
    normalized = status.strip().upper()
    if normalized not in {"PASS", "BLOCK", "WARN"}:
        normalized = "BLOCK"
    action = next_action.strip() or "DONE"
    lines = [f"STATUS: {normalized}", f"NEXT: {action}"]
    if detail.strip():
        lines.append(f"DETAIL: {detail.strip()}")
    return "\n".join(lines)


def next_action_for_finish_failure(
    missed_gates: list[str],
    failures: list[str],
) -> str:
    """Pick one deterministic recovery instruction for a blocked finish."""
    missed = {gate.strip().lower() for gate in missed_gates}
    joined = " ".join(failures).lower()
    if "tests" in missed or "observed test" in joined or "tests gate" in joined:
        return "Run the relevant test command on the current worktree, then rerun moru-hook finish."
    if "review hook" in missed or "review attestation" in joined:
        return "Run moru-hook review on the scoped diff, then rerun moru-hook finish."
    if "retrospective check" in missed or "retrospective" in joined:
        return "Rerun moru-hook finish with --retrospective-record."
    return "Resolve the blocker above, then rerun moru-hook finish."


def emit_finish_compact_verdict(
    exit_code: int,
    missed_gates: list[str],
    failures: list[str],
) -> int:
    """Emit STATUS/NEXT lines when compact output is enabled and return exit_code."""
    if is_compact_output():
        if exit_code == 0:
            print(format_compact_verdict("PASS", "DONE"))
        else:
            print(format_compact_verdict("BLOCK", next_action_for_finish_failure(missed_gates, failures)))
    return exit_code


_CORE_KEEP_PREFIXES = (
    "route:",
    "vibeguard overall:",
    "vibeguard audit",
    "run id:",
    "evidence:",
    "review scope:",
    "structure review passed",
    "workflow validation passed",
    "failure detail:",
    "review prerequisite:",
    "invocation detail:",
    "fail:",
    "warning:",
    "for the user:",
)


def _next_action_for_hook(name: str, success: bool, details: list[str]) -> str:
    hook = name.strip().lower()
    if success:
        if hook == "start":
            return "Edit target files, run tests, then run moru-hook review."
        if hook == "review":
            return "Run moru-hook finish."
        if hook == "finish":
            return "DONE"
        return "Continue to the next step."
    joined = " ".join(details).lower()
    if "tests" in joined or "observed test" in joined:
        return "Run the relevant test command on the current worktree, then rerun the hook."
    if "vibeguard" in joined:
        return "Resolve the VibeGuard finding, then rerun the hook."
    if "frontmatter" in joined or "workflow validation" in joined:
        return "Fix the reported markdown/workflow validation error, then rerun the hook."
    return f"Fix the reported blocker above, then rerun moru-hook {hook}."


def compact_hook_lines(name: str, success: bool, details: list[str]) -> list[str]:
    """Keep essential Moru Core safety/verification facts and append STATUS/NEXT."""
    kept: list[str] = []
    for item in details:
        text = str(item).strip()
        if not text:
            continue
        low = text.lower()
        if low.startswith(_CORE_KEEP_PREFIXES) or (not success and len(kept) < 3):
            kept.append(text)
        if len(kept) >= 6:
            break
    verdict = format_compact_verdict(
        "PASS" if success else "BLOCK",
        _next_action_for_hook(name, success, details),
    )
    return [*kept, *verdict.splitlines()]


def compact_pretool_reason(decision: str, reason: str, code: str = "") -> str:
    """Format PreToolUse deny/ask reasons as STATUS/NEXT while keeping hard guards intact."""
    first_line = " ".join(str(reason).strip().splitlines()[:2]).strip()
    if decision == "ask":
        return format_compact_verdict(
            "WARN",
            "Ask the user for explicit approval before running this action.",
            detail=first_line,
        )
    if code == "workflow_entry_missing":
        next_cmd = "Run moru-hook start for this project before editing files."
    elif "worktree" in first_line.lower() or "branch" in first_line.lower():
        next_cmd = "Switch to an allowed task worktree or branch before retrying."
    else:
        next_cmd = "Fix the blocked condition above before retrying this tool."
    return format_compact_verdict("BLOCK", next_cmd, detail=first_line)
