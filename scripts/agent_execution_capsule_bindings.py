"""Identity and evidence bindings used by execution-capsule validation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent_execution_capsule_state import (
    exact_capsule_policy,
    git_state,
    native_capsule_probe,
    sha256_file,
)
from agent_gate_evidence import read_gate_evidence_ledger
from agent_route_state import preflight_evidence_sha256, route_fingerprint


def preflight_identity_failures(
    evidence_path: Path,
    project: Path,
    rules: Path,
) -> list[str]:
    try:
        preflight = json.loads(evidence_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return exact_capsule_policy("capsule-binding-checks", {
            "mode": "preflight_identity", "preflight_available": False, "preflight_is_object": False,
        }, {"failures": ["execution capsule preflight identity is unavailable"]})["failures"]
    if not isinstance(preflight, dict):
        return exact_capsule_policy("capsule-binding-checks", {
            "mode": "preflight_identity", "preflight_available": True, "preflight_is_object": False,
        }, {"failures": ["execution capsule preflight identity is malformed"]})["failures"]
    try:
        recorded_project = str(Path(str(preflight["project"])).expanduser().resolve())
    except (KeyError, OSError, RuntimeError, ValueError):
        recorded_project = None
    try:
        recorded_rules = str(Path(str(preflight["rules"])).expanduser().resolve())
    except (KeyError, OSError, RuntimeError, ValueError):
        recorded_rules = None
    resolved_evidence = evidence_path.resolve()
    state = project / ".moru"
    state_symlink = state.is_symlink()
    within_state = resolved_evidence.is_relative_to(state)
    proj_str, rules_str = str(project), str(rules)
    failures: list[str] = []
    if recorded_project != proj_str:
        failures.append("execution capsule preflight project identity does not match")
    if recorded_rules != rules_str:
        failures.append("execution capsule preflight rules identity does not match")
    if state_symlink or not within_state:
        failures.append(
            "execution capsule preflight evidence is outside the current project evidence root"
        )
    return exact_capsule_policy("capsule-binding-checks", {
        "mode": "preflight_identity", "preflight_available": True, "preflight_is_object": True,
        "project": proj_str, "rules": rules_str,
        "recorded_project": recorded_project, "recorded_rules": recorded_rules,
        "state_is_symlink": state_symlink, "evidence_within_state": within_state,
    }, {"failures": failures})["failures"]


def gate_ledger_failures(
    ledger_path: Path,
    evidence_path: Path,
    route: dict[str, Any],
) -> list[str]:
    ledger = read_gate_evidence_ledger(ledger_path)
    if not ledger:
        return ["execution capsule parent gate ledger is missing"]
    if not isinstance(ledger, dict):
        return ["execution capsule parent gate ledger is malformed"]
    if ledger.get("invalid_json"):
        return ["execution capsule parent gate ledger is not valid JSON"]
    canonical_evidence_path = str(evidence_path.resolve())
    recorded_evidence = ledger.get("preflight_evidence")
    try:
        recorded_evidence_path = str(Path(str(recorded_evidence)).expanduser().resolve())
    except (OSError, RuntimeError, ValueError):
        recorded_evidence_path = ""
    observed_hash = preflight_evidence_sha256(evidence_path)
    observed_route = route_fingerprint(route)
    native = native_capsule_probe("capsule-ledger", {
        "ledger": ledger,
        "recorded_path": recorded_evidence_path,
        "observed_path": canonical_evidence_path,
        "observed_hash": observed_hash,
        "observed_route": observed_route,
    })
    if native is not None:
        failures = native.get("failures")
        if type(failures) is list and all(type(item) is str for item in failures):
            return failures
    failures: list[str] = []
    if ledger.get("schema_version") != 1:
        failures.append("execution capsule parent gate ledger schema does not match")
    if recorded_evidence_path != canonical_evidence_path:
        failures.append("execution capsule parent gate ledger preflight path does not match")
    if ledger.get("preflight_evidence_sha256") != observed_hash:
        failures.append("execution capsule parent gate ledger preflight hash does not match")
    if ledger.get("route_fingerprint") != observed_route:
        failures.append("execution capsule parent gate ledger route does not match")
    entries = ledger.get("entries")
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        failures.append("execution capsule parent gate ledger entries are malformed")
    elif not any(
        entry.get("gate") == "request intake"
        and entry.get("status") == "SUCCESS"
        and isinstance(entry.get("evidence"), str)
        and bool(entry["evidence"].strip())
        for entry in entries
    ):
        failures.append(
            "execution capsule parent gate ledger lacks request intake SUCCESS evidence"
        )
    return failures


def file_binding_failures(
    record: dict[str, Any],
    path: Path,
    label: str,
) -> list[str]:
    file_exists = path.is_file()
    actual_sha = sha256_file(path) if file_exists else None
    failures = (
        []
        if record["filename"] == path.name
        else [f"execution capsule {label} filename does not match"]
    )
    if not file_exists:
        failures.append(f"execution capsule {label} is missing")
    elif record["sha256"] != actual_sha:
        failures.append(f"execution capsule {label} hash does not match")
    return exact_capsule_policy("capsule-binding-checks", {
        "mode": "file_binding", "recorded_filename": record["filename"],
        "actual_filename": path.name, "recorded_sha256": record["sha256"],
        "file_exists": file_exists, "actual_sha256": actual_sha, "label": label,
    }, {"failures": failures})["failures"]


def git_binding_failures(
    record: dict[str, Any],
    path: Path,
    label: str,
    *,
    current: dict[str, str] | None = None,
) -> list[str]:
    try:
        current = current or git_state(path)
    except (OSError, RuntimeError):
        return exact_capsule_policy("capsule-binding-checks", {
            "mode": "git_binding", "label": label, "current_available": False,
        }, {"failures": [f"execution capsule {label} git state is unavailable"]})["failures"]
    failures = []
    if record["head"] != current["head"]:
        failures.append(f"execution capsule {label} git HEAD changed")
    if record["worktree_fingerprint"] != current["worktree_fingerprint"]:
        failures.append(f"execution capsule {label} worktree status changed")
    return exact_capsule_policy("capsule-binding-checks", {
        "mode": "git_binding", "label": label, "current_available": True,
        "recorded_head": record["head"], "recorded_fingerprint": record["worktree_fingerprint"],
        "current_head": current["head"], "current_fingerprint": current["worktree_fingerprint"],
    }, {"failures": failures})["failures"]
