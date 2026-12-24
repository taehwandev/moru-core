from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import claude_prompt_hook
from support.claude_setup import configure_claude

LAUNCHER = Path("/stable/moru-hook")


class OnePromptEntryTests(unittest.TestCase):
    @staticmethod
    def _commands(target: Path) -> list[str]:
        groups = json.loads(target.read_text())["hooks"]["UserPromptSubmit"]
        return [hook["command"] for group in groups for hook in group["hooks"]]

    def _install(self, home: Path, *, spill: bool = True, dry_run: bool = False) -> list[dict]:
        with patch.object(Path, "home", return_value=home), \
                patch("support.claude_setup.install_claude_agents", return_value=[]), \
                patch("support.claude_setup.configure_claude_continuation", return_value=[]), \
                patch("support.claude_setup.notice_claude_ask_overrides"), \
                patch("support.claude_setup.global_state_dir", return_value=home / "state"):
            return configure_claude(dry_run, root=ROOT, scripts_dir=ROOT / "scripts",
                                    launcher_path=LAUNCHER, spill_available=spill)

    def test_three_entries_collapse_into_the_unified_hook_and_keep_user_hooks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            target = home / ".claude" / "settings.json"
            target.parent.mkdir()
            managed = [
                "MORU_HOOK_SOFT_FAIL=1 SPILL_AI_TOOL=claude '/stable/moru-hook' claude-prompt-hook",
                "MORU_HOOK_SOFT_FAIL=1 SPILL_AI_TOOL=claude '/stable/moru-hook' workflow route triage "
                "--advisory --hook-stdin",
                "MORU_HOOK_SOFT_FAIL=1 '/stable/moru-hook' mailbox-hook deliver --runtime claude",
            ]
            target.write_text(json.dumps({"hooks": {"UserPromptSubmit": [
                {"matcher": ".*", "hooks": [{"type": "command", "command": command}]}
                for command in ["user-owned", *managed]
            ]}}))
            before = target.read_text()
            self._install(home, dry_run=True)
            self.assertEqual(before, target.read_text())

            self._install(home)
            commands = self._commands(target)
            second = {row["hook"]: row["status"] for row in self._install(home)}

        self.assertEqual(["user-owned", managed[0]], commands)
        self.assertEqual("ok", second["UserPromptSubmit_spill_bridge"])
        self.assertEqual("ok", second["UserPromptSubmit_mailbox_delivery"])

    def test_without_spill_only_mailbox_delivery_remains(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            self._install(home)
            self._install(home, spill=False)
            commands = self._commands(home / ".claude" / "settings.json")

        self.assertEqual(
            ["MORU_HOOK_SOFT_FAIL=1 '/stable/moru-hook' mailbox-hook deliver --runtime claude"], commands)


class IdleDeliveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        (self.project / ".git").mkdir()
        self.runs = self.project / ".moru/agent-mailbox/runs"
        for i in range(8):
            (self.runs / f"{i:032x}").mkdir(parents=True)
        self.payload = {"hook_event_name": "UserPromptSubmit", "session_id": "test-session",
                        "cwd": str(self.project), "prompt": "local prompt"}
        self.resolve = lambda _: ("", [])
        env = patch.dict(os.environ, MORU_STATE_HOME=str(self.project / "state"), MORU_PROJECTS_JSON="")
        env.start()
        self.addCleanup(env.stop)

    def submit(self, reply, rejected=0):
        from support.native_probe_transport import NativeProbe

        out = io.StringIO()
        with (patch("agent_inprocess.run_hook_script_inprocess", return_value="advisory"),
              patch("claude_pretool_auto_start.record_request") as record,
              patch("agent_mailbox_task.TaskContinuation.new_prompt") as pause,
              patch("agent_leader_quota.rejected_until", return_value=rejected) as quota,
              patch("agent_mailbox_delivery.SessionDelivery.acknowledge") as ack,
              patch("agent_mailbox_delivery.SessionDelivery.retry_rejected") as retry,
              patch("agent_mailbox_delivery.SessionDelivery.claim", return_value=[]) as claim,
              patch("agent_mailbox_hook._continuity_context", return_value=("guide", None, "")),
              patch("agent_shared_memory_bridge.resolve_group_and_siblings", side_effect=self.resolve),
              patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", side_effect=reply) as probe,
              patch.object(sys, "stdin", io.StringIO(json.dumps(self.payload))), redirect_stdout(out)):
            self.assertEqual(0, claude_prompt_hook.main())
        record.assert_called_once()
        self.assertEqual(self.payload, json.loads(record.call_args.args[0]))
        pause.assert_called_once()
        quota.assert_called_once()
        return out.getvalue(), probe, ack.call_count, retry.call_count, claim.call_count

    def test_exact_proof_skips_only_the_idle_mailbox(self):
        result, probe, *effects = self.submit(lambda _, op, q: dict(q, idle=True))
        self.assertEqual(("advisory\n", [0, 0, 0]), (result, effects))
        protocol, operation, query = probe.call_args.args
        self.assertEqual(("--completion-probe", "claude-prompt-idle"), (protocol, operation))
        self.assertEqual({"project", "session", "source", "reference"}, set(query))
        self.assertEqual("test-session", query["session"])
        self.assertNotIn(self.payload["prompt"], str(query))

    def test_foreign_incomplete_and_malformed_proofs_preserve_delivery(self):
        for update in (None, {"session": "other"}, {"source": "/elsewhere"}, {"project": "/other"},
                       {"reference": "other"}, {"idle": 1}, {"extra": True}):
            result, probe, *effects = self.submit(
                lambda _, op, q: None if update is None else {**q, "idle": True, **update})
            probe.assert_called_once()
            self.assertEqual(("advisory\n\nguide\n", [1, 0, 1]), (result, effects))

    def test_quota_and_custom_group_lookup_keep_priority(self):
        for deadline, expected in ((float("inf"), [0, 0, 0]), (1, [0, 1, 1])):
            _, probe, *effects = self.submit(None, deadline)
            probe.assert_not_called()
            self.assertEqual(expected, effects)
        with patch.dict(os.environ, MORU_PROJECTS_JSON=str(self.project / "custom.json")):
            _, probe, *effects = self.submit(None)
            probe.assert_not_called()
            self.assertEqual([1, 0, 1], effects)
        (self.runs / f"{0:032x}").rmdir()
        _, probe, *effects = self.submit(None)
        probe.assert_not_called()
        self.assertEqual([1, 0, 1], effects)

    def _group(self):
        peers = [self.project / f"peer-{i}" for i in range(7)]
        for peer in peers:
            (peer / ".git/objects").mkdir(parents=True)
            (peer / ".git/HEAD").write_text("ref: refs/heads/main\n")
        for run in self.runs.iterdir():
            run.rmdir()
        self.resolve = lambda _: ("group-team", peers)
        return peers

    def test_group_probe_binds_all_eight_projects_after_quota(self):
        from agent_mailbox_reference import ReferenceMailboxStore

        peers = self._group()
        _, old, *effects = self.submit(lambda *_: None)
        old.assert_called_once()
        self.assertEqual([8, 0, 8], effects)
        result, probe, *effects = self.submit(lambda _, op, query: dict(query, idle=True))
        probe.assert_called_once()
        self.assertEqual(("advisory\n", [0, 0, 0]), (result, effects))
        expected = [[str(peer), str(ReferenceMailboxStore(peer).root)] for peer in peers]
        query = probe.call_args.args[2]
        self.assertEqual(expected, query["siblings"])
        self.assertNotIn(self.payload["prompt"], str(query))
        for deadline, expected in ((float("inf"), [0, 0, 0]), (1, [0, 8, 8])):
            _, probe, *effects = self.submit(None, deadline)
            probe.assert_not_called()
            self.assertEqual(expected, effects)

    def test_group_requires_a_complete_current_ordered_proof(self):
        peers = self._group()
        for changed in (lambda pairs: pairs[:-1], lambda pairs: pairs[::-1],
                        lambda pairs: [*pairs[:-1], [pairs[-1][0], "foreign"]]):
            _, _, *effects = self.submit(lambda _, op, q: dict(q, idle=True, siblings=changed(q["siblings"])))
            self.assertEqual([8, 0, 8], effects)

        def drift(_, op, query):
            peers.pop()
            return dict(query, idle=True)

        _, _, *effects = self.submit(drift)
        self.assertEqual([7, 0, 7], effects)
        peers.append(peers[-1])
        _, probe, *effects = self.submit(None)
        probe.assert_not_called()
        self.assertEqual([8, 0, 8], effects)


class UnifiedDeliveryTests(unittest.TestCase):
    def test_failed_outer_output_retries_advisory_guidance_and_claim_once(self):
        import workflow
        from agent_mailbox_reference import ReferenceMailboxStore

        for failure in ("write", "short_write", "flush"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                (root / ".git").mkdir()
                (root / ".moru").mkdir()
                source = root / "guide.md"
                source.write_text("## Live Session Continuity\n\nKeep checks.\n")
                payload = json.dumps({"cwd": str(root), "session_id": "s1"})

                def route(*args):
                    captured = io.StringIO()
                    with redirect_stdout(captured):
                        workflow._print_advisory_once({"command": "triage"}, root, payload)
                    return captured.getvalue()

                def submit(output):
                    with patch.object(sys, "stdin", io.StringIO(payload)), redirect_stdout(output):
                        self.assertEqual(0, claude_prompt_hook.main())
                    return output.getvalue()

                env = {"MORU_STATE_HOME": str(root / "state"), "MORU_LEAD_GUIDANCE_BY_ADAPTER": "0",
                       "MORU_SESSION_ID": "", "MORU_PROJECTS_JSON": str(root / "projects.json")}
                with patch.dict(os.environ, env), patch("agent_mailbox_hook._CONTINUITY_SOURCE", source), \
                        patch("agent_inprocess.run_hook_script_inprocess", side_effect=route), \
                        patch.object(workflow, "render_advisory_markdown", return_value="Route text\n"), \
                        patch("workflow_followup_hint.followup_hint", return_value=""), \
                        patch("agent_lead_keyword.deliver_lead_guidance", return_value=""):
                    store = ReferenceMailboxStore(root)
                    packet = store.enqueue(sender="codex", recipient="claude", kind="task",
                                           body="Mailbox text", ttl_seconds=3600)
                    broken = io.StringIO()
                    error = {"return_value": 1} if failure == "short_write" else {"side_effect": OSError("closed")}
                    with patch.object(broken, "flush" if failure == "flush" else "write", **error), \
                            self.assertRaises(OSError):
                        submit(broken)
                    retry = submit(io.StringIO())
                    self.assertTrue(retry.startswith("Route text\n\n"))
                    self.assertIn("Keep checks.", retry)
                    self.assertIn(packet["message_id"], retry)
                    self.assertEqual("", submit(io.StringIO()))

    def test_malformed_context_discards_only_mailbox_receipts(self):
        from agent_inprocess import prompt_receipt

        recorded = []

        def deliver(payload, runtime):
            prompt_receipt(recorded.append, "undelivered")
            print(json.dumps({"hookSpecificOutput": {"additionalContext": ["invalid"]}}))

        self.assertEqual("advisory\n", self._run(deliver))
        self.assertEqual([], recorded)

    def test_receipt_failure_does_not_interrupt_remaining_receipts(self):
        from agent_inprocess import prompt_receipt

        recorded = []

        def unavailable():
            raise OSError("cache unavailable")

        def deliver(payload, runtime):
            prompt_receipt(unavailable)
            prompt_receipt(recorded.append, "delivered")
            print(json.dumps({"hookSpecificOutput": {"additionalContext": "packet"}}))

        self.assertEqual("advisory\n\npacket\n", self._run(deliver))
        self.assertEqual(["delivered"], recorded)
        prompt_receipt(recorded.append, "standalone")
        self.assertEqual(["delivered", "standalone"], recorded)

    def _run(self, deliver) -> str:
        payload = json.dumps({"cwd": str(ROOT), "session_id": "s1", "prompt": "hello"})
        output = io.StringIO()
        with patch("agent_inprocess.run_hook_script_inprocess", return_value="advisory\n") as route, \
                patch("agent_mailbox_hook.deliver", side_effect=deliver), \
                patch.object(sys, "stdin", io.StringIO(payload)), redirect_stdout(output):
            self.assertEqual(0, claude_prompt_hook.main())
        # The Spill runtime label reaches the route in the unified process too.
        self.assertEqual({"SPILL_AI_TOOL": "claude"}, route.call_args.args[4])
        return output.getvalue()

    def test_runs_the_full_delivery_and_unwraps_its_context(self) -> None:
        seen: list[tuple[dict, str]] = []

        def deliver(payload, runtime):
            seen.append((payload, runtime))
            print(json.dumps({"hookSpecificOutput": {"additionalContext": "packet"}}))
            return 0

        self.assertEqual("advisory\n\npacket\n", self._run(deliver))
        self.assertEqual("hello", seen[0][0]["prompt"])
        self.assertEqual("claude", seen[0][1])

    def test_a_failing_delivery_never_drops_the_advisory(self) -> None:
        def deliver(payload, runtime):
            raise OSError("mailbox unavailable")

        self.assertEqual("advisory\n", self._run(deliver))


if __name__ == "__main__":
    unittest.main()
