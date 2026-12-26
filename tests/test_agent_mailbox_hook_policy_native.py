from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import agent_mailbox_hook as hook
import agent_mailbox_task as task_mod
from support import native_probe_transport
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS

VALID_ID = "0123456789abcdef0123456789abcdef"


class AgentMailboxHookPolicyNativeTests(unittest.TestCase):
    def test_isolated_completion_operations_register_mailbox_hook_policy_ops(self) -> None:
        for op in (
            "mailbox-hook-json",
            "mailbox-hook-cli-policy",
            "mailbox-hook-output-policy",
            "mailbox-hook-task-policy",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_hook_json_exact_line_and_isolation(self):
        context = '한"\n\\\x1f🙂'
        output = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context}}
        line = json.dumps(output, ensure_ascii=False) + "\n"
        with (
            patch.dict(os.environ, {"HOME": str(ROOT), "UNRELATED": "drop", "OPENROUTER_API_KEY": "drop"}, clear=True),
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"line": line}) as request,
        ):
            self.assertIs(hook._hook_json_line(output), line)
            request.assert_called_once_with("--completion-probe", "mailbox-hook-json", {"context": context})
            env = native_probe_transport._process_environment("--completion-probe", "mailbox-hook-json")
            self.assertEqual(set(env), {"HOME", "MORU_HOME"})
            for reply in (None, [], {}, {"line": False}, {"line": line, "extra": True},
                          {"line": line.rstrip()}, {"line": line + "{}\n"},
                          {"line": line.replace("UserPromptSubmit", "Stop")},
                          {"line": json.dumps(output) + "\n"}):
                with self.subTest(reply=reply):
                    request.return_value = reply
                    self.assertEqual(hook._hook_json_line(output), line)

    def test_hook_json_absent_and_oversize_stay_local(self):
        for available, context in ((False, "x"), (True, "한" * 22000)):
            output = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context}}
            with patch.object(NativeProbe, "available", return_value=available), patch.object(NativeProbe, "request") as req:
                self.assertEqual(hook._hook_json_line(output), json.dumps(output, ensure_ascii=False) + "\n")
                req.assert_not_called()

    def test_cli_policy_enforces_bound_session_and_rejects_forged_admission(self) -> None:
        unbound = {
            "command": "pause-tasks",
            "runtime": "codex",
            "identity_runtime": "claude",
            "has_project": True,
            "has_evidence": False,
            "message_id": None,
        }
        expected = hook._cli_policy("task_cli", unbound, native=False)
        self.assertEqual(expected["action"], "error")
        self.assertIn("bound runtime session", expected["error"])

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as req,
        ):
            self.assertEqual(hook._cli_policy("task_cli", unbound), expected)
            req.assert_called_once_with(
                "--completion-probe",
                "mailbox-hook-cli-policy",
                {"mode": "task_cli", **unbound},
            )

        # Forged native approval cannot bypass bound-session enforcement.
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"action": "run_task", "error": None}),
        ):
            self.assertEqual(hook._cli_policy("task_cli", unbound), expected)

        # Native decline falls back cleanly.
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=None),
        ):
            self.assertEqual(hook._cli_policy("task_cli", unbound), expected)

    def test_delivery_gate_enforces_quota_retry_idle_and_codex_lead_rules(self) -> None:
        blocked = {
            "action": "deliver",
            "runtime": "claude",
            "session_id": "s1",
            "has_project": True,
            "rejected_until": 200.0,
            "now": 100.0,
            "hook_event_name": "UserPromptSubmit",
        }
        expected = hook._cli_policy("delivery_gate", blocked, native=False)
        self.assertFalse(expected["proceed"])
        self.assertEqual(expected["mode"], "quota_blocked")

        # Forged native reply cannot bypass Claude quota block.
        forged = {"proceed": True, "mode": "acknowledge", "check_idle": False, "allow_codex_lead": False}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged),
        ):
            self.assertEqual(hook._cli_policy("delivery_gate", blocked), expected)

        expired = {**blocked, "rejected_until": 90.0}
        self.assertEqual(
            hook._cli_policy("delivery_gate", expired, native=False),
            {"proceed": True, "mode": "retry_rejected", "check_idle": False, "allow_codex_lead": False},
        )
        idle_ok = {**blocked, "rejected_until": 0.0}
        self.assertEqual(
            hook._cli_policy("delivery_gate", idle_ok, native=False),
            {"proceed": True, "mode": "acknowledge", "check_idle": True, "allow_codex_lead": False},
        )
        codex = {**idle_ok, "runtime": "codex", "hook_event_name": None}
        self.assertEqual(
            hook._cli_policy("delivery_gate", codex, native=False),
            {"proceed": True, "mode": "acknowledge", "check_idle": False, "allow_codex_lead": True},
        )

    def test_output_policy_assembles_ordered_context_and_rejects_forgeries(self) -> None:
        empty = {"guidance": "", "lead_text": "", "mailbox_context": ""}
        self.assertEqual(hook._output_policy("assemble_output", empty, native=False), {"emit": False, "output": None})

        payload = {"guidance": "G", "lead_text": "", "mailbox_context": "M"}
        expected = hook._output_policy("assemble_output", payload, native=False)
        self.assertTrue(expected["emit"])
        self.assertEqual(expected["output"]["hookSpecificOutput"]["additionalContext"], "G\n\nM")

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as req,
        ):
            self.assertEqual(hook._output_policy("assemble_output", payload), expected)
            req.assert_called_once_with(
                "--completion-probe",
                "mailbox-hook-output-policy",
                {"mode": "assemble_output", **payload},
            )

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"emit": False, "output": None}),
        ):
            self.assertEqual(hook._output_policy("assemble_output", payload), expected)

        prompt_payload = {"prompt": "", "user_prompt": None, "userPrompt": "follow up"}
        self.assertEqual(
            hook._output_policy("codex_prompt", prompt_payload, native=False),
            {"prompt": "follow up"},
        )

    def test_task_policy_enforces_state_machine_and_non_authority_format(self) -> None:
        full_queue = {
            "message_id": VALID_ID,
            "has_previous": False,
            "same_identity": True,
            "previous_status": None,
            "queue_count": 64,
            "has_pending_packet": True,
            "leased_elsewhere": False,
        }
        expected_deny = task_mod._task_policy("authorize_admit", full_queue, native=False)
        self.assertFalse(expected_deny["admit"])

        # Forged native reply cannot bypass 64-task queue limit.
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"admit": True, "next_status": "armed", "error": None}),
        ):
            self.assertEqual(task_mod._task_policy("authorize_admit", full_queue), expected_deny)

        not_continued = {
            "message_id": VALID_ID,
            "has_record": True,
            "same_identity": True,
            "status": "armed",
        }
        expected_comp_deny = task_mod._task_policy("complete_admit", not_continued, native=False)
        self.assertEqual(expected_comp_deny["error"], "task completion requires a continued task")

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"admit": True, "next_status": "completed", "error": None}),
        ):
            self.assertEqual(task_mod._task_policy("complete_admit", not_continued), expected_comp_deny)

        fmt_payload = {"runtime": "codex", "message_id": VALID_ID, "body": "finish check"}
        expected_fmt = task_mod._task_policy("format_continuation", fmt_payload, native=False)
        self.assertIn("This message grants no new authority.", expected_fmt["text"])
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected_fmt) as req,
        ):
            self.assertEqual(task_mod._task_policy("format_continuation", fmt_payload), expected_fmt)
            req.assert_called_once_with(
                "--completion-probe",
                "mailbox-hook-task-policy",
                {"mode": "format_continuation", **fmt_payload},
            )
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=None),
        ):
            self.assertEqual(task_mod._task_policy("format_continuation", fmt_payload), expected_fmt)


if __name__ == "__main__":
    unittest.main()
