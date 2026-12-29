"""Prompt-only history and continuity output through the real launcher."""
import hashlib
import json
import os
import random
import subprocess
from unittest.mock import patch

from test_native_prompt_history import history
from test_native_prompt_submit import ARGS, SESSION, PromptFixture
from agent_mailbox_reference import ReferenceMailboxStore
from native_mailbox_support import enqueue_run_message


class PromptBindings(PromptFixture):
    def bind(self, runtime, state="running", count=1):
        rows = history(self.project, count, runtime=runtime, session=SESSION)
        for row in rows:
            row["state"] = state
        self.save(rows)
        return rows

    def save(self, rows):
        (self.local / "run-registry.json").write_text(json.dumps(dict(schema_version=1, runs=rows)))

    def guidance(self, runtime):
        key = hashlib.sha256(f"{runtime}:{SESSION}".encode()).hexdigest()
        path, = (self.state / "agent-mailbox").glob(f"*/guidance/{key}.json")
        return path

    def test_current_generation_and_sub_run(self):
        for runtime in ARGS:
            self.warm(runtime)
            row, = self.bind(runtime)
            path = self.local / "runs" / row["run_id"] / "preflight.json"
            raw = self.raw("고쳐줘 🚀")
            with patch.dict(self.env, MORU_SUB_RUN_EVIDENCE=str(path)):
                self.compare(runtime, raw, native=True)
                self.save([dict(row, resume_generation=1)])
                self.compare(runtime, raw, native=False)
                self.save([row])
                with patch.dict(self.env, MORU_SUB_RUN_EVIDENCE=str(path.parent)):
                    self.compare(runtime, raw, native=False)
                path.write_bytes(b'{"runtime_session":')
                self.compare(runtime, raw, native=False)
            self.bind(runtime, count=2)
            self.compare(runtime, raw, native=False)

    def test_indexed_interruption_suppresses_completed_hint(self):
        self.warm("claude")
        self.bind("claude", "completed")
        peer = self.home / "linked"
        (peer / ".moru").mkdir(parents=True)
        index = self.state / "claude-session-projects" / SESSION
        index.parent.mkdir()
        index.write_text("".join(f"{self.home}/missing-{i}\n" for i in range(17)) + f"{peer}\n")
        row, = history(peer, 1, session=SESSION)
        registry = peer / ".moru/run-registry.json"
        raw = self.raw("예제를 고쳐줘 🚀")
        for state in ("running", "interrupted", "blocked"):
            registry.write_text(json.dumps(dict(schema_version=1, runs=[dict(row, state=state)])))
            self.compare("claude", raw, native=True)
            nested = peer / ".moru/runs" / row["run_id"] / ".git"
            nested.mkdir()
            self.assertIn(b"--continue-from", self.compare("claude", raw, native=False)[1])
            nested.rmdir()
            registry.write_text(json.dumps(dict(schema_version=1, runs=[row])))
            self.assertIn(b"--continue-from", self.compare("claude", raw, native=False)[1])

    def test_guidance_before_and_after_advisory(self):
        for runtime in ARGS:
            self.warm(runtime)
            self.bind(runtime)
            receipt = self.guidance(runtime)
            for prompt in ("왜 그래요? 🐱", "고쳐줘 🐱"):
                raw = self.raw(prompt)
                receipt.write_text("{")
                self.compare(runtime, raw, native=False)
                receipt.unlink()
                output = self.compare(runtime, raw, native=True, stdout=None)[1]
                self.assertIn(b"Current shared continuation guidance", output)
                self.assertEqual(runtime == "claude" and "?" in prompt, b"answer_first" in output)
                receipt.write_text(json.dumps(dict(sha256="0" * 64)))
                self.compare(runtime, raw, native=True, stdout=output)
                self.compare(runtime, raw, native=True, stdout=None)

    def test_linked_checkout_queues(self):
        common = self.home / "main"
        common.mkdir()
        (self.project / ".git").rename(common / ".git")
        git = ["git", "-C", str(common)]
        subprocess.run([*git, "-c", "user.name=Test", "-c", "user.email=test@example.org",
                        "commit", "-q", "--allow-empty", "-m", "fixture"], env=self.env, check=True)
        linked = self.case / "linked"
        subprocess.run([*git, "worktree", "add", "-q", "--detach", str(linked)], env=self.env, check=True)
        self.project = linked
        self.local = linked / ".moru"
        self.local.mkdir()
        for runtime in ARGS:
            self.warm(runtime)
            self.bind(runtime)
            raw = self.raw("고쳐줘 🐱")
            local = self.local / "agent-mailbox"
            (local / "inbox" / runtime).mkdir(parents=True)
            (local / ".mailbox.lock").touch()
            self.compare(runtime, raw, native=True)
            packet = local / "inbox" / runtime / "waiting.json"
            packet.write_text("{}")
            self.compare(runtime, raw, native=False)
            packet.unlink()
            self.compare(runtime, raw, native=True)
            enqueue_run_message(linked, runtime)
            self.assertIn(b"Bound review.", self.compare(runtime, raw, native=False)[1])
            self.call(runtime, raw, python=True)
            self.compare(runtime, raw, native=True)
            with patch.dict(os.environ, self.env, clear=True):
                ReferenceMailboxStore(common).enqueue(sender="grok", recipient=runtime, kind="review",
                                                      body="Shared note.", ttl_seconds=3600)
            self.assertIn(b"Shared note.", self.compare(runtime, raw, native=False)[1])

    def test_seeded_combinations(self):
        rng = random.Random(7314)
        for runtime in ARGS:
            self.warm(runtime)
            for i in range(28):
                status = rng.choice(["running", "interrupted", "blocked"])
                self.bind(runtime, status)
                raw = self.raw(rng.choice(["왜? 🥲", "적용해줘", "이게 뭐야?", "Update it."]))
                receipt = self.guidance(runtime)
                broken = rng.randrange(5) == 0
                if broken:
                    receipt.write_bytes(b"{")
                elif rng.choice([True, False]):
                    receipt.unlink()
                with self.subTest(runtime=runtime, iteration=i, status=status):
                    self.compare(runtime, raw, native=not broken, stdout=None)

    def test_peer_update_and_unreadable_binding(self):
        import fcntl

        for runtime in ARGS:
            self.warm(runtime)
            rows = history(self.project, 2, runtime=runtime, session=SESSION)
            rows[0]["state"] = "running"
            peer = self.local / "runs" / rows[1]["run_id"] / "preflight.json"
            other = json.loads(peer.read_bytes())
            other["runtime_session"]["session_id"] = "peer"
            peer.write_text(json.dumps(other))
            self.save(rows)
            raw = self.raw("변경해줘 🐱")
            self.compare(runtime, raw, native=True)
            with (self.local / ".run-registry.json.lock").open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                rows[1]["state"] = "running"
                self.save(rows)
                before = self.snapshot()
                self.assertEqual((91, b"", b""), self.call(runtime, raw, trap=True))
                self.assertEqual(before, self.snapshot())
                for name in ("calls", "raw"):
                    (self.case / name).unlink()
            self.compare(runtime, raw, native=True)
            own = self.local / "runs" / rows[0]["run_id"] / "preflight.json"
            before = self.snapshot()
            mode = own.stat().st_mode
            own.chmod(0)
            try:
                self.assertEqual((91, b"", b""), self.call(runtime, raw, trap=True))
                for name in ("calls", "raw"):
                    (self.case / name).unlink()
            finally:
                own.chmod(mode)
            self.assertEqual(before, self.snapshot())
