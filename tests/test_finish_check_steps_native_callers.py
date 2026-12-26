"""Finish decisions stay local. Only drift diagnostics need a native formatter."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_finish_check_steps as steps
from agent_finish_check_steps import (
    check_preflight_vibeguard,
    check_read_only_execution,
    check_request_intake,
    grill_me_requested,
    validate_grill_me_skill_evidence,
)
from support.native_probe_transport import NativeProbe, _process_environment

SPEC = importlib.util.spec_from_file_location("finish_probe_checks", SCRIPTS / "agent-finish-check.py")
assert SPEC and SPEC.loader
finish = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(finish)


class FinishCheckStepsNativeCallersTest(unittest.TestCase):
    def setUp(self):
        guard = patch.object(NativeProbe, "request", side_effect=AssertionError("unexpected finish probe"))
        guard.start()
        self.addCleanup(guard.stop)

    def _evaluate(self, route, intake, evidence, ledger, binding):
        failures = []
        with (
            patch.object(finish, "_validated_gate_evidence", return_value=(evidence, ledger)),
            patch.object(finish, "canonical_skill_ids", return_value=set()),
            patch.object(finish, "check_required_gates", return_value=(route["gates"], [], [])),
            patch.object(steps, "read_execution_capsule", return_value={}),
            patch.object(steps, "read_preflight", return_value={}),
            patch.object(steps, "_current_execution_capsule_binding", return_value=binding),
            patch.object(steps, "_current_preflight_snapshot_binding", return_value=None),
        ):
            _, _, signals, _, missed, policy, required = finish._evaluate_route_gates(
                route=route, project=ROOT, rules=ROOT, evidence_path=ROOT / "preflight.json",
                preflight={"request_intake": intake}, delegation_plan=None, failures=failures,
            )
        return signals, missed, policy, required, failures

    def test_binding_failures_precede_intake_failures_without_probes(self):
        route = {"gates": ["tests", "review", "review"], "command": "feature",
                 "request_classified": True, "request_classification": {"grill_me": True}}
        signals, missed, policy, required, failures = self._evaluate(
            route, {}, {"tests": "passed", "review": "passed"},
            {"capsule_bindings": {"tests": "old"}}, "current",
        )
        self.assertEqual(["request intake", "grill-me"], missed)
        self.assertIs(required, True)
        self.assertEqual([f"gate evidence for {g} is not bound to the current execution capsule"
                          for g in ("tests", "review")], policy)
        self.assertEqual(policy, failures[:2])
        self.assertEqual("--request-classified used without classification evidence", failures[2])
        self.assertIn("Grill-Me protocol", failures[-1])
        self.assertEqual(["execution capsule", "execution capsule"], [s["gate"] for s in signals[:2]])
        self.assertEqual("request intake", signals[2]["gate"])
        self.assertEqual("grill-me", signals[-1]["gate"])

    def test_only_completed_gates_require_current_string_bindings(self):
        route = {"gates": ["tests", "review", "absent", "review", "commit"]}
        evidence = {"tests": "passed", "review": "ok", "commit": "ok"}
        ledger = {"capsule_bindings": {"tests": False, "review": "current"}}
        _, _, policy, _, failures = self._evaluate(route, {}, evidence, ledger, "current")
        self.assertEqual([f"gate evidence for {gate} is not bound to the current execution capsule"
                          for gate in ("tests", "commit")], failures)
        self.assertEqual(failures, policy)

    def test_empty_or_missing_binding_still_checks_intake(self):
        for gates, binding in ((["tests"], "current"), ([], "current"), (["tests"], None)):
            signals, missed, policy, required, failures = self._evaluate(
                {"gates": gates}, {"request": "please grill me"}, {}, {}, binding,
            )
            self.assertIs(required, True)
            self.assertEqual(["grill-me"], missed)
            self.assertEqual(int(binding is None), len(policy))
            self.assertEqual(policy, failures[:-1])
            self.assertEqual("grill-me", signals[-1]["gate"])

    def test_invalid_source_docs_cannot_be_cleared_by_intake(self):
        route = {"gates": [steps.SOURCE_DOCS_GATE]}
        with patch.object(steps, "documented_required_doc_updates", return_value={}), \
                patch.object(steps, "validate_source_docs_binding", return_value=["stale"]) as validate:
            signals, _, policy, _, failures = self._evaluate(route, {}, {}, {}, "current")
        validate.assert_called_once_with({}, project=ROOT, rules=ROOT, evidence_path=ROOT / "preflight.json",
                                         route=route, documented_updates={})
        self.assertEqual(["stale"], failures)
        self.assertEqual(failures, policy)
        self.assertEqual("execution capsule", signals[0]["gate"])

    def test_intake_requires_classification_and_grill_evidence(self):
        for intake, classification, gate in (
            ({}, {}, "request intake"),
            ({"classification_evidence": "unresolved blockers"}, {}, "request intake"),
            ({"classification_evidence": "clear-scoped"}, {"question_drill": True}, "grill-me"),
        ):
            signals, missed, failures = [], [], []
            check_request_intake({"command": "feature", "request_classified": True},
                                 intake, classification, {}, signals, missed, failures)
            self.assertIn(gate, missed)
            self.assertTrue(failures)

    def test_intake_uses_first_applicable_evidence(self):
        intake = {"request": "그릴미\x1e해주세요", "classification_evidence": "clear-scoped"}
        proof = "ran grill-me session and resolved blockers"
        for first, second, success in ((proof, "questions only", True), ("questions only", proof, False)):
            gates = {"grill-me": second, "grill-me if needed": first}
            signals, missed, failures = [], [], []
            self.assertIs(check_request_intake({}, intake, {}, gates, signals, missed, failures), True)
            if success:
                self.assertEqual(([], []), (missed, failures))
                self.assertEqual([{"gate": "grill-me", "signal": "SUCCESS", "status": "executed",
                                   "evidence": f"grill-me if needed: {proof}"}], signals)
            else:
                self.assertEqual(["grill-me"], missed)
                self.assertIn("Grill-Me evidence", failures[0])
                self.assertEqual("FAIL", signals[0]["signal"])
        self.assertFalse(check_request_intake({}, {}, {}, {"ask blockers": "unused"}, [], [], []))

    def test_preflight_evaluates_first_failure_only(self):
        ready = {"overall": {"status": "Ready"}, "returncode": 0}
        for audit, reason in (({}, "missing"), (dict(ready, skipped=True, returncode=1), "skipped"),
                              (dict(ready, returncode=1), "audit failed"),
                              (dict(ready, returncode=False), "audit failed"),
                              (dict(ready, overall={"status": "unknown"}), "could not be parsed")):
            failures = []
            check_preflight_vibeguard({"vibeguard": audit}, failures)
            self.assertEqual(1, len(failures))
            self.assertIn(reason, failures[0])
        failures = []
        check_preflight_vibeguard({"vibeguard": ready}, failures)
        check_preflight_vibeguard({"vibeguard": dict(ready, skipped=True)}, failures, read_only=True)
        self.assertEqual([], failures)

    def test_no_drift_needs_no_diagnostic(self):
        state = {"head": "abc", "worktree_fingerprint": "a" * 64, "worktree_signature": "b" * 64}
        preflight = {"rules": str(ROOT), "read_only_execution_state": {"project": state, "rules": state}}
        failures = []
        check_read_only_execution(preflight, ROOT, failures, read_only=True, state_reader=lambda p, r: (state, state))
        self.assertEqual([], failures)

    def test_drift_formatter_is_isolated_and_cannot_suppress_failures(self):
        op = "finish-readonly-and-vibeguard"
        with patch.dict("os.environ", {"HOME": "/tmp", "UNRELATED": "synthetic"}, clear=True):
            self.assertNotIn("UNRELATED", _process_environment("--completion-probe", op))
        state = {"head": "abc", "worktree_fingerprint": "a" * 64, "worktree_signature": "b" * 64}
        preflight = {"rules": str(ROOT / "docs"), "read_only_execution_state": {"project": state, "rules": state}}
        valid = [f"read-only execution was declared but the {root} root changed after start; detail"
                 for root in ("project", "rules")]
        for messages in ([], ["wrong root"], valid[:1], valid[::-1], valid):
            failures = []
            with patch.object(NativeProbe, "request", return_value={"failures": messages}) as probe:
                check_read_only_execution(preflight, ROOT, failures, read_only=True,
                    state_reader=lambda p, r: (dict(state, head="new"), dict(state, worktree_fingerprint="c" * 64)))
            self.assertEqual(("--completion-probe", op), probe.call_args.args[:2])
            self.assertEqual(2, len(failures))
            self.assertIn("project root", failures[0])
            self.assertIn("rules root", failures[1])
            self.assertEqual(messages == valid, failures == valid)

    def test_grill_me_helpers_run_locally(self):
        for text in ("please grill me", "use\x1fthe\x1dgrill-me", "그릴미\x1e해주세요", "grillme please",
                     "ask me questions", "HELP DEFINE REQUIREMENTS", "question drill", "question_drill: true"):
            self.assertTrue(grill_me_requested(text), text)
        self.assertFalse(grill_me_requested("mygrill me"))
        self.assertTrue(validate_grill_me_skill_evidence("questions only"))
        self.assertEqual([], validate_grill_me_skill_evidence("ran grill-me skill session and resolved blockers"))


if __name__ == "__main__":
    unittest.main()
