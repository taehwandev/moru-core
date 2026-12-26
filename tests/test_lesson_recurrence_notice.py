"""A recurring lesson signature must be named, not just counted.

`candidates=37` was reported alongside a clean finish while one signature had
already recurred 89 times without repair. The count alone reads as bookkeeping,
so the summary now names the worst offender once it crosses the notice
threshold. These tests pin that behavior and its privacy boundary.
"""

from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_global_lessons
from agent_global_lessons import RECURRENCE_NOTICE_THRESHOLD, _inbox_summary


def _top_recurring_candidate(path):
    """The notice half of the single inbox pass, for the tests written on it."""

    return _inbox_summary(path)["top_recurrence"]


ALLOWED_KEYS = {"lesson_id", "failure_type", "occurrence_count", "promotion_status"}


class LessonSummaryRecords(unittest.TestCase):
    def test_no_lesson_or_learning_tree_needs_no_records_probe(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(agent_global_lessons, "state_home", return_value=Path(directory)), \
                patch.object(agent_global_lessons.NativeProbe, "available", return_value=True), \
                patch.object(agent_global_lessons.NativeProbe, "request", side_effect=AssertionError):
            result = agent_global_lessons.lesson_summary()
        self.assertEqual(([], []), (result["accepted"], result["promoted"]))

    def test_native_summary_reads_accepted_and_promoted_in_one_request(self):
        fields = agent_global_lessons.LESSON_SUMMARY_FIELDS
        accepted = dict.fromkeys(fields, "")
        accepted["lesson_id"] = "accepted_1"
        native = {"accepted": [accepted], "promoted": []}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "lessons").mkdir()
            with patch.object(agent_global_lessons, "state_home", return_value=root), patch.object(
                agent_global_lessons, "skill_learning_summary", return_value={},
            ), patch.object(agent_global_lessons.NativeProbe, "available", return_value=True), patch.object(
                agent_global_lessons.NativeProbe, "request", return_value={"value": native},
            ) as request:
                result = agent_global_lessons.lesson_summary(limit=1)
            request.assert_called_once_with(
                "--registry-read-probe", "lesson-summary-records", {"root": directory, "limit": 1},
            )
            self.assertEqual(result["accepted"], [accepted])
            self.assertEqual(result["promoted"], [])

    def test_one_probe_for_records_and_recurring_inbox(self):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        day = now.date().isoformat()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inbox = root / "lessons" / "inbox"
            inbox.mkdir(parents=True)
            row = _candidate("a" * 16, 8, recent_occurrences={day: 4}, last_seen_at=now.isoformat(),
                             request="private request")
            (inbox / "candidate.json").write_text(json.dumps(row), encoding="utf-8")
            accepted = dict.fromkeys(agent_global_lessons.LESSON_SUMMARY_FIELDS, "")
            accepted["lesson_id"] = "accepted_1"
            result = {"value": {
                "inbox": {"candidate_count": 1, "top": 0, "recent_ranked": [[0, 4]]},
                "records": {"accepted": [accepted], "promoted": []},
            }}
            with patch.object(agent_global_lessons, "state_home", return_value=root), patch.object(
                agent_global_lessons, "skill_learning_summary", return_value={},
            ), patch.object(agent_global_lessons.NativeProbe, "available", return_value=True), patch.object(
                agent_global_lessons.NativeProbe, "request", return_value=result,
            ) as probe, patch.object(
                agent_global_lessons, "_read_lessons", side_effect=AssertionError("record re-read"),
            ), patch.object(
                agent_global_lessons, "recurring_candidates", side_effect=AssertionError("Python tally"),
            ), patch.object(agent_global_lessons, "datetime") as clock:
                clock.now.return_value = now
                actual = agent_global_lessons.lesson_summary(limit=1)
            probe.assert_called_once()
            protocol, operation, payload = probe.call_args.args
            self.assertEqual(("--registry-read-probe", "lesson-summary-group"), (protocol, operation))
            self.assertEqual({"root": directory, "limit": 1}, payload["records"])
            self.assertEqual([(0, False, 8, 0)], payload["inbox"]["source_rows"])
            self.assertEqual([(0, {day: 4})], payload["inbox"]["recent_rows"])
            self.assertNotIn("private request", json.dumps(payload))
            self.assertNotIn(row["lesson_id"], json.dumps(payload))
            self.assertEqual([accepted], actual["accepted"])
            self.assertEqual([], actual["promoted"])
            self.assertEqual(8, actual["top_recurrence"]["occurrence_count"])
            self.assertEqual(4, actual["recurring"][0]["occurrence_count"])

    def test_decline_or_invalid_group_uses_one_inbox_pass_and_python_record_reader(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inbox = root / "lessons" / "inbox"
            inbox.mkdir(parents=True)
            (inbox / "a.json").write_text(json.dumps(_candidate("legacy", 5)), encoding="utf-8")
            promoted = root / "lessons" / "promoted"
            promoted.mkdir()
            (promoted / "a.json").write_text('{"lesson_id":"saved"}', encoding="utf-8")
            with patch.object(agent_global_lessons, "state_home", return_value=root), patch.object(
                agent_global_lessons, "skill_learning_summary", return_value={},
            ), patch.object(agent_global_lessons.NativeProbe, "available", return_value=True):
                for reply in (None, {"value": {"inbox": {"candidate_count": 1, "top": True},
                                                "records": {"accepted": [], "promoted": [{}]}}}):
                    with self.subTest(reply=reply), patch.object(
                        agent_global_lessons.NativeProbe, "request", return_value=reply,
                    ) as probe, patch.object(Path, "read_text", autospec=True, side_effect=Path.read_text) as read:
                        actual = agent_global_lessons.lesson_summary(limit=2)
                    self.assertEqual("saved", actual["promoted"][0]["lesson_id"])
                    self.assertEqual("legacy", actual["top_recurrence"]["lesson_id"])
                    probe.assert_called_once_with("--registry-read-probe", "lesson-summary-group", {
                        "records": {"root": directory, "limit": 2}, "inbox": {"rows": [(0, False, 5)]},
                    })
                    self.assertEqual([inbox / "a.json", promoted / "a.json"],
                                     [call.args[0] for call in read.call_args_list])

    def test_legacy_reply_keeps_limit_before_decoding(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            accepted = root / "lessons" / "accepted"
            accepted.mkdir(parents=True)
            (accepted / "z.json").write_text("{invalid", encoding="utf-8")
            (accepted / "a.json").write_text('{"lesson_id":"older"}', encoding="utf-8")
            with patch.object(agent_global_lessons, "state_home", return_value=root), patch.object(
                agent_global_lessons, "skill_learning_summary", return_value={},
            ), patch.object(agent_global_lessons.NativeProbe, "available", return_value=True), patch.object(
                agent_global_lessons.NativeProbe, "request", return_value={"value": {"accepted": []}},
            ):
                self.assertEqual(agent_global_lessons.lesson_summary(limit=1)["accepted"], [])
                self.assertEqual(agent_global_lessons.lesson_summary(limit=2)["accepted"][0]["lesson_id"], "older")

    def test_oversized_counts_do_not_disable_the_bounded_records_probe(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inbox = root / "lessons" / "inbox"
            inbox.mkdir(parents=True)
            (inbox / "a.json").write_text(json.dumps(_candidate("legacy", 1 << 80)), encoding="utf-8")
            with patch.object(agent_global_lessons, "state_home", return_value=root), patch.object(
                agent_global_lessons, "skill_learning_summary", return_value={},
            ), patch.object(agent_global_lessons.NativeProbe, "available", return_value=True), patch.object(
                agent_global_lessons.NativeProbe, "request", return_value={"value": {"accepted": [], "promoted": []}},
            ) as probe:
                actual = agent_global_lessons.lesson_summary(limit=2)
            probe.assert_called_once_with(
                "--registry-read-probe", "lesson-summary-records", {"root": directory, "limit": 2},
            )
            self.assertEqual(1 << 80, actual["top_recurrence"]["occurrence_count"])


def _candidate(lesson_id, count, failure_type="finish_gate_failure", **extra):
    record = {
        "lesson_id": lesson_id,
        "occurrence_count": count,
        "failure_type": failure_type,
        "promotion_status": "repair_required",
        "status": "candidate",
    }
    record.update(extra)
    return record


class TopRecurringCandidate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.inbox = Path(self.tmp.name) / "lessons" / "inbox"
        self.inbox.mkdir(parents=True)

    def _write(self, *records):
        for record in records:
            path = self.inbox / f"{record['lesson_id']}.json"
            path.write_text(json.dumps(record), encoding="utf-8")

    def test_missing_inbox_is_silent(self):
        self.assertEqual(_top_recurring_candidate(self.inbox.parent / "absent"), {})

    def test_empty_inbox_is_silent(self):
        self.assertEqual(_top_recurring_candidate(self.inbox), {})

    def test_below_threshold_stays_silent(self):
        self._write(_candidate("aaaa", RECURRENCE_NOTICE_THRESHOLD - 1))
        self.assertEqual(_top_recurring_candidate(self.inbox), {})

    def test_at_threshold_is_named(self):
        self._write(_candidate("aaaa", RECURRENCE_NOTICE_THRESHOLD))
        top = _top_recurring_candidate(self.inbox)
        self.assertEqual(top.get("lesson_id"), "aaaa")
        self.assertEqual(top.get("occurrence_count"), RECURRENCE_NOTICE_THRESHOLD)

    def test_reports_the_highest_count(self):
        self._write(
            _candidate("low", 4),
            _candidate("high", 89, failure_type="missed_required_gate"),
            _candidate("mid", 22),
        )
        top = _top_recurring_candidate(self.inbox)
        self.assertEqual(top.get("lesson_id"), "high")
        self.assertEqual(top.get("occurrence_count"), 89)
        self.assertEqual(top.get("failure_type"), "missed_required_gate")

    def test_unreadable_and_malformed_records_are_skipped(self):
        (self.inbox / "broken.json").write_text("{not json", encoding="utf-8")
        (self.inbox / "list.json").write_text("[1, 2]", encoding="utf-8")
        (self.inbox / "nocount.json").write_text(
            json.dumps({"lesson_id": "nocount"}), encoding="utf-8"
        )
        self._write(_candidate("good", 7))
        self.assertEqual(_top_recurring_candidate(self.inbox).get("lesson_id"), "good")

    def test_non_integer_and_boolean_counts_are_ignored(self):
        (self.inbox / "str.json").write_text(
            json.dumps({"lesson_id": "str", "occurrence_count": "99"}), encoding="utf-8"
        )
        (self.inbox / "bool.json").write_text(
            json.dumps({"lesson_id": "bool", "occurrence_count": True}), encoding="utf-8"
        )
        self.assertEqual(_top_recurring_candidate(self.inbox), {})

    def test_only_safe_fields_are_exposed(self):
        self._write(
            _candidate(
                "aaaa",
                9,
                request="secret request text",
                path="/Users/someone/private/repo",
            )
        )
        top = _top_recurring_candidate(self.inbox)
        self.assertEqual(set(top), ALLOWED_KEYS)


class LessonSummaryIncludesRecurrence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / "lessons" / "inbox").mkdir(parents=True)
        record = _candidate("aaaa", 42)
        (root / "lessons" / "inbox" / "aaaa.json").write_text(
            json.dumps(record), encoding="utf-8"
        )
        original = agent_global_lessons.state_home
        agent_global_lessons.state_home = lambda: root
        self.addCleanup(lambda: setattr(agent_global_lessons, "state_home", original))

    def test_summary_carries_top_recurrence(self):
        summary = agent_global_lessons.lesson_summary(limit=1)
        self.assertEqual(summary["top_recurrence"]["occurrence_count"], 42)
        self.assertEqual(summary["candidate_count"], 1)



class InboxSummaryIsOnePassTests(unittest.TestCase):
    """Counting the candidates and finding the worst one read the inbox twice.

    On the reference machine that is 904 files and 3.5 MB, walked twice on
    every preflight -- 37 ms warm, and it grows with the store rather than with
    the work. One pass answers both, and must answer them identically.
    """

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.inbox = Path(self.directory.name) / "inbox"
        self.inbox.mkdir()

    def _write(self, name: str, payload: dict) -> None:
        (self.inbox / f"{name}.json").write_text(json.dumps(payload), encoding="utf-8")

    def test_both_answers_come_from_one_walk(self) -> None:
        opened: list[str] = []
        for index in range(4):
            self._write(f"lesson{index}", {
                "lesson_id": f"id{index}",
                "occurrence_count": index + RECURRENCE_NOTICE_THRESHOLD,
                "failure_type": "missed_required_gate",
                "promotion_status": "repair_required",
            })
        real = Path.read_text

        def counting(self, *args, **keywords):
            opened.append(self.name)
            return real(self, *args, **keywords)

        with patch.object(Path, "read_text", counting):
            summary = _inbox_summary(self.inbox)

        self.assertEqual(4, summary["candidate_count"])
        self.assertEqual("id3", summary["top_recurrence"]["lesson_id"])
        self.assertEqual(4, len(opened), opened)

    def test_native_batch_matches_fallback_without_lesson_content(self) -> None:
        self._write("a", _candidate("legacy identity", 8, request="private"))
        self._write("b", _candidate("legacy identity", 70, last_seen_at="2000-01-01T00:00:00Z"))
        self._write("c", _candidate("other", 8))
        self._write("d", _candidate("", True))
        with patch.object(agent_global_lessons.NativeProbe, "request", return_value=None):
            expected = _inbox_summary(self.inbox)
        response = {"value": {"candidate_count": 2, "top": 0, "recent_ranked": []}}
        with patch.object(agent_global_lessons.NativeProbe, "request", return_value=response) as probe, patch.object(
            agent_global_lessons, "datetime",
        ) as clock:
            clock.now.return_value = datetime(2000, 1, 16, tzinfo=timezone.utc)
            self.assertEqual(expected, _inbox_summary(self.inbox))
        probe.assert_called_once_with(
            "--registry-read-probe", "lesson-inbox-summary",
            {"source_rows": [(0, False, 8, None), (0, False, 70, -15 * 86_400_000_000),
                             (1, False, 8, None), (None, False, None, None)],
             "min_seen_offset": -14 * 86_400_000_000, "recent_rows": [],
             "recent_window": ["2000-01-10", "2000-01-16"], "recent_threshold": 3, "recurrence_limit": 3},
        )
        response["value"]["top"] = 1
        with patch.object(agent_global_lessons.NativeProbe, "request", return_value=response):
            self.assertEqual(expected, _inbox_summary(self.inbox))

    def test_out_of_range_count_uses_python_precision(self) -> None:
        self._write("a", _candidate("large", 1 << 80))
        with patch.object(agent_global_lessons.NativeProbe, "request") as probe:
            self.assertEqual(1 << 80, _top_recurring_candidate(self.inbox)["occurrence_count"])
        probe.assert_not_called()

    def test_recurring_rank_joins_the_existing_probe_with_no_record_content(self) -> None:
        now = datetime.now(timezone.utc).replace(microsecond=0)
        day = now.date().isoformat()
        facts = [("a", 5, 10), ("b", 5, 20), ("c", 6, 30), ("d", 5, 10)]
        for key, count, seconds_ago in facts:
            self._write(key, _candidate(
                key * 16, 20, request="private request", source="private_source",
                last_seen_at=(now - timedelta(seconds=seconds_ago)).isoformat(),
                recent_occurrences={day: count},
            ))

        with patch.object(agent_global_lessons.NativeProbe, "request", return_value=None):
            expected = _inbox_summary(self.inbox)
        self.assertEqual(["c" * 16, "a" * 16, "d" * 16],
                         [row["lesson_id"] for row in expected["recurring"]])
        response = {"value": {"candidate_count": 4, "top": 0, "recent_ranked": [[2, 6], [0, 5], [3, 5]]}}
        with patch.object(agent_global_lessons.NativeProbe, "request", return_value=response) as probe, patch.object(
            agent_global_lessons, "recurring_candidates", side_effect=AssertionError("Python tally called"),
        ), patch.object(agent_global_lessons, "datetime") as clock:
            clock.now.return_value = now
            self.assertEqual(expected, _inbox_summary(self.inbox))
        probe.assert_called_once()
        protocol, operation, payload = probe.call_args.args
        self.assertEqual(("--registry-read-probe", "lesson-inbox-summary"), (protocol, operation))
        self.assertEqual({
            "source_rows": [(index, False, 20, -age * 1_000_000)
                            for index, (_, _, age) in enumerate(facts)],
            "min_seen_offset": -14 * 86_400_000_000,
            "recent_rows": [(index, {day: count}) for index, (_, count, _) in enumerate(facts)],
            "recent_window": [(now - timedelta(days=6)).date().isoformat(), day],
            "recent_threshold": 3,
            "recurrence_limit": 3,
        }, payload)
        for old_or_invalid in (None, [[2, 6], [2, 6]], [[2, 6], [4, 5]], [[2, 1]]):
            value = {"candidate_count": 4, "top": 0}
            if old_or_invalid is not None:
                value["recent_ranked"] = old_or_invalid
            with patch.object(agent_global_lessons.NativeProbe, "request", return_value={"value": value}):
                self.assertEqual(expected, _inbox_summary(self.inbox))

    def test_repeated_lesson_ids_count_once(self) -> None:
        self._write("a", {"lesson_id": "same", "occurrence_count": 1})
        self._write("b", {"lesson_id": "same", "occurrence_count": 1})

        self.assertEqual(1, _inbox_summary(self.inbox)["candidate_count"])

    def test_an_absent_inbox_is_empty_not_an_error(self) -> None:
        summary = _inbox_summary(self.inbox.parent / "absent")

        self.assertEqual(0, summary["candidate_count"])
        self.assertEqual({}, summary["top_recurrence"])

    def test_an_unreadable_record_is_skipped_by_both_answers(self) -> None:
        self._write("good", {"lesson_id": "good", "occurrence_count": RECURRENCE_NOTICE_THRESHOLD})
        (self.inbox / "broken.json").write_text("{not json", encoding="utf-8")

        summary = _inbox_summary(self.inbox)

        self.assertEqual(1, summary["candidate_count"])
        self.assertEqual("good", summary["top_recurrence"]["lesson_id"])

if __name__ == "__main__":
    unittest.main()
