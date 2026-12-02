"""Python reference reports over disposable state and read-only CLI arguments."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class LocalReportReferenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve()
        self.home = self.project / "home"
        self.home.mkdir()
        self.runs = self.project / ".moru/runs"

    def report(self, script, *args, **env_overrides):
        def snapshot():
            return {
                path.relative_to(self.project): path.read_bytes() if path.is_file() else None
                for path in self.project.rglob("*")
            }

        before = snapshot()
        env = {
            "HOME": str(self.home),
            "PATH": os.defpath,
            "MORU_LAUNCHER_BACKEND": "python",
            "MORU_STATE_HOME": str(self.home / ".moru"),
            "PYTHONUTF8": "1",
            **env_overrides,
        }
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "scripts" / script), *args],
            cwd=self.project,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(snapshot(), before)
        return result.stdout

    def test_lesson_preview_preserves_relative_display_path(self):
        inbox = self.project / "state/lessons/inbox"
        inbox.mkdir(parents=True)
        (inbox / "legacy.json").write_text('{"lesson_id":"lesson"}', encoding="utf-8")
        report = self.report("lessons-compact.py", "--state-home", "./state//.")
        self.assertTrue(report.startswith("inbox: state/lessons/inbox\nrecords: 1  lessons: 1\n"))
        self.assertIn("    lesson: 1 files -> 1, occurrences 1\n", report)

    def test_lesson_preview_expands_home_in_the_environment_override(self):
        inbox = self.home / "alternate/lessons/inbox"
        inbox.mkdir(parents=True)
        report = self.report("lessons-compact.py", MORU_STATE_HOME="  ~/alternate  ")
        self.assertTrue(report.startswith(f"inbox: {inbox}\nrecords: 0  lessons: 0\n"))

    def test_lesson_preview_with_file_as_state_parent_reports_no_inbox(self):
        state = self.project / "state-file"
        state.write_bytes(b"untouched")
        report = self.report("lessons-compact.py", "--state-home", str(state))
        self.assertEqual(report, f"no candidate inbox at {state}/lessons/inbox\n")

    def test_lesson_preview_lists_json_named_directories_as_unreadable(self):
        inbox = self.project / "state/lessons/inbox"
        inbox.mkdir(parents=True)
        (inbox / "folder.json").mkdir()
        (inbox / "lesson.json").write_text('{"lesson_id":"lesson"}', encoding="utf-8")
        report = self.report("lessons-compact.py", "--state-home", "state")
        self.assertIn("records: 1  lessons: 1\n", report)
        self.assertIn("unreadable, left untouched: 1\n    folder.json\n", report)

    def finished_run(self, number):
        directory = self.runs / f"{number:032x}"
        directory.mkdir(parents=True)
        packet = b'{"phase":"done"}'
        (directory / "continuation.json").write_bytes(packet)
        return len(packet)

    def assert_unreadable_registry_keeps_finished_evidence(self, raw):
        self.finished_run(1)
        (self.runs.parent / "run-registry.json").write_bytes(raw)
        report = self.report("runs-prune.py", "--keep=0")
        self.assertIn("finished: 0  unfinished: 1  abandoned: 0  orphaned: 0\n", report)
        self.assertIn(f"    {1:032x}  phase=done\n", report)
        self.assertTrue(report.endswith("nothing to remove\n"))

    def test_prune_report_keeps_evidence_when_registry_json_is_malformed(self):
        self.assert_unreadable_registry_keeps_finished_evidence(b"{")

    def test_prune_report_keeps_evidence_when_registry_is_not_utf8(self):
        self.assert_unreadable_registry_keeps_finished_evidence(b"\xff")

    def test_prune_report_counts_more_than_256_removable_runs(self):
        expected = sum(self.finished_run(number) for number in range(257))
        report = self.report("runs-prune.py", "--keep=0")
        self.assertIn("keeping the newest 0 finished; removable: 257\n", report)
        self.assertIn(f"bytes to free: {expected}\n", report)

    def test_prune_report_sizes_more_than_256_human_named_roots(self):
        for number in range(257):
            directory = self.runs / f"notes-{number}"
            directory.mkdir(parents=True)
            (directory / "note").write_bytes(b"x")
        report = self.report("runs-prune.py")
        self.assertIn("not named like a run id, never removed: 257 (257 bytes)\n", report)
        self.assertTrue(report.endswith("nothing to remove\n"))
