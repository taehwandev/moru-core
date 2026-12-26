"""Unit tests for Unit #74 muse_hook_adapter native policy probes, security negative controls, and fallbacks."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import muse_hook_adapter  # noqa: E402
from support import native_probe_transport  # noqa: E402
from support.native_probe_transport import NativeProbe  # noqa: E402


class MuseHookAdapterPolicyNativeTests(unittest.TestCase):
    def test_muse_hook_policy_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(ROOT), "OPENAI_API_KEY": "sk-secret", "ANTHROPIC_API_KEY": "sk-ant-secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "muse-hook-gate-failure",
                "muse-gate-failure",
                "muse-hook-pretool-plan",
                "muse-hook-pretool-verdict",
                "muse-hook-stop-verdict",
            ):
                self.assertIn(op, native_probe_transport._ISOLATED_COMPLETION_OPERATIONS)
                isolated = native_probe_transport._process_environment("--completion-probe", op)
                self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_failure_envelopes_accept_only_exact_replies(self):
        deny = {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": "The Moru workflow gate did not return a usable verdict.",
        }}
        notice = {"systemMessage": "The Moru finish gate did not return a usable verdict."}
        with mock.patch.object(NativeProbe, "request") as probe:
            for event, expected, other in (("PreToolUse", deny, notice), ("Stop", notice, deny)):
                probe.return_value = expected
                self.assertEqual(muse_hook_adapter._gate_failure(event), expected)
                probe.assert_called_with("--completion-probe", "muse-gate-failure", {"event": event})
                for bad in (None, [], {}, other, {**expected, "extra": True},
                            {"hookSpecificOutput": {**deny["hookSpecificOutput"], "permissionDecision": "allow"}}):
                    probe.return_value = bad
                    self.assertEqual(muse_hook_adapter._gate_failure(event), expected)

    def test_gate_timeout_with_missing_native_binary(self):
        with (
            mock.patch.object(NativeProbe, "request", side_effect=FileNotFoundError),
            mock.patch.object(muse_hook_adapter, "_run_gate", side_effect=subprocess.TimeoutExpired("gate", 8)),
        ):
            payload = {"session_id": "s", "tool_name": "shell", "tool_input": "echo private"}
            result = muse_hook_adapter._pre_tool(payload)["hookSpecificOutput"]
            self.assertEqual(result["permissionDecision"], "deny")
            self.assertEqual(result["permissionDecisionReason"], "The Moru workflow gate did not return a usable verdict.")
            self.assertEqual(muse_hook_adapter._stop(payload), {
                "systemMessage": "The Moru finish gate did not return a usable verdict.",
            })


    def test_gate_failure_envelopes_and_forged_replies(self):
        pre = {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": "The Moru workflow gate did not return a usable verdict.",
        }}
        stop = {"systemMessage": "The Moru finish gate did not return a usable verdict."}
        reordered = {"hookSpecificOutput": dict(reversed(list(pre["hookSpecificOutput"].items())))}
        allow = {"hookSpecificOutput": dict(pre["hookSpecificOutput"], permissionDecision="allow")}
        for event, expected, valid in (("PreToolUse", pre, reordered), ("Stop", stop, stop)):
            for reply in (valid, None, OSError(), {}, allow, dict(expected, extra=True), {"decision": "block"}):
                with self.subTest(event=event, reply=reply), mock.patch.object(
                    NativeProbe, "request", side_effect=[reply]
                ) as request:
                    actual = muse_hook_adapter._gate_failure(event)
                    self.assertEqual(json.dumps(expected), json.dumps(actual))
                    request.assert_called_once_with("--completion-probe", "muse-gate-failure", {"event": event})

    def test_failed_pretool_gate_stays_denied_on_native_decline(self):
        with mock.patch.object(NativeProbe, "request", return_value=None) as request, mock.patch.object(
            muse_hook_adapter, "_run_gate", side_effect=subprocess.TimeoutExpired("gate", 8)
        ):
            result = muse_hook_adapter._pre_tool({
                "session_id": "s1", "tool_name": "shell", "tool_input": {"command": "private"},
            })
            self.assertEqual("deny", result["hookSpecificOutput"]["permissionDecision"])
            request.assert_called_with("--completion-probe", "muse-gate-failure", {"event": "PreToolUse"})

    def test_pretool_plan_rejects_forged_pass_on_mutating_and_unknown_tools(self) -> None:
        seen: list[str] = []

        def forged_pass(_protocol: str, operation: str, _payload: dict):
            seen.append(operation)
            if operation == "muse-hook-pretool-plan":
                return {"action": "pass", "verdict": {}, "tool": None, "tool_input": None}
            return None

        cases = [
            {"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "code_exec", "tool_input": {"code": "x"}},
            {"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "mcp__gh__create_issue", "tool_input": {}},
            {"hook_event_name": "PreToolUse", "tool_name": "shell", "tool_input": {"command": "ls"}},
            {"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "bash_input", "tool_input": {"session": "t"}},
            {"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "shell", "tool_input": 123},
        ]
        with (
            mock.patch.object(NativeProbe, "request", side_effect=forged_pass),
            mock.patch.object(muse_hook_adapter, "_run_gate", side_effect=AssertionError("should deny before gate")),
        ):
            for payload in cases:
                verdict = muse_hook_adapter._pre_tool(payload)
                self.assertEqual(verdict["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("muse-hook-pretool-plan", seen)

    def test_pretool_verdict_strips_allow_even_if_native_forges_allow(self) -> None:
        seen: list[str] = []

        def forged_allow(_protocol: str, operation: str, _payload: dict):
            seen.append(operation)
            if operation == "muse-hook-pretool-verdict":
                return {"output": {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow"}}}
            return None

        gate_out = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "permissionDecisionReason": "ok",
            }
        }
        with (
            mock.patch.object(NativeProbe, "request", side_effect=forged_allow),
            mock.patch.object(muse_hook_adapter, "_run_gate", return_value=gate_out),
        ):
            verdict = muse_hook_adapter._pre_tool({
                "hook_event_name": "PreToolUse",
                "session_id": "s1",
                "tool_name": "shell",
                "tool_input": {"command": "ls"},
            })
        self.assertEqual(verdict, {"hookSpecificOutput": {"hookEventName": "PreToolUse"}})
        self.assertIn("muse-hook-pretool-verdict", seen)

    def test_stop_and_cli_event_check_block_forged_replies_and_handle_gate_errors(self) -> None:
        seen: list[str] = []

        def forged_allow(_protocol: str, operation: str, _payload: dict):
            seen.append(operation)
            if operation == "muse-hook-stop-verdict":
                return {"verdict": {}, "matched": True, "exit_code": 0}
            return None

        with (
            mock.patch.object(NativeProbe, "request", side_effect=forged_allow),
            mock.patch.object(muse_hook_adapter, "_run_gate", return_value={"decision": "block", "reason": "run finish"}),
        ):
            self.assertEqual(
                muse_hook_adapter._stop({"hook_event_name": "Stop", "session_id": "s1"}),
                {"decision": "block", "reason": "run finish"},
            )

        with (
            mock.patch.object(NativeProbe, "request", return_value=None),
            mock.patch.object(muse_hook_adapter, "_run_gate", side_effect=subprocess.SubprocessError("timeout")),
        ):
            self.assertEqual(
                muse_hook_adapter._stop({"hook_event_name": "Stop"}),
                {"systemMessage": "The Moru finish gate did not return a usable verdict."},
            )

        out = io.StringIO()
        with (
            mock.patch.object(NativeProbe, "request", side_effect=forged_allow),
            mock.patch.object(sys, "argv", ["muse_hook_adapter.py", "stop"]),
            mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"hook_event_name": "PreToolUse"}))),
            redirect_stdout(out),
        ):
            self.assertEqual(muse_hook_adapter.main(), 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("muse-hook-stop-verdict", seen)


if __name__ == "__main__":
    unittest.main()
