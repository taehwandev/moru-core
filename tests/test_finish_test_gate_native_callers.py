"""Focused native-probe caller tests for test gate validation."""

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
    TESTS_FAILING_OR_ZERO_EVIDENCE,
    TESTS_RESULT_REQUIRED,
    validate_tests,
)
from support.native_probe_transport import NativeProbe, _process_environment


class FinishTestGateNativeCallersTest(unittest.TestCase):
    def test_transport_isolates_test_gate_probe(self) -> None:
        with patch.dict("os.environ", {"HOME": "/tmp", "OPENROUTER_API_KEY": "secret"}, clear=True):
            env = _process_environment("--completion-probe", "finish-test-gate-validate")
        self.assertIsNotNone(env)
        self.assertNotIn("OPENROUTER_API_KEY", env or {})

    def test_validate_tests_uses_native_reply_and_falls_back_on_malformed(self) -> None:
        fields = {"executed": 5, "passed": 5, "failed": 0, "skipped": 0, "exit_code": 0}
        with patch.object(NativeProbe, "request", return_value={"failures": ["native test refusal"]}) as probe:
            self.assertEqual(["native test refusal"], validate_tests("pytest", fields=fields))
            probe.assert_called_once_with(
                "--completion-probe",
                "finish-test-gate-validate",
                {
                    "evidence": "pytest",
                    "fields": {"executed": "5", "passed": "5", "failed": "0", "skipped": "0", "exit_code": "0"},
                },
            )
        with patch.object(NativeProbe, "request", return_value={"failures": []}):
            self.assertEqual([], validate_tests("tests passed"))
        for malformed in (None, {}, {"failures": "bad"}, {"failures": [1]}, {"failures": [], "extra": 1}):
            with patch.object(NativeProbe, "request", return_value=malformed):
                self.assertEqual([TESTS_RESULT_REQUIRED], validate_tests("tests passed"))
                self.assertEqual([TESTS_FAILING_OR_ZERO_EVIDENCE], validate_tests("0 tests passed"))


if __name__ == "__main__":
    unittest.main()
