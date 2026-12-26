"""Parity, lifecycle-authority negative-control, and fallback tests for Unit #5 Phase 2 hook policies."""

from __future__ import annotations

import argparse
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import agent_continuation_checkpoint as checkpoint_mod
import agent_hook_continuation as hook_cont
import agent_hook_resume as hook_resume
import agent_transfer_cancel as transfer_cancel
import agent_transfer_validate as transfer_validate
from support import native_probe_transport
from support.native_probe_transport import NativeProbe

NEW_OPERATIONS = (
    "hook-checkpoint-policy",
    "hook-resume-policy",
    "hook-transfer-cancel-policy",
)


def _reference_transfer_cancel(payload: dict) -> dict | None:
    kind = payload.get("kind")
    with patch.object(NativeProbe, "request", return_value=None):
        if kind == "validate_receipt":
            cancel = payload["cancellation"]
            failure = transfer_cancel.cancellation_receipt_failure(
                cancel,
                source_run_id=payload["source_run_id"],
                request_fingerprint=payload["request_fingerprint"],
            )
            return {"failure": failure, "needs_timestamp_check": False}
        if kind == "recorded_scope_refusal":
            return {"refusal": transfer_cancel._recorded_scope_refusal(payload["changed"])}
        if kind == "settlement_refusal":
            refusals = payload["refusals"]
            state = payload["state"]
            if refusals:
                refusal = refusals[-1]
            elif state in {"completed", "cancelled"}:
                refusal = f"source run is {state}, which cannot be cancelled"
            elif state and not payload["is_cancellable_state"]:
                refusal = f"source run is {state}, which cannot be cancelled yet"
            elif payload["require_owner"] and payload["owner_is_recorded"] and not payload["owner_matches_process"]:
                refusal = (
                    "source run is owned by another runtime process, not this session; "
                    "the checkout was not the obstacle, so a rerun from here will not "
                    "help -- settle it from the session that holds it"
                )
            else:
                refusal = "source run changed before the cancellation transition; rerun the cancellation"
            return {"refusal": refusal}
        if kind == "validate_transfer_checks":
            p, g, src, rep, sess = (
                payload["paths"],
                payload["git"],
                payload["source_run"],
                payload["replacement_run"],
                payload["session"],
            )
            out = []
            if not p["source_project_matches"]:
                out.append("source evidence does not belong to --project")
            if not p["source_rules_matches"]:
                out.append("source evidence does not use --rules")
            if not p["replacement_rules_matches"]:
                out.append("replacement evidence does not use the same rules root")
            if p["same_evidence"]:
                out.append("replacement evidence must name a different run")
            if not g["source_is_checkout"]:
                out.append("source project must be a Git checkout")
            if not g["replacement_is_checkout"]:
                out.append("replacement project must be a Git checkout")
            if p["same_project"]:
                out.append("replacement must run in a different checkout of the same repository")
            if not g["same_common_dir"]:
                out.append("source and replacement must share one Git common directory")
            if not g["git_status_ok"]:
                out.append("source checkout Git status could not be verified")
            elif g["git_status_dirty"]:
                out.append("source checkout has tracked or untracked changes")
            if not src["registered"]:
                out.append("source run is not registered for its evidence")
            elif not src["cancellable"]:
                out.append("source run is already terminal or not cancellable")
            elif not src["owned"]:
                out.append("source run is not owned by the current runtime session")
            if not rep["registered"]:
                out.append("replacement run is not registered for its evidence")
            elif not rep["completed"]:
                out.append("replacement run has not completed successfully")
            if src["registered"] and rep["registered"]:
                if not src["request_fingerprint"]:
                    out.append("source request fingerprint is missing")
                if src["request_fingerprint"] != rep["request_fingerprint"]:
                    out.append("source and replacement requests do not match")
                if src["command"] != rep["command"]:
                    out.append("source and replacement workflow routes do not match")
            if not sess["source_present"]:
                out.append("source runtime session is missing")
            elif not sess["same_session"]:
                out.append("source and replacement runtime sessions do not match")
            return {"failures": out}
    return None


def _reference_resume(payload: dict) -> dict | None:
    kind = payload.get("kind")
    with patch.object(NativeProbe, "request", return_value=None):
        if kind == "format_refusal":
            return {"lines": hook_resume._refusal_lines(payload)}
        if kind == "format_ready":
            run = payload["run"]
            counts = payload["work_counts"]
            reuse = payload["reuse"]
            flags = payload["flags"]
            synthetic = {
                "run_id": run["run_id"],
                "route_command": run["route_command"],
                "evidence_path": run["evidence_path"],
                "checkpoint": run["checkpoint"],
                "resume_generation": run["resume_generation"],
                "changed_signals": run["changed_signals"],
                "review_refresh_required": flags["review_refresh_required"],
                "review_binding_unverified": flags["review_binding_unverified"],
                "work": {
                    "objective": counts["objective"],
                    "non_goals": ["x"] * counts["non_goals"],
                    "acceptance_criteria": ["x"] * counts["acceptance_criteria"],
                    "remaining_work": [{}] * counts["remaining_work"],
                    "blockers": ["x"] * counts["blockers"],
                    "evidence_refs": [{}] * counts["evidence_refs"],
                },
                "reuse": {
                    "decision": reuse["decision"],
                    "required_docs": reuse["required_docs"],
                    "inspected_scope_count": reuse["inspected_scope_count"],
                    "accepted_decisions": [{"id": d} for d in reuse["accepted_decision_ids"]],
                    "successful_verification": [
                        {"id": v.split("(")[0], "kind": v.split("(")[1][:-1]}
                        for v in reuse["successful_verifications"]
                    ],
                    "rerun_when": reuse["rerun_when"],
                },
            }
            return {"lines": hook_resume._ready_lines(synthetic)}
        if kind == "format_list":
            entries = payload["entries"]
            unreg = payload["unregistered_packets"]
            lines = [f"unfinished continuation packets: {len(entries)}"]
            if unreg:
                lines.append(
                    f"packets whose run the registry no longer records: {unreg}; "
                    "they cannot be claimed or checkpointed and are not listed above"
                )
            lines.extend(hook_resume._entry_line(e) for e in entries[: hook_resume.LISTED_ENTRY_LIMIT])
            if len(entries) > hook_resume.LISTED_ENTRY_LIMIT:
                lines.append(
                    f"listed packets truncated: {len(entries) - hook_resume.LISTED_ENTRY_LIMIT} more"
                )
            return {"lines": lines}
        if kind == "review_checkpoint_gate":
            gates = payload["gates"]
            cp = payload["checkpoint"]
            rg = payload["review_gate"]
            if rg not in gates:
                return {"action": "skip"}
            if cp != "finish" and (cp not in gates or gates.index(cp) <= gates.index(rg)):
                return {"action": "skip"}
            return {"action": "check_attestation"}
    return None


def _reference_checkpoint(payload: dict) -> dict | None:
    kind = payload.get("kind")
    if kind == "reconcile_guard":
        run, work, drift = payload["run"], payload["work"], payload["drift"]
        allowed_state = run["state"] == "reconcile_required" or (
            run["has_pending"]
            and run["state"] in (checkpoint_mod.ACTIVE_CHECKPOINT_STATES | checkpoint_mod.PAUSED_RECONCILE_STATES)
        )
        if not allowed_state or not run["session_matches"]:
            if not run["session_matches"]:
                nxt = (
                    "wait for the live owner to finish or start a fresh run in a separate worktree"
                    if run["owner_is_live"]
                    else f"start a fresh run with --continue-from {run['run_id']}"
                )
            elif run["state"] in {"completed", "cancelled"}:
                nxt = f"start a fresh run with --continue-from {run['run_id']}"
            else:
                nxt = "no pending mutation needs reconciliation; continue with checkpoint --checkpoint-kind decision or the next required gate"
            return {
                "ok": False,
                "reason": "reconcile requires this session's exact reconcile_required run or pending mutation",
                "next_action": nxt,
            }
        if not work["has_objective"] or not work["verification_empty"] or work["phase"] not in {"acting", "blocked"}:
            return {
                "ok": False,
                "reason": "reconcile requires observed work via --work-file or --work-stdin, verification: [], and phase acting or blocked",
                "next_action": "rerun checkpoint --checkpoint-kind reconcile with --phase acting, a non-empty objective, and verification: []",
            }
        if run["has_pending"]:
            req = set(work["pending_paths"]) | set(work["previous_changed_paths"])
            missing = sorted(req - set(work["work_changed_paths"]))
            if missing:
                return {
                    "ok": False,
                    "reason": "reconcile requires changed_scope acknowledging every pending and previously changed path",
                    "next_action": f"rerun checkpoint --checkpoint-kind reconcile with changed_scope including {', '.join(missing)}",
                }
        if drift["required_docs_changed"]:
            return {
                "ok": False,
                "reason": "required guidance changed: refresh the same action with start --evidence before reconciliation",
                "next_action": f"run start --evidence {drift['preflight_path']} before rerunning checkpoint --checkpoint-kind reconcile",
            }
        return {"ok": True, "reason": "", "next_action": ""}
    if kind == "pending_transition":
        cp_kind = payload["checkpoint_kind"]
        prev = payload["previous_pending"]
        mut = payload["mutation"]
        meta = payload["meta"]
        base = {"checkpoint": {"mutation_pending": prev}}
        drift = {"project": meta["drift_project"], "rules": meta["drift_rules"]}
        with patch.object(NativeProbe, "request", return_value=None), patch.object(
            checkpoint_mod, "_nothing_written_since", return_value=payload["project_unchanged"]
        ), patch.object(checkpoint_mod, "_in_flight", return_value=payload["previous_in_flight"]):
            try:
                res = checkpoint_mod._pending(cp_kind, base, mut, drift)
            except checkpoint_mod.ContinuationPacketError as err:
                f = err.failures[0]
                return {"ok": False, "action": "error", "pending": None, "error_rule": f["rule"], "error_pointer": f["pointer"]}
        action = "clear" if res is None else ("keep" if cp_kind not in {"pre_mutation", "post_mutation", "reconcile"} else "set")
        return {"ok": True, "action": action, "pending": res, "error_rule": "", "error_pointer": ""}
    if kind == "continuation_helpers":
        args = argparse.Namespace(gate_name=payload["gate_name"], status=payload["status"])
        with patch.object(NativeProbe, "request", return_value=None):
            name = hook_cont.gate_checkpoint_name(args)
        valid_id = bool(hook_cont.RUN_ID_RE.match(payload["run_dir"]))
        return {"gate_checkpoint_name": name, "is_valid_run_id": valid_id}
    return None


def _dispatch_reference(protocol: str, operation: str, payload: dict, **_kwargs) -> dict | None:
    if protocol != "--completion-probe":
        return None
    if operation == "hook-transfer-cancel-policy":
        return _reference_transfer_cancel(payload)
    if operation == "hook-resume-policy":
        return _reference_resume(payload)
    if operation == "hook-checkpoint-policy":
        return _reference_checkpoint(payload)
    return None


class AgentHookLifecyclePhase2NativeTests(unittest.TestCase):
    def test_operations_registered_and_rust_sources_wired(self):
        isolated = native_probe_transport._ISOLATED_COMPLETION_OPERATIONS
        for op in NEW_OPERATIONS:
            with self.subTest(op=op):
                self.assertIn(op, isolated)
        completion = (ROOT / "native/checkout-identity/src/completion_process.rs").read_text(encoding="utf-8")
        for needle in (
            "mod hook_transfer_cancel_policy;",
            "mod hook_resume_policy;",
            "mod hook_checkpoint_policy;",
            *NEW_OPERATIONS,
        ):
            self.assertIn(needle, completion)
        for rel in (
            "native/checkout-identity/src/hook_transfer_cancel_policy.rs",
            "native/checkout-identity/src/hook_transfer_validate_policy.rs",
            "native/checkout-identity/src/hook_resume_policy.rs",
            "native/checkout-identity/src/hook_resume_refusal_policy.rs",
            "native/checkout-identity/src/hook_checkpoint_policy.rs",
            "native/checkout-identity/src/hook_checkpoint_pending.rs",
        ):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("//! owner:", text)
            self.assertIn("//! forbidden imports:", text)

    def test_transfer_cancel_policy_parity_and_forged_receipt_rejection(self):
        receipt = {
            "schema_version": 1,
            "status": "cancelled",
            "reason": transfer_cancel.TRANSFERRED,
            "source_run_id": "run1",
            "replacement_run_id": "run2",
            "request_fingerprint": "a" * 64,
            "created_at": "2026-12-26T00:00:00+00:00",
            "verified_worktree_signature": "b" * 64,
        }
        with patch.object(NativeProbe, "request", side_effect=_dispatch_reference) as mock_req:
            self.assertIsNone(
                transfer_cancel.cancellation_receipt_failure(
                    receipt, source_run_id="run1", request_fingerprint="a" * 64
                )
            )
            self.assertIsNotNone(transfer_cancel._recorded_scope_refusal(2))
            self.assertIsNone(transfer_cancel._recorded_scope_refusal(0))
            self.assertTrue(any(c.args[1] == "hook-transfer-cancel-policy" for c in mock_req.call_args_list))

        # Authority negative controls: forged acceptance cannot clear bad receipt, dirty scope, or dirty transfer!
        bad_receipt = dict(receipt, schema_version=2)
        with patch.object(NativeProbe, "request", return_value={"failure": None, "needs_timestamp_check": False}):
            self.assertIn("schema_version", transfer_cancel.cancellation_receipt_failure(bad_receipt))
        with patch.object(NativeProbe, "request", return_value={"refusal": None}):
            self.assertIsNotNone(transfer_cancel._recorded_scope_refusal(3))
            self.assertIsNotNone(transfer_cancel._recorded_scope_refusal(None))
        with patch.object(NativeProbe, "request", return_value={"failures": []}):
            self.assertIsNone(
                transfer_validate._native_validate_transfer_checks(
                    paths={"source_project_matches": True, "source_rules_matches": True, "replacement_rules_matches": True, "same_evidence": False, "same_project": False},
                    git_facts={"source_is_checkout": True, "replacement_is_checkout": True, "same_common_dir": True, "git_status_ok": True, "git_status_dirty": True},
                    source_run={"registered": True, "cancellable": True, "owned": True, "request_fingerprint": "a" * 64, "command": "refactor"},
                    replacement_run={"registered": True, "completed": True, "request_fingerprint": "a" * 64, "command": "refactor"},
                    session={"source_present": True, "same_session": True},
                )
            )

    def test_resume_policy_parity_and_review_gate_negative_control(self):
        refusal = {
            "result": "not_found",
            "reason": "run_id_not_unfinished",
            "run_id": "abc",
            "holder_state": "",
            "changed_signals": [],
            "affected_paths": [f"p{i}" for i in range(10)],
        }
        with patch.object(NativeProbe, "request", side_effect=_dispatch_reference) as mock_req:
            native_lines = hook_resume._refusal_lines(refusal)
            action = hook_resume._native_review_checkpoint_gate(
                ["tests", "review hook", "retrospective check"], "finish", "review hook"
            )
            self.assertEqual("check_attestation", action)
            self.assertTrue(any(c.args[1] == "hook-resume-policy" for c in mock_req.call_args_list))
        with patch.object(NativeProbe, "request", return_value=None):
            ref_lines = hook_resume._refusal_lines(refusal)
        self.assertEqual(ref_lines, native_lines)

        # Negative control: forged skip when checkpoint is finish past review hook is rejected!
        with patch.object(NativeProbe, "request", return_value={"action": "skip"}):
            self.assertIsNone(
                hook_resume._native_review_checkpoint_gate(
                    ["tests", "review hook"], "finish", "review hook"
                )
            )

    def test_checkpoint_policy_parity_and_reconcile_negative_controls(self):
        base = {"checkpoint": {"mutation_pending": None}}
        drift = {"project": {"head": "h1"}, "rules": {"head": "r1"}}
        with patch.object(NativeProbe, "request", side_effect=_dispatch_reference) as mock_req:
            pending = checkpoint_mod._pending(
                "pre_mutation", base, {"kind": "edit", "paths": ["a.py"], "tool_use_id": "t1"}, drift
            )
            self.assertEqual(["a.py"], pending["paths"])
            args = argparse.Namespace(gate_name="tests", status="SUCCESS")
            self.assertEqual("tests", hook_cont.gate_checkpoint_name(args))
            self.assertTrue(any(c.args[1] == "hook-checkpoint-policy" for c in mock_req.call_args_list))

        # Authority negative control: forged ok=True cannot bypass session mismatch or required_docs drift!
        with patch.object(NativeProbe, "request", return_value={"ok": True, "reason": "", "next_action": ""}):
            self.assertIsNone(
                checkpoint_mod._native_reconcile_guard(
                    run_id="r1",
                    state="reconcile_required",
                    has_pending=True,
                    session_matches=False,
                    owner_is_live=True,
                    has_objective=True,
                    verification_empty=True,
                    phase="acting",
                    pending_paths=["a.py"],
                    previous_changed_paths=[],
                    work_changed_paths=["a.py"],
                    required_docs_changed=False,
                    preflight_path="/p.json",
                )
            )
            self.assertIsNone(
                checkpoint_mod._native_reconcile_guard(
                    run_id="r1",
                    state="reconcile_required",
                    has_pending=False,
                    session_matches=True,
                    owner_is_live=True,
                    has_objective=True,
                    verification_empty=True,
                    phase="acting",
                    pending_paths=[],
                    previous_changed_paths=[],
                    work_changed_paths=[],
                    required_docs_changed=True,
                    preflight_path="/p.json",
                )
            )


if __name__ == "__main__":
    unittest.main()
