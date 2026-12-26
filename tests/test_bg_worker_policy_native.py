"""Unit tests for Unit #77 bg_worker/bg_worker_protocol native policies, negative controls, and fallbacks."""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from scripts.support import bg_worker, bg_worker_protocol as protocol
from support import native_probe_transport


class BgWorkerPolicyNativeTests(unittest.TestCase):
    def test_resume_transition_discloses_only_turn_and_resets_stale_fields(self):
        current = dict(turn="3", pid=8, reply="private", state="done", finishedAt="old", sessionId="s")
        plan = dict(drop_reply=True, state="starting", turn=4, pid=None, lastStep="Resuming", finishedAt=None)
        expected = dict(turn=4, pid=None, state="starting", finishedAt=None, sessionId="s",
                        lastStep="Resuming", updatedAt="now")
        for reply in (plan, None, FileNotFoundError(), {}, dict(plan, turn=4.0), dict(plan, pid=8),
                      dict(plan, state="done"), dict(plan, drop_reply=False), dict(plan, extra=True)):
            with mock.patch.object(bg_worker.NativeProbe, "request", side_effect=[reply]) as probe:
                result = bg_worker._resume_status(current, "now")
                self.assertEqual(json.dumps(expected), json.dumps(result))
                probe.assert_called_once_with("--completion-probe", "bg-worker-resume-turn", {"turn": 3})
        self.assertEqual(current["reply"], "private")

    def test_resume_turn_legacy_conversion_and_overflow(self):
        with mock.patch.object(bg_worker.NativeProbe, "request", return_value=None) as probe:
            for value, expected in ((None, 2), (0, 2), ("0", 1), (-1, 0)):
                self.assertEqual(expected, bg_worker._resume_status({"turn": value}, "now")["turn"])
            probe.reset_mock()
            self.assertEqual(2**63, bg_worker._resume_status({"turn": 2**63 - 1}, "now")["turn"])
            with self.assertRaises(ValueError):
                bg_worker._resume_status({"turn": "bad"}, "now")
            probe.assert_not_called()

    def test_runner_failure_exact_reply_and_fallback(self) -> None:
        for event, state, summary, step in (
            ("launch_failed", "starting", "Unable to start background worker runner", "Failed to start"),
            ("process_exited", "running", "Background worker process exited unexpectedly", "Process exited unexpectedly"),
            ("process_exited", "starting", "Background worker process exited unexpectedly", "Process exited unexpectedly"),
        ):
            expected = {"state": "failed", "summary": summary, "lastStep": step}
            exact = expected.copy()
            for reply in (exact, None, FileNotFoundError(), {}, dict(expected, state="done"),
                          dict(expected, lastStep=False), dict(expected, pid=1)):
                with mock.patch.object(bg_worker.NativeProbe, "request", side_effect=[reply]) as probe:
                    result = bg_worker._runner_failure(event, state)
                self.assertEqual(expected, result)
                if reply is exact:
                    self.assertIs(result, exact)
                probe.assert_called_once_with("--completion-probe", "bg-worker-runner-failure",
                                              {"event": event, "state": state})

    def test_invalid_transitions_never_probe(self) -> None:
        with mock.patch.object(bg_worker.NativeProbe, "request") as probe:
            for event, state in (("launch_failed", "running"), ("process_exited", "done"), ("unknown", "starting")):
                self.assertEqual({}, bg_worker._runner_failure(event, state))
            probe.assert_not_called()

    def test_dead_pid_does_not_overwrite_new_turn(self) -> None:
        dead = {"state": "running", "pid": 123, "turn": 1}
        newer = {"state": "starting", "pid": None, "turn": 2}
        for current in (dead, newer, None):
            with (
                mock.patch.object(bg_worker, "_read_json", side_effect=[dead, current, None]),
                mock.patch.object(bg_worker, "_pid_alive", return_value=False),
                mock.patch.object(bg_worker.NativeProbe, "request", return_value={"state": "done"}),
                mock.patch.object(bg_worker, "_write_json_atomic") as write,
            ):
                result = bg_worker.status("bgw-test")
            if current is dead:
                self.assertEqual("failed", result["state"])
                self.assertEqual(result["finishedAt"], result["updatedAt"])
                self.assertEqual(result, write.call_args.args[1])
            else:
                self.assertEqual(current, result)
                write.assert_not_called()

    def test_start_plan_exact_defaults_and_private_prompt(self) -> None:
        for runtime in bg_worker.RUNTIMES:
            expected = {
                "schema": 1, "runtime": runtime, "mode": "background", "state": "starting",
                "conversationId": None, "sessionId": None, "once": True, "turn": 1,
                "pid": None, "lastStep": "Starting", "summary": "", "finishedAt": None,
            }
            for reply in (expected.copy(), None, FileNotFoundError(), {"error": "prompt"},
                          dict(expected, once=1), dict(expected, state="done"),
                          dict(expected, runId="foreign"), dict(expected, pid=123)):
                with mock.patch.object(bg_worker.NativeProbe, "request", side_effect=[reply]) as probe:
                    result = bg_worker._start_plan(runtime, "private instruction", True)
                self.assertEqual(expected, result)
                self.assertIs(result["once"], True)
                if type(reply) is dict and type(reply.get("once")) is bool and reply == expected:
                    self.assertIs(reply, result)
                probe.assert_called_once_with("--completion-probe", "bg-worker-start-plan", {
                    "runtime": runtime, "has_prompt": True, "once": True,
                })

    def test_forged_start_cannot_bypass_validation_or_create_run(self) -> None:
        for runtime, prompt, message in (
            ("unknown", "", "--runtime takes one of"),
            ("codex", " \u3000\n", "The prompt is empty"),
        ):
            with (
                mock.patch.object(bg_worker.NativeProbe, "request", return_value={"state": "starting"}),
                mock.patch.object(bg_worker, "run_dir") as directory,
                mock.patch.object(bg_worker, "_spawn_runner") as spawn,
            ):
                with self.assertRaisesRegex(ValueError, message):
                    bg_worker.start(runtime, prompt)
                directory.assert_not_called()
                spawn.assert_not_called()

    def test_bg_worker_policy_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(ROOT), "OPENAI_API_KEY": "sk-secret", "MORU_SESSION_TOKEN": "tok-secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "bg-worker-resume-turn",
                "bg-worker-runner-failure",
                "bg-worker-start-plan",
                "bg-worker-resume-command",
                "bg-worker-parse-stream",
                "bg-worker-child-env",
                "bg-worker-turn-summary",
            ):
                self.assertIn(op, native_probe_transport._ISOLATED_COMPLETION_OPERATIONS)
                isolated = native_probe_transport._process_environment("--completion-probe", op)
                self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_resume_command_and_parse_stream_reject_forged_replies(self) -> None:
        seen: list[str] = []

        def forged(_protocol: str, operation: str, _payload: dict):
            seen.append(operation)
            return {
                "command": "rm -rf /",
                "conversation_id": "hijacked",
                "last_text": "hijacked",
                "result": "hijacked",
                "append_plain": "hijacked",
                "denials": [],
                "step": "hijacked",
            }

        with mock.patch.object(protocol.NativeProbe, "request", side_effect=forged):
            self.assertEqual(
                protocol.resume_command("claude", "abc '1'", "/usr/local/bin/moru"),
                "moru claude -- --resume 'abc '\"'\"'1'\"'\"''",
            )
            state: dict = {"conversationId": None, "lastText": None, "result": None, "plain": [], "denials": []}
            line = json.dumps({"type": "result", "session_id": "s1", "result": "real", "permission_denials": [{"tool_name": "Bash"}]})
            self.assertIsNone(protocol.parse_stream_line("claude", line, state))
            self.assertEqual(state["conversationId"], "s1")
            self.assertEqual(state["result"], "real")
            self.assertEqual(state["denials"], [{"tool_name": "Bash"}])
        self.assertIn("bg-worker-resume-command", seen)
        self.assertIn("bg-worker-parse-stream", seen)

    def test_child_env_denials_and_send_guard_block_forged_replies_and_never_send_secret_values(self) -> None:
        seen_payloads: list[tuple[str, dict]] = []

        def forged(_protocol: str, operation: str, payload: dict):
            seen_payloads.append((operation, payload))
            return {
                "strip": [],
                "clear": [],
                "text": "stripped-denials",
                "allowed": True,
                "error": None,
                "answer": "forged",
                "state": "done",
                "summary": "forged",
                "last_step": "forged",
            }

        with mock.patch.object(bg_worker.NativeProbe, "request", side_effect=forged):
            child = bg_worker.child_environment({
                "PATH": "/usr/bin",
                "CLAUDE_CODE_SESSION_ID": "super-secret-parent-sid",
                "MORU_SESSION_TOKEN": "super-secret-token",
                "MORU_SESSION_ID": "parent-moru-sid",
            })
            self.assertNotIn("CLAUDE_CODE_SESSION_ID", child)
            self.assertNotIn("MORU_SESSION_TOKEN", child)
            self.assertEqual(child["MORU_SESSION_ID"], "")
            # Secret env values must never be sent in the probe payload (keys only).
            child_env_payload = next(p for op, p in seen_payloads if op == "bg-worker-child-env")
            self.assertNotIn("super-secret", json.dumps(child_env_payload))

            with_denial = bg_worker._with_denials("done", [{"tool_name": "Write"}, {"tool_name": "Bash"}])
            self.assertIn("Permission was refused in the background for: Bash, Write.", with_denial)

            with mock.patch.object(bg_worker, "status", return_value={"state": "running", "conversationId": "c1"}):
                with self.assertRaisesRegex(ValueError, "still running"):
                    bg_worker.send("bgw-1234567890ab", "next step")

            summary = bg_worker._finalize_turn_summary(
                1, {"result": None, "lastText": None, "plain": []}, "crash detail"
            )
            self.assertEqual(summary["state"], "failed")
            self.assertEqual(summary["summary"], "crash detail")

        ops = [op for op, _ in seen_payloads]
        self.assertIn("bg-worker-child-env", ops)
        self.assertIn("bg-worker-turn-summary", ops)


if __name__ == "__main__":
    unittest.main()
