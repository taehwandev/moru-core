"""Unit tests for native unittest-result CLI, sys.path, verdict, and bound-report probes (Unit #34)."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_unittest_result as runner  # noqa: E402
from support.native_probe_transport import _ISOLATED_COMPLETION_OPERATIONS  # noqa: E402


class UnittestResultPolicyNativeTests(unittest.TestCase):
    def test_operations_are_registered_as_isolated_completion_probes(self) -> None:
        for op in (
            "unittest-empty-receipt",
            "unittest-run-outcome",
            "unittest-result-cli-validate",
            "unittest-result-sys-path-filter",
            "unittest-result-verdict",
            "unittest-result-bound-report",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_empty_receipt_counts_and_exact_fallback(self):
        for run, skipped, expected, ok, success in (
            (0, 0, 0, True, False), (2, 1, 1, True, False),
            (2, 0, 1, True, True), (1, 0, 0, False, False),
        ):
            with patch.object(runner, "_report_command", return_value=["local"]):
                result = runner._ProofResult(io.StringIO(), False, 0, selected_names=["private"])
            result.testsRun = run
            result.skipped_methods = skipped
            result.skipped = [None] * 3
            result.expectedFailures = [None] * expected
            if not ok:
                result.unexpectedSuccesses.append(None)
            receipt = dict(successful=success, passed_ids=[], failed_ids=[], passed_selectors=[],
                           failed_selectors=[], ids_complete=True, passed_count=0, skip_events=3)
            with patch.object(runner, "_completion_probe", return_value=receipt) as probe:
                self.assertIs(runner._receipt_evidence(result), receipt)
                probe.assert_called_once_with("unittest-empty-receipt", {
                    "tests_run": run, "was_successful": ok, "expected_failures": expected,
                    "skip_events": 3, "skipped_methods": skipped,
                })
                for reply in (None, {}, dict(receipt, successful=not success), dict(receipt, extra=1),
                              dict(receipt, passed_count=False), dict(receipt, passed_ids=["fake"])):
                    probe.return_value = reply
                    actual = runner._receipt_evidence(result)
                    self.assertEqual(actual, receipt)
                    self.assertIsNot(actual, reply)
                probe.reset_mock()
                result.selected_names = ["x"] * 65
                self.assertEqual(runner._receipt_evidence(result), receipt)
                probe.assert_not_called()

    def test_run_outcome_separates_exit_and_execution_evidence(self):
        with patch.object(runner, "_completion_probe") as probe:
            for total, skipped, xfail, ok, executed, success in (
                (0, 0, 0, True, 0, False), (3, 2, 1, True, 0, False),
                (4, 2, 1, True, 1, True), (2, 0, 0, False, 2, False),
            ):
                result = unittest.TestResult()
                result.testsRun = total
                result.skipped_methods = skipped
                result.skipped = [(None, "private")] * (skipped + 2)
                result.expectedFailures = [(None, "private")] * xfail
                if not ok:
                    result.errors.append((None, "private"))
                expected = dict(executed=executed, successful=success, exit_code=int(not ok))
                probe.return_value = expected
                self.assertIs(runner._run_outcome(result), expected)
                probe.assert_called_with("unittest-run-outcome", {
                    "runner_ok": ok, "tests_run": total, "skipped_methods": skipped,
                    "expected_failures": xfail,
                })
                for bad in (None, {}, dict(expected, extra=True), dict(expected, successful=not success),
                            dict(expected, executed=executed+1), dict(expected, exit_code=not ok)):
                    probe.return_value = bad
                    actual = runner._run_outcome(result)
                    self.assertEqual(actual, expected)
                    self.assertIsNot(actual, bad)
            probe.reset_mock()
            result.errors.clear()
            self.assertTrue(runner._run_outcome(result)["successful"])
            probe.assert_not_called()

    def test_run_outcome_transport_isolated_and_absent(self):
        self._assert_isolated_transport("unittest-run-outcome")

    def test_empty_receipt_transport_isolated_and_absent(self):
        self._assert_isolated_transport("unittest-empty-receipt")

    def _assert_isolated_transport(self, op):
        env = {"HOME": "/fixture", "PRIVATE": "omit", "CODEX_PROJECT_DIR": "/project"}
        with patch.dict(os.environ, env, clear=True), patch.object(Path, "is_file", return_value=False) as binary, \
                patch.object(runner.subprocess, "run") as invoke:
            self.assertIsNone(runner._completion_probe(op, {}))
            invoke.assert_not_called()
            binary.return_value = True
            for version in (True, 1):
                raw = json.dumps({"schema_version": version, "result": {}})
                invoke.return_value = subprocess.CompletedProcess([], 0, raw, "")
                self.assertEqual(runner._completion_probe(op, {}), None if version is True else {})
                self.assertEqual(invoke.call_args.kwargs["env"], {"HOME": "/fixture", "MORU_HOME": str(ROOT)})

    def test_cli_validate_dispatch_selectors_admission_and_forged_rejection(self) -> None:
        argv = ["/repo", "/repo/tests", '@selectors:["suite.Case","끝.사례"]', "/tmp/r.json"]
        expected = {
            "mode": "runner", "valid": True, "exec_program": None,
            "project": "/repo", "directory": "/repo/tests",
            "pattern": argv[2], "receipt": "/tmp/r.json",
            "selection_mode": "selectors", "selected_names": ["suite.Case", "끝.사례"],
            "error": None,
        }
        with patch.object(runner, "_completion_probe", return_value=expected) as probe:
            self.assertEqual(expected, runner._validate_cli_policy(argv))
            probe.assert_called_once_with("unittest-result-cli-validate", {"argv": argv, "admission_env": None})

        # Forged native reply attempting to approve invalid empty selectors or mutate receipt fails closed.
        for forged in (None, {**expected, "receipt": "/tmp/evil.json"}, {**expected, "selected_names": []}):
            with patch.object(runner, "_completion_probe", return_value=forged):
                self.assertEqual(expected, runner._validate_cli_policy(argv))

        with patch.object(runner, "_completion_probe", return_value={"mode": "runner", "valid": True}):
            bad = runner._validate_cli_policy(["/repo", "/repo/tests", "@selectors:[]", "/tmp/r.json"])
        self.assertFalse(bad["valid"])
        self.assertEqual("invalid_selector_count", bad["error"])

        with patch.object(runner, "_completion_probe", return_value=None):
            adm = runner._validate_cli_policy(["/usr/bin/python3", "-m", "x"], admission_env="1")
            self.assertEqual(("admission", True, "/usr/bin/python3"), (adm["mode"], adm["valid"], adm["exec_program"]))
            bad_adm = runner._validate_cli_policy([], admission_env="1")
            self.assertFalse(bad_adm["valid"])
            self.assertEqual("missing_exec_command", bad_adm["error"])

    def test_sys_path_filter_and_request_plan_enforce_isolation_and_bounds(self) -> None:
        scripts_dir = str(Path(runner.__file__).resolve().parent)
        support_dir = str(Path(scripts_dir) / "support")
        entries = [scripts_dir, "/usr/lib/python", support_dir]
        expected_path = [str(Path("/repo/tests").resolve()), str(Path("/repo").resolve()), "/usr/lib/python"]
        with patch.object(
            runner, "_completion_probe", return_value={"sys_path": expected_path, "dropped_count": 2}
        ) as probe:
            self.assertEqual(expected_path, runner._build_isolated_sys_path("/repo", "/repo/tests", entries))
            self.assertEqual("unittest-result-sys-path-filter", probe.call_args.args[0])
            self.assertEqual("sys_path", probe.call_args.args[1]["mode"])

        # Forged reply leaving Moru's scripts dir in sys.path is rejected fail-closed.
        with patch.object(
            runner, "_completion_probe", return_value={"sys_path": [*expected_path, scripts_dir], "dropped_count": 1}
        ):
            self.assertEqual(expected_path, runner._build_isolated_sys_path("/repo", "/repo/tests", entries))

        # Request wire planning enforces event/selector/byte limits.
        with patch.object(runner, "_completion_probe", return_value=None):
            self.assertEqual("direct", runner._plan_report_request_policy(10, ["suite"], 512)["decision"])
            self.assertEqual("prefix_compress", runner._plan_report_request_policy(3000, ["suite"], 300_000)["decision"])
            self.assertEqual(
                {"decision": "decline", "reason": "excess_events"},
                runner._plan_report_request_policy(4097, ["suite"], 100),
            )
            self.assertEqual(
                {"decision": "decline", "reason": "excess_selectors"},
                runner._plan_report_request_policy(1, [f"s{i}" for i in range(65)], 100),
            )

    def test_verdict_and_bound_report_enforce_zero_executed_and_selector_binding(self) -> None:
        # All-skipped run must report receipt.successful == False even if forged native reply claims True.
        forged_ok = {
            "executed": 0, "exit_code": 0,
            "receipt": {
                "tests_run": 2, "successful": True, "passed_ids": [], "failed_ids": [],
                "passed_selectors": [], "failed_selectors": [], "ids_complete": True,
                "passed_count": 0, "skip_events": 2,
            },
        }
        with patch.object(runner, "_completion_probe", return_value=forged_ok) as probe:
            actual = runner._evaluate_verdict_policy(2, True, 2, 2, 0, 0, ["suite"], [])
            probe.assert_called_once()
            self.assertEqual("unittest-result-verdict", probe.call_args.args[0])
        self.assertEqual(0, actual["executed"])
        self.assertEqual(0, actual["exit_code"])
        self.assertFalse(actual["receipt"]["successful"])

        # Long Unicode ID truncates passed_ids while preserving passed_selectors before truncation.
        long_id = "case." + "문" * 200
        with patch.object(runner, "_completion_probe", return_value=None):
            verdict = runner._evaluate_verdict_policy(1, True, 0, 3, 0, 1, ["case"], [(True, long_id)])
        self.assertTrue(verdict["receipt"]["successful"])
        self.assertFalse(verdict["receipt"]["ids_complete"])
        self.assertEqual([], verdict["receipt"]["passed_ids"])
        self.assertEqual(["case"], verdict["receipt"]["passed_selectors"])

        # Bound report check rejects forged selector drop or bool passed_count even if native claims bound=True.
        good_report = {k: v for k, v in verdict["receipt"].items() if k != "tests_run"}
        with patch.object(
            runner, "_completion_probe", return_value={"bound": True, "mismatch_reason": None}
        ) as probe:
            ok = runner._evaluate_bound_report_policy(good_report, 1, True, 0, 3, 0, 1, ["case"], [(True, long_id)])
            self.assertEqual({"bound": True, "mismatch_reason": None}, ok)
            self.assertEqual("unittest-result-bound-report", probe.call_args.args[0])

            tampered = runner._evaluate_bound_report_policy(
                {**good_report, "passed_count": True}, 1, True, 0, 3, 0, 1, ["case"], [(True, long_id)],
            )
            self.assertEqual({"bound": False, "mismatch_reason": "passed_count_mismatch"}, tampered)

    def test_module_stays_stdlib_only_for_isolated_bootstrap(self) -> None:
        source = (ROOT / "scripts" / "agent_unittest_result.py").read_text(encoding="utf-8")
        self.assertNotIn("from support.", source)
        self.assertNotIn("import support", source)


if __name__ == "__main__":
    unittest.main()
