"""Offline tests for whole-answer page verifier batches and their Python fallback."""

import json
import unittest
from unittest.mock import Mock, patch

from test_page_verify import verify, verify_judging


class AnswerBatchTests(unittest.TestCase):
    def setUp(self):
        self.items = [
            {"id": key, "claim": key, "phase": "any", "evidence": ["code"]}
            for key in ("a", "b")
        ]
        available = patch.object(verify.NativeProbe, "available", return_value=True)
        available.start()
        self.addCleanup(available.stop)
        self.rows = [{"id": "a", "verdict": "pass", "reason": "visible"},
                     {"id": "b", "verdict": "unobserved", "reason": "not shown"}]

    def test_checklist_batch_keeps_remaining_generic_objects_in_order(self):
        answer = 'Here is the list.\n[{"id":"Loads Clean","claim":"Chosen"}]\nDone.'
        derived = {"id": "loads-clean", "claim": "Chosen", "phase": "any",
                   "evidence": ["screenshots"], "source": "derived"}
        ask = Mock(return_value=answer)
        for reply in ({"generic": [1, 2], "derived": [derived]}, None,
                      {"generic": [True, 2], "derived": [derived]},
                      {"generic": [1, 2], "derived": [{}]}):
            with self.subTest(reply=reply), patch.object(
                verify.NativeProbe, "request", side_effect=lambda _, op, data:
                reply if op == "page-verify-answers" else None,
            ) as request:
                result = verify.derive_checklist("A simple page", ask=ask)
                self.assertEqual(result, [*verify.GENERIC_ITEMS[1:], derived])
                self.assertIs(result[0], verify.GENERIC_ITEMS[1])
                request.assert_any_call("--completion-probe", "page-verify-answers", {
                    "kind": "checklist", "answer": answer,
                    "ids": [item["id"] for item in verify.GENERIC_ITEMS],
                })
                used_old_cleaner = any(call.args[1] == "page-verify-checklist-items"
                                       for call in request.call_args_list)
                self.assertEqual(used_old_cleaner, not reply or reply["derived"] == [{}]
                                 or type(reply["generic"][0]) is bool)
        self.assertEqual(ask.call_count, 4)

    def test_screen_answer_batch_returns_only_decisions_and_preserves_metadata(self):
        ask = Mock(return_value=json.dumps(self.rows))
        with (patch.object(verify.NativeProbe, "request", return_value={"rows": self.rows}) as request,
              patch.object(verify_judging, "parse_array", side_effect=AssertionError)):
            result = verify.judge_loaded(self.items, {}, {"never": "image"}, ask=ask)
        self.assertEqual(result, [{**item, **row} for item, row in zip(self.items, self.rows)])
        request.assert_called_once_with("--completion-probe", "page-verify-answers", {
            "kind": "screen", "answer": ask.return_value, "ids": ["a", "b"],
            "labels": [], "has_timeline": False, "observer_error": None,
        })
        ask.assert_called_once()

    def test_code_batch_selects_only_code_rows_and_omits_source(self):
        items = [*self.items, {"id": "unused", "claim": "private"}]
        rows = [{**row, "evidence": ""} for row in self.rows]
        ask = Mock(return_value=json.dumps(rows))
        with (patch.object(verify.NativeProbe, "request", return_value={"rows": rows}) as request,
              patch.object(verify_judging, "parse_array", side_effect=AssertionError)):
            result = verify.judge_code(items, "source stays here", ask=ask)
        self.assertEqual(result, {row["id"]: {key: row[key] for key in ("verdict", "reason", "evidence")}
                                  for row in rows})
        request.assert_called_once_with("--completion-probe", "page-verify-answers", {
            "kind": "code", "answer": ask.return_value, "ids": ["a", "b"],
        })
        ask.assert_called_once()

    def test_screen_decline_or_invalid_order_falls_back_without_repeating_judge(self):
        answer = json.dumps([None, self.rows[0], {"id": "a", "verdict": "fail", "reason": "changed"}])
        for reply in (None, {"rows": self.rows[::-1]}, {"rows": self.rows[:1]},
                      {"rows": [{**self.rows[0], "verdict": "maybe"}, self.rows[1]]},
                      {"rows": [{**self.rows[0], "reason": 0}, self.rows[1]]}):
            ask = Mock(return_value=answer)
            with self.subTest(reply=reply), patch.object(verify.NativeProbe, "request", return_value=reply):
                result = verify.judge_loaded(self.items, {}, {}, ask=ask)
            self.assertEqual([row["verdict"] for row in result], ["unobserved", "unobserved"])
            self.assertIn("downgraded", result[0]["reason"])
            self.assertEqual(result[1]["reason"], "the judge gave no answer for this item")
            ask.assert_called_once()

    def test_code_decline_rechecks_full_unicode_citation_before_clipping(self):
        cited = "x" * 302 + " 화면.ts:٢"
        ask = Mock(return_value=json.dumps([{"id": "a", "verdict": "fail", "evidence": cited}]))
        with patch.object(verify.NativeProbe, "request", return_value={"rows": self.rows}):
            result = verify.judge_code(self.items, "source", ask=ask)
        self.assertEqual(result["a"], {"verdict": "fail", "evidence": "x" * 300, "reason": ""})
        self.assertEqual(result["b"]["verdict"], "unobserved")
        ask.assert_called_once()

    def test_malformed_answer_keeps_python_exception(self):
        ask = Mock(return_value="prefix [] []")
        with patch.object(verify.NativeProbe, "request", return_value=None):
            with self.assertRaises(json.JSONDecodeError):
                verify.judge_loaded(self.items, {}, {}, ask=ask)
        ask.assert_called_once()
