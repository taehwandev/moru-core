"""One native snapshot may replace the separate Codex Stop reads, never change a verdict."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for _entry in (str(ROOT / "tests"), str(ROOT / "scripts")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import agent_mailbox_task_binding as binding
import claude_stop_gate
import codex_stop_gate as gate
from agent_continuation_checkpoint import write_continuation_checkpoint
from agent_run_registry import transition_run
from support import native_probe_transport as transport
from support.native_probe_transport import NativeProbe
from test_agent_run_interruption import Run

OPERATION = "codex-stop-context"
FIELDS = {"project", "state_dir", "legacy_key", "states", "runtime", "session", "reviews", "now"}
SEPARATE = {"bindings", "evidence-session-matches", "evidence-candidates"}


def reference(payload):
    """Follow codex_stop_context.rs step by step, without the Python owners it stands in for."""
    latest = {}
    for run in json.loads(Path(payload["state_dir"], "run-registry.json").read_text())["runs"]:
        key = run.get("evidence_key") or payload["legacy_key"]
        latest[key] = run
    matches = []
    for key, run in latest.items():
        if run["state"] not in payload["states"]:
            continue
        path = Path(payload["project"], ".moru", "runs", run["run_id"], run["evidence_name"])
        if not path.is_file():
            return None
        bound = json.loads(path.read_text()).get("runtime_session") or {}
        if ((bound.get("runtime"), bound.get("session_id")) == (payload["runtime"], payload["session"])
                and bound.get("resume_generation", 0) == run.get("resume_generation", 0)):
            matches.append([key, run["run_id"], run["evidence_name"]])
    if len(matches) > 1:
        return None
    directory, pending = Path(payload["reviews"]), None
    names = sorted(p.name for p in directory.iterdir() if p.name.endswith(".json")) if directory.exists() else []
    if len(names) > 128:
        return None
    for name in names:
        record = json.loads((directory / name).read_text())
        if (record.get("session_id"), record.get("status")) == (payload["session"], "pending"):
            if type(record.get("expires_at", 0)) not in (int, float):
                return None
            if record.get("expires_at", 0) > payload["now"]:
                pending = pending or name
    return {"claim": matches[0] if matches else None, "pending": pending, "reviewed": len(names)}


class CodexStopContextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {"MORU_STATE_HOME": self.tmp.name + "/state"})
        env.start()
        self.addCleanup(env.stop)
        for name in ("MORU_SESSION_ID", "MORU_WORKER_EVIDENCE", "MORU_SUB_RUN_EVIDENCE"):
            os.environ.pop(name, None)
        self.reviews = Path(self.tmp.name) / "state/codex-operator-review"

    def run_fixture(self, phase="acting", runtime="codex"):
        run = Run(tempfile.mkdtemp(dir=self.tmp.name), runtime, packet=phase is not None, writable=True,
                  version=2 if phase else None)
        if phase:
            write_continuation_checkpoint(
                project=run.project, rules=run.project, run_id=run.run["run_id"], binding_path=run.evidence,
                kind="initial", phase=phase, work={
                    "objective": "Deliver both outcomes", "blockers": ["wait"] if phase == "blocked" else [],
                    "remaining_work": [{"checkpoint": "b", "action": "Finish b"}] if phase == "acting" else []})
        return run

    def review(self, name="a.json", **record):
        self.reviews.mkdir(parents=True, exist_ok=True)
        fields = {"session_id": "bound-session", "status": "pending", "expires_at": time.time() + 60, **record}
        (self.reviews / name).write_text(json.dumps({k: v for k, v in fields.items() if v is not ...}))

    def stop(self, run, native=reference, adapter=gate, **payload):
        """Return the verdict with volatile names removed, and the native operations asked."""
        asked, output = [], io.StringIO()

        def request(_protocol, operation, body, **_):
            asked.append(operation)
            return native(body) if operation == OPERATION and native else None

        with patch.object(NativeProbe, "request", side_effect=request), \
                patch.object(NativeProbe, "available", return_value=True), redirect_stdout(output):
            self.assertEqual(0, adapter.decide({"cwd": str(run.project), "session_id": "bound-session", **payload}))
        text = output.getvalue()
        for value, label in ((str(run.project.resolve()), "PROJECT"), (str(run.project), "PROJECT"),
                             (run.run["run_id"], "RUN")):
            text = text.replace(value, label)
        return (text, run.state()), asked

    def context(self, run, reply, **identity):
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", side_effect=reply if callable(reply) else None,
                             return_value=reply) as request:
            found = binding.stop_context(
                run.project, {"runtime": "codex", "session_id": "bound-session", **identity})
        return found, request

    def test_request_carries_only_the_two_questions_and_no_ambient_credentials(self):
        run = self.run_fixture()
        found, request = self.context(run, lambda _protocol, _operation, body: reference(body))
        protocol, operation, body = request.call_args.args
        self.assertEqual(("--completion-probe", OPERATION, FIELDS), (protocol, operation, set(body)))
        self.assertEqual(["paused", "resuming", "running"], body["states"])
        self.assertEqual(str(self.reviews), body["reviews"])
        self.assertEqual((run.evidence.resolve(), False), tuple(found))
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "synthetic"}):
            self.assertNotIn("OPENROUTER_API_KEY", transport._process_environment(protocol, operation) or {})

    def test_every_stop_state_gets_the_verdict_of_the_separate_reads(self):
        wait, work = {}, "remaining work"
        cases = [
            ("remaining work", "acting", None, {}, work), ("blocked", "blocked", None, {}, ""),
            ("legacy closeout", None, None, {}, "closeout is incomplete"),
            ("resumed legacy", None, None, {"stop_hook_active": True}, "still incomplete after one"),
            ("resumed work", "acting", None, {"stop_hook_active": True}, ""),
            ("user stop", "acting", None, {"user_interrupted": True}, ""),
            ("stop reason", "acting", None, {"stop_reason": "user_stop"}, ""),
            ("approval wait", "acting", wait, {}, ""), ("legacy approval wait", None, wait, {}, ""),
            ("resumed approval wait", None, wait, {"stop_hook_active": True}, ""),
            ("expired approval", "acting", {"expires_at": 1}, {}, work),
            ("undated approval", "acting", {"expires_at": ...}, {}, work),
            ("answered approval", None, {"status": "approved"}, {}, "closeout is incomplete"),
            ("foreign approval", "acting", {"session_id": "other"}, {}, work),
            ("foreign session", "acting", None, {"session_id": "other"}, ""),
        ]
        for label, phase, record, payload, expected in cases:
            with self.subTest(label):
                for old in self.reviews.glob("*.json"):
                    old.unlink()
                if record is not None:
                    self.review(**record)
                separate, _ = self.stop(self.run_fixture(phase), native=None, **payload)
                combined, asked = self.stop(self.run_fixture(phase), **payload)
                self.assertEqual(separate, combined)
                self.assertEqual(bool(expected), bool(combined[0]))
                self.assertIn(expected, combined[0])
                self.assertEqual(1, asked.count(OPERATION))

    def test_one_answer_replaces_the_repeated_run_and_session_reads(self):
        _, asked = self.stop(self.run_fixture())
        self.assertFalse(SEPARATE & set(asked), asked)
        _, declined = self.stop(self.run_fixture(), native=None)
        self.assertEqual(2, declined.count("evidence-session-matches"))

    def test_finished_run_still_reports_its_publication_unless_an_approval_waits(self):
        run = self.run_fixture()
        transition_run(run.project, run.evidence, "completed")
        with patch("agent_pending_publication.pending_session_reason", return_value="publication owed"):
            for native in (reference, None):
                self.assertIn("publication owed", self.stop(run, native)[0][0])
                self.assertIn("stopReason", self.stop(run, native, stop_hook_active=True)[0][0])
            self.review()
            for native in (reference, None):
                self.assertEqual("", self.stop(run, native)[0][0])

    def test_unproven_answers_return_to_the_separate_reads(self):
        run, other = self.run_fixture(), self.run_fixture()
        self.review("wait.json")
        self.review("old.json", expires_at=1)
        good = self.context(run, lambda _p, _o, body: reference(body))[1]
        reply = reference(good.call_args.args[2])
        key, run_id, name = reply["claim"]
        self.assertEqual((run.evidence.resolve(), True), tuple(self.context(run, reply)[0]))
        foreign = reference({**good.call_args.args[2], "project": str(other.project.resolve()),
                             "state_dir": str(other.project.resolve() / ".moru")})["claim"]
        bad = [None, [], {}, {**reply, "allow": True}, {k: v for k, v in reply.items() if k != "pending"}]
        bad += [{**reply, "claim": claim} for claim in (
            False, [], [key, run_id], [key, run_id, 1], ["0" * 64, run_id, name], foreign,
            [key, "../" + run_id, name], [key, run_id + "/", name], [key, run_id.upper() + "A", name], [key, run_id, "../" + name])]
        bad += [{**reply, "pending": pending} for pending in (
            True, "", "missing.json", "old.json", "../codex-operator-review/wait.json", str(self.reviews / "wait.json"))]
        bad += [{**reply, "pending": None, "reviewed": count} for count in (0, 1, 3, 2.0, True, "2", None)]
        for answer in bad:
            with self.subTest(answer=answer):
                self.assertIsNone(self.context(run, answer)[0])
                self.assertEqual(self.stop(run, None)[0], self.stop(run, lambda _body: answer)[0])
        self.assertIsNone(self.context(run, reply, session_id="other")[0])

    def test_failed_native_request_never_ends_the_turn(self):
        for error in (OSError("gone"), ValueError("bad"), RuntimeError("late"), TypeError("shape")):
            with self.subTest(error=error):
                def fail(_body):
                    raise error
                self.assertIn("remaining work", self.stop(self.run_fixture(), fail)[0][0])

    def test_owner_sensitive_or_unregistered_stops_do_not_ask(self):
        run = self.run_fixture()
        for name in ("MORU_WORKER_EVIDENCE", "MORU_SUB_RUN_EVIDENCE"):
            with self.subTest(name), patch.dict(os.environ, {name: str(run.evidence)}):
                self.assertEqual(0, self.context(run, None)[1].call_count)
        with patch.object(gate, "resolve_runtime_evidence", return_value=None):
            self.assertNotIn(OPERATION, self.stop(run)[1])
        with patch.object(NativeProbe, "available", return_value=False), patch.object(NativeProbe, "request") as request:
            self.assertIsNone(binding.stop_context(run.project, run.session))
        request.assert_not_called()
        (run.project / ".moru/run-registry.json").unlink()
        self.assertEqual(0, self.context(run, None)[1].call_count)

    def test_claude_stop_keeps_its_own_reads(self):
        verdict, asked = self.stop(self.run_fixture(runtime="claude"), adapter=claude_stop_gate)
        self.assertIn("remaining work", verdict[0])
        self.assertNotIn(OPERATION, asked)


if __name__ == "__main__":
    unittest.main()
