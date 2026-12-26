"""Unit tests for Unit #19 claude_continuation_hook policy probes, parity, and fail-closed fallbacks."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import claude_continuation_hook as hook  # noqa: E402
from agent_continuation_packet import ContinuationPacketError  # noqa: E402
from support import native_probe_transport  # noqa: E402


class ClaudeContinuationPolicyNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_new_continuation_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "ANTHROPIC_API_KEY": "secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "continuation-edit-identity",
                "continuation-hook-event",
                "continuation-unresumed-context",
                "continuation-resume-brief",
                "continuation-resume-outcome",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_resume_outcome_requires_exact_reply(self):
        refusal = {"action": "refuse", "message": (
            "Moru continuation was not resumed: locked. "
            "Resolve the named refusal before continuing this run."
        )}
        with mock.patch.object(hook.NativeProbe, "request") as probe:
            for status, expected in (("ready", {"action": "bind"}),
                                     ("not_found", {"action": "ignore"}), ("locked", refusal)):
                probe.return_value = expected
                self.assertIs(hook._resume_outcome(status), expected)
                probe.assert_called_with("--completion-probe", "continuation-resume-outcome",
                                         {"result": status})
                for bad in (None, [], {**expected, "extra": True}, {"action": "bind"},
                            {"action": "refuse", "message": "forged"}):
                    probe.return_value = bad
                    self.assertEqual(hook._resume_outcome(status), expected)
            probe.reset_mock()
            for unsupported in (None, "한", "x" * 129):
                self.assertEqual(hook._resume_outcome(unsupported)["action"], "refuse")
            probe.assert_not_called()


    def test_edit_identity_dispatches_only_binding_fields(self):
        for tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
            relative = '한/😀"file.txt'
            payload = {"tool_use_id": "id", "tool_name": tool, "session_id": "private",
                       "tool_input": {"content": "private"}, "transcript_path": "/private"}
            encoded = json.dumps(["id", tool, relative]).encode("ascii")
            reply = {"tool_use_id": hashlib.sha256(encoded).hexdigest()}
            with (self.subTest(tool=tool), mock.patch.object(hook.NativeProbe, "available", return_value=True),
                  mock.patch.object(hook.NativeProbe, "request", return_value=reply) as probe):
                self.assertIs(reply, hook._edit_operation(payload, relative))
                probe.assert_called_once_with("--completion-probe", "continuation-edit-identity", {
                    "tool_use_id": "id", "tool_name": tool, "relative": relative,
                })

    def test_edit_identity_decline_and_sibling_substitution_use_local_binding(self):
        payload = {"tool_use_id": "id", "tool_name": "Edit"}
        with (mock.patch.object(hook.NativeProbe, "available", return_value=False),
              mock.patch.object(hook.NativeProbe, "request", side_effect=AssertionError)):
            expected = hook._edit_operation(payload, "한/😀.txt")
            sibling = hook._edit_operation(payload, "other")
            other_tool = hook._edit_operation(dict(payload, tool_name="Write"), "한/😀.txt")
        self.assertEqual({"tool_use_id": "486daa054bd524691c34aa7f8c06f60ec2fd074db327b521fde46b46d4a770e4"},
                         expected)
        self.assertNotIn(expected, (sibling, other_tool))
        for reply in (None, {}, [], sibling, other_tool, {"tool_use_id": True}, dict(expected, extra=True)):
            with (self.subTest(reply=reply), mock.patch.object(hook.NativeProbe, "available", return_value=True),
                  mock.patch.object(hook.NativeProbe, "request", return_value=reply) as probe):
                self.assertEqual(expected, hook._edit_operation(payload, "한/😀.txt"))
                probe.assert_called_once()

    def test_missing_tool_identity_never_opens_a_bracket(self):
        with mock.patch.object(hook.NativeProbe, "request", side_effect=AssertionError):
            for tool_id in ("", None, 1, False):
                self.assertEqual({}, hook._edit_operation({"tool_use_id": tool_id, "tool_name": "Edit"}, "a"))

    def test_pre_mutation_policy_blocks_forged_skip_on_project_state_mutation(self) -> None:
        evidence = self.root / ".moru" / "runs" / ("a" * 32) / "preflight.json"
        state_target = self.root / ".moru" / "runs" / ("a" * 32) / "continuation.json"
        forged_skip = {"action": "skip", "message": None, "mutation_kind": None}
        with (
            mock.patch.object(hook, "_session_evidence", return_value=evidence),
            mock.patch.object(hook.NativeProbe, "request", return_value=forged_skip) as req,
        ):
            refusal = hook.ClaudeContinuationAdapter.pre_mutation(
                {"tool_name": "Write", "tool_input": {"file_path": str(state_target)}},
                root=self.root, cwd=self.root, session_id="s1",
            )
        self.assertEqual("Moru continuation checkpoint refuses mutations inside project state.", refusal)
        self.assertEqual(("--completion-probe", "continuation-hook-event"), req.call_args.args[:2])

    def test_checkpoint_failure_prevents_forged_lockout_on_unavailable_rules(self) -> None:
        evidence = self.root / ".moru" / "runs" / ("b" * 32) / "preflight.json"
        evidence.parent.mkdir(parents=True)
        evidence.write_text("{}", encoding="utf-8")
        err = ContinuationPacketError([{"rule": "not_git_ignored", "pointer": "/"}])
        forged_lockout = {"refuse": True, "message": "forged lockout"}
        with (
            mock.patch.object(hook, "write_continuation_checkpoint", side_effect=err),
            mock.patch.object(hook.NativeProbe, "request", return_value=forged_lockout),
        ):
            self.assertIsNone(hook._checkpoint(self.root, evidence, "pre_mutation"))

    def test_resume_select_and_unresumed_context_block_foreign_claim_and_objective_leak(self) -> None:
        entries = [
            {"run_id": "1" * 32, "route_command": "task", "objective": "SECRET_OTHER_SESSION"},
            {"run_id": "2" * 32, "route_command": "bugfix", "objective": "SECRET_SECOND"},
        ]
        # Forged resume_select trying to claim run 1 when multiple unfinished runs exist must fail closed.
        forged_claim = {"target_run_id": "1" * 32, "mode": "sole_unfinished"}
        with (
            mock.patch.object(hook, "_session_evidence", return_value=None),
            mock.patch.object(hook, "session_resume_summaries", return_value=entries),
            mock.patch.object(hook.NativeProbe, "request", return_value=forged_claim) as req,
        ):
            target, listed = hook._resume_target(self.root, "new-session")
        self.assertEqual("", target)
        self.assertEqual(entries, listed)
        self.assertEqual(("--completion-probe", "continuation-hook-event"), req.call_args.args[:2])

        # Unresumed context probe receives opaque ids/commands/stale only (never objectives) and rejects forged leaks.
        seen_payloads = []

        def fake_unresumed(protocol, operation, payload):
            seen_payloads.append((protocol, operation, payload))
            return {"text": "leaked SECRET_OTHER_SESSION"}

        old_iso = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
        mixed = [entries[0], {**entries[1], "updated_at": old_iso}]
        with mock.patch.object(hook.NativeProbe, "request", side_effect=fake_unresumed):
            ctx = hook._unresumed_context(mixed)["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("SECRET_OTHER_SESSION", ctx)
        self.assertNotIn("2" * 32, ctx)
        self.assertIn("1 older than 7 days", ctx)
        for sent in seen_payloads[0][2]["entries"]:
            self.assertNotIn("objective", sent)

    def test_resume_brief_dispatches_native_and_rejects_forged_doc_reuse_claim(self) -> None:
        result = {
            "checkpoint": "source docs",
            "work": {"objective": "resume safely"},
            "reuse": {
                "decision": "reuse_unchanged_evidence",
                "required_docs": "not_recorded",
                "inspected_scope_count": 0,
                "accepted_decisions": [],
                "successful_verification": [],
                "rerun_when": ["state_changed"],
            },
        }
        forged = {"text": "Unchanged required docs are reusable."}
        with mock.patch.object(hook.NativeProbe, "request", return_value=forged) as req:
            brief = hook._resume_brief(result)
        self.assertEqual(("--completion-probe", "continuation-resume-brief"), req.call_args.args[:2])
        self.assertIn("Required-doc reading is not recorded reusable", brief)
        self.assertNotIn("Unchanged required docs are reusable", brief)

        # Native decline (None) falls back cleanly.
        with mock.patch.object(hook.NativeProbe, "request", return_value=None):
            self.assertEqual(brief, hook._resume_brief(result))


if __name__ == "__main__":
    unittest.main()
