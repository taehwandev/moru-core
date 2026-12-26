"""Gate ledger helpers for the Moru Core hook CLI."""

from __future__ import annotations

import argparse
import json
import uuid
from pathlib import Path
from typing import Any

from agent_delegation_plan import (
    MULTI_AGENT_ROUTE_GATES,
    read_delegation_plan,
    validate_delegation_plan_evidence,
)
from agent_gate_evidence import (
    GateEvidenceAccessError,
    bind_gate_evidence_to_capsule,
    canonical_gate_fields,
    missing_structured_gate_fields,
    merge_gate_evidence_from_ledger,
    parse_field,
    record_gate_evidence,
    record_many_gate_evidence,
    reset_gate_evidence_ledger,
    synthesize_gate_evidence,
)
from agent_gate_record_template import (
    GateRecordRejected,
    content_rejection_hints,
    gate_record_template,
    remaining_gate_requirement_lines,
    remaining_gate_template_lines,
)
from agent_finish_gate_policy import MULTI_AGENT_GATE, validate_gate_records
from agent_finish_check_steps import validate_recorded_grill_me_evidence
from agent_finish_documentation import required_doc_target_failures
from agent_hook_runtime import finish_with_result
from agent_review_structure_preview import structure_review_preview
from agent_route_state import required_docs_for_route
from agent_skill_catalog import skill_ids_from_doc_paths
from agent_run_registry import SETTLED_RUN_STATES
from agent_runtime_session import (
    resolve_owned_runtime_evidence,
    resolve_runtime_evidence,
    runtime_session,
)
from agent_gate_reuse import GateEvidenceReuse
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe


HOOK_OWNED_GATES = frozenset({"review hook"})


def preflight_evidence_path(args: argparse.Namespace) -> Path:
    """Resolve the evidence path this hook reads and writes.

    This function does not name the timing sink, though it knows the run
    directory. Anything that resolves an evidence path would then be naming
    one, and the test suite resolves plenty against this very repository: it
    wrote its own process lifetime into live runs as 22-27 second hooks that
    were never invoked. The hook CLI names the sink once, for itself.
    """

    if args.evidence:
        return args.evidence
    run_id = str(getattr(args, "resume_run_id", "") or "").strip()
    if (
        run_id
        and getattr(args, "hook", "") not in {"start", "resume"}
        and len(run_id) == 32
        and all(ch in "0123456789abcdef" for ch in run_id)
    ):
        candidate = (
            project_state_dir_target(args.project) / "runs" / run_id / "preflight.json"
        )
        if candidate.is_file() and not candidate.is_symlink():
            args.evidence = candidate
            return candidate
    session = runtime_session()
    if session and getattr(args, "hook", "") != "start":
        active = resolve_runtime_evidence(args.project, session)
        if active is not None:
            args.evidence = active
            return active
        # After a failed finish the run is `failed`, outside the active set,
        # and the fallback below is a legacy preflight from some other task:
        # recording the missing gate there and retrying finish failed again
        # on a route the agent never ran. The failed run is the one to repair.
        failed = resolve_runtime_evidence(
            args.project, session, frozenset({"failed"}), latest_of_several=True
        )
        completed = resolve_runtime_evidence(
            args.project, session, frozenset({"completed"}), latest_of_several=True
        )
        if failed is not None and (
            completed is None or _last_moved(failed) > _last_moved(completed)
        ):
            args.evidence = failed
            return failed
        # The legacy file below belongs to whichever task last wrote it. A
        # session whose own run here already settled -- finished, or cancelled
        # when its work moved to a linked worktree -- is answered about that
        # run instead. Observed live: a finish read a three-month-old legacy
        # preflight, compared its AGENTS.md hash with today's file and failed
        # on a file nobody had changed. `cancel` settles runs, so a settled one
        # is never its subject: it keeps reporting that none is settleable.
        settled = None if getattr(args, "hook", "") == "cancel" else resolve_runtime_evidence(
            args.project, session, SETTLED_RUN_STATES, latest_of_several=True
        )
        if settled is not None:
            args.evidence = settled
            return settled
    elif getattr(args, "hook", "") != "start":
        active = resolve_owned_runtime_evidence(args.project)
        if active is not None:
            args.evidence = active
            return active
        failed = resolve_owned_runtime_evidence(
            args.project, frozenset({"failed"}), latest_of_several=True
        )
        completed = resolve_owned_runtime_evidence(
            args.project, frozenset({"completed"}), latest_of_several=True
        )
        if failed is not None and (
            completed is None or _last_moved(failed) > _last_moved(completed)
        ):
            args.evidence = failed
            return failed
        settled = None if getattr(args, "hook", "") == "cancel" else resolve_owned_runtime_evidence(
            args.project, SETTLED_RUN_STATES, latest_of_several=True
        )
        if settled is not None:
            args.evidence = settled
            return settled
    if getattr(args, "hook", "") == "start":
        generated = (
            project_state_dir_target(args.project) / "runs" / uuid.uuid4().hex / "preflight.json"
        )
        args.evidence = generated
        args.generated_start_evidence = True
        return generated
    return project_state_dir_target(args.project) / "preflight.json"


def _last_moved(evidence: Path) -> float:
    """When anything in this run's directory last changed (0 if unreadable)."""

    try:
        return max(path.stat().st_mtime for path in evidence.parent.iterdir())
    except (OSError, ValueError):
        return 0.0


def gate_hook(args: argparse.Namespace) -> int:
    fields: dict[str, str] = {}
    for raw_field in args.field:
        try:
            key, value = parse_field(raw_field)
        except ValueError as error:
            return _gate_failure(args, "gate", error, invocation_error=True)
        fields[key] = value
    try:
        entry = record_hook_gate(
            args,
            args.gate_name,
            args.gate_evidence or "",
            fields,
            args.source,
            args.status,
        )
    except json.JSONDecodeError as error:
        return _gate_failure(args, "gate", error, invocation_error=False)
    except ValueError as error:
        return _gate_failure(args, "gate", error, invocation_error=True)
    except GateEvidenceAccessError as error:
        return _gate_failure(args, "gate", error, invocation_error=True)
    except FileNotFoundError as error:
        return _gate_failure(args, "gate", error, invocation_error=True)
    except PermissionError as error:
        return _gate_failure(args, "gate", error, invocation_error=True)
    except OSError as error:
        return _gate_failure(args, "gate", error, invocation_error=False)
    entry_gates = [entry["gate"]] if entry else []
    progress, details = _hook_progress_and_summary(args, "gate", entry_gates, 0)
    if entry:
        details.extend(_auto_bridge_retrospective_if_needed(args, [entry]))
        from agent_completion_checks import quality_notes
        details.extend(quality_notes([entry]))
    details.extend(_remaining_gate_requirement_lines(args, progress))
    return finish_with_result(
        "gate",
        True,
        details,
        args.output,
        {"gate_evidence": entry, "gate_progress": progress},
        args.repair_cycle,
    )


_IGNORED_HOOK_OWNED = (
    "review hook record ignored: the review hook records its own gate; "
    "no separate record is needed"
)


def gate_batch_hook(args: argparse.Namespace) -> int:
    try:
        records, prepared = _gate_records_from_args(args)
    except (OSError, json.JSONDecodeError, ValueError) as error:
        return _gate_failure(args, "gate-batch", error, invocation_error=True)
    try:
        entries = record_hook_gate_batch(args, records, prepared=prepared)
    except json.JSONDecodeError as error:
        return _gate_failure(args, "gate-batch", error, invocation_error=False)
    except ValueError as error:
        return _gate_failure(args, "gate-batch", error, invocation_error=True)
    except GateEvidenceAccessError as error:
        return _gate_failure(args, "gate-batch", error, invocation_error=True)
    except FileNotFoundError as error:
        return _gate_failure(args, "gate-batch", error, invocation_error=True)
    except PermissionError as error:
        return _gate_failure(args, "gate-batch", error, invocation_error=True)
    except OSError as error:
        return _gate_failure(args, "gate-batch", error, invocation_error=False)
    ignored = int(getattr(args, "ignored_hook_owned_gates", 0) or 0)
    progress, details = _hook_progress_and_summary(
        args, "gate-batch", [entry["gate"] for entry in entries], ignored
    )
    details.extend(_auto_bridge_retrospective_if_needed(args, entries))
    from agent_completion_checks import quality_notes
    details.extend(quality_notes(entries))
    details.extend(_remaining_gate_requirement_lines(args, progress))
    return finish_with_result(
        "gate-batch",
        True,
        details,
        args.output,
        {"gate_evidence": entries, "gate_progress": progress},
        args.repair_cycle,
    )


def _remaining_gate_requirement_lines(args: argparse.Namespace, progress: dict[str, Any]) -> list[str]:
    """Print remaining gates, each gate's required fields, and any structure-review preview."""

    remaining = progress.get("remaining_gates")
    if remaining is None:
        return ["Remaining route gates: unavailable; inspect the ledger before finish."]
    loaded: set[str] = set()
    try:
        route = json.loads(preflight_evidence_path(args).read_text(encoding="utf-8")).get("route") or {}
        loaded = skill_ids_from_doc_paths(required_docs_for_route(route) or [])
    except (OSError, ValueError, KeyError, TypeError):
        loaded = set()
    lines = remaining_gate_requirement_lines(remaining, loaded)
    lines.append("Snapshot; finish still validates evidence/freshness.")
    if "review hook" in remaining:
        lines.extend(structure_review_preview(args.project))
    return lines


def gate_template_hook(args: argparse.Namespace) -> int:
    """Reprint the bound run's remaining gates as fill-in records; records nothing.

    After a context compaction the start output that listed the fields is gone,
    and agents rebuilt it by reading this package's source instead.
    """
    progress = _gate_progress(args)
    if progress["remaining_gates"] is None:
        error = ValueError("no readable bound run ledger; pass --evidence <the run's preflight.json>")
        return _gate_failure(args, "gate-batch", error, invocation_error=True)
    route = json.loads(preflight_evidence_path(args).read_text(encoding="utf-8"))["route"]
    loaded = skill_ids_from_doc_paths(required_docs_for_route(route) or [])
    details = remaining_gate_template_lines(progress["remaining_gates"], loaded)
    if "retrospective check" in route.get("gates", []):
        from agent_finish_retrospective_default import friction_summary
        details.append(friction_summary(preflight_evidence_path(args)))
    return finish_with_result(
        "gate-batch", True, details, args.output, {"gate_progress": progress}, args.repair_cycle
    )


def _hook_progress_and_summary(
    args: argparse.Namespace, hook: str, entry_gates: list[str], ignored_hook_owned: int,
) -> tuple[dict[str, Any], list[str]]:
    """Bind native progress and any fallback to the same post-write ledger."""
    progress = {"remaining_gates": None, "ledger_complete": False}
    try:
        progress, gates, evidence = _bound_gate_progress(args)
        reply = NativeProbe.request("--completion-probe", "hook-gate-records", {
            "kind": "progress_and_summary",
            "hook": hook,
            "gates": gates,
            "evidence": {gate: bool(evidence.get(gate)) for gate in gates},
            "has_warnings": progress["remaining_gates"] is None,
            "entry_gates": entry_gates,
            "ignored_hook_owned_gates": ignored_hook_owned,
        })
        if (
            isinstance(reply, dict)
            and set(reply) == {"details", "remaining_gates", "ledger_complete"}
            and isinstance(reply["details"], list)
            and all(isinstance(line, str) for line in reply["details"])
            and reply["ledger_complete"] is progress["ledger_complete"]
            and reply["remaining_gates"] == progress["remaining_gates"]
        ):
            return progress, reply["details"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if hook == "gate":
        details = [f"gate evidence recorded: {entry_gates[0]}" if entry_gates else _IGNORED_HOOK_OWNED]
    else:
        details = [f"{len(entry_gates)} gate evidence entries recorded"]
        if ignored_hook_owned:
            details.append(_IGNORED_HOOK_OWNED)
        details.extend(f"recorded gate: {gate}" for gate in entry_gates[:8])
        if len(entry_gates) > 8:
            details.append(f"recorded gates truncated: {len(entry_gates) - 8} more")
    return progress, details


def _bound_gate_progress(
    args: argparse.Namespace, *, include_evidence: bool = False,
) -> tuple[dict[str, Any], list[str], dict[str, str]]:
    path = preflight_evidence_path(args)
    route = json.loads(path.read_text(encoding="utf-8"))["route"]
    gates = route["gates"]
    if not isinstance(gates, list) or not all(isinstance(g, str) for g in gates):
        raise ValueError("invalid route gates")
    evidence, diagnostics = merge_gate_evidence_from_ledger(route=route, evidence_path=path)
    if diagnostics["warnings"]:
        return {"remaining_gates": None, "ledger_complete": False}, gates, {}
    remaining = [gate for gate in gates if not evidence.get(gate)]
    progress = {"remaining_gates": remaining, "ledger_complete": not remaining}
    if include_evidence:
        progress.update(gate_evidence=evidence, failed_gates=diagnostics["failed_gates"])
    return progress, gates, evidence


def _gate_progress(args: argparse.Namespace, *, include_evidence: bool = False) -> dict[str, Any]:
    """Report the bound ledger after writing; never turn a report failure into a retry."""
    try:
        return _bound_gate_progress(args, include_evidence=include_evidence)[0]
    except (OSError, ValueError, KeyError, TypeError):
        return {"remaining_gates": None, "ledger_complete": False}


def _gate_failure(
    args: argparse.Namespace,
    name: str,
    error: Exception,
    *,
    invocation_error: bool,
) -> int:
    if invocation_error and args.repair_cycle:
        rollback = getattr(args, "repair_invocation_rollback", None)
        if callable(rollback):
            rollback()
    return finish_with_result(
        name,
        False,
        [f"gate evidence ledger update failed: {error}", *getattr(error, "hints", [])],
        args.output,
        {},
        args.repair_cycle,
        invocation_error=invocation_error,
    )


def _auto_bridge_retrospective_if_needed(
    args: argparse.Namespace,
    entries: list[dict[str, Any]],
) -> list[str]:
    if not any(
        isinstance(item, dict)
        and item.get("gate") == "retrospective check"
        and item.get("status") == "SUCCESS"
        for item in entries
    ):
        return []
    from agent_skill_feedback import auto_bridge_causal_reusable_gap

    rules = getattr(args, "rules", None) or Path(__file__).resolve().parents[1]
    try:
        return auto_bridge_causal_reusable_gap(
            project=args.project,
            rules=rules,
            evidence_path=preflight_evidence_path(args),
        )
    except (OSError, RuntimeError, ValueError, TypeError):
        return []


def record_hook_gate(
    args: argparse.Namespace,
    gate: str,
    evidence: str,
    fields: dict[str, str],
    source: str,
    status: str = "SUCCESS",
) -> dict[str, Any]:
    record = {
        "gate": gate,
        "evidence": evidence,
        "fields": fields,
        "status": status,
        "source": source,
    }
    entries = record_hook_gate_batch(args, [record])
    return entries[0] if entries else {}


def record_hook_gate_batch(
    args: argparse.Namespace,
    records: list[dict[str, Any]],
    *, prepared: dict | None = None,
) -> list[dict[str, Any]]:
    evidence_path = preflight_evidence_path(args)
    preflight = json.loads(evidence_path.read_text(encoding="utf-8"))
    # The review hook records its own gate. A manual copy is accepted and
    # dropped, so it can neither fail the call nor override the attestation.
    kept, ignored = _filter_hook_owned_records(records, prepared=prepared)
    args.ignored_hook_owned_gates = ignored
    if not kept:
        return []
    records = GateEvidenceReuse(preflight).prepare(kept)
    _validate_records_before_write(args, preflight, records)
    return record_many_gate_evidence(
        evidence_path=evidence_path,
        preflight=preflight,
        records=records,
    )


def _filter_hook_owned_records(
    records: list[dict[str, Any]], *, prepared: dict | None = None,
) -> tuple[list[dict[str, Any]], int]:
    reply = prepared
    if reply is None:
        reply = NativeProbe.request("--completion-probe", "hook-gate-records", {
            "kind": "filter_hook_owned", "records": records,
        })
    # No reply can substitute evidence, lose a failure or attest a review.
    kept = [record for record in records if str(record.get("gate") or "").strip() not in HOOK_OWNED_GATES]
    ignored = len(records) - len(kept)
    if (isinstance(reply, dict) and set(reply) == {"kept", "ignored_hook_owned_gates"}
            and type(reply["ignored_hook_owned_gates"]) is int
            and reply["ignored_hook_owned_gates"] == ignored and reply["kept"] == kept):
        return reply["kept"], ignored
    return kept, ignored


def bind_existing_gate_evidence(evidence_path: Path, preflight: dict[str, Any]) -> int:
    """Bind start-time entries after their execution capsule becomes ready."""

    return bind_gate_evidence_to_capsule(
        evidence_path=evidence_path,
        preflight=preflight,
    )


def reset_and_record_preflight_gate(
    evidence_path: Path,
    preflight: dict[str, Any],
    *,
    source: str = "preflight",
) -> None:
    """Give direct preflight callers the same ledger initialization as start."""

    reset_gate_evidence_ledger(evidence_path, preflight)
    classification_evidence = (
        (preflight.get("request_intake") or {}).get("classification_evidence")
        or "request provided to preflight"
    )
    record_gate_evidence(
        evidence_path=evidence_path,
        preflight=preflight,
        gate="request intake",
        evidence=f"preflight request intake completed: {classification_evidence}",
        fields={"classification_evidence": str(classification_evidence)},
        status="SUCCESS",
        source=source,
    )


def _gate_records_from_args(args: argparse.Namespace) -> tuple[list[dict[str, Any]], dict | None]:
    if getattr(args, "from_plan", False):
        if args.gate_record or args.gate_json:
            raise ValueError("--from-plan cannot be combined with manual gate records")
        from agent_collaboration_plan_records import CollaborationPlanRecords

        progress = _gate_progress(args, include_evidence=True)
        if set(progress.get('failed_gates', {})).intersection(CollaborationPlanRecords.GATES):
            raise ValueError('plan metadata cannot clear a failed collaboration gate; inspect and reconcile its failure manually')
        remaining = progress["remaining_gates"]
        if remaining is None:
            raise ValueError("cannot resolve this run's remaining gates")
        return CollaborationPlanRecords.build(args.project, remaining, recorded=progress.get('gate_evidence')), None
    raw_items = list(args.gate_record)
    if args.gate_json:
        raw_items.append(args.gate_json.read_text(encoding="utf-8"))
    if not raw_items:
        raise ValueError("gate-batch requires --gate-record or --gate-json")
    prepared = _native_prepare_gate_records_batch(raw_items)
    # Bind the candidate to the original inputs locally, including ignored
    # entries. Empty input is invalid even if the probe claims it dropped one.
    records: list[dict[str, Any]] = []
    for raw_record in raw_items:
        records.extend(_parse_gate_records(raw_record))
    if not records:
        raise ValueError("gate-batch requires --gate-record or --gate-json")
    return records, prepared


def _native_prepare_gate_records_batch(raw_items: list[str]) -> dict:
    """An empty result requests local filtering without resending the batch."""
    if not all(isinstance(item, str) for item in raw_items):
        return {}
    reply = NativeProbe.request("--completion-probe", "hook-gate-records", {
        "kind": "prepare_batch", "raw_records": raw_items,
    })
    # Older native parsers can reject valid Python whitespace and other
    # supported input. The local parse of the originals owns diagnostics.
    return reply if isinstance(reply, dict) and set(reply) == {"kept", "ignored_hook_owned_gates"} else {}


def _parse_gate_records(raw: str) -> list[dict[str, Any]]:
    payload = json.loads(raw)
    if isinstance(payload, list):
        return [_normalize_gate_record_locally(item) for item in payload]
    return [_normalize_gate_record_locally(payload)]


def canonical_status(value: str) -> str:
    return "SUCCESS" if value.lower() in {"pass", "passed", "ok"} else value


def _normalize_gate_record(payload: Any) -> dict[str, Any]:
    reply = NativeProbe.request("--completion-probe", "hook-gate-records", {
        "kind": "normalize_one",
        "payload": payload,
    })
    if isinstance(reply, dict):
        if reply.get("ok") is False and isinstance(reply.get("error"), str):
            raise ValueError(reply["error"])
        if set(reply) == {"ok", "record"} and reply["ok"] is True and isinstance(reply["record"], dict):
            return reply["record"]
    return _normalize_gate_record_locally(payload)


def _normalize_gate_record_locally(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("gate record JSON must be an object or an array of objects")
    gate = str(payload.get("gate") or payload.get("gate_name") or "").strip()
    if not gate:
        raise ValueError("gate record JSON requires gate")
    if "reuse_from" in payload:
        if set(payload) - {"gate", "reuse_from", "reuse_reason"}:
            raise ValueError("gate reuse accepts only gate, reuse_from and reuse_reason")
        return dict(payload)
    status = canonical_status(str(payload.get("status", "SUCCESS")).strip())
    if status not in {"SUCCESS", "FAIL"}:
        raise ValueError(f'gate record JSON has invalid status: {status}; example: "status":"SUCCESS"')
    fields = payload.get("fields") or {}
    if not isinstance(fields, dict):
        raise ValueError(f"gate record for {gate} has non-object fields")
    record = {
        "gate": gate,
        "status": status,
        "source": str(payload.get("source") or "manual"),
        "evidence": str(payload.get("evidence") or payload.get("gate_evidence") or ""),
        "fields": _normalize_gate_record_fields(gate, fields),
    }
    if "input_paths" in payload:
        paths = payload["input_paths"]
        if not isinstance(paths, list) or any(not isinstance(path, str) for path in paths):
            raise ValueError("input_paths must be a list of relative files")
        record["input_paths"] = paths
    return record


def _normalize_gate_record_fields(gate: str, fields: dict[Any, Any]) -> dict[str, str]:
    """Keep field values strings instead of coercing whatever JSON type arrived.

    `str(value)` accepted every JSON type and stored a Python repr. A
    documentation record that passed `"target": ["docs/a.md"]` became the value
    `"['docs/a.md']"`, and required_doc_target_failures then reported
    "documentation target embeds route required_docs but is not one exact
    route-relative path" -- a message about path structure for what was really a
    wrong-typed field, because the bracket and quote are not path characters in
    its standalone-token pattern. `true` became `"True"`, which no lowercase
    enum comparison downstream matches. Rejecting at the boundary keeps one
    documented shape and names the real error where the caller can fix it.
    """

    normalized: dict[str, str] = {}
    for key, value in fields.items():
        if value is None:
            # canonical_gate_fields already drops None values, so a null that
            # survived here as the string "None" would be non-empty enough to
            # pass the required-field check in missing_structured_gate_fields
            # and land that placeholder in the ledger. Dropping it keeps both
            # paths on the same answer: a null field is an absent field.
            continue
        if gate == "tests" and str(key) in {"executed", "passed", "failed", "skipped", "exit_code"}:
            if type(value) is int:
                normalized[str(key)] = str(value)
                continue
        if not isinstance(value, str):
            kind = _json_type_name(value)
            raise ValueError(
                f"gate record for {gate} has non-string field {key}: received "
                f"JSON {kind}; {_json_field_guidance(kind)}"
            )
        normalized[str(key)] = value
    return normalized


def _json_type_name(value: Any) -> str:
    """Name the received type the way the caller wrote it, not the Python way.

    The caller hand-wrote JSON for --gate-record or --gate-json, so `bool` and
    `list` would send them looking for a Python value they never typed.
    """

    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _json_field_guidance(kind: str) -> str:
    """Spell out the join only for the array, which is the misleading case.

    An array is the mistake that reached finish disguised as a path-shape
    error, so it is worth teaching the replacement value. Offering that same
    list advice for a `count: 2` sends the reader hunting for a bracket they
    never typed, so every other type stops at naming itself.
    """

    if kind == "array":
        return (
            'gate field values must be strings, so pass "a.md, b.md" '
            'rather than ["a.md", "b.md"]'
        )
    return "gate field values must be strings, so send the value as a quoted JSON string"


def _validation_routes(records: list[dict[str, Any]]) -> list[str]:
    rows = []
    expected = []
    for record in records:
        gate = str(record.get("gate") or "").strip()
        status = str(record.get("status") or "SUCCESS")
        rows.append({"gate": gate, "status": status})
        if status != "SUCCESS":
            expected.append("skip")
        elif gate == "documentation":
            expected.append("documentation")
        elif gate == MULTI_AGENT_GATE or gate in MULTI_AGENT_ROUTE_GATES:
            expected.append("delegation")
        else:
            expected.append("standard")
    # Keep single-record writes local and never send evidence or field values.
    if len(rows) < 2 or not NativeProbe.available():
        return expected
    reply = NativeProbe.request("--completion-probe", "hook-gate-validation", {"rows": rows})
    if type(reply) is dict and reply == {"routes": expected}:
        return reply["routes"]
    return expected


def _validate_records_before_write(
    args: argparse.Namespace,
    preflight: dict[str, Any],
    records: list[dict[str, Any]],
) -> None:
    route = preflight.get("route") or {}
    required_gates = [str(gate) for gate in (route.get("gates") or [])]
    gate_evidence: dict[str, str] = {}
    validates_delegation_plan = False
    failures: list[str] = []
    hook = str(getattr(args, "hook", "") or "gate-batch")
    hints: list[str] = []

    for record, validation in zip(records, _validation_routes(records)):
        gate = str(record.get("gate") or "").strip()
        if validation == "skip":
            continue
        evidence = str(record.get("evidence") or "")
        fields = canonical_gate_fields(
            gate,
            {str(key): str(value) for key, value in (record.get("fields") or {}).items()},
            preflight,
        )
        missing = missing_structured_gate_fields(gate, evidence, fields)
        if missing:
            failures.append(
                f"structured gate record for {gate} missing required fields: "
                + ", ".join(missing)
            )
            hints.append(gate_record_template(gate, hook=hook, extra_fields=missing))
            continue

        if validation == "documentation" and fields.get("decision", "").strip().lower() == "updated":
            target_failures = required_doc_target_failures(
                target=fields.get("target", ""),
                route=route,
            )
            if target_failures:
                failures.extend(target_failures)
                continue

        synthesized, synthesis_failures = synthesize_gate_evidence(
            gate,
            evidence,
            fields,
        )
        if synthesis_failures:
            failures.append(
                f"structured gate record for {gate} is incomplete: "
                + ", ".join(synthesis_failures)
            )
            continue
        # The observation-exists check belongs to finish, not here. Requiring it at
        # gate time deadlocked every reusable gap: `observation: recorded` needed a
        # stored observation, while the observation writer needed this gate to
        # already be recorded, and the transitional value was removed. Finish still
        # refuses a reusable gap whose observation is missing, via
        # skill_followup_failures.
        gate_evidence[gate] = synthesized or evidence
        if validation == "delegation":
            validates_delegation_plan = True

    content_failures, by_gate, loaded = validate_gate_records(
        gate_evidence, route, args.project, getattr(args, "rules", Path(__file__).resolve().parents[1]),
    )
    failures.extend(content_failures)
    if content_failures:
        hints.extend(_content_rejection_hints(by_gate, loaded, hook))
    failures.extend(validate_recorded_grill_me_evidence(route, gate_evidence))

    if validates_delegation_plan:
        failures.extend(
            validate_delegation_plan_evidence(
                required_gates,
                gate_evidence,
                read_delegation_plan(args.project),
                project=args.project,
            )
        )
    if failures:
        raise GateRecordRejected("; ".join(dict.fromkeys(failures)), list(dict.fromkeys(hints)))


def _content_rejection_hints(
    by_gate: dict[str, list[str]], loaded: set[str], hook: str,
) -> list[str]:
    return content_rejection_hints(by_gate, loaded, hook)
