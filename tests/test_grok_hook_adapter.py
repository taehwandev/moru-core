"""Grok hook adapter: payload translation, guidance queueing, stop filtering and identity."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import adapter_gate_policy as policy  # noqa: E402
import agent_run_owner  # noqa: E402
import agent_runtime_identity  # noqa: E402
import grok_hook_adapter as adapter  # noqa: E402

REAL_ANCESTOR = agent_run_owner.runtime_ancestor
SID = "01a22f41-b906-7261-9e15-1239e55c311e"


def pre_tool_payload(name: str, tool_input: dict) -> dict:
    """Shape captured from a real Grok 1.0.96 PreToolUse hook (paths neutralised)."""

    return {
        "hookEventName": "pre_tool_use", "hook_event_name": "PreToolUse", "sessionId": SID, "session_id": SID,
        "cwd": "/w", "workspaceRoot": "/w", "permissionMode": "default", "permission_mode": "default",
        "timestamp": "2026-12-01T01:39:32Z", "toolName": name, "tool_name": name, "toolInput": tool_input,
        "tool_input": tool_input, "toolInputTruncated": False, "toolUseId": "call-1", "tool_use_id": "call-1",
        "transcriptPath": f"/h/.grok/sessions/%2Fw/{SID}/updates.jsonl",
        "transcript_path": f"/h/.grok/sessions/%2Fw/{SID}/updates.jsonl",
    }


def stop_payload(reason: str = "end_turn", **extra) -> dict:
    return {"hookEventName": "stop", "hook_event_name": "Stop", "sessionId": SID, "session_id": SID, "cwd": "/w",
            "workspaceRoot": "/w", "reason": reason, "stopHookActive": False, "stop_hook_active": False,
            "lastAssistantMessage": "done", "backgroundTasks": [], "sessionCrons": [], **extra}


def gate_output(decision: str, reason: str) -> str:
    return json.dumps({"hookSpecificOutput": {"permissionDecision": decision, "permissionDecisionReason": reason}})


class HomeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.patches = [patch.dict(os.environ, {"HOME": str(self.home), "MORU_GROK_GATE": ""}),
                        patch.object(agent_run_owner, "runtime_ancestor", return_value=("", ""))]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()


class ToolTranslationTests(HomeCase):
    def test_grok_refuses_a_raw_agy_child_even_with_the_advisory_gate(self):
        with patch.dict(os.environ, {"MORU_HARNESS_MODE": "injected", "MORU_GROK_GATE": ""}):
            with patch.object(adapter, "run_script", side_effect=AssertionError("must stop before shared dispatch")):
                verdict = adapter.pre_tool(pre_tool_payload("run_terminal_command", {"command": "agy -p review"}))
        self.assertEqual("deny", verdict["decision"])
        self.assertIn("Moru launcher", verdict["reason"])

    def test_grok_tools_map_to_claude_shapes(self):
        self.assertEqual(("Bash", {"command": "cat hello.txt"}),
                         adapter.claude_tool("run_terminal_command", {"command": "cat hello.txt", "description": "x"}))
        self.assertEqual(("Write", {"file_path": "/w/hello.txt", "content": "hi\n"}),
                         adapter.claude_tool("write", {"file_path": "/w/hello.txt", "content": "hi\n"}))
        self.assertEqual(("Edit", {"file_path": "/w/a.py", "old_string": "a", "new_string": "b", "replace_all": True}),
                         adapter.claude_tool("search_replace", {"file_path": "/w/a.py", "old_string": "a",
                                                                "new_string": "b", "replace_all": True}))
        self.assertEqual(("Write", {"file_path": "/w/n.py", "content": "x"}),
                         adapter.claude_tool("search_replace", {"file_path": "/w/n.py", "old_string": "",
                                                                "new_string": "x"}))
        for name, tool_input in (("read_file", {"target_file": "/w/a"}), ("list_dir", {"target_directory": "/w"}),
                                 ("grep", {"pattern": "x", "path": "/w"}), ("spawn_subagent", {"prompt": "p"})):
            self.assertIsNone(adapter.claude_tool(name, tool_input), name)

    def test_ungoverned_tools_skip_the_gate(self):
        with patch.object(adapter, "run_script", side_effect=AssertionError("gate must not run")):
            self.assertEqual({},
                             adapter.pre_tool(pre_tool_payload("read_file", {"target_file": "/w/a", "limit": 150})))

    def test_shell_and_write_reach_the_gate_in_claude_shape_with_grok_runtime(self):
        seen = []

        def fake(name, args, stdin, cwd, env=None):
            seen.append((name, stdin, env))
            return ""

        with patch.object(adapter, "run_script", fake):
            adapter.pre_tool(pre_tool_payload("run_terminal_command", {"command": "ls", "description": "list"}))
            adapter.pre_tool(pre_tool_payload("write", {"file_path": "/w/hello.txt", "content": "hi\n"}))
        self.assertEqual("claude_pretool_gate.py", seen[0][0])
        self.assertEqual(("Bash", {"command": "ls"}), (seen[0][1]["tool_name"], seen[0][1]["tool_input"]))
        self.assertEqual("Write", seen[1][1]["tool_name"])
        self.assertEqual(SID, seen[0][1]["session_id"])
        self.assertEqual("/w", seen[0][1]["cwd"])
        self.assertEqual({"MORU_PRETOOL_RUNTIME": "grok"}, seen[0][2])

    def test_a_gate_deny_is_enforced_by_default_and_advisory_only_on_opt_out(self):
        payload = pre_tool_payload("write", {"file_path": "/w/a.txt", "content": ""})
        with patch.object(adapter, "run_script", return_value=gate_output("deny", "start first")):
            for value in ("", "strict"):
                with patch.dict(os.environ, {"MORU_GROK_GATE": value}):
                    self.assertEqual({"decision": "deny", "reason": "start first"}, adapter.pre_tool(payload))
            with patch.dict(os.environ, {"MORU_GROK_GATE": "advisory"}):
                verdict = adapter.pre_tool(payload)
        self.assertNotIn("decision", verdict, "an advisory note must not approve past Grok's prompt")
        self.assertIn("not enforced): start first", verdict["hookSpecificOutput"]["additionalContext"])
        self.assertEqual("PreToolUse", verdict["hookSpecificOutput"]["hookEventName"])

    def test_an_ask_is_denied_headless_and_asked_when_someone_can_answer(self):
        payload = pre_tool_payload("run_terminal_command", {"command": "git push origin :main"})
        with patch.object(adapter, "run_script", return_value=gate_output("ask", "deletes main")):
            for argv in (["grok", "-p", "x", "--always-approve"], ["grok", "--prompt-file=p"],
                         ["grok", "agent", "stdio"], []):
                with self.subTest(argv=argv), patch.object(policy, "runtime_argv", return_value=argv):
                    verdict = adapter.pre_tool(payload)
                    self.assertEqual("deny", verdict["decision"])
                    self.assertIn("deletes main", verdict["reason"])
                    self.assertIn("approval", verdict["reason"])
            with patch.object(policy, "runtime_argv", return_value=["grok", "--always-approve"]):
                self.assertEqual({"decision": "ask", "reason": "deletes main"}, adapter.pre_tool(payload))

    def test_a_gate_that_cannot_run_allows(self):
        payload = pre_tool_payload("write", {"file_path": "/w/a.txt", "content": ""})
        with patch.object(adapter, "run_script", side_effect=TimeoutError("gate hung")):
            verdict = adapter.pre_tool(payload)
        self.assertNotIn("decision", verdict)
        self.assertIn("could not run", verdict["hookSpecificOutput"]["additionalContext"])
        for broken in ("", "Traceback (most recent call last):"):
            with patch.object(adapter, "run_script", return_value=broken):
                self.assertEqual({}, adapter.pre_tool(payload))


class GuidanceQueueTests(HomeCase):
    def test_prompt_guidance_rides_the_first_tool_call_once(self):
        def fake(name, args, stdin, cwd, env=None):
            if name == "workflow.py":
                self.assertEqual("Create hello.txt", stdin["prompt"])
                return "Advisory route: small-change"
            if name == "agent-entry.py":
                self.assertEqual(["--runtime", "grok"], args[:2])
                return ""
            return ""

        prompt = {"hookEventName": "user_prompt_submit", "hook_event_name": "UserPromptSubmit", "sessionId": SID,
                  "session_id": SID, "cwd": "/w", "workspaceRoot": "/w", "prompt": "Create hello.txt"}
        with patch.object(adapter, "run_script", fake):
            self.assertEqual({}, adapter.user_prompt_submit(prompt))
            first = adapter.pre_tool(pre_tool_payload("read_file", {"target_file": "/w/a"}))
            second = adapter.pre_tool(pre_tool_payload("read_file", {"target_file": "/w/a"}))
            self.assertEqual({}, adapter.user_prompt_submit(prompt))
            third = adapter.pre_tool(pre_tool_payload("read_file", {"target_file": "/w/a"}))
        self.assertIn("Advisory route: small-change", first["hookSpecificOutput"]["additionalContext"])
        self.assertEqual({}, second)
        self.assertEqual({}, third, "unchanged guidance is not re-sent")

    def test_a_deny_keeps_the_guidance_queued(self):
        adapter.queue_guidance(SID, "route text")
        with patch.object(adapter, "run_script", return_value=gate_output("deny", "no")):
            adapter.pre_tool(pre_tool_payload("write", {"file_path": "/w/a", "content": ""}))
        self.assertEqual("route text", adapter.take_guidance(SID))


class StopTests(HomeCase):
    def test_auto_launcher_routes_only_exact_grok_stop_and_pre_tool_to_native(self):
        from support.native_launcher_install import native_launcher_header

        with tempfile.TemporaryDirectory() as tmp:
            entry = Path(tmp) / "moru-hook"
            entry.write_text(native_launcher_header())
            entry.chmod(0o755)
            for name in ("moru-hook-native", "python3"):
                stub = entry.with_name(name)
                stub.write_text(f'#!/bin/sh\necho "{name} $2 $3"\n')
                stub.chmod(0o755)
            for args, backend in ((["stop"], "moru-hook-native"), (["stop-failure"], "python3"),
                                  (["pre-tool"], "moru-hook-native"), (["pre-tool", "extra"], "python3"),
                                  (["user-prompt-submit"], "python3"),
                                  (["stop", "extra"], "python3"), ([], "python3")):
                with self.subTest(args=args):
                    done = subprocess.run([str(entry), "grok-hook", *args], env={"PATH": tmp},
                                          text=True, capture_output=True, check=True, timeout=5)
                    self.assertEqual(f"{backend} grok-hook {args[0] if args else ''}\n", done.stdout)

    def test_block_becomes_grok_block_on_a_genuine_turn_end(self):
        captured = []

        def fake(name, args, stdin, cwd, env=None):
            captured.append((name, stdin, env))
            return json.dumps({"decision": "block", "reason": "finish first"})

        with patch.object(adapter, "run_script", fake):
            self.assertEqual({"decision": "block", "reason": "finish first"}, adapter.stop(stop_payload()))
        name, stdin, env = captured[0]
        self.assertEqual(("claude_stop_gate.py", "Stop", False), (name, stdin["hook_event_name"],
                                                                   stdin["stop_hook_active"]))
        self.assertEqual({"MORU_STOP_RUNTIME": "grok"}, env)

    def test_session_end_subagent_and_background_stops_are_not_gated(self):
        with patch.object(adapter, "run_script", side_effect=AssertionError("must not gate")), \
                patch.object(adapter, "clear_rate_limit") as clear:
            self.assertEqual({}, adapter.stop(stop_payload("shutdown")))
            self.assertEqual({}, adapter.stop(stop_payload("channel_closed")))
            self.assertEqual({}, adapter.stop(stop_payload(subagentType="explore")))
            clear.assert_not_called()
            self.assertEqual({}, adapter.stop(stop_payload(backgroundTasks=[{"id": "t", "type": "shell"}])))
            clear.assert_called_once()

    def test_main_fails_open_per_event(self):
        for event, expected in (("pre-tool", {}), ("stop", {}), ("user-prompt-submit", {})):
            out = io.StringIO()
            with patch.object(sys, "stdin", io.StringIO("{broken")), patch.object(sys, "stdout", out):
                self.assertEqual(0, adapter.main(["grok_hook_adapter.py", event]))
            self.assertEqual(expected, json.loads(out.getvalue()))


class RateLimitMarkerTests(HomeCase):
    def test_rate_limit_failure_records_marker_and_other_failures_do_not(self):
        import grok_hook_state as state

        self.assertEqual({}, adapter.stop_failure({"sessionId": "s1", "error": "server_error"}))
        self.assertEqual({}, state.rate_limit_marker(now=1e10))
        adapter.stop_failure({"sessionId": "s1", "error": "rate_limit", "subagentType": "explore"})
        self.assertEqual({}, state.rate_limit_marker(now=1e10))
        with patch.object(adapter.time, "time", return_value=1000.0):
            adapter.stop_failure({"sessionId": "s1", "error": "rate_limit"})
        self.assertEqual({"at": 1000.0, "error": "rate_limit", "sessionId": "s1"},
                         state.rate_limit_marker(now=1000.0))
        self.assertEqual({}, state.rate_limit_marker(now=1000.0 + state.RATE_LIMIT_MAX_AGE_SECONDS + 1))

    def test_the_failed_turns_own_stop_keeps_the_marker_and_a_tool_call_clears_it(self):
        import grok_hook_state as state

        with patch.object(adapter.time, "time", return_value=1000.0):
            adapter.stop_failure({"sessionId": "s1", "error": "rate_limit"})
        with patch.object(adapter.time, "time", return_value=1010.0), \
                patch.object(adapter, "run_script", return_value=""):
            adapter.stop({"sessionId": "s1", "reason": "end_turn"})
        self.assertTrue(state.rate_limit_marker(now=1010.0))
        with patch.object(adapter.time, "time", return_value=1200.0), \
                patch.object(adapter, "run_script", return_value=""):
            adapter.stop({"sessionId": "s1", "reason": "end_turn"})
        self.assertEqual({}, state.rate_limit_marker(now=1200.0))
        with patch.object(adapter.time, "time", return_value=2000.0):
            adapter.stop_failure({"sessionId": "s1", "error": "rate_limit"})
        adapter.pre_tool({"sessionId": "s1", "toolName": "read_file", "toolInput": {"target_file": "x"}})
        self.assertEqual({}, state.rate_limit_marker(now=2000.0))


class RuntimeIdentityTests(HomeCase):
    def test_env_description_names_grok(self):
        detect = agent_runtime_identity.detect_runtime
        self.assertEqual(("grok", SID), detect({"GROK_SESSION_ID": SID}))
        self.assertEqual(("grok", SID), detect({"GROK_SESSION_ID": SID, "CLAUDE_CODE_SESSION_ID": "c"}))
        self.assertEqual(("grok", SID), detect({"MORU_AI_TOOL": "grok", "GROK_SESSION_ID": SID}))

    def test_a_grok_shell_resolves_the_session_its_hooks_recorded(self):
        with patch.object(agent_run_owner, "runtime_ancestor", return_value=("grok", "pid-42-1-2")), \
                patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "parent-claude"}):
            os.environ.pop("GROK_SESSION_ID", None)
            self.assertEqual(("grok", "pid-42-1-2"), agent_runtime_identity.detect_runtime())
            adapter.record_process_session(SID)
            self.assertEqual(("grok", SID), agent_runtime_identity.detect_runtime())
            with patch.dict(os.environ, {"GROK_SESSION_ID": "from-env"}):
                self.assertEqual(("grok", "from-env"), agent_runtime_identity.detect_runtime())

    def test_platform_binary_name_is_a_grok_ancestor(self):
        names = iter([(7, "zsh", "b1"), (1, "grok-macos-aarch64", "b2")])
        with patch.object(agent_run_owner, "_darwin_process_info", side_effect=lambda pid: next(names)), \
                patch.object(agent_run_owner.sys, "platform", "darwin"), \
                patch.object(agent_run_owner.os, "getppid", return_value=9):
            inner = REAL_ANCESTOR.__wrapped__
            self.assertEqual(("grok", "pid-7-b2"), inner())


class PromptCachingDedupeTests(HomeCase):
    def test_ambiguous_project_entry_dedupes_volatile_candidate_scores_and_order(self):
        import grok_hook_state as state

        entry_a = (
            "status: ambiguous\nruntime: grok\ncandidates:\n"
            "- /repo/moru-core (177)\n- /repo/moru-guard (167)\n"
        )
        entry_b = (
            "status: ambiguous\nruntime: grok\ncandidates:\n"
            "- /repo/moru-guard (189)\n- /repo/moru-core (140)\n"
        )
        entry_c = (
            "status: ambiguous\nruntime: grok\ncandidates:\n"
            "- /repo/moru-core (177)\n- /repo/moru-guard (167)\n- /repo/moru-web (80)\n"
        )
        self.assertFalse(state.entry_already_delivered(SID, entry_a))
        self.assertTrue(state.entry_already_delivered(SID, entry_b))
        self.assertFalse(state.entry_already_delivered(SID, entry_c))
        # Multi-digest retention: returning to entry_a does not re-deliver.
        self.assertTrue(state.entry_already_delivered(SID, entry_a))

    def test_route_dedupe_suppresses_standalone_repeat_and_later_answer_first_and_clears_stale_pending(self):
        workflow_envs = []
        turn = {"n": 0}

        def fake(name, args, stdin, cwd, env=None):
            if name == "workflow.py":
                workflow_envs.append(env or {})
                turn["n"] += 1
                if turn["n"] in (1, 2):
                    return "# Moru Core Workflow Route\nFull guidance"
                return "Moru workflow route `triage`: read-only answer_first (unchanged; digest abcdef123456)."
            return "status: selected\nproject: /repo/moru-core\n"

        prompt = {"hookEventName": "user_prompt_submit", "hook_event_name": "UserPromptSubmit", "sessionId": SID,
                  "session_id": SID, "cwd": "/w", "workspaceRoot": "/w", "prompt": "implement x"}
        with patch.object(adapter, "run_script", fake):
            adapter.user_prompt_submit(prompt)
            first = adapter.pre_tool(pre_tool_payload("read_file", {"target_file": "/w/a"}))
            adapter.user_prompt_submit({**prompt, "prompt": "implement y"})
            second = adapter.pre_tool(pre_tool_payload("read_file", {"target_file": "/w/a"}))
            adapter.user_prompt_submit({**prompt, "prompt": "what is x?"})
            third = adapter.pre_tool(pre_tool_payload("read_file", {"target_file": "/w/a"}))
        self.assertEqual("grok", workflow_envs[0].get("SPILL_AI_TOOL"))
        self.assertIn("Full guidance", first["hookSpecificOutput"]["additionalContext"])
        self.assertEqual({}, second, "route already delivered with entry must not re-deliver")
        self.assertEqual({}, third, "answer_first after route delivery must not queue additionalContext")

    def test_unused_first_turn_answer_first_pending_is_cleared_before_next_turn_tool_call(self):
        turn = {"n": 0}

        def fake(name, args, stdin, cwd, env=None):
            if name == "workflow.py":
                turn["n"] += 1
                if turn["n"] == 1:
                    return "Moru workflow route `triage`: read-only answer_first (unchanged; digest abcdef123456)."
                return "unchanged since this session already received it"
            return ""

        prompt = {"hookEventName": "user_prompt_submit", "hook_event_name": "UserPromptSubmit", "sessionId": SID,
                  "session_id": SID, "cwd": "/w", "workspaceRoot": "/w", "prompt": "status?"}
        with patch.object(adapter, "run_script", fake):
            # Turn 1: answer_first with no tool calls leaves .pending.
            adapter.user_prompt_submit(prompt)
            # Turn 2: subsequent turn with no new guidance clears stale answer_first pending.
            adapter.user_prompt_submit({**prompt, "prompt": "now do work"})
            verdict = adapter.pre_tool(pre_tool_payload("read_file", {"target_file": "/w/a"}))
        self.assertEqual({}, verdict)

    def test_gate_verdict_forwards_transcript_path(self):
        seen = []

        def fake(name, args, stdin, cwd, env=None):
            seen.append(stdin)
            return ""

        with patch.object(adapter, "run_script", fake):
            adapter.pre_tool(pre_tool_payload("write", {"file_path": "/w/a.txt", "content": "hi"}))
        self.assertEqual(f"/h/.grok/sessions/%2Fw/{SID}/updates.jsonl", seen[0]["transcript_path"])


if __name__ == "__main__":
    unittest.main()
