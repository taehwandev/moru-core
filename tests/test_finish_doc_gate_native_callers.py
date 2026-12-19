"""Focused native-probe caller tests for documentation gate validation."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from agent_finish_gate_doc_test_validators import (
    DOCUMENTATION_EVIDENCE_REQUIRED,
    DOCUMENTATION_SKIP_NEEDS_APPROVAL,
    validate_documentation,
)
from support.native_probe_transport import NativeProbe, _process_environment


class FinishDocGateNativeCallersTest(unittest.TestCase):
    def test_batch_keeps_documentation_after_policy_and_legacy_rechecks(self):
        from agent_finish_gate_policy import validate_gate_evidence

        gate = "documentation"
        evidence = {gate: "not applicable"}
        base = {"failures": ["policy"], "memory_store_check": None}
        with patch.object(NativeProbe, "available", return_value=True):
            with patch.object(NativeProbe, "request", return_value=dict(
                base, documentation_failures=[DOCUMENTATION_SKIP_NEEDS_APPROVAL],
            )) as request:
                self.assertEqual(["policy", DOCUMENTATION_SKIP_NEEDS_APPROVAL],
                                 validate_gate_evidence(evidence, [gate]))
                self.assertEqual(1, request.call_count)
                self.assertTrue(request.call_args.args[2]["include_documentation"])
            for reply in (base, dict(base, documentation_failures=[False])):
                with patch.object(NativeProbe, "request", side_effect=lambda *args: (
                    reply if args[1] == "finish-gate-policy-batch" else None
                )):
                    self.assertIn(DOCUMENTATION_SKIP_NEEDS_APPROVAL, validate_gate_evidence(evidence, [gate]))


    def test_transport_isolates_doc_gate_probe(self) -> None:
        with patch.dict("os.environ", {"HOME": "/tmp", "OPENROUTER_API_KEY": "secret"}, clear=True):
            env = _process_environment("--completion-probe", "finish-doc-gate-validate")
        self.assertIsNotNone(env)
        self.assertNotIn("OPENROUTER_API_KEY", env or {})

    def test_validate_documentation_uses_native_reply_and_falls_back_on_malformed(self) -> None:
        with patch.object(NativeProbe, "request", return_value={"failures": ["native doc refusal"]}) as probe:
            self.assertEqual(["native doc refusal"], validate_documentation("updated AGENTS.md because contract"))
            probe.assert_called_once_with(
                "--completion-probe",
                "finish-doc-gate-validate",
                {"evidence": "updated AGENTS.md because contract"},
            )
        with patch.object(NativeProbe, "request", return_value={"failures": []}):
            self.assertEqual([], validate_documentation("incomplete"))
        for malformed in (None, {}, {"failures": "bad"}, {"failures": [1]}, {"failures": [], "extra": 1}):
            with patch.object(NativeProbe, "request", return_value=malformed):
                self.assertEqual([DOCUMENTATION_EVIDENCE_REQUIRED], validate_documentation(""))
                self.assertEqual([DOCUMENTATION_SKIP_NEEDS_APPROVAL], validate_documentation("not applicable"))


if __name__ == "__main__":
    unittest.main()
