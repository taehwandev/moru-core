"""Quiet-path proof and effectful mailbox differential checks on real entrypoints."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from native_mailbox_support import invoke, reference, restore, snapshot, stable, warm
from native_pretool_support import environment, prepare_bash, result


class NativeMailboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="native-mailbox-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.launcher, self.project = prepare_bash(self.base)
        scoped = patch.dict(os.environ, environment(self.base), clear=True)
        scoped.start()
        self.addCleanup(scoped.stop)
        self.bin = self.base / "git-only"
        self.bin.mkdir()
        (self.bin / "git").symlink_to(shutil.which("git"))
        for runtime in ("claude", "codex"):
            warm(self.launcher, self.base, self.project, runtime)
        self.store = reference(self.base, self.project)

    def run_hook(self, **kwargs):
        return invoke(self.launcher, self.base, self.project, **kwargs)

    def test_unified_prompt_requires_empty_run_and_reference_inboxes_and_no_lease(self):
        from agent_mailbox_hook import _idle_claude_inboxes
        from agent_mailbox_delivery import SessionDelivery

        delivery = SessionDelivery(self.project, "claude", "synthetic-mailbox")
        root = self.project / ".moru/agent-mailbox"
        for i in range(8):
            run = root / "runs" / f"{i:032x}"
            run.mkdir(parents=True, exist_ok=True)
        for store in (root, self.store.root):
            (store / ".mailbox.lock").touch()
        before = snapshot(self.base, self.project)
        self.assertTrue(_idle_claude_inboxes(delivery))
        self.assertEqual(before, snapshot(self.base, self.project))
        for path in (run / "inbox", self.store.root / "inbox", root / "leases", self.store.root / "leases"):
            inbox = path / "claude"
            inbox.mkdir(parents=True, exist_ok=True)
            pending = inbox / "unknown.json"
            pending.write_text("{}")
            self.assertFalse(_idle_claude_inboxes(delivery))
            pending.unlink()
        self.assertTrue(_idle_claude_inboxes(delivery))
        self.assertFalse(_idle_claude_inboxes(SessionDelivery(self.project, "claude", "new-session")))

    def test_group_idle_proof_checks_last_sibling_locks_runs_and_leases(self):
        from agent_mailbox_delivery import SessionDelivery
        from agent_mailbox_hook import _idle_claude_inboxes

        delivery = SessionDelivery(self.project, "claude", "synthetic-mailbox")
        peers = [self.base / f"peer-{n}" for n in range(3)]
        for peer in peers:
            (peer / ".git/objects").mkdir(parents=True)
            (peer / ".git/HEAD").write_text("ref: refs/heads/main\n")
        registry = self.base / "home/.moru/projects.json"
        registry.write_text(json.dumps({
            "projects": {"last": {"path": str(peers[-1])}},
            "workspace_groups": {"team": {"members": [
                {"root": str(self.project), "aliases": ["primary"]},
                {"root": str(peers[0])}, {"path": str(peers[1])}, {"project": "last"},
            ]}},
        }))
        local = peers[-1] / ".moru/agent-mailbox"
        shared = reference(self.base, peers[-1]).root
        for store in (self.project / ".moru/agent-mailbox", self.store.root, local, shared):
            store.mkdir(parents=True, exist_ok=True)
            (store / ".mailbox.lock").touch()
        self.assertTrue(_idle_claude_inboxes(delivery))
        self.assertFalse((peers[0] / ".moru").exists())
        with (shared / ".mailbox.lock").open("rb") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertFalse(_idle_claude_inboxes(delivery))
        for path in (local / "runs" / ("a" * 32) / "inbox", shared / "inbox", local / "leases", shared / "leases"):
            folder = path / "claude"
            folder.mkdir(parents=True, exist_ok=True)
            pending = folder / "pending.json"
            pending.write_text("{}")
            self.assertFalse(_idle_claude_inboxes(delivery))
            self.assertTrue(pending.is_file())
            pending.unlink()
        self.assertTrue(_idle_claude_inboxes(delivery))

    def parity(self, **kwargs):
        before = snapshot(self.base, self.project)
        expected = self.run_hook(backend="python", **kwargs)
        expected_state = stable(snapshot(self.base, self.project))
        restore(self.base, self.project, before)
        actual = self.run_hook(**kwargs)
        self.assertEqual(result(expected), result(actual))
        self.assertEqual(expected_state, stable(snapshot(self.base, self.project)))
        return actual

    def fallback(self, **kwargs):
        before = snapshot(self.base, self.project)
        self.assertEqual(127, self.run_hook(PATH=str(self.bin), **kwargs).returncode)
        self.assertEqual(before, snapshot(self.base, self.project))
        return self.parity(**kwargs)

    def test_repeated_deliver_and_ack_are_native_without_state_changes(self):
        child = self.project / "child"
        child.mkdir()
        before = snapshot(self.base, self.project)
        for runtime in ("claude", "codex"):
            for action in ("deliver", "ack"):
                payload = {"cwd": str(child), "session_id": "synthetic-mailbox"}
                self.assertEqual((0, b"", b""), result(self.run_hook(
                    runtime=runtime, action=action, payload=payload, PATH=str(self.bin))))
                self.parity(runtime=runtime, action=action, payload=payload)
        self.assertEqual(before, snapshot(self.base, self.project))

    def test_ack_runtime_forms_are_native_only_for_empty_queues(self):
        for runtime in ("grok", "antigravity", "claude", "codex"):
            before = snapshot(self.base, self.project)
            for form in (["ack", "--runtime", runtime], ["--runtime", runtime, "ack"],
                         ["ack", f"--runtime={runtime}"], [f"--runtime={runtime}", "ack"]):
                with self.subTest(form=form):
                    args = ["mailbox-hook", *form]
                    self.assertEqual((0, b"", b""), result(self.run_hook(args=args, PATH=str(self.bin))))
                    self.parity(args=args)
                    self.assertEqual(before, snapshot(self.base, self.project))
            leases = self.store.root / "leases" / runtime
            leases.mkdir(parents=True, exist_ok=True)
            orphan = leases / "orphan.json"
            orphan.write_text("{}")
            self.fallback(args=["mailbox-hook", f"--runtime={runtime}", "ack"])
            self.assertFalse(orphan.exists())

    def test_deliver_runtime_forms_with_blank_prompts_preserve_state(self):
        before = snapshot(self.base, self.project)
        for runtime in ("claude", "codex"):
            forms = (["deliver", "--runtime", runtime], ["--runtime", runtime, "deliver"],
                     ["deliver", f"--runtime={runtime}"], [f"--runtime={runtime}", "deliver"])
            for form, prompt in zip(forms, (None, "", " \t\n", "\u3000\x1c")):
                with self.subTest(form=form, prompt=prompt):
                    payload = {"cwd": str(self.project), "session_id": "synthetic-mailbox", "prompt": prompt}
                    if runtime == "codex":
                        payload.update(user_prompt=prompt, userPrompt=prompt)
                    args = ["mailbox-hook", *form]
                    self.assertEqual((0, b"", b""), result(self.run_hook(
                        args=args, payload=payload, PATH=str(self.bin))))
                    self.parity(args=args, payload=payload)
                    self.assertEqual(before, snapshot(self.base, self.project))

    def test_warm_delivery_still_records_new_prompts(self):
        from claude_pretool_auto_start import current_request
        for runtime in ("claude", "codex"):
            payload = {"cwd": str(self.project), "session_id": "synthetic-mailbox",
                       "prompt": f"Synthetic {runtime} request"}
            self.assertEqual(127, self.run_hook(runtime=runtime, payload=payload,
                                                PATH=str(self.bin)).returncode)
            self.assertEqual(0, self.run_hook(runtime=runtime, payload=payload).returncode)
            self.assertEqual(payload["prompt"], current_request(payload["session_id"]))
        for key in ("user_prompt", "userPrompt"):
            self.fallback(args=["mailbox-hook", "--runtime=codex", "deliver"],
                          payload={"cwd": str(self.project), "session_id": "synthetic-mailbox",
                                   "prompt": "", key: "Synthetic request"})
        for prompt in (False, [], "<system-reminder>synthetic</system-reminder>"):
            self.fallback(payload={"cwd": str(self.project), "session_id": "synthetic-mailbox",
                                   "prompt": prompt})

    def test_workspace_delivery_checks_sibling_even_with_empty_primary(self):
        sibling = self.base / "sibling"
        sibling.mkdir()
        registry = self.base / "home/.moru/projects.json"
        registry.write_text(json.dumps({"workspace_groups": {"team": {
            "members": [{"root": str(p)} for p in (self.project, sibling)]}}}))
        packet = reference(self.base, sibling).enqueue(
            sender="codex", recipient="claude", kind="task", body="Sibling request", ttl_seconds=3600)
        self.assertEqual(127, self.run_hook(PATH=str(self.bin)).returncode)
        self.assertIn(packet["message_id"].encode(), self.run_hook().stdout)

    def test_quiet_delivery_accepts_only_proven_group_free_registry(self):
        registry = self.base / "home/.moru/projects.json"
        for value in ({}, {"workspace_groups": []}, {"workspace_groups": {}}):
            registry.write_text(json.dumps(value))
            self.assertEqual((0, b"", b""), result(self.run_hook(PATH=str(self.bin))))
        registry.write_text("{")
        self.assertEqual(127, self.run_hook(PATH=str(self.bin)).returncode)
        registry.unlink()
        self.assertEqual(127, self.run_hook(PATH=str(self.bin),
                                            MORU_PROJECTS_JSON=str(self.base / "override")).returncode)

    def test_unrelated_groups_keep_warm_delivery_native_for_repository_children(self):
        registry = self.base / "home/.moru/projects.json"
        other = self.base / "other"
        other.mkdir()
        child = self.project / "child"
        child.mkdir()
        for groups in ({"team": {"members": [{"path": str(other)}]}},
                       [{"id": "team", "lead_role": "core", "members": [{"role": "core", "root": str(other)}]}],
                       [{"name": "team", "members": [{"root": str(other)}]}]):
            registry.write_text(json.dumps({"workspace_groups": groups}))
            for runtime in ("claude", "codex"):
                payload = {"cwd": str(child), "session_id": "synthetic-mailbox"}
                self.assertEqual((0, b"", b""), result(self.run_hook(
                    runtime=runtime, payload=payload, PATH=str(self.bin))))
                self.parity(runtime=runtime, payload=payload)
        packet = self.store.enqueue(sender="codex", recipient="claude", kind="task",
                                    body="Still deliver", ttl_seconds=3600)
        self.assertIn(packet["message_id"].encode(), self.fallback().stdout)

    def test_possible_membership_and_uncertain_group_shapes_replay(self):
        registry = self.base / "home/.moru/projects.json"
        other = self.base / "other"
        other.mkdir()
        alias = self.base / "alias"
        alias.symlink_to(self.project, target_is_directory=True)
        member = {"root": str(other)}
        valid = {"id": "team", "members": [member]}
        child = self.project / "child"
        child.mkdir()
        payload = {"cwd": str(child), "session_id": "synthetic-mailbox"}
        for groups in (None, False, [None], [dict(valid, members=[])], [dict(valid, unknown=True)],
                       [{"members": [member]}], [valid] * 33, [dict(valid, members=[member] * 65)],
                       *([dict(valid, members=[member, suspect])] for suspect in (
                           {"root": str(self.project)}, {"root": str(alias)}, {"project": "alias"},
                           {"root": str(other), "path": str(self.project)}, {"root": "relative"},
                           {"path": str(self.base / "missing")}, {}, 1))):
            with self.subTest(groups=groups):
                registry.write_text(json.dumps({"workspace_groups": groups}))
                self.assertEqual(127, self.run_hook(payload=payload, PATH=str(self.bin)).returncode)

    def test_missing_changed_and_malformed_guidance_use_python(self):
        for runtime in ("claude", "codex"):
            identity = hashlib.sha256((runtime + ":synthetic-mailbox").encode()).hexdigest()
            path = self.store.root / "guidance" / (identity + ".json")
            original = path.read_bytes()
            for content in (None, b"{broken", b'{"sha256":"changed"}'):
                if content is None: path.unlink()
                else: path.write_bytes(content)
                done = self.fallback(runtime=runtime)
                self.assertEqual(0, done.returncode)
                path.write_bytes(original)

    def test_first_prompt_and_unusual_payload_shapes_preserve_output(self):
        done = self.fallback(payload={"cwd": str(self.project), "session_id": "new-session"})
        self.assertIn(b"Current shared continuation guidance", done.stdout)
        for payload in (b"{broken", b"[]", b"null", {}, {"cwd": str(self.project)},
                        {"cwd": str(self.project), "session_id": 17},
                        {"cwd": str(self.project), "session_id": "session-한글"}):
            with self.subTest(payload=payload): self.fallback(payload=payload)

    def test_packets_are_delivered_then_acknowledged_by_python(self):
        packet = self.store.enqueue(sender="codex", recipient="claude", kind="task",
                                    body="Synthetic reference only.", ttl_seconds=3600)
        done = self.fallback()
        self.assertIn(packet["message_id"].encode(), done.stdout)
        self.assertTrue((self.store.root / "inbox/claude" / (packet["message_id"] + ".json")).is_file())
        self.fallback(action="ack")
        self.assertFalse((self.store.root / "inbox/claude" / (packet["message_id"] + ".json")).exists())
        self.assertTrue((self.store.root / "acked/claude" / (packet["message_id"] + ".json")).is_file())

    def _assert_reference_delivery(self, store, payload, runtime):
        options = {"runtime": runtime, "payload": payload}
        for action in ("deliver", "ack"):
            done = self.run_hook(action=action, PATH=str(self.bin), **options)
            self.assertEqual((0, b"", b""), result(done))
        packet = store.enqueue(sender="hq", recipient=runtime, kind="result",
                               body="Path-bound reference", ttl_seconds=3600)
        self.assertIn(packet["message_id"].encode(), self.fallback(**options).stdout)
        receipt = store.root / "acked" / runtime / (packet["message_id"] + ".json")
        self.assertFalse(receipt.exists())
        self.fallback(action="ack", **options)
        self.assertTrue(receipt.is_file())

    def test_payload_case_selects_both_guidance_and_reference_receipts(self):
        alias = self.project.with_name(self.project.name.swapcase())
        if not alias.is_dir() or not alias.samefile(self.project):
            self.skipTest("filesystem is case sensitive")
        store = reference(self.base, alias)
        self.assertNotEqual(self.store.root, store.root)
        payload = {"cwd": str(alias), "session_id": "synthetic-mailbox"}
        # Only the original spelling was warmed in setUp.
        self.assertIn(b"Current shared continuation guidance", self.fallback(payload=payload).stdout)
        # Opening the new reference store for the first time creates its lock.
        self.assertEqual((0, b"", b""), result(self.parity(payload=payload)))
        self._assert_reference_delivery(store, payload, "claude")
        self.assertEqual(0, self.store.status("claude")["acked"])

    def test_relative_symlink_is_resolved_before_parent_for_delivery_and_ack(self):
        (self.project / "child").mkdir()
        link = self.base / "alias"
        link.symlink_to(Path(self.project.name) / "child", target_is_directory=True)
        payload = {"cwd": str(link / ".."), "session_id": "synthetic-mailbox"}
        self._assert_reference_delivery(self.store, payload, "codex")

    def test_uncertain_directory_and_repository_marker_replay_original_payload(self):
        python = self.bin / "python3"
        python.write_text("#!/bin/sh\nexec /bin/cat\n")
        python.chmod(0o755)
        child = self.project / "child"
        child.mkdir()
        (child / ".git").symlink_to(".git")
        loop = self.project / "loop"
        loop.symlink_to("loop")
        before = snapshot(self.base, self.project)
        for cwd in (child, loop, self.project / "missing", self.project / "AGENTS.md" / ".."):
            payload = {"cwd": str(cwd), "session_id": "synthetic-mailbox"}
            raw = json.dumps(payload, ensure_ascii=False).encode() + b"\r\n"
            for action in ("deliver", "ack"):
                with self.subTest(cwd=cwd, action=action):
                    done = self.run_hook(action=action, payload=raw, PATH=str(self.bin))
                    self.assertEqual((0, raw, b""), result(done))
        self.assertEqual(before, snapshot(self.base, self.project))

    def test_queue_metadata_keeps_warm_callbacks_native_until_a_packet_arrives(self):
        from native_mailbox_support import enqueue_run_message
        local = self.project / ".moru/agent-mailbox"
        run = local / "runs" / ("b" * 32)
        for queue in (run / "inbox/claude", local / "leases/claude",
                      self.store.root / "inbox/claude", self.store.root / "leases/claude"):
            queue.mkdir(parents=True, exist_ok=True)
            (queue / ".DS_Store").touch()
            (queue / "pending.json.tmp").touch()
        (local / ".mailbox.lock").touch()
        before = snapshot(self.base, self.project)
        stop = dict(args=["claude-stop-gate"], MORU_CLAUDE_STOP_GATE="0")
        status = ["agent-mailbox", "status", "--runtime", "claude", "--to-moru-session=session"]
        for options in ({}, {"action": "ack"}, stop):
            self.assertEqual((0, b"", b""), result(self.run_hook(PATH=str(self.bin), **options)))
        self.assertEqual((0, b"[]\n", b""), result(self.run_hook(args=status, PATH=str(self.bin))))
        self.assertEqual(before, snapshot(self.base, self.project))

        packet = enqueue_run_message(self.project, "claude")
        self.assertEqual(127, self.run_hook(args=status, PATH=str(self.bin)).returncode)
        self.assertIn(packet["message_id"].encode(), self.fallback().stdout)
        self.fallback(**stop)
        self.assertTrue((run / "acked/claude" / (packet["message_id"] + ".json")).is_file())
        self.assertEqual((0, b"", b""), result(self.run_hook(PATH=str(self.bin))))

    def test_queue_metadata_defers_ambiguous_entries_and_bounds_total_work(self):
        inbox = self.store.root / "inbox/claude"
        leases = self.store.root / "leases/claude"
        for directory in (inbox, leases):
            directory.mkdir(parents=True, exist_ok=True)
            (directory / ".DS_Store").touch()
            for name in (".json", ".hidden.json", "packet.JSON", "mixed.JsoN", "name.json "):
                path = directory / name
                path.touch()
                with self.subTest(directory=directory, name=name):
                    self.assertEqual(127, self.run_hook(action="ack", PATH=str(self.bin)).returncode)
                path.unlink()
        target = self.base / "metadata"
        target.touch()
        path = leases / "ambiguous.tmp"
        path.symlink_to(target)
        self.assertEqual(127, self.run_hook(PATH=str(self.bin)).returncode)
        path.unlink()
        os.link(target, path)
        self.assertEqual(127, self.run_hook(PATH=str(self.bin)).returncode)
        path.unlink()
        path.mkdir()
        self.assertEqual(127, self.run_hook(PATH=str(self.bin)).returncode)
        path.rmdir()
        for index in range(126):
            (inbox / f"{index}.tmp").touch()
        self.assertEqual((0, b"", b""), result(self.run_hook(PATH=str(self.bin))))
        (leases / "overflow.tmp").touch()
        self.assertEqual(127, self.run_hook(PATH=str(self.bin)).returncode)

    def test_run_inbox_requires_delivery_even_with_no_outstanding_leases(self):
        from native_mailbox_support import enqueue_run_message
        packet = enqueue_run_message(self.project, "claude")
        local = self.project / ".moru/agent-mailbox"
        run = local / "runs" / packet["source_run_id"]
        name = packet["message_id"] + ".json"
        self.assertTrue((local / ".mailbox.lock").is_file())
        self.assertFalse((local / "leases/claude" / name).exists())
        self.assertEqual((0, b"", b""), result(self.run_hook(runtime="codex", PATH=str(self.bin))))
        self.assertIn(packet["message_id"].encode(), self.fallback().stdout)
        self.assertTrue((run / "inbox/claude" / name).is_file())
        self.fallback(action="ack")
        self.assertTrue((run / "acked/claude" / name).is_file())
        self.assertEqual((0, b"", b""), result(self.run_hook(PATH=str(self.bin))))

    def test_run_inbox_quarantine_and_unsafe_directories_replay(self):
        local = self.project / ".moru/agent-mailbox"
        run = local / "runs" / ("a" * 32)
        inbox = run / "inbox/claude"
        inbox.mkdir(parents=True)
        (local / ".mailbox.lock").touch()
        (inbox / "broken.json").write_text("{broken")
        self.fallback()
        self.assertTrue((run / "rejected/claude/broken.json").exists())
        inbox.rmdir()
        inbox.symlink_to(self.base / "absent")
        self.fallback()
        inbox.unlink()
        for index in range(64):
            (local / "runs" / f"{index:032x}").mkdir()
        self.fallback()

    def test_malformed_local_packets_and_orphan_leases_keep_cleanup(self):
        local = self.project / ".moru/agent-mailbox"
        inbox = local / "inbox/claude"
        inbox.mkdir(parents=True)
        (inbox / "invalid.json").write_text("{broken")
        self.fallback()
        leases = self.store.root / "leases/claude"
        leases.mkdir(parents=True, exist_ok=True)
        (leases / "orphan.json").write_text("{}")
        self.fallback(action="ack")
        self.assertFalse((leases / "orphan.json").exists())

    def test_task_pause_and_turn_budget_reset_remain_effectful(self):
        tasks = self.project / ".moru/agent-mailbox/task-continuation"
        tasks.mkdir(parents=True)
        record = tasks / ("a" * 32 + ".json")
        identity = {"runtime": "claude", "session_id": "synthetic-mailbox"}
        budget = tasks / (hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest() + ".budget")
        record.write_text(json.dumps({"identity": identity, "status": "armed"}))
        budget.write_text("used")
        self.fallback()
        self.assertEqual("paused", json.loads(record.read_text())["status"])
        self.assertFalse(budget.exists())

    def test_missing_lock_symlinks_and_busy_lock_do_not_bypass_python(self):
        lock = self.store.root / ".mailbox.lock"
        lock.unlink()
        self.fallback()
        outside = self.base / "outside-lock"
        lock.replace(outside)
        lock.symlink_to(outside)
        self.fallback()
        lock.unlink()
        outside.replace(lock)
        with lock.open("rb") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            self.assertEqual(127, self.run_hook(PATH=str(self.bin)).returncode)

    def test_empty_task_root_is_native_but_unknown_entries_require_python(self):
        tasks = self.project / ".moru/agent-mailbox/task-continuation"
        tasks.mkdir(parents=True)
        self.parity()  # Python creates the task lock once.
        self.assertEqual((0, b"", b""), result(self.run_hook(PATH=str(self.bin))))
        (tasks / "unknown").write_text("unknown state")
        self.fallback()

    def prime_local_mailbox(self):
        # Warm delivery can leave the local store absent. Once it appears,
        # Python must create its lock before any task can be proved idle.
        local = self.project / ".moru/agent-mailbox"
        local.mkdir(parents=True, exist_ok=True)
        self.assertFalse((local / ".mailbox.lock").exists())
        self.fallback()
        self.assertTrue((local / ".mailbox.lock").is_file())

    def test_blank_prompt_skips_only_locked_inactive_history_without_budgets(self):
        from agent_mailbox_task import TaskContinuation

        self.prime_local_mailbox()
        for runtime in ("claude", "codex"):
            identity = {"runtime": runtime, "session_id": "synthetic-mailbox"}
            tasks = TaskContinuation(self.project, identity)
            tasks.root.mkdir(parents=True, exist_ok=True)
            # Creating local history also makes the local mailbox subject to locking.
            (tasks.root.parent / ".mailbox.lock").touch()
            lock = tasks.root / ".tasks.lock"
            lock.touch()
            for i, status in enumerate(("paused", "continued", "completed")):
                key = f"{i:032x}"
                record = {"identity": identity, "status": status, "binding": {},
                          "packet": {"message_id": key, "recipient": runtime, "kind": "task"}}
                tasks.path(key).write_text(json.dumps(record))
            before = snapshot(self.base, self.project)
            self.assertEqual((0, b"", b""), result(self.run_hook(runtime=runtime, PATH=str(self.bin))))
            self.parity(runtime=runtime)
            self.assertEqual(before, snapshot(self.base, self.project))
            with lock.open("rb") as stream:
                fcntl.flock(stream, fcntl.LOCK_EX)
                self.assertEqual(127, self.run_hook(runtime=runtime, PATH=str(self.bin)).returncode)
            tasks.budget.write_text(json.dumps({"message_id": key}))
            self.fallback(runtime=runtime)
            self.assertFalse(tasks.budget.exists())
            foreign = tasks.root / ("d" * 64 + ".budget")
            foreign.write_text("{}")
            self.fallback(runtime=runtime)
            self.assertTrue(foreign.exists())
            foreign.unlink()
            tasks.path(key).write_text(json.dumps(dict(record, status="armed")))
            self.fallback(runtime=runtime)
            self.assertEqual("paused", json.loads(tasks.path(key).read_text())["status"])

    def test_blank_prompt_defers_malformed_linked_and_excessive_history(self):
        self.prime_local_mailbox()
        root = self.project / ".moru/agent-mailbox/task-continuation"
        root.mkdir(parents=True, exist_ok=True)
        (root.parent / ".mailbox.lock").touch()
        (root / ".tasks.lock").touch()
        key = "0" * 32
        path = root / (key + ".json")
        record = {"status": "paused", "identity": {"runtime": "claude", "session_id": "synthetic-mailbox"},
                  "binding": {}, "packet": {"message_id": key, "recipient": "claude", "kind": "task"}}
        for invalid in ("{", "{}", json.dumps(dict(record, status="unknown")),
                        json.dumps(dict(record, extra=True)), json.dumps(dict(record, binding=[])),
                        json.dumps(dict(record, packet=dict(record["packet"], message_id="f" * 32)))):
            path.write_text(invalid)
            self.assertEqual(127, self.run_hook(PATH=str(self.bin)).returncode)
        path.unlink()
        outside = self.base / "history"
        outside.write_text(json.dumps(record))
        path.symlink_to(outside)
        self.assertEqual(127, self.run_hook(PATH=str(self.bin)).returncode)
        path.unlink()
        for i in range(65):
            key = f"{i:032x}"
            record["packet"]["message_id"] = key
            (root / (key + ".json")).write_text(json.dumps(record))
            if i == 63:
                self.assertEqual((0, b"", b""), result(self.run_hook(PATH=str(self.bin))))
        self.assertEqual(127, self.run_hook(PATH=str(self.bin)).returncode)

    def test_extra_arguments_and_python_environment_use_compatibility(self):
        self.fallback(args=["mailbox-hook", "--runtime", "claude", "deliver", "--runtime=claude"])
        self.fallback(PYTHONPATH="synthetic")

    def test_linked_worktree_uses_the_same_reference_mailbox(self):
        env = environment(self.base)
        for args in (["-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid",
                      "commit", "--allow-empty", "-qm", "fixture"],
                     ["worktree", "add", "-qb", "fixture-linked", str(self.base / "linked")]):
            subprocess.run(["git", "-C", str(self.project), *args], check=True,
                           capture_output=True, env=env, timeout=8)
        linked = self.base / "linked"
        self.assertEqual(self.store.repository_id, reference(self.base, linked).repository_id)
        done = invoke(self.launcher, self.base, linked, PATH=str(self.bin))
        self.assertEqual((0, b"", b""), result(done))
        packet = self.store.enqueue(sender="codex", recipient="claude", kind="task",
                                    body="Linked reference.", ttl_seconds=3600)
        done = invoke(self.launcher, self.base, linked)
        self.assertIn(packet["message_id"].encode(), done.stdout)
