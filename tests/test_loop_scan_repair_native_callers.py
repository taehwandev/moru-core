"""Probe callers for loop consistency and repair command eligibility."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_loop_inputs import LoopInputs
from agent_verification_command import verification_command
from support.native_probe_transport import NativeProbe


class LoopScanRepairNativeCallersTest(unittest.TestCase):
    def test_capture_scans_twice_then_probes_and_refuses_drift_on_decline(self):
        inputs = LoopInputs.__new__(LoopInputs)
        first = {"head": "a", "index": "index", "outside": "outside", "owned": {}, "verifiers": {}}
        later = {**first, "head": "b"}
        with patch.object(NativeProbe, "request", return_value={"stable": True}) as probe:
            with patch.object(inputs, "_capture", side_effect=[first, first]) as scan:
                self.assertIs(inputs.capture(), first)
                self.assertEqual(scan.call_count, 2)
            probe.assert_called_once_with("--completion-probe", "loop-double-scan-consistency",
                                          {"current": first, "accepted": first})
            for reply in ({"stable": False}, None, {"stable": 1}):
                with self.subTest(reply=reply), patch.object(inputs, "_capture", side_effect=[first, later]) as scan:
                    probe.return_value = reply
                    with self.assertRaisesRegex(ValueError, "inputs changed during capture"):
                        inputs.capture()
                    self.assertEqual(scan.call_count, 2)

    def test_repair_unittest_eligibility_uses_probe_and_reconstructs_known_argv(self):
        root = Path("/fixture")
        args = {"project": root, "rules": root, "target": root / "test_fixture.py",
                "verification_kind": "unittest", "test_selector": "test_fixture.Case.test_ok"}
        with patch.object(NativeProbe, "request", return_value={"valid": True}) as probe:
            self.assertEqual(verification_command(**args),
                             [sys.executable, "-m", "unittest", "test_fixture.Case.test_ok"])
            probe.assert_called_once_with("--completion-probe", "repair-command-eligibility",
                {"kind": "unittest", "selector": "test_fixture.Case.test_ok"})
            invalid = {**args, "test_selector": "-fail"}
            for decline in (None, {"valid": False}, {"valid": 1}):
                probe.return_value = decline
                self.assertEqual(verification_command(**invalid), [])
            probe.return_value = None
            self.assertEqual(verification_command(**args)[-1], "test_fixture.Case.test_ok")
