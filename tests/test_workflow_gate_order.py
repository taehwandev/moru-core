"""Automatic gate placement, transport isolation and exact reply checks."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import workflow_gate_policy as policy


class GateOrderTests(unittest.TestCase):
    def test_priority_duplicate_and_missing_anchors(self):
        cases = [
            (["handoff", "verify", "verify"], ["tests", "tests", "alignment brief"],
             ["handoff", "tests", "verify", "verify", "alignment brief"]),
            (["orient", "act"], ["work surface resolution", "source docs", "ambiguity check",
                                 "documentation impact", "alignment brief", "agentic run state"],
             ["orient", "work surface resolution", "source docs", "documentation impact",
              "ambiguity check", "alignment brief", "agentic run state", "act"]),
            (["fix", "act"], ["cycle contract", "boundary plan", "multi-agent split decision"],
             ["fix", "cycle contract", "boundary plan", "multi-agent split decision", "act"]),
            (["report", "handoff"], ["product route re-entry", "side-effect audit",
                                    "documentation", "retrospective check"],
             ["report", "product route re-entry", "side-effect audit", "documentation",
              "retrospective check", "handoff"]),
            (["custom"], ["source docs", "future"], ["source docs", "custom", "future"]),
        ]
        for gates, automatic, expected in cases:
            original = gates.copy()
            with self.subTest(gates=gates), patch.object(policy, "automatic_gates", return_value=automatic):
                with patch.object(policy.NativeProbe, "request", return_value={"gates": expected}) as probe:
                    self.assertIs(policy.add_automatic_gates("task", gates), expected)
                    probe.assert_called_once_with("--completion-probe", "workflow-gate-order",
                                                  {"gates": original, "automatic": automatic})
                with patch.object(policy.NativeProbe, "request", return_value=None):
                    self.assertEqual(policy.add_automatic_gates("task", gates), expected)
                self.assertEqual(gates, original)

    def test_invalid_reply_cannot_remove_or_reorder_checks(self):
        expected = ["tests", "verify"]
        for reply in ([], {}, {"gates": expected, "extra": True}, {"gates": ["verify"]},
                      {"gates": ["verify", "tests"]}, {"gates": [True, "verify"]},
                      {"gates": ["tests", "tests", "verify"]}):
            with self.subTest(reply=reply), patch.object(policy, "automatic_gates", return_value=["tests"]), patch.object(
                policy.NativeProbe, "request", return_value=reply
            ):
                result = policy.add_automatic_gates("task", ["verify"])
                self.assertEqual(result, expected)
                self.assertIsNot(result, expected)

    def test_isolated_transport_and_absent_binary(self):
        output = json.dumps({"schema_version": 1, "result": {"gates": ["source docs"]}}).encode()
        with patch.dict(os.environ, {"AMBIENT_CANARY": "test"}, clear=True), patch.object(
            policy, "automatic_gates", return_value=["source docs"]
        ), patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, output, b"")) as run:
            for available in (False, True):
                with patch.object(policy.NativeProbe, "available", return_value=available):
                    self.assertEqual(policy.add_automatic_gates("cleanup", []), ["source docs"])
            run.assert_called_once()
            self.assertNotIn("AMBIENT_CANARY", run.call_args.kwargs["env"])
            self.assertEqual(run.call_args.args[0][-2:], ["--completion-probe", "workflow-gate-order"])
            self.assertEqual(json.loads(run.call_args.kwargs["input"]), {"gates": [], "automatic": ["source docs"]})

    def test_no_change_and_oversize_skip_probe(self):
        with patch.object(policy, "automatic_gates", return_value=["tests"]), patch.object(
            policy.NativeProbe, "request"
        ) as probe:
            self.assertEqual(policy.add_automatic_gates("task", ["tests"]), ["tests"])
            for gates in (["x"] * 129, ["x" * 257]):
                self.assertEqual(policy.add_automatic_gates("task", gates), gates + ["tests"])
            probe.assert_not_called()
