"""Only a fully scanned, locked group can finish a prompt without Python."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agent_mailbox_reference import ReferenceMailboxStore
from test_native_prompt_history import history
from test_native_prompt_submit import ARGS, PromptFixture


class PromptGroups(PromptFixture):
    def setUp(self):
        super().setUp()
        history(self.project, 4)
        self.registry = self.state / "projects.json"
        self.peers = [self.home / f"peer-{i}" for i in range(3)]
        for peer in self.peers:
            peer.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=peer, env=self.env, check=True)
        self.spec = dict(id="team", name="example", lead_role="main", aliases=["example"],
                         members=[dict(root=str(path), role="example", aliases=["alt"])
                                  for path in [self.project, *self.peers, self.home / "gone"]])

    def groups(self, *specs):
        self.registry.write_text(json.dumps(dict(workspace_groups=list(specs))))

    def test_literal_groups_and_unrelated_aliases(self):
        for runtime in ARGS:
            self.warm(runtime)
            self.groups(dict(self.spec, members=self.spec["members"][1:]))
            self.compare(runtime, self.raw(), native=True)
            self.groups(self.spec)
            self.compare(runtime, self.raw(), native=True)
        self.assertTrue(all(not (p / ".moru").exists() for p in self.peers))

    def test_last_sibling_delivery_and_lease_still_replay(self):
        self.groups(self.spec)
        with patch.dict(os.environ, self.env, clear=True):
            store = ReferenceMailboxStore(self.peers[-1])
        for runtime in ARGS:
            self.warm(runtime)
            with patch.dict(os.environ, self.env, clear=True):
                store.enqueue(sender="grok", recipient=runtime, kind="task", body="Peer note.", ttl_seconds=3600)
            self.assertIn(b"Peer note.", self.compare(runtime, self.raw(), native=False)[1])
            self.assertTrue(list(store.lease_dir(runtime).glob("*.json")))

    def test_peer_lock_unknown_fields_and_overlapping_groups(self):
        self.warm("codex")
        local = self.peers[-1] / ".moru/agent-mailbox"
        local.mkdir(parents=True)
        lock = local / ".mailbox.lock"
        self.groups(self.spec)
        self.compare("codex", self.raw(), native=False)
        self.assertTrue(lock.exists())
        self.compare("codex", self.raw(), native=True)
        with lock.open("rb") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            before = self.snapshot()
            raw = self.raw("different")
            self.assertEqual((91, b"", b""), self.call("codex", raw, trap=True))
            self.assertEqual(before, self.snapshot())
            for name, expected in (("calls", b"x"), ("raw", raw)):
                marker = self.case / name
                self.assertEqual(expected, marker.read_bytes())
                marker.unlink()
        for groups in ((self.spec, self.spec), (dict(self.spec, aliases=[1]),),
                       (dict(self.spec, unexpected=True),), (dict(self.spec, members=[dict(project="alias")]),)):
            self.groups(*groups)
            self.compare("codex", self.raw(), native=False)
