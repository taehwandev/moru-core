"""Real Stop parity for concurrent sessions, including rebind and reminder races."""
import contextlib
import fcntl
import hashlib, io
import json
import os
import random
import shlex
import shutil
import unittest
from unittest.mock import patch

import test_native_stop_history as history
from native_mailbox_support import enqueue_run_message, snapshot
from native_stop_support import markers

historical = history.historical


class ForeignStopTests(unittest.TestCase):
    fixture = history.StopHistoryTests.fixture
    compare = history.StopHistoryTests.compare

    def test_foreign_and_settled(self):
        for runtime in history.active.RUNTIMES:
            c = self.fixture(runtime)
            (c.trap / "python3").unlink()
            for owner in ("foreign", "runtime"):
                historical(c, "running", owner=owner)
                self.compare(c, True)
                historical(c, "running", owner=owner, active_run=True)
                c.assert_interrupted()
            historical(c, "interrupted", owner="same", phase="scoped")
            self.compare(c, True)
            path = historical(c, "completed", owner="same", phase="done")
            path.with_name("publication.json").write_text("{}")
            self.compare(c, True)

    def test_peer_update_after_interrupt(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from agent_state_lock import project_state_lock, state_lock

        for runtime in history.active.RUNTIMES:
            c = self.fixture(runtime)
            historical(c, "running", active_run=True)
            self.assertEqual(history.active.SILENT, c.call(trapped=True))
            locked = Event()

            def advance_peer():
                with project_state_lock(c.project), state_lock(c.registry):
                    locked.set()
                    rows = json.loads(c.registry.read_bytes())["runs"]
                    rows[0]["state"] = "interrupted"
                    history.save(c.registry, rows)

            with ThreadPoolExecutor(max_workers=1) as pool:
                writer = pool.submit(advance_peer)
                self.assertTrue(locked.wait(5))
                with project_state_lock(c.project), state_lock(c.registry):
                    rows = json.loads(c.registry.read_bytes())["runs"]
                writer.result()
            own = [r for r in rows if r["run_id"] == c.run_data.run["run_id"]]
            self.assertEqual(["interrupted"], [r["state"] for r in own])

    def test_ambiguous_or_partial_replays(self):
        for runtime in history.active.RUNTIMES:
            c = self.fixture(runtime)
            for owner in ("same", "cli"):
                historical(c, "running", owner=owner, phase="scoped", active_run=True)
                c.assert_replays()
            historical(c, "running", generation=2)
            c.assert_replays()
            path = historical(c, "running", active_run=True)
            with c.registry.with_name(".run-registry.json.lock").open() as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                c.assert_replays()
            binding = json.loads(path.read_bytes())
            for raw in (b"{", b"{}", json.dumps(dict(binding, runtime_session={})).encode()):
                path.write_bytes(raw)
                c.assert_replays()
            path.unlink()
            c.assert_replays()

    def test_reminders_with_foreign_run(self):
        for runtime in history.active.RUNTIMES:
            c = self.fixture(runtime)
            historical(c, "running")
            foreign = json.loads(c.registry.read_bytes())["runs"][0]
            historical(c, "completed", owner="same", phase="done", receipt=True, number=2)
            owing = json.loads(c.registry.read_bytes())["runs"][0]
            history.save(c.registry, [foreign, owing])
            self.compare(c, False, reminder=True)
            historical(c, "running", active_run=True)
            packet = json.loads(c.packet.read_bytes())
            packet["work"]["remaining_work"] = [dict(checkpoint="verify", action="Verify edits")]
            c.packet.write_bytes(history.canonical_packet_bytes(packet))
            self.compare(c, False, reminder=True, changes=True)
            history.save(c.registry, [foreign])
            markers(c.project, "bound-session", closed=False)
            self.compare(c, runtime == "codex", reminder=runtime == "claude", changes=runtime == "claude")
            message = enqueue_run_message(c.project, runtime, target="bound-session")
            before = snapshot(c.base, c.project)
            replay = history.active.invoke(c.launcher, c.base, c.project, runtime, payload=c.payload,
                                           PATH=str(c.trap), MORU_SESSION_ID="bound-session")
            self.assertEqual(91, replay.returncode)
            self.assertEqual(before, snapshot(c.base, c.project))
            done = history.active.invoke(c.launcher, c.base, c.project, runtime,
                                         payload=c.payload, MORU_SESSION_ID="bound-session")
            self.assertIn(message["message_id"].encode(), done.stdout)

    def test_rebind_without_registry_change(self):
        for runtime in history.active.RUNTIMES:
            c = self.fixture(runtime)
            path, packet = c.run_data.evidence, c.packet
            for file in (path, packet):
                shutil.copy2(file, c.base / file.name)
            path.write_bytes(path.read_bytes().replace(b"bound-session", b"other"))
            data = json.loads(packet.read_bytes())
            data["binding"]["file_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
            packet.write_bytes(history.canonical_packet_bytes(data))
            original = c.registry.read_bytes()
            head, saved = c.project / ".git/HEAD", c.base / "HEAD"
            head.rename(saved)
            git = c.trap / "git"
            git.unlink()
            moves = "".join(f"/bin/mv {shlex.quote(str(c.base / f.name))} {shlex.quote(str(f))}\n"
                            for f in (head, path, packet))
            git.write_text("#!/bin/sh\nset -e\n" + f"if [ -f {shlex.quote(str(saved))} ]; then\n{moves}fi\n"
                           + f'exec {shlex.quote(shutil.which("git"))} "$@"\n')
            git.chmod(0o700)
            c.calls.write_text("")
            self.assertEqual(91, c.call(trapped=True)[0])
            self.assertEqual("bound-session", json.loads(path.read_bytes())["runtime_session"]["session_id"])
            self.assertEqual(original, c.registry.read_bytes())
            c.assert_interrupted()

    def randomized(self, runtime, decide):
        # Reuse an isolated checkout, not a decision. Keep the reference in
        # process and invoke the real native launcher with only Git on PATH.
        rng = random.Random(7795773)
        c = self.fixture(runtime)
        (c.trap / "python3").unlink()
        rows = []
        for i, (state, owner) in enumerate([
                ("running", "foreign"), ("running", "runtime"), ("running", "same"),
                ("running", "cli"), ("interrupted", "same"), ("completed", "same"),
                ("running", "foreign"), ("running", "foreign"), ("completed", "same"),
                ("blocked", "foreign"), ("interrupted", "foreign")], 1):
            path = historical(c, state, owner, phase="done" if state == "completed" else
                              "scoped" if state == "interrupted" else "acting",
                              receipt=i == 6, number=i)
            if i == 7:
                path.write_bytes(b"{")
            if i == 8:
                path.write_text('{"runtime_session":{}}')
            rows.append(json.loads(c.registry.read_bytes())["runs"][0])
        padding = history.inactive_rows(c, 16)
        reminds = native = 0
        with patch.dict(os.environ, MORU_LAUNCHER_BACKEND="python"):
            for i in range(1000):
                sample = rng.sample(rows, rng.randint(1, 5)) + rng.sample(padding, rng.randrange(5))
                if rng.randrange(5) == 0:
                    sample[0] = dict(sample[0], resume_generation=2)
                rng.shuffle(sample)
                history.save(c.registry, sample)
                received = c.call(trapped=True)
                self.assertIn(received[0], (0, 127), (runtime, i, received))
                self.assertEqual(sample, json.loads(c.registry.read_bytes())["runs"])
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = decide(c.payload)
                reminds += bool(out.getvalue())
                if received[0] == 0:
                    native += 1
                    self.assertEqual((code, out.getvalue().encode(), b""), received, (runtime, i))
                    self.assertEqual(sample, json.loads(c.registry.read_bytes())["runs"])
        self.assertGreater(reminds, 100)
        self.assertGreater(native, 50)

    def test_random_claude(self):
        from claude_stop_gate import decide
        self.randomized("claude", decide)

    def test_random_codex(self):
        from codex_stop_gate import decide
        self.randomized("codex", decide)
