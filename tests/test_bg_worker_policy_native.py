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
    def test_bg_worker_policy_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(ROOT), "OPENAI_API_KEY": "sk-secret", "MORU_SESSION_TOKEN": "tok-secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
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
