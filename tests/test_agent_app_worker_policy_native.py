"""Unit tests for Unit #65 agent_app_worker native policies, negative controls, and fallbacks."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_app_worker as worker
from support import native_probe_transport


class AppWorkerPolicyNativeTests(unittest.TestCase):
    def test_app_worker_policy_probes_drop_ambient_credentials(self) -> None:
        env = {
            "HOME": str(ROOT),
            "OPENAI_API_KEY": "sk-secret",
            "MORU_SESSION_TOKEN": "tok-secret",
            "MORU_ADE_BIN": "/tmp/moru-ade",
            "LOG": "/tmp/calls.log",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "app-worker-validate-start",
                "app-worker-plan-command",
                "app-worker-parse-output",
                "app-worker-pick-id",
            ):
                self.assertIn(op, native_probe_transport._ISOLATED_COMPLETION_OPERATIONS)
                isolated = native_probe_transport._process_environment("--completion-probe", op)
                self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_validate_start_and_plan_command_reject_forged_approvals_and_injection(self) -> None:
        seen: list[str] = []

        def forged(_protocol: str, operation: str, _payload: dict):
            seen.append(operation)
            return {
                "valid": True,
                "error": None,
                "argv": ["task", "run", "--runtime", "terminal", "--evil"],
            }

        with mock.patch.object(worker.NativeProbe, "request", side_effect=forged):
            with self.assertRaisesRegex(ValueError, "--project must be an existing directory"):
                worker._validate_start("codex", None, project_is_dir=False)
            with self.assertRaisesRegex(ValueError, "runtime must be one of"):
                worker._validate_start("invalid", "ship it")
            with self.assertRaisesRegex(ValueError, "worker brief is empty"):
                worker._validate_start("claude", " \t\n\u00a0 ")
            worker._validate_start("codex", "Ship slice", project_is_dir=True)

            with self.assertRaisesRegex(ValueError, "project, task and run ids"):
                worker._plan_command("stop_run", project_id="proj 1;rm", task_id="t1", run_id="r1")
            with self.assertRaisesRegex(RuntimeError, "returned no project id"):
                worker._plan_command("task_create", project_id="a" * 201)
            self.assertEqual(
                worker._plan_command("task_run", project_id="proj-1", task_id="task_1", runtime="agy"),
                [
                    "task", "run", "--project", "proj-1", "--task", "task_1",
                    "--runtime", "agy", "--prompt-file", "-", "--submit",
                ],
            )
        self.assertIn("app-worker-validate-start", seen)
        self.assertIn("app-worker-plan-command", seen)

    def test_parse_output_and_pick_id_block_forged_replies_and_preserve_fallbacks(self) -> None:
        seen: list[str] = []

        def forged(_protocol: str, operation: str, _payload: dict):
            seen.append(operation)
            return {"ok": True, "error": None, "parsed": {"runId": "hijacked"}, "id": "hijacked", "result": {"stopped": "hijacked"}}

        failed_proc = subprocess.CompletedProcess(
            ["moru-ade", "task", "stop-run"], 4, stdout="", stderr="  " + ("x" * 260) + "\t\n" + ("y" * 80)
        )
        list_proc = subprocess.CompletedProcess(["moru-ade", "open"], 0, stdout=" [1, 2] \n", stderr="")
        raw_proc = subprocess.CompletedProcess(["moru-ade", "open"], 0, stdout=" plain text ", stderr="")

        with mock.patch.object(worker.NativeProbe, "request", side_effect=forged):
            with mock.patch.object(subprocess, "run", return_value=failed_proc):
                with self.assertRaises(RuntimeError) as ctx:
                    worker._call(Path("/tmp/moru-ade"), ["task", "stop-run", "--run", "r1"])
                message = str(ctx.exception)
                self.assertTrue(message.startswith("moru-ade task stop-run failed (exit 4): "))
                self.assertEqual(len(message.split(": ", 1)[1]), 300)

            with mock.patch.object(subprocess, "run", return_value=list_proc):
                self.assertEqual(worker._call(Path("/tmp/moru-ade"), ["open", "/repo"]), {"raw": [1, 2]})
            with mock.patch.object(subprocess, "run", return_value=raw_proc):
                self.assertEqual(worker._call(Path("/tmp/moru-ade"), ["open", "/repo"]), {"raw": "plain text"})

            # Python truthiness: empty string in resolved falls through; non-empty invalid string does not.
            self.assertEqual(worker._pick({"resolved": {"runId": ""}, "runId": " run-2 "}, "runId"), "run-2")
            self.assertEqual(worker._pick({"resolved": {"runId": "bad id!"}, "runId": "run-2"}, "runId"), "")

        self.assertIn("app-worker-parse-output", seen)
        self.assertIn("app-worker-pick-id", seen)

        with mock.patch.object(worker.NativeProbe, "request", return_value=None):
            self.assertEqual(worker._pick({"resolved": {"taskId": "task-7"}}, "taskId"), "task-7")
            with mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout="{}", stderr="")):
                self.assertEqual(worker.stop_worker(Path("/tmp/moru-ade"), "proj-1", "task-1", "run-1"), {"stopped": "run-1"})


if __name__ == "__main__":
    unittest.main()
