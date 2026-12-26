from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from agent_skill_backlog import format_skill_backlog, skill_backlog_notice, skill_backlog_summary
from agent_skill_learning import curate_observations, record_observation, review_candidate


def ago(days: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


class SkillBacklogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for stage in ("observations", "review-queue", "staged"):
            (self.root / "skill-learning" / stage).mkdir(parents=True)

    def write(self, stage: str, name: str, payload: dict) -> Path:
        path = self.root / "skill-learning" / stage / f"{name}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_empty_backlog_prints_nothing(self) -> None:
        summary = skill_backlog_summary(self.root)
        self.assertEqual(0, summary["waiting"])
        self.assertIsNone(summary["oldest_age_days"])
        self.assertEqual("", format_skill_backlog(summary))

    def test_missing_state_directories_report_empty_rather_than_raise(self) -> None:
        with patch("agent_skill_backlog.NativeProbe.request", side_effect=AssertionError):
            self.assertEqual("", skill_backlog_notice(self.root / "nothing-here"))
        summary = skill_backlog_summary(self.root / "nothing-here")
        self.assertEqual(
            {"observed": 0, "queued": 0, "staged": 0, "waiting": 0}, {
                key: summary[key] for key in ("observed", "queued", "staged", "waiting")
            }
        )
        self.assertEqual("", format_skill_backlog(summary))

    def test_oldest_entry_wins_across_both_waiting_stages(self) -> None:
        old = "a" * 16
        newer = "b" * 16
        self.write("review-queue", newer, {"candidate_id": newer, "queued_at": ago(3)})
        # A staged record carries `queued_at` forward from its queued state, so
        # the age is measured from entry to the pipeline, not from the review.
        self.write("staged", old, {
            "candidate_id": old, "queued_at": ago(25), "reviewed_at": ago(1)
        })
        summary = skill_backlog_summary(self.root)
        self.assertEqual((1, 1, 2), (summary["queued"], summary["staged"], summary["waiting"]))
        self.assertEqual(25, summary["oldest_age_days"])
        self.assertEqual(old, summary["oldest_candidate"])
        line = format_skill_backlog(summary)
        self.assertIn("1 awaiting review, 1 staged", line)
        self.assertIn(f"oldest 25d (candidate {old})", line)

    def test_retained_observations_are_counted_but_never_aged(self) -> None:
        # Stored observations alone say nothing about actionable queue state.
        for index in range(3):
            self.write("observations", f"obs{index}", {"created_at": ago(90)})
        summary = skill_backlog_summary(self.root)
        self.assertEqual(3, summary["observed"])
        self.assertEqual(0, summary["waiting"])
        self.assertIsNone(summary["oldest_age_days"])
        self.assertEqual("", format_skill_backlog(summary))
        self.write("review-queue", "c" * 16, {"candidate_id": "c" * 16, "queued_at": ago(1)})
        self.assertIn("3 observations retained", format_skill_backlog(skill_backlog_summary(self.root)))

    def test_curation_and_completion_preserve_history_without_inflating_waiting(self) -> None:
        for occurrence in ("first", "second"):
            observed = record_observation(
                self.root, occurrence_id=occurrence,
                skill_id="testing", signal="weak_verification",
            )
            self.assertTrue(observed["created"])
        curated = curate_observations(self.root, min_occurrences=2)
        self.assertEqual(1, curated["ready_count"])
        summary = skill_backlog_summary(self.root)
        self.assertEqual((2, 1, 0, 1), tuple(
            summary[key] for key in ("observed", "queued", "staged", "waiting")
        ))
        line = format_skill_backlog(summary)
        self.assertIn("1 awaiting review, 0 staged, 2 observations retained", line)
        self.assertNotIn("uncurated", line)

        reviewed = review_candidate(
            self.root, curated["queued"][0], decision="no_change", min_occurrences=2,
        )
        self.assertTrue(reviewed["updated"])
        summary = skill_backlog_summary(self.root)
        self.assertEqual((2, 0, 0, 0), tuple(
            summary[key] for key in ("observed", "queued", "staged", "waiting")
        ))
        self.assertEqual("", format_skill_backlog(summary))

    def test_retained_count_does_not_read_observation_contents(self) -> None:
        self.write("observations", "history", {"status": "observed"})
        with patch("agent_skill_backlog.read_json", side_effect=AssertionError("unexpected read")):
            self.assertEqual(1, skill_backlog_summary(self.root)["observed"])

    def test_unusable_records_still_count_and_never_raise(self) -> None:
        good = "d" * 16
        self.write("review-queue", good, {"candidate_id": good, "queued_at": ago(9)})
        self.write("review-queue", "no-timestamp", {"candidate_id": "e" * 16})
        self.write("review-queue", "wrong-type", {"queued_at": 12345})
        self.write("review-queue", "unparseable", {"queued_at": "the day before"})
        (self.root / "skill-learning" / "review-queue" / "broken.json").write_text(
            "{not json", encoding="utf-8"
        )
        summary = skill_backlog_summary(self.root)
        self.assertEqual(5, summary["queued"])
        self.assertEqual(9, summary["oldest_age_days"])
        self.assertEqual(good, summary["oldest_candidate"])

    def test_naive_timestamp_is_read_as_utc_instead_of_raising(self) -> None:
        naive = (datetime.now(timezone.utc) - timedelta(days=4)).replace(tzinfo=None)
        self.write("review-queue", "f" * 16, {
            "candidate_id": "f" * 16, "queued_at": naive.isoformat()
        })
        self.assertEqual(4, skill_backlog_summary(self.root)["oldest_age_days"])

    def test_unsafe_candidate_id_is_dropped_from_the_line(self) -> None:
        self.write("review-queue", "odd", {
            "candidate_id": "../../etc/passwd", "queued_at": ago(6)
        })
        summary = skill_backlog_summary(self.root)
        self.assertEqual(6, summary["oldest_age_days"])
        self.assertEqual("", summary["oldest_candidate"])
        line = format_skill_backlog(summary)
        self.assertIn("oldest 6d;", line)
        self.assertNotIn("passwd", line)

    def test_future_timestamp_reports_zero_rather_than_a_negative_age(self) -> None:
        self.write("review-queue", "0" * 16, {
            "candidate_id": "0" * 16, "queued_at": ago(-5)
        })
        self.assertEqual(0, skill_backlog_summary(self.root)["oldest_age_days"])

    def test_native_probe_summary_is_used_when_valid(self) -> None:
        expected = {
            "observed": 2,
            "queued": 1,
            "staged": 0,
            "waiting": 1,
            "oldest_age_days": 7,
            "oldest_candidate": "a" * 16,
        }
        with patch("agent_skill_backlog.NativeProbe.available", return_value=True), \
             patch("agent_skill_backlog.NativeProbe.request", return_value=expected) as probe, \
             patch("agent_skill_backlog.read_json", side_effect=AssertionError("unexpected read")):
            self.assertEqual(expected, skill_backlog_summary(self.root))
        probe.assert_called_once_with(
            "--completion-probe",
            "skill-backlog-summary",
            {"state_root": os.path.abspath(self.root)},
        )

    def test_notice_uses_one_probe_with_explicit_opt_in(self) -> None:
        summary = {
            "observed": 2, "queued": 1, "staged": 0, "waiting": 1,
            "oldest_age_days": 7, "oldest_candidate": "a" * 16,
        }
        expected = format_skill_backlog(summary)
        for response in (summary, {**summary, "notice": None}, {**summary, "notice": expected}):
            with self.subTest(response=response), \
                 patch("agent_skill_backlog.NativeProbe.available", return_value=True), \
                 patch("agent_skill_backlog.NativeProbe.request", return_value=response) as probe, \
                 patch("agent_skill_backlog.read_json", side_effect=AssertionError("unexpected read")), \
                 patch("agent_skill_backlog.format_skill_backlog", wraps=format_skill_backlog) as fallback:
                self.assertEqual(expected, skill_backlog_notice(self.root))
                self.assertEqual(int(response.get("notice") != expected), fallback.call_count)
                probe.assert_called_once_with(
                    "--completion-probe", "skill-backlog-summary",
                    {"state_root": os.path.abspath(self.root), "include_notice": True},
                )

    def test_notice_fallback_for_disabled_or_unusable_native_summary(self) -> None:
        self.write("review-queue", "pending", {})
        expected = "Skill learning backlog: 1 awaiting review, 0 staged, 0 observations retained; run skill-review to drain it"
        for backend, response, calls in (("python", None, 0), ("native", None, 1),
                                          ("native", {"notice": expected}, 1)):
            with self.subTest(backend=backend, response=response), \
                 patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": backend}), \
                 patch("agent_skill_backlog.Path.home", return_value=self.root), \
                 patch("agent_skill_backlog.NativeProbe.request", return_value=response) as probe:
                launcher = self.root / ".moru/bin/moru-hook-native"
                launcher.parent.mkdir(parents=True, exist_ok=True)
                launcher.touch()
                self.assertEqual(expected, skill_backlog_notice(self.root))
                self.assertEqual(calls, probe.call_count)

    def test_malformed_native_probe_summary_falls_back_to_reference(self) -> None:
        good = "e" * 16
        self.write("review-queue", good, {"candidate_id": good, "queued_at": ago(5)})
        bad_payloads = [
            None,
            {"observed": 0},
            {
                "observed": 0,
                "queued": 1,
                "staged": 0,
                "waiting": 2,
                "oldest_age_days": 5,
                "oldest_candidate": good,
            },
            {
                "observed": 0,
                "queued": 1,
                "staged": 0,
                "waiting": 1,
                "oldest_age_days": 5,
                "oldest_candidate": "../escape",
            },
        ]
        for payload in bad_payloads:
            with patch("agent_skill_backlog.NativeProbe.available", return_value=True), \
                 patch("agent_skill_backlog.NativeProbe.request", return_value=payload):
                summary = skill_backlog_summary(self.root)
            self.assertEqual(1, summary["queued"])
            self.assertEqual(5, summary["oldest_age_days"])
            self.assertEqual(good, summary["oldest_candidate"])


if __name__ == "__main__":
    unittest.main()
