"""Review subjects that are legitimately clean, and their refusal messages."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent_run_registry import registered_run
from support.native_probe_transport import NativeProbe


# Hygiene work removes things and leaves the checkout clean, so there is no
# diff for a review to attest. `state` joins branch and worktree because
# clearing the run store is the same shape: an explicitly destructive task
# whose whole result is what is no longer there. Without it such a task could
# be started and performed but never closed -- the gate refused the only
# outcome the work can produce, which is a rule that stops honest work rather
# than unsafe work.
REPO_HYGIENE_CONCERNS = frozenset({"branch", "state", "worktree"})
WRITING_EFFECTS = frozenset({"local_write", "git_write", "external_write", "destructive"})

SETTLED_RUN_STATES = frozenset({"completed", "cancelled"})


def _native_subject_bool(mode: str, payload: dict[str, Any]) -> bool | None:
    if not NativeProbe.available():
        return None
    reply = NativeProbe.request("--completion-probe", "review-subject-check", {"mode": mode, **payload})
    if isinstance(reply, dict) and set(reply) == {"allowed"} and type(reply["allowed"]) is bool:
        return reply["allowed"]
    return None


def _native_subject_refusal(kind: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    if not NativeProbe.available():
        return None
    return NativeProbe.request(
        "--completion-probe",
        "review-subject-check",
        {"mode": "refusal_details", "kind": kind, **payload},
    )


def _subject_probe_payload(
    args: Any,
    review_subject: dict[str, Any],
    review_paths: list[str],
) -> dict[str, Any] | None:
    evidence = getattr(args, "evidence", None)
    project = getattr(args, "project", None)
    if project is None or not all(isinstance(p, str) for p in review_paths):
        return None
    return {
        "review_subject_kind": str(review_subject.get("kind") or ""),
        "review_scope": str(getattr(args, "review_scope", "") or ""),
        "review_paths": list(review_paths),
        "project": str(project),
        "evidence": str(evidence) if evidence else None,
    }


def clean_read_only_pathspec_review(
    args: Any,
    review_subject: dict[str, Any],
    review_paths: list[str],
) -> bool:
    """Allow evidence-backed inspection of explicit files without inventing a diff."""

    probe_payload = _subject_probe_payload(args, review_subject, review_paths)
    if probe_payload is not None:
        native = _native_subject_bool("read_only_pathspec", probe_payload)
        if native is not None:
            return native
    if (
        review_subject.get("kind") == "commit-range"
        or getattr(args, "review_scope", "") != "pathspec"
        or not review_paths
        or not getattr(args, "evidence", None)
    ):
        return False
    try:
        payload = json.loads(Path(args.evidence).read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return False
    if not bool((payload.get("execution_mode") or {}).get("read_only")):
        return False

    return explicit_existing_review_paths(args.project, review_paths)

def clean_restored_pathspec_review(
    args: Any,
    review_subject: dict[str, Any],
    review_paths: list[str],
) -> bool:
    """Allow a write-authorized run to attest paths restored to committed bytes."""

    probe_payload = _subject_probe_payload(args, review_subject, review_paths)
    if probe_payload is not None:
        native = _native_subject_bool("restored_pathspec", probe_payload)
        if native is not None:
            return native
    if (
        review_subject.get("kind") == "commit-range"
        or getattr(args, "review_scope", "") != "pathspec"
        or not review_paths
        or not getattr(args, "evidence", None)
    ):
        return False
    try:
        payload = json.loads(Path(args.evidence).read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return False
    route = payload.get("route") or {}
    effective_effect = (
        ((route.get("request_classification") or {}).get("intent_envelope") or {}).get(
            "effective_effect"
        )
    )
    dirty_paths = {
        Path(path).as_posix()
        for path in ((route.get("surface_candidates") or {}).get("dirty_paths") or [])
        if isinstance(path, str) and path.strip()
    }
    requested_paths = {Path(path).as_posix() for path in review_paths}
    return (
        effective_effect in WRITING_EFFECTS
        and not bool((payload.get("execution_mode") or {}).get("read_only"))
        and requested_paths.issubset(dirty_paths)
        and explicit_existing_review_paths(args.project, review_paths)
    )

def clean_task_setup_pathspec_review(
    args: Any,
    review_subject: dict[str, Any],
    review_paths: list[str],
) -> bool:
    """Allow a clean task-setup run to attest the exact workflow policy it followed.

    A task route may create an external ticket plus a sibling branch/worktree and
    intentionally leave its protected checkout unchanged.  The follow-on worktree
    starts a separate implementation lifecycle, so manufacturing a source diff in
    the setup checkout would make the review subject less truthful, not more.
    """

    probe_payload = _subject_probe_payload(args, review_subject, review_paths)
    if probe_payload is not None:
        native = _native_subject_bool("task_setup_pathspec", probe_payload)
        if native is not None:
            return native
    if (
        review_subject.get("kind") == "commit-range"
        or getattr(args, "review_scope", "") != "pathspec"
        or not review_paths
        or not getattr(args, "evidence", None)
    ):
        return False
    try:
        payload = json.loads(Path(args.evidence).read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return False
    route = payload.get("route") or {}
    effective_effect = (
        ((route.get("request_classification") or {}).get("intent_envelope") or {}).get(
            "effective_effect"
        )
    )
    if route.get("command") != "task" or effective_effect not in {
        "git_write",
        "external_write",
    }:
        return False
    if not any(Path(path).as_posix().endswith("/task/SKILL.md") for path in review_paths):
        return False
    return explicit_existing_review_paths(args.project, review_paths)

def clean_repo_hygiene_review(
    args: Any,
    review_subject: dict[str, Any],
    review_paths: list[str],
) -> bool:
    """Allow a clean checkout after an explicitly destructive Git hygiene task."""

    probe_payload = _subject_probe_payload(args, review_subject, review_paths)
    if probe_payload is not None:
        native = _native_subject_bool("repo_hygiene", probe_payload)
        if native is not None:
            return native
    if (
        review_subject.get("kind") != "working-tree"
        or getattr(args, "review_scope", "") != "repo-hygiene"
        or review_paths
        or not getattr(args, "evidence", None)
    ):
        return False
    try:
        payload = json.loads(Path(args.evidence).read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return False
    route = payload.get("route") or {}
    effective_effect = (
        ((route.get("request_classification") or {}).get("intent_envelope") or {}).get(
            "effective_effect"
        )
    )
    concerns = {
        concern for concern in (route.get("concerns") or []) if isinstance(concern, str)
    }
    return (
        effective_effect == "destructive"
        and bool(REPO_HYGIENE_CONCERNS.intersection(concerns))
        and not bool((payload.get("execution_mode") or {}).get("read_only"))
    )

def explicit_existing_review_paths(project: Path, review_paths: list[str]) -> bool:
    """Return whether pathspec review paths are concrete existing project paths."""

    if all(isinstance(p, str) for p in review_paths):
        native = _native_subject_bool(
            "explicit_existing_paths",
            {"project": str(project), "review_paths": list(review_paths)},
        )
        if native is not None:
            return native
    project = Path(project).resolve()
    for raw_path in review_paths:
        if any(character in raw_path for character in "*?["):
            return False
        candidate = (project / raw_path).resolve()
        try:
            candidate.relative_to(project)
        except ValueError:
            return False
        if not candidate.exists():
            return False
    return True

def unavailable_structure_review(reason: str) -> dict[str, Any]:
    native = _native_subject_refusal("unavailable_structure", {"reason": reason})
    if isinstance(native, dict) and isinstance(native.get("structure"), dict):
        return native["structure"]
    return {
        "checked_paths": [],
        "checked_path_count": 0,
        "scope": "exact commit snapshot was unavailable",
        "warnings": [],
        "failures": [reason],
        "boundary_note_requirements": [],
        "net_deletion_limit": 0,
        "net_deletions": [],
        "discovery": {"path_metadata": {}},
    }

def invalid_review_subject_details(failure: str) -> list[str]:
    native = _native_subject_refusal("invalid_subject", {"failure": failure})
    if (isinstance(native, dict) and isinstance(native.get("details"), list)
            and all(isinstance(line, str) for line in native["details"])):
        return native["details"]
    details = [
        f"review subject: {failure}",
        "invocation request: provide an ordered, non-empty commit range whose base and "
        "head both resolve to commits in the target repository",
    ]
    if "must be an ancestor of head" in failure:
        # A moving base branch (`origin/develop` after a fetch) is no longer behind the
        # reviewed head, so naming it fails; the range to review starts where the
        # branch left it. Naming that fork point keeps the range ordered and exact.
        details.append(
            "invocation request: the base is not behind head, usually because the base branch moved "
            "after this branch was cut; pass the fork point instead, for example "
            "--review-base \"$(git merge-base <base> HEAD)\" (or HEAD~<n> for the last n commits)"
        )
    details.append(
        "review did not start, so no lifecycle checkpoint failed and repair-verify is not required"
    )
    return details

def settled_review_run_state(args: Any) -> str | None:
    """Return the terminal state bound to this review evidence, when present."""

    evidence = getattr(args, "evidence", None)
    if not evidence:
        return None
    evidence_path = Path(evidence)
    try:
        preflight = json.loads(evidence_path.read_text(encoding="utf-8"))
        run_id = str(preflight.get("agent_run_id") or "").strip()
        if not run_id:
            return None
        run = registered_run(args.project, evidence_path, run_id=run_id)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return None
    state = str((run or {}).get("state") or "")
    return state if state in SETTLED_RUN_STATES else None

def settled_review_run_invocation_failure_details(state: str) -> list[str]:
    native = _native_subject_refusal("settled_run", {"state": state})
    if (isinstance(native, dict) and isinstance(native.get("details"), list)
            and all(isinstance(line, str) for line in native["details"])):
        return native["details"]
    return [
        f"review lifecycle: bound run is already {state}; its gate ledger remains immutable",
        "invocation request: carry the same bounded objective and approvals into a fresh "
        "start/preflight binding, then rerun review against the current worktree",
        "review did not start, so the terminal run has no failed checkpoint to repair; "
        "do not run repair-verify or try to revive the settled run",
    ]

def empty_review_scope_invocation_failure_details(
    failure: str,
    review_scope: str,
    suggested_range: str = "",
) -> list[str]:
    native = _native_subject_refusal(
        "empty_scope",
        {"failure": failure, "review_scope": review_scope, "suggested_range": suggested_range},
    )
    if (isinstance(native, dict) and isinstance(native.get("details"), list)
            and all(isinstance(line, str) for line in native["details"])):
        return native["details"]
    details = [
        f"review scope: {review_scope}",
        f"review scope guard: {failure}",
        "invocation request: run the review hook before commit in the worktree that owns "
        "the changed paths; for an existing commit, complete the commit-review workflow and "
        "invoke this hook with --review-scope commit-range, --review-base, and --review-head",
        "no-diff cleanup: a branch, worktree, stash or other project-state cleanup that "
        "leaves nothing to review belongs to `start --command cleanup`, which records "
        "cleanup gates and needs no review; a route that still requires review accepts it "
        "only from a run started with --approved-effect destructive and --concern "
        f"{' or '.join(sorted(REPO_HYGIENE_CONCERNS))}, with this hook rerun with "
        "--review-scope repo-hygiene",
    ]
    if suggested_range:
        details.append(f"committed branch, rerun the same review with {suggested_range}")
    details.append(
        "review did not start, so no lifecycle checkpoint failed and repair-verify is not required"
    )
    return details
