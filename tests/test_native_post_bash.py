"""Post-Bash exclusions must preserve the observer without deciding any test result."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import itertools
import json
import os
import sys
import time
import unittest

import test_native_claude_post as post
from agent_observed_tests import is_test_or_check_command
from native_pretool_support import request


class BashObservations(unittest.TestCase):
    def setUp(self):
        self.gate = post.NativeClaudePostTests()
        self.addCleanup(self.gate.doCleanups)
        self.gate.setUp()
        self.entries = [{"command": "pytest", "is_test_command": True, "exit_code": n} for n in range(35)]
        self.initial = json.dumps({"schema_version": 2, "entries": self.entries + [{"is_test_command": False}]}).encode()

    def linked(self):
        gate = self.gate
        marker = gate.project / ".git"
        common = marker.rename(gate.base / "common")
        git = common / "worktrees/example"
        git.mkdir(parents=True)
        marker.write_text(f"gitdir: {git}\n")
        (git / "commondir").write_text("../..\n")
        (git / "gitdir").write_text(f"{marker}\n")
        (git / "HEAD").write_text("ref: refs/heads/example\n")

    def check(self, command, event="PostToolUse"):
        self.assertFalse(is_test_or_check_command(command))
        gate = self.gate
        payload = request(gate.project, command, hook_event_name=event, error="Exit code 7")
        gate.parity(payload, initial=self.initial)
        self.assertEqual(0o600, gate.observed.stat().st_mode & 0o777)
        self.assertEqual(self.entries[-32:], json.loads(gate.observed.read_bytes())["entries"])

    def test_runner_argument_and_executable_siblings(self):
        pairs = [
            ("bin/show pytest", "bin/pytest pytest"),
            ("python3 report.py pytest", "python3 -m pytest"),
            ("python3 workflow.py pytest", "python3 workflow.py validate"),
            ("git show-ref --check", "git diff --check"),
            ("node report.js pytest", "node --test pytest"),
            ("bin/moru-hook status verify", "bin/moru-hook verify"),
            ("cargo build test", "cargo test"),
            ("cd src && echo 'pytest; example' | head", "cd src && echo '&&' pytest | head"),
            ("bin/show 'git diff --check'\ncat pytest", "bin/show 'git diff --check'\npytest"),
        ]
        for event, (ordinary, possible) in itertools.product(("PostToolUse", "PostToolUseFailure"), pairs):
            with self.subTest(event=event, ordinary=ordinary):
                self.check(ordinary, event)
                self.gate.replay(request(self.gate.project, possible, hook_event_name=event))

    def test_ambiguous_tokens_and_wrappers_replay(self):
        for command in [
            "python3 '>' & echo -m pytest", "printf '|' pytest", "echo x; 'pytest'",
            "cat x &&& pytest", "bin/show 'pytest", "bin/show # pytest",
            "py'test'", r"pyte\st", r'bin/show "pyte\st"', "env pytest",
            "time pytest", "timeout 2 pytest", "A=1 pytest", "poetry run pytest",
            "cd src && ./gradlew test", "command npm test", "maKe test",
        ]:
            with self.subTest(command=command):
                self.gate.replay(request(self.gate.project, command, hook_event_name="PostToolUse"))

    def test_linked_peer_changes_locks_and_replaced_history(self):
        self.linked()
        gate = self.gate
        peer = gate.bind("b")
        evidence = gate.state / "runs" / peer["run_id"] / "preflight.json"
        other = json.loads(evidence.read_bytes())
        other["runtime_session"]["session_id"] = "peer"
        evidence.write_text(json.dumps(other))
        command = "bin/show 'pytest --help'"
        payload = request(gate.project, command, hook_event_name="PostToolUse")
        for state in ("running", "completed", "paused"):
            gate.register(dict(peer, state=state), gate.claim)
            self.check(command)
        for lock in gate.locks:
            with lock.open("a+b") as stream:
                fcntl.flock(stream, fcntl.LOCK_EX)
                gate.replay(payload)
        original = gate.observed.with_name("preflight.json")
        evidence.write_bytes(original.read_bytes())
        gate.replay(payload)
        evidence.write_text(json.dumps(other))
        with gate.observed.open("rb") as old:
            before = gate.observed.read_bytes()
            self.assertEqual((0, b"", b""), gate.invoke(payload, **gate.trap))
            self.assertNotEqual(os.fstat(old.fileno()).st_ino, gate.observed.stat().st_ino)
            self.assertEqual(before, old.read())
        gate.observed.write_bytes(b"{")
        gate.replay(payload)
        original.write_bytes(b"{")
        gate.observed.unlink()
        gate.replay(payload)

    def test_locked_replay_reloads_the_binding_before_writing(self):
        gate = self.gate
        peer = gate.bind("b")
        gate.register(gate.claim)
        gate.observed.write_bytes(self.initial)
        payload = request(gate.project, "bin/show pytest", hook_event_name="PostToolUse")
        # The spy announces interpreter entry, then runs the real reference
        # against the same locked registry and unmodified stdin.
        (gate.base / "python3").write_text(
            '#!/bin/sh\nprintf x >> "$CALLS"\nexec "$INTERPRETER" "$@"\n')
        env = dict(gate.trap, INTERPRETER=sys.executable)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with gate.locks[1].open("a+b") as registry:
                fcntl.flock(registry, fcntl.LOCK_EX)
                future = pool.submit(gate.invoke, payload, **env)
                deadline = time.monotonic() + 5
                while not gate.calls.exists() and not future.done() and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertTrue(gate.calls.exists())
                self.assertEqual(self.initial, gate.observed.read_bytes())
                gate.register(dict(gate.claim, state="completed"), peer)
            self.assertEqual((0, b"", b""), future.result(timeout=15))
        self.assertEqual(b"x", gate.calls.read_bytes())
        self.assertEqual(self.initial, gate.observed.read_bytes())
        current = gate.state / "runs" / peer["run_id"] / gate.observed.name
        self.assertEqual([], json.loads(current.read_bytes())["entries"])

    def test_generated_stages(self):
        for prefix, op, body, event in itertools.product(
            ("bin/show", "python3 report.py", "git log"),
            (" && ", " | ", "\n"),
            ("'pytest; cargo test'", '"한글 | pytest"'),
            ("PostToolUse", "PostToolUseFailure"),
        ):
            with self.subTest(prefix=prefix, op=op, body=body, event=event):
                self.check(prefix + " " + body + op + "head", event)
                self.gate.replay(request(self.gate.project, prefix + " " + body + op + "pytest",
                                         hook_event_name=event))


if __name__ == "__main__":
    unittest.main()
