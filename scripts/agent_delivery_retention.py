"""Owner: read-only delivery retention across settled runs.
Allowed imports: canonical binding, publication, checkpoint and discovery readers.
Forbidden: settlement, Git/provider execution, deletion and lifecycle mutation.
Callers/tests: checkout removal; test_agent_delivery_retention.
Verification: actual debt, corrupt checkpoints, pruned history and settlement.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from support.native_probe_transport import NativeProbe

_MAX_READ_BYTES = 1024 * 1024
_UNREADABLE_BINDING = "settled run binding is unreadable; inspect or restore its delivery records"


def _retained(path):
    if path is None:
        return False
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(
            k in right and _same_json(v, right[k]) for k, v in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_delivery_policy(payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", "maintenance-delivery-retention-policy", payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _is_safe_segment(value: Any) -> bool:
    return (
        type(value) is str and bool(value) and value not in (".", "..")
        and "/" not in value and "\\" not in value and "\0" not in value
        and Path(value).name == value
    )


def _validate_binding_names(bindings: dict[str, dict[str, Any]]) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    first_invalid: int | None = None
    for idx, run in enumerate(bindings.values()):
        run_id = run.get("run_id", "")
        name = run.get("evidence_name", "preflight.json")
        rows.append({
            "run_id": run_id if type(run_id) is str else None,
            "evidence_name": name if type(name) is str else None,
        })
        if first_invalid is None and (not _is_safe_segment(run_id) or not _is_safe_segment(name)):
            first_invalid = idx
    expected = {
        "valid": first_invalid is None,
        "first_invalid_index": first_invalid,
        "reason": "" if first_invalid is None else _UNREADABLE_BINDING,
    }
    if not rows:
        return expected
    return _exact_delivery_policy({"kind": "validate_bindings", "bindings": rows}, expected)


def _evaluate_binding_facts(facts: dict[str, Any]) -> dict[str, Any]:
    run_state = facts.get("run_state") or ""
    has_evidence = bool(facts["has_evidence"])
    has_receipt = bool(facts["has_receipt"])
    has_checkpoint = bool(facts["has_checkpoint"])
    if not has_evidence and not facts["scan_complete"]:
        expected = {"decision": "hold", "reason": "delivery inspection incomplete; restore access before cleanup"}
    elif run_state == "cancelled" and not has_receipt:
        expected = {"decision": "skip", "reason": ""}
    elif not has_receipt and not has_checkpoint:
        expected = {"decision": "skip", "reason": ""}
    elif ((has_receipt and (facts.get("receipt_is_symlink") or facts.get("receipt_size", 0) > _MAX_READ_BYTES))
          or (has_evidence and facts.get("evidence_exists") and facts.get("evidence_size", 0) > _MAX_READ_BYTES)):
        expected = {"decision": "hold", "reason": "retained delivery evidence exceeds its safe read budget; inspect or restore it before cleanup"}
    elif not has_receipt and (facts.get("checkpoint_is_symlink") or facts.get("checkpoint_size", 0) > _MAX_READ_BYTES):
        expected = {"decision": "hold", "reason": "delivery checkpoint is unreadable; inspect or restore it before cleanup"}
    elif not has_receipt and not facts.get("checkpoint_parse_ok"):
        expected = {"decision": "hold", "reason": "delivery evidence could not be inspected; restore or inspect the retained records before cleanup"}
    elif not has_receipt and not facts.get("checkpoint_has_work_dict"):
        expected = {"decision": "hold", "reason": "delivery checkpoint is malformed; inspect or restore it before cleanup"}
    elif not has_receipt and not facts.get("packet_has_work_dict"):
        expected = {"decision": "hold", "reason": "delivery checkpoint binding is unavailable; inspect or restore it before cleanup"}
    elif not has_receipt and not facts.get("remaining_is_list"):
        expected = {"decision": "hold", "reason": "delivery checkpoint scope is malformed; inspect or restore it before cleanup"}
    elif not has_receipt and facts.get("declared_count", 0) == 0:
        expected = {"decision": "skip", "reason": ""}
    elif not has_evidence or not facts.get("evidence_is_file") or facts.get("evidence_is_symlink"):
        expected = {"decision": "hold", "reason": "declared delivery evidence is unavailable; inspect or restore it before cleanup"}
    else:
        owed = list(facts.get("owed") or ())
        if owed and not (run_state == "completed" and facts.get("push_integrated")):
            expected = {"decision": "hold", "reason": "it retains unobserved delivery (" + ", ".join(owed) + "); settle authorized actions or retain records for inspection"}
        else:
            expected = {"decision": "clear", "reason": ""}
    return _exact_delivery_policy({"kind": "evaluate_binding", **facts}, expected)


def _inspect_binding(project: Path, run: dict[str, Any], evidence: Path | None,
                     checkpoint: Path, scan_complete: bool,
                     outstanding_fn, kind_fn, push_integrated_fn, bound_packet_fn) -> str:
    receipt = evidence.with_name("pending-publication.json") if evidence is not None else None
    has_receipt = _retained(receipt)
    has_checkpoint = _retained(checkpoint)
    if evidence is not None and not has_receipt and (run.get("state") == "cancelled" or not has_checkpoint):
        return ""
    facts: dict[str, Any] = {
        "run_state": run.get("state") if type(run.get("state")) is str else "",
        "has_evidence": evidence is not None,
        "evidence_exists": bool(evidence is not None and evidence.exists()),
        "evidence_is_file": bool(evidence is not None and evidence.is_file()),
        "evidence_is_symlink": bool(evidence is not None and evidence.is_symlink()),
        "evidence_size": evidence.stat().st_size if evidence is not None and evidence.exists() else 0,
        "scan_complete": bool(scan_complete),
        "has_receipt": has_receipt,
        "receipt_is_symlink": bool(has_receipt and receipt.is_symlink()),
        "receipt_size": receipt.stat().st_size if has_receipt and not receipt.is_symlink() else 0,
        "has_checkpoint": has_checkpoint,
        "checkpoint_is_symlink": bool(has_checkpoint and checkpoint.is_symlink()),
        "checkpoint_size": checkpoint.stat().st_size if has_checkpoint and not checkpoint.is_symlink() else 0,
        "checkpoint_parse_ok": False, "checkpoint_has_work_dict": False,
        "packet_has_work_dict": False, "remaining_is_list": False,
        "declared_count": 0, "owed": [], "push_integrated": False,
    }
    declared = []
    budget_ok = not (
        (has_receipt and (facts["receipt_is_symlink"] or facts["receipt_size"] > _MAX_READ_BYTES))
        or (facts["has_evidence"] and facts["evidence_exists"] and facts["evidence_size"] > _MAX_READ_BYTES)
    )
    if (facts["has_evidence"] or scan_complete) and (has_receipt or has_checkpoint) and budget_ok and not has_receipt:
        if not facts["checkpoint_is_symlink"] and facts["checkpoint_size"] <= _MAX_READ_BYTES:
            try:
                raw = json.loads(checkpoint.read_text(encoding="utf-8"))
                facts["checkpoint_parse_ok"] = True
            except (OSError, ValueError, TypeError):
                raw = None
            if isinstance(raw, dict) and isinstance(raw.get("work"), dict):
                facts["checkpoint_has_work_dict"] = True
                packet = bound_packet_fn(project, evidence) if facts["evidence_is_file"] else raw
                if isinstance(packet, dict) and isinstance(packet.get("work"), dict):
                    facts["packet_has_work_dict"] = True
                    remaining = packet["work"].get("remaining_work", [])
                    if isinstance(remaining, list):
                        facts["remaining_is_list"] = True
                        declared = [item for item in remaining if isinstance(item, dict) and kind_fn(item.get("checkpoint"))]
                        facts["declared_count"] = len(declared)
    if (
        (has_receipt or facts["declared_count"] > 0)
        and budget_ok
        and facts["has_evidence"] and facts["evidence_is_file"] and not facts["evidence_is_symlink"]
    ):
        owed = list(outstanding_fn(project, evidence, declared))
        facts["owed"] = owed
        if owed and facts["run_state"] == "completed":
            facts["push_integrated"] = bool(push_integrated_fn(project, evidence, owed))
    verdict = _evaluate_binding_facts(facts)
    return verdict["reason"] if verdict["decision"] == "hold" else ""


class DeliveryRetention:
    @staticmethod
    def reason(project: Path) -> str:
        try:
            from agent_registry_read import active_run_bindings
            from agent_state_read import REGISTRY_FILENAME, evidence_binding_key
            from agent_pending_publication import outstanding, kind, push_content_integrated
            from agent_work_completion import bound_work_packet
            from agent_continuation_store import continuation_path
            from support.global_state import project_state_dir_target
            state = project_state_dir_target(project.resolve())
            if not _retained(state / REGISTRY_FILENAME) and not _retained(state / '.state.lock.lock'):
                return ''
            bindings = active_run_bindings(project, frozenset({'completed', 'cancelled'}))
            checked = _validate_binding_names(bindings)
            if not checked["valid"]:
                return checked["reason"]
            discovered, scan_complete = None, True
            for key, run in bindings.items():
                run_id, name = run.get('run_id', ''), run.get('evidence_name', 'preflight.json')
                candidates = (state / 'runs' / run_id / name, state / name)
                evidence = next((p for p in candidates if evidence_binding_key(project, p) == key), None)
                if evidence is None:
                    if discovered is None:
                        from agent_runtime_session import runtime_evidence_candidates
                        names = {r.get('evidence_name', 'preflight.json') for r in bindings.values()
                                 if isinstance(r.get('evidence_name', 'preflight.json'), str)}
                        normal, workers, scan_complete = runtime_evidence_candidates(project, names | {'pending-publication.json'})
                        discovered = {}
                        for path in (*normal, *workers):
                            paths = [path.with_name(n) for n in names] if path.name == 'pending-publication.json' else [path]
                            discovered.update({evidence_binding_key(project, p): p for p in paths})
                    evidence = discovered.get(key)
                hold_reason = _inspect_binding(
                    project, run, evidence, continuation_path(project, run_id),
                    scan_complete, outstanding, kind, push_content_integrated, bound_work_packet,
                )
                if hold_reason:
                    return hold_reason
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError, ImportError):
            return 'delivery evidence could not be inspected; restore or inspect the retained records before cleanup'
        return ''
