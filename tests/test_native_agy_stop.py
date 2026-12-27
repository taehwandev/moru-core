"""AGY Stop through the generated launcher with an isolated transcript and HOME."""
import json
import unittest

import test_native_adapter_callbacks as callbacks
from native_stop_support import markers


class AgyStopTests(unittest.TestCase):
    def setUp(self):
        self.case = case = callbacks.AdapterCallbacks()
        self.addCleanup(case.doCleanups)
        case.setUp()
        markers(case.project, "sid", closed=False)
        self.args = ("agy-hook", "stop", dict(case.step, hookEventName="Stop"))
        self.plan, self.task = case.wait_steps()
        self.read = dict(name="read_file", args={"Path": "example.txt"})
        self.command = self.plan["tool_calls"][0]

    def transcript(self, *rows):
        self.case.transcript.write_text("".join(json.dumps(row) + "\n" for row in rows))

    def expect_wait(self):
        case = self.case
        before = case.snapshot()
        expected = case.invoke(*self.args, backend="python")
        self.assertEqual((0, b"{}\n", b""), expected)
        self.assertEqual(before, case.snapshot())
        self.assertEqual(expected, case.invoke(*self.args, PATH=str(case.trap)))
        self.assertEqual(before, case.snapshot())
        self.assertFalse((case.base / "home/calls").exists())

    def test_non_daemon_batch_keeps_the_process_waiting(self):
        for calls in ([self.read, self.command], [self.command, self.read], [self.read]):
            with self.subTest(calls=calls):
                self.transcript(dict(self.plan, tool_calls=calls), self.task)
                self.expect_wait()
        self.transcript(dict(step_index=0, type="USER_INPUT", content="x" * 131072),
                        dict(self.plan, tool_calls=[self.read, self.command]),
                        dict(step_index=2, type="GENERIC", source="MODEL", status="DONE"),
                        dict(self.task, step_index=3),
                        dict(step_index=4, type="PLANNER_RESPONSE", content="x" * 32768))
        self.expect_wait()

    def test_ambiguous_call_and_stop_signals_replay_the_original_input(self):
        for call in (
                {}, None, dict(name="", args={}), dict(name=23, args={}),
                dict(self.read, args="{}"), dict(self.read, args={"IsDaemon": True}),
                dict(self.command, args={"IsDaemon": "true"}), dict(self.command, args={"IsDaemon": True})):
            with self.subTest(call=call):
                self.transcript(dict(self.plan, tool_calls=[self.read, call]), self.task)
                self.case.replay(*self.args)
        self.transcript(dict(self.plan, tool_calls=[self.read, self.command]), self.task)
        for key in ("approval_pending", "waiting_for_approval", "interrupted", "user_interrupted"):
            self.case.replay(*self.args[:2], dict(self.args[2], **{key: True}))
        self.case.replay(*self.args, PYTHONWARNINGS="default")
        self.case.replay(*self.args[:2], b" {invalid")

    def test_settlement_after_a_mixed_batch_cannot_hide_unreported_edits(self):
        self.transcript(dict(step_index=0, type="USER_INPUT", content="x" * 131072),
                        dict(self.plan, tool_calls=[self.read, self.command]), self.task,
                        dict(step_index=3, type="SYSTEM_MESSAGE",
                             content='Task id "sid/task-2" finished with result: ok'),
                        dict(step_index=4, type="PLANNER_RESPONSE"))
        self.case.replay(*self.args)
        self.expect_continuation()

    def expect_continuation(self):
        results = []
        for backend in ("python", "auto"):
            result = self.case.invoke(*self.args, backend=backend)
            self.assertEqual("continue", json.loads(result[1])["decision"])
            counter = self.case.agy / "sid.stop.json"
            record = json.loads(counter.read_bytes())
            self.assertGreater(record.pop("at"), 0)
            counter.unlink()
            results.append((result, record, self.case.snapshot()))
            (self.case.project / ".moru").rename(self.case.base / backend)
            markers(self.case.project, "sid", closed=False)
        self.assertEqual(*results)

    def test_malformed_input_matches_python(self):
        for raw in (b" {invalid", b'{"hookEventName":1}', b"[]"):
            with self.subTest(raw=raw):
                self.case.replay(*self.args[:2], raw)
                before = self.case.snapshot()
                expected = self.case.invoke(*self.args[:2], raw, backend="python")
                self.assertEqual(before, self.case.snapshot())
                self.assertEqual(expected, self.case.invoke(*self.args[:2], raw))
                self.assertEqual(before, self.case.snapshot())

    def test_large_transcript_wait_preserves_the_complete_plan(self):
        self.transcript(dict(self.plan, tool_calls=[self.command, self.read]), self.task)
        file = self.case.transcript
        tail = file.read_bytes()
        # Start the 4 MiB window in the middle of a UTF-8 character.
        gap = 4 * 1024 * 1024 - len(tail) - 3
        file.write_bytes(b"prefix" + "한".encode() + b"x" * gap + b"\n" + tail)
        self.expect_wait()
        # A long final planner step hides the signal from a short suffix.
        with file.open("a") as out:
            out.write(json.dumps(dict(step_index=3, type="PLANNER_RESPONSE", content="x" * 32768)) + "\n")
        self.expect_wait()
        self.case.replay(*self.args, PYTHONWARNINGS="default")
        # Python discards the first line even when the offset lands exactly
        # on a record boundary. A result without its plan cannot prove a wait.
        file.write_bytes(b"\n" + tail.rstrip().ljust(4 * 1024 * 1024 - 1) + b"\n")
        self.case.replay(*self.args)

    def test_large_transcript_uncertainty_and_settlement_replay(self):
        daemon = dict(self.command, args={"IsDaemon": True})
        settled = dict(step_index=3, type="SYSTEM_MESSAGE",
                       content='Task id "sid/task-2" finished with result: ok')
        for steps in ((dict(self.plan, tool_calls=[daemon]), self.task),
                      (self.plan, self.task, dict(self.task, status="DONE")),
                      (self.plan, self.task, settled)):
            self.transcript(*steps)
            file = self.case.transcript
            file.write_bytes(b"x" * (4 * 1024 * 1024) + b"\n" + file.read_bytes())
            self.case.replay(*self.args)
        self.expect_continuation()
