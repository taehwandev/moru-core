"""owner: prompt recording and mailbox boundary parity; allowed imports: stdlib, prompt fixtures,
mailbox reference and session history; forbidden imports: live sessions and installation;
callers/tests: unittest; verification: generated launcher vs forced Python on isolated state.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import itertools
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from unittest.mock import patch

from test_native_prompt_submit import ARGS, PROJECT, SESSION, PromptFixture
from test_native_prompt_history import history
import agent_mailbox_reference
from agent_mailbox_reference import ReferenceMailboxStore

NOTE = "Unique synthetic packet."
LEAD = " [moru:lead sample] leadreq-example"
ADAPTERS = {"antigravity": ["agy-hook", "pre-invocation"], "grok": ["grok-hook", "user-prompt-submit"]}


class PromptLimits(PromptFixture):
    @contextmanager
    def initial_state(self):
        with tempfile.TemporaryDirectory(dir=self.case) as backup:
            for root in self.home, self.project:
                shutil.copytree(root, Path(backup) / root.name, symlinks=True)
            try:
                yield
            finally:
                for root in self.home, self.project:
                    shutil.rmtree(root)
                    (Path(backup) / root.name).rename(root)

    def enqueue(self, runtime):
        with patch.dict(os.environ, self.env, clear=True):
            store = ReferenceMailboxStore(self.project)
            store.enqueue(sender="claude" if runtime == "codex" else "codex", recipient=runtime,
                          kind="review", body=NOTE, ttl_seconds=3600)
        return store

    def envelope(self, runtime, prompt):
        if runtime == "antigravity":
            data = dict(conversationId=SESSION, workspacePaths=[str(self.project)], lastUserInput=prompt)
        elif runtime == "grok":
            data = dict(sessionId=SESSION, cwd=str(self.project), prompt=prompt)
        else:
            return self.raw(prompt)
        return b" " + json.dumps(data, ensure_ascii=False).encode() + b"\r\n"

    def matrix(self, runtime):
        flags = (False, True)
        for ready in flags:
            if ready:
                if runtime in ADAPTERS:
                    first = self.call(runtime, self.envelope(runtime, "Initial request."), python=True)
                    self.assertEqual((0, b""), (first[0], first[2]))
                else:
                    self.warm(runtime)
            for mail, length, prefix, lead in itertools.product(
                    flags, (8000, 8001), ("", "<task-notification>", "<user>"), flags):
                with self.subTest(runtime=runtime, ready=ready, mail=mail, length=length,
                                  prefix=prefix, lead=lead), self.initial_state():
                    suffix = LEAD if lead else ""
                    text = prefix + "가" * (length - len(prefix + suffix)) + suffix
                    if mail:
                        self.enqueue(runtime)
                    native = runtime not in ADAPTERS and ready and not (mail or lead)
                    code, output, error = self.compare(runtime, self.envelope(runtime, text), native=native)
                    self.assertEqual((0, b""), (code, error))
                    if runtime == "grok":
                        # Grok queues guidance for the next tool instead of displaying it here.
                        output = b"".join(p.read_bytes() for p in (self.state / "grok-hook").rglob("*")
                                          if p.is_file())
                    self.assertEqual(int(mail), output.count(NOTE.encode()))
                    if not ready and runtime not in ADAPTERS:
                        self.assertIn(b"Current shared continuation guidance", output)

    def test_submit_matrix(self):
        for runtime in ARGS:
            with self.initial_state():
                self.matrix(runtime)

    def test_adapter_matrix(self):
        self.env["MORU_HOME"] = str(PROJECT)
        (self.state / "moru-root").write_text(str(PROJECT) + "\n")
        with patch.dict(ARGS, ADAPTERS):
            for runtime in ADAPTERS:
                with self.initial_state():
                    self.matrix(runtime)

    def test_exact_notice_and_size_boundaries(self):
        for runtime in ARGS:
            self.warm(runtime)
            for text in ("\x1c<system-reminder>note", "<task-notification>", "<system-reminderX>",
                         "<SYSTEM-REMINDER>note", "<task-notification />", "<", "🚀" * 8000 + "\t",
                         " \u2003" + "🚀" * 8001, "가" * 30000):
                with self.subTest(runtime=runtime, length=len(text)):
                    self.compare(runtime, self.raw(text), native=True)
            for size in (65536, 65537, 262144, 262145, 300000):
                raw = self.raw("x" * (size - len(self.raw(""))))
                self.assertEqual(size, len(raw))
                self.compare(runtime, raw, native=size <= 262144)
            self.compare(runtime, self.raw("short").ljust(65537), native=False)
            self.compare(runtime, self.raw("a" * 68000 + LEAD), native=False)
            self.compare(runtime, self.raw("<system-reminder>" + "a" * 68000) + b"!", native=False)

    def test_first_receipt_and_lock_are_never_synthesized(self):
        for runtime in ARGS:
            with self.initial_state():
                raw = self.raw("x" * 8001)
                self.assertIn(b"Current shared continuation guidance", self.compare(runtime, raw, native=False)[1])
                before = self.snapshot()
                self.assertEqual((0, b"", b""), self.compare(runtime, raw, native=False))
                added = self.snapshot().keys() - before.keys()
                self.assertEqual([".mailbox.lock"], [Path(name).name for name in added])
                self.assertFalse(self.request.exists())
                before = self.snapshot()
                self.assertEqual((0, b"", b""), self.call(runtime, raw, python=True))
                self.compare(runtime, raw, native=True)
                self.assertEqual(before, self.snapshot())
                hq = self.local / "hq"
                hq.mkdir()
                (hq / "owner.json").write_text(json.dumps(dict(schema=1, state="running", kind="leader",
                                                               runtime=runtime, sessionId="synthetic-leader")))
                with patch.dict(self.env, MORU_SESSION_ID="synthetic-leader"):
                    self.compare(runtime, raw, native=False)

    def test_new_paths_keep_advisories_and_history(self):
        self.warm("claude")
        for prompt in ("<user>Why?", "<task-notification>Why?", "x" * 70000 + "?"):
            self.assertIn(b"answer_first", self.compare("claude", self.raw(prompt), native=False)[1])
        history(self.project, 1, session=SESSION)
        for prompt in ("<system-reminder>", "x" * 8001):
            self.assertIn(b"--continue-from", self.compare("claude", self.raw(prompt), native=False)[1])

    def test_previous_request_survives_notices_and_is_replaced_for_user_markup(self):
        for runtime in ARGS:
            self.warm(runtime)
            for mode in (dict(python=True), dict(trap=True)):
                with self.initial_state(), self.request.open("rb") as old:
                    before = self.snapshot()
                    for prompt in ("<system-reminder>event", "가" * 30000):
                        self.assertEqual((0, b"", b""), self.call(runtime, self.raw(prompt), **mode))
                        self.assertTrue(os.path.samefile(old.fileno(), self.request))
                        self.assertEqual(before, self.snapshot())
                    text = "<user>새로운 요청"
                    self.assertEqual((0, b"", b""), self.call(runtime, self.raw(text), **mode))
                    self.assertFalse(os.path.samefile(old.fileno(), self.request))
                    self.assertEqual("Update the example.", json.load(old)["prompt"])
                    self.assertEqual(text, json.loads(self.request.read_bytes())["prompt"])
                    self.assertEqual(before.keys(), self.snapshot(clocks=True).keys())

    def test_delivery_during_prompt(self):
        # Pause a real writer under its exclusive mailbox lock just before
        # publication. The reader must defer. Only publish once Python starts.
        marker = self.case / "replayed"
        spy = self.trap / "python3"
        spy.write_text('#!/bin/sh\nprintf x >> "$HOME/../replayed"\nexec "$REAL_PYTHON" "$@"\n')
        real_write = agent_mailbox_reference.atomic_write_json
        raw = self.raw("<system-reminder>" + "x" * 70000)
        for runtime in ARGS:
            self.warm(runtime)
            self.assertEqual((0, b"", b""), self.call(runtime, raw, trap=True))
            with ThreadPoolExecutor(max_workers=1) as pool:
                def publish(path, data):
                    nonlocal reader
                    reader = pool.submit(self.call, runtime, raw)
                    deadline = time.monotonic() + 10
                    while not marker.exists() and not reader.done() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(marker.exists())
                    self.assertFalse(reader.done())
                    real_write(path, data)

                reader = None
                env = dict(PATH=str(self.trap) + os.pathsep + self.env["PATH"], REAL_PYTHON=sys.executable)
                with patch.dict(self.env, env), patch.object(agent_mailbox_reference, "atomic_write_json", publish):
                    store = self.enqueue(runtime)
                    code, output, error = reader.result(timeout=30)
            self.assertEqual((0, 1, b""), (code, output.count(NOTE.encode()), error))
            self.assertEqual(b"x", marker.read_bytes())
            marker.unlink()
            lease, = (store.root / "leases" / runtime).glob("*.json")
            self.assertEqual("delivered", json.loads(lease.read_bytes())["state"])
            self.assertEqual((0, b"", b""), self.call(runtime, raw))
            self.assertFalse(lease.exists())
            self.assertEqual((0, b"", b""), self.call(runtime, raw, trap=True))
            status = store.status(runtime)
            self.assertEqual((0, 1), (status["pending"], status["acked"]))

    def test_repeated_agy_step_leaves_mail_for_next_input(self):
        runtime = "antigravity"
        self.env["MORU_HOME"] = str(PROJECT)
        (self.state / "moru-root").write_text(str(PROJECT) + "\n")
        with patch.dict(ARGS, ADAPTERS):
            raw = self.envelope(runtime, "<task-notification>" + "a" * 9000)
            self.assertEqual(0, self.call(runtime, raw, python=True)[0])
            store = self.enqueue(runtime)
            before = self.snapshot()
            for mode in (dict(python=True), dict(trap=True)):
                self.assertEqual((0, b"{}\n", b""), self.call(runtime, raw, **mode))
                self.assertEqual(before, self.snapshot())
            outputs = [self.call(runtime, self.envelope(runtime, text)) for text in ("Next.", "Another.")]
            self.assertEqual([(0, b""), (0, b"")], [(code, err) for code, _, err in outputs])
            self.assertEqual([1, 0], [out.count(NOTE.encode()) for _, out, _ in outputs])
            self.assertEqual(1, store.status(runtime)["acked"])
