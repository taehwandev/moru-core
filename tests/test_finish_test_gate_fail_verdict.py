"""A declared failing verdict cannot be recorded or reused as a passing tests gate."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from agent_finish_gate_doc_test_validators import (
    TESTS_FAILING_OR_ZERO_EVIDENCE,
    validate_tests,
)
from agent_finish_gate_policy import validate_gate_evidence, validate_gate_records
from agent_gate_evidence import (
    merge_gate_evidence_from_ledger,
    record_gate_evidence,
    synthesize_gate_evidence,
)
from support.native_probe_transport import NativeProbe

# The fields of run 7afa9fe2d2834f94bd48a60a3ffdc254, recorded there as SUCCESS.
RECORDED = {
    "check": "d1838a38 full precheck: cargo full-binary runs, Python 3.9.6 and 3.14.5 suites",
    "result": "FAIL: 3.9.6 suite 654 modules 10170 tests 0 failed; 4 intermittent cargo "
              "failures in 13 runs; Python 3.14.5 fails observed_tests, device_mcp, "
              "native_operator_review",
}
# Shared with the Rust matcher test in finish_test_gate_verdict.rs.
ROWS = json.loads(
    (Path(__file__).parent / "fixtures" / "finish_test_gate_fail_verdict.json")
    .read_text(encoding="utf-8")
)
FAILING = tuple(ROWS["failing"])
PASSING = tuple(ROWS["passing"])


class FailingVerdictTest(unittest.TestCase):
    def test_declared_failures_are_rejected_and_passes_are_kept(self):
        with patch.object(NativeProbe, "request", return_value=None):
            for text in FAILING:
                self.assertEqual([TESTS_FAILING_OR_ZERO_EVIDENCE], validate_tests(text), text)
            for text in PASSING:
                self.assertEqual([], validate_tests(text), text)

    def test_stale_native_acceptance_cannot_hide_a_declared_failure(self):
        stale = {"failures": [], "memory_store_check": None, "test_failures": []}
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value=stale):
            self.assertEqual([TESTS_FAILING_OR_ZERO_EVIDENCE],
                             validate_gate_evidence({"tests": FAILING[0]}, ["tests"]))
        with patch.object(NativeProbe, "request", return_value={"failures": []}):
            self.assertEqual([TESTS_FAILING_OR_ZERO_EVIDENCE], validate_tests(FAILING[0]))

    def test_inline_failure_contradicting_successful_fields_is_rejected(self):
        fields = {"executed": 5, "passed": 5, "failed": 0, "skipped": 0, "exit_code": 0}
        with patch.object(NativeProbe, "request", return_value=None):
            for text in ("pytest; failed=1", "pytest; exit_code=1"):
                self.assertEqual([TESTS_FAILING_OR_ZERO_EVIDENCE],
                                 validate_tests(text, fields=fields), text)
            self.assertEqual([], validate_tests("pytest 5 tests passed", fields=fields))

    def test_gate_record_refuses_a_prefixed_verdict(self):
        route = {"command": "feature", "gates": ["tests"]}
        with patch.object(NativeProbe, "request", return_value=None):
            for result in ("pytest FAILED: module B; 12 tests 0 failed",
                           "12 tests 0 failed, suite FAIL"):
                rendered, _ = synthesize_gate_evidence(
                    "tests", "", {"check": "suite", "result": result})
                failures, _, _ = validate_gate_records(
                    {"tests": rendered}, route, SCRIPTS.parent, SCRIPTS.parent)
                self.assertEqual([TESTS_FAILING_OR_ZERO_EVIDENCE], failures, result)

    def test_recorded_success_row_is_rejected_on_every_revalidation(self):
        route = {"command": "feature", "gates": ["tests"]}
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "preflight.json"
            path.write_text("{}", encoding="utf-8")
            record_gate_evidence(evidence_path=path, preflight={"route": route},
                                 gate="tests", fields=RECORDED)
            with patch.object(NativeProbe, "request", return_value=None):
                for _ in range(2):
                    merged, _diagnostics = merge_gate_evidence_from_ledger(
                        route=route, evidence_path=path)
                    self.assertEqual([TESTS_FAILING_OR_ZERO_EVIDENCE],
                                     validate_gate_evidence(merged, ["tests"]))


if __name__ == "__main__":
    unittest.main()
