"""Focused parity, negative-control, and fallback tests for run_smoke_checks native policy probes."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import run_smoke_checks as smoke  # noqa: E402
from support import native_probe_transport
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS  # noqa: E402


class RunSmokeChecksPolicyNativeTests(unittest.TestCase):
    def test_isolated_completion_operations_register_smoke_checks_policy_ops(self) -> None:
        expected = {
            "smoke-checks-suite-outcome",
            "smoke-checks-cli-parse",
            "smoke-checks-eval-assertion",
            "smoke-checks-validate-fixture",
            "smoke-checks-project-report",
        }
        self.assertTrue(expected.issubset(_ISOLATED_COMPLETION_OPERATIONS))

    def test_hook_command(self):
        op = "smoke-hook-command"
        with mock.patch.dict(os.environ, {"HOME": str(ROOT), "UNRELATED": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(native_probe_transport._process_environment(
                "--completion-probe", op)))
        for batch, stage, tail in (
            (None, "finish", ["--allow-vibeguard-review", "E2E testing in temporary directory"]),
            ("gate file", "gate-batch", ["--gate-json", "gate file"]),
        ):
            args = [stage, "--project", "a b", "--rules", str(ROOT), "--evidence", "경로", *tail]
            expected = [sys.executable, str(ROOT / "scripts" / "agent-hook.py"), *args]
            with mock.patch.object(NativeProbe, "available", return_value=False):
                self.assertEqual(expected, smoke._hook_command("a b", "경로", batch))
            for reply in (None, OSError(), {"args": args}, {"args": args + ["--force"]},
                          {"args": args[:-1] + ["other"]}, {"args": args, "extra": True}):
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", side_effect=[reply]) as probe):
                    self.assertEqual(expected, smoke._hook_command("a b", "경로", batch))
                    probe.assert_called_once_with("--completion-probe", op, {
                        "project": "a b", "rules": str(ROOT), "evidence": "경로", "batch": batch})

    def test_suite_replay_only_on_decline_and_isolated_environment(self):
        op = "smoke-checks-suite-outcome"
        with mock.patch.dict(os.environ, {"HOME": str(ROOT), "UNRELATED": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(native_probe_transport._process_environment(
                "--completion-probe", op)))
        for code, expected in ((125, None), (-9, 1), (0, 0), (1, 1), (2, 2), (126, 126)):
            for reply in ({"exit_code": expected}, None, OSError(), {"exit_code": None},
                          {"exit_code": False}, {"exit_code": 0, "extra": True}):
                with mock.patch.object(NativeProbe, "available", return_value=True), mock.patch.object(
                    NativeProbe, "request", side_effect=[reply]
                ) as probe, mock.patch.object(smoke.subprocess, "run", return_value=mock.Mock(returncode=code)):
                    actual = smoke._native_suite()
                    self.assertEqual(expected, actual)
                    self.assertIs(type(actual), type(expected))
                    probe.assert_called_once_with("--completion-probe", op, {"returncode": code})

    def test_terminal_output_preserves_empty_and_multiline_errors(self):
        for message in (None, "", "private\n진단"):
            failed = message is not None
            prefix = "\n❌ Smoke check failed: " if failed else "\n" + "=" * 50 + (
                "\n✅ All E2E smoke checks passed successfully!\n" + "=" * 50)
            with mock.patch.object(NativeProbe, "available", return_value=False):
                expected = smoke._suite_outcome({"assertion_failed": failed})
                self.assertEqual({"exit_code": int(failed), "prefix": prefix}, expected)
            with contextlib.ExitStack() as stack:
                for name in ("_native_suite", "run_command", "test_start_hook", "test_gate_validation_failures",
                             "test_gate_validation_success", "test_finish_hook", "test_workflow_query"):
                    stack.enter_context(mock.patch.object(smoke, name, return_value=None))
                stack.enter_context(mock.patch.object(smoke.shutil, "copy"))
                if failed:
                    smoke.test_start_hook.side_effect = AssertionError(message)
                stack.enter_context(mock.patch.object(NativeProbe, "available", return_value=True))
                probe = stack.enter_context(mock.patch.object(NativeProbe, "request", return_value={
                    "exit_code": 0, "prefix": "forged"}))
                output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                self.assertEqual(int(failed), smoke.main([]))
                self.assertTrue(output.getvalue().endswith(prefix + (message or "") + "\n"))
                probe.assert_called_once_with("--completion-probe", "smoke-checks-suite-outcome",
                                              {"assertion_failed": failed})
                if failed:
                    smoke.test_finish_hook.assert_not_called()

    def test_cli_parse_handles_run_help_errors_forgeries_and_main_wiring(self) -> None:
        for argv, action, code in (
            ([], "run", 0),
            (["-h"], "help", 0),
            (["--help"], "help", 0),
            (["--unknown"], "usage_error", 2),
        ):
            with self.subTest(argv=argv):
                expected = smoke._parse_cli_args_python(argv)
                self.assertEqual((expected["action"], expected["exit_code"]), (action, code))
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", return_value=dict(expected)) as req):
                    self.assertEqual(smoke._parse_cli_args(argv), expected)
                req.assert_called_once_with("--completion-probe", "smoke-checks-cli-parse", {"argv": argv})

        forged = {"status": "ok", "action": "run", "exit_code": 0, "stdout": None, "stderr": None}
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value=forged)):
            self.assertEqual(smoke._parse_cli_args(["--unknown"])["exit_code"], 2)

        out, err = io.StringIO(), io.StringIO()
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value=None) as req,
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
            rc = smoke.main(["--help"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "usage: moru-hook smoke-checks")
        self.assertEqual(err.getvalue(), "")
        req.assert_called_once_with("--completion-probe", "smoke-checks-cli-parse", {"argv": ["--help"]})

    def test_eval_assertion_covers_all_five_stages_and_rejects_forgeries(self) -> None:
        valid_rejection = (
            "FAIL gate\n- gate evidence ledger update failed: alignment brief evidence must state "
            "shared understanding, possible differences, unsupported assumptions/unknowns or minimal "
            "blocker questions, and the user-visible checkpoint. Missing: possible differences; "
            "unsupported assumptions/unknowns or minimal blocker questions; user-visible checkpoint"
        )
        cases = [
            ("start", {"returncode": 0, "stdout": "ok", "stderr": "", "preflight_exists": True}, True),
            ("start", {"returncode": 0, "stdout": "ok", "stderr": "", "preflight_exists": False}, False),
            ("alignment_rejection", {"returncode": 1, "stdout": valid_rejection}, True),
            ("alignment_rejection", {"returncode": 0, "stdout": valid_rejection}, False),
            ("alignment_rejection", {"returncode": 1, "stdout": valid_rejection + "\nSUCCESS gate"}, False),
            ("gate_batch", {"returncode": 0, "stdout": "source docs\nclassify request", "stderr": "",
                            "expected_gates": ["source docs", "classify request"]}, True),
            ("gate_batch", {"returncode": 0, "stdout": "source docs", "stderr": "",
                            "expected_gates": ["source docs", "missing gate"]}, False),
            ("finish", {"returncode": 0, "stdout": "SUCCESS finish", "stderr": ""}, True),
            ("finish", {"returncode": 1, "stdout": "FAIL finish", "stderr": "err"}, False),
            ("workflow_query", {"returncode": 0,
                                "stdout": json.dumps({"query": "triage", "results": [{"path": "triage.md"}]}),
                                "stderr": ""}, True),
            ("workflow_query", {"returncode": 0,
                                "stdout": json.dumps({"query": "triage", "results": [{"path": "other.md"}]}),
                                "stderr": ""}, False),
        ]
        for stage, payload, expected_ok in cases:
            with self.subTest(stage=stage, expected_ok=expected_ok):
                expected = smoke._eval_assertion_policy_python(stage, payload)
                self.assertEqual(expected["passed"], expected_ok)
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", return_value={"passed": not expected_ok, "error": None}) as req):
                    got = smoke._eval_assertion_policy(stage, payload)
                self.assertEqual(got, expected)
                req.assert_called_once_with("--completion-probe", "smoke-checks-eval-assertion",
                                            {"stage": stage, **payload})

    def test_validate_fixture_and_project_report_enforce_invariants(self) -> None:
        real_fixture = json.loads(smoke.GATE_FIXTURE.read_text(encoding="utf-8"))
        validated = smoke._validate_fixture_policy("gate_fixture", {"records": real_fixture})
        self.assertTrue(validated["valid"])
        self.assertIn("alignment brief", validated["gates"])

        bad_fixture = smoke._validate_fixture_policy("gate_fixture", {"records": [{"gate": "", "status": "SUCCESS"}]})
        self.assertEqual(bad_fixture, {"valid": False, "error": "record_0_missing_gate", "gates": []})

        env_res = smoke._validate_fixture_policy("scratch_env", {
            "env_keys": ["GIT_CONFIG_GLOBAL", "GIT_DIR", "GIT_WORK_TREE", "PATH"],
        })
        self.assertEqual(env_res, {"eligible": False, "blocking_env_keys": ["GIT_DIR", "GIT_WORK_TREE"]})

        plan = smoke._project_report_policy("plan", {})
        self.assertEqual(plan["steps"], ["start", "alignment_rejection", "gate_batch", "finish", "workflow_query"])

        verdict = smoke._project_report_policy("verdict", {
            "steps": [
                {"name": "start", "passed": True, "error": None},
                {"name": "alignment_rejection", "passed": False, "error": "Expected gate exit 1"},
            ]
        })
        self.assertEqual(verdict["exit_code"], 1)
        self.assertEqual(verdict["first_failure"], "Expected gate exit 1")
        self.assertEqual(verdict["closing_lines"], ["❌ Smoke check failed: Expected gate exit 1"])


if __name__ == "__main__":
    unittest.main()
