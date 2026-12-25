"""Hard Safety Guard vs Optional PreToolUse layer fault-isolation contract.

Owner: explicit separation between always-on Hard Safety Guards and
fault-isolated Optional/Advisory PreToolUse layers so an exception in an
optional layer can never fail-open a hard guard.
Allowed imports: stdlib (collections.abc, pathlib, typing) and
workflow_core_profile.is_core_profile.
Forbidden imports: subprocess execution, network access, file mutation, or
bypassing any hard safety guard.
Callers/tests: claude_pretool_gate (decide, _decide_with_scope_firewall,
_isolated_checkout_verdict), tests/test_claude_pretool_guard_layers.py.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

T = TypeVar("T")

HARD_SAFETY_GUARDS = (
    "checkout_removal",
    "read_only_mutation",
    "worktree_isolation",
    "publication_hold",
    "workflow_entry",
)

OPTIONAL_PRETOOL_LAYERS = (
    "hidden_worker",
    "project_leader",
    "unread_required_docs",
    "stage_advice",
    "scope_firewall",
    "file_sprawl_budget",
    "auto_start",
)


def run_optional_advisory(
    layer: str,
    fn: Callable[[], None],
    *,
    on_error: Callable[[Exception, str], None] | None = None,
) -> bool:
    """Run an optional advisory hook without ever failing open a hard guard."""
    try:
        fn()
        return True
    except Exception as error:  # noqa: BLE001 - optional layer must never abort hard guards
        if on_error is not None:
            on_error(error, f"optional {layer} check was skipped")
        return False


def run_optional_denial(
    layer: str,
    fn: Callable[[], T | None],
    *,
    on_error: Callable[[Exception, str], None] | None = None,
) -> T | None:
    """Run an optional denial check without ever failing open a hard guard."""
    try:
        return fn()
    except Exception as error:  # noqa: BLE001 - optional layer must never abort hard guards
        if on_error is not None:
            on_error(error, f"optional {layer} check was skipped")
        return None


def should_skip_optional_sprawl(root: Path | None) -> bool:
    """Skip optional file-sprawl budget under the small-model Core profile."""
    try:
        from workflow_core_profile import is_core_profile
    except ImportError:
        return False
    return is_core_profile(project=root)
