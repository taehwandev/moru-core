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
from collections.abc import Mapping


WORKFLOW_PROFILE_ENV = "MORU_WORKFLOW_PROFILE"
COMPACT_HOOKS_ENV = "MORU_COMPACT_HOOKS"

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
CORE_TEST_GATE = "tests"


def active_workflow_profile(env: Mapping[str, str] | None = None) -> str:
    """Return active profile (`core`, `standard`, or `advanced`); default `standard`."""
    source = os.environ if env is None else env
    raw = str(source.get(WORKFLOW_PROFILE_ENV) or "").strip().lower()
    return raw if raw in VALID_PROFILES else "standard"


def is_core_profile(env: Mapping[str, str] | None = None) -> bool:
    return active_workflow_profile(env) == "core"


def is_compact_output(env: Mapping[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    if is_core_profile(source):
        return True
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

    - lookup: 0 ceremony gates (answer directly from read-only evidence)
    - change: observed `tests` only (no mandatory retrospective or manual ledger)
    - publish: 0 extra ceremony gates (review + commit readiness + strict audit)
    """
    tier = core_tier_for_command(command)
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
