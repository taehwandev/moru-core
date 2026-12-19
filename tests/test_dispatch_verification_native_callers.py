"""Observe dispatch verification probes without running a worker or native binary."""

import unittest
from unittest.mock import patch

import workflow_dispatch_verification as verification


class NativeDispatchVerificationCallersTest(unittest.TestCase):
    def test_completion_classification_probes_only_provenance_and_command(self):
        rows = [{"provenance": "caller_report", "cmd": "pytest", "log": "private output"}]
        packet = {"checks": rows, "summary": "private summary"}
        with patch.object(verification.NativeProbe, "request",
                          return_value={"classification": "process_completion"}) as probe:
            self.assertEqual(verification.classify_worker_checks(packet), "process_completion")
            probe.assert_called_once_with("--completion-probe", "dispatch-verification-classify", {
                "checks": [{"provenance": "caller_report", "cmd": "pytest"}],
            })
            for decline in (None, {"classification": "observed_verification"}):
                probe.return_value = decline
                self.assertEqual(verification.classify_worker_checks(packet), "caller_report")

    def test_launch_declaration_returns_native_spec_or_reference(self):
        declaration = {"selectors": ["test_page.Case.test_run"], "test_directory": "specs"}
        with patch.object(verification.NativeProbe, "request",
                          return_value={"required": True, "spec": {"invalid": True}}) as probe:
            self.assertEqual(verification.requires_verification(None, required_verification=declaration),
                             (True, {"invalid": True}))
            probe.assert_called_once_with("--completion-probe", "dispatch-verification-spec",
                                          {"declaration": declaration})
            for decline in (None, {"required": False, "spec": declaration}):
                probe.return_value = decline
                self.assertEqual(verification.requires_verification(None, required_verification=declaration),
                                 (True, declaration))

    def test_python_only_selector_types_still_fail_closed(self):
        declaration = {"selectors": ("test_page.Case.test_run",)}
        with patch.object(verification.NativeProbe, "request") as probe:
            self.assertEqual(verification.requires_verification(None, required_verification=declaration),
                             (True, {"invalid": True}))
            probe.assert_not_called()

    def test_combined_plan_cannot_substitute_parent_evidence_or_early_success(self):
        declaration = {"selectors": ["test_worker"]}
        packet = {"checks": [{"cmd": "worker process exit", "provenance": "process_completion",
                              "log": "private output"}]}
        prepared = {"rules": "/rules", "worker_owned_verification": True,
                    "preflight_evidence": "/parent", "worker_preflight_evidence": "/worker",
                    "required_verification": False}
        for plan in ({"evidence_paths": ["/worker"]}, {"evidence_paths": ["/parent"]},
                     {"early_verdict": {"verification_required": False, "satisfied": True}}):
            response = {"classification": "process_completion", "required": True,
                        "spec": {**declaration, "test_directory": "tests"}, "plan": plan}
            with patch.object(verification.NativeProbe, "available", return_value=True), patch.object(
                verification.NativeProbe, "request", side_effect=[response, None]
            ) as probe, patch.object(verification.ExecutionReceipts, "inspect_selection",
                                    return_value={"ok": False, "reason": "missing"}) as inspect:
                verdict = verification.assess_completion_verification(
                    packet, required_verification=declaration, prepared=prepared, working_dir="/work")
                self.assertFalse(verdict["satisfied"])
                self.assertTrue(verdict["verification_required"])
                self.assertEqual(["dispatch-verification-plan", "dispatch-verification-verdict"],
                                 [call.args[1] for call in probe.call_args_list])
                self.assertNotIn("log", probe.call_args_list[0].args[2]["checks"][0])
                inspect.assert_called_once_with(verification.Path("/worker"), selectors=["test_worker"],
                                               test_directory="tests")
