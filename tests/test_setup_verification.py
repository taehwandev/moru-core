"""Exercise prepared setup decisions without invoking setup."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from support.core_profile_setup import _marker_decision, _profile_diff
from support.maintenance_scheduler import _scheduler_health
from support.native_probe_transport import NativeProbe


class SetupVerificationTests(unittest.TestCase):
    def test_private_probe_contract_and_fallback(self):
        for decide, args, operation, payload, native, fallback in (
            (_marker_decision, (1, 1, False), "managed-marker-decision",
             {"begin_count": 1, "end_count": 1, "reversed_order": False},
             "invalid_order", "replace"),
            (_profile_diff, (False, True), "workflow-profile-diff",
             {"matches": False, "clear": True}, "set", "clear"),
            (_scheduler_health, (True, False, False), "scheduler-health",
             {"matches": True, "loaded": False, "isolated_home": False},
             "ok", "missing"),
        ):
            with self.subTest(operation=operation):
                with patch.object(NativeProbe, "request", return_value={"decision": native}) as request:
                    self.assertEqual(decide(*args), native)
                    request.assert_called_once_with("--setup-probe", operation, payload)
                for reply in (None, {"decision": []}, {"decision": native, "extra": True}):
                    with patch.object(NativeProbe, "request", return_value=reply):
                        self.assertEqual(decide(*args), fallback)

    def test_marker_validation(self):
        for begin, end, reversed_order, expected in (
            (0, 0, False, "absent"),
            (0, 1, True, "invalid_markers"),
            (1, 0, True, "invalid_markers"),
            (2, 1, False, "invalid_markers"),
            (1, 2, True, "invalid_markers"),
            (1, 1, True, "invalid_order"),
            (1, 1, False, "replace"),
        ):
            with self.subTest(begin=begin, end=end, reversed_order=reversed_order):
                self.assertEqual(_marker_decision(begin, end, reversed_order), expected)

    def test_profile_diff(self):
        for matches, clear, expected in (
            (True, True, "keep"),
            (True, False, "keep"),
            (False, True, "clear"),
            (False, False, "set"),
        ):
            with self.subTest(matches=matches, clear=clear):
                self.assertEqual(_profile_diff(matches, clear), expected)

    def test_scheduler_health(self):
        for matches, loaded, expected in (
            (True, True, "ok"),
            (False, True, "missing"),
            (True, False, "missing"),
            (False, False, "missing"),
        ):
            with self.subTest(matches=matches, loaded=loaded):
                self.assertEqual(_scheduler_health(matches, loaded, False), expected)
                self.assertEqual(_scheduler_health(matches, loaded, True), "skipped_isolated_home")
