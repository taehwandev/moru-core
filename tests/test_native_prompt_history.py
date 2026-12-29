"""Session-scoped history through generated stable launchers."""
import fcntl
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from test_native_prompt_submit import ARGS, SESSION, PromptFixture


def history(project, count, *, runtime="claude", session="another", size=0):
    local = project / ".moru"
    for name in (".state.lock.lock", ".run-registry.json.lock"):
        (local / name).touch()
    rows = []
    for i in range(count):
        key = f"{i:032x}"
        p = local / "runs" / key / "preflight.json"
        p.parent.mkdir(exist_ok=True, parents=True)
        p.write_text(json.dumps(dict(project=str(project), route={"lifecycle_version": 2},
                                     runtime_session=dict(runtime=runtime, session_id=session),
                                     synthetic="s" * size)))
        rows.append(dict(run_id=key, state="completed", evidence_name=p.name,
                         evidence_key=hashlib.sha256(str(p.relative_to(project)).encode()).hexdigest(),
                         resume_generation=0))
    (local / "run-registry.json").write_text(json.dumps(dict(schema_version=1, runs=rows)))
    return rows


class PromptHistory(PromptFixture):
    def save(self, rows):
        (self.local / "run-registry.json").write_text(json.dumps(dict(schema_version=1, runs=rows)))

    def test_shared_reader_preserves_prompt_byte_limits(self):
        self.warm("claude")
        rows = history(self.project, 1)
        evidence = self.local / "runs" / rows[0]["run_id"] / "preflight.json"
        exact = evidence.read_bytes().ljust(1024 * 1024)
        evidence.write_bytes(exact)
        self.compare("claude", self.raw(), native=True)
        evidence.write_bytes(exact + b" ")
        self.compare("claude", self.raw(), native=False)
        history(self.project, 17, size=990000)
        self.compare("claude", self.raw(), native=False)

    def test_shared_reader_rejects_link_even_when_claim_would_be_skipped(self):
        self.warm("claude")
        row = history(self.project, 1)[0]
        folder = self.local / "runs" / row["run_id"]
        saved = folder.rename(folder.with_name("original"))
        folder.symlink_to(saved)
        for state in ("completed", "cancelled"):
            with self.subTest(state=state):
                self.save([dict(row, state=state)])
                self.compare("claude", self.raw(), native=False)

    def test_foreign_history_and_self_index_need_no_python(self):
        index = self.state / "claude-session-projects" / SESSION
        index.parent.mkdir()
        index.write_text(str(self.project) + "\n")
        rows = history(self.project, 300, size=8192)
        for row, status in zip(rows, ("cancelled", "failed", "running", "paused", "interrupted",
                                      "blocked", "reconcile_required", "resuming")):
            row["state"] = status
        self.save(rows)
        for runtime in ARGS:
            self.warm(runtime)
            self.compare(runtime, self.raw("새 예제를 추가해줘"), native=True)

    def test_indexed_history_controls_followup_only(self):
        peer = self.case / "peer"
        (peer / ".moru").mkdir(parents=True)
        index = self.state / "claude-session-projects" / SESSION
        index.parent.mkdir()
        for runtime in ARGS:
            self.warm(runtime)
        index.write_text(f"{peer}\n{self.project}\n{peer}\n")
        history(peer, 1)
        self.compare("claude", self.raw(), native=True)
        history(peer, 1, session=SESSION)
        self.assertIn(b"--continue-from", self.compare("claude", self.raw(), native=False)[1])
        self.compare("codex", self.raw(), native=True)
        self.assertIn(b"answer_first", self.compare("claude", self.raw("Why?"), native=True, stdout=None)[1])
        index.write_text("".join(f"{self.case}/old-{i:04}\n" for i in range(264)))
        self.compare("codex", self.raw(), native=True)
        self.compare("claude", self.raw(), native=False)

    def test_followup_and_resumable_claims(self):
        for runtime in ARGS:
            self.warm(runtime)
            rows = history(self.project, 1, runtime=runtime, session=SESSION)
            actual = self.compare(runtime, self.raw(), native=runtime == "codex")
            if runtime == "claude":
                self.assertIn(b"--continue-from", actual[1])
            for state in ("active", "running", "paused", "resuming", "interrupted", "blocked",
                          "failed", "reconcile_required", "claiming", "unknown", "cancelled"):
                with self.subTest(runtime=runtime, state=state):
                    self.save([dict(rows[0], state=state)])
                    self.compare(runtime, self.raw(), native=state in {"cancelled", "running", "interrupted", "blocked"})

    def test_failed_claim_with_missing_binding_requires_absent_packet(self):
        self.warm("claude")
        row = history(self.project, 1)[0]
        self.save([dict(row, state="failed", resume_generation=1)])
        self.compare("claude", self.raw(), native=True)
        folder = self.local / "runs" / row["run_id"]
        (folder / row["evidence_name"]).unlink()
        self.compare("claude", self.raw(), native=True)
        (folder / "continuation.json").write_text("{}")
        self.compare("claude", self.raw(), native=False)

    def test_legacy_latest_binding_and_oversized_or_uncertain_history(self):
        self.warm("claude")
        row = history(self.project, 1, session=SESSION)[0]
        ev = self.local / "runs" / row["run_id"] / row["evidence_name"]
        legacy = self.local / "preflight.json"
        ev.rename(legacy)
        row["evidence_key"] = hashlib.sha256(b".moru/preflight.json").hexdigest()
        self.save([row])
        self.assertIn(b"--continue-from", self.compare("claude", self.raw(), native=False)[1])
        self.save([row, dict(row, state="cancelled", run_id="f" * 32)])
        self.compare("claude", self.raw(), native=True)
        for bad in ([row] * 513, [dict(row, evidence_key="unknown")], [dict(row, extra="a" * 1048576)]):
            self.save(bad)
            self.compare("claude", self.raw(), native=False)
        self.save([dict(row, state="running")])
        legacy.write_text('{"runtime_session":{"session_id":"other","runtime":"claude","resume_generation":2}}')
        self.compare("claude", self.raw(), native=False)
        legacy.write_text("{")
        self.compare("claude", self.raw(), native=False)

    def test_missing_and_contended_locks_replay_without_writes(self):
        for runtime in ARGS:
            history(self.project, 1)
            self.warm(runtime)
            for name in (".state.lock.lock", ".run-registry.json.lock"):
                lock = self.local / name
                with lock.open("rb") as f:
                    fcntl.flock(f, fcntl.LOCK_EX)
                    before = self.snapshot()
                    raw = self.raw("different")
                    self.assertEqual((91, b"", b""), self.call(runtime, raw, trap=True))
                    self.assertEqual(before, self.snapshot())
                    for key, expected in (("calls", b"x"), ("raw", raw)):
                        marker = self.case / key
                        self.assertEqual(expected, marker.read_bytes())
                        marker.unlink()
                lock.unlink()
                self.compare(runtime, self.raw(), native=False)
                lock.touch()
