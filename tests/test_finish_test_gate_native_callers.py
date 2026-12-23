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
    def test_policy_batch_reuses_test_verdict_and_preserves_order(self):
        from agent_finish_gate_policy import validate_gate_evidence

        base = {"failures": ["policy"], "memory_store_check": None}
        evidence = {"tests": "0 tests passed", "documentation": "docs"}
        fields = {"tests": {"executed": 0, "ignored": None}}
        with patch.object(NativeProbe, "available", return_value=True):
            reply = dict(base, documentation_failures=["docs"], test_failures=[TESTS_FAILING_OR_ZERO_EVIDENCE])
            with patch.object(NativeProbe, "request", return_value=reply) as request:
                self.assertEqual(["policy", "docs", TESTS_FAILING_OR_ZERO_EVIDENCE],
                                 validate_gate_evidence(evidence, list(evidence), gate_fields=fields))
                self.assertEqual(1, request.call_count)
                self.assertEqual({"executed": "0"}, request.call_args.args[2]["test_fields"])
            for legacy in (base, dict(base, test_failures=[False])):
                with patch.object(NativeProbe, "request", side_effect=lambda *args: (
                    legacy if args[1] == "finish-gate-policy-batch" else None
                )):
                    self.assertIn(TESTS_FAILING_OR_ZERO_EVIDENCE, validate_gate_evidence(evidence, ["tests"]))

    def test_inline_fallback_uses_all_fields_only_without_explicit_counts(self):
        evidence = "İ executed=2 passed=2 failed=0 skipped=0 exit_code=0"
        with patch.object(NativeProbe, "request", return_value=None):
            for fields in (None, {}, {"check": "unit"}, {"executed": " "}):
                self.assertEqual([], validate_tests(evidence, fields=fields))
            self.assertIn("missing: passed", validate_tests(evidence, fields={"executed": 1})[0])
            self.assertEqual([TESTS_FAILING_OR_ZERO_EVIDENCE], validate_tests(evidence + " failed=1", fields={}))

    def test_decimal_and_oversize_count_reference_verdicts(self):
        with patch.object(NativeProbe, "request", return_value=None):
            good = "executed=０２ passed=٢ failed=-０ skipped=० exit_code=0"
            self.assertEqual([], validate_tests(good))
            self.assertIn("exceeds executed", validate_tests(good.replace("٢", "٣"))[0])
            self.assertEqual([TESTS_FAILING_OR_ZERO_EVIDENCE], validate_tests(good.replace("-０", "１")))
            self.assertIn("cannot be negative", validate_tests(good.replace("०", "-٢"))[0])
            fields = dict(executed="10", passed="９", failed="٠", skipped="1", exit_code="-0")
            self.assertEqual([], validate_tests("pytest", fields=fields))
            self.assertIn("integer", validate_tests("pytest", fields=dict(fields, passed="²"))[0])
            big = "9" * 80
            self.assertEqual([], validate_tests("pytest", fields=dict(fields, executed=big, passed=big)))
            for ratio in ("１/２", "1/" + big):
                self.assertEqual([TESTS_FAILING_OR_ZERO_EVIDENCE], validate_tests(f"pytest {ratio} tests"))

    def test_ratio_reference_compares_full_decimal_magnitudes(self):
        from agent_finish_gate_doc_test_validators import _ratio_verdict

        big = "9" * 640
        smaller = big[:-1] + "8"
        with patch.object(NativeProbe, "request", return_value=None):
            self.assertEqual([TESTS_FAILING_OR_ZERO_EVIDENCE],
                             validate_tests(f"pytest tests: 0 crash run {big}"))
        for text, expected in (
            (f"{big}/{big} tests", (True, False)),
            (f"{smaller}/{big} tests", (False, True)),
            (f"{big}/1 tests", (False, False)),
            (f"{big}/{big} seconds", (False, False)),
            ("0002/2 tests", (True, False)),
            ("2/02 tests", (False, False)),
            ("000/00", (False, True)),
            ("2/2 tests 1/3 tests", (True, True)),
        ):
            self.assertEqual(expected, _ratio_verdict(text), text)

    def test_script_verdict_separators_match_the_reference(self):
        from agent_finish_gate_doc_test_validators import _has_falsifiable_result

        for text in ("node tools/check.js\npassed", "node tools/check.js\n--flag passed",
                     "node tools/check.js --flag\n-> ok", "ok1"):
            self.assertTrue(_has_falsifiable_result(text), text)
        for text in ("node tools/check.js --flag\nother passed", "node tools/check.js --flag; passed",
                     "node tools/check.js --flag, passed", "book1", "ok0"):
            self.assertFalse(_has_falsifiable_result(text), text)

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
