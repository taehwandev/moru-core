"""Focused native batch tests for doc-references scanning, boundary policy, journal state, and ACP protocol."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_review_acp as acp
import agent_review_boundary as boundary
import agent_review_doc_references as doc_refs
import agent_review_journal as journal_mod
from support.native_probe_transport import NativeProbe, _WRITE_FAILURES, _process_environment


class ReviewInputsBatch2NativeTests(unittest.TestCase):
    def test_all_batch2_operations_use_isolated_environment_and_write_guard(self) -> None:
        ops = (
            "review-doc-link-scan",
            "review-doc-orphan-scan",
            "review-boundary-policy",
            "review-journal-binding",
            "review-journal-update",
            "review-acp-setup-validate",
            "review-acp-turn-verdict",
        )
        for op in ops:
            with self.subTest(op=op), patch.dict(
                "os.environ", {"OPENROUTER_API_KEY": "secret", "HOME": "/tmp/h"}, clear=True
            ):
                env = _process_environment("--completion-probe", op)
                self.assertIsNotNone(env)
                self.assertNotIn("OPENROUTER_API_KEY", env)
        self.assertIn(("--completion-probe", "review-journal-update"), _WRITE_FAILURES)

    def test_doc_references_native_link_and_orphan_scans(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            doc = project / "docs" / "a.md"
            doc.parent.mkdir(parents=True)
            doc.write_text("See [gone](missing.md).\n", encoding="utf-8")
            keeper = project / "README.md"
            keeper.write_text("See `docs/old.md`.\n", encoding="utf-8")

            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe,
                "request",
                side_effect=lambda _proto, op, _payload: (
                    {"broken": ["docs/a.md -> missing.md"]}
                    if op == "review-doc-link-scan"
                    else {"orphaned": ["README.md still references docs/old.md"], "unreadable": []}
                    if op == "review-doc-orphan-scan"
                    else None
                ),
            ) as probe, patch.object(doc_refs, "_references", side_effect=AssertionError):
                failures = doc_refs.doc_reference_failures(
                    project, ["docs/a.md"], ["docs/old.md"], ["README.md"], require_moru_frontmatter=False
                )
            self.assertEqual(2, len(failures))
            self.assertIn("docs/a.md -> missing.md", failures[0])
            self.assertIn("README.md still references docs/old.md", failures[1])
            ops_called = [call.args[1] for call in probe.call_args_list]
            self.assertIn("review-doc-link-scan", ops_called)
            self.assertIn("review-doc-orphan-scan", ops_called)

            # Malformed orphan reply falls back cleanly without hiding orphan failures.
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value={"orphaned": ["bad format"], "unreadable": []}
            ):
                fallback = doc_refs.doc_reference_failures(
                    project, [], ["docs/old.md"], ["README.md"], require_moru_frontmatter=False
                )
            self.assertEqual(1, len(fallback))
            self.assertIn("README.md still references docs/old.md", fallback[0])

    def test_boundary_policy_native_modes_and_fallback(self) -> None:
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"missing": ["allowed imports", "callers"]}
        ) as probe:
            self.assertEqual(["allowed imports", "callers"], boundary.missing_boundary_note_fields("owner: x"))
        probe.assert_called_once_with(
            "--completion-probe", "review-boundary-policy", {"mode": "missing-fields", "evidence": "owner: x"}
        )

        # Malformed reply falls back to Python.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"missing": ["unknown-label"]}
        ):
            self.assertEqual(
                ["allowed imports", "forbidden imports", "callers", "verification"],
                boundary.missing_boundary_note_fields("owner: x"),
            )

        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"formatted": "pkg (reason)"}
        ):
            self.assertEqual("pkg (reason)", boundary.format_boundary_note_requirements([{"package": "pkg", "reason": "reason"}]))

        tpl = 'fill-in template: --structure-review-evidence "a.py: expands public owner surface? <yes/no>; why the code stays here: <reason>"'
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"template": tpl}
        ):
            self.assertEqual(tpl, boundary.structure_evidence_template({"checked_paths": ["a.py"], "warnings": ["a.py warn"]}))

    def test_journal_native_binding_and_atomic_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "fake-runtime"
            exe.write_text("#!/bin/sh\n", encoding="utf-8")
            output = root / "review.json"
            binding = {
                "project": str(root.resolve()),
                "request_digest": hashlib.sha256(b"prompt").hexdigest(),
                "runtime_path": str(exe.resolve()),
                "runtime_digest": "b" * 64,
            }
            init_state = {**binding, "phase": "initializing", "status": "running", "events": [{"event_type": "review.record_initialized"}]}
            with patch.object(journal_mod.time, "time", return_value=12.25), patch.object(
                NativeProbe, "available", return_value=True
            ), patch.object(
                NativeProbe, "request",
                side_effect=[
                    {"ok": True, "binding": binding, "exists": False, "state": {}},
                    {"ok": True, "state": {**init_state, "updated_at": 12.25}},
                ],
            ) as probe, patch.object(journal_mod, "_compute_binding_python", side_effect=AssertionError):
                with journal_mod.ReviewJournal(output, root, "prompt", exe) as j:
                    self.assertEqual(binding, j.binding)
                    self.assertEqual({**init_state, "updated_at": 12.25}, j.state)
            self.assertEqual(["review-journal-binding", "review-journal-update"], [c.args[1] for c in probe.call_args_list])
            bound, write = [call.args[2] for call in probe.call_args_list]
            self.assertNotIn("prompt", bound)
            self.assertEqual(binding["request_digest"], bound["request_digest"])
            self.assertEqual(0o600, write["private_mode"])

            # Binding rejection raises exact ValueError.
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value={"ok": False, "error": "review_runtime_changed"}
            ):
                with self.assertRaisesRegex(ValueError, "review_runtime_changed"):
                    with journal_mod.ReviewJournal(output, root, "prompt", exe):
                        pass

    def test_journal_decline_preserves_private_modes_and_existing_large_state(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(NativeProbe, "available", return_value=True):
            root = Path(tmp)
            output = root / "review.json"
            prompt = "비공개" * 65536
            def decline(protocol, operation, data):
                if operation == "review-journal-binding":
                    self.assertEqual(hashlib.sha256(prompt.encode()).hexdigest(), data["request_digest"])
                    self.assertNotIn("prompt", data)
                else:
                    self.assertEqual(0o600, data["private_mode"])
                return None
            with patch.object(NativeProbe, "request", side_effect=decline):
                with journal_mod.ReviewJournal(output, root, prompt, sys.executable) as journal:
                    journal.update({"response": "a" * 524289, "session_id": "ours"})
                self.assertEqual(0o600, output.stat().st_mode & 0o777)
                self.assertEqual(0o600, (root / "review.json.lock").stat().st_mode & 0o777)
                with journal_mod.ReviewJournal(output, root, prompt, sys.executable) as journal:
                    self.assertEqual("ours", journal.state["session_id"])

    def test_journal_rejects_false_absence_and_never_replays_uncertain_writes(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(NativeProbe, "available", return_value=True):
            root = Path(tmp)
            output = root / "review.json"
            with patch.object(NativeProbe, "request", return_value=None):
                with journal_mod.ReviewJournal(output, root, "x", sys.executable) as journal:
                    journal.update({"session_id": "original"})
            before = output.read_bytes()
            absent = {"ok": True, "binding": journal.binding, "exists": False, "state": {}}
            with patch.object(NativeProbe, "request", return_value=absent) as probe:
                with journal_mod.ReviewJournal(output, root, "x", sys.executable) as restored:
                    self.assertEqual("original", restored.state["session_id"])
                    probe.assert_called_once()
                    probe.return_value = {"ok": True, "state": {"status": "stale"}}
                    with self.assertRaises(OSError):
                        restored.update({"status": "finished"})
            self.assertEqual(before, output.read_bytes())

    def test_journal_special_files_are_not_new_reviews(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(NativeProbe, "request") as probe:
            root = Path(tmp)
            fifo = root / "pipe"
            os.mkfifo(fifo)
            link = root / "link"
            link.symlink_to(root / "absent")
            for output in (fifo, link):
                with self.assertRaisesRegex(ValueError, "invalid_review_record"):
                    with journal_mod.ReviewJournal(output, root, "x", sys.executable):
                        self.fail("admitted special file")
            probe.assert_not_called()

    def test_acp_plan_probe_only_receives_mode_ids_and_keeps_source_session(self) -> None:
        result = {"sessionId": "source", "modes": {"availableModes": [
            {"id": "default", "description": "private"}, {"id": "plan"},
        ]}}
        for reply in ({"plan_index": 1}, None, {"plan_index": 0}, {"plan_index": None},
                      {"ok": True, "session_id": "foreign"},
                      {"ok": False, "error": "read_only_mode_unavailable", "session_id": "foreign"}):
            checkpoints = []
            client = SimpleNamespace(session="")
            with self.subTest(reply=reply), patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value=reply) as probe:
                acp._validate_session_new(result, client, checkpoints.append)
                probe.assert_called_once_with("--completion-probe", "review-acp-setup-validate", {
                    "mode": "session-new-plan", "ids": ["default", "plan"],
                })
                self.assertEqual(client.session, "source")
                self.assertEqual(checkpoints, [{"session_id": "source", "phase": "prepared", "status": "running"}])

    def test_acp_probe_cannot_supply_missing_plan_or_session(self) -> None:
        result = {"sessionId": "source", "modes": {"availableModes": [{"id": "default"}]}}
        for reply in ({"plan_index": 0}, {"plan_index": True}, {"plan_index": -1}, {"plan_index": 1},
                      {"ok": True, "session_id": "foreign"}, None):
            checkpoints = []
            client = SimpleNamespace(session="")
            with self.subTest(reply=reply), patch.object(acp, "_native_acp_setup", return_value=reply):
                with self.assertRaisesRegex(ValueError, "read_only_mode_unavailable"):
                    acp._validate_session_new(result, client, checkpoints.append)
                self.assertEqual(client.session, "source")
                self.assertEqual(checkpoints, [{"session_id": "source", "phase": "prepared", "status": "running"}])
        with patch.object(acp, "_native_acp_setup") as probe:
            with self.assertRaisesRegex(ValueError, "missing_session"):
                acp._validate_session_new({"modes": result["modes"]}, SimpleNamespace(), None)
            probe.assert_not_called()

    def test_acp_unbounded_or_malformed_modes_use_python(self) -> None:
        for extra in ([None], [{"id": "한" * 129}], [{"id": "default"}] * 256):
            result = {"sessionId": "source", "modes": {"availableModes": [*extra, {"id": "plan"}]}}
            with patch.object(acp, "_native_acp_setup") as probe:
                acp._validate_session_new(result, SimpleNamespace(), None)
                probe.assert_not_called()

    def test_acp_initialize_requires_observed_protocol_and_resume_support(self):
        for reply in ({"ok": True}, {"ok": 1}, {"ok": False, "error": []},
                      {"ok": False, "error": "missing_session"}, None):
            with self.subTest(reply=reply), patch.object(acp, "_native_acp_setup", return_value=reply) as probe:
                initial = {"protocolVersion": 1, "opaque": "private",
                           "agentCapabilities": {"loadSession": True, "extra": "private"}}
                acp._validate_initialize(initial, "secret-session")
                probe.assert_called_once_with({"mode": "initialize", "protocol_one": True,
                                               "resume_requested": True, "load_session": True})
                with self.assertRaisesRegex(ValueError, "unsupported_protocol"):
                    acp._validate_initialize({"protocolVersion": 2}, "secret-session")
                for capabilities in (None, [], {}, {"loadSession": 1}, {"loadSession": False}):
                    with self.assertRaisesRegex(ValueError, "session_observation_unavailable"):
                        acp._validate_initialize({"protocolVersion": 1, "agentCapabilities": capabilities}, "secret")
        with patch.object(acp, "_native_acp_setup") as probe:
            for value in (1.0, True):
                acp._validate_initialize({"protocolVersion": value}, "")
            for value in (None, "1", [], {}):
                with self.assertRaisesRegex(ValueError, "unsupported_protocol"):
                    acp._validate_initialize({"protocolVersion": value}, "")
            probe.assert_not_called()

    def test_acp_launch_decision_cannot_ignore_cleanup_or_replay_a_finished_turn(self):
        for state, expected in (
            ({"phase": "finished", "status": "needs_inspection", "cleanup_error": "opaque"}, False),
            ({"phase": "finished", "status": "ok"}, False),
            ({"phase": "finished", "status": "needs_inspection"}, True),
            ({"phase": "opaque", "status": "opaque", "session_id": "opaque"}, True),
        ):
            for reply in ({"launch": True}, {"launch": False}, {"launch": 1}, None):
                with self.subTest(state=state, reply=reply), \
                        patch.object(acp, "_native_acp_setup", return_value=reply) as probe:
                    self.assertIs(acp._should_launch_review(state), expected)
                    probe.assert_called_once()
                    self.assertNotIn("opaque", str(probe.call_args))

    def test_acp_verdict_uses_observations_without_leaking_prior_state_or_replaying_events(self):
        success = {"status": "ok", "failure_code": "", "next_action": "inspect_review_findings"}
        for reason, text, denied, status, failure, action, event in (
            ("end_turn", "private", 2, "blocked", "permission_denied", "review_supplied_source_without_tools", None),
            ("end_turn", "\t", 0, "needs_inspection", "missing_final_response",
             "inspect_completed_session", "review.empty_result"),
            ("cancelled", "private", 0, "blocked", "private-failure",
             "narrow_review_or_use_available_evidence", "review.cancel_confirmed"),
            ("private-stop", "private", 0, "needs_inspection", "private-failure",
             "observe_existing_session", "review.submission_ambiguous"),
            (None, "private", 1, "blocked", "permission_denied",
             "review_supplied_source_without_tools", "review.submission_ambiguous"),
        ):
            for reply in ({"changes": success, "checkpoint_event": None},
                          {**success, "cancellation_confirmed": False, "checkpoint_event": None},
                          {**success, "status": [], "cancellation_confirmed": True, "checkpoint_event": {}},
                          {"changes": [], "checkpoint_event": []}, None):
                result = {"status": "blocked", "failure_code": "private-failure", "next_action": "private-action",
                          "session_id": "private-session", "response": text, "permissions_denied": denied}
                events = []
                with self.subTest(reason=reason, reply=reply), patch.object(NativeProbe, "available", return_value=True), \
                        patch.object(NativeProbe, "request", return_value=reply) as probe:
                    acp._apply_turn_verdict(result, {"stopReason": reason}, SimpleNamespace(prompt_sent=True), events.append)
                    probe.assert_called_once_with("--completion-probe", "review-acp-turn-verdict", {
                        "stop_reason": None if reason == "private-stop" else reason,
                        "response_nonempty": bool(text.strip()), "permissions_denied": bool(denied),
                        "prompt_sent": True,
                    })
                    self.assertEqual((status, failure, action, reason == "cancelled"),
                                     tuple(result[key] for key in
                                           ("status", "failure_code", "next_action", "cancellation_confirmed")))
                    self.assertEqual(events, [{"_event": event}] if event else [])

    def test_acp_valid_update_with_forged_event_cannot_change_observation(self):
        changes = {"status": "needs_inspection", "next_action": "observe_existing_session"}
        for event in ("review.cancel_confirmed", "review.submission_ambiguous", None):
            result = {"response": "partial", "permissions_denied": 0, "failure_code": "transport_failure"}
            events = []
            with patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value={"changes": changes, "checkpoint_event": event}):
                acp._apply_turn_verdict(result, {}, SimpleNamespace(prompt_sent=True), events.append)
            self.assertFalse(result["cancellation_confirmed"])
            self.assertEqual(events, [{"_event": "review.submission_ambiguous"}])
            self.assertEqual(result["failure_code"], "transport_failure")

    def test_acp_native_setup_and_turn_verdict(self) -> None:
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"ok": False, "error": "unsupported_protocol"}
        ):
            with self.assertRaisesRegex(ValueError, "unsupported_protocol"):
                acp._validate_initialize({"protocolVersion": 2}, "")

        checkpoints = []
        client = SimpleNamespace(session="")
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"ok": False, "error": "read_only_mode_unavailable", "session_id": "s1"}
        ):
            with self.assertRaisesRegex(ValueError, "read_only_mode_unavailable"):
                acp._validate_session_new({"sessionId": "s1"}, client, checkpoints.append)
        self.assertEqual("s1", client.session)
        self.assertEqual([{"session_id": "s1", "phase": "prepared", "status": "running"}], checkpoints)

        result = {
            "status": "blocked", "failure_code": "", "response": "ok",
            "permissions_denied": 0, "cancellation_confirmed": False, "next_action": "correct_review_invocation",
        }
        events = []
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={
                "changes": {"status": "ok", "failure_code": "", "next_action": "inspect_review_findings"},
                "checkpoint_event": None,
            }
        ) as probe:
            acp._apply_turn_verdict(result, {"stopReason": "end_turn"}, SimpleNamespace(prompt_sent=True), events.append)
        self.assertEqual("ok", result["status"])
        self.assertEqual("inspect_review_findings", result["next_action"])
        self.assertEqual("review-acp-turn-verdict", probe.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
