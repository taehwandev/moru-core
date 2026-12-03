"""Exercise offline verifier callers with a stub native transport."""

import unittest
from unittest.mock import patch

from test_page_verify import verify, verify_evidence


class OfflineProbeCallerTests(unittest.TestCase):
    def assert_probe(self, operation, payload, call, fallback):
        rows = [{"id": "stub", "verdict": "pass"}]
        with patch.object(verify_evidence.NativeProbe, "available", return_value=True), \
                patch.object(verify_evidence.NativeProbe, "request", return_value={"rows": rows}) as request:
            self.assertEqual(call(), rows)
            request.assert_called_once_with("--completion-probe", operation, payload)
            for declined in (None, {"rows": ["bad row"]}, {"rows": [], "unknown": True}):
                with self.subTest(declined=declined):
                    request.return_value = declined
                    self.assertEqual(call(), fallback)

    def test_basic_results_forward_offline_inputs(self):
        items = [{"id": "action-responds"}]
        self.assert_probe(
            "page-verify-basic-results",
            {"items": items, "observer_error": "no page", "has_primary_action": False, "failures": []},
            lambda: verify.basic_results(items, {"observerError": "no page"}, []),
            [{"id": "action-responds", "verdict": "unobserved", "reason": "observer failed: no page"}],
        )

    def test_floor_results_forward_console_and_observation_flags(self):
        items = [{"id": "loads-clean"}]
        steps = [{"label": "first"}]
        evidence = {"steps": steps, "consoleErrors": ["broken"], "secondaryControls": []}
        self.assert_probe(
            "page-verify-floor-results",
            {"items": items, "steps": steps, "first_console_error": "broken",
             "invisible_blockers": [], "has_primary_action": False, "has_secondary_controls": True},
            lambda: verify_evidence.floor_results(items, evidence),
            [{"id": "loads-clean", "verdict": "fail", "reason": "first: console error broken"}],
        )

    def test_normalization_receives_already_settled_input(self):
        original = [{"id": "input-reaches-controls", "verdict": "pass", "reason": "judge answer"}]
        settled = [{"id": "input-reaches-controls", "verdict": "unobserved", "reason": "input was not probed"}]
        self.assert_probe(
            "page-verify-normalize-verdicts",
            {"settled": settled},
            lambda: verify.finalize(original, {}),
            [{"id": "input-reaches-controls", "verdict": "fail", "basis": "unverified",
              "reason": "unverified: input was not probed"}],
        )
