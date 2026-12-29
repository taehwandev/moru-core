"""Repeated AGY prompts must not suppress another workspace's required documents."""
import fcntl
import hashlib
import json
import unittest

import test_native_adapter_callbacks as callbacks


class AgyInvocationTests(unittest.TestCase):
    def setUp(self):
        self.case = case = callbacks.AdapterCallbacks()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.args = ("agy-hook", "pre-invocation", dict(case.step, hookEventName="PreInvocation"))
        self.state = case.project / ".moru"
        self.registry = self.state / "run-registry.json"
        self.peer = self.claim(case.project, "peer", "a")
        self.register(self.peer)

    def claim(self, project, session, letter):
        state = project / ".moru"
        path = state / "runs" / (letter * 32) / "preflight.json"
        path.parent.mkdir(parents=True)
        for name in (".state.lock.lock", ".run-registry.json.lock"):
            (state / name).touch()
        (project / "guide.md").write_text("synthetic required guidance\n")
        identity = dict(runtime="antigravity", session_id=session, resume_generation=1)
        path.write_text(json.dumps(dict(project=str(project), rules=str(project),
                                        runtime_session=identity, route={"required_docs": ["guide.md"]})))
        key = hashlib.sha256(str(path.relative_to(project)).encode()).hexdigest()
        return dict(run_id=path.parent.name, evidence_name=path.name, evidence_key=key,
                    state="running", resume_generation=1)

    def register(self, *rows):
        self.registry.write_text(json.dumps(dict(schema_version=1, runs=rows)))

    def test_foreign_work_needs_neither_delivery_nor_python(self):
        case = self.case
        for status in ("running", "paused", "resuming", "interrupted", "blocked", "reconcile_required"):
            with self.subTest(status=status):
                self.register(dict(self.peer, state=status))
                before = case.snapshot()
                expected = case.invoke(*self.args, backend="python")
                self.assertEqual((0, b"{}\n", b""), expected)
                self.assertEqual(before, case.snapshot())
                self.assertEqual(expected, case.invoke(*self.args, PATH=str(case.trap)))
                self.assertFalse((case.base / "home/calls").exists())
                self.assertEqual(before, case.snapshot())

    def test_local_claim_after_foreign_work_delivers_once(self):
        case = self.case
        own = self.claim(case.project, "sid", "b")
        for status in ("paused", "resuming", "interrupted", "blocked", "reconcile_required", "running"):
            self.register(self.peer, dict(own, state=status))
            case.replay(*self.args)
        results = []
        for backend in ("python", "auto"):
            output = case.invoke(*self.args, backend=backend)
            self.assertIn(b"synthetic required guidance", output[1])
            self.assertEqual((0, b"{}\n", b""), case.invoke(*self.args, backend=backend))
            results.append((output, case.snapshot()))
            if backend == "python":
                self.state.rename(case.base / "saved")
                self.register(self.claim(case.project, "peer", "a"), self.claim(case.project, "sid", "b"))
        self.assertEqual(*results)

    def test_own_run_changed_document_and_partial_marker_replay(self):
        case = self.case
        own = self.claim(case.project, "sid", "b")
        self.register(own)
        (case.project / "guide.md").write_text("changed required guidance\n")
        case.replay(*self.args)
        self.assertIn(b"changed required guidance", case.invoke(*self.args, backend="python")[1])
        marker = self.state / "runs" / own["run_id"] / "required-docs-delivered.json"
        self.assertTrue(marker.is_file())
        marker.write_bytes(b'{"delivered":[')
        case.replay(*self.args)
        self.register(dict(own, resume_generation=2))
        case.replay(*self.args)

    def test_ambiguous_claims_missing_evidence_and_locks_replay(self):
        case = self.case
        for change in (dict(state="claiming"), dict(state="unknown"), dict(resume_generation=2),
                       dict(evidence_key="0" * 64), dict(evidence_name="../preflight.json")):
            self.register(dict(self.peer, **change))
            case.replay(*self.args)
        self.register(self.peer)
        for name in (".state.lock.lock", ".run-registry.json.lock"):
            with (self.state / name).open() as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                case.replay(*self.args)
        for key in ("MORU_SUB_RUN_EVIDENCE", "MORU_WORKER_EVIDENCE", "PYTHONWARNINGS"):
            case.replay(*self.args, **{key: "default"})
        path = self.state / "runs" / self.peer["run_id"] / "preflight.json"
        path.write_text("{invalid")
        case.replay(*self.args)
        path.unlink()
        case.replay(*self.args)
        path.symlink_to(self.registry)
        case.replay(*self.args)

    def test_malformed_request_preserves_state_and_replays_once(self):
        case = self.case
        for raw in (b" {bad\n", b"[]", b'{"workspacePaths":42}'):
            args = (*self.args[:2], raw)
            case.replay(*args)
            before = case.snapshot()
            expected = case.invoke(*args, backend="python")
            self.assertEqual(before, case.snapshot())
            self.assertEqual(expected, case.invoke(*args))
            self.assertEqual(before, case.snapshot())

    def test_second_workspace_and_new_input_cannot_be_hidden_by_peer(self):
        case = self.case
        other = case.base / "second"
        row = self.claim(other, "sid", "c")
        (other / ".moru/run-registry.json").write_text(json.dumps(dict(schema_version=1, runs=[row])))
        for change in (dict(workspacePaths=[str(case.project), str(other)]),
                       dict(lastUserInput="next"), dict(hookEventName="Stop")):
            case.replay(*self.args[:2], dict(self.args[2], **change))
        case.transcript.write_text('{"type":"CHECKPOINT","content":"# Resuming from a compaction"}\n')
        case.replay(*self.args)
