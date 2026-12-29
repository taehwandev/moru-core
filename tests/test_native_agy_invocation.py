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

    def delivered(self):
        own = self.claim(self.case.project, "sid", "b")
        self.register(own, self.peer)
        self.assertIn(b"synthetic required guidance", self.case.invoke(*self.args, backend="python")[1])
        return self.state / "runs" / own["run_id"]

    def test_settled_offset_and_single_fact_replays(self):
        case = self.case
        folder = self.delivered()
        words = folder / "compaction-user-words.json"
        original = words.read_bytes()
        case.transcript.write_text(case.transcript.read_text() + '{"type":"GENERIC","content":"한글"}\n')
        harness = dict(MORU_CLI_LAUNCHED="1", MORU_HARNESS_MODE="injected", MORU_AGY_HARNESS_PROMPT="규칙")
        case.replay(*self.args, **harness)
        (case.agy / "sid.runtime_harness.digest").write_text(hashlib.sha256("규칙".encode()).hexdigest())
        expected = case.invoke(*self.args, backend="python", **harness)
        after = case.snapshot()
        self.assertNotEqual(original, words.read_bytes())
        words.write_bytes(original)
        self.assertEqual(expected, case.invoke(*self.args, PATH=str(case.trap), **harness))
        self.assertEqual(after, case.snapshot())
        for lock in (self.state / ".state.lock.lock", self.state / ".run-registry.json.lock",
                     folder / "required-docs-delivered.json.lock"):
            with lock.open() as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                case.replay(*self.args)
        self.register(self.claim(case.project, "sid", "c"), *json.loads(self.registry.read_text())["runs"])
        case.replay(*self.args)
        self.register(*json.loads(self.registry.read_text())["runs"][1:])
        case.transcript.write_text(case.transcript.read_text() + '{"type":"USER_INPUT","content":"새 입력"}\n')
        case.replay(*self.args)

    def test_seeded_repeated_steps(self):
        import random

        rng = random.Random(7245)
        case = self.case
        words = self.delivered() / "compaction-user-words.json"
        for step in range(120):
            with self.subTest(step=step):
                rows = json.loads(self.registry.read_text())["runs"]
                rng.shuffle(rows)
                self.register(*rows)
                with case.transcript.open("a") as file:
                    for _ in range(rng.randrange(4)):
                        file.write(json.dumps({"type": rng.choice(["GENERIC", "PLANNER_RESPONSE"]),
                                               "content": "검증" * rng.randrange(128)}, ensure_ascii=False) + "\n")
                before = words.read_bytes()
                expected = case.invoke(*self.args, backend="python", ANTIGRAVITY_CONVERSATION_ID="peer")
                after = case.snapshot()
                words.write_bytes(before)
                actual = case.invoke(*self.args, PATH=str(case.trap), ANTIGRAVITY_CONVERSATION_ID="peer")
                self.assertEqual((expected, after), (actual, case.snapshot()))

    def test_two_conversations_under_one_parent(self):
        import shutil
        import subprocess

        case = self.case
        folder = self.delivered()
        parent = shutil.copyfile(case.entry.with_name("moru-hook-native"), case.base / "agy")
        parent.chmod(0o755)
        for sid in ("sid", "other"):
            transcript = case.base / sid / "steps.jsonl"
            transcript.parent.mkdir()
            transcript.write_bytes(case.transcript.read_bytes())
            (case.base / (sid + ".request")).write_bytes(callbacks.encode(dict(
                self.args[2], conversationId=sid, transcriptPath=str(transcript))))
        shutil.copyfile(case.agy / "sid.input.digest", case.agy / "other.input.digest")
        driver = case.base / "python3"
        driver.write_text("""#!/bin/sh
            PATH="$ORIGINAL_PATH"
            for sid in sid other; do
                MORU_LAUNCHER_BACKEND=python "$@" < "$BASE/$sid.request" || exit 10
            done
            for sid in sid other sid; do
                PATH="$TRAP" "$@" < "$BASE/$sid.request" || exit 11
            done
            for mark in "$RECORDS"/*/other; do
                /usr/bin/touch -t 200001010000 "$mark"
            done
            PATH="$TRAP" "$@" < "$BASE/sid.request"
            [ "$?" = 91 ] && [ -f "$mark" ] || exit 12
        """)
        driver.chmod(0o755)
        records = case.agy / "process"
        before = (folder / "compaction-user-words.json").read_bytes()
        done = subprocess.run([parent, case.entry, *self.args[:2]], input=b"{broken",
                              cwd=case.project, capture_output=True, timeout=20,
                              env=dict(case.env, PATH=str(case.base), ORIGINAL_PATH=case.env["PATH"],
                                       BASE=str(case.base), TRAP=str(case.trap), RECORDS=str(records)))
        expected = b"{}\n" * 5 + (case.base / "sid.request").read_bytes()
        self.assertEqual((0, expected, b""), callbacks.result(done))
        process, = records.iterdir()
        self.assertEqual({"sid", "other"}, {p.name for p in process.iterdir()})
        self.assertEqual(before, (folder / "compaction-user-words.json").read_bytes())
