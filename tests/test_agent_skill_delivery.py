"""Offline skill delivery policy and probe boundary tests."""
import os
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
