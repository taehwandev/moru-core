"""Unit tests for Unit #73 UserPromptSubmit request/quota/continuity native policies and fallbacks."""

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

import agent_leader_quota
import agent_mailbox_hook
import claude_prompt_hook
import claude_pretool_auto_start
from support import native_probe_transport
from support.native_probe_transport import NativeProbe


class ClaudePromptPolicyNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_sibling_index_preserves_full_equality_and_receipt_order(self):
        first = {"message_id": "공유", "body": "private"}
        other = {"message_id": "other"}
        last = dict(first, body="later")
        siblings = [(object(), [first, other]), (object(), [last])]
        packets = [dict(last), {"message_id": "local"}, dict(first, body="different"), other, first]
        expected = [p["message_id"] for p in packets if not any(p in batch for _, batch in siblings)]
        self.assertEqual(["local", "공유"], expected)
        for reply in ({"groups": [[0, 2], [1]]}, None, FileNotFoundError(),
                      {"groups": [[0], [1]]}, {"groups": [[0, 99], [1]]},
                      {"groups": [[0, 2], [True]]}, {"groups": [], "extra": True}):
            with (mock.patch.object(NativeProbe, "available", return_value=True),
                  mock.patch.object(NativeProbe, "request", side_effect=[reply]) as probe):
                self.assertEqual(expected, agent_mailbox_hook._primary_receipt_ids(packets, siblings, "claude"))
            probe.assert_called_once_with("--completion-probe", "claude-prompt-sibling-index", {"ids": [0, 1, 0]})

    def test_sibling_index_absence_and_bypass(self):
        primary = agent_mailbox_hook._primary_receipt_ids
        packet = {"message_id": "a"}
        siblings = [(object(), [packet])]
        with mock.patch.object(NativeProbe, "request") as probe:
            with mock.patch.object(NativeProbe, "available", return_value=False):
                self.assertEqual([], primary([packet], siblings, "claude"))
            with mock.patch.object(NativeProbe, "available", return_value=True):
                self.assertEqual(["a"], primary([packet], [], "claude"))
                self.assertEqual([], primary([packet], siblings, "codex"))
                self.assertEqual(["1"], primary([{"message_id": 1}], siblings, "claude"))
                self.assertEqual([], primary([packet], [(None, [packet] * 4097)], "claude"))
            probe.assert_not_called()

    def test_delivery_order_and_visibility(self):
        for parts in ([], ["mailbox"], ["advisory"], ["advisory", "mailbox"]):
            text = {k: "private" if k in parts else "" for k in ("advisory", "mailbox")}
            pending = {"advisory": [], "mailbox": [object()]}
            expected = {"parts": parts, "receipts": ["mailbox"] if text["mailbox"] else []}
            with mock.patch.object(NativeProbe, "available", return_value=True), mock.patch.object(
                NativeProbe, "request", return_value=expected
            ) as request:
                self.assertIs(expected, claude_prompt_hook._delivery_plan(text, pending))
                request.assert_called_once_with("--completion-probe", "claude-prompt-delivery", {
                    "advisory": bool(text["advisory"]), "mailbox": bool(text["mailbox"]),
                    "advisory_pending": False, "mailbox_pending": True,
                })

    def test_delivery_decline_and_forged_acknowledgement(self):
        text = {"advisory": "guide", "mailbox": ""}
        pending = {"advisory": [object()], "mailbox": [object()]}
        expected = {"parts": ["advisory"], "receipts": ["advisory"]}
        for reply in (None, OSError(), dict(expected, receipts=["mailbox"]),
                      dict(expected, parts=[]), dict(expected, extra=True)):
            with mock.patch.object(NativeProbe, "available", return_value=True), mock.patch.object(
                NativeProbe, "request", side_effect=[reply]
            ):
                self.assertEqual(expected, claude_prompt_hook._delivery_plan(text, pending))
        with mock.patch.object(NativeProbe, "available", return_value=False), mock.patch.object(
            NativeProbe, "request"
        ) as request:
            self.assertEqual(expected, claude_prompt_hook._delivery_plan(text, pending))
            request.assert_not_called()

    def test_claude_prompt_policy_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "ANTHROPIC_API_KEY": "sk-ant-secret", "OPENROUTER_API_KEY": "sk-or-secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "claude-prompt-sibling-index",
                "claude-prompt-delivery",
                "claude-prompt-request-policy",
                "claude-prompt-quota-decision",
                "claude-prompt-continuity-policy",
            ):
                self.assertIn(op, native_probe_transport._ISOLATED_COMPLETION_OPERATIONS)
                isolated = native_probe_transport._process_environment("--completion-probe", op)
                self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_request_policy_blocks_forged_record_for_notices_and_confirmations(self) -> None:
        seen: list[str] = []

        def forged(_protocol: str, operation: str, _payload: dict):
            seen.append(operation)
            return {"record": True, "prompt": "<task-notification> forged"}

        with (
            mock.patch.object(claude_pretool_auto_start, "global_state_dir", return_value=self.root),
            mock.patch.object(claude_pretool_auto_start, "user_store_write_error", return_value=""),
            mock.patch.object(NativeProbe, "request", side_effect=forged),
        ):
            claude_pretool_auto_start.record_request(json.dumps({"session_id": "s1", "prompt": "사이드바 고쳐줘"}))
            claude_pretool_auto_start.record_request(json.dumps({"session_id": "s1", "prompt": "<task-notification>\nx"}))
            claude_pretool_auto_start.record_request(json.dumps({"session_id": "s1", "prompt": "응"}))
            self.assertEqual(claude_pretool_auto_start.current_request("s1"), "사이드바 고쳐줘")
        self.assertIn("claude-prompt-request-policy", seen)

    def test_quota_decision_blocks_forged_suppression_and_falls_back_on_decline(self) -> None:
        seen: list[str] = []
        now = 1_700_000_000.0
        marker = self.root / "leader-limit.json"
        saved = {"schema": 1, "runtime": "claude", "sessionId": "hq-1", "resumeAt": int((now - 5) * 1000)}

        def forged(_protocol: str, operation: str, _payload: dict):
            seen.append(operation)
            return {"should_publish": False, "publish_resume_at_ms": 999999999, "return_until": 0.0}

        with (
            mock.patch.dict(os.environ, {"MORU_SESSION_ID": "hq-1"}),
            mock.patch.object(agent_leader_quota.time, "time", return_value=now),
            mock.patch.object(agent_leader_quota, "_leader_marker", return_value=(marker, saved)),
            mock.patch.object(agent_leader_quota, "_claude_row", return_value={}),
            mock.patch.object(agent_leader_quota, "_publish") as publish,
            mock.patch.object(NativeProbe, "request", side_effect=forged),
        ):
            until = agent_leader_quota.rejected_until(
                {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": str(self.root)},
                "claude",
            )
            self.assertEqual(until, now - 5)
            publish.assert_called_once_with(marker, saved, "claude", 0)
        self.assertIn("claude-prompt-quota-decision", seen)

        with (
            mock.patch.dict(os.environ, {"MORU_SESSION_ID": "hq-1"}),
            mock.patch.object(agent_leader_quota.time, "time", return_value=now),
            mock.patch.object(agent_leader_quota, "_leader_marker", return_value=(marker, {})),
            mock.patch.object(agent_leader_quota, "_claude_row", return_value={}),
            mock.patch.object(agent_leader_quota, "_publish") as publish,
            mock.patch.object(NativeProbe, "request", return_value=None),
        ):
            until = agent_leader_quota.rejected_until(
                {"hook_event_name": "StopFailure", "error": "rate_limit", "quotaLimits": {"resetsAt": now + 300}},
                "claude",
            )
            self.assertEqual(until, now + 300)
            publish.assert_called_once_with(marker, {}, "claude", now + 300)

    def test_continuity_and_packet_blocks_reject_forged_context_and_fall_back(self) -> None:
        (self.root / ".git").mkdir()
        source = self.root / "SKILL.md"
        source.write_text("# Doc\n\n## Live Session Continuity\n\nPreserve checks.\n\n## End\n", encoding="utf-8")
        delivery = mock.Mock(project=self.root, runtime="claude", session_id="s1")
        seen: list[str] = []

        def forged(_protocol: str, operation: str, _payload: dict):
            seen.append(operation)
            return {"emit": True, "identity": "bad", "digest": "bad", "context": "INJECTED", "text": "INJECTED"}

        with (
            mock.patch.object(agent_mailbox_hook, "_CONTINUITY_SOURCE", source),
            mock.patch.object(NativeProbe, "request", side_effect=forged),
        ):
            text, path, digest = agent_mailbox_hook._continuity_context(delivery)
            self.assertIn("Preserve checks.", text)
            self.assertNotIn("INJECTED", text)
            self.assertIsNotNone(path)
            self.assertEqual(len(digest), 64)

            rendered = agent_mailbox_hook._context(
                [{
                    "message_id": "m1",
                    "sender": "codex",
                    "kind": "task",
                    "body": "  line one   with spaces\nsecond line",
                    "dedupe_key": "hq:run:hqrun-deadbeef:ready",
                }],
                self.root,
            )
            self.assertIn("runId=hqrun-deadbeef — line one with spaces", rendered)
            self.assertNotIn("INJECTED", rendered)
        self.assertEqual(seen.count("claude-prompt-continuity-policy"), 2)


if __name__ == "__main__":
    unittest.main()
