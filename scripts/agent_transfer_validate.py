"""Prove a source run may be settled before anything settles it.

Split from `agent_transfer_cancel.py` because deciding whether a transfer is
legitimate and performing the settlement are separate jobs that grew together
past the per-file budget. This half answers one question -- do these two runs
describe the same request in the same repository, with the replacement
complete and the source checkout clean -- and returns findings rather than
acting on them, so the execution half can call it, and a reader can audit the
conditions without reading the transaction.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from agent_run_registry import (
    TRANSFER_CANCELLABLE_RUN_STATES,
    ledger_writable_run_claim_is_owned,
    paused_run_is_owned,
    registered_run,
)
from agent_runtime_session import same_runtime_session
from support.native_probe_transport import NativeProbe


def _native_validate_transfer_checks(
    *,
    paths: dict[str, bool],
    git_facts: dict[str, bool],
    source_run: dict[str, Any],
    replacement_run: dict[str, Any],
    session: dict[str, bool],
) -> list[str] | None:
    reply = NativeProbe.request(
        "--completion-probe",
        "hook-transfer-cancel-policy",
        {
            "kind": "validate_transfer_checks",
            "paths": paths,
            "git": git_facts,
            "source_run": source_run,
            "replacement_run": replacement_run,
            "session": session,
        },
    )
    if (
        not isinstance(reply, dict)
        or set(reply) != {"failures"}
        or not isinstance(reply["failures"], list)
        or not all(isinstance(item, str) for item in reply["failures"])
    ):
        return None
    # Fail closed against forged empty failures on core transfer invariants.
    if not reply["failures"] and (
        paths["same_evidence"]
        or paths["same_project"]
        or not git_facts["same_common_dir"]
        or not git_facts["git_status_ok"]
        or git_facts["git_status_dirty"]
        or not source_run["registered"]
        or not source_run["cancellable"]
        or not source_run["owned"]
        or not replacement_run["registered"]
        or not replacement_run["completed"]
        or not source_run["request_fingerprint"]
        or source_run["request_fingerprint"] != replacement_run["request_fingerprint"]
        or not session["same_session"]
    ):
        return None
    return reply["failures"]


def validate_transfer(
    source_project: Path,
    rules: Path,
    source_evidence: Path | None,
    replacement_evidence: Path | None,
) -> tuple[list[str], dict[str, Any]]:
    failures: list[str] = []
    if source_evidence is None or replacement_evidence is None:
        return ["cancel requires --evidence and --replacement-evidence"], {}
    source_payload = read_preflight(source_evidence, "source", failures)
    replacement_payload = read_preflight(replacement_evidence, "replacement", failures)
    if failures:
        return failures, {}

    source_payload_project = payload_project(source_payload, "source", failures)
    replacement_project = payload_project(replacement_payload, "replacement", failures)
    if source_payload_project is None or replacement_project is None:
        return failures, {}
    source_rules = payload_path(source_payload, "rules", "source", failures)
    replacement_rules = payload_path(
        replacement_payload, "rules", "replacement", failures
    )
    source_common_dir = git_common_dir(source_project)
    replacement_common_dir = git_common_dir(replacement_project)
    status = git(source_project, "status", "--porcelain=v1", "--untracked-files=all")
    source_run = registered_run(
        source_project,
        source_evidence,
        run_id=str(source_payload.get("agent_run_id") or ""),
    )
    replacement_run = registered_run(
        replacement_project,
        replacement_evidence,
        run_id=str(replacement_payload.get("agent_run_id") or ""),
    )
    source_owned = bool(
        source_run
        and (
            paused_run_is_owned(source_run)
            or ledger_writable_run_claim_is_owned(
                source_project,
                source_evidence,
                str(source_run.get("run_id") or ""),
            )
        )
    )
    source_session = source_payload.get("runtime_session")
    replacement_session = replacement_payload.get("runtime_session")
    source_session_present = isinstance(source_session, dict) and bool(
        source_session.get("session_id")
    )
    same_sess = (
        _same_session(source_session, source_run, replacement_session, replacement_run)
        if source_session_present
        else False
    )
    native_failures = _native_validate_transfer_checks(
        paths={
            "source_project_matches": source_payload_project == source_project.resolve(),
            "source_rules_matches": source_rules == rules.resolve(),
            "replacement_rules_matches": replacement_rules == rules.resolve(),
            "same_evidence": source_evidence.resolve() == replacement_evidence.resolve(),
            "same_project": source_project.resolve() == replacement_project.resolve(),
        },
        git_facts={
            "source_is_checkout": is_checkout(source_project),
            "replacement_is_checkout": is_checkout(replacement_project),
            "same_common_dir": (
                source_common_dir is not None
                and replacement_common_dir is not None
                and source_common_dir == replacement_common_dir
            ),
            "git_status_ok": status.returncode == 0,
            "git_status_dirty": bool(status.stdout.strip()) if status.returncode == 0 else False,
        },
        source_run={
            "registered": source_run is not None,
            "cancellable": bool(
                source_run and source_run.get("state") in TRANSFER_CANCELLABLE_RUN_STATES
            ),
            "owned": source_owned,
            "request_fingerprint": str((source_run or {}).get("request_fingerprint") or ""),
            "command": str((source_run or {}).get("command") or ""),
        },
        replacement_run={
            "registered": replacement_run is not None,
            "completed": bool(replacement_run and replacement_run.get("state") == "completed"),
            "request_fingerprint": str((replacement_run or {}).get("request_fingerprint") or ""),
            "command": str((replacement_run or {}).get("command") or ""),
        },
        session={
            "source_present": source_session_present,
            "same_session": same_sess,
        },
    )
    if native_failures is not None:
        failures.extend(native_failures)
        return failures, {
            "source_run": source_run,
            "replacement_run": replacement_run,
        }
    if source_payload_project != source_project.resolve():
        failures.append("source evidence does not belong to --project")
    if source_rules != rules.resolve():
        failures.append("source evidence does not use --rules")
    if replacement_rules != rules.resolve():
        failures.append("replacement evidence does not use the same rules root")
    if source_evidence.resolve() == replacement_evidence.resolve():
        failures.append("replacement evidence must name a different run")
    if not is_checkout(source_project):
        failures.append("source project must be a Git checkout")
    if not is_checkout(replacement_project):
        failures.append("replacement project must be a Git checkout")
    if source_project.resolve() == replacement_project.resolve():
        failures.append("replacement must run in a different checkout of the same repository")
    if (
        source_common_dir is None
        or replacement_common_dir is None
        or source_common_dir != replacement_common_dir
    ):
        failures.append("source and replacement must share one Git common directory")
    if status.returncode != 0:
        failures.append("source checkout Git status could not be verified")
    elif status.stdout.strip():
        failures.append("source checkout has tracked or untracked changes")
    if source_run is None:
        failures.append("source run is not registered for its evidence")
    elif source_run.get("state") not in TRANSFER_CANCELLABLE_RUN_STATES:
        failures.append("source run is already terminal or not cancellable")
    elif not source_owned:
        failures.append("source run is not owned by the current runtime session")
    if replacement_run is None:
        failures.append("replacement run is not registered for its evidence")
    elif replacement_run.get("state") != "completed":
        failures.append("replacement run has not completed successfully")
    if source_run and replacement_run:
        if not source_run.get("request_fingerprint"):
            failures.append("source request fingerprint is missing")
        if source_run.get("request_fingerprint") != replacement_run.get("request_fingerprint"):
            failures.append("source and replacement requests do not match")
        if source_run.get("command") != replacement_run.get("command"):
            failures.append("source and replacement workflow routes do not match")
    if not source_session_present:
        failures.append("source runtime session is missing")
    elif not same_sess:
        failures.append("source and replacement runtime sessions do not match")
    return failures, {
        "source_run": source_run,
        "replacement_run": replacement_run,
    }


def _same_session(
    source_session: dict[str, Any],
    source_run: dict[str, Any] | None,
    replacement_session: object,
    replacement_run: dict[str, Any] | None,
) -> bool:
    """Whether both runs name one runtime session, each at its own generation.

    A resume re-stamps the binding with its ``resume_generation``, so a source
    the session paused and resumed no longer equals the replacement's bare
    binding although both name the same session. Comparing whole dicts refused
    exactly the transfer this exists for. Each stamp is still checked against
    its own registry record, so a stale generation keeps failing.
    """

    identity = {
        "runtime": source_session.get("runtime"),
        "session_id": source_session.get("session_id"),
    }
    return same_runtime_session(
        source_session, identity, resume_generation=_generation(source_run)
    ) and same_runtime_session(
        replacement_session, identity, resume_generation=_generation(replacement_run)
    )


def _generation(run: dict[str, Any] | None) -> int | None:
    return None if run is None else int(run.get("resume_generation") or 0)


def read_preflight(path: Path, label: str, failures: list[str]) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        failures.append(f"{label} evidence is missing or malformed")
        return {}
    if not isinstance(payload, dict) or not payload.get("agent_run_id"):
        failures.append(f"{label} evidence is not a registered run preflight")
        return {}
    return payload


def payload_project(
    payload: dict[str, Any],
    label: str,
    failures: list[str],
) -> Path | None:
    raw = payload.get("project")
    if not isinstance(raw, str) or not raw:
        failures.append(f"{label} evidence has no project")
        return None
    project = Path(raw).resolve()
    if not project.is_dir():
        failures.append(f"{label} project does not exist")
        return None
    return project


def payload_path(
    payload: dict[str, Any],
    field: str,
    label: str,
    failures: list[str],
) -> Path | None:
    raw = payload.get(field)
    if not isinstance(raw, str) or not raw:
        failures.append(f"{label} evidence has no {field}")
        return None
    return Path(raw).resolve()


def is_checkout(project: Path) -> bool:
    """A main checkout carries a `.git` directory; a linked worktree a `.git` file."""

    marker = project / ".git"
    return marker.is_dir() or marker.is_file()


def git_common_dir(project: Path) -> Path | None:
    result = git(project, "rev-parse", "--git-common-dir")
    if result.returncode != 0 or not result.stdout.strip():
        return None
    common = Path(result.stdout.strip())
    return (project / common).resolve() if not common.is_absolute() else common.resolve()


def git(project: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-C", str(project), *arguments],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return subprocess.CompletedProcess([], 1, "", "")
