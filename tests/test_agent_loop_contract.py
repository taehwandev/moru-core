"""Corrupt persisted state cannot fabricate proof or reset consumed budgets."""

from __future__ import annotations

import copy
import unittest
from unittest.mock import patch

from _moru_test_support import ROOT
from agent_loop_contract import _attempt_totals, validate_config, validate_state
from agent_loop_state import LoopRun
from support.native_probe_transport import NativeProbe
import test_agent_loop_state as fixture


def valid_state():
    return {"schema_version": 1, "run_id": "a" * 32, "config": fixture.loop_config(),
            "created_at": 100.0, "deadline": 160.0, "updated_at": 100.0,
            "status": "ready", "iterations": 0, "model_calls": 0,
            "accepted": {"head": "a" * 40, "index": "b" * 64, "outside": "c" * 64,
                         "owned": {}, "verifiers": {}},
            "baseline_value": None, "attempt": None, "history": [],
            "baseline_result": None, "inflight": None}


class LoopContractTests(unittest.TestCase):
    def test_activity_replay_and_error_precedence(self):
        for status, inflight, expected in (
            ("ready", None, "ok"), ("checking", {"owner": 1, "groups": []}, "ok"),
            ("checking", None, "process"), ("attempting", {"owner": 1, "groups": []}, "process"),
            ("evaluated", None, "attempt"), ("attempting", None, "attempt"),
        ):
            state = dict(valid_state(), status=status, inflight=inflight)

            def check():
                if expected == "ok":
                    validate_state(state, state["run_id"])
                else:
                    error = "invalid verification process state" if expected == "process" else "missing its attempt"
                    with self.assertRaisesRegex(ValueError, error):
                        validate_state(state, state["run_id"])

            with patch.object(NativeProbe, "request") as request:
                with patch.object(NativeProbe, "available", return_value=False):
                    check()
                    request.assert_not_called()
                with patch.object(NativeProbe, "available", return_value=True):
                    for reply in ({"outcome": expected}, None, [], {}, {"outcome": True},
                                  {"outcome": "ok"}, {"outcome": "attempt"}, {"outcome": "process", "extra": 1}):
                        with self.subTest(status=status, reply=reply):
                            request.reset_mock()
                            request.return_value = reply
                            check()
                            request.assert_called_once_with("--completion-probe", "loop-activity", {
                                "status": status, "inflight": inflight is not None, "attempt": False,
                            })
                    request.side_effect = FileNotFoundError
                    check()

    def test_attempt_totals_exact_reply_and_fallback(self):
        rows = [{"id": "a" * 32, "calls": 1, "hypothesis": "private"}]
        expected = {"iterations": 1, "calls": 1, "distinct": 1}
        with patch.object(NativeProbe, "available", return_value=False), patch.object(NativeProbe, "request") as req:
            self.assertEqual(_attempt_totals(rows), expected)
            req.assert_not_called()
        with patch.object(NativeProbe, "available", return_value=True), patch.object(NativeProbe, "request") as req:
            req.return_value = expected
            self.assertIs(_attempt_totals(rows), expected)
            req.assert_called_once_with("--completion-probe", "loop-attempt-totals", {"attempts": [["a" * 32, 1]]})
            for reply in (None, [], {}, dict(expected, distinct=True), dict(expected, calls=1.0),
                          dict(expected, extra=1), dict(expected, iterations=0)):
                with self.subTest(reply=reply):
                    req.return_value = reply
                    result = _attempt_totals(rows)
                    self.assertEqual(result, expected)
                    self.assertIsNot(result, reply)
            req.side_effect = FileNotFoundError
            self.assertEqual(_attempt_totals(rows), expected)

    def test_forged_totals_cannot_hide_duplicate_or_unrecorded_calls(self):
        row = {"id": "a" * 32, "calls": 2, "hypothesis": "first", "started_at": 101.0,
               "result": None, "verdict": "rejected"}
        state = dict(valid_state(), status="attempting", iterations=2, model_calls=5, history=[row],
                     attempt=dict(row, id="b" * 32, calls=3, verdict="pending"))
        totals = {"iterations": 2, "calls": 5, "distinct": 2}
        with (patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", return_value=totals) as req):
            validate_state(state, state["run_id"])
            self.assertEqual(req.call_count, 2)
            self.assertEqual(req.call_args_list[0].args, ("--completion-probe", "loop-attempt-totals", {
                "attempts": [["a" * 32, 2], ["b" * 32, 3]],
            }))
            for change in ({"id": row["id"]}, {"calls": 4}):
                corrupt = dict(state, attempt={**state["attempt"], **change})
                with self.assertRaisesRegex(ValueError, "attempt history"):
                    validate_state(corrupt, state["run_id"])

    def test_enrollment_validates_config_before_touching_frozen_inputs(self):
        loop = object.__new__(LoopRun)
        loop.project = ROOT
        config = fixture.loop_config()
        with (patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", return_value={"valid": True}) as request,
              patch("agent_loop_state.validate_config") as reference,
              patch("agent_loop_state.LoopInputs", side_effect=ValueError("stop before frozen inputs"))):
            with self.assertRaisesRegex(ValueError, "stop before frozen inputs"):
                loop.start(config)
            request.assert_called_once_with("--completion-probe", "loop-enrollment-config", config)
            reference.assert_not_called()

        malformed = {**config, "max_iterations": True}
        for reply in (None, {"valid": False}, {"valid": 1}, {"valid": True, "extra": True}):
            with (self.subTest(reply=reply), patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value=reply),
                  patch("agent_loop_state.LoopInputs") as inputs):
                with self.assertRaisesRegex(ValueError, "count is outside the declared bounds"):
                    loop.start(malformed)
                inputs.assert_not_called()

    def test_enrollment_rejects_nonfinite_or_nonpositive_noise_floor(self):
        for value in (float("nan"), float("inf"), True, 0, -1, 10 ** 1000):
            with self.subTest(value_type=type(value).__name__):
                config = fixture.loop_config()
                config["metric"]["min_delta"] = value
                with self.assertRaises(ValueError):
                    validate_config(config)

    def test_unknown_fields_or_schema_are_not_silently_ignored(self):
        for key, value in (("schema_version", 2), ("unrecognized", True)):
            state = valid_state()
            state[key] = value
            with self.assertRaises(ValueError):
                validate_state(state, state["run_id"])

    def test_persisted_deadline_cannot_extend_the_contract(self):
        state = valid_state()
        state["deadline"] += 1
        with self.assertRaisesRegex(ValueError, "deadline"):
            validate_state(state, state["run_id"])

    def test_consumed_budget_requires_its_actual_attempt_history(self):
        for key in ("iterations", "model_calls"):
            state = valid_state()
            state[key] = 1
            with self.assertRaisesRegex(ValueError, "history"):
                validate_state(state, state["run_id"])

    def test_passing_result_requires_typed_positive_observed_counts(self):
        result = {"regression": {"exit": 0, "tests": 1, "passed": True},
                  "goal": {"exit": 0, "tests": 1, "passed": True}, "value": 5, "timely": True}
        for field, value in (("exit", 1), ("tests", 0), ("tests", True), ("passed", "yes")):
            state = valid_state()
            state["baseline_result"] = copy.deepcopy(result)
            state["baseline_result"]["goal"][field] = value
            with self.assertRaises(ValueError):
                validate_state(state, state["run_id"])

    def test_inflight_group_record_is_bound_to_checking_state(self):
        state = valid_state()
        state["inflight"] = {"owner": 123, "groups": [456]}
        with self.assertRaises(ValueError):
            validate_state(state, state["run_id"])
        state["status"] = "checking"
        validate_state(state, state["run_id"])
        state["inflight"]["groups"] = [456, 456]
        with self.assertRaises(ValueError):
            validate_state(state, state["run_id"])
