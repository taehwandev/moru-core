"""Real launcher parity for linked Claude edit observations with failed history."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from native_pretool_support import encode, environment, invoke, prepare_bash, result
from test_agent_continuation_checkpoint import initialize_git

POST = "claude-continuation-hook"
SILENT = (0, b"", b"")


class FailedEditTests(unittest.TestCase):
    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, env=self.env, check=True,
                       timeout=15, capture_output=True)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.launcher, self.main = prepare_bash(self.base)
        self.env = environment(self.base)
        self.root = self.main
        (self.main / "src").mkdir()
        (self.main / "src/수정.swift").write_bytes(b"first")
        (self.main / "sibling").write_bytes(b"other")
        with patch.dict(os.environ, self.env, clear=True):
            initialize_git(self.main)
        self.git("worktree", "add", "-qb", "topic", str(self.base / "linked"))
        self.root = self.base / "linked"
        self.target = self.root / "src/수정.swift"
        self.state = self.root / ".moru"
        self.registry = self.state / "run-registry.json"
        self.marker = self.state / "claude-pretool-gate/me.edited"
        self.marker.parent.mkdir(parents=True)
        self.marker.touch()
        for lock in (".state.lock.lock", ".run-registry.json.lock"):
            (self.state / lock).touch()
        self.rows = [self.bind("a", "failed", "me"), self.bind("b", "running", "another")]
        self.register()
        self.event = dict(cwd=str(self.root), session_id="me", hook_event_name="PostToolUse",
                          tool_name="Edit", tool_use_id="id", tool_input={"file_path": str(self.target)})
        python = self.base / "python3"
        python.write_text("#!/bin/sh\n/bin/cat\nexit 73\n")
        python.chmod(0o700)

    def bind(self, letter, state, session):
        run = letter * 32
        evidence = self.state / "runs" / run / "preflight.json"
        evidence.parent.mkdir(parents=True)
        evidence.with_name(".checkpoint-transaction.lock").touch()
        bound = dict(runtime="claude", session_id=session, resume_generation=1)
        evidence.write_text(json.dumps(dict(project=str(self.root), agent_run_id=run, runtime_session=bound)))
        return dict(run_id=run, evidence_name=evidence.name, state=state, resume_generation=1,
                    evidence_key=hashlib.sha256(bytes(evidence.relative_to(self.root))).hexdigest(),
                    project_id=hashlib.sha256(bytes(self.root)).hexdigest())

    def register(self):
        self.registry.write_text(json.dumps(dict(schema_version=1, runs=self.rows)))

    def snapshot(self):
        return {p: (p.lstat().st_mode, os.readlink(p) if p.is_symlink() else
                    p.read_bytes() if p.is_file() else None) for p in self.base.rglob("*")}

    def check(self, native, *, compare=True, **fields):
        raw = b" \t" + encode(dict(self.event, **fields)) + b"\n"
        before = self.snapshot()
        if compare:
            expected = result(invoke(self.launcher, self.base, self.root, POST, raw, backend="python"))
            self.assertEqual(SILENT, expected)
            self.assertEqual(before, self.snapshot())
        actual = result(invoke(self.launcher, self.base, self.root, POST, raw, PATH=str(self.base)))
        self.assertEqual(SILENT if native else (73, raw, b""), actual)
        self.assertEqual(before, self.snapshot())

    def test_pending_and_terminal(self):
        run = self.state / "runs" / self.rows[0]["run_id"]
        for name in ("continuation.json", ".mutation-baseline.json"):
            (run / name).write_bytes(b'{"pending":"keep"}')
        self.check(True)
        self.check(True, tool_name="Write", hook_event_name="PostToolUseFailure")
        retired = self.bind("c", "cancelled", "past")
        path = self.state / "runs" / retired["run_id"] / "preflight.json"
        path.unlink()
        self.rows.append(retired)
        self.register()
        self.check(True)
        path.symlink_to(self.target)
        self.check(False)
        path.unlink()
        with patch.dict(retired, evidence_key="invalid"):
            self.register()
            self.check(False)
        self.rows[0]["state"], self.rows[1]["state"] = "completed", "failed"
        self.register()
        self.check(True)
        self.check(False, tool_name="Bash", tool_input={"command": "pytest"})

    def test_each_live_or_unproven_binding_replays(self):
        self.check(True)
        for row in self.rows:
            for key, bad in (("state", "claiming"), ("state", "resuming"), ("state", "paused"),
                             ("state", "running" if row is self.rows[0] else "unknown"),
                             ("project_id", "a" * 64), ("evidence_key", "x"),
                             ("evidence_name", "other.json"), ("resume_generation", 3)):
                with self.subTest(row=row["run_id"], key=key, bad=bad), patch.dict(row, {key: bad}):
                    self.register()
                    self.check(False)
            self.register()
            evidence = self.state / "runs" / row["run_id"] / "preflight.json"
            original = evidence.read_bytes()
            for change in (b"{", original.replace(b"claude", b"cli"),
                           original.replace(row["run_id"].encode(), b"x"),
                           original.replace(bytes(self.root), b"/other"),
                           original.replace(b"another", b"me") if row is self.rows[1] else
                           original.replace(b'"me"', b'""')):
                evidence.write_bytes(change)
                self.check(False)
            evidence.write_bytes(original)
        for extra in (self.rows[0], self.bind("c", "running", "third")):
            self.rows.append(extra)
            self.register()
            self.check(False)
            self.rows.pop()
        self.register()
        self.check(True)

    def test_locks_claims_paths_and_checkout(self):
        self.check(True)
        for lock in (".state.lock.lock", ".run-registry.json.lock"):
            with (self.state / lock).open() as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                self.check(False, compare=False)
        git = Path((self.root / ".git").read_text().strip()[8:])
        for path in (self.state / "claims/other", self.root / ".gitmodules",
                     git / "info/sparse-checkout", git / "config.worktree", self.target.parent / ".git"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
            self.check(False)
            path.unlink()
        self.marker.write_bytes(b"unexpected")
        self.check(False)
        self.marker.write_bytes(b"")
        self.git("symbolic-ref", "HEAD", "refs/heads/unborn")
        self.check(False)
        self.git("symbolic-ref", "HEAD", "refs/heads/topic")
        link = self.root / "link"
        os.link(self.target, link)
        self.check(False)
        link.unlink()
        link.symlink_to(self.target)
        self.check(False, tool_input={"file_path": str(link)})
        self.check(True)

    def test_linked_metadata_and_incomplete_history(self):
        git = Path((self.root / ".git").read_text().strip()[8:])
        ref = self.main / ".git/refs/heads/topic"
        self.check(True)
        for path, data in ((git / "gitdir", str(self.main / ".git")),
                           (git / "commondir", ".."), (git / "HEAD", "1" * 40),
                           (ref, "x" * 40), (ref, "a" * 39),
                           (self.registry, json.dumps(dict(schema_version=2, runs=self.rows)))):
            original = path.read_bytes()
            path.write_text(data)
            self.check(False)
            path.write_bytes(original)
        saved = self.base / "ref"
        ref.rename(saved)
        ref.symlink_to(saved)
        self.check(False)
        ref.unlink()
        saved.rename(ref)
        evidence = self.state / "runs" / self.rows[0]["run_id"] / "preflight.json"
        evidence.rename(saved)
        self.check(False)
        evidence.symlink_to(saved)
        self.check(False)
        evidence.unlink()
        saved.rename(evidence)
        self.check(True)

    def test_waiting_fallback_keeps_peer_update(self):
        # The trap proves the native child declined while the lock was held.
        # The real fallback must wait and observe the peer's settlement.
        with (self.state / ".state.lock.lock").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.check(False, compare=False)
            with subprocess.Popen([self.launcher, POST], env=self.env, cwd=self.root,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) as child:
                try:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        child.communicate(encode(self.event), timeout=0.25)
                    self.rows[1]["state"] = "completed"
                    self.register()
                    settled = self.snapshot()
                finally:
                    fcntl.flock(lock, fcntl.LOCK_UN)
                out, err = child.communicate(timeout=15)
                self.assertEqual(SILENT, (child.returncode, out, err))
        self.assertEqual(settled, self.snapshot())
        self.check(True)

    def sequence(self, seed):
        rng = random.Random(seed)
        actions = ["edit", "stage", "commit", "rename", "delete", "untracked", "switch"] * 2
        rng.shuffle(actions)
        sibling = self.root / "sibling"
        for i, action in enumerate(actions):
            if action == "stage":
                self.git("add", "-A")
            elif action == "commit":
                self.git("commit", "--allow-empty", "-qm", "peer")
            elif action == "switch":
                self.git("switch", "-qc", f"topic-{i}")
            elif action == "delete":
                sibling.unlink(missing_ok=True)
            elif action == "rename":
                sibling.write_bytes(b"rename")
                self.git("add", "sibling")
                self.git("mv", "sibling", f"moved-{i}")
            else:
                path = self.target if action == "edit" else self.root / f"new-{i}"
                path.write_bytes(str(i).encode())
            with self.subTest(seed=seed, step=i, action=action):
                self.check(True, tool_name=rng.choice(("Edit", "Write")))

    def test_sequence_1(self):
        self.sequence(19421)

    def test_sequence_2(self):
        self.sequence(19422)
