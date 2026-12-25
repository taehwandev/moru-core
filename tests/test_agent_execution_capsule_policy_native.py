#!/usr/bin/env python3
"""Focused tests for CapsulePolicy native dispatch, parity, negative controls, and fallback."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_execution_capsule as cap
import agent_execution_capsule_bindings as cap_bindings
import agent_execution_capsule_docs as cap_docs
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS


class CapsulePolicyNativeTests(unittest.TestCase):
    def test_operations_are_registered_as_isolated_completion_probes(self) -> None:
        for op in (
            "capsule-policy-cli-parse",
            "capsule-doc-receipt-policy",
            "capsule-binding-checks",
            "capsule-refresh-policy",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_cli_parse_dispatches_native_and_rejects_forged_replies(self) -> None:
        argv = ["check", "--proj", "/p", "--rul=/r", "--ev", "/e.json", "--cap", "/c.json"]
        expected = {
            "status": "ok", "action": "check", "project": "/p", "rules": "/r",
            "evidence": "/e.json", "output": None, "capsule": "/c.json",
            "exit_code": 0, "error_kind": None, "error_detail": None,
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as probe,
        ):
            self.assertIs(expected, cap.validate_capsule_cli_args(argv))
            probe.assert_called_once_with("--completion-probe", "capsule-policy-cli-parse", {"argv": argv})

        for bad_argv, expected_kind in (
            (["check", "--project", "/p", "--rules", "/r", "--evidence", "/e", "--output", "/o"], "unrecognized_arguments"),
            (["refresh", "--project", "/p"], "missing_required"),
            (["unknown"], "invalid_action"),
            ([], "missing_action"),
        ):
            for forged in (None, expected, {**expected, "exit_code": False}):
                with (
                    patch.object(NativeProbe, "available", return_value=True),
                    patch.object(NativeProbe, "request", return_value=forged),
                ):
                    res = cap.validate_capsule_cli_args(bad_argv)
                    self.assertEqual("error", res["status"])
                    self.assertEqual(expected_kind, res["error_kind"])
                    self.assertIs(2, res["exit_code"])

    def test_receipt_admission_and_validation_reject_forged_approvals(self) -> None:
        sha = "a" * 64
        forged_bind = {"action": "bind", "requires_off_route_proof": False, "error": None}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_bind) as probe,
        ):
            # Off-route updated doc without repair proof cannot bind even with forged reply.
            denied = cap_docs.evaluate_required_doc_receipt_policy(
                gate="documentation", status="SUCCESS", decision="updated", target="AGENTS.md",
                preflight_valid=True, route_required_docs=["AGENTS.md"], route_gates=["tests"],
                baseline_sha256=sha,
            )
            self.assertEqual("reject", denied["action"])
            self.assertTrue(denied["requires_off_route_proof"])
            self.assertEqual("capsule-doc-receipt-policy", probe.call_args.args[1])

            # Off-route unchanged doc is allowed without repair proof.
            allowed = cap_docs.evaluate_required_doc_receipt_policy(
                gate="documentation", status="SUCCESS", decision="unchanged", target="AGENTS.md",
                preflight_valid=True, route_required_docs=["AGENTS.md"], route_gates=["tests"],
                baseline_sha256=sha,
            )
            self.assertIs(forged_bind, allowed)

        # Forged valid receipt cannot accept malformed sha256.
        forged_rcpt = {
            "valid": True,
            "receipt": {"artifact_receipt_version": "1", "baseline_sha256": sha,
                        "final_sha256": sha, "final_size_bytes": "12"},
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_rcpt),
        ):
            self.assertIsNone(cap_docs.validated_required_doc_update_receipt({
                "artifact_receipt_version": "1", "baseline_sha256": sha,
                "final_sha256": "short", "final_size_bytes": "12",
            }))

    def test_binding_checks_refresh_plan_and_unavailable_fallback(self) -> None:
        sha = "b" * 64
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            project = root / "proj"
            rules = root / "rules"
            (project / ".moru/runs/r1").mkdir(parents=True)
            rules.mkdir()
            ev = project / ".moru/runs/r1/preflight.json"
            ev.write_text(json.dumps({"project": str(root / "other"), "rules": str(rules)}), encoding="utf-8")

            # Forged empty failures cannot hide project-identity mismatch.
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"failures": []}) as probe,
            ):
                fails = cap_bindings.preflight_identity_failures(ev, project, rules)
                self.assertEqual(["execution capsule preflight project identity does not match"], fails)
                self.assertEqual("capsule-binding-checks", probe.call_args.args[1])

            # Forged empty failures cannot hide file hash mismatch or git HEAD drift.
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"failures": []}),
            ):
                self.assertIn(
                    "execution capsule preflight hash does not match",
                    cap_bindings.file_binding_failures({"filename": "preflight.json", "sha256": sha}, ev, "preflight"),
                )
                self.assertIn(
                    "execution capsule project git HEAD changed",
                    cap_bindings.git_binding_failures(
                        {"head": "old", "worktree_fingerprint": sha}, project, "project",
                        current={"head": "new", "worktree_fingerprint": sha},
                    ),
                )

        with (
            patch.object(NativeProbe, "available", return_value=False),
            patch.object(NativeProbe, "request", side_effect=AssertionError("should not invoke native")),
        ):
            plan = cap.plan_capsule_refresh_policy(
                "custom.json", output_matches_default=True, docs_available=True, ledger_valid=False,
            )
            self.assertEqual({
                "capsule_filename": "custom-execution-capsule.json",
                "phase": "preflight",
                "native_refresh_eligible": False,
            }, plan)
            rec = cap_docs._doc_record_for_target([
                {"path": "doc.md", "size_bytes": True, "sha256": sha},
                {"path": "doc.md", "size_bytes": 42, "sha256": sha},
            ], "doc.md")
            self.assertEqual(42, rec["size_bytes"])


if __name__ == "__main__":
    unittest.main()
