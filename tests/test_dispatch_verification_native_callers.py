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
