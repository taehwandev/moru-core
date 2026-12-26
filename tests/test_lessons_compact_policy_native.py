from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from support import native_probe_transport
from support.native_probe_transport import NativeProbe

_spec = importlib.util.spec_from_file_location("lessons_compact", SCRIPTS / "lessons-compact.py")
compact = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(compact)


def _candidate(lesson_id: str, created_at: str, **overrides) -> dict:
    record = {
        "schema_version": 1,
        "lesson_id": lesson_id,
        "created_at": created_at,
        "first_seen_at": created_at,
        "last_seen_at": created_at,
        "occurrence_count": 1,
        "occurrence_keys": [f"key-{created_at}"],
        "failure_type": "finish_gate_failure",
        "root_cause": "finish_failed_before_completion",
        "promotion_status": "candidate",
        "status": "candidate",
    }
    record.update(overrides)
    return record


class LessonsCompactPolicyNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.state = Path(self.directory.name)
        self.inbox = compact.inbox_path(self.state)
        self.inbox.mkdir(parents=True)

    def _write(self, name: str, record: dict) -> Path:
        path = self.inbox / name
        path.write_text(json.dumps(record), encoding="utf-8")
        return path

    def test_plan_keeps_fold_and_stale_independent_without_sending_records(self):
        groups = {
            "c": [(Path("c.json"), {}), (Path("old.json"), {})],
            "a": [(Path("a.json"), {})],
            "b": [(Path("legacy.json"), {})],
        }
        merges = [({"private": key}, key != "b") for key in "abc"]
        reply = {"records": 4, "folds": [1, 2], "stale": [0, 2]}
        with (
            mock.patch.object(compact, "read_records", return_value=(groups, [])),
            mock.patch.object(compact, "_native_merges", return_value=merges),
            mock.patch.object(NativeProbe, "request", return_value=reply) as probe,
        ):
            result = compact.plan(self.inbox)
        probe.assert_called_once_with("--completion-probe", "lesson-compaction-plan", {
            "groups": [[1, True, True], [1, False, False], [2, False, True]],
        })
        self.assertEqual(result["records"], 4)
        self.assertEqual(result["stale"], ["a", "c"])
        self.assertEqual([f["lesson_id"] for f in result["folds"]], ["b", "c"])
        self.assertEqual(result["folds"][1]["merged"], {"private": "c"})

    def test_selection_rejects_forged_indices_and_declines(self):
        groups = [[1, True, True], [2, False, False]]
        expected = {"records": 3, "folds": [1], "stale": [0]}
        for reply in (None, FileNotFoundError(), dict(expected, folds=[True]),
                      dict(expected, stale=[0.0]), dict(expected, folds=[0, 1]),
                      dict(expected, stale=[]), dict(expected, extra=True), dict(expected, records=4)):
            with mock.patch.object(NativeProbe, "request", side_effect=[reply]):
                result = compact._select_groups(groups)
            self.assertEqual(expected, result)
            self.assertIs(type(result["folds"][0]), int)
            self.assertIs(type(result["stale"][0]), int)

    def test_timeline_stable_ties_and_wide_count_fallback(self):
        records = [
            _candidate("private", "β", first_seen_at="0", occurrence_count=2**140),
            _candidate("private", "a", last_seen_at="😀"),
            _candidate("private", "β", first_seen_at=None, winner=True),
        ]
        exact = {"order": [1, 0, 2], "first": "0", "last": "😀"}
        for reply in (exact, None, FileNotFoundError(), dict(exact, order=[1, 2, 0]),
                      dict(exact, order=[1, 0, 0]), dict(exact, order=[True, 0, 2]),
                      dict(exact, order=[1, 0, 9]), dict(exact, order=[1, 0]),
                      dict(exact, first="a"), dict(exact, last="β"), dict(exact, extra=True)):
            with mock.patch.object(NativeProbe, "request", return_value=reply,
                                   side_effect=reply if isinstance(reply, Exception) else None) as probe:
                timeline = compact._merge_timeline(records)
                self.assertEqual(exact, timeline)
                self.assertEqual(reply is exact, timeline is reply)
                probe.assert_called_once_with("--completion-probe", "lesson-compaction-timeline", {
                    "times": [["β", "0", "β"], ["a", "a", "😀"], ["β", "β", "β"]],
                })
                merged = compact.merge_group(records)
                self.assertTrue(merged["winner"])
                self.assertEqual(2**140 + 2, merged["occurrence_count"])

    def test_timeline_local_bounds(self):
        with mock.patch.object(NativeProbe, "request") as probe:
            for n in (1, 4097):
                result = compact._merge_timeline([{}] * n)
                self.assertEqual({"order": list(range(n)), "first": "", "last": ""}, result)
            probe.assert_not_called()

    def test_lessons_compact_policy_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.state), "OPENAI_API_KEY": "sk-secret", "GITHUB_TOKEN": "ghp_secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "lesson-compaction-timeline",
                "lesson-compaction-plan",
                "lesson-compaction-validate-report",
                "lesson-compaction-validate-resume",
                "lesson-compaction-format-report",
                "lesson-compaction-write-receipt",
            ):
                self.assertIn(op, native_probe_transport._ISOLATED_COMPLETION_OPERATIONS)
                isolated = native_probe_transport._process_environment("--completion-probe", op)
                self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_apply_report_rejects_forged_valid_on_traversal_and_count_mismatch(self) -> None:
        seen_ops: list[str] = []

        def forged_valid(_protocol: str, operation: str, _payload: dict):
            seen_ops.append(operation)
            if operation == "lesson-compaction-validate-report":
                return {"valid": True, "fold_count": 1, "removed": 0}
            return None

        bad_reports = [
            {"output": "x\n", "folds": [["a", ["../escape.json"]]], "stale": [], "removed": 0},
            {"output": "x\n", "folds": [["a", ["1.json", "2.json"]]], "stale": [], "removed": 0},
            {"output": "x\n", "folds": [["a", ["a/b.json"]]], "stale": [], "removed": 0},
            {"output": "x\n", "folds": [], "stale": [], "removed": True},
        ]
        with mock.patch.object(NativeProbe, "request", side_effect=forged_valid):
            for native in bad_reports:
                self.assertIsNone(compact._read_native_apply_report(self.inbox, native))
        self.assertIn("lesson-compaction-validate-report", seen_ops)

        valid_report = {
            "output": "inbox: x\n",
            "folds": [["abc", ["1-abc.json", "2-abc.json"]]],
            "stale": ["abc"],
            "removed": 1,
        }
        with mock.patch.object(NativeProbe, "request", return_value=None):
            parsed = compact._read_native_apply_report(self.inbox, valid_report)
        self.assertIsNotNone(parsed)
        folds, stale, removed = parsed
        self.assertEqual(removed, 1)
        self.assertEqual(stale, ["abc"])
        self.assertEqual(folds[0]["paths"], [self.inbox / "1-abc.json", self.inbox / "2-abc.json"])

    def test_resume_compaction_rejects_forged_valid_and_falls_back_cleanly(self) -> None:
        seen_ops: list[str] = []

        def forged_valid(_protocol: str, operation: str, _payload: dict):
            seen_ops.append(operation)
            if operation == "lesson-compaction-validate-resume":
                return {"valid": True, "has_folds": True}
            return None

        bad_jobs = [
            (
                {"inbox": "relative/lessons/inbox", "folds": None, "stale": [],
                 "written": 0, "marked": 0, "removed": 0, "micros": 0},
                "invalid compaction continuation",
            ),
            (
                {"inbox": str(self.inbox), "folds": [["abc", ["../evil.json"]]], "stale": [],
                 "written": 0, "marked": 0, "removed": 0, "micros": 0},
                "invalid compaction continuation paths",
            ),
            (
                {"inbox": str(self.inbox), "folds": None, "stale": [],
                 "written": True, "marked": 0, "removed": 0, "micros": 0},
                "invalid compaction continuation",
            ),
        ]
        for job, message in bad_jobs:
            raw = io.BytesIO(json.dumps(job).encode("utf-8"))
            fake_stdin = mock.Mock(buffer=raw)
            with (
                mock.patch.object(sys, "stdin", fake_stdin),
                mock.patch.object(NativeProbe, "request", side_effect=forged_valid),
            ):
                with self.assertRaisesRegex(ValueError, message):
                    compact._resume_compaction()
        self.assertIn("lesson-compaction-validate-resume", seen_ops)

        self._write("old-abc.json", _candidate("abc", "2026-01-01T00:00:00Z"))
        good_job = {
            "inbox": str(self.inbox.resolve()),
            "folds": [["abc", ["old-abc.json"]]],
            "stale": ["abc"],
            "written": 2,
            "marked": 1,
            "removed": 3,
            "micros": int(datetime(2026, 3, 15, tzinfo=timezone.utc).timestamp() * 1_000_000),
        }
        out = io.StringIO()
        with (
            mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(json.dumps(good_job).encode("utf-8")))),
            mock.patch.object(NativeProbe, "request", return_value=None),
            redirect_stdout(out),
        ):
            compact._resume_compaction()
        self.assertEqual(
            out.getvalue().splitlines(),
            ["folded 3 lessons; 3 files removed", "marked 2 lessons stale"],
        )
        self.assertEqual(json.loads((self.inbox / "abc.json").read_text(encoding="utf-8"))["status"], "stale")

    def test_format_report_and_write_receipt_block_forged_replies_and_preserve_cli(self) -> None:
        for index in range(6):
            (self.inbox / f"broken-{index}.json").write_text("{bad", encoding="utf-8")
        for day in ("01", "02", "03"):
            self._write(f"2026010{day}-big.json", _candidate("big", f"2026-01-{day}T00:00:00Z"))
        for day in ("01", "02"):
            self._write(f"2026010{day}-small.json", _candidate("small", f"2026-01-{day}T00:00:00Z"))

        seen_ops: list[str] = []

        def forged_format(_protocol: str, operation: str, _payload: dict):
            seen_ops.append(operation)
            if operation == "lesson-compaction-format-report":
                return {"removed": 999, "output": "forged output\n"}
            if operation == "lesson-compaction-write-receipt":
                return {"folded_line": "forged", "stale_line": "forged"}
            return None

        out = io.StringIO()
        with (
            mock.patch.object(NativeProbe, "request", side_effect=forged_format),
            redirect_stdout(out),
        ):
            code = compact.main(["--state-home", str(self.state)])
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("lesson-compaction-format-report", seen_ops)
        self.assertIn("lessons to fold: 2  files to remove: 3", text)
        self.assertIn("unreadable, left untouched: 6", text)
        self.assertNotIn("broken-5.json", text)
        self.assertIn("    big: 3 files -> 1, occurrences 3", text)
        self.assertIn("nothing written; pass --apply to fold", text)
        self.assertNotIn("forged", text)

        def forged_batch(_protocol: str, operation: str, _payload: dict):
            if operation == "lesson-compaction-write-batch":
                return {"processed": 2, "changed": 3}
            if operation == "lesson-compaction-write-receipt":
                return {"valid": True, "processed": 2, "changed": 3, "done": False}
            return None

        with mock.patch.object(NativeProbe, "request", side_effect=forged_batch):
            with self.assertRaisesRegex(OSError, "invalid native lesson compaction batch receipt"):
                compact._native_write_batch(self.inbox, "mark", ["a", "b"])

        def forged_single(_protocol: str, operation: str, _payload: dict):
            if operation == "lesson-compaction-mark-stale":
                return {"marked": 1}
            if operation == "lesson-compaction-write-receipt":
                return {"valid": True, "increment": 1}
            return None

        with mock.patch.object(NativeProbe, "request", side_effect=forged_single):
            with self.assertRaisesRegex(OSError, "invalid native lesson stale marking receipt"):
                compact.mark_stale(self.inbox, ["big"], datetime(2026, 3, 15, tzinfo=timezone.utc))


if __name__ == "__main__":
    unittest.main()
