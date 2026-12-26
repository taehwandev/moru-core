"""One native snapshot may prepare a Claude Stop's facts, never release edits it cannot prove."""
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
import claude_stop_gate as gate
import test_codex_stop_context as codex
from agent_run_registry import transition_run
from support import native_probe_transport as transport
from support.native_probe_transport import NativeProbe

OPERATION = "claude-stop-context"
SESSION = "bound-session"


def edit_state(row, marker, now):
    """Follow claude_stop_context.rs, including its order of answers."""
    state = Path(row["state_dir"])
    stamp = lambda path: path.stat().st_mtime if path.is_file() else None
    edited = stamp(state / "claude-pretool-gate" / f"{marker}.edited")
    if edited is None:
        return "none"
    if row["max_age"] is not None and now - edited > row["max_age"]:
        return "stale"
    for suffix, answer in (("stop-blocked", "reported"), ("finished", "finished"), ("settled", "settled")):
        time_ = stamp(state / "claude-pretool-gate" / f"{marker}.{suffix}")
        if time_ is not None and edited <= time_:
            return answer
    shared = stamp(state / "finish.json")
    if shared is not None and edited <= shared:
        bound = json.loads((state / "finish.json").read_text()).get("runtime_session") or {}
        if bound.get("session_id") == row["session"]:
            return "shared"
    return "owed"


def reference(payload):
    """Answer like the native snapshot: facts for each project, null for an uncertain one."""
    rows, shared = [], {key: payload[key] for key in ("reviews", "now")}
    approvals = None
    for row in payload["projects"]:
        facts = codex.reference({**row, **shared})
        if facts is None:
            return None
        approvals = {key: facts[key] for key in ("pending", "reviewed")}
        rows.append({"claim": facts["claim"], "edits": edit_state(row, payload["marker"], payload["now"])})
    return {**approvals, "projects": rows}


class StopProjectSelectionTests(unittest.TestCase):
    def test_order_and_exact_fallback(self):
        here = Path("/z")
        expected = [here, Path("/a"), Path("/a/../z")]
        with (
            patch.object(gate, "global_state_dir", return_value=Path("/fixture")),
            patch.object(Path, "read_text", return_value=" /a/./ \n\n/z\n/a/../z\n/a"),
            patch.object(NativeProbe, "available", return_value=True) as available,
            patch.object(NativeProbe, "request") as request,
        ):
            request.return_value = {"indexes": [0, 1, 3]}
            self.assertEqual(gate.session_projects(SESSION, here), expected)
            request.assert_called_once_with("--completion-probe", "claude-stop-projects", {
                "projects": ["/z", "/a", "/z", "/a/../z", "/a"],
            })
            for reply in (None, [], {"indexes": [0]}, {"indexes": [1, 0, 3]},
                          {"indexes": [0, 1.0, 3]}, {"indexes": [-1, 99]},
                          {"indexes": [0, 1, 3], "extra": True}):
                with self.subTest(reply=reply):
                    request.return_value = reply
                    self.assertEqual(gate.session_projects(SESSION, here), expected)
            request.side_effect = FileNotFoundError
            self.assertEqual(gate.session_projects(SESSION, here), expected)
            available.return_value = False
            request.reset_mock()
            self.assertEqual(gate.session_projects(SESSION, None), [Path('/a'), here, Path('/a/../z')])
            request.assert_not_called()

    def test_single_project_and_isolated_environment(self):
        with (patch.object(Path, "read_text", return_value="/z\n/z"),
              patch.object(NativeProbe, "available") as available):
            self.assertEqual(gate.session_projects(SESSION, Path("/z")), [Path("/z")])
            available.assert_not_called()
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "fixture"}, clear=True):
            env = transport._process_environment("--completion-probe", "claude-stop-projects")
        self.assertEqual(set(env), {"HOME", "MORU_HOME"})


class ClaudeStopContextTests(unittest.TestCase):
    setUp = codex.CodexStopContextTests.setUp
    review = codex.CodexStopContextTests.review

    def fixture(self, phase="acting", **ages):
        """A run plus markers; each age is seconds before now, and names a marker suffix."""
        run = codex.CodexStopContextTests.run_fixture(self, phase, "claude")
        for name, age in ages.items():
            self.mark(run.project, name, age)
        return run

    def mark(self, project, name, age, text=""):
        state = project / ".moru"
        path = state / "finish.json" if name == "shared" else (
            state / "claude-pretool-gate" / f"{SESSION}.{name.replace('_', '-')}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text or json.dumps({"runtime_session": {"runtime": "claude", "session_id": SESSION}}))
        os.utime(path, (time.time() - age,) * 2)

    def stop(self, run, native=reference, others=(), **payload):
        """Return the verdict, the state it leaves and the native operations it asked for."""
        asked, output = [], io.StringIO()

        def request(_protocol, operation, body, **_):
            asked.append(operation)
            return native(body) if operation == OPERATION and native else None

        projects = [run.project.resolve(), *others]
        with patch.object(NativeProbe, "request", side_effect=request), \
                patch.object(NativeProbe, "available", return_value=True), \
                patch.object(gate, "session_projects", return_value=projects), redirect_stdout(output):
            self.assertEqual(0, gate.decide({"cwd": str(run.project), "session_id": SESSION, **payload}))
        text = output.getvalue()
        for value, label in ((str(run.project.resolve()), "PROJECT"), (run.run["run_id"], "RUN")):
            text = text.replace(value, label)
        reported = (run.project / ".moru/claude-pretool-gate" / f"{SESSION}.stop-blocked").exists()
        return (text, run.state(), reported), asked

    def contexts(self, limits, reply, **identity):
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", side_effect=reply if callable(reply) else None,
                             return_value=reply) as request:
            found = binding.stop_contexts(limits, {"runtime": "claude", "session_id": SESSION, **identity}, SESSION)
        return found, request

    def test_one_request_carries_every_project_and_no_ambient_credentials(self):
        here, there = self.fixture(edited=5), self.fixture(None, edited=5, finished=1)
        limits = {here.project: None, there.project: 86_400}
        found, request = self.contexts(limits, lambda _protocol, _operation, body: reference(body))
        protocol, operation, body = request.call_args.args
        self.assertEqual(1, request.call_count)
        self.assertEqual(("--completion-probe", OPERATION), (protocol, operation))
        self.assertEqual({"session", "marker", "reviews", "now", "projects"}, set(body))
        self.assertEqual([None, 86_400], [row["max_age"] for row in body["projects"]])
        self.assertEqual({"project", "state_dir", "legacy_key", "runtime", "session", "states", "max_age"},
                         set(body["projects"][0]))
        self.assertEqual({here.project: ((here.evidence.resolve(), False), "owed"),
                          there.project: ((there.evidence.resolve(), False), "finished")}, found)
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "synthetic"}):
            self.assertNotIn("OPENROUTER_API_KEY", transport._process_environment(protocol, operation) or {})

    def test_every_stop_state_gets_the_verdict_of_the_separate_reads(self):
        work, edits, active = "remaining work", "unverified edits", {"stop_hook_active": True}
        cases = [
            ("remaining work", "acting", {}, {}, work), ("blocked", "blocked", {}, {}, ""),
            ("resumed work", "acting", {}, active, ""), ("user stop", "acting", {}, {"user_interrupted": True}, ""),
            ("nothing left, new edits", "blocked", {"edited": 5}, {}, edits),
            ("legacy without edits", None, {}, {}, ""), ("legacy edits", None, {"edited": 5}, {}, edits),
            ("legacy edits, user stop", None, {"edited": 5}, {"user_interrupted": True}, edits),
            ("legacy edits, resumed", None, {"edited": 5}, active, ""),
            ("reported", None, {"edited": 5, "stop_blocked": 5}, {}, ""),
            ("edits after report", None, {"edited": 5, "stop_blocked": 6}, {}, edits),
            ("finished", None, {"edited": 5, "finished": 1}, {}, ""),
            ("edits after finish", None, {"edited": 5, "finished": 6}, {}, edits),
            ("settled", None, {"edited": 5, "settled": 1}, {}, ""),
            ("edits after settlement", None, {"edited": 5, "settled": 6}, {}, edits),
            ("shared finish", None, {"edited": 5, "shared": 1}, {}, ""),
            ("edits after shared finish", None, {"edited": 5, "shared": 6}, {}, edits),
            ("old edits here", None, {"edited": 90_000}, {}, edits),
            ("foreign session", "acting", {"edited": 5}, {"session_id": "other"}, ""),
        ]
        for label, phase, ages, payload, expected in cases:
            with self.subTest(label):
                separate, _ = self.stop(self.fixture(phase, **ages), native=None, **payload)
                combined, asked = self.stop(self.fixture(phase, **ages), **payload)
                self.assertEqual(separate, combined)
                self.assertEqual(bool(expected), bool(combined[0]))
                self.assertIn(expected, combined[0])
                self.assertEqual(1, asked.count(OPERATION))
                self.assertNotIn("evidence-session-matches", asked)

    def test_approval_wait_and_finished_runs_keep_their_verdicts(self):
        for native in (reference, None):
            run = self.fixture("acting")
            self.assertIn("remaining work", self.stop(run, native)[0][0])
            done = self.fixture("acting")
            transition_run(done.project, done.evidence, "completed")
            with patch("agent_pending_publication.pending_session_reason", return_value="publication owed"):
                self.assertIn("publication owed", self.stop(done, native)[0][0])
                self.review()
                self.assertEqual("", self.stop(done, native)[0][0])
            self.assertEqual("", self.stop(run, native)[0][0])
            (self.reviews / "a.json").unlink()

    def test_all_projects_share_one_request_and_old_foreign_edits_expire(self):
        for age, expected in ((5, "unverified edits"), (90_000, "")):
            with self.subTest(age=age):
                there = self.fixture(None, edited=age)
                combined, asked = self.stop(self.fixture(None), others=[there.project])
                separate, before = self.stop(self.fixture(None), None, others=[self.fixture(None, edited=age).project])
                self.assertEqual((bool(separate[0]), *separate[1:]), (bool(combined[0]), *combined[1:]))
                self.assertEqual(bool(expected), bool(combined[0]))
                self.assertIn(expected, combined[0])
                self.assertEqual((1, 0), (asked.count(OPERATION), asked.count("evidence-session-matches")))
                self.assertGreaterEqual(before.count("evidence-session-matches"), 4)

    def test_quiet_answers_count_only_when_their_marker_proves_them(self):
        def claims(answer):
            return lambda body: {**reference(body), "projects": [
                {**row, "edits": answer} for row in reference(body)["projects"]]}

        for answer in ("none", "stale", "reported", "finished", "settled", "shared", "owed", "", "closed"):
            with self.subTest(answer=answer):
                run = self.fixture(None, edited=5, finished=6, settled=6, stop_blocked=6, shared=6)
                self.assertIn("unverified edits", self.stop(run, claims(answer))[0][0])
        for answer in ("owed", "", "finished"):
            with self.subTest("needless report", answer=answer):
                self.assertEqual("", self.stop(self.fixture(None, edited=5, settled=1), claims(answer))[0][0])
        again = AssertionError("read again")
        with patch.object(gate, "session_closed", side_effect=again), \
                patch.object(binding, "ordered_paths", side_effect=again):
            self.review(session_id="other")
            self.assertEqual("", self.stop(self.fixture(None, edited=5, settled=1))[0][0])

    def test_unproven_answers_return_to_the_separate_reads(self):
        run = self.fixture()
        self.review("old.json", expires_at=1)
        limits = {run.project: None}
        body = self.contexts(limits, lambda _p, _o, body: reference(body))[1].call_args.args[2]
        reply = reference(body)
        row = reply["projects"][0]
        key, run_id, name = row["claim"]
        self.assertEqual([run.project], list(self.contexts(limits, reply)[0]))
        bad = [None, [], {}, {**reply, "allow": True}, {**reply, "pending": "old.json"}, {**reply, "reviewed": 0}]
        bad += [{**reply, "projects": rows} for rows in (
            None, {}, [], [row, row], [None], [[]], [{**row, "allow": True}], [{"claim": None}],
            [{**row, "edits": None}], [{**row, "edits": ["none"]}], [{**row, "claim": False}],
            [{**row, "claim": ["0" * 64, run_id, name]}], [{**row, "claim": [key, run_id, "../" + name]}])]
        expected = self.stop(self.fixture(), None)[0]
        self.assertIn("remaining work", expected[0])
        for answer in bad:
            with self.subTest(answer=answer):
                self.assertEqual({}, self.contexts(limits, answer)[0])
                self.assertEqual(expected, self.stop(run, lambda _body: answer)[0])
        self.assertEqual({}, self.contexts(limits, reply, session_id="other")[0])

    def test_one_uncertain_project_does_not_hide_the_others(self):
        here, there = self.fixture(None), self.fixture(None, edited=5)
        native = lambda body: {**reference(body), "projects": [None, reference(body)["projects"][1]]}
        found = self.contexts({here.project: None, there.project: None}, lambda _p, _o, body: native(body))[0]
        self.assertEqual([there.project], list(found))
        self.assertIn("unverified edits", self.stop(here, native, others=[there.project])[0][0])

    def test_failed_native_request_keeps_the_separate_verdict(self):
        for error in (OSError("gone"), ValueError("bad"), RuntimeError("late"), TypeError("shape")):
            with self.subTest(error=error):
                def fail(_body):
                    raise error
                self.assertIn("unverified edits", self.stop(self.fixture(None, edited=5), fail)[0][0])

    def test_owner_sensitive_or_unregistered_projects_are_not_asked(self):
        run = self.fixture()
        limits = {run.project: None}
        for name in ("MORU_WORKER_EVIDENCE", "MORU_SUB_RUN_EVIDENCE"):
            with self.subTest(name), patch.dict(os.environ, {name: str(run.evidence)}):
                self.assertEqual(0, self.contexts(limits, None)[1].call_count)
        with patch.object(NativeProbe, "available", return_value=False), patch.object(NativeProbe, "request") as request:
            self.assertEqual({}, binding.stop_contexts(limits, run.session, SESSION))
        request.assert_not_called()
        empty = Path(tempfile.mkdtemp(dir=self.tmp.name))
        self.assertEqual(0, self.contexts({empty: None}, None)[1].call_count)
        many = {self.fixture(None).project: None for _ in range(9)}
        body = self.contexts({empty: None, **many}, None)[1].call_args.args[2]
        self.assertEqual([str(p.resolve()) for p in list(many)[:8]], [row["project"] for row in body["projects"]])

    def test_another_runtime_through_this_gate_asks_for_its_own_session(self):
        with patch.dict(os.environ, {"MORU_STOP_RUNTIME": "agy"}):
            runtimes = []
            self.stop(self.fixture(), lambda body: runtimes.extend(row["runtime"] for row in body["projects"]))
        self.assertEqual(["antigravity"], runtimes)


if __name__ == "__main__":
    unittest.main()
