from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from agent_skill_curator import (
    _latest_gap_metadata,
    _latest_gap_types,
    _terminal_recurrence_metadata,
)


class SkillCuratorMetadataTests(unittest.TestCase):
    def test_ordered_projection_keeps_ties_and_ignores_timestamps(self):
        rows = [
            {"candidate_order": 2, "created_at": "private prose", "gap_type": " zz "},
            {"candidate_order": 2, "gap_type": "aa", "path": "/private/path"},
            {"candidate_order": 2, "gap_type": "private prose"},
            {"gap_type": "old", "created_at": "private prose"},
        ]
        self.assertEqual(
            _latest_gap_metadata(rows),
            [(2, "", "zz"), (2, "", "aa"), (2, "", ""), (None, "", "old")],
        )
        self.assertEqual(_latest_gap_types(rows), ["aa", "zz"])

    def test_history_and_unsupported_orders(self):
        timestamp = "2026-12-03T12:21:00+00:00"
        rows = [{"created_at": timestamp, "gap_type": "aa"}, {"gap_type": "old"}]
        self.assertEqual(
            _latest_gap_metadata(rows), [(None, timestamp, "aa"), (None, "", "old")]
        )
        self.assertEqual(_latest_gap_types(rows), ["aa"])
        self.assertIsNone(_latest_gap_metadata([{"created_at": "private prose"}]))
        for order in [True, 1.0, 0, 2**64]:
            with self.subTest(order=order):
                self.assertIsNone(_latest_gap_metadata([{"candidate_order": order}]))

    def test_terminal_projection_only_preserves_status_and_admitted_gaps(self):
        records = [
            {"status": "rejected", "gap_types": [" bb ", "private prose", 4]},
            {"status": "applied", "gap_types": ["aa"], "proposal": "private prose"},
        ]
        self.assertEqual(
            _terminal_recurrence_metadata(records, {"bb", "aa"}),
            ([("rejected", ["bb"]), ("applied", ["aa"])], ["aa", "bb"]),
        )
        self.assertIsNone(_terminal_recurrence_metadata(records, {"private prose"}))
        self.assertIsNone(_terminal_recurrence_metadata([{"status": "unknown"}], set()))
