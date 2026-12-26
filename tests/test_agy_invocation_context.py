"""One native request may prepare an AGY model step's facts, never decide what the step delivers."""
from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for _entry in (str(ROOT / "tests"), str(ROOT / "scripts")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import agy_hook_adapter as adapter
import agy_hook_state
import agy_required_docs_hook as docs_hook
import test_codex_stop_context as codex
from agent_run_registry import transition_run
from support import native_doc_transcript, native_probe_transport as transport
from support.native_probe_transport import NativeProbe
from test_agent_run_interruption import Run

OPERATION = "agy-invocation-context"
SESSION = "bound-session"
CHECKPOINT = {"type": "CHECKPOINT", "content": "# Resuming from a compaction\n\nsummary"}
RUN_LOOKUPS = {"nearest-registry-project", "bindings", "evidence-session-matches", "evidence-candidates"}


def run_row(workspace, session, states):
    """Follow active_run in agy_invocation_context.rs."""
    place = Path(workspace)
    if states is None or not place.is_absolute() or ".." in place.parts:
        return None
    project = next((at for at in (place, *place.parents) if (at / ".moru/run-registry.json").is_file()), None)
    if project is None:
        return {"project": None, "claim": None}
    root = project.resolve()
    facts = codex.reference({"project": str(root), "state_dir": str(root / ".moru"), "runtime": "antigravity",
                             "legacy_key": hashlib.sha256(b".moru/preflight.json").hexdigest(),
                             "session": session, "states": states, "reviews": "/nonexistent", "now": 0.0})
    return facts and {"project": str(project), "claim": facts["claim"]}


def reference(payload):
    """Answer like the native request: each uncertain fact is null on its own."""
    event = payload["event"]
    session, workspaces = event["conversationId"] or "", event["workspacePaths"] or []
    transcript = event["transcriptPath"]
    if len(workspaces) > 8:
        return None
    count = None
    if transcript and Path(transcript).is_absolute() and Path(transcript).is_file():
        rows = [json.loads(line) for line in Path(transcript).read_text().splitlines() if '"CHECKPOINT"' in line]
        count = sum(row["type"] == "CHECKPOINT" for row in rows)
    return {"request": [session, workspaces, (transcript or "") if session and workspaces else ""],
            "compactions": count, "runs": [run_row(place, session, payload["states"]) for place in workspaces]}


class AgyInvocationContextTests(unittest.TestCase):
    setUp = codex.CodexStopContextTests.setUp

    def fixture(self, docs=("guide.md",)):
        """A running AGY run that still owes its required docs, and the transcript of its conversation."""
        base = Path(tempfile.mkdtemp(dir=self.tmp.name)).resolve()
        run = Run(str(base), "antigravity", packet=True, writable=True)
        for doc in docs:
            (run.project / doc).write_text(f"Follow {doc}.\n")
        run.route["required_docs"] = list(docs)
        run.evidence.write_text(json.dumps(run.binding))
        (run.project / "app").mkdir()
        self.transcript = base / "transcript.jsonl"
        self.transcript.write_text("")
        return run

    def append(self, *rows):
        with self.transcript.open("a") as handle:
            handle.writelines(json.dumps(row) + "\n" for row in rows)

    def payload(self, *workspaces, **fields):
        return {"conversationId": SESSION, "workspacePaths": [str(path) for path in workspaces],
                "transcriptPath": str(self.transcript), "lastUserInput": "do it", **fields}

    def test_standalone_batch_replays_claims_and_preserves_delivery_order(self):
        first, second = self.fixture(), self.fixture(("second.md",))
        places = [str(first.project), str(second.project), str(first.project)]
        request = (SESSION, places, str(self.transcript))
        calls = []

        def probe(protocol, operation, body, **kwargs):
            if operation != "agy-delivery-runs":
                return None
            calls.append((protocol, body["session"], body["workspaces"]))
            return {"session": SESSION, "runs": {
                path: run_row(path, SESSION, body["states"]) for path in reversed(places)}}

        def invoke():
            out, err = io.StringIO(), io.StringIO()
            with patch.object(sys, "stdin", io.StringIO(json.dumps(self.payload(*places)))), patch.object(
                    sys, "stdout", out), patch.object(sys, "stderr", err):
                self.assertEqual(0, docs_hook.main())
            self.assertEqual("", err.getvalue())
            return out.getvalue()

        with patch.object(NativeProbe, "request", return_value=None):
            expected = [invoke() for _ in range(3)]
        self.assertIn("Follow guide.md.", expected[0])
        self.assertIn("Follow second.md.", expected[1])
        self.assertEqual("{}", expected[2])
        self.forget(first)
        self.forget(second)
        with patch.object(docs_hook, "agy_delivery_request", return_value=request), patch.object(
                NativeProbe, "request", side_effect=probe), patch(
                "agent_runtime_session.resolve_runtime_evidence") as resolve:
            self.assertEqual(expected, [invoke() for _ in range(3)])
            resolve.assert_not_called()
        self.assertEqual([("--completion-probe", SESSION, places)] * 3, calls)

    def test_standalone_declines_and_unproven_rows_cannot_hide_required_docs(self):
        run = self.fixture()
        place, plain = str(run.project), str(self.transcript.parent)
        request = (SESSION, [plain, place], str(self.transcript))
        empty = {"project": None, "claim": None}
        rows = {plain: empty, place: {"project": place, "claim": None}}
        for reply in (None, {}, {"session": "other", "runs": rows},
                      {"session": SESSION, "runs": {plain: empty}},
                      {"session": SESSION, "runs": {plain: empty, place: empty}},
                      {"session": SESSION, "runs": rows}):
            with self.subTest(reply=reply), patch.object(NativeProbe, "request", return_value=None):
                with patch.object(NativeProbe, "request", return_value=reply):
                    runs = docs_hook._standalone_runs(request)
                self.assertNotIn(place, runs)
                text = docs_hook._delivered_text({}, lambda p: run.evidence if p == run.project else None,
                                                 request, runs)
                self.assertIn("Follow guide.md.", text)
                self.forget(run)
        with patch.object(NativeProbe, "request") as probe, patch(
                "agent_runtime_session.launcher_binding_decides_run", return_value=True):
            self.assertEqual({}, docs_hook._standalone_runs(request))
            probe.assert_not_called()

    def steps(self, payloads, native=reference, scripts=None, between=None):
        """Run the model steps with fresh markers; return each answer and each step's native requests."""
        asked, answers = [], []

        def request(_protocol, operation, body, **_):
            asked[-1].append(operation)
            return native(json.loads(json.dumps(body))) if operation == OPERATION and native else None

        guidance = scripts or (lambda name, *_: "# Moru Core Workflow Route\n" if name == "workflow.py" else "")
        with tempfile.TemporaryDirectory() as markers, patch.object(agy_hook_state, "MARKER_DIR", Path(markers)), \
                patch.object(NativeProbe, "request", side_effect=request), \
                patch.object(NativeProbe, "available", return_value=True), \
                patch.object(adapter, "run_script", side_effect=guidance):
            for index, payload in enumerate(payloads):
                if between and index:
                    between(index)
                asked.append([])
                answers.append(adapter.pre_invocation(payload))
        return answers, asked

    def forget(self, run):
        """Undo a delivery, so the same steps can run again from the same state."""
        for path in run.evidence.parent.iterdir():
            if path != run.evidence:
                path.unlink()
        self.transcript.write_text("")

    def test_a_repeated_step_asks_once_for_what_took_a_process_each(self):
        run = self.fixture()
        payload = self.payload(run.project)
        _, before = self.steps([payload] * 3, native=None)
        self.forget(run)
        _, after = self.steps([payload] * 3)
        single = {"agy-compaction-count", "agy-delivery-request"}
        self.assertTrue(single | RUN_LOOKUPS <= set(before[2]))
        for step in after:
            self.assertEqual(1, step.count(OPERATION))
            self.assertFalse(single & set(step))
        # The first step runs guidance scripts, so it looks its run up again after them.
        self.assertTrue(RUN_LOOKUPS & set(after[0]))
        self.assertFalse(RUN_LOOKUPS & set(after[1]) or RUN_LOOKUPS & set(after[2]))

    def test_the_request_carries_only_this_event_and_no_ambient_credentials(self):
        run = self.fixture()
        seen = []
        self.steps([self.payload(run.project, secretField="private")], native=lambda body: seen.append(body))
        self.assertEqual([{"event", "states", "digit_limit"}], [set(body) for body in seen])
        self.assertEqual({"conversationId": SESSION, "workspacePaths": [str(run.project)],
                          "transcriptPath": str(self.transcript)}, seen[0]["event"])
        self.assertEqual(["paused", "resuming", "running"], seen[0]["states"])
        self.assertIs(int, type(seen[0]["digit_limit"]))
        with patch.dict(os.environ, {"HOME": "/h", "OPENROUTER_API_KEY": "x", "MORU_WORKER_EVIDENCE": "y"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"},
                             set(transport._process_environment("--completion-probe", OPERATION)))

    def test_every_step_delivers_the_same_with_and_without_the_native_answer(self):
        run, other = self.fixture(), Path(tempfile.mkdtemp(dir=self.tmp.name)).resolve()
        here = str(run.project)
        compact = lambda _index: self.append(CHECKPOINT)
        cases = {
            "repeat": ([self.payload(here)] * 3, None),
            "compacted": ([self.payload(here)] * 3, compact),
            "folder inside the project": ([self.payload(run.project / "app")] * 2, None),
            "second workspace holds the run": ([self.payload(other, here)] * 2, None),
            "no project": ([self.payload(other)] * 2, None),
            "another conversation": ([self.payload(here, conversationId="other")] * 2, None),
            "no conversation": ([self.payload(here, conversationId=None)] * 2, None),
            "no workspace": ([self.payload(workspacePaths=None)] * 2, None),
            "relative workspace": ([self.payload("project")] * 2, None),
            "empty prompt": ([self.payload(here, lastUserInput="")] * 2, compact),
            "no transcript": ([self.payload(here, transcriptPath=None)] * 2, None),
            "missing transcript": ([self.payload(here, transcriptPath=here + "/gone")] * 2, None),
            "too many workspaces": ([self.payload(*[other] * 8, here)] * 2, None),
            "unusual types": ([self.payload(here, transcriptPath=5)] * 2, None),
        }
        delivered = {}
        for name, (payloads, between) in cases.items():
            with self.subTest(name):
                local, _ = self.steps(payloads, native=None, between=between)
                kept = sorted((path.name, path.read_bytes()) for path in run.evidence.parent.glob("*.json"))
                self.forget(run)
                native, asked = self.steps(payloads, between=between)
                self.assertEqual(local, native)
                self.assertEqual(kept, sorted((path.name, path.read_bytes())
                                              for path in run.evidence.parent.glob("*.json")))
                self.forget(run)
                delivered[name] = "Follow guide.md." in json.dumps(native)
                self.assertEqual(name != "unusual types", OPERATION in asked[0])
                self.assertEqual(name == "too many workspaces",
                                 any("agy-delivery-request" in step for step in asked))
        self.assertTrue(delivered["repeat"] and delivered["second workspace holds the run"])
        self.assertFalse(delivered["another conversation"] or delivered["no project"])

    def test_docs_arrive_on_the_step_after_a_run_is_bound(self):
        run, plain = self.fixture(), Path(tempfile.mkdtemp(dir=self.tmp.name)).resolve()

        def bind(_index=0, session=SESSION):
            run.binding["runtime_session"] = {"runtime": "antigravity", "session_id": session}
            run.evidence.write_text(json.dumps(run.binding))

        payloads = [self.payload(plain, run.project)] * 3
        results = []
        for native in (None, reference):
            bind(session="unbound")
            answers, asked = self.steps(payloads, native=native, between=bind)
            results.append(answers)
            self.forget(run)
        self.assertEqual(results[0], results[1])
        self.assertEqual([False, True, False], ["Follow guide.md." in json.dumps(answer) for answer in answers])
        self.assertFalse(RUN_LOOKUPS & {*asked[1], *asked[2]}, "a folder without a project is known too")

    def test_a_reply_that_cannot_be_replayed_changes_nothing(self):
        run, stranger = self.fixture(), self.fixture()
        self.append(CHECKPOINT)
        payload = self.payload(run.project / "app")
        good = reference({"event": payload, "states": ["running"]})
        row = good["runs"][0]
        self.assertIsNotNone(row["claim"])
        rows = lambda *values: {**good, "runs": list(values)}
        replies = {
            "none": None, "list": [], "extra": {**good, "extra": 1}, "missing": {"request": good["request"]},
            "conversation": {**good, "request": ["other", *good["request"][1:]]},
            "workspace": {**good, "request": [SESSION, [str(stranger.project)], good["request"][2]]},
            "transcript": {**good, "request": [*good["request"][:2], "/other"]},
            "negative count": {**good, "compactions": -1}, "true count": {**good, "compactions": True},
            "no rows": rows(), "two rows": rows(row, row),
        }
        partial = {
            "null row": rows(None), "text row": rows("run"), "extra field": rows({**row, "x": 1}),
            "hidden project": rows({"project": None, "claim": None}),
            "nearer project": rows({**row, "project": str(run.project / "app")}),
            "foreign project": rows({**row, "project": str(stranger.project)}),
            "numeric project": rows({**row, "project": 1}),
            "foreign claim": rows({**row, "claim": run_row(str(stranger.project), SESSION, ["running"])["claim"]}),
            "short claim": rows({**row, "claim": row["claim"][:2]}),
            "climbing claim": rows({**row, "claim": [row["claim"][0], "../" + row["claim"][1], row["claim"][2]]}),
        }
        read = lambda reply: self.context(payload, reply)
        self.assertEqual({str(run.project / "app"): run.evidence}, read(good).runs)
        for name, reply in replies.items():
            with self.subTest(name):
                self.assertEqual((None, None, {}), tuple(read(reply)))
        for name, reply in partial.items():
            with self.subTest(name):
                self.assertEqual((1, tuple(good["request"]), {}), tuple(read(reply)))

        relative = self.payload("project")
        reply = {"request": [SESSION, ["project"], str(self.transcript)], "compactions": 1,
                 "runs": [{"project": None, "claim": None}]}
        self.assertEqual({}, self.context(relative, reply).runs)

    def context(self, payload, reply):
        native = reply if callable(reply) else lambda *_args, **_kwargs: reply
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", side_effect=native):
            return docs_hook.invocation_context(payload)

    def test_a_claim_bound_to_another_conversation_is_not_followed(self):
        run = self.fixture()
        payload = self.payload(run.project)
        good = reference({"event": payload, "states": ["running"]})
        self.assertEqual({str(run.project): run.evidence}, self.context(payload, good).runs)
        run.binding["runtime_session"] = {"runtime": "antigravity", "session_id": "other"}
        run.evidence.write_text(json.dumps(run.binding))
        self.assertEqual({}, self.context(payload, good).runs)
        run.binding["runtime_session"] = {"runtime": "claude", "session_id": SESSION}
        run.evidence.write_text(json.dumps(run.binding))
        self.assertEqual({}, self.context(payload, good).runs)

    def test_a_run_settled_by_the_guidance_scripts_is_not_delivered_to(self):
        run = self.fixture()

        def scripts(name, *_):
            if name == "workflow.py" and run.state() == "running":
                transition_run(run.project, run.evidence, "cancelled")
            return ""

        answers, asked = self.steps([self.payload(run.project)] * 2, scripts=scripts)
        self.assertEqual(("cancelled", [{}, {}]), (run.state(), answers))
        self.assertIn("bindings", asked[0])

    def test_a_launcher_binding_keeps_run_selection_in_python(self):
        run = self.fixture()
        for name in ("MORU_WORKER_EVIDENCE", "MORU_SUB_RUN_EVIDENCE"):
            with self.subTest(name), patch.dict(os.environ, {name: str(run.evidence)}):
                seen = []

                def native(body):
                    seen.append(body["states"])
                    return reference(body)

                _, asked = self.steps([self.payload(run.project)] * 2, native=native)
                self.assertEqual([None, None], seen)
                self.assertIn("nearest-registry-project", asked[1])
                self.assertNotIn("agy-compaction-count", asked[1])

    def test_a_failing_request_leaves_the_step_unchanged(self):
        run = self.fixture()
        payload = self.payload(run.project)
        expected, _ = self.steps([payload] * 2, native=None)
        for error in (OSError("gone"), ValueError("bad"), RuntimeError("late"), KeyError("unexpected")):
            with self.subTest(type(error).__name__):
                self.forget(run)

                def fail(_body):
                    raise error

                self.assertEqual(expected, self.steps([payload] * 2, native=fail)[0])

    def test_an_unavailable_binary_costs_no_process(self):
        run = self.fixture()
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}), \
                patch.object(transport.subprocess, "run", side_effect=AssertionError("started")):
            self.assertEqual((None, None, {}), tuple(docs_hook.invocation_context(self.payload(run.project))))
            self.assertIsNone(native_doc_transcript.agy_invocation(self.payload(run.project), None))


if __name__ == "__main__":
    unittest.main()
