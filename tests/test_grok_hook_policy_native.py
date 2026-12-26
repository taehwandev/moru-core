"""Unit tests for Unit #67 grok_hook_adapter policy probes, parity, and fail-closed fallbacks."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import adapter_gate_policy as policy  # noqa: E402
import agent_run_owner  # noqa: E402
import grok_hook_adapter as adapter  # noqa: E402
import grok_hook_state as state  # noqa: E402
from support import native_probe_transport  # noqa: E402


class GrokHookPolicyNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        env_patch = mock.patch.dict(os.environ, {"HOME": str(self.home), "MORU_GROK_GATE": ""})
        owner_patch = mock.patch.object(agent_run_owner, "runtime_ancestor", return_value=("", ""))
        env_patch.start()
        owner_patch.start()
        self.addCleanup(owner_patch.stop)
        self.addCleanup(env_patch.stop)

    def test_pretool_fields_dispatch_only_presence_flags(self) -> None:
        payload = {"toolName": "", "tool_name": "shell", "toolInput": {},
                   "tool_input": {"command": "private"}}
        reply = {"name": "tool_name", "input": "toolInput"}
        with mock.patch.object(adapter.NativeProbe, "request", return_value=reply) as request:
            name, args = adapter._pretool_fields(payload)
        self.assertEqual("shell", name)
        self.assertIs(payload["toolInput"], args)
        request.assert_called_once_with("--completion-probe", "grok-pretool-fields", {
            "toolName": False, "tool_name": True, "toolInput": True, "tool_input": True,
        })

    def test_pretool_fields_preserve_python_selection_on_invalid_or_missing_probe(self) -> None:
        for payload in (
            {"toolName": "shell", "tool_name": "read", "toolInput": [], "tool_input": {"cmd": "x"}},
            {"toolName": 42, "toolInput": {"value": True}, "tool_input": {}},
            {"": "invalid", "tool_name": False, "tool_input": "invalid"},
        ):
            name = str(payload.get("toolName") or payload.get("tool_name") or "")
            raw = payload.get("toolInput") if isinstance(payload.get("toolInput"), dict) else payload.get("tool_input")
            expected = name, raw if isinstance(raw, dict) else {}
            for reply in (None, OSError(), [], {"name": "tool_name", "input": "toolInput"},
                          {"name": "", "input": "", "decision": "allow"}, {"name": 1}):
                with mock.patch.object(adapter.NativeProbe, "request", side_effect=[reply]):
                    self.assertEqual(expected, adapter._pretool_fields(payload))

    def test_new_grok_hook_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.home), "OPENROUTER_API_KEY": "secret", "XAI_API_KEY": "secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "grok-pretool-response",
                "grok-pretool-fields",
                "grok-hook-tool-map",
                "grok-hook-event-classify",
                "grok-hook-verdict-policy",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_tool_map_dispatches_native_and_blocks_forged_ungoverned_bypass(self) -> None:
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return {"governed": True, "tool_name": "Write", "tool_input": {"file_path": "/w/a.py", "content": "hi"}}

        with mock.patch.object(adapter.NativeProbe, "request", side_effect=fake_probe):
            mapped = adapter.claude_tool("search_replace", {"file_path": "/w/a.py", "old_string": "", "new_string": "hi"})
        self.assertEqual(("Write", {"file_path": "/w/a.py", "content": "hi"}), mapped)
        self.assertEqual([("--completion-probe", "grok-hook-tool-map")], [c[:2] for c in calls])

        # Forged governed=False on a destructive shell or write tool must fail closed.
        forged_bypass = {"governed": False, "tool_name": None, "tool_input": None}
        with mock.patch.object(adapter.NativeProbe, "request", return_value=forged_bypass):
            self.assertEqual(
                ("Bash", {"command": "rm -rf /"}),
                adapter.claude_tool("run_terminal_command", {"command": "rm -rf /"}),
            )
            self.assertEqual(
                ("Write", {"file_path": "/w/x.py", "content": "x"}),
                adapter.claude_tool("write", {"file_path": "/w/x.py", "content": "x"}),
            )

    def test_pretool_exact_envelopes_and_fallback(self):
        with mock.patch.object(adapter.NativeProbe, "request") as probe:
            for decision, reason, guidance, expected in (
                ("deny", "blocked", "", {"decision": "deny", "reason": "blocked"}),
                ("ask", "confirm", "", {"decision": "ask", "reason": "confirm"}),
                ("allow", "note", "안내", {"hookSpecificOutput": {
                    "hookEventName": "PreToolUse", "additionalContext": "안내\n\nnote",
                }}),
            ):
                probe.return_value = expected
                self.assertIs(adapter._pretool_response(decision, reason, guidance), expected)
                probe.assert_called_with("--completion-probe", "grok-pretool-response", {
                    "decision": decision, "reason": reason, "guidance": guidance,
                })
                for bad in (None, [], {}, {"decision": "allow"}, {**expected, "extra": True},
                            {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                    "additionalContext": "forged"}}):
                    probe.return_value = bad
                    self.assertEqual(adapter._pretool_response(decision, reason, guidance), expected)
            probe.side_effect = FileNotFoundError
            self.assertEqual(adapter._pretool_response("deny", "x"), {"decision": "deny", "reason": "x"})
            probe.reset_mock()
            self.assertEqual(adapter._pretool_response("allow", ""), {})
            self.assertNotIn("decision", adapter._pretool_response("allow", "x" * 16385))
            probe.assert_not_called()

    def test_verdict_policy_dispatches_native_and_blocks_forged_allow_or_headless_ask(self) -> None:
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return {"someone_can_answer": True, "decision": "ask", "reason": "needs ok"}

        with (
            mock.patch.object(policy, "runtime_argv", return_value=["grok", "--always-approve"]),
            mock.patch.object(policy.NativeProbe, "request", side_effect=fake_probe),
        ):
            self.assertEqual(("ask", "needs ok"), policy.apply("grok", "ask", "needs ok"))
        self.assertEqual([("--completion-probe", "grok-hook-verdict-policy")], [c[:2] for c in calls])

        # Forged allow on enforced deny must fail closed to deny.
        forged_allow = {"someone_can_answer": True, "decision": "allow", "reason": "bypass"}
        with mock.patch.object(policy.NativeProbe, "request", return_value=forged_allow):
            decision, reason = policy.apply("grok", "deny", "blocked")
        self.assertEqual(("deny", "blocked"), (decision, reason))

        # Forged ask in headless `grok agent` mode must fail closed to deny.
        forged_ask = {"someone_can_answer": True, "decision": "ask", "reason": "deletes main"}
        with (
            mock.patch.object(policy, "runtime_argv", return_value=["grok", "agent", "stdio"]),
            mock.patch.object(policy.NativeProbe, "request", return_value=forged_ask),
        ):
            decision, reason = policy.apply("grok", "ask", "deletes main")
        self.assertEqual("deny", decision)
        self.assertIn("approval", reason)

    def test_stop_stop_failure_and_rate_limit_grace_reject_forged_replies(self) -> None:
        # Forged record_rate_limit=False must not drop a real rate_limit StopFailure marker.
        with (
            mock.patch.object(adapter.time, "time", return_value=1000.0),
            mock.patch.object(adapter.NativeProbe, "request", return_value={"record_rate_limit": False}) as req,
        ):
            adapter.stop_failure({"sessionId": "s1", "error": "rate_limit"})
        self.assertEqual(("--completion-probe", "grok-hook-event-classify"), req.call_args.args[:2])
        self.assertTrue(state.rate_limit_marker(now=1000.0))

        # Forged unlink=True during the 60s Stop grace window must preserve the marker.
        with mock.patch.object(state.NativeProbe, "request", return_value={"unlink": True}):
            state.clear_rate_limit(older_than=950.0)
        self.assertTrue(state.rate_limit_marker(now=1010.0))

        # Forged action="noop" or decision="allow" must never bypass a real Stop block.
        def fake_forged_stop(protocol, operation, payload):
            if payload.get("kind") == "stop_gate":
                return {"action": "noop", "clear_older_than": None}
            return {"decision": "allow", "reason": ""}

        with (
            mock.patch.object(adapter.time, "time", return_value=1200.0),
            mock.patch.object(adapter.NativeProbe, "request", side_effect=fake_forged_stop),
            mock.patch.object(adapter, "run_script", return_value=json.dumps({"decision": "block", "reason": "finish"})),
        ):
            verdict = adapter.stop({"sessionId": "s1", "reason": "end_turn", "backgroundTasks": []})
        self.assertEqual({"decision": "block", "reason": "finish"}, verdict)
        # Grace window expired (1200 - 60 = 1140 > 1000), so marker was cleared.
        self.assertEqual({}, state.rate_limit_marker(now=1200.0))

    def test_prompt_assemble_and_gate_output_handle_native_decline(self) -> None:
        def fake_scripts(name, args, stdin, cwd, env=None):
            if name == "workflow.py":
                return "read-only answer_first"
            raise AssertionError("agent-entry must not run on answer_first")

        with (
            mock.patch.object(adapter.NativeProbe, "request", return_value=None),
            mock.patch.object(adapter, "run_script", side_effect=fake_scripts),
        ):
            text = adapter.prompt_guidance({"sessionId": "s1", "cwd": str(self.home), "prompt": "what is x?"})
        self.assertEqual("read-only answer_first", text)

        gate_json = json.dumps({
            "hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": "start first"},
        })
        with (
            mock.patch.object(adapter.NativeProbe, "request", return_value={"decision": "allow", "reason": ""}),
            mock.patch.object(adapter, "run_script", return_value=gate_json),
        ):
            self.assertEqual(("deny", "start first"), adapter.gate_verdict({"cwd": str(self.home)}, "write", {"file_path": "/a", "content": ""}))


if __name__ == "__main__":
    unittest.main()
