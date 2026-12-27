"""Session-targeted Stop through the generated launcher and isolated group stores."""
import fcntl
import json
import subprocess
import unittest

import test_native_stop as stops
from native_mailbox_support import enqueue_run_message, reference, snapshot
from native_pretool_support import encode, result


class StopGroupTests(unittest.TestCase):
    def setUp(self):
        self.case = case = stops.NativeStopTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.peers = [case.base / f"peer-{i}" for i in range(3)]
        for peer in self.peers:
            subprocess.run(["git", "init", "-q", peer], timeout=10, check=True)
        self.last = self.peers[-1]
        self.registry = case.base / "home/.moru/projects.json"
        members = [dict(root=str(root), role="example", aliases=["alt"])
                   for root in [case.project, *self.peers, case.base / "absent"]]
        self.group = dict(id="group", name="Example", aliases=["team"], members=members)
        self.groups(self.group)
        self.env = dict(MORU_SESSION_ID="desktop")
        self.calls = case.base / "home/calls"
        spy = case.bin / "python3"
        spy.write_text('#!/bin/sh\necho "$2" >> "$HOME/calls"\n/bin/cat\nexit 91\n')
        spy.chmod(0o700)
        self.raw = b" \t" + encode(dict(session_id="synthetic-stop", cwd=str(case.project),
                                      hook_event_name="Stop")) + b"\r\n"

    def groups(self, *groups):
        self.registry.write_text(json.dumps(dict(workspace_groups=list(groups))))

    def check(self, runtime, *, replay=False, raw=None, **extra):
        raw = self.raw if raw is None else raw
        case = self.case

        def files():
            return [snapshot(case.base, p) for p in [case.project, *self.peers]]

        before = files()
        self.calls.write_text("")
        options = dict(self.env, payload=raw, **extra)
        trapped = case.hook(runtime, PATH=str(case.bin), **options)
        self.assertEqual((91, raw, b"") if replay else (0, b"", b""), result(trapped))
        self.assertEqual([runtime + "-stop-gate"] if replay else [], self.calls.read_text().splitlines())
        self.assertEqual(before, files())
        if not replay:
            self.assertEqual(result(trapped), result(case.hook(runtime, backend="python", **options)))
            self.assertEqual(before, files())

    def test_member_and_nonmember_with_aliases_and_absent_members(self):
        for runtime in ("claude", "codex"):
            self.groups(dict(self.group, members=self.group["members"][1:]))
            self.check(runtime)
            self.groups(self.group)
            self.check(runtime)

    def test_possible_ancestor_leader_declines_only_targeted_claude(self):
        owner = self.case.base / ".moru/hq/owner.json"
        owner.parent.mkdir(parents=True)
        owner.write_text("{")
        self.check("claude", replay=True)
        self.case.parity("claude", payload=self.raw, **self.env)
        self.check("codex")
        self.env.clear()
        self.check("claude")

    def test_last_sibling_lock_and_unknown_groups(self):
        directory = self.last / ".moru/agent-mailbox"
        directory.mkdir(parents=True)
        lock = directory / ".mailbox.lock"
        for runtime in ("claude", "codex"):
            self.groups(self.group)
            self.check(runtime, replay=True)
            with lock.open("a+b") as file:
                fcntl.flock(file, fcntl.LOCK_EX)
                self.check(runtime, replay=True)
            self.check(runtime)
            self.check(runtime, replay=True, PYTHONWARNINGS="default")
            self.check(runtime, replay=True, raw=b" {bad json")
            self.case.parity(runtime, payload=b" {bad json", **self.env)
            self.check(runtime, replay=True, MORU_PROJECTS_JSON=str(self.registry))
            self.check(runtime, replay=True, raw=encode(dict(json.loads(self.raw), approval_pending=True)))
            lock.unlink()
            for groups in ((self.group, self.group), (dict(self.group, aliases=[1]),),
                           (dict(self.group, members=[dict(project="named")]),)):
                self.groups(*groups)
                self.check(runtime, replay=True)

    def test_empty_group_does_not_suppress_a_local_reminder(self):
        for runtime in ("claude", "codex"):
            run = self.case.completed(runtime, remaining=True)
            members = [dict(root=str(run.project)), *self.group["members"][1:]]
            self.groups(dict(self.group, members=members))
            payload = dict(cwd=str(run.project), session_id="bound-session", hook_event_name="Stop")
            before = snapshot(self.case.base, run.project)
            trapped = self.case.hook(runtime, run.project, PATH=str(self.case.bin), payload=payload, **self.env)
            self.assertEqual((91, encode(payload), b""), result(trapped))
            self.assertEqual(before, snapshot(self.case.base, run.project))
            self.case.parity(runtime, run.project, payload=payload, **self.env)

    def test_last_sibling_reference_delivery_and_lease(self):
        store = reference(self.case.base, self.last)
        for runtime in ("claude", "codex"):
            packet = store.enqueue(sender="grok", recipient=runtime, kind="task", body="Targeted",
                                   ttl_seconds=3600, moru_session_id="desktop")
            self.check(runtime, replay=True)
            done = self.case.parity(runtime, payload=self.raw, **self.env)
            self.assertIn(packet["message_id"].encode(), done.stdout)
            self.assertTrue(list(store.lease_dir(runtime).glob("*.json")))
            self.check(runtime, replay=True)

    def test_last_sibling_run_inbox(self):
        for runtime in ("claude", "codex"):
            packet = enqueue_run_message(self.last, runtime, target="desktop")
            self.check(runtime, replay=True)
            done = self.case.hook(runtime, payload=self.raw, **self.env)
            self.assertIn(packet["message_id"].encode(), done.stdout)
