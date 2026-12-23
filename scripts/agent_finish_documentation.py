"""Finish-time documentation exceptions for the source-doc snapshot."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from agent_execution_capsule_docs import validated_required_doc_update_receipt
from agent_gate_evidence import (SCHEMA_VERSION, gate_evidence_path_for_preflight,
                                 ledger_matches_snapshot, read_gate_evidence_ledger)
from agent_route_state import preflight_evidence_sha256, required_docs_for_route
from support.native_probe_transport import NativeProbe


def documented_required_doc_updates(
    *,
    evidence_path: Path,
    route: dict[str, Any],
) -> dict[str, dict[str, str]]:
    """Return exact required-doc updates backed by trusted final-byte receipts."""

    required_docs = set(required_docs_for_route(route))
    if not required_docs:
        return {}
    ledger = read_gate_evidence_ledger(gate_evidence_path_for_preflight(evidence_path))
    if not isinstance(ledger, dict) or not isinstance(ledger.get("entries"), list):
        return {}
    candidates = _latest_doc_candidates(ledger["entries"], required_docs)
    if not candidates:
        return {}
    try:
        digest = preflight_evidence_sha256(evidence_path)
        if not ledger_matches_snapshot(ledger, evidence_path, route, preflight_sha=digest):
            return {}
    except (OSError, RuntimeError, ValueError):
        return {}
    # Never serialize unrelated execution logs, snapshots or documentation prose.
    compact = {key: ledger[key] for key in (
        "schema_version", "preflight_evidence", "preflight_evidence_sha256", "route_fingerprint",
    )}
    compact["entries"] = [{"gate": "documentation", "status": "SUCCESS", "fields": fields}
                          for fields in candidates.values()]
    try:
        native = NativeProbe.request(
            "--completion-probe",
            "finish-doc-required-updates",
            {
                "ledger": compact,
                "required_docs": sorted(candidates),
                "expected_schema_version": SCHEMA_VERSION,
                "expected_preflight_path": str(evidence_path.resolve()),
                "expected_preflight_sha256": digest,
                "expected_route_fingerprint": compact["route_fingerprint"],
            },
        )
    except (OSError, RuntimeError, ValueError):
        native = None
    # A stale probe must not authorize a different target, version or final byte sequence.
    updates = native.get("updates") if type(native) is dict and set(native) == {"updates"} else None
    if (type(updates) is dict and updates.keys() == candidates.keys()
            and all(type(updates[path]) is dict and updates[path] == validated_required_doc_update_receipt(fields)
                    for path, fields in candidates.items())):
        return updates
    return {path: receipt for path, fields in candidates.items()
            if (receipt := validated_required_doc_update_receipt(fields)) is not None}


def _latest_doc_candidates(entries, required_docs):
    """Keep only the last decision per routed document, including revocations."""
    candidates = {}
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("gate") != "documentation":
            continue
        fields = entry.get("fields") or {}
        if not isinstance(fields, dict):
            return {}
        target = str(fields.get("target", "")).strip()
        if target not in required_docs:
            continue
        candidates.pop(target, None)
        if entry.get("status") != "SUCCESS":
            continue
        # `unchanged` is accepted alongside `updated` because a concurrent
        # session can rewrite a shared required document mid-run. That run did
        # not change the document, so `updated` would be a false claim; the
        # receipt still binds the bytes it re-read, and the writer computes
        # them either way.
        decision = str(fields.get("decision", "")).strip().lower()
        if decision not in {"updated", "unchanged"}:
            continue
        receipt = {key: str(fields[key]) for key in (
            "artifact_receipt_version", "baseline_sha256", "final_sha256", "final_size_bytes",
        ) if key in fields}
        if len(receipt) == 4:
            candidates[target] = {"target": target, "decision": decision, **receipt}
    return candidates


def required_doc_target_failures(*, target: str, route: dict[str, Any]) -> list[str]:
    """Reject a combined documentation target that embeds a required-doc path.

    Required-document snapshot exceptions are exact-path capabilities.  A
    documentation record may describe other artifacts freely, but once it
    names a routed required doc it must dedicate one record to that exact path.
    This keeps the exception finite and prevents a late, opaque finish failure.
    """

    normalized = target.strip()
    required_docs = set(required_docs_for_route(route))
    if not normalized or normalized in required_docs:
        return []
    native = NativeProbe.request(
        "--completion-probe",
        "finish-doc-target-check",
        {"target": target, "required_docs": sorted(required_docs)},
    )
    if native is not None and set(native) == {"failures"}:
        failures = native["failures"]
        if isinstance(failures, list) and all(isinstance(item, str) for item in failures):
            return failures
    embedded = sorted(
        path for path in required_docs if _contains_standalone_path(normalized, path)
    )
    if not embedded:
        return []
    return [
        "documentation target embeds route required_docs but is not one exact "
        "route-relative path: "
        + ", ".join(embedded)
        + "; record one documentation SUCCESS entry per required doc"
    ]


def _contains_standalone_path(value: str, path: str) -> bool:
    """Return whether ``path`` appears as one complete path token in ``value``."""

    path_character = r"[\w./\\-]"
    pattern = rf"(?<!{path_character}){re.escape(path)}(?!{path_character})"
    return re.search(pattern, value) is not None
