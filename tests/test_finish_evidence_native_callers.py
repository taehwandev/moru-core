"""Observe the normal finish policy through both native evidence probes."""

import unittest
from unittest.mock import patch

from agent_finish_gate_policy import validate_gate_evidence
from support.native_probe_transport import NativeProbe


class FinishEvidenceNativeCallersTest(unittest.TestCase):
    def test_ambiguity_uses_probe_and_preserves_rejection_on_decline(self):
        gate = "ambiguity check"
        with patch.object(NativeProbe, "request", return_value={"missing": [0]}) as probe:
            failures = validate_gate_evidence({gate: "No BLOCKERS"}, [gate])
            self.assertIn("ambiguity check evidence must state no blockers", failures[0])
            protocol, operation, payload = probe.call_args.args
            self.assertEqual((protocol, operation), ("--completion-probe", "finish-ambiguity-evidence"))
            self.assertEqual(payload["text"], "no blockers")
            self.assertIn("no blocker", payload["groups"][0])
            probe.return_value = {"missing": []}
            self.assertEqual(validate_gate_evidence({gate: "No BLOCKERS"}, [gate]), [])
            probe.return_value = None
            self.assertEqual(validate_gate_evidence({gate: "No BLOCKERS"}, [gate]), [])
            self.assertEqual(validate_gate_evidence({gate: "Still open"}, [gate]), failures)

    def test_alignment_uses_native_order_and_rejects_invalid_indices(self):
        gate = "alignment brief"
        evidence = {gate: "같은 이해"}
        with patch.object(NativeProbe, "request", return_value={"missing": [1, 3]}) as probe:
            failures = validate_gate_evidence(evidence, [gate])
            self.assertTrue(failures[0].endswith("Missing: possible differences; user-visible checkpoint"))
            protocol, operation, payload = probe.call_args.args
            self.assertEqual((protocol, operation), ("--completion-probe", "finish-alignment-evidence"))
            self.assertIn("같은 이해", payload["groups"][0])
            for malformed in (None, {"missing": [1, 1]}, {"missing": [4]}, {"missing": [True]}):
                probe.return_value = malformed
                [failure] = validate_gate_evidence(evidence, [gate])
                self.assertTrue(failure.endswith(
                    "Missing: possible differences; unsupported assumptions/unknowns or minimal blocker questions; "
                    "user-visible checkpoint"))
