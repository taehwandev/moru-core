"""Synthetic prompt callbacks through disposable stable launchers and projects."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from native_launcher_support import require_launcher_binary
from native_pretool_support import PROJECT, environment, result
from support.native_source_inputs import pretool_contract
from support.stable_launcher import _launcher_script_text

ARGS = {"claude": ["claude-prompt-hook"], "codex": ["mailbox-hook", "deliver", "--runtime", "codex"]}
SESSION = "synthetic-submit"


class PromptFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary = require_launcher_binary()
        temp = tempfile.TemporaryDirectory(prefix="prompt-submit-")
        cls.addClassCleanup(temp.cleanup)
        cls.base = Path(temp.name).resolve()
        cls.source = cls.base / "rules"
        sources, directories = pretool_contract(PROJECT)
        for name in directories:
            (cls.source / name).mkdir(parents=True)
        for name in [*sources, "AGENTS.md", "index.md", "workflow-doc-surfaces.json"]:
            shutil.copyfile(PROJECT / name, cls.source / name)
        for area in ("common", "workflows"):
            for doc in (PROJECT / area / "skills").rglob("*.md"):
                dest = cls.source / doc.relative_to(PROJECT)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(doc, dest)
        (cls.source / ".moru").mkdir()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=self.base)
        self.addCleanup(tmp.cleanup)
        self.case = Path(tmp.name)
        self.home = self.case / "home"
        self.state = self.home / ".moru"
        self.project = self.case / "example 한글"
        self.local = self.project / ".moru"
        self.local.mkdir(parents=True)
        self.env = environment(self.case, self.source)
        self.env.update(MORU_STATE_HOME=str(self.state), MORU_HOOK_SOFT_FAIL="0")
        self.entry = self.state / "bin/moru-hook"
        self.entry.parent.mkdir(parents=True)
        self.entry.write_text(_launcher_script_text(native=True))
        self.entry.chmod(0o700)
        self.entry.with_name("moru-hook-native").symlink_to(self.binary.resolve())
        (self.state / "moru-root").write_text(str(self.source) + "\n")
        subprocess.run(["git", "init", "-q"], cwd=self.project, env=self.env, check=True)
        self.trap = self.case / "trap"
        self.trap.mkdir()
        (self.trap / "git").symlink_to(shutil.which("git"))
        spy = self.trap / "python3"
        spy.write_text('#!/bin/sh\nprintf x >> "$HOME/../calls"\n/bin/cat >> "$HOME/../raw"\nexit 91\n')
        spy.chmod(0o700)
        self.request = self.state / "session-requests" / (hashlib.sha256(SESSION.encode()).hexdigest()[:32] + ".json")

    def raw(self, prompt="Update the example.", **extra):
        payload = dict(session_id=SESSION, cwd=str(self.project), hook_event_name="UserPromptSubmit", prompt=prompt)
        payload.update(extra)
        return b"  " + json.dumps(payload, ensure_ascii=False).encode() + b"\r\n"

    def call(self, runtime, raw, *, python=False, trap=False, entry=None):
        env = dict(self.env, MORU_LAUNCHER_BACKEND="python" if python else "auto")
        if trap:
            env["PATH"] = str(self.trap)
        return result(subprocess.run([entry or self.entry, *ARGS[runtime]], env=env, cwd=self.project,
                                     input=raw, capture_output=True, timeout=45))

    def warm(self, runtime):
        first = self.call(runtime, self.raw(), python=True)
        self.assertEqual((0, b""), (first[0], first[2]))
        self.assertIn(b"Current shared continuation guidance", first[1])
        # The second delivery opens the reference mailbox lock for the first time.
        self.assertEqual((0, b"", b""), self.call(runtime, self.raw(), python=True))

    def snapshot(self, *, clocks=False):
        files = {}
        for root in self.home, self.project:
            for path in root.rglob("*"):
                name = str(path.relative_to(self.case))
                mode = path.lstat().st_mode
                if path.is_symlink():
                    content = os.readlink(path)
                elif path.is_dir():
                    content = None
                else:
                    content = path.read_bytes()
                    if clocks and path == self.request:
                        data = json.loads(content)
                        self.assertEqual({"prompt", "recorded_at"}, set(data))
                        self.assertEqual(json.dumps(data, ensure_ascii=False).encode(), content)
                        self.assertEqual(0o600, stat.S_IMODE(mode))
                        self.assertIsInstance(data["recorded_at"], float)
                        content = data["prompt"]
                    elif clocks and "leases" in path.parts and path.suffix == ".json":
                        data = json.loads(content)
                        for key in ("leased_at", "expires_at"):
                            if key in data:
                                data[key] = "<clock>"
                        content = data
                files[name] = mode, content
        return files

    def compare(self, runtime, raw, *, native, stdout=b""):
        before = self.snapshot()
        if not native:
            self.assertEqual((91, b"", b""), self.call(runtime, raw, trap=True))
            self.assertEqual(before, self.snapshot())
            for name, expected in (("calls", b"x"), ("raw", raw)):
                marker = self.case / name
                self.assertEqual(expected, marker.read_bytes())
                marker.unlink()
        with tempfile.TemporaryDirectory(dir=self.case) as backup:
            for root in self.home, self.project:
                shutil.copytree(root, Path(backup) / root.name, symlinks=True)
            reference = self.call(runtime, raw, python=True)
            expected = self.snapshot(clocks=True)
            for root in self.home, self.project:
                shutil.rmtree(root)
                (Path(backup) / root.name).rename(root)
        self.assertEqual(before, self.snapshot())
        start = time.time()
        actual = self.call(runtime, raw, trap=native)
        self.assertEqual(reference, actual)
        self.assertFalse((self.case / "calls").exists())
        self.assertEqual(expected, self.snapshot(clocks=True))
        if native:
            self.assertEqual((0, reference[1] if stdout is None else stdout, b""), actual)
            prompt = json.loads(raw)["prompt"].strip()
            if prompt and len(prompt) <= 8000 and not prompt.startswith(("<task-notification>", "<system-reminder>")):
                saved = json.loads(self.request.read_bytes())
                self.assertEqual(prompt, saved["prompt"])
                self.assertLessEqual(start, saved["recorded_at"])
                self.assertLessEqual(saved["recorded_at"], time.time())
            else:
                self.assertEqual(before, self.snapshot())
        return actual


class PromptReplay(PromptFixture):
    def test_claude_exclusions_and_fresh_digest(self):
        self.warm("claude")
        self.compare("claude", self.raw(transcript_path=os.devnull), native=False)
        route = self.local / "cache/advisory-route.json"
        row = json.loads(route.read_bytes())["deliveries"][-1]
        route.unlink()
        output = self.compare("claude", self.raw(), native=True, stdout=None)[1]
        self.assertTrue(output)
        for rows in ([dict(row, digest="0" * 64)],
                     [dict(row, session_id=f"other-{i}") for i in range(32)]):
            route.write_text(json.dumps(dict(schema_version=1, deliveries=rows)))
            self.compare("claude", self.raw(), native=True, stdout=output)
            self.compare("claude", self.raw(), native=True)

    def test_route_output_failure_does_not_record_or_replay(self):
        self.warm("claude")
        route = self.local / "cache/advisory-route.json"
        route.unlink()
        read, write = os.pipe()
        os.close(read)
        with os.fdopen(write, "wb") as broken:
            proc = subprocess.run([self.entry, *ARGS["claude"]], cwd=self.project,
                                  input=self.raw("New request."), stdout=broken, stderr=subprocess.PIPE,
                                  env=dict(self.env, PATH=str(self.trap)), timeout=15)
        self.assertNotEqual(0, proc.returncode)
        self.assertFalse((self.case / "calls").exists())
        self.assertFalse(route.exists())
        self.assertEqual("New request.", json.loads(self.request.read_bytes())["prompt"])
        self.assertTrue(self.compare("claude", self.raw(), native=True, stdout=None)[1])

    def test_index_link_replays_even_when_it_points_to_the_project(self):
        index = self.state / "claude-session-projects" / SESSION
        index.parent.mkdir()
        target = index.with_suffix(".other")
        target.write_text(str(self.project) + "\n")
        for runtime in ARGS:
            self.warm(runtime)
            index.symlink_to(target)
            self.compare(runtime, self.raw(), native=False)
            index.unlink()


class PromptSubmit(PromptFixture):
    def test_ordinary_and_empty_without_python(self):
        self.env.pop("MORU_STATE_HOME")  # Exercise the default under the disposable HOME.
        transcript = self.home / ".claude/projects/example" / (SESSION + ".jsonl")
        transcript.parent.mkdir(parents=True)
        transcript.write_text(json.dumps(dict(type="assistant", sessionId=SESSION)) + "\n")
        for runtime in ARGS:
            self.warm(runtime)
            for prompt in ("  예제 코드를 수정해줘  ", "/review src", "", " \t\n", 'a\nb\t"\\\x00\x1b\x7f끝', "x" * 8000):
                with self.subTest(runtime=runtime, size=len(prompt)):
                    self.compare(runtime, self.raw(prompt, permission_mode="default",
                                                   transcript_path=str(transcript)), native=True)

    def test_first_prompt_confirmations_limits_and_malformed_input(self):
        for runtime in ARGS:
            # Claude creates the store and the later invalid callbacks warm
            # its lock. Codex then needs only its own guidance receipt.
            first = self.compare(runtime, self.raw(), native=runtime == "codex", stdout=None)
            self.assertIn(b"Current shared continuation guidance", first[1])
            previous = self.request.read_bytes()
            for raw in (self.raw("y"), self.raw("응"), self.raw(prompt=False),
                        b" {bad\r\n", b"[]", b""):
                with self.subTest(runtime=runtime, size=len(raw)):
                    self.compare(runtime, raw, native=False)
                    self.assertEqual(previous, self.request.read_bytes())
            self.compare(runtime, self.raw(extra="unknown"), native=False)
            self.compare(runtime, self.raw(hook_event_name="Stop"), native=False)

    def test_nonquiet_advisory_and_lead_prompts(self):
        self.warm("claude")
        self.assertIn(b"answer_first", self.compare("claude", self.raw("Correct me if I'm wrong?"), native=False)[1])
        self.compare("claude", self.raw(error="rate_limit"), native=False)
        (self.local / "cache/advisory-route.json").write_text("{}")
        self.assertTrue(self.compare("claude", self.raw(), native=False)[1])
        self.warm("codex")
        self.compare("codex", self.raw("[moru:lead sample] leadreq-abc"), native=False)

    def test_unreadable_or_rejected_turn_and_leader_limit(self):
        self.warm("claude")
        transcript = self.home / ".claude/projects/example" / (SESSION + ".jsonl")
        transcript.parent.mkdir(parents=True)
        raw = self.raw(transcript_path=str(transcript))
        self.compare("claude", raw, native=False)
        transcript.write_bytes(b"not json\n")
        self.compare("claude", raw, native=False)
        reset = int(time.time()) + 3600
        transcript.write_text(json.dumps(dict(type="assistant", sessionId=SESSION,
                                              isApiErrorMessage=True, error="rate_limit",
                                              quotaLimits={"resetsAt": reset})) + "\n")
        self.compare("claude", raw, native=False)
        hq = self.local / "hq"
        hq.mkdir()
        self.env["MORU_SESSION_ID"] = "synthetic-leader"
        (hq / "owner.json").write_text(json.dumps(dict(schema=1, state="running", kind="leader",
                                                      runtime="claude", sessionId="synthetic-leader")))
        self.compare("claude", raw, native=False)
        self.assertEqual(reset * 1000, json.loads((hq / "leader-limit.json").read_bytes())["resumeAt"])

    def test_handoff_and_task_pause_are_python_owned(self):
        from agent_mailbox_task import TaskContinuation
        index = self.state / "claude-session-projects" / SESSION
        index.parent.mkdir()
        for runtime in ARGS:
            self.warm(runtime)
            index.write_text(str(self.project) + "\n" + str(self.case / "peer") + "\n")
            self.compare(runtime, self.raw(), native=True)
            index.write_text("../relative\n")
            self.compare(runtime, self.raw(), native=False)
            index.unlink()
            identity = dict(runtime=runtime, session_id=SESSION)
            task = TaskContinuation(self.project, identity)
            task.root.mkdir(parents=True, exist_ok=True)
            (task.root.parent / ".mailbox.lock").touch()
            (task.root / ".tasks.lock").touch()
            path = task.path("a" * 32)
            path.write_text(json.dumps(dict(identity=identity, status="armed")))
            task.budget.write_text("{}")
            self.compare(runtime, self.raw(), native=False)
            self.assertEqual("paused", json.loads(path.read_bytes())["status"])
            self.assertFalse(task.budget.exists())
            path.unlink()

    def test_pending_mail_and_run_or_task_state(self):
        from agent_mailbox_reference import ReferenceMailboxStore
        for runtime in ARGS:
            self.warm(runtime)
            for state in ("running", "interrupted", "blocked", "completed"):
                path = self.local / "run-registry.json"
                path.write_text(json.dumps({"schema_version": 1, "runs": [{"state": state}]}))
                self.compare(runtime, self.raw(), native=False)
                path.unlink()
            tasks = self.local / "agent-mailbox/task-continuation"
            tasks.mkdir(exist_ok=True, parents=True)
            budget = tasks / "unknown.budget"
            budget.write_text("{}")
            self.compare(runtime, self.raw(), native=False)
            budget.unlink()
            with patch.dict(os.environ, self.env, clear=True):
                ReferenceMailboxStore(self.project).enqueue(sender="grok", recipient=runtime, kind="task",
                                                            body="Synthetic note.", ttl_seconds=3600)
            self.assertIn(b"Synthetic note.", self.compare(runtime, self.raw(), native=False)[1])

    def test_changed_source_and_unreadable_request_path(self):
        source = self.source / "scripts/claude_pretool_auto_start.py"
        for runtime in ARGS:
            self.warm(runtime)
            original = source.read_bytes()
            try:
                source.write_bytes(original.replace(b"MAX_PROMPT_CHARS = 8000", b"MAX_PROMPT_CHARS = 1000"))
                self.compare(runtime, self.raw("x" * 2000), native=False)
            finally:
                source.write_bytes(original)
            target = self.request.with_suffix(".old")
            self.request.rename(target)
            self.request.symlink_to(target)
            self.compare(runtime, self.raw(), native=False)
