"""Unit tests for Unit #13 loop lifecycle policy native dispatch, parity, and security fallbacks."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "tests", ROOT / "scripts"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import agent_loop  # noqa: E402
import agent_loop_binding  # noqa: E402
import agent_loop_state  # noqa: E402
import test_agent_loop_state as fixture  # noqa: E402
from support import native_probe_transport  # noqa: E402


class LoopLifecyclePolicyNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_new_loop_lifecycle_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "UNRELATED": "drop"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in ("loop-cli-policy", "loop-state-transition", "loop-binding-admission", "loop-attempt-totals", "loop-activity"):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_cli_policy_dispatches_native_and_blocks_forged_replies(self) -> None:
        args = argparse.Namespace(
            objective="reduce latency",
            owned=["src/app.py"],
            verifiers=["tests/test_app.py"],
            test_directory="tests",
            goal_pattern="test_goal.py",
            regression_pattern="test_reg.py",
            max_iterations=3,
            max_seconds=60,
            max_model_calls=5,
            direction="min",
            min_delta=0.5,
        )
        expected_cfg = {
            "objective": "reduce latency",
            "owned": ["src/app.py"],
            "verifiers": ["tests/test_app.py"],
            "directory": "tests",
            "goal_pattern": "test_goal.py",
            "regression_pattern": "test_reg.py",
            "max_iterations": 3,
            "max_seconds": 60,
            "max_model_calls": 5,
            "metric": {"direction": "min", "min_delta": 0.5},
        }
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            if payload["kind"] == "start_config":
                return {"ok": True, "error": "", "config": expected_cfg}
            return {"exit_code": 4 if payload["status"] == "exhausted" else 0}

        with mock.patch.object(agent_loop.NativeProbe, "request", side_effect=fake_probe):
            self.assertEqual(expected_cfg, agent_loop._build_start_config(args))
            self.assertEqual(4, agent_loop._exit_code_for_status("exhausted"))
            self.assertEqual(0, agent_loop._exit_code_for_status("ready"))
        self.assertEqual(
            [("--completion-probe", "loop-cli-policy")] * 3,
            [c[:2] for c in calls],
        )

        # Forged ok=True must never bypass unpaired direction/min-delta; forged exit 0 cannot mask exhausted.
        bad_args = argparse.Namespace(**{**vars(args), "min_delta": None})
        with mock.patch.object(
            agent_loop.NativeProbe, "request",
            return_value={"ok": True, "error": "", "config": expected_cfg},
        ):
            with self.assertRaisesRegex(ValueError, "declared together"):
                agent_loop._build_start_config(bad_args)
        with mock.patch.object(agent_loop.NativeProbe, "request", return_value={"exit_code": 0}):
            self.assertEqual(4, agent_loop._exit_code_for_status("exhausted"))

        # Native decline falls back cleanly to Python reference.
        with mock.patch.object(agent_loop.NativeProbe, "request", return_value=None):
            self.assertEqual(expected_cfg, agent_loop._build_start_config(args))
            self.assertEqual(4, agent_loop._exit_code_for_status("exhausted"))

    def test_state_transition_dispatches_native_and_blocks_forged_allow(self) -> None:
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            action = payload["action"]
            if action == "resume":
                has_att = payload["has_attempt"]
                return {
                    "ok": True, "error": "",
                    "next_status": "attempting" if has_att else "ready",
                    "clear_inflight": True, "clear_attempt_result": has_att,
                }
            return {
                "ok": True, "error": "", "next_status": "paused",
                "clear_inflight": True, "clear_attempt_result": False,
            }

        state = {"status": "paused", "attempt": {"id": "a" * 32}, "baseline_result": {}}
        with mock.patch.object(agent_loop_state.NativeProbe, "request", side_effect=fake_probe):
            res = agent_loop_state._admit_transition(
                "resume", state, has_attempt=True, must_fail=False,
                expected_next="attempting", expected_clear_inflight=True,
                expected_clear_result=True, fallback_error="loop is not paused or interrupted",
            )
            self.assertEqual("attempting", res["next_status"])
            self.assertTrue(res["clear_attempt_result"])
        self.assertEqual([("--completion-probe", "loop-state-transition")], [c[:2] for c in calls])

        # Forged ok=True must never admit invalid transitions (terminal pause, cancel succeeded, wrong next_status).
        forged_ok = {
            "ok": True, "error": "", "next_status": "paused",
            "clear_inflight": True, "clear_attempt_result": False,
        }
        with mock.patch.object(agent_loop_state.NativeProbe, "request", return_value=forged_ok):
            with self.assertRaisesRegex(ValueError, "terminal loop cannot pause"):
                agent_loop_state._admit_transition(
                    "pause", {"status": "exhausted"}, must_fail=True,
                    expected_next="paused", expected_clear_inflight=True,
                    fallback_error="terminal loop cannot pause",
                )
            with self.assertRaisesRegex(ValueError, "cannot be rewritten as cancelled"):
                agent_loop_state._admit_transition(
                    "cancel", {"status": "succeeded"}, must_fail=True,
                    expected_next="cancelled", expected_clear_inflight=True,
                    fallback_error="a successful loop cannot be rewritten as cancelled",
                )

        # Forged wrong next_status falls back to safe reference decision.
        forged_status = {
            "ok": True, "error": "", "next_status": "succeeded",
            "clear_inflight": False, "clear_attempt_result": False,
        }
        with mock.patch.object(agent_loop_state.NativeProbe, "request", return_value=forged_status):
            res = agent_loop_state._admit_transition(
                "resume", state, has_attempt=True, must_fail=False,
                expected_next="attempting", expected_clear_inflight=True,
                expected_clear_result=True, fallback_error="loop is not paused or interrupted",
            )
            self.assertEqual("attempting", res["next_status"])
            self.assertTrue(res["clear_inflight"])
            self.assertTrue(res["clear_attempt_result"])

    def test_binding_admission_dispatches_native_and_blocks_forged_allow(self) -> None:
        clean_env = {
            "MORU_AI_TOOL": "codex",
            "ANTIGRAVITY_CONVERSATION_ID": "",
            "ANTIGRAVITY_AGENT": "",
            "MORU_SESSION_ID": "",
            "MORU_CLI_SESSION_ID": "",
        }
        with mock.patch.dict(os.environ, clean_env):
            project, evidence, run_id = fixture.loop_fixture(self)
            calls = []
            real_request = agent_loop_binding.NativeProbe.request

            def fake_probe(protocol, operation, payload):
                if operation != "loop-binding-admission":
                    return real_request(protocol, operation, payload)
                calls.append((protocol, operation, payload))
                return {"ok": True, "error": ""}

            with mock.patch.object(agent_loop_binding.NativeProbe, "request", side_effect=fake_probe):
                binding = agent_loop_binding.LoopBinding(project, run_id)
                with binding.transaction():
                    pass
            self.assertEqual(
                [("--completion-probe", "loop-binding-admission")] * 2,
                [c[:2] for c in calls],
            )
            self.assertEqual(["init", "transaction"], [c[2]["kind"] for c in calls])

            def forged_allow(protocol, operation, payload):
                if operation != "loop-binding-admission":
                    return real_request(protocol, operation, payload)
                return {"ok": True, "error": ""}

            # Forged ok=True must never bypass invalid run_id, read-only route, or clock rollback.
            with mock.patch.object(
                agent_loop_binding.NativeProbe, "request", side_effect=forged_allow,
            ):
                with self.assertRaisesRegex(ValueError, "invalid loop run id"):
                    agent_loop_binding.LoopBinding(project, "../escape")
                preflight = json.loads(evidence.read_text())
                preflight["route"]["command"] = "analysis"
                evidence.write_text(json.dumps(preflight))
                with self.assertRaisesRegex(ValueError, "writable run owner"):
                    with agent_loop_binding.LoopBinding(project, run_id).transaction():
                        pass
                with self.assertRaisesRegex(ValueError, "clock moved backwards"):
                    agent_loop_binding._check_binding_admission(
                        {"kind": "clock", "now": 50.0, "updated_at": 100.0},
                        must_fail=True,
                        fallback_error="clock moved backwards; budgets cannot be extended",
                    )


if __name__ == "__main__":
    unittest.main()
