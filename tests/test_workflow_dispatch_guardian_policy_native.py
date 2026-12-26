#!/usr/bin/env python3
"""Focused tests for DispatchGuardianPolicy native dispatch, parity, negative controls, and fallback."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import workflow_dispatch_process as proc
from support import native_probe_transport
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS

ORACLE_BASELINE = "7b6b230ed8ea49594d3117a1e12e7c63efa243b6"


class DispatchGuardianPolicyNativeTests(unittest.TestCase):
    def test_launch_plan_isolated_and_exact_before_artifact_selection(self):
        operation = "dispatch-guardian-launch-plan"
        with patch.dict(os.environ, {"HOME": str(ROOT), "OPENAI_API_KEY": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(native_probe_transport._process_environment(
                "--completion-probe", operation)))
        guardian = ROOT / "scripts/workflow_dispatch_guardian.py"
        frame = b"private worker command and environment\n"
        expected = {"valid": True, "error": "", "legacy": [sys.executable, str(guardian)],
                    "native": [str(guardian), "--dispatch-guardian"]}
        with patch.object(NativeProbe, "available", return_value=False):
            self.assertEqual(expected, proc._guardian_launch_plan(guardian, frame))
        for reply in (expected, None, FileNotFoundError(), dict(expected, valid=1),
                      dict(expected, legacy=["other"]), dict(expected, native=["--dispatch-exec-gate"]),
                      dict(expected, extra=True)):
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", side_effect=[reply]) as probe,
            ):
                plan = proc._guardian_launch_plan(guardian, frame)
            probe.assert_called_once_with("--completion-probe", operation, {
                "python": sys.executable, "guardian": str(guardian),
                "payload_bytes": len(frame), "ends_with_newline": True,
            })
            self.assertEqual(expected, plan)
            self.assertIs(plan["valid"], True)
            if reply is expected:
                self.assertIs(expected, plan)

    def test_launch_frame_limit_and_forged_approval(self):
        guardian = Path("/guardian.py")
        frame = b"x" * (proc._PAYLOAD_LIMIT - 1) + b"\n"
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"valid": True, "error": ""}),
        ):
            self.assertTrue(proc._guardian_launch_plan(guardian, frame)["valid"])
            for payload, error in ((b"", "truncated_payload"), (b"x", "truncated_payload"),
                                   (b"x" + frame, "worker_launch_payload_too_large")):
                self.assertEqual({"valid": False, "error": error},
                                 proc._guardian_launch_plan(guardian, payload))

    def test_operations_are_registered_and_immutable_oracles_unchanged(self) -> None:
        for op in (
            "dispatch-guardian-launch-plan",
            "dispatch-guardian-profile-validate",
            "dispatch-guardian-ownership-check",
            "dispatch-guardian-outcome-classify",
            "dispatch-guardian-replay-check",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)
        for name in ("workflow_dispatch_guardian.py", "workflow_dispatch_execution.py"):
            expected = subprocess.run(
                ["git", "show", f"{ORACLE_BASELINE}:scripts/{name}"],
                cwd=ROOT, check=True, capture_output=True, timeout=5,
            ).stdout
            self.assertEqual(expected, (ROOT / "scripts" / name).read_bytes(), f"{name} must stay immutable")

    def test_profile_validate_dispatches_native_and_rejects_forged_eligibility(self) -> None:
        guardian = ROOT / "scripts/workflow_dispatch_guardian.py"
        state = {"run_id": "r1", "task_id": "t1", "attempt": 1, "execution_id": "e" * 32, "state": "admitted"}
        env = {**dict(os.environ), "MORU_LAUNCHER_BACKEND": "python"}
        # Forged {"eligible": True} under backend=python or bool attempt fails closed.
        for bad_env, bad_state, expected_reason in (
            (env, state, "backend_python"),
            (dict(os.environ), {**state, "attempt": True}, "invalid_state_profile"),
            (dict(os.environ), {**state, "state": "running"}, "invalid_state_profile"),
        ):
            for forged in (None, {"eligible": True, "reason": None}, {"eligible": 0, "reason": expected_reason}):
                with (
                    patch.object(NativeProbe, "available", return_value=True),
                    patch.object(NativeProbe, "request", return_value=forged) as probe,
                ):
                    res = proc.validate_guardian_profile(guardian, ["/bin/sh"], bad_env, bad_state)
                    self.assertEqual({"eligible": False, "reason": expected_reason}, res)
                    self.assertEqual("dispatch-guardian-profile-validate", probe.call_args.args[1])

    def test_ownership_and_outcome_dispatch_native_and_reject_forged_replies(self) -> None:
        tasks = [{"task_id": "t1", "state": "running", "attempt": 2}]
        reply = {"owned": True}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=reply) as probe,
        ):
            self.assertIs(reply, proc.evaluate_guardian_ownership(tasks, {"task_id": "t1", "attempt": 2}))
            probe.assert_called_once_with("--completion-probe", "dispatch-guardian-ownership-check", {
                "task_id": "t1", "attempt": 2, "tasks": tasks,
            })

        # Forged {"owned": True} on cancelled task fails closed.
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"owned": True}),
        ):
            res = proc.evaluate_guardian_ownership(
                [{"task_id": "t1", "state": "cancelled", "attempt": 2}],
                {"task_id": "t1", "attempt": 2},
            )
            self.assertEqual({"owned": False}, res)

        # Forged payload_check {"valid": True} on oversized payload fails closed.
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"valid": True, "error": ""}) as probe,
        ):
            chk = proc.classify_guardian_outcome(
                "payload_check",
                {"payload_bytes": proc._PAYLOAD_LIMIT + 1, "payload_limit": proc._PAYLOAD_LIMIT, "ends_with_newline": True},
                {"valid": False, "error": "worker_launch_payload_too_large"},
            )
            self.assertFalse(chk["valid"])
            self.assertEqual("dispatch-guardian-outcome-classify", probe.call_args.args[1])

    def test_replay_check_dispatches_native_and_blocks_pid_injection_and_zero_exit(self) -> None:
        identity = {"run_id": "r1", "task_id": "t1", "attempt": 2}
        good_prior = {
            "run_id": "r1", "task_id": "t1", "attempt": 1,
            "execution_id": "e1", "state": "finished", "returncode": 1,
        }
        allow_reply = {"allowed": True, "error": ""}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=allow_reply) as probe,
        ):
            self.assertIs(allow_reply, proc.validate_prior_receipt_replay(good_prior, identity))
            self.assertEqual("dispatch-guardian-replay-check", probe.call_args.args[1])

        # Negative controls: foreign pid field, zero exit, running state, bool attempt, or native decline.
        for bad_prior in (
            {**good_prior, "pid": 99999},
            {**good_prior, "returncode": 0},
            {**good_prior, "state": "running"},
            {**good_prior, "attempt": True},
        ):
            for forged in (None, allow_reply, {"allowed": 0, "error": "worker_execution_needs_inspection"}):
                with (
                    patch.object(NativeProbe, "available", return_value=True),
                    patch.object(NativeProbe, "request", return_value=forged),
                ):
                    res = proc.validate_prior_receipt_replay(bad_prior, identity)
                    self.assertEqual({"allowed": False, "error": "worker_execution_needs_inspection"}, res)


if __name__ == "__main__":
    unittest.main()
