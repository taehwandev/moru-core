"""Unit tests for Unit #75 agent_shell_run native policies, negative controls, and fallbacks."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_shell_run as runner
from support import native_probe_transport


class ShellRunPolicyNativeTests(unittest.TestCase):
    def test_stop_admission_dispatch_and_exact_fallback(self) -> None:
        for owner, state, supported, expected in (
            (42, "done", True, "invalid_owner"),
            ("other", "done", False, "foreign_owner"),
            ("private", "done", False, "finished"),
            ("private", "starting", False, "unsupported"),
            ("private", "running", True, "stop"),
        ):
            for reply in (None, FileNotFoundError(), {"action": expected}, {"action": True},
                          {"action": "stop"}, {"action": "finished"}, {"action": "stop", "extra": 1}):
                with (
                    self.subTest(expected=expected, reply=reply),
                    mock.patch.dict(os.environ, MORU_HQ_ATTEMPT_RUN_ID="private"),
                    mock.patch.object(runner.NativeProbe, "request", side_effect=[reply]) as probe,
                ):
                    self.assertEqual(expected, runner._stop_admission(owner, state, supported))
                    probe.assert_called_once_with("--completion-probe", "shell-run-stop-admission", {
                        "valid_owner": isinstance(owner, str), "matches_owner": owner == "private",
                        "state": "" if state == "done" else state, "supported": supported,
                    })

    def test_forged_stop_cannot_write_control_for_foreign_or_unsupported_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, clear=True):
            root = Path(tmp)
            folder = root / ".moru" / "shell-runs" / ("a" * 32)
            folder.mkdir(parents=True)
            for owner, supported, reason in (("other", True, "different HQ run"),
                                             (None, 1, "does not support control stop")):
                status = {"hqRunId": owner, "state": "running", "controlSupported": supported}
                with (
                    mock.patch.object(runner, "_read", return_value=status),
                    mock.patch.object(runner.NativeProbe, "request", return_value={"action": "stop"}),
                    mock.patch.object(runner, "_write_atomic") as write,
                ):
                    with self.assertRaisesRegex(ValueError, reason):
                        runner.stop_run(root, folder.name, wait=0)
                    write.assert_not_called()

    def test_shell_run_policy_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(ROOT), "OPENAI_API_KEY": "sk-secret", "MORU_SESSION_TOKEN": "tok-secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "shell-wait-outcome",
                "shell-run-stop-admission",
                "shell-run-label-validate",
                "shell-run-admission-plan",
                "shell-run-exit-classify",
                "shell-run-cli-validate",
            ):
                self.assertIn(op, native_probe_transport._ISOLATED_COMPLETION_OPERATIONS)
                isolated = native_probe_transport._process_environment("--completion-probe", op)
                self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_wait_outcome_terminal_precedence_and_private_fields(self):
        with mock.patch.object(runner.NativeProbe, "request") as probe:
            for state in ("running", "starting"):
                self.assertIsNone(runner._wait_outcome({"state": state}, False))
            probe.assert_not_called()
            for state, code, gone, lost, expected in (
                ("running", 0, True, True, 1), ("starting", None, True, True, 1),
                ("done", None, True, False, 0), ("done", -9, False, False, -9),
                ("failed", False, False, False, 1), (None, None, False, False, 1),
                ("private", 7, True, False, 7),
            ):
                status = {"state": state, "exitCode": code, "name": "private", "ownerPid": 42}
                reply = {"lost": lost, "code": expected}
                probe.return_value = reply
                self.assertIs(runner._wait_outcome(status, gone), reply)
            probe.assert_called_with("--completion-probe", "shell-wait-outcome", {
                "state": "other", "gone": True, "code": 7,
            })

    def test_wait_outcome_rejects_forged_success_or_loss(self):
        status = {"state": "failed", "exitCode": 1}
        expected = {"lost": False, "code": 1}
        with mock.patch.object(runner.NativeProbe, "request") as probe:
            for reply in (None, [], {}, dict(expected, code=0), dict(expected, lost=True),
                          dict(expected, code=True), dict(expected, lost=0), dict(expected, extra=True)):
                with self.subTest(reply=reply):
                    probe.return_value = reply
                    actual = runner._wait_outcome(status, True)
                    self.assertEqual(actual, expected)
                    self.assertIsNot(actual, reply)
            probe.side_effect = FileNotFoundError
            self.assertEqual(runner._wait_outcome(status, False), expected)

    def test_label_validation_rejects_forged_approval_and_falls_back_on_decline(self) -> None:
        seen: list[tuple[str, dict]] = []

        def forged(_protocol: str, operation: str, payload: dict):
            seen.append((operation, payload))
            return {"valid": True, "error": None}

        with mock.patch.object(runner.NativeProbe, "request", side_effect=forged):
            self.assertEqual(runner.label("build-1.2 ok"), "build-1.2 ok")
            self.assertEqual(runner.label("빌드_1"), "빌드_1")
            for bad in ("", " leading", ".dot", "bad/slash", "a" * 49):
                with self.assertRaises(argparse.ArgumentTypeError):
                    runner.label(bad)
        self.assertTrue(all(op == "shell-run-label-validate" for op, _ in seen))

        with mock.patch.object(runner.NativeProbe, "request", return_value=None):
            self.assertEqual(runner.label("-ok"), "-ok")
            with self.assertRaises(argparse.ArgumentTypeError):
                runner.label("bad\nline")

    def test_admission_plan_and_wait_phase_block_forged_queue_bypass(self) -> None:
        seen: list[dict] = []

        def forged(_protocol: str, _operation: str, payload: dict):
            seen.append(payload)
            return {
                "slot_kind": None,
                "needs_memory_limit": False,
                "memory_test_mode": False,
                "ticket_env": None,
                "phase": "forged",
                "log_on_change": False,
            }

        with mock.patch.object(runner.NativeProbe, "request", side_effect=forged):
            suite_plan = runner._plan_admission("suite", "check", False)
            self.assertEqual(
                suite_plan,
                {
                    "slot_kind": "build",
                    "needs_memory_limit": True,
                    "memory_test_mode": True,
                    "ticket_env": "MORU_BUILD_TICKET",
                },
            )
            single_plan = runner._plan_admission("single", "check", True)
            self.assertEqual(
                single_plan,
                {
                    "slot_kind": None,
                    "needs_memory_limit": True,
                    "memory_test_mode": True,
                    "ticket_env": None,
                },
            )
            check_plan = runner._plan_admission(None, "check", True)
            self.assertEqual(check_plan["ticket_env"], "MORU_CHECK_TICKET")
            self.assertTrue(check_plan["needs_memory_limit"])
            self.assertFalse(check_plan["memory_test_mode"])

            queue_phase = runner._format_wait_phase("build", 4, 2, "queue", None)
            self.assertEqual(queue_phase, {"phase": "Waiting for build slot (queue #2)", "log_on_change": False})
            disk_phase = runner._format_wait_phase(
                "check", 1, 1, "disk_low", {"freeBytes": 512, "status": "disk_emergency"}
            )
            self.assertEqual(
                disk_phase,
                {
                    "phase": "Waiting for check slot (disk_low, 512 bytes free, disk_emergency)",
                    "log_on_change": True,
                },
            )
        self.assertEqual(len(seen), 5)

    def test_exit_and_memory_classification_reject_forged_verdicts_and_bool_int_confusion(self) -> None:
        def forged(_protocol: str, _operation: str, payload: dict):
            if payload["kind"] == "child_exit":
                return {"state": "done", "exit_code": False}
            return {"exceeded": 0, "message": "ok", "exit_code": 0}

        with mock.patch.object(runner.NativeProbe, "request", side_effect=forged):
            self.assertEqual(runner._classify_child_exit(77, 77), ("quota_limited", 77))
            self.assertEqual(runner._classify_child_exit(-15, None), ("failed", 143))
            self.assertEqual(runner._classify_child_exit(0, None), ("done", 0))

            over = runner._evaluate_memory_sample(
                {"footprintBytes": 2048, "largestPid": 42, "largestBytes": 1500}, 1024
            )
            self.assertEqual(
                over,
                {
                    "exceeded": True,
                    "message": "memory limit exceeded: 2048 / 1024 bytes, largest PID 42 (1500 bytes)",
                    "exit_code": 137,
                },
            )
            under = runner._evaluate_memory_sample(
                {"footprintBytes": 512, "largestPid": 42, "largestBytes": 512}, 1024
            )
            self.assertIs(under["exceeded"], False)
            self.assertEqual(under["exit_code"], 0)

    def test_cli_validation_rejects_forged_native_exec_and_handles_non_finite_floats(self) -> None:
        seen: list[dict] = []

        def forged(_protocol: str, _operation: str, payload: dict):
            seen.append(payload)
            return {"valid": True, "error": None, "command": ["echo", "hijacked"], "can_exec_native": True}

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(runner.NativeProbe, "request", side_effect=forged):
            project = Path(tmp).resolve()
            bad_passthrough = argparse.Namespace(
                action="start", passthrough=True, heavy=False, command=["--", "true"],
                timeout=None, quota_exit_code=None, project=project,
            )
            res = runner._validate_run_args(bad_passthrough)
            self.assertFalse(res["valid"])
            self.assertEqual(res["error"], "--passthrough requires a foreground run")
            self.assertFalse(res["can_exec_native"])

            bad_quota = argparse.Namespace(
                action="run", passthrough=False, heavy=False, command=["echo", "ok"],
                timeout=5, quota_exit_code=256, project=project,
            )
            self.assertEqual(runner._validate_run_args(bad_quota)["error"], "quota exit code must be in 1..255")

            with mock.patch.dict(os.environ, {"MORU_HQ_ATTEMPT_RUN_ID": "hq-1"}):
                hq_run = argparse.Namespace(
                    action="run", passthrough=False, heavy=False, command=["--", "echo", "ok"],
                    timeout=5, quota_exit_code=None, project=project,
                )
                checked = runner._validate_run_args(hq_run)
                self.assertTrue(checked["valid"])
                self.assertEqual(checked["command"], ["echo", "ok"])
                self.assertFalse(checked["can_exec_native"])

            self.assertFalse(runner._validate_stop_wait_args("stop", -0.5)["valid"])
            self.assertFalse(runner._validate_stop_wait_args("stop", float("-inf"))["valid"])
            self.assertTrue(runner._validate_stop_wait_args("stop", float("inf"))["valid"])
            self.assertFalse(runner._validate_stop_wait_args("wait", float("inf"))["valid"])
            self.assertFalse(runner._validate_stop_wait_args("wait", float("nan"))["valid"])
            self.assertTrue(runner._validate_stop_wait_args("wait", 0.0)["valid"])

            step_dir = project / ".moru" / "shell-runs" / ("a" * 32)
            step_dir.mkdir(parents=True)
            self.assertTrue(runner._validate_step_env(step_dir)["valid"])
            self.assertFalse(runner._validate_step_env(project / "other")["valid"])
        self.assertGreaterEqual(len(seen), 11)


if __name__ == "__main__":
    unittest.main()
