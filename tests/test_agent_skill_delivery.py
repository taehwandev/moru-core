"""Offline skill delivery policy and probe boundary tests."""
import os
from datetime import datetime
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agent_skill_delivery as delivery
from support.native_probe_transport import _process_environment


class SkillDeliveryTests(unittest.TestCase):
    def setUp(self):
        delivery._delivery_state.cache_clear()
        self.addCleanup(delivery._delivery_state.cache_clear)

    def test_isolation(self):
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE_KEY": "fixture"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", "skill-delivery-state"),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
            self.assertEqual(_process_environment("--completion-probe", "skill-delivery-recurrence"),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})

    def test_observations_match_candidate_and_gap_at_microsecond_precision(self):
        record = dict(candidate_id="private", gap_types=["guard", "review"],
                      completed_at="2026-01-01T09:00:00+09:00")
        stamp = datetime.fromisoformat("2026-01-01T00:00:00.000001+00:00")
        latest = {("other", "guard"): stamp, ("private", "other"): stamp}
        self.assertEqual(delivery._observation_deltas(record, latest), [])
        latest["private", "guard"] = stamp.replace(microsecond=0)
        latest["private", "review"] = stamp
        self.assertEqual(delivery._observation_deltas(record, latest), [0, 1])
        for override in (dict(gap_types=[]), dict(completed_at="bad"), dict(completed_at="2026-01-01T09:00:00")):
            self.assertIsNone(delivery._observation_deltas({**record, **override}, latest))

    def test_recurrence_exact_batch_and_fallback(self):
        deltas = [None, [], [-1, 0], [0, 1]]
        valid = [None, False, False, True]
        for reply in (None, OSError(), {"seen_again": valid}, {"seen_again": valid[::-1]},
                      {"seen_again": [None, False, False, 1]}, {"seen_again": valid, "extra": True},
                      {"seen_again": valid[:-1]}):
            with patch.object(delivery.NativeProbe, "request", side_effect=[reply]) as probe:
                result = delivery._recurrence_flags(deltas)
                self.assertEqual(result, valid)
                self.assertIs(result[-1], True)
                self.assertEqual(result is valid, type(reply) is dict and set(reply) == {"seen_again"}
                                 and reply["seen_again"] is valid)
                probe.assert_called_once_with("--completion-probe", "skill-delivery-recurrence",
                                              {"deltas_us": deltas})

    def test_empty_and_oversized_reports_stay_local(self):
        with patch.object(delivery.NativeProbe, "request") as probe:
            self.assertEqual(delivery._recurrence_flags([]), [])
            self.assertEqual(delivery._recurrence_flags([None] * 4097), [None] * 4097)
            self.assertEqual(delivery._recurrence_flags([[0] * 32769]), [False])
            probe.assert_not_called()

    def test_match_precedence_and_reuse(self):
        for flags, expected in (
            ((True, False, False, False), "integrated"),
            ((True, True, True, False), "changed_since"),
            ((False, True, True, False), "committed_here"),
            ((False, False, True, True), "unconfirmed"),
            ((False, False, False, False), "unconfirmed"),
        ):
            with patch.object(delivery.NativeProbe, "request", return_value={"state": expected}) as req:
                for _ in range(2):
                    self.assertEqual(delivery._delivery_state(*flags), expected)
                req.assert_called_once_with("--completion-probe", "skill-delivery-state",
                                            dict(zip(("matched", "changed", "local", "drift"), flags)))

    def test_decline_or_forgery_cannot_credit_drifted_local_commit(self):
        binding = {"repository": "fixture", "base": "a" * 40}
        for reply in (None, {}, {"state": "integrated"}, {"state": "committed_here"},
                      {"state": "unconfirmed", "commit": "forged"}):
            delivery._delivery_state.cache_clear()
            with (patch.object(delivery, "_repository", return_value="fixture"),
                  patch.object(delivery, "_git", side_effect=[b"", b"tip", b"", b"head"]),
                  patch.object(delivery, "_match", side_effect=[("", False), ("local", True)]),
                  patch.object(delivery.NativeProbe, "request", return_value=reply) as req):
                self.assertEqual(delivery._delivery(ROOT, binding, "main"), {"state": "unconfirmed"})
                req.assert_called_once()

    def test_invalid_binding_never_probes(self):
        with patch.object(delivery.NativeProbe, "request") as req:
            self.assertEqual(delivery._delivery(ROOT, None, "main"), {"state": "unknown"})
            req.assert_not_called()
