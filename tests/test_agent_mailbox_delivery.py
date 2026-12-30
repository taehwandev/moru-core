from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agent_mailbox_hook as hook
from agent_mailbox import AgentMailbox
from agent_mailbox_delivery import LEASE_SECONDS, SessionDelivery, pending_hq_results
from agent_mailbox_reference import ReferenceMailboxStore


class SessionDeliveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project"
        (self.project / ".git").mkdir(parents=True)
        environment = patch.dict(os.environ, {"MORU_STATE_HOME": str(self.root / "state")})
        environment.start()
        self.addCleanup(environment.stop)
        self.now = datetime.now(timezone.utc)
        self.store = ReferenceMailboxStore(self.project, clock=lambda: self.now)
        self.guidance = self.root / "guidance.md"
        self.guidance.write_text("## Live Session Continuity\n\nKeep passed checks.\n\n## Other\n")
        source = patch.object(hook, "_CONTINUITY_SOURCE", self.guidance, create=True)
        source.start()
        self.addCleanup(source.stop)

    def send(self, body="Reference only."):
        return self.store.enqueue(sender="codex", recipient="claude", kind="task",
                                  body=body, ttl_seconds=24 * 60 * 60)

    def delivery(self, session):
        return SessionDelivery(self.project, "claude", session, clock=lambda: self.now)

    def ids(self, packets):
        return [packet["message_id"] for packet in packets]

    def _assert_reference_delivery(self, store, cwd):
        payload = {"cwd": str(cwd), "session_id": "path-check"}
        packet = store.enqueue(sender="codex", recipient="claude", kind="task",
                               body="Path-bound reference", ttl_seconds=3600)
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(0, hook.deliver(payload, "claude"))
        self.assertIn(packet["message_id"], output.getvalue())
        self.assertEqual(0, store.status("claude")["acked"])
        self.assertEqual(0, hook.acknowledge(payload, "claude"))
        self.assertEqual(1, store.status("claude")["acked"])
        self.assertEqual(0, store.status("claude")["pending"])

    def test_reference_delivery_resolves_relative_link_before_parent(self):
        (self.project / "child").mkdir()
        link = self.root / "alias"
        link.symlink_to("project/child", target_is_directory=True)
        self._assert_reference_delivery(self.store, link / "..")

    def test_reference_delivery_preserves_payload_directory_casing(self):
        alias = self.project.with_name(self.project.name.upper())
        if not alias.is_dir() or not alias.samefile(self.project):
            self.skipTest("filesystem is case sensitive")
        (self.project / ".git/objects").mkdir()
        (self.project / ".git/HEAD").write_text("ref: refs/heads/main\n")
        store = ReferenceMailboxStore(alias)
        original = ReferenceMailboxStore(self.project)
        self.assertNotEqual(original.root, store.root)
        self._assert_reference_delivery(store, alias)
        self.assertEqual(0, original.status("claude")["acked"])

    def test_blank_delivery_forms_keep_the_last_request_and_warm_receipt(self):
        from claude_pretool_auto_start import current_request
        for runtime in ("claude", "codex"):
            session = f"quiet-{runtime}"
            payload = {"cwd": str(self.project), "session_id": session, "prompt": "Synthetic request"}
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(0, hook.deliver(payload, runtime))
            self.assertIn("Keep passed checks.", out.getvalue())
            forms = (["deliver", "--runtime", runtime], ["--runtime", runtime, "deliver"],
                     ["deliver", f"--runtime={runtime}"], [f"--runtime={runtime}", "deliver"])
            for form, value in zip(forms, (None, "", " \t\n", "\u3000\x1c")):
                blank = dict(payload, prompt=value, user_prompt=value, userPrompt=value)
                with (self.subTest(form=form), patch.object(sys, "argv", ["mailbox-hook", *form]),
                      patch.object(sys, "stdin", io.StringIO(json.dumps(blank))),
                      redirect_stdout(io.StringIO()) as out):
                    self.assertEqual(0, hook.main())
                    self.assertEqual("", out.getvalue())
                    self.assertEqual(payload["prompt"], current_request(session))

    def test_queue_metadata_never_hides_mail_or_orphan_lease_cleanup(self):
        payload = {"cwd": str(self.project), "session_id": "metadata"}
        local = self.project / ".moru/agent-mailbox"
        run = local / "runs" / ("b" * 32)
        queues = [run / "inbox/claude", local / "leases/claude",
                  self.store.root / "inbox/claude", self.store.root / "leases/claude"]
        for queue in queues:
            queue.mkdir(parents=True)
            (queue / ".DS_Store").write_bytes(b"metadata")
        with redirect_stdout(io.StringIO()):
            hook.deliver(payload, "claude")
        with redirect_stdout(io.StringIO()) as out:
            hook.deliver(payload, "claude")
        self.assertEqual("", out.getvalue())
        self.assertEqual([], pending_hq_results(self.project, "claude", "session"))
        orphan = queues[-1] / ".orphan.json"
        orphan.write_text("{}")
        hook.acknowledge(payload, "claude")
        self.assertFalse(orphan.exists())
        (queues[0] / ".bad.json").write_text("{")
        packet = self.send()
        with redirect_stdout(io.StringIO()) as out:
            hook.deliver(payload, "claude")
        self.assertIn(packet["message_id"], out.getvalue())
        self.assertTrue((run / "rejected/claude/.bad.json").is_file())
        hook.acknowledge(payload, "claude")
        self.assertEqual(1, self.store.status("claude")["acked"])
        for queue in queues:
            self.assertEqual(b"metadata", (queue / ".DS_Store").read_bytes())

    def test_warm_session_delivers_from_run_inbox_before_acknowledgement(self):
        from agent_mailbox_store import MailboxStore
        payload = {"cwd": str(self.project), "session_id": "warm"}
        with redirect_stdout(io.StringIO()):
            hook.deliver(payload, "claude")
        evidence = self.project / ".moru/runs" / ("b" * 32) / "preflight.json"
        evidence.parent.mkdir(parents=True)
        evidence.write_text("{}")
        store = MailboxStore(self.project, evidence_path=evidence)
        packet = store.enqueue(sender="codex", recipient="claude", kind="review",
                               body="Run inbox only", ttl_seconds=3600)
        inbox = store.root / "runs" / packet["source_run_id"] / "inbox/claude"
        self.assertFalse((store.root / "inbox/claude").exists())
        self.assertFalse(store.lease_dir("claude").exists())
        self.assertTrue((store.root / ".mailbox.lock").exists())
        with redirect_stdout(io.StringIO()) as out:
            hook.deliver(payload, "claude")
        self.assertIn(packet["message_id"], out.getvalue())
        self.assertTrue((inbox / (packet["message_id"] + ".json")).is_file())
        hook.acknowledge(payload, "claude")
        self.assertEqual(store.status("claude")["acked"], 1)
        with redirect_stdout(io.StringIO()) as out:
            hook.deliver(payload, "claude")
        self.assertEqual(out.getvalue(), "")

    def test_rejected_claude_turn_retains_mail_until_recovery(self):
        import time
        config = self.root / "claude"
        transcript = config / "projects" / "key" / "native.jsonl"
        transcript.parent.mkdir(parents=True)
        payload = {"session_id": "native", "cwd": str(self.project), "transcript_path": str(transcript)}
        hq = self.project / ".moru" / "hq"
        hq.mkdir(parents=True)
        (hq / "owner.json").write_text(json.dumps({"schema": 1, "state": "running", "kind": "leader",
                                                   "sessionId": "desktop", "runtime": "claude"}))

        def submit():
            with redirect_stdout(io.StringIO()) as out:
                hook.deliver(payload, "claude")
            return out.getvalue()

        with patch.dict(os.environ, {"MORU_SESSION_ID": "desktop", "CLAUDE_CONFIG_DIR": str(config)}):
            self.send("unread")
            self.assertIn("unread", submit())
            reset = int(time.time()) + 3600
            row = {"type": "assistant", "sessionId": "native", "error": "rate_limit", "isApiErrorMessage": True,
                   "quotaLimits": {"status": "rejected", "resetsAt": reset}, "timestamp": self.now.isoformat()}
            transcript.write_text(json.dumps(row) + '\n{"type":"user"}\n')
            hook.acknowledge(payload, "claude")
            self.send("queued")
            for _ in range(2):
                self.assertEqual("", submit())
                self.assertEqual("", hook.deliver_targeted_for_stop(payload, "claude"))
            self.assertEqual(2, self.store.status("claude")["pending"])
            self.assertEqual({"schema": 1, "runtime": "claude", "sessionId": "desktop", "resumeAt": reset * 1000},
                             json.loads((hq / "leader-limit.json").read_text()))
            with patch("time.time", return_value=reset + 1):
                resumed = submit()
                self.assertIn("unread", resumed)
                self.assertIn("queued", resumed)
            transcript.write_text(json.dumps({"sessionId": "native", "type": "assistant"}))
            hook.acknowledge({**payload, "hook_event_name": "Stop"}, "claude")
            self.assertEqual(0, self.store.status("claude")["pending"])
            self.assertEqual(0, json.loads((hq / "leader-limit.json").read_text())["resumeAt"])

    def leader_payload(self):
        hq = self.project / ".moru/hq"
        hq.mkdir(parents=True)
        (hq / "owner.json").write_text(json.dumps({
            "schema": 1, "state": "running", "kind": "leader", "sessionId": "desktop", "runtime": "claude",
        }))
        env = patch.dict(os.environ, {"MORU_SESSION_ID": "desktop"})
        env.start()
        self.addCleanup(env.stop)
        return {"session_id": "native", "cwd": str(self.project)}

    def test_leader_rejection_survives_missing_transcript_without_sliding_reset(self):
        from agent_leader_quota import rejected_until
        payload = self.leader_payload()
        marker = self.project / ".moru/hq/leader-limit.json"
        now = int(self.now.timestamp())
        reset = now + 3600
        failure = dict(payload, hook_event_name="StopFailure", error="rate_limit",
                       quotaLimits={"resetsAt": reset})
        self.send("still pending")
        self.assertEqual(reset, rejected_until(failure, "claude"))
        with patch("time.time", return_value=now + 10):
            with redirect_stdout(io.StringIO()) as out:
                hook.deliver(payload, "claude")
            self.assertEqual("", out.getvalue())
            hook.acknowledge(dict(payload, hook_event_name="Stop"), "claude")
            self.assertEqual(reset * 1000, json.loads(marker.read_text())["resumeAt"])
            self.assertEqual(1, self.store.status("claude")["pending"])
            self.assertEqual(0, rejected_until(dict(payload, agent_id="worker"), "claude"))
            self.assertEqual(0, rejected_until(payload, "agy"))
            with patch.dict(os.environ, {"MORU_SESSION_ID": "other"}):
                self.assertEqual(0, rejected_until(payload, "claude"))
        with patch("time.time", return_value=reset + 1):
            with redirect_stdout(io.StringIO()) as out:
                hook.deliver(dict(payload, hook_event_name="UserPromptSubmit"), "claude")
            self.assertIn("still pending", out.getvalue())
            hook.acknowledge(dict(payload, hook_event_name="Stop"), "claude")
            self.assertEqual(0, self.store.status("claude")["pending"])

    def test_undated_rejection_does_not_renew_on_every_read(self):
        from agent_leader_quota import rejected_until
        payload = self.leader_payload()
        row = {"isApiErrorMessage": True, "error": "rate_limit"}
        with patch("agent_leader_quota._last_assistant", return_value=row):
            for now in (1000, 1200, 2000):
                with patch("time.time", return_value=now):
                    self.assertEqual(1900, rejected_until(payload, "claude"))
            with patch("time.time", return_value=2000):
                self.assertEqual(2900, rejected_until(dict(payload, error="rate_limit"), "claude"))

    def test_claude_quota_orders_saved_and_provider_signals(self):
        from agent_leader_quota import rejected_until
        payload = dict(self.leader_payload(), hook_event_name="Stop")
        reset = int(self.now.timestamp()) + 3600
        direct = dict(payload, hook_event_name="StopFailure", error="rate_limit", quotaLimits={"resetsAt": reset})
        old = {"timestamp": (self.now - timedelta(minutes=2)).isoformat()}
        fresh = {"timestamp": (self.now + timedelta(minutes=2)).isoformat()}
        self.assertEqual(reset, rejected_until(direct, "claude"))
        rejected_until(direct, "agy")
        for row in (old, dict(old, error="rate_limit", isApiErrorMessage=True, quotaLimits={"resetsAt": reset - 600})):
            with patch("agent_leader_quota._last_assistant", return_value=row):
                self.assertEqual(reset, rejected_until(payload, "claude"))
        with patch("agent_leader_quota._last_assistant", return_value=fresh):
            self.assertEqual(0, rejected_until(payload, "claude"))
        with patch("time.time", return_value=reset + 1):
            self.assertEqual(reset, rejected_until(direct, "claude"))
            prompt = dict(payload, hook_event_name="UserPromptSubmit")
            self.assertEqual(reset, rejected_until(prompt, "claude"))
            self.assertEqual(0, rejected_until(prompt, "claude"))

    def test_quota_marker_requires_a_live_leader_and_provider_evidence(self):
        from agent_leader_quota import rejected_until
        hq = self.project / ".moru" / "hq"
        hq.mkdir(parents=True)
        (hq / "owner.json").write_text(json.dumps({"schema": 1, "state": "running", "kind": "leader",
                                                   "sessionId": "owner", "runtime": "claude"}))
        payload = {"session_id": "native", "cwd": str(self.project), "prompt": "You've hit your 5-hour limit"}
        with patch.dict(os.environ, {"MORU_SESSION_ID": "other"}):
            self.assertEqual(0, rejected_until(payload, "claude"))
            self.assertGreater(rejected_until({**payload, "error": "rate_limit"}, "claude"), 0)
            self.assertFalse((hq / "leader-limit.json").exists())

    def test_stop_failure_cannot_ack_or_enter_the_continuation_gate(self):
        import claude_stop_gate as gate
        payload = {"hook_event_name": "StopFailure", "session_id": "n", "cwd": str(self.project),
                   "error": "rate_limit"}
        self.send("rejected context")
        with redirect_stdout(io.StringIO()):
            hook.deliver(payload, "claude")
        with patch("sys.stdin", io.StringIO(json.dumps(payload))), patch.object(gate, "decide") as decide, \
                patch.object(gate, "_acknowledge_mailbox") as ack:
            self.assertEqual(0, gate.main())
            decide.assert_not_called()
            ack.assert_not_called()
        with redirect_stdout(io.StringIO()) as output:
            hook.deliver({**payload, "hook_event_name": "UserPromptSubmit", "error": None}, "claude")
        self.assertIn("rejected context", output.getvalue())

    def test_stop_failure_reopens_only_same_session_sibling_without_leader(self):
        import claude_stop_gate as gate
        sibling = self.root / "sibling"
        sibling.mkdir()
        store = ReferenceMailboxStore(sibling)
        registry = self.root / "projects.json"
        registry.write_text(json.dumps({"workspace_groups": [{"id": "team", "members": [
            {"root": str(self.project)}, {"root": str(sibling)}]}]}))
        leases = {}
        for session in ("other", "rejected"):
            packet = store.enqueue(sender="codex", recipient="claude", kind="task",
                                   body=session, ttl_seconds=3600)
            delivery = SessionDelivery(sibling, "claude", session)
            self.assertEqual([packet["message_id"]], self.ids(delivery.claim()))
            delivery.mark_delivered([packet["message_id"]])
            leases[session] = store.lease_dir("claude") / (packet["message_id"] + ".json")
        failure = {"cwd": str(self.project), "session_id": "rejected", "hook_event_name": "StopFailure",
                   "error": "rate_limit"}
        env = {"MORU_SESSION_ID": "", "MORU_PROJECTS_JSON": str(registry),
               "MORU_CLAUDE_STOP_GATE": "0", "MORU_STOP_RUNTIME": "claude"}
        with patch.dict(os.environ, env), patch("sys.stdin", io.StringIO(json.dumps(failure))):
            self.assertEqual(0, gate.main())
            self.assertEqual("claimed", json.loads(leases["rejected"].read_text())["state"])
            self.assertEqual("delivered", json.loads(leases["other"].read_text())["state"])
            with redirect_stdout(io.StringIO()) as output:
                hook.deliver({"cwd": str(self.project), "session_id": "rejected"}, "claude")
            self.assertIn(leases["rejected"].stem, output.getvalue())
            self.assertNotIn(leases["other"].stem, output.getvalue())
            self.assertEqual(0, store.status("claude")["acked"])

    def test_only_matching_group_delivers_sibling_through_resolved_member_path(self):
        sibling = self.root / "sibling"
        sibling.mkdir()
        alias = self.root / "alias"
        alias.symlink_to(self.project, target_is_directory=True)
        unrelated = self.root / "unrelated"
        unrelated.mkdir()
        registry = self.root / "projects.json"
        store = ReferenceMailboxStore(sibling)
        packet = store.enqueue(sender="codex", recipient="claude", kind="task",
                               body="Sibling request", ttl_seconds=3600)
        payload = {"cwd": str(self.project), "session_id": "group"}
        with patch.dict(os.environ, {"MORU_PROJECTS_JSON": str(registry)}):
            for path in (unrelated, alias):
                registry.write_text(json.dumps({"workspace_groups": {"team": {
                    "members": [{"path": str(path)}, {"path": str(sibling)}]}}}))
                with redirect_stdout(io.StringIO()) as out:
                    hook.deliver(payload, "claude")
                self.assertEqual(path == alias, packet["message_id"] in out.getvalue())

    def test_ordinary_prompt_text_and_other_sessions_never_publish_a_limit(self):
        from agent_leader_quota import rejected_until
        config = self.root / "claude"
        transcript = config / "projects" / "key" / "one.jsonl"
        transcript.parent.mkdir(parents=True)
        other = {"type": "assistant", "sessionId": "two", "isApiErrorMessage": True, "error": "rate_limit"}
        transcript.write_text(json.dumps(other) + "\n" + json.dumps({**other, "sessionId": "one", "isSidechain": True}))
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(config)}):
            self.assertEqual(0, rejected_until({"session_id": "one", "transcript_path": str(transcript)}, "claude"))

    def test_stop_failure_registration_is_idempotent(self):
        from support.claude_setup import _merge_claude_stop_gate
        target = self.root / "settings.json"
        original = {"hooks": [{"type": "command", "command": "existing"}]}
        target.write_text(json.dumps({"hooks": {"StopFailure": [original]}}))
        for expected in ["installed", "ok"]:
            self.assertEqual(expected, _merge_claude_stop_gate(target, "moru-hook claude-stop-gate", False))
        hooks = json.loads(target.read_text())["hooks"]
        self.assertEqual(original, hooks["StopFailure"][0])
        self.assertEqual(2, len(hooks["StopFailure"]))
        self.assertIn("MORU_LAUNCHER_BACKEND=python", hooks["StopFailure"][-1]["hooks"][0]["command"])
        self.assertEqual(1, len(hooks["Stop"]))

    def test_a_shown_message_is_committed_only_at_acknowledgement(self):
        packet = self.send()
        delivery = self.delivery("s1")
        self.assertEqual([packet["message_id"]], self.ids(delivery.claim()))
        delivery.mark_delivered([packet["message_id"]])
        self.assertEqual(1, self.store.status("claude")["pending"])

        self.assertEqual([packet["message_id"]], delivery.acknowledge())
        self.assertEqual(0, self.store.status("claude")["pending"])
        self.assertEqual([], delivery.acknowledge(), "acknowledging again changes nothing")

    def test_hq_wake_only_for_undelivered_targeted_results(self):
        target = "AAAAAAAA-1111-2222-3333-444444444444"
        key = "hq:run:hqrun-1:done"
        packet = self.store.enqueue(sender="hq", recipient="claude", kind="task", body="Result",
                                    ttl_seconds=3600, moru_session_id=target, dedupe_key=key)
        self.assertEqual([key], pending_hq_results(self.project, "claude", target))
        self.assertEqual([], pending_hq_results(self.project, "claude", "other"))
        delivery = SessionDelivery(self.project, "claude", "runtime", moru_session_id=target)
        delivery.claim()
        delivery.mark_delivered([packet["message_id"]])
        self.assertEqual([], pending_hq_results(self.project, "claude", target))
        delivery.acknowledge()
        self.assertEqual([], pending_hq_results(self.project, "claude", target))

    def test_a_claim_that_never_reached_the_conversation_is_offered_again(self):
        packet = self.send()
        delivery = self.delivery("s1")
        delivery.claim()
        # The hook failed before marking it delivered.
        self.assertEqual([], delivery.acknowledge())
        self.assertEqual([packet["message_id"]], self.ids(delivery.claim()))

    def test_a_delivered_message_is_not_shown_twice_to_the_same_session(self):
        packet = self.send()
        delivery = self.delivery("s1")
        delivery.claim()
        delivery.mark_delivered([packet["message_id"]])
        self.assertEqual([], delivery.claim())

    def test_another_session_waits_for_the_lease_to_expire(self):
        packet = self.send()
        self.delivery("s1").claim()
        self.assertEqual([], self.delivery("s2").claim())

        self.now += timedelta(seconds=LEASE_SECONDS + 1)
        self.assertEqual([packet["message_id"]], self.ids(self.delivery("s2").claim()))

    def test_concurrent_sessions_never_claim_the_same_message(self):
        self.send()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda name: self.delivery(name).claim(),
                                    ["s1", "s2", "s3", "s4"]))
        self.assertEqual(1, sum(len(claimed) for claimed in results))

    def test_manual_receive_skips_a_message_another_session_holds(self):
        # `receive` reads the wall clock, so the lease must be live in real time.
        self.now = datetime.now(timezone.utc)
        packet = self.send()
        self.delivery("s1").claim()
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "someone-else"}):
            self.assertEqual([], AgentMailbox(self.project, ROOT).receive("claude"))
        self.delivery("s1").mark_delivered([packet["message_id"]])
        self.assertEqual([packet["message_id"]], self.delivery("s1").acknowledge())

    def _deliver(self, session, stream=None):
        payload = {"session_id": session, "cwd": str(self.project)}
        buffer = stream or io.StringIO()
        with redirect_stdout(buffer), patch.object(
            hook, "_delivery",
            lambda payload, runtime: SessionDelivery(
                self.project, runtime, payload["session_id"], clock=lambda: self.now),
        ):
            hook.deliver(payload, "claude")
        return buffer.getvalue()

    def test_the_prompt_hook_refreshes_guidance_once_without_pending_messages(self):
        output = json.loads(self._deliver("s1"))["hookSpecificOutput"]
        self.assertEqual("UserPromptSubmit", output["hookEventName"])
        self.assertIn("Keep passed checks.", output["additionalContext"])
        self.assertEqual("", self._deliver("s1"))

    def test_guidance_line_endings_share_one_receipt(self):
        text = "## Live Session Continuity\n\n첫 줄\n둘째 줄\n\n## Other\n"
        self.guidance.write_bytes(text.encode())
        context = json.loads(self._deliver("s1"))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("첫 줄\n둘째 줄", context)
        for newline in ("\r\n", "\r"):
            self.guidance.write_bytes(text.replace("\n", newline).encode())
            self.assertEqual("", self._deliver("s1"))
        self.guidance.write_bytes(text.replace("둘째 줄", "변경").replace("\n", "\r").encode())
        self.assertIn("변경", json.loads(self._deliver("s1"))["hookSpecificOutput"]["additionalContext"])

    def test_an_existing_session_receives_changed_guidance_without_a_new_task(self):
        self._deliver("s1")
        self.guidance.write_text("## Live Session Continuity\n\nDo not restart checks.\n\n## Other\n")
        output = json.loads(self._deliver("s1"))["hookSpecificOutput"]
        self.assertIn("Do not restart checks.", output["additionalContext"])
        self.assertEqual("", self._deliver("s1"))
        self.assertFalse((self.project / ".moru" / "run-registry.json").exists())

    def test_guidance_is_independent_for_each_runtime_and_session(self):
        payload = {"session_id": "s1", "cwd": str(self.project)}
        self._deliver("s1")
        output = io.StringIO()
        with redirect_stdout(output):
            hook.deliver(payload, "codex")
        self.assertIn("Keep passed checks.", output.getvalue())
        self.assertIn("Keep passed checks.", self._deliver("s2"))

    def test_missing_guidance_does_not_suppress_mailbox_delivery(self):
        self.guidance.unlink()
        packet = self.send()
        self.assertIn(packet["message_id"], self._deliver("s1"))

    def test_other_skill_sections_do_not_trigger_repeated_guidance(self):
        self._deliver("s1")
        self.guidance.write_text(
            "## Live Session Continuity\n\nKeep passed checks.\n\n## Other\nChanged.\n"
        )
        self.assertEqual("", self._deliver("s1"))

    def test_guidance_only_delivery_retries_when_output_fails(self):
        class Closed(io.StringIO):
            def write(self, text):
                raise OSError("closed")

        with self.assertRaises(OSError):
            self._deliver("s1", Closed())
        self.assertIn("Keep passed checks.", self._deliver("s1"))
        self.assertEqual("", self._deliver("s1"))

    def test_mailbox_failure_does_not_suppress_changed_guidance(self):
        with patch.object(SessionDelivery, "claim", side_effect=OSError("unavailable")):
            self.assertIn("Keep passed checks.", self._deliver("s1"))

    def test_real_canonical_section_contains_the_repetition_safeguard(self):
        source = ROOT / "common/skills/agent-operating-skill/SKILL.md"
        with patch.object(hook, "_CONTINUITY_SOURCE", source):
            output = json.loads(self._deliver("s1"))["hookSpecificOutput"]["additionalContext"]
        output = " ".join(output.split())  # Markdown wrapping does not remove a safeguard.
        self.assertIn("A completed task stays completed", output)
        self.assertIn("Reuse passed checks while their relevant inputs and acceptance criteria still match", output)
        self.assertIn("Recheck only the affected part", output)
        self.assertIn("Wait on the existing handle only when its result is needed", output)
        self.assertIn("reconcile the full user-requested scope", output)
        self.assertIn("Continue any authorized, independent work that remains", output)
        self.assertIn("do not narrow the original scope to the last approved subset", output)
        self.assertNotIn("## Proportionate Execution", output)

    def test_codex_receives_the_real_scope_continuation_guidance(self):
        source = ROOT / "common/skills/agent-operating-skill/SKILL.md"
        output = io.StringIO()
        payload = {"session_id": "codex-scope", "cwd": str(self.project)}
        with patch.object(hook, "_CONTINUITY_SOURCE", source), redirect_stdout(output):
            hook.deliver(payload, "codex")
        text = " ".join(json.loads(output.getvalue())["hookSpecificOutput"]["additionalContext"].split())
        self.assertIn("reconcile the full user-requested scope", text)
        self.assertIn("do not narrow the original scope to the last approved subset", text)
        self.assertIn("Codex: `yield_time_ms` 300000, not 1000", text)

    def test_the_prompt_hook_shows_each_message_with_its_id_once(self):
        packet = self.send(body="Please review the gate change.")
        output = json.loads(self._deliver("s1"))["hookSpecificOutput"]
        self.assertEqual("UserPromptSubmit", output["hookEventName"])
        self.assertIn(f"message_id={packet['message_id']}", output["additionalContext"])
        self.assertIn("Please review the gate change.", output["additionalContext"])
        self.assertIn("not authority", output["additionalContext"])

        # The next prompt acknowledges what the last one showed and shows nothing new.
        self.assertEqual("", self._deliver("s1"))
        self.assertEqual(0, self.store.status("claude")["pending"])

    def test_the_prompt_hook_redelivers_when_printing_failed(self):
        class Closed(io.StringIO):
            def write(self, text):
                raise OSError("closed")

        packet = self.send()
        with self.assertRaises(OSError):
            self._deliver("s1", Closed())
        output = json.loads(self._deliver("s1"))["hookSpecificOutput"]
        self.assertIn(packet["message_id"], output["additionalContext"])

    def test_the_hook_entry_point_never_fails_the_prompt(self):
        with patch.object(sys, "argv", ["agent_mailbox_hook.py", "deliver", "--runtime", "claude"]), \
                patch.object(sys, "stdin", io.StringIO("not json")):
            self.assertEqual(0, hook.main())


class HQSessionTargetedMailboxTests(unittest.TestCase):
    TARGET_UUID = "DC1A9763-0BC5-4FF5-9420-F91A90977BAA"
    OTHER_UUID = "11111111-2222-3333-4444-555555555555"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project"
        (self.project / ".git").mkdir(parents=True)
        environment = patch.dict(os.environ, {"MORU_STATE_HOME": str(self.root / "state")})
        environment.start()
        self.addCleanup(environment.stop)
        self.now = datetime.now(timezone.utc)
        self.store = ReferenceMailboxStore(self.project, clock=lambda: self.now)

    def _send(self, *, recipient="claude", sender="hq", kind="result", body="서브 실행 완료\n2줄 요약",
              moru_session_id=None, ttl_seconds=7 * 24 * 60 * 60):
        return self.store.enqueue(
            sender=sender,
            recipient=recipient,
            kind=kind,
            body=body,
            ttl_seconds=ttl_seconds,
            moru_session_id=moru_session_id,
        )

    def test_cli_send_supports_hq_result_moru_session_and_korean_multiline_body(self):
        body = "[HQ 서브 완료]\n프로젝트: moru-core\n결과: 성공"
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts/agent-mailbox.py"),
                "send",
                "--project", str(self.project),
                "--to", "claude",
                "--to-moru-session", self.TARGET_UUID,
                "--sender", "hq",
                "--kind", "result",
                "--ttl-seconds", "604800",
                "--json",
            ],
            input=body.encode("utf-8"),
            capture_output=True,
            env={**os.environ, "MORU_STATE_HOME": str(self.root / "state")},
            check=False,
        )
        self.assertEqual(0, proc.returncode, proc.stderr.decode("utf-8", errors="replace"))
        packet = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual("hq", packet["sender"])
        self.assertEqual("claude", packet["recipient"])
        self.assertEqual("result", packet["kind"])
        self.assertEqual(self.TARGET_UUID, packet["moru_session_id"])
        self.assertEqual(body, packet["body"])
        self.assertEqual(32, len(packet["message_id"]))

    def test_targeted_packet_claimed_only_by_matching_moru_session_case_insensitive(self):
        targeted = self._send(moru_session_id=self.TARGET_UUID)
        untargeted = self._send(sender="codex", kind="task", body="ordinary note")

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MORU_SESSION_ID", None)
            claimed_no_env = SessionDelivery(self.project, "claude", "s-no-env", clock=lambda: self.now).claim()
        self.assertEqual([untargeted["message_id"]], [p["message_id"] for p in claimed_no_env])

        with patch.dict(os.environ, {"MORU_SESSION_ID": self.OTHER_UUID}):
            claimed_other = SessionDelivery(self.project, "claude", "s-other", clock=lambda: self.now).claim()
        self.assertEqual([], claimed_other)

        with patch.dict(os.environ, {"MORU_SESSION_ID": self.TARGET_UUID.lower()}):
            claimed_match = SessionDelivery(self.project, "claude", "s-match", clock=lambda: self.now).claim()
        self.assertEqual([targeted["message_id"]], [p["message_id"] for p in claimed_match])

    def test_manual_receive_respects_moru_session_targeting(self):
        self.now = datetime.now(timezone.utc)
        targeted = self._send(moru_session_id=self.TARGET_UUID)
        with patch.dict(os.environ, {"MORU_SESSION_ID": self.OTHER_UUID, "CLAUDE_CODE_SESSION_ID": "s-other"}):
            self.assertEqual([], AgentMailbox(self.project, ROOT).receive("claude"))
        with patch.dict(os.environ, {"MORU_SESSION_ID": self.TARGET_UUID.lower(), "CLAUDE_CODE_SESSION_ID": "s-match"}):
            received = AgentMailbox(self.project, ROOT).receive("claude")
        self.assertEqual([targeted["message_id"]], [p["message_id"] for p in received])

    def test_prompt_submit_deliver_mailbox_text_respects_moru_session(self):
        targeted = self._send(recipient="antigravity", moru_session_id=self.TARGET_UUID, body="AGY 결과")
        with patch.dict(os.environ, {"MORU_SESSION_ID": self.OTHER_UUID}):
            self.assertEqual("", hook.deliver_mailbox_text(self.project, "antigravity", "agy-other"))
        with patch.dict(os.environ, {"MORU_SESSION_ID": self.TARGET_UUID}):
            text = hook.deliver_mailbox_text(self.project, "antigravity", "agy-match")
        self.assertIn(targeted["message_id"], text)
        self.assertIn("AGY 결과", text)

    def _run_claude_stop(self, payload: dict, env: dict[str, str]) -> dict:
        import claude_stop_gate

        buf = io.StringIO()
        with patch.dict(os.environ, env, clear=False), \
                patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                redirect_stdout(buf):
            self.assertEqual(0, claude_stop_gate.main())
        raw = buf.getvalue().strip()
        return json.loads(raw) if raw else {}

    def test_claude_stop_gate_blocks_once_for_targeted_and_never_for_untargeted(self):
        ordinary = self._send(sender="codex", kind="task", body="untargeted")
        payload = {"session_id": "claude-lead-1", "cwd": str(self.project), "stop_hook_active": False}
        env = {"MORU_SESSION_ID": self.TARGET_UUID, "MORU_STOP_RUNTIME": "claude"}

        # Untargeted packet must never block Stop.
        self.assertEqual({}, self._run_claude_stop(payload, env))

        targeted = self._send(moru_session_id=self.TARGET_UUID, body="HQ 결과 도착")
        first = self._run_claude_stop(payload, env)
        self.assertEqual("block", first.get("decision"))
        self.assertIn(f"message_id={targeted['message_id']}", first.get("reason", ""))
        self.assertIn("from=hq kind=result", first.get("reason", ""))
        self.assertIn("HQ 결과 도착", first.get("reason", ""))

        # The next prompt acknowledges the Stop delivery without re-injecting it.
        with patch.dict(os.environ, env), redirect_stdout(io.StringIO()) as prompt_output:
            hook.deliver(payload, "claude")
        self.assertNotIn(targeted["message_id"], prompt_output.getvalue())
        self.assertIn(ordinary["message_id"], prompt_output.getvalue())

        # Second Stop does not block again.
        second = self._run_claude_stop({**payload, "stop_hook_active": True}, env)
        self.assertEqual({}, second)
        self.assertEqual(2, self.store.status("claude")["acked"])

    def test_claude_stop_gate_fails_open_when_targeted_delivery_errors(self):
        self._send(moru_session_id=self.TARGET_UUID, body="HQ 결과")
        payload = {"session_id": "claude-lead-err", "cwd": str(self.project), "stop_hook_active": False}
        env = {"MORU_SESSION_ID": self.TARGET_UUID, "MORU_STOP_RUNTIME": "claude"}
        with patch.object(SessionDelivery, "mark_delivered", side_effect=OSError("disk full")):
            self.assertEqual({}, self._run_claude_stop(payload, env))

    def test_codex_stop_gate_blocks_once_for_targeted_even_without_active_run(self):
        import codex_stop_gate

        self._send(recipient="codex", sender="codex", kind="task", body="untargeted codex")
        payload = {"session_id": "codex-lead-1", "cwd": str(self.project), "stop_hook_active": False}
        env = {"MORU_SESSION_ID": self.TARGET_UUID}

        def run_codex_stop(p):
            buf = io.StringIO()
            with patch.dict(os.environ, env, clear=False), \
                    patch.object(sys, "stdin", io.StringIO(json.dumps(p))), \
                    redirect_stdout(buf):
                self.assertEqual(0, codex_stop_gate.main())
            raw = buf.getvalue().strip()
            return json.loads(raw) if raw else {}

        self.assertEqual({}, run_codex_stop(payload))

        targeted = self._send(recipient="codex", moru_session_id=self.TARGET_UUID, body="Codex HQ 결과")
        first = run_codex_stop(payload)
        self.assertEqual("block", first.get("decision"))
        self.assertIn(targeted["message_id"], first.get("reason", ""))
        self.assertIn("Codex HQ 결과", first.get("reason", ""))

        second = run_codex_stop({**payload, "stop_hook_active": True})
        self.assertEqual({}, second)
        self.assertEqual(1, self.store.status("codex")["acked"])

    def test_agy_stop_adapter_continues_once_for_targeted_and_acknowledges(self):
        import agy_hook_adapter

        self._send(recipient="antigravity", sender="codex", kind="task", body="untargeted agy")
        payload = {
            "conversationId": "agy-lead-1",
            "workspacePaths": [str(self.project)],
            "executionNum": 0,
        }
        env = {"MORU_SESSION_ID": self.TARGET_UUID}
        with patch.dict(os.environ, env, clear=False):
            self.assertEqual({}, agy_hook_adapter.stop(payload))

        targeted = self._send(recipient="antigravity", moru_session_id=self.TARGET_UUID, body="AGY HQ 결과")
        with patch.dict(os.environ, env, clear=False):
            first = agy_hook_adapter.stop(payload)
            self.assertEqual("continue", first.get("decision"))
            self.assertIn(targeted["message_id"], first.get("reason", ""))
            self.assertIn("AGY HQ 결과", first.get("reason", ""))

            second = agy_hook_adapter.stop({**payload, "executionNum": 1})
            self.assertEqual({}, second)
        self.assertEqual(1, self.store.status("antigravity")["acked"])

    def test_crashed_turn_targeted_packet_redelivered_after_lease_expiry(self):
        targeted = self._send(moru_session_id=self.TARGET_UUID, body="durable HQ result")
        with patch.dict(os.environ, {"MORU_SESSION_ID": self.TARGET_UUID}):
            first = SessionDelivery(self.project, "claude", "crashed-turn", clock=lambda: self.now)
            claimed = first.claim(targeted_only=True)
            self.assertEqual([targeted["message_id"]], [p["message_id"] for p in claimed])
            first.mark_delivered([targeted["message_id"]])
            # Session crashes before acknowledge; same or replacement session waits until lease expires.
            replacement = SessionDelivery(self.project, "claude", "replacement-turn", clock=lambda: self.now)
            self.assertEqual([], replacement.claim(targeted_only=True))

            self.now += timedelta(seconds=LEASE_SECONDS + 1)
            redelivered = replacement.claim(targeted_only=True)
            self.assertEqual([targeted["message_id"]], [p["message_id"] for p in redelivered])

        # Even after lease expiry, a different MORU_SESSION_ID cannot steal it.
        self.now += timedelta(seconds=LEASE_SECONDS + 1)
        with patch.dict(os.environ, {"MORU_SESSION_ID": self.OTHER_UUID}):
            other = SessionDelivery(self.project, "claude", "other-terminal", clock=lambda: self.now)
            self.assertEqual([], other.claim(targeted_only=True))


class ExplicitDedupeKeyMailboxTests(unittest.TestCase):
    TARGET_UUID = "DC1A9763-0BC5-4FF5-9420-F91A90977BAA"
    OTHER_UUID = "22222222-3333-4444-5555-666666666666"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project"
        (self.project / ".git").mkdir(parents=True)
        environment = patch.dict(os.environ, {"MORU_STATE_HOME": str(self.root / "state")})
        environment.start()
        self.addCleanup(environment.stop)
        self.now = datetime.now(timezone.utc)
        self.store = ReferenceMailboxStore(self.project, clock=lambda: self.now)
        self.guidance = self.root / "guidance.md"
        self.guidance.write_text("## Other\n")
        source = patch.object(hook, "_CONTINUITY_SOURCE", self.guidance, create=True)
        source.start()
        self.addCleanup(source.stop)

    def _send_hq(
        self,
        body: str,
        *,
        recipient="claude",
        moru_session_id=TARGET_UUID,
        dedupe_key=None,
        ttl_seconds=7 * 24 * 60 * 60,
    ):
        return self.store.enqueue(
            sender="hq",
            recipient=recipient,
            kind="task",
            body=body,
            ttl_seconds=ttl_seconds,
            moru_session_id=moru_session_id,
            dedupe_key=dedupe_key,
        )

    def _run_claude_stop(self, payload: dict, env: dict[str, str]) -> dict:
        import claude_stop_gate

        buf = io.StringIO()
        with patch.dict(os.environ, env, clear=False), \
                patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                redirect_stdout(buf):
            self.assertEqual(0, claude_stop_gate.main())
        raw = buf.getvalue().strip()
        return json.loads(raw) if raw else {}

    def test_explicit_dedupe_key_suppresses_pending_and_acked_replays(self):
        key = "hq:run:hqrun-ceffacea-beba-4dc9-a292-ef171e2d0ce3:done"
        body = "HQ 서브 hqrun-ceffacea-beba-4dc9-a292-ef171e2d0ce3 done (브랜치 feat/a): 완료\n\n전체 보고서"
        first = self._send_hq(body, dedupe_key=key)
        self.assertNotIn("deduplicated", first)
        self.assertEqual(key, first["dedupe_key"])

        # Replay while pending with same explicit key does not enqueue a second packet.
        replay_pending = self._send_hq("duplicate body", dedupe_key=key)
        self.assertTrue(replay_pending.get("deduplicated"))
        self.assertEqual(first["message_id"], replay_pending["message_id"])
        self.assertEqual(1, self.store.status("claude")["pending"])

        payload = {"session_id": "lead-1", "cwd": str(self.project), "stop_hook_active": False}
        env = {"MORU_SESSION_ID": self.TARGET_UUID, "MORU_STOP_RUNTIME": "claude"}
        stop_one = self._run_claude_stop(payload, env)
        self.assertEqual("block", stop_one.get("decision"))
        self.assertIn(first["message_id"], stop_one.get("reason", ""))
        self.assertIn("runId=hqrun-ceffacea-beba-4dc9-a292-ef171e2d0ce3", stop_one["reason"])
        self.assertNotIn("전체 보고서", stop_one["reason"])

        # Second Stop acknowledges and does not re-deliver.
        self.assertEqual({}, self._run_claude_stop({**payload, "stop_hook_active": True}, env))
        self.assertEqual(0, self.store.status("claude")["pending"])
        self.assertEqual(1, self.store.status("claude")["acked"])

        # Replay after acknowledge with the same explicit key is still suppressed.
        replay_after = self._send_hq(body, dedupe_key=key)
        self.assertTrue(replay_after.get("deduplicated"))
        self.assertEqual(0, self.store.status("claude")["pending"])
        self.assertEqual({}, self._run_claude_stop(payload, env))

    def test_body_text_without_explicit_key_is_never_deduplicated(self):
        # Negative control: identical runId+state text without --dedupe-key must NOT be swallowed.
        body_v1 = "HQ 서브 hqrun-ceffacea-beba-4dc9-a292-ef171e2d0ce3 done: 첫 보고"
        body_v2 = "HQ 서브 hqrun-ceffacea-beba-4dc9-a292-ef171e2d0ce3 done: 수정된 전체 보고"
        first = self._send_hq(body_v1)
        second = self._send_hq(body_v2)
        self.assertNotIn("dedupe_key", first)
        self.assertNotIn("dedupe_key", second)
        self.assertNotIn("deduplicated", second)
        self.assertNotEqual(first["message_id"], second["message_id"])
        self.assertEqual(2, self.store.status("claude")["pending"])

    def test_keyless_prompt_delivery_never_accesses_dedupe_state(self):
        packet = self._send_hq("Ordinary report", moru_session_id=None)
        with patch.object(ReferenceMailboxStore, "dedupe_dir", side_effect=OSError("denied")) as dedupe_dir:
            output = hook.deliver_mailbox_text(self.project, "claude", "lead")
        self.assertIn(packet["message_id"], output)
        dedupe_dir.assert_not_called()

    def test_keyed_prompt_delivery_survives_dedupe_state_errors(self):
        packet = self._send_hq("Keyed report", dedupe_key="hq:report", moru_session_id=None)
        with patch.object(ReferenceMailboxStore, "dedupe_dir", side_effect=OSError("denied")):
            output = hook.deliver_mailbox_text(self.project, "claude", "lead")
            self.assertIn(packet["message_id"], output)

            next_packet = self._send_hq("Next report", moru_session_id=None)
            output = hook.deliver_mailbox_text(self.project, "claude", "lead")
            self.assertIn(next_packet["message_id"], output)
            self.assertNotIn(packet["message_id"], output)
        self.assertEqual(1, self.store.status("claude")["acked"])

    def test_typed_summary_still_gets_one_mailbox_notice_across_prompt_and_stop(self):
        key = "hq:run:hqrun-e76fd133-cdf2-41cb-8a5e-1c8d1a07ab09:done"
        summary = "HQ 서브 hqrun-e76fd133-cdf2-41cb-8a5e-1c8d1a07ab09 done: A 완료"
        full_body = f"{summary}\n\n## 상세 리포트\n- 변경 파일 3개\n- 테스트 통과"
        pkt = self._send_hq(full_body, dedupe_key=key)

        env = {"MORU_SESSION_ID": self.TARGET_UUID, "MORU_STOP_RUNTIME": "claude"}
        buf = io.StringIO()
        payload = {"session_id": "lead-2", "cwd": str(self.project), "prompt": summary}
        with patch.dict(os.environ, env, clear=False), redirect_stdout(buf):
            self.assertEqual(0, hook.deliver(payload, "claude"))
        rendered = buf.getvalue()
        self.assertIn(pkt["message_id"], rendered)
        self.assertIn(summary, rendered)
        self.assertIn("runId=hqrun-e76fd133-cdf2-41cb-8a5e-1c8d1a07ab09", rendered)
        self.assertNotIn("상세 리포트", rendered)
        self.assertEqual({}, self._run_claude_stop(payload, env))

        # Other prompt adapters use the same summary and length limit.
        pkt_agy = self._send_hq("x" * 2000 + "\n" + full_body, recipient="antigravity", dedupe_key=key)
        with patch.dict(os.environ, {"MORU_SESSION_ID": self.TARGET_UUID}):
            text = hook.deliver_mailbox_text(self.project, "antigravity", "agy-lead")
        self.assertIn(pkt_agy["message_id"], text)
        self.assertNotIn("상세 리포트", text)
        self.assertTrue(text.endswith("x" * 239 + "…"))
        self.assertLess(len(text.encode()), 600)

    def test_distinct_keys_sessions_and_expired_ttl_are_delivered(self):
        k1 = "hq:run:hqrun-11111111-2222-3333-4444-555555555555:permission_needed"
        k2 = "hq:run:hqrun-11111111-2222-3333-4444-555555555555:done"
        p1 = self._send_hq("권한 필요", dedupe_key=k1, ttl_seconds=60)
        p2 = self._send_hq("완료", dedupe_key=k2, ttl_seconds=60)
        p_other = self._send_hq("완료", moru_session_id=self.OTHER_UUID, dedupe_key=k2, ttl_seconds=60)
        self.assertNotIn("deduplicated", p2)
        self.assertNotIn("deduplicated", p_other)
        self.assertNotEqual(p2["message_id"], p_other["message_id"])

        with patch.dict(os.environ, {"MORU_SESSION_ID": self.TARGET_UUID}):
            claimed = SessionDelivery(self.project, "claude", "lead-neg", clock=lambda: self.now).claim()
        self.assertEqual({p1["message_id"], p2["message_id"]}, {p["message_id"] for p in claimed})

        # Once TTL expires, the same explicit key may be enqueued again.
        self.now = self.now + timedelta(seconds=120)
        re_enqueued = self._send_hq("재전송", dedupe_key=k2, ttl_seconds=60)
        self.assertNotIn("deduplicated", re_enqueued)
        self.assertNotEqual(p2["message_id"], re_enqueued["message_id"])

    def test_explicit_cli_dedupe_key(self):
        cmd = [
            sys.executable, str(ROOT / "scripts/agent-mailbox.py"), "send",
            "--project", str(self.project), "--to", "claude",
            "--to-moru-session", self.TARGET_UUID, "--sender", "hq",
            "--kind", "task", "--dedupe-key", "hq:run:42:done", "--json",
        ]
        env = {**os.environ, "MORU_STATE_HOME": str(self.root / "state")}
        r1 = subprocess.run(cmd, input=b"body 1", capture_output=True, env=env, check=False)
        r2 = subprocess.run(cmd, input=b"body 2", capture_output=True, env=env, check=False)
        self.assertEqual(0, r1.returncode, r1.stderr.decode("utf-8", errors="replace"))
        self.assertEqual(0, r2.returncode, r2.stderr.decode("utf-8", errors="replace"))
        j1 = json.loads(r1.stdout.decode("utf-8"))
        j2 = json.loads(r2.stdout.decode("utf-8"))
        self.assertFalse(j1.get("deduplicated", False))
        self.assertTrue(j2.get("deduplicated"))
        self.assertEqual(j1["message_id"], j2["message_id"])

    def _write_hq_run(self, run_id: str, status: dict, receipt: dict | None = None) -> Path:
        folder = self.project / ".moru" / "hq" / "runs" / run_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "status.json").write_text(json.dumps(status), encoding="utf-8")
        if receipt is not None:
            (folder / "result-read.json").write_text(json.dumps(receipt), encoding="utf-8")
        return folder

    def test_already_queued_hq_done_result_is_consumed_without_stop_or_prompt_reinjection(self):
        from agent_mailbox_delivery import pending_hq_results

        run_id = "hqrun-de00fbd2-95f9-443a-a759-51bdb1ad861c"
        key = f"hq:run:{run_id}:done"
        status = {
            "schema": 1, "runId": run_id, "state": "done", "origin": "lead_sub",
            "parentSessionId": None, "closeout": "finished",
            "coreFinish": {"verified": True, "finishStatus": "completed"},
        }
        receipt = {
            "schema": 1, "runId": run_id, "state": "done",
            "sessionId": self.TARGET_UUID, "readAt": "2026-12-30T04:40:00Z",
        }
        self._write_hq_run(run_id, status, receipt)

        # Queued before official read; Stop hook consumes it silently with no reinjection.
        self._send_hq("HQ 서브 done: 완료", recipient="claude", dedupe_key=key)
        self.assertEqual([], pending_hq_results(self.project, "claude", self.TARGET_UUID))
        payload = {"session_id": "lead-stop", "cwd": str(self.project), "stop_hook_active": False}
        env = {"MORU_SESSION_ID": self.TARGET_UUID, "MORU_STOP_RUNTIME": "claude"}
        self.assertEqual({}, self._run_claude_stop(payload, env))
        self.assertEqual(0, self.store.status("claude")["pending"])
        self.assertEqual(1, self.store.status("claude")["acked"])
        # A late replay with the same key is also deduplicated.
        replay = self._send_hq("HQ 서브 done: 재전송", recipient="claude", dedupe_key=key)
        self.assertTrue(replay.get("deduplicated"))

        # Prompt delivery (codex UserPromptSubmit + AGY deliver_mailbox_text) also consumes silently.
        self._send_hq("HQ 서브 done: 완료", recipient="codex", dedupe_key=key)
        buf = io.StringIO()
        with patch.dict(os.environ, {"MORU_SESSION_ID": self.TARGET_UUID}, clear=False), redirect_stdout(buf):
            self.assertEqual(0, hook.deliver({"session_id": "codex-lead", "cwd": str(self.project)}, "codex"))
        self.assertEqual("", buf.getvalue())
        self.assertEqual(0, self.store.status("codex")["pending"])
        self.assertEqual(1, self.store.status("codex")["acked"])

        self._send_hq("HQ 서브 done: 완료", recipient="antigravity", dedupe_key=key)
        with patch.dict(os.environ, {"MORU_SESSION_ID": self.TARGET_UUID}, clear=False):
            self.assertEqual("", hook.deliver_mailbox_text(self.project, "antigravity", "agy-lead"))
        self.assertEqual(0, self.store.status("antigravity")["pending"])
        self.assertEqual(1, self.store.status("antigravity")["acked"])

    def test_verified_continued_hq_done_is_silently_consumed_but_followup_is_delivered(self):
        run_id, successor = "hqrun-original", "hqrun-successor"
        key = f"hq:run:{run_id}:done"
        self._write_hq_run(run_id, {
            "schema": 1, "runId": run_id, "state": "done", "parentSessionId": self.TARGET_UUID,
            "closeout": "finished", "coreFinish": {"verified": True, "finishStatus": "completed"},
            "continuedBy": successor,
        }, {
            "schema": 1, "runId": run_id, "state": "done",
            "sessionId": self.TARGET_UUID, "readAt": "2026-12-30T04:40:00Z",
        })
        self._write_hq_run(successor, {
            "schema": 1, "runId": successor, "previousRunId": run_id, "state": "decision_needed",
            "parentSessionId": self.TARGET_UUID,
        })
        self._send_hq("Original completion", dedupe_key=key)
        self.assertEqual([], pending_hq_results(self.project, "claude", self.TARGET_UUID))
        payload = {"session_id": "lead-stop", "cwd": str(self.project), "stop_hook_active": False}
        env = {"MORU_SESSION_ID": self.TARGET_UUID, "MORU_STOP_RUNTIME": "claude"}
        self.assertEqual({}, self._run_claude_stop(payload, env))
        self.assertEqual(0, self.store.status("claude")["pending"])
        self.assertEqual(1, self.store.status("claude")["acked"])

        original = self._send_hq("Original completion", recipient="codex", dedupe_key=key)
        followup = self._send_hq("Follow-up decision", recipient="codex",
                                 dedupe_key=f"hq:run:{successor}:decision_needed")
        with patch.dict(os.environ, env), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(0, hook.deliver(payload, "codex"))
        self.assertNotIn(original["message_id"], output.getvalue())
        self.assertIn(followup["message_id"], output.getvalue())
        self.assertEqual(1, self.store.status("codex")["acked"])

    def test_already_queued_hq_result_preserves_unread_other_session_failure_approval_abnormal_and_followup(self):
        base_status = {"schema": 1, "runId": "hqrun-base", "state": "done", "origin": "lead_sub",
                       "parentSessionId": None, "closeout": "finished"}
        base_receipt = {"schema": 1, "runId": "hqrun-base", "state": "done",
                        "sessionId": self.TARGET_UUID, "readAt": "2026-12-30T04:40:00Z"}
        cases = [
            ("unread", "hqrun-unread", "done", {**base_status, "runId": "hqrun-unread"}, None),
            ("other_session_receipt", "hqrun-sess", "done", {**base_status, "runId": "hqrun-sess"},
             {**base_receipt, "runId": "hqrun-sess", "sessionId": self.OTHER_UUID}),
            ("other_parent_status", "hqrun-parent", "done",
             {**base_status, "runId": "hqrun-parent", "parentSessionId": self.OTHER_UUID},
             {**base_receipt, "runId": "hqrun-parent"}),
            ("mismatched_run_receipt", "hqrun-run", "done", {**base_status, "runId": "hqrun-run"},
             {**base_receipt, "runId": "hqrun-other"}),
            ("state_changed", "hqrun-changed", "done", {**base_status, "runId": "hqrun-changed", "state": "running"},
             {**base_receipt, "runId": "hqrun-changed"}),
            ("failed_result", "hqrun-fail", "failed", {**base_status, "runId": "hqrun-fail", "state": "failed"},
             {**base_receipt, "runId": "hqrun-fail", "state": "failed"}),
            ("permission_needed", "hqrun-perm", "permission_needed",
             {**base_status, "runId": "hqrun-perm", "state": "permission_needed"},
             {**base_receipt, "runId": "hqrun-perm", "state": "permission_needed"}),
            ("unfinished_closeout", "hqrun-unfin", "done",
             {**base_status, "runId": "hqrun-unfin", "closeout": "unfinished"},
             {**base_receipt, "runId": "hqrun-unfin"}),
            ("unverified_core_finish", "hqrun-core", "done",
             {**base_status, "runId": "hqrun-core", "coreFinish": {"verified": False, "finishStatus": "failed"}},
             {**base_receipt, "runId": "hqrun-core"}),
            ("decision_needed_flag", "hqrun-dec", "done",
             {**base_status, "runId": "hqrun-dec", "decisionNeeded": True},
             {**base_receipt, "runId": "hqrun-dec"}),
            ("continued_followup", "hqrun-cont", "done",
             {**base_status, "runId": "hqrun-cont", "continuedBy": "hqrun-next"},
             {**base_receipt, "runId": "hqrun-cont"}),
            ("malformed_read_at", "hqrun-badts", "done", {**base_status, "runId": "hqrun-badts"},
             {**base_receipt, "runId": "hqrun-badts", "readAt": "not-a-timestamp"}),
            ("non_lead_unparented", "hqrun-nonlead", "done",
             {**base_status, "runId": "hqrun-nonlead", "origin": "manual"},
             {**base_receipt, "runId": "hqrun-nonlead"}),
        ]
        finished = {"verified": True, "finishStatus": "completed"}
        # Each linked case starts with complete evidence. Change one proof at a time.
        for label, original_override, successor_override in (
            ("invalid_link", {"continuedBy": "../hqrun-next"}, {}),
            ("self_link", {"continuedBy": "hqrun-self_link"}, {}),
            ("unavailable_successor", {"continuedBy": "hqrun-missing"}, {}),
            ("independent_successor", {}, {"previousRunId": None}),
            ("foreign_successor", {}, {"parentSessionId": self.OTHER_UUID}),
            ("forged_successor_id", {}, {"runId": "hqrun-unrelated"}),
            ("wrong_successor_schema", {}, {"schema": True}),
            ("incomplete_successor", {}, {"state": None}),
            ("replacement", {}, {"replacesRunId": "hqrun-replaced"}),
            ("unverified_original", {"coreFinish": None}, {}),
            ("unfinished_original", {"closeout": None}, {}),
            ("unbound_original", {"parentSessionId": None}, {}),
        ):
            run_id = f"hqrun-{label}"
            successor = f"{run_id}-next"
            self._write_hq_run(successor, {
                "schema": 1, "runId": successor, "previousRunId": run_id, "state": "running",
                "parentSessionId": self.TARGET_UUID, **successor_override,
            })
            cases.append((label, run_id, "done", {
                **base_status, "runId": run_id, "parentSessionId": self.TARGET_UUID,
                "coreFinish": finished, "continuedBy": successor, **original_override,
            }, {**base_receipt, "runId": run_id}))

        env = {"MORU_SESSION_ID": self.TARGET_UUID, "MORU_STOP_RUNTIME": "claude"}
        for idx, (label, run_id, state, status, receipt) in enumerate(cases):
            self._write_hq_run(run_id, status, receipt)
            pkt = self._send_hq(f"HQ 서브 {run_id} {state}: 보존", dedupe_key=f"hq:run:{run_id}:{state}")
            payload = {"session_id": f"lead-neg-{idx}", "cwd": str(self.project), "stop_hook_active": False}
            stop = self._run_claude_stop(payload, env)
            with self.subTest(case=label):
                self.assertEqual("block", stop.get("decision"), label)
                self.assertIn(pkt["message_id"], stop.get("reason", ""), label)
            # Ack before next case.
            self.assertEqual({}, self._run_claude_stop({**payload, "stop_hook_active": True}, env))

        # Keyless packet with identical body text is preserved even when result-read.json exists.
        self._write_hq_run("hqrun-keyless", {**base_status, "runId": "hqrun-keyless"},
                           {**base_receipt, "runId": "hqrun-keyless"})
        keyless = self._send_hq("HQ 서브 hqrun-keyless done: 키 없음", dedupe_key=None)
        stop = self._run_claude_stop({"session_id": "lead-keyless", "cwd": str(self.project), "stop_hook_active": False}, env)
        self.assertEqual("block", stop.get("decision"))
        self.assertIn(keyless["message_id"], stop.get("reason", ""))


if __name__ == "__main__":
    unittest.main()
