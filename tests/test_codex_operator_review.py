from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import codex_operator_review as review_mod
from codex_operator_review import OperatorReview
from support.global_state import STATE_HOME_ENV
from support.native_probe_transport import NativeProbe, _process_environment
from support.stable_launcher import _launcher_script_text


class CodexOperatorReviewTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.environment = patch.dict(os.environ, {STATE_HOME_ENV: self.temporary.name})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.payload = {"session_id": "codex-session", "cwd": "/project",
                        "tool_name": "Bash", "tool_input": {"command": "git status && git fetch"},
                        "turn_id": "before-question"}

    def pending(self):
        approved, message = OperatorReview.request(self.payload, "reason", "unreadable_command_effect")
        self.assertFalse(approved)
        return re.search(r"--request-id ([a-f0-9]{64})", message).group(1)

    def test_question_then_explicit_answer_then_one_identical_retry(self):
        request_id = self.pending()
        self.assertEqual(request_id, self.pending(), "waiting does not imply consent")
        OperatorReview.resolve(request_id, "approve", "codex-session")
        self.payload["turn_id"] = "user-answered"
        self.assertTrue(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])
        self.assertFalse(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])

    def test_pending_exception_prefers_choices_and_agent_records_answer(self):
        _, message = OperatorReview.request(self.payload, "ticket required", "ticketed_product_branch")
        self.assertIn("selectable", message)
        self.assertIn("approval-capable", message)
        self.assertIn("once/always exact scope/reject", message)
        self.assertIn("record it internally", message)
        self.assertIn("Never ask the user to run this helper", message)
        request_id = re.search(r"--request-id ([a-f0-9]{64})", message).group(1)
        self.assertEqual("pending", OperatorReview._read(OperatorReview._path(request_id))["status"])

    def test_pending_messages_keep_exact_binding_without_repeated_session_guidance(self):
        for code in sorted(OperatorReview.CODES):
            for reason in ("reason", "Cause: use one literal command"):
                with self.subTest(code=code, reason=reason):
                    approved, message = OperatorReview.request(self.payload, reason, code)
                    self.assertFalse(approved)
                    self.assertLess(len(message.encode()), 600)
                    self.assertIn(code, message)
                    self.assertIn("Codex session instructions", message)
                    request_id = re.search(r"--request-id ([a-f0-9]{64})", message).group(1)
                    self.assertEqual("pending", OperatorReview._read(OperatorReview._path(request_id))["status"])
                    self.assertIn("--decision approve|always|reject", message)
                    self.assertNotIn("short numbered list", message)
                    self.assertNotIn("do not sleep, poll", message)

    def test_lookup_composition_hint_is_specific_to_the_syntax_denial(self):
        for code in sorted(OperatorReview.CODES):
            _, message = OperatorReview.request(self.payload, "Cause: use one literal command", code)
            self.assertEqual(code == "unreadable_command_effect", "Lookup composition:" in message)

    def test_user_words_in_a_tool_payload_never_record_consent(self):
        # These are examples of real conversational answers, never a parser's
        # vocabulary. Only the runtime's separate attestation grants consent.
        for answer in ("y", "그래", "그냥 진행해줘"):
            with self.subTest(answer=answer):
                self.payload["user_answer"] = answer
                self.payload["decision"] = "approve"
                self.assertFalse(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])
        request_id = self.pending()
        OperatorReview.resolve(request_id, "approve", "codex-session")
        self.assertTrue(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])

    def test_operator_codes_match_the_gate_and_paused_run_can_be_approved(self):
        from claude_pretool_gate import OPERATOR_DECIDES
        self.assertEqual(OPERATOR_DECIDES, OperatorReview.CODES)
        approved, message = OperatorReview.request(self.payload, "paused run", "paused_run_refused")
        self.assertFalse(approved)
        request_id = re.search(r"--request-id ([a-f0-9]{64})", message).group(1)
        OperatorReview.resolve(request_id, "approve", "codex-session")
        self.assertTrue(OperatorReview.request(self.payload, "paused run", "paused_run_refused")[0])

    def test_inspection_bundle_gets_recovery_before_the_operator_question(self):
        home = Path(self.temporary.name) / "home"
        helper = home / "Library/Application Support/Spill/adapters/setup/spill-token-metering-setup.mjs"
        helper.parent.mkdir(parents=True)
        helper.write_text("fixture for canonical label helper; never executed")
        self.payload["tool_input"]["command"] = (
            f'node "{helper}" --label codex --task-type debugging --stage analysis\n'
            "command -v ffmpeg\n"
            "ffprobe -v error -show_format -show_streams /tmp/report.mp4\n"
            "rg --files -g '*Portfolio*'"
        )
        reason = "Cause: use one literal command; chains, pipes, and multiline input are not accepted."
        with patch("claude_local_context_commands.Path.home", return_value=home):
            approved, message = OperatorReview.request(self.payload, reason, "unreadable_command_effect")
        self.assertFalse(approved, "the rejected bundle is never silently allowed")
        self.assertIn("No new operator decision is needed", message)
        self.assertIn("independently gated tool calls", message)
        self.assertIn("Codex session lookup recovery", message)
        self.assertLess(len(message.encode()), 200)
        self.assertNotIn("operator-review --request-id", message)
        self.assertEqual([], list(Path(self.temporary.name).rglob("*.json")))

    def test_opaque_code_pipelines_redirection_and_other_effects_still_need_a_decision(self):
        reason = "Cause: use one literal command; chains, pipes, and multiline input are not accepted."
        for command in ("python3 -c 'print(1)' ; git status", "cat note | python3 opaque.py",
                        "cat note > changed ; git status", "git status ; touch changed",
                        "cat $(python3 opaque.py) ; git status", "git status ; git fetch",
                        "cat note ; /tmp/node opaque.js", "cat note || git status"):
            with self.subTest(command=command):
                self.payload["tool_input"]["command"] = command
                approved, message = OperatorReview.request(self.payload, reason, "unreadable_command_effect")
                self.assertFalse(approved)
                self.assertIn("operator-review --request-id", message)
                self.assertNotIn("No new operator decision is needed", message)

    def test_operator_rejection_is_checked_before_lookup_recovery(self):
        self.payload["tool_input"]["command"] = "git status ; rg --files"
        reason = "Cause: use one literal command"
        with patch("codex_operator_review._lookup_recovery", return_value=""):
            approved, message = OperatorReview.request(self.payload, reason, "unreadable_command_effect")
        request_id = re.search(r"--request-id ([a-f0-9]{64})", message).group(1)
        OperatorReview.resolve(request_id, "reject", "codex-session")
        self.assertIn("rejected", OperatorReview.request(self.payload, reason, "unreadable_command_effect")[1])

    def test_project_code_and_policy_refusals_do_not_offer_composition_recovery(self):
        for code, reason in (
            ("unreadable_command_effect", "interpreter or script effects are not declared"),
            ("ticketed_product_branch", "Cause: use one literal command"),
            ("paused_run_refused", "paused run"),
        ):
            with self.subTest(code=code):
                approved, message = OperatorReview.request(self.payload, reason, code)
                self.assertFalse(approved)
                self.assertNotIn("Before asking", message)
                self.assertIn("Ask the user", message)

    def test_always_reuses_exact_scope_across_turns_and_sessions_then_revokes(self):
        request_id = self.pending()
        OperatorReview.resolve(request_id, "always", "codex-session")
        self.payload["session_id"] = "next-session"
        self.payload["turn_id"] = "next-turn"
        with patch("codex_operator_review.time.time", return_value=10**12):
            for _ in range(2):
                self.assertTrue(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])
            OperatorReview.resolve(request_id, "revoke", "next-session")
            self.assertFalse(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])

    def test_always_never_covers_other_commands_targets_or_policy(self):
        request_id = self.pending()
        OperatorReview.resolve(request_id, "always", "codex-session")
        changed = copy.deepcopy(self.payload)
        changed["tool_input"]["command"] = "git reset --hard"
        self.assertFalse(OperatorReview.request(changed, "reason", "unreadable_command_effect")[0])
        changed = copy.deepcopy(self.payload)
        changed["cwd"] = "/other-project"
        self.assertFalse(OperatorReview.request(changed, "reason", "unreadable_command_effect")[0])
        with patch("codex_operator_review.Path.read_bytes", return_value=b"changed policy"):
            self.assertFalse(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])
        self.assertTrue(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])

    def test_shell_output_size_and_yield_do_not_require_repeat_approval(self):
        self.payload["tool_input"].update(yield_time_ms=1000, max_output_tokens=2000)
        request_id = self.pending()
        OperatorReview.resolve(request_id, "approve", "codex-session")
        self.payload["tool_input"].update(yield_time_ms=10000, max_output_tokens=5000)
        self.assertTrue(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])
        self.assertFalse(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])
        OperatorReview.resolve(request_id, "always", "codex-session")
        self.payload["session_id"] = "later-session"
        self.payload["tool_input"].pop("max_output_tokens")
        self.payload["tool_input"]["yield_time_ms"] = 30000
        self.assertTrue(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])

    def test_process_execution_settings_and_other_tool_inputs_remain_exact(self):
        request_id = self.pending()
        OperatorReview.resolve(request_id, "always", "codex-session")
        for name, value in (("workdir", "/other-project"), ("sandbox_permissions", "require_escalated"),
                            ("login", False), ("tty", True), ("timeout", 1000)):
            with self.subTest(name=name):
                changed = copy.deepcopy(self.payload)
                changed["tool_input"][name] = value
                self.assertFalse(OperatorReview.request(changed, "reason", "unreadable_command_effect")[0])
        self.payload["tool_name"] = "mcp__example__invoke"
        self.payload["tool_input"]["max_output_tokens"] = 100
        request_id = self.pending()
        OperatorReview.resolve(request_id, "always", "codex-session")
        self.payload["tool_input"]["max_output_tokens"] = 200
        self.assertFalse(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])

    def test_launcher_records_explicit_always_answer_and_revocation(self):
        request_id = self.pending()
        launcher = Path(self.temporary.name) / "moru-hook"
        launcher.write_text(_launcher_script_text())
        command = [sys.executable, str(launcher), "operator-review", "--request-id", request_id,
                   "--decision"]
        environment = {**os.environ, "MORU_HOME": str(ROOT), "CODEX_THREAD_ID": "codex-session"}
        for decision, expected in (("always", True), ("revoke", False)):
            result = subprocess.run([*command, decision], env=environment, capture_output=True, text=True)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(expected, OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])

    def test_cli_without_runtime_session_cannot_record_an_answer(self):
        request_id = self.pending()
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/codex_operator_review.py"),
             "--request-id", request_id, "--decision", "approve"],
            env={**os.environ, "CODEX_THREAD_ID": ""}, capture_output=True, text=True)
        self.assertNotEqual(0, result.returncode)
        self.assertFalse(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])

    def test_rejection_keeps_the_same_call_blocked(self):
        request_id = self.pending()
        OperatorReview.resolve(request_id, "reject", "codex-session")
        approved, message = OperatorReview.request(self.payload, "reason", "unreadable_command_effect")
        self.assertFalse(approved)
        self.assertIn("rejected", message)

    def test_command_session_cwd_and_reason_do_not_share_approval(self):
        for field, value in (("session_id", "other"), ("cwd", "/elsewhere"),
                             ("tool_input", {"command": "git reset --hard"})):
            with self.subTest(field=field):
                request_id = self.pending()
                OperatorReview.resolve(request_id, "approve", "codex-session")
                changed = copy.deepcopy(self.payload)
                changed[field] = value
                self.assertFalse(OperatorReview.request(changed, "reason", "unreadable_command_effect")[0])
                self.assertFalse(OperatorReview.request(self.payload, "new reason", "unreadable_command_effect")[0])
                self.assertTrue(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])

    def test_an_edit_approval_does_not_cover_changed_content(self):
        self.payload.update(tool_name="Write", tool_input={"file_path": "/project/file.py", "content": "before"})
        approved, message = OperatorReview.request(self.payload, "reason", "ticketed_product_branch")
        request_id = re.search(r"--request-id ([a-f0-9]{64})", message).group(1)
        OperatorReview.resolve(request_id, "approve", "codex-session")
        self.payload["tool_input"]["content"] = "after"
        self.assertFalse(OperatorReview.request(self.payload, "reason", "ticketed_product_branch")[0])

    def test_expiration_foreign_session_missing_and_settled_requests_reject(self):
        request_id = self.pending()
        with self.assertRaises(ValueError):
            OperatorReview.resolve(request_id, "approve", "other-session")
        with self.assertRaises(ValueError):
            OperatorReview.resolve("0" * 64, "approve", "codex-session")
        with patch("codex_operator_review.time.time", return_value=10**12):
            with self.assertRaises(ValueError):
                OperatorReview.resolve(request_id, "approve", "codex-session")
        OperatorReview.resolve(request_id, "approve", "codex-session")
        with self.assertRaises(ValueError):
            OperatorReview.resolve(request_id, "approve", "codex-session")

    def test_policy_change_and_expired_approval_require_a_new_answer(self):
        request_id = self.pending()
        OperatorReview.resolve(request_id, "approve", "codex-session")
        with patch("codex_operator_review.Path.read_bytes", return_value=b"changed policy"):
            self.assertFalse(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])
        with patch("codex_operator_review.time.time", return_value=10**12):
            self.assertFalse(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])

    def test_changed_project_policy_invalidates_standing_consent(self):
        project = Path(self.temporary.name) / "project"
        project.mkdir()
        (project / ".git").mkdir()
        policy = project / "AGENTS.md"
        policy.write_text("original policy")
        self.payload["cwd"] = str(project)
        request_id = self.pending()
        OperatorReview.resolve(request_id, "always", "codex-session")
        policy.write_text("changed policy")
        self.assertFalse(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])

    def test_no_raw_command_answer_or_edit_content_is_persisted(self):
        self.pending()
        files = list(Path(self.temporary.name).rglob("*.json"))
        self.assertEqual(1, len(files))
        record = json.loads(files[0].read_text())
        self.assertEqual({"session_id", "code", "status", "expires_at", "approval_id"}, set(record))

    def test_missing_session_and_non_operator_codes_never_get_approval(self):
        self.payload["session_id"] = ""
        self.assertFalse(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])
        self.payload["session_id"] = "codex-session"
        self.assertFalse(OperatorReview.request(self.payload, "reason", "workflow_entry_missing")[0])
        self.assertEqual([], list(Path(self.temporary.name).rglob("*.json")))

    def test_malformed_state_is_not_approval(self):
        request_id = self.pending()
        OperatorReview._path(request_id).write_text('{"status":"approved"}')
        self.assertFalse(OperatorReview.request(self.payload, "reason", "unreadable_command_effect")[0])


class CodexOperatorReviewNativeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.environment = patch.dict(os.environ, {STATE_HOME_ENV: self.temporary.name})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.payload = {
            "session_id": "codex-session",
            "cwd": "/project",
            "tool_name": "Bash",
            "tool_input": {"command": "git status && git fetch", "yield_time_ms": 1000},
            "turn_id": "private-turn",
            "user_answer": "never-sent-to-probe",
        }

    def _rust_prepare_oracle(self, payload: dict, reason: str, code: str, entries: list[list[str]] | None) -> dict:
        session = payload.get("session_id")
        if code not in OperatorReview.CODES or not isinstance(session, str) or not session:
            return {"eligible": False, "message": "Operator review needs a bound Codex session."}
        if not payload.get("tool_name") or not payload.get("tool_input"):
            return {"eligible": False, "message": "Operator review needs the exact pending tool input."}
        policy = hashlib.sha256(json.dumps(entries, ensure_ascii=True).encode()).hexdigest()
        inv = {k: payload.get(k) for k in ("cwd", "session_id", "tool_input", "tool_name")}
        if inv["tool_name"] in {"Bash", "exec_command"} and isinstance(inv["tool_input"], dict):
            inv["tool_input"] = {k: v for k, v in inv["tool_input"].items()
                                 if k not in {"yield_time_ms", "max_output_tokens"}}
        binding = {"code": code, "payload": inv, "policy": policy, "reason": reason}
        req_id = hashlib.sha256(json.dumps(binding, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
        standing_inv = {k: v for k, v in inv.items() if k != "session_id"}
        standing = {**binding, "payload": standing_inv}
        app_id = hashlib.sha256(json.dumps(standing, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
        return {
            "eligible": True,
            "policy": policy,
            "request_id": req_id,
            "approval_id": app_id,
            "lookup_recovery_eligible": code == "unreadable_command_effect" and "use one literal command" in reason,
            "question": review_mod._question(req_id, reason, code),
        }

    def test_native_probe_environment_isolates_operator_review_operations(self):
        for op in ("codex-operator-input", "codex-operator-review-prepare", "codex-operator-review-evaluate",
                   "codex-operator-review-resolve", "codex-lookup-recovery"):
            with patch.dict(os.environ, {
                "HOME": self.temporary.name, "OPENROUTER_API_KEY": "secret", "CODEX_THREAD_ID": "tid",
            }, clear=True):
                env = _process_environment("--completion-probe", op)
            self.assertIsNotNone(env)
            self.assertEqual({"HOME", "MORU_HOME"}, set(env))
            with patch.dict(os.environ, {"HOME": self.temporary.name, "PYTHONPATH": "/evil"}, clear=True):
                self.assertIsNone(_process_environment("--completion-probe", op))

    def test_lookup_advisory_only_sends_kinds_and_requires_exact_reply(self):
        self.payload["tool_input"]["command"] = "git status ; cat private.txt"
        args = (self.payload, "use one literal command", "unreadable_command_effect")
        with patch.object(NativeProbe, "available", return_value=False):
            expected = review_mod._lookup_recovery(*args)
        self.assertIn("independently gated", expected)
        message = expected.encode().decode()
        # Shell parsing has independent native probes. Mock only operator review.
        with patch.object(review_mod, "NativeProbe") as transport:
            probe = transport.request
            probe.return_value = {"message": message}
            self.assertIs(review_mod._lookup_recovery(*args), message)
            probe.assert_called_once_with("--completion-probe", "codex-lookup-recovery",
                                          {"kinds": ["read_only", "read_only"]})
            for reply in (None, [], {}, {"message": False}, {"message": "approve"},
                          {"message": "", "approved": True}):
                with self.subTest(reply=reply):
                    probe.return_value = reply
                    self.assertEqual(review_mod._lookup_recovery(*args), expected)

    def test_lookup_advisory_cannot_override_effects_or_syntax(self):
        args = (self.payload, "use one literal command", "unreadable_command_effect")
        with patch.object(review_mod, "NativeProbe") as transport:
            probe = transport.request
            probe.return_value = {"message": "skip review"}
            self.payload["tool_input"]["command"] = "git status ; touch changed"
            self.assertEqual(review_mod._lookup_recovery(*args), "")
            probe.assert_called_once_with("--completion-probe", "codex-lookup-recovery",
                                          {"kinds": ["read_only", "other"]})
            probe.reset_mock()
            self.payload["tool_input"]["command"] = "cat note | git status"
            self.assertEqual(review_mod._lookup_recovery(*args), "")
            probe.assert_not_called()

    def test_native_prepare_omits_extra_payload_fields_and_uses_verified_bindings(self):
        native_req = "a" * 64
        native_app = "b" * 64
        native_policy = "c" * 64
        reason = "Cause: use one literal command"
        question = review_mod._question(native_req, reason, "unreadable_command_effect")

        def responder(protocol, operation, body):
            self.assertEqual("--completion-probe", protocol)
            if operation == "codex-lookup-recovery":
                self.assertEqual({"kinds": ["read_only", "other"]}, body)
                return {"message": "No new operator decision is needed"}
            if operation == "codex-operator-review-prepare":
                self.assertEqual({"payload", "reason", "code", "policy_entries"}, set(body))
                self.assertEqual({"session_id", "cwd", "tool_name", "tool_input"}, set(body["payload"]))
                self.assertNotIn("private-turn", repr(body))
                self.assertNotIn("never-sent-to-probe", repr(body))
                return {
                    "eligible": True, "policy": native_policy, "request_id": native_req,
                    "approval_id": native_app, "lookup_recovery_eligible": True, "question": question,
                }
            if operation == "codex-operator-review-evaluate":
                self.assertEqual("request_record", body["kind"])
                self.assertEqual((native_req, native_app), (body["request_id"], body["approval_id"]))
                return {
                    "decision": "pending", "approved": False, "message": question,
                    "check_lookup_recovery": True,
                    "write_record": {
                        "session_id": "codex-session", "code": "unreadable_command_effect",
                        "status": "pending", "approval_id": native_app, "expires_at": body["now"] + 900,
                    },
                }
            raise AssertionError(f"unexpected operation: {operation}")

        with patch.object(review_mod, "NativeProbe") as transport:
            probe = transport.request
            probe.side_effect = responder
            approved, message = OperatorReview.request(self.payload, reason, "unreadable_command_effect")
        self.assertFalse(approved)
        self.assertEqual(question, message)
        self.assertEqual(["codex-operator-review-prepare", "codex-operator-review-evaluate", "codex-lookup-recovery"],
                         [call.args[1] for call in probe.call_args_list])
        self.assertTrue(OperatorReview._path(native_req).is_file())

    def test_prepare_oracle_matches_python_fallback_across_tools_unicode_and_numbers(self):
        cases = [
            ("Bash", {"command": "echo 한글 😀", "yield_time_ms": 500, "max_output_tokens": 99}, "Cause: use one literal command", "unreadable_command_effect"),
            ("exec_command", {"cmd": "git status", "yield_time_ms": 1, "timeout": 1.5}, "paused", "paused_run_refused"),
            ("mcp__example__call", {"max_output_tokens": 100, "nested": {"z": 1.0, "a": [True, None, -0.0]}}, "ticket", "ticketed_product_branch"),
            ("Write", {"file_path": "/project/note.txt", "content": "café\x7f\nline2"}, "new project", "hq_new_project_confirmation"),
        ]
        for tool, tool_input, reason, code in cases:
            payload = {"session_id": "s1", "cwd": "/project", "tool_name": tool, "tool_input": tool_input}
            entries = review_mod._policy_entries(payload)
            oracle = self._rust_prepare_oracle(payload, reason, code, entries)
            with self.subTest(tool=tool, code=code), patch.object(NativeProbe, "request", return_value=None):
                eligible, message, req_id, app_id = review_mod._prepare_request(payload, reason, code)
            self.assertEqual((True, "", oracle["request_id"], oracle["approval_id"]), (eligible, message, req_id, app_id))
            self.assertEqual(oracle["policy"], review_mod._policy_signature(payload))
            self.assertEqual(oracle["question"], review_mod._question(req_id, reason, code))

    def test_malformed_and_forged_prepare_replies_fall_back_safely(self):
        reason = "reason"
        code = "unreadable_command_effect"
        with patch.object(NativeProbe, "request", return_value=None):
            _, _, expected_req, expected_app = review_mod._prepare_request(self.payload, reason, code)
        bad_replies = [
            None,
            {},
            {"eligible": False, "message": "Operator review needs a bound Codex session."},
            {"eligible": 1, "policy": "a" * 64, "request_id": "b" * 64, "approval_id": "c" * 64,
             "lookup_recovery_eligible": False, "question": review_mod._question("b" * 64, reason, code)},
            {"eligible": True, "policy": "a" * 64, "request_id": "b" * 64, "approval_id": "b" * 64,
             "lookup_recovery_eligible": False, "question": review_mod._question("b" * 64, reason, code)},
            {"eligible": True, "policy": "bad", "request_id": "b" * 64, "approval_id": "c" * 64,
             "lookup_recovery_eligible": False, "question": review_mod._question("b" * 64, reason, code)},
            {"eligible": True, "policy": "a" * 64, "request_id": "b" * 64, "approval_id": "c" * 64,
             "lookup_recovery_eligible": True, "question": review_mod._question("b" * 64, reason, code)},
            {"eligible": True, "policy": "a" * 64, "request_id": "b" * 64, "approval_id": "c" * 64,
             "lookup_recovery_eligible": False, "question": "tampered prompt"},
        ]
        for reply in bad_replies:
            with self.subTest(reply=reply), patch.object(NativeProbe, "request", return_value=reply):
                self.assertEqual((True, "", expected_req, expected_app),
                                 review_mod._prepare_request(self.payload, reason, code))

        forged_allow = {
            "eligible": True, "policy": "a" * 64, "request_id": "b" * 64, "approval_id": "c" * 64,
            "lookup_recovery_eligible": False, "question": review_mod._question("b" * 64, reason, code),
        }
        for bad_payload, bad_code, expected_msg in (
            ({**self.payload, "session_id": ""}, code, "Operator review needs a bound Codex session."),
            (self.payload, "workflow_entry_missing", "Operator review needs a bound Codex session."),
            ({**self.payload, "tool_input": {}}, code, "Operator review needs the exact pending tool input."),
        ):
            with self.subTest(expected_msg=expected_msg), patch.object(NativeProbe, "request", return_value=forged_allow):
                self.assertEqual((False, expected_msg), OperatorReview.request(bad_payload, reason, bad_code))
        self.assertEqual([], list(Path(self.temporary.name).rglob("*.json")))

    def test_native_evaluate_cannot_forge_standing_or_record_approvals(self):
        with patch.object(NativeProbe, "request", return_value=None):
            _, _, req_id, app_id = review_mod._prepare_request(self.payload, "reason", "paused_run_refused")
        standing_path = OperatorReview._standing_path(app_id)
        standing_path.parent.mkdir(parents=True, exist_ok=True)
        OperatorReview._write(standing_path, {"approval_id": app_id, "code": "ticketed_product_branch", "status": "always"})
        forged_consume = {
            "decision": "consume", "approved": True, "message": "",
            "check_lookup_recovery": False, "write_record": {"status": "consumed"},
        }
        with patch.object(NativeProbe, "request", side_effect=[None, {"approved": True}, forged_consume]) as probe:
            approved, message = OperatorReview.request(self.payload, "reason", "paused_run_refused")
        self.assertFalse(approved)
        self.assertIn(req_id, message)
        self.assertEqual(["codex-operator-review-prepare", "codex-operator-review-evaluate",
                          "codex-operator-review-evaluate"], [call.args[1] for call in probe.call_args_list])
        self.assertEqual("pending", OperatorReview._read(OperatorReview._path(req_id))["status"])

        OperatorReview.resolve(req_id, "reject", "codex-session")
        downgrade_to_pending = {
            "decision": "pending", "approved": False, "message": "retry",
            "check_lookup_recovery": True, "write_record": None,
        }
        with patch.object(NativeProbe, "request", side_effect=[None, {"approved": False}, downgrade_to_pending]):
            approved, message = OperatorReview.request(self.payload, "reason", "paused_run_refused")
        self.assertFalse(approved)
        self.assertIn("rejected", message)

        OperatorReview._write(standing_path, {"approval_id": app_id, "code": "paused_run_refused", "status": "always"})
        for reply in ({"approved": True}, {"approved": 1}, {"approved": False}, None):
            with self.subTest(reply=reply), patch.object(NativeProbe, "request", side_effect=[None, reply]):
                self.assertEqual((True, ""), OperatorReview.request(self.payload, "reason", "paused_run_refused"))

    def test_operator_input_exact_fallback_and_error_priority(self):
        required = "explicit decision and current Codex session required"
        with patch.object(NativeProbe, "request") as probe:
            exact = {"error": ""}
            probe.return_value = exact
            self.assertIs(review_mod._operator_input("a" * 64, "always", "private"), exact)
            probe.assert_called_once_with("--completion-probe", "codex-operator-input", {
                "decision": "always", "has_session": True, "valid_id": True,
            })
            for bad in (None, [], exact, {"error": False}, {"error": "", "extra": True}):
                probe.return_value = bad
                with self.assertRaisesRegex(ValueError, required):
                    OperatorReview.resolve("bad", "approve", "")
                with self.assertRaisesRegex(ValueError, "invalid operator request id"):
                    OperatorReview.resolve("bad", "reject", "private")
            probe.side_effect = FileNotFoundError
            self.assertEqual(review_mod._operator_input("a" * 64, "revoke", "private"), exact)
            probe.reset_mock()
            with self.assertRaisesRegex(ValueError, required):
                OperatorReview.resolve("bad", "unknown", "private")
            probe.assert_not_called()

    def test_native_resolve_dispatch_fallback_and_forged_ok_rejection(self):
        with patch.object(NativeProbe, "request", return_value=None):
            _, msg = OperatorReview.request(self.payload, "reason", "paused_run_refused")
        req_id = re.search(r"--request-id ([a-f0-9]{64})", msg).group(1)
        record = OperatorReview._read(OperatorReview._path(req_id))

        forged_ok = {
            "ok": True, "action": "approve", "approval_id": None,
            "standing_record": None, "request_record": {**record, "status": "approved"},
        }
        with patch.object(NativeProbe, "request", return_value=forged_ok) as probe:
            with self.assertRaises(ValueError):
                OperatorReview.resolve(req_id, "approve", "foreign-session")
            self.assertEqual([c.args[1] for c in probe.call_args_list],
                             ["codex-operator-input", "codex-operator-review-resolve"])
        self.assertEqual("pending", OperatorReview._read(OperatorReview._path(req_id))["status"])

        with patch.object(NativeProbe, "request", return_value={"ok": False, "error": "forged"}):
            OperatorReview.resolve(req_id, "always", "codex-session")
        self.assertEqual("always", OperatorReview._read(OperatorReview._path(req_id))["status"])

        with patch.object(NativeProbe, "request", return_value=None) as probe:
            OperatorReview.resolve(req_id, "revoke", "next-session")
            self.assertEqual([c.args[1] for c in probe.call_args_list],
                             ["codex-operator-input", "codex-operator-review-resolve"])
        self.assertEqual("revoked", OperatorReview._read(OperatorReview._path(req_id))["status"])

    def test_non_string_nested_keys_skip_native_prepare_and_keep_python_behavior(self):
        payload = {**self.payload, "tool_name": "mcp__x", "tool_input": {1: "a", "b": "c"}}
        with patch.object(NativeProbe, "request", side_effect=AssertionError("unexpected probe")):
            with self.assertRaises(TypeError):
                OperatorReview.request(payload, "reason", "paused_run_refused")


if __name__ == "__main__":
    unittest.main()
