"""Offline integration checks for the bounded skill history reads."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import agent_skill_curator as curator
import agent_skill_followup as followup
import agent_skill_learning as learning
import agent_skill_retention as retention
import agent_skill_state as state
from agent_skill_catalog import FEEDBACK_SIGNALS
from support.native_probe_transport import NativeProbe


class SkillHistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.directory = self.root / state.observation_dir()
        self.skill = "verification_policy"
        self.signal = "missing_rule"
        self.candidate = state.candidate_id(self.skill, self.signal)
        with patch.object(NativeProbe, "available", return_value=False):
            self.records = [self.observe("run-" + str(i), "gap_" + str(i)) for i in range(3)]
        self.paths = sorted(self.directory.glob("*.json"))
        self.ids = [path.stem for path in self.paths]
        self.rows = [json.loads(path.read_text()) for path in self.paths]
        self.calls = []
        self.replies = {}
        mock = patch.object(NativeProbe, "available", return_value=True)
        self.addCleanup(mock.stop)
        mock.start()
        request = patch.object(NativeProbe, "request", side_effect=self.respond)
        self.addCleanup(request.stop)
        request.start()

    def observe(self, key, gap):
        return learning.record_observation(
            self.root, occurrence_id=key, skill_id=self.skill, signal=self.signal, gap_type=gap,
        )

    def respond(self, protocol, operation, payload):
        self.assertEqual(protocol, "--completion-probe")
        self.calls.append((operation, payload))
        if operation not in self.replies:
            return None
        answer = self.replies[operation]
        return {"value": answer(payload) if callable(answer) else answer}

    def test_occurrence_search_and_candidate_order_have_separate_locked_reads(self):
        op = "skill-history-first"
        order = "skill-history-order"
        self.replies.update({op: [0], order: 7})
        row = self.rows[0]
        result = learning.record_observation(
            self.root, occurrence_id="run-" + row["gap_type"][-1],
            skill_id="other_skill", signal=self.signal,
        )
        self.assertEqual(result["candidate_id"], self.candidate)
        self.assertEqual(self.calls, [(op, {
            "directory": str(self.directory), "ids": self.ids, "signals": sorted(FEEDBACK_SIGNALS),
            "query": row["occurrence_key"],
        })])
        self.replies[op] = []
        result = self.observe("new-run", "new_gap")
        self.assertEqual([name for name, _ in self.calls], [op, op, order, "capsule-outbound-policy"])
        self.assertEqual(self.calls[2][1]["query"], self.candidate)
        self.assertEqual(json.loads((self.root / result["relative_path"]).read_text())["candidate_order"], 7)

    def test_review_count_and_fallback(self):
        op = "skill-history-count"
        self.replies[op] = 2
        with patch.object(state, "read_json", side_effect=AssertionError("rescanned")):
            self.assertEqual(state.candidate_occurrence_count(self.root, self.candidate), 2)
        self.assertEqual(self.calls[-1][0], op)
        for reply in [None, True, -1, 4, "1", []]:
            self.replies[op] = reply
            self.assertEqual(state.candidate_occurrence_count(self.root, self.candidate), 3)

    def test_followup_retains_python_admission_and_ignores_unrelated_history(self):
        op = "skill-history-current"
        self.replies[op] = []
        with patch.object(followup, "read_json", side_effect=AssertionError("rescanned")):
            self.assertEqual(followup.skill_followup_failures(
                state_root=self.root, preflight={"agent_run_id": "unrelated"},
            ), [])
        self.assertEqual(self.calls[-1][0], op)
        self.replies[op] = lambda payload: [payload["ids"].index(self.ids[0])]
        row = self.rows[0]
        self.paths[0].write_text(json.dumps({**row, "privacy": "invalid"}))
        failures = followup.skill_followup_failures(
            state_root=self.root, preflight={"agent_run_id": "run-" + row["gap_type"][-1]},
        )
        self.assertIn("current observation invalid", failures[0])

    def test_curation_batches_groups_and_queue_count_without_per_group_latest_reads(self):
        first, last = sorted(row["created_at"] for row in self.rows)[::2]
        op = "skill-history-curate"
        self.replies[op] = {
            "queued": 0,
            "groups": [[self.candidate, self.skill, self.signal, 3, first, last,
                        ["gap_0", "gap_1", "gap_2"], ["gap_2"]]],
        }
        with patch.object(curator, "json_count", side_effect=AssertionError("queue scanned")), \
             patch.object(curator, "_latest_gap_types", side_effect=AssertionError("second probe")):
            result = curator.curate_observations(self.root)
        self.assertEqual(self.calls[0][0], op)
        self.assertEqual(result["queued"], [self.candidate])
        self.assertEqual(result["scanned"], 3)
        queue = state.read_json(self.root / state.review_queue_path(self.candidate))
        self.assertEqual(queue["gap_types"], ["gap_2", "gap_0", "gap_1"])
        self.assertEqual(queue["first_observed_at"], first)
        self.assertEqual(queue["last_observed_at"], last)

    def test_bad_group_falls_back_before_queuing(self):
        self.replies["skill-history-curate"] = {"queued": 0, "groups": [["../not-a-candidate"]]}
        result = curator.curate_observations(self.root)
        self.assertEqual(self.calls[0][0], "skill-history-curate")
        self.assertEqual(result["queued"], [self.candidate])

    def test_curation_preselects_groups_and_orders_latest_gaps_in_one_read(self):
        with patch.object(NativeProbe, "available", return_value=False):
            self.observe("run-3", "gap_3")
            self.observe("run-4", "gap_4")
            learning.record_observation(self.root, occurrence_id="other", skill_id="testing", signal=self.signal)
        rows = (state.read_json(path) for path in self.directory.glob("*.json"))
        times = sorted(row["created_at"] for row in rows if row["candidate_id"] == self.candidate)
        self.replies["skill-history-curate"] = {
            "eligible": [[self.candidate, self.skill, self.signal, 5, times[0], times[-1],
                          ["gap_4", "gap_0", "gap_1", "gap_2", "gap_3"], 1]],
            "below": [1], "queued": 0,
        }
        with patch.object(curator, "_python_groups", side_effect=AssertionError("rescanned")), \
             patch.object(curator, "_bounded_gap_types", side_effect=AssertionError("ranked twice")):
            result = curator.curate_observations(self.root)
        self.assertEqual([op for op, _ in self.calls], ["skill-history-curate", "capsule-outbound-policy"])
        self.assertEqual(self.calls[0][1]["query"], 2)
        self.assertEqual((result["scanned"], result["eligible_count"]), (6, 1))
        self.assertEqual(result["queued"], [self.candidate])
        queue = state.read_json(self.root / state.review_queue_path(self.candidate))
        self.assertEqual(queue["gap_types"], ["gap_4", "gap_0", "gap_1", "gap_2"])

    def test_curation_below_threshold_skips_all_group_processing(self):
        self.replies["skill-history-curate"] = {"eligible": [], "below": [3], "queued": 0}
        with patch.object(curator, "_python_groups", side_effect=AssertionError("rescanned")):
            result = curator.curate_observations(self.root, min_occurrences=4)
        self.assertEqual(self.calls[0][1]["query"], 4)
        self.assertEqual((result["scanned"], result["eligible_count"], result["queued"]), (3, 0, []))

    def test_curation_reopens_for_uncovered_gap_beyond_queue_prefix(self):
        completed = self.root / state.completed_path(self.candidate)
        completed.parent.mkdir(parents=True, exist_ok=True)
        completed.write_text(json.dumps({**self.rows[0], "status": "no_change",
                                        "gap_types": ["gap_2", "gap_0"], "next_action": "none"}))
        times = sorted(row["created_at"] for row in self.rows)
        self.replies["skill-history-curate"] = {
            "eligible": [[self.candidate, self.skill, self.signal, 3, times[0], times[-1],
                          ["gap_2", "gap_0", "gap_1"], 1]], "below": [], "queued": 0,
        }
        with patch.object(curator, "MAX_QUEUED_GAP_TYPES", 2), \
             patch.object(curator, "_python_groups", side_effect=AssertionError("rescanned")):
            result = curator.curate_observations(self.root)
        self.assertEqual(result["queued"], [self.candidate])
        self.assertFalse(completed.exists())
        queue = state.read_json(self.root / state.review_queue_path(self.candidate))
        self.assertEqual(queue["gap_types"], ["gap_1", "gap_0"])

    def test_incomplete_or_malformed_curation_answers_fall_back_before_writing(self):
        times = sorted(row["created_at"] for row in self.rows)
        row = [self.candidate, self.skill, self.signal, 3, times[0], times[-1]]
        for answer in [
            None, {"eligible": [], "below": [3]}, {"eligible": [], "below": [1]},
            {"eligible": [], "below": [True, 1, 1]},
            {"eligible": [[*row, ["gap_2"], True]], "below": []},
            {"eligible": [[*row, ["gap_0", "gap_1", "gap_2"], 0]], "below": []},
            {"eligible": [[*row, ["gap_1", "gap_1"], 1]], "below": []},
            {"eligible": [[*row, ["gap_2", "gap_1", "gap_0"], 1]], "below": []},
            {"eligible": [[*row, ["gap_2"], 2]], "below": []},
        ]:
            self.replies["skill-history-curate"] = None if answer is None else {**answer, "queued": 0}
            with self.subTest(answer=answer), patch.object(curator, "_python_groups",
                    wraps=curator._python_groups) as fallback, patch.object(
                    curator, "_queue_candidate", return_value=True) as queue:
                result = curator.curate_observations(self.root)
                fallback.assert_called_once()
                queue.assert_called_once()
                self.assertEqual(result["queued"], [self.candidate])

    def test_retention_rank_expiry_and_retained_counts(self):
        def rank(payload):
            return [payload["ids"].index(item) for item in reversed(self.ids)]
        self.replies["skill-history-newest"] = rank
        self.assertEqual(retention._records_newest_first(self.directory), list(reversed(self.paths)))
        self.replies["skill-history-expired"] = []
        self.replies["skill-history-retained"] = {self.candidate: 2}
        draft = self.directory.parent / "drafts" / (self.candidate + ".json")
        draft.parent.mkdir()
        draft.touch()
        with patch.object(retention, "_read_json", side_effect=AssertionError("second scan")):
            result = retention.prune_skill_learning_state(self.root, max_observations=2)
        self.assertEqual(result["kept_observations"], 2)
        self.assertFalse(self.paths[0].exists())
        self.assertIn("skill-history-expired", [op for op, _ in self.calls])
        self.assertEqual([op for op, _ in self.calls].count("skill-history-retained"), 1)
        self.assertTrue(draft.exists())

    def test_invalid_index_reply_never_reorders_or_drops_an_extra_record(self):
        with patch.object(NativeProbe, "available", return_value=False):
            expected = retention._records_newest_first(self.directory)
        for reply in ([2, 2, 0], [0, 1, 3], [False, 1, 2], [1], None):
            self.replies["skill-history-newest"] = reply
            self.assertEqual(retention._records_newest_first(self.directory), expected)
        self.replies["skill-history-expired"] = [0, 0]
        self.replies["skill-history-retained"] = {self.candidate: True}
        result = retention.prune_skill_learning_state(self.root)
        self.assertEqual(result["removed_observations"], 0)

    def test_native_queue_size_enforces_existing_cap(self):
        times = sorted(row["created_at"] for row in self.rows)
        self.replies["skill-history-curate"] = {
            "queued": curator.MAX_REVIEW_QUEUE,
            "groups": [[self.candidate, self.skill, self.signal, 3, times[0], times[-1],
                        ["gap_0", "gap_1", "gap_2"], ["gap_2"]]],
        }
        result = curator.curate_observations(self.root)
        self.assertEqual(result["eligible_count"], 1)
        self.assertEqual(result["queued"], [])
        self.assertFalse((self.root / state.review_queue_path(self.candidate)).exists())

    def test_noncanonical_files_and_disabled_backend_skip_transport(self):
        (self.directory / "legacy-name.json").write_text("{}")
        self.assertEqual(state.candidate_occurrence_count(self.root, self.candidate), 3)
        with patch.object(NativeProbe, "available", return_value=False):
            self.assertEqual(learning._next_candidate_order(self.root, self.candidate), 4)
        self.assertEqual(self.calls, [])
