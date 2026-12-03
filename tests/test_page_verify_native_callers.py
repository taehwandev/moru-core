"""Exercise offline verifier callers with a stub native transport."""

import unittest
from unittest.mock import patch

from test_page_verify import verify, verify_evidence


class OfflineProbeCallerTests(unittest.TestCase):
    def assert_probe(self, operation, payload, call, fallback):
        rows = [{"id": "stub", "verdict": "pass"}]
        reply = {"rows": rows}

        def respond(_protocol, selected, _payload):
            return reply if selected == operation else None

        with patch.object(verify_evidence.NativeProbe, "available", return_value=True), \
                patch.object(verify_evidence.NativeProbe, "request", side_effect=respond) as request:
            self.assertEqual(call(), rows)
            request.assert_any_call("--completion-probe", operation, payload)
            for declined in (None, {"rows": ["bad row"]}, {"rows": [], "unknown": True}):
                with self.subTest(declined=declined):
                    reply = declined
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

    def test_input_settlement_is_driven_by_formatted_pointer_probe_evidence(self):
        target = {"id": "input-reaches-controls", "verdict": "pass", "reason": "judge", "source": "checklist"}
        unrelated = {"id": "loads-clean", "verdict": "pass"}
        results = [target, unrelated]
        evidence = {
            "inputProbes": {"primary": {"reaches": True}},
            "mobileInputProbes": {"primary": {"reaches": False, "invisible": True, "x": 1, "y": 2,
                                               "by": "div", "text": "🧪" * 400}},
        }
        prefix = "mobile primary: input at (1,2) for the main action lands on invisible <div> '"
        blocker = prefix + "🧪" * 400 + "'"
        self.assert_probe(
            "page-verify-settle-input-items",
            {"results": results, "invisible_blockers": [blocker], "probed": True},
            lambda: verify_evidence.settle_input_items(results, evidence),
            [{**target, "verdict": "fail", "reason": blocker[:400]}, unrelated],
        )

    def test_verdict_reconciliation_keeps_failure_precedence_and_both_winning_reasons(self):
        losing = {"id": "losing", "verdict": "pass", "reason": "saw success"}
        tied = {"id": "tied", "verdict": "fail", "reason": "incomplete", "basis": "contradicted"}
        unmatched = {"id": "unmatched", "verdict": "pass", "reason": "visible"}
        code = {
            "losing": {"verdict": "fail", "reason": "wrong", "evidence": "src/app.js:3"},
            "tied": {"verdict": "fail", "reason": "🧪" * 600, "evidence": "src/app.js:4"},
        }
        results = [losing, tied, unmatched]
        self.assert_probe(
            "page-verify-combine-verdicts",
            {"results": results, "code": code},
            lambda: verify.combine(results, code),
            [{**losing, "verdict": "fail", "reason": "code: wrong [src/app.js:3]"},
             {**tied, "reason": ("screens: incomplete | code: " + "🧪" * 600)[:600]},
             unmatched],
        )
