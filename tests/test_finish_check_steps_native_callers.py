"""Focused native-probe caller tests for agent_finish_check_steps."""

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
    def _evaluate(self, route, intake, evidence, ledger, binding, reply):
        failures = []
        with (
            patch.object(finish, "_validated_gate_evidence", return_value=(evidence, ledger)),
            patch.object(finish, "canonical_skill_ids", return_value=set()),
            patch.object(finish, "check_required_gates", return_value=(route["gates"], [], [])),
            patch.object(steps, "read_execution_capsule", return_value={}),
            patch.object(steps, "read_preflight", return_value={}),
            patch.object(steps, "_current_execution_capsule_binding", return_value=binding),
            patch.object(steps, "_current_preflight_snapshot_binding", return_value=None),
            patch.object(NativeProbe, "request", return_value=reply) as probe,
        ):
            _, _, signals, _, missed, policy, required = finish._evaluate_route_gates(
                route=route, project=ROOT, rules=ROOT, evidence_path=ROOT / "preflight.json",
                preflight={"request_intake": intake}, delegation_plan=None, failures=failures,
            )
        probe.assert_called_once()
        return probe.call_args.args, (signals, missed, policy, required, failures)

    def test_combined_probe_preserves_binding_and_intake_failures_in_order(self):
        route = {"gates": ["tests", "review", "review"], "command": "feature",
                 "request_classified": True, "request_classification": {"grill_me": True}}
        cleared = {"grill_me_required": False, "signals": [], "missed_gates": [], "failures": []}
        for reply in (None, {}, {"mismatches": []}, {"mismatches": [0, 1], "intake": []},
                      {"mismatches": [1, 0], "intake": cleared}, {"mismatches": [False, 1]}):
            args, (signals, missed, policy, required, failures) = self._evaluate(
                route, {}, {"tests": "private", "review": "private"},
                {"capsule_bindings": {"tests": "old"}}, "current", reply,
            )
            self.assertEqual("finish-gate-bindings-check", args[1])
            self.assertEqual(["old", None], args[2]["completed_bindings"])
            self.assertNotIn("private", repr(args))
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

    def test_combined_probe_validates_strict_boolean_and_limits_private_evidence(self):
        proof = "ran grill-me session and resolved blockers"
        route = {"gates": ["tests"], "request_classification": {"grill_me": True, "notes": "private"}}
        signal = {"gate": "grill-me", "signal": "SUCCESS", "status": "executed",
                  "evidence": f"grill-me: {proof}"}
        for flag in (True, 1):
            reply = {"grill_me_required": flag, "signals": [signal], "missed_gates": [], "failures": []}
            args, (signals, missed, policy, required, failures) = self._evaluate(
                route, {}, {"tests": "private", "ask blockers": "private", "grill-me": proof},
                {"capsule_bindings": {"tests": "current"}}, "current", {"mismatches": [], "intake": reply},
            )
            self.assertEqual("finish-gate-bindings-check", args[1])
            self.assertEqual({"grill-me": proof}, args[2]["intake"]["gate_evidence"])
            self.assertNotIn("private", repr(args))
            self.assertEqual(([signal], [], [], []), (signals, missed, policy, failures))
            self.assertIs(required, True)
            self.assertEqual(flag is True, signals[0] is signal)

    def test_empty_completed_set_batches_and_missing_binding_uses_one_intake_probe(self):
        for gates, binding, combined in ((["tests"], "current", True), ([], "current", False),
                                         (["tests"], None, False)):
            args, (signals, missed, policy, required, failures) = self._evaluate(
                {"gates": gates}, {}, {}, {}, binding, None,
            )
            if combined:
                self.assertEqual("finish-gate-bindings-check", args[1])
                self.assertEqual([], args[2]["completed_bindings"])
            else:
                self.assertEqual("finish-request-intake-check", args[1])
            self.assertIs(required, False)
            self.assertEqual([], missed)
            self.assertEqual(policy, failures)
            self.assertEqual(int(binding is None), len(signals))

    def test_invalid_source_docs_cannot_be_cleared_by_combining_intake(self):
        route = {"gates": [steps.SOURCE_DOCS_GATE]}
        with patch.object(steps, "documented_required_doc_updates", return_value={}), \
                patch.object(steps, "validate_source_docs_binding", return_value=["stale"]) as validate:
            args, (signals, _, policy, _, failures) = self._evaluate(
                route, {}, {}, {}, "current", {"mismatches": []},
            )
        validate.assert_called_once_with({}, project=ROOT, rules=ROOT, evidence_path=ROOT / "preflight.json",
                                         route=route, documented_updates={})
        self.assertEqual("finish-request-intake-check", args[1])
        self.assertEqual(["stale"], failures)
        self.assertEqual(failures, policy)
        self.assertEqual("execution capsule", signals[0]["gate"])

    def test_capsule_binding_checks_reject_omitted_and_reordered_failures(self):
        route = {"gates": ["tests", "review", "absent", "review", "commit"]}
        evidence = {"tests": "private", "review": "ok", "commit": "ok"}
        ledger = {"capsule_bindings": {"tests": "old", "review": "current"}}
        with patch.object(steps, "read_execution_capsule", return_value={}), \
                patch.object(steps, "read_preflight", return_value={}), \
                patch.object(steps, "_current_execution_capsule_binding", return_value="current"), \
                patch.object(steps, "_current_preflight_snapshot_binding", return_value=None), \
                patch.object(NativeProbe, "request") as probe:
            for reply in ({"failures": []}, None, *({"mismatches": values} for values in
                          ([0, 2], [], [False, 2], [2, 0], [0], [1], [0, 2, 3]))):
                probe.return_value = reply
                self.assertEqual([
                    f"gate evidence for {gate} is not bound to the current execution capsule"
                    for gate in ("tests", "commit")
                ], steps.route_gate_capsule_binding_failures(
                    route, ROOT, ROOT, ROOT / "preflight.json", evidence, ledger))
                self.assertEqual({"completed_bindings": ["old", "current", None],
                                  "expected_binding": "current"}, probe.call_args.args[2])

    def test_rejected_review_reconciles_duplicates_and_keeps_private_rows_local(self):
        gate = "review hook"
        other = {"gate": "tests", "signal": "SUCCESS", "evidence": "private"}
        signals = [{"gate": gate, "signal": "SUCCESS"}, other, {"gate": gate}]
        missed = []
        replacement = {"gate": gate, "signal": "FAIL", "status": "failed"}
        reply = {"keep": [False, True, False], "replacement": replacement}
        with (
            patch.object(finish, "enforce_review_hook_attestation",
                         side_effect=lambda **kw: kw["gate_evidence"].pop(gate)),
            patch.object(NativeProbe, "request", return_value=reply) as probe,
        ):
            finish._revalidate_review_attestation_after_final_checks(
                {}, ROOT, ROOT, ROOT, {gate: "private"}, {}, missed, signals, []
            )
        probe.assert_called_once_with("--completion-probe", "finish-reconcile-signals", {
            "target": gate, "gates": [gate, "other", gate],
        })
        self.assertEqual([gate], missed)
        self.assertIs(other, signals[0])
        self.assertEqual([other, {**replacement, "evidence":
            "review attestation no longer matched after the final checks"}], signals)

    def test_memory_reconciliation_preserves_failures_on_decline_or_forgery(self):
        gate = "retrospective check"
        replacement = {"gate": gate, "signal": "FAIL", "status": "failed"}
        valid = {"keep": [True, False], "replacement": replacement}
        other = {"gate": "review hook", "signal": "FAIL"}
        for reply in (
            valid, None, {}, {**valid, "keep": [False, True]}, {**valid, "keep": []},
            {**valid, "keep": [False, False]},
            {**valid, "replacement": {**replacement, "signal": "SUCCESS"}},
        ):
            signals = [other, {"gate": gate, "signal": "SUCCESS"}]
            failures, policy = ["stale"], []
            with (
                self.subTest(reply=reply),
                patch.object(steps, "project_memory_closeout_failures", return_value=["stale", "missing"]),
                patch.object(NativeProbe, "request", return_value=reply) as probe,
            ):
                steps.revalidate_project_memory_closeout({}, ROOT, {}, signals, failures, policy)
            probe.assert_called_once_with("--completion-probe", "finish-reconcile-signals", {
                "target": gate, "gates": ["review hook", gate],
            })
            self.assertEqual(["stale", "missing"], failures)
            self.assertEqual(failures, policy)
            self.assertEqual([other, {**replacement, "evidence": "stale; missing"}], signals)

    def test_fresh_gates_do_not_probe_for_reconciliation(self):
        with (
            patch.object(steps, "project_memory_closeout_failures", return_value=[]),
            patch.object(finish, "enforce_review_hook_attestation"),
            patch.object(NativeProbe, "request") as probe,
        ):
            steps.revalidate_project_memory_closeout({}, ROOT, {}, [], [], [])
            finish._revalidate_review_attestation_after_final_checks(
                {}, ROOT, ROOT, ROOT, {"review hook": "valid"}, {}, [], [], []
            )
            probe.assert_not_called()

    def test_transport_isolates_check_step_probes(self) -> None:
        for op in (
            "finish-request-intake-check",
            "finish-grill-me-check",
            "finish-readonly-and-vibeguard",
            "finish-reconcile-signals",
            "finish-gate-bindings-check",
        ):
            with patch.dict("os.environ", {"HOME": "/tmp", "OPENROUTER_API_KEY": "secret"}, clear=True):
                env = _process_environment("--completion-probe", op)
            self.assertIsNotNone(env)
            self.assertNotIn("OPENROUTER_API_KEY", env or {})

    def test_check_request_intake_uses_native_batch_and_falls_back(self) -> None:
        route = {"command": "feature", "request_classified": True}
        reply = {
            "grill_me_required": True,
            "signals": [{"gate": "grill-me", "signal": "FAIL", "status": "missed",
                         "evidence": "request classification required the Grill-Me protocol but no Grill-Me evidence was provided"}],
            "missed_gates": ["grill-me"],
            "failures": ["Grill-Me protocol was required by request classification but no Grill-Me gate evidence was provided"],
        }
        signals, missed, failures = [], [], []
        with patch.object(NativeProbe, "request", return_value=reply) as probe:
            required = check_request_intake(route, {"classification_evidence": "clear-scoped"},
                                            {"grill_me": True}, {}, signals, missed, failures)
            self.assertIsNone(probe.call_args.args[2]["block_reason"])
            self.assertEqual("finish-request-intake-check", probe.call_args.args[1])
        self.assertTrue(required)
        self.assertEqual(["grill-me"], missed)
        self.assertEqual(reply["failures"], failures)
        self.assertIs(reply["signals"][0], signals[0])

        for malformed in (None, {}, {"grill_me_required": "yes", "signals": [], "missed_gates": [], "failures": []}):
            signals, missed, failures = [], [], []
            with patch.object(NativeProbe, "request", return_value=malformed):
                check_request_intake(route, {}, {}, {}, signals, missed, failures)
            self.assertIn("--request-classified used without classification evidence", failures)

    def test_intake_cannot_drop_required_classification_or_grill_failures(self):
        reply = {"grill_me_required": False, "signals": [], "missed_gates": [], "failures": []}
        for intake, classification, gate in (
            ({}, {}, "request intake"),
            ({"classification_evidence": "unresolved blockers"}, {}, "request intake"),
            ({"classification_evidence": "clear-scoped"}, {"question_drill": True}, "grill-me"),
        ):
            signals, missed, failures = [], [], []
            with patch.object(NativeProbe, "request", return_value=reply):
                check_request_intake({"command": "feature", "request_classified": True},
                                     intake, classification, {}, signals, missed, failures)
            self.assertIn(gate, missed)
            self.assertTrue(failures)

    def test_intake_sends_only_first_applicable_evidence_and_rejects_false_success(self):
        intake = {"request": "그릴미\x1e해주세요", "classification_evidence": "clear-scoped"}
        gate = "grill-me if needed"
        proof = "ran grill-me session and resolved blockers"
        success = {"grill_me_required": True, "missed_gates": [], "failures": [], "signals": [
            {"gate": "grill-me", "signal": "SUCCESS", "status": "executed", "evidence": f"{gate}: {proof}"}]}
        omitted = dict(success, grill_me_required=False, signals=[])
        for answer in (success, omitted, None, {}, dict(success, signals=[]), dict(success, grill_me_required=1)):
            for evidence in (proof, "questions only"):
                with self.subTest(reply=answer, evidence=evidence), patch.object(
                    NativeProbe, "request", return_value=answer
                ) as probe:
                    signals, missed, failures = [], [], []
                    required = check_request_intake(
                        {}, intake, {"notes": "private"}, {"review": "private" * 200000,
                        "grill-me": "private", gate: evidence}, signals, missed, failures)
                    self.assertIs(required, True)
                    self.assertEqual(1, probe.call_count)
                    request = probe.call_args.args[2]
                    self.assertEqual({gate: evidence}, request["gate_evidence"])
                    self.assertNotIn("private", repr(request))
                    self.assertEqual(1, repr(request).count("clear-scoped"))
                    if evidence == proof:
                        self.assertEqual(success["signals"], signals)
                        self.assertEqual(([], []), (missed, failures))
                    else:
                        self.assertEqual(["grill-me"], missed)
                        self.assertIn("Grill-Me evidence", failures[0])
                        self.assertEqual("FAIL", signals[0]["signal"])

    def test_intake_declines_spurious_drill_and_omits_unneeded_evidence(self):
        reply = {"grill_me_required": True, "missed_gates": [], "signals": [], "failures": []}
        with patch.object(NativeProbe, "request", return_value=reply) as probe:
            self.assertFalse(check_request_intake({}, {}, {}, {"ask blockers": "private"}, [], [], []))
            self.assertEqual({}, probe.call_args.args[2]["gate_evidence"])
            probe.assert_called_once()

    def test_preflight_vibeguard_and_readonly_use_native_and_fall_back(self) -> None:
        failures: list[str] = []
        with patch.object(NativeProbe, "request", return_value={"failures": ["native vg"]}) as probe:
            check_preflight_vibeguard({"vibeguard": {"overall": {"status": "Ready"}, "returncode": 0}}, failures)
            self.assertEqual("finish-readonly-and-vibeguard", probe.call_args.args[1])
        self.assertEqual([], failures)

        digest = "a" * 64
        state = {"head": "abc", "worktree_fingerprint": digest, "worktree_signature": digest}
        preflight = {"rules": str(ROOT), "read_only_execution_state": {"project": state, "rules": state}}
        failures = []
        with patch.object(NativeProbe, "request", return_value={"failures": ["native drift"]}) as probe:
            check_read_only_execution(preflight, ROOT, failures, read_only=True, state_reader=lambda p, r: (state, state))
            self.assertEqual("finish-readonly-and-vibeguard", probe.call_args.args[1])
        self.assertEqual([], failures)

        failures = []
        with patch.object(NativeProbe, "request", return_value=None):
            check_preflight_vibeguard({}, failures)
        self.assertEqual(["preflight evidence is missing VibeGuard result"], failures)

    def test_empty_native_result_cannot_suppress_audit_or_workspace_failures(self):
        ready = {"overall": {"status": "Ready"}, "returncode": 0, "log": "private"}
        for audit, reason in (({}, "missing"), (dict(ready, skipped=True), "skipped"),
                              (dict(ready, returncode=1), "audit failed"),
                              (dict(ready, returncode=False), "audit failed"),
                              (dict(ready, overall={"status": "unknown"}), "could not be parsed")):
            for reply in ({"failures": []}, {"issue": None}, {"issue": False}, {"issue": 9}, None):
                failures = []
                with patch.object(NativeProbe, "request", return_value=reply) as probe:
                    check_preflight_vibeguard({"vibeguard": audit}, failures)
                    self.assertNotIn("private", repr(probe.call_args))
                self.assertIn(reason, failures[0])
        state = {"head": "abc", "worktree_fingerprint": "a" * 64, "worktree_signature": "b" * 64}
        preflight = {"rules": str(ROOT / "docs"), "read_only_execution_state": {"project": state, "rules": state}}
        for messages in ([], ["wrong root"], ["read-only execution was declared but the project root changed after start; stale"]):
            failures = []
            with patch.object(NativeProbe, "request", return_value={"failures": messages}):
                check_read_only_execution(preflight, ROOT, failures, read_only=True,
                    state_reader=lambda p, r: (dict(state, head="new"), dict(state, worktree_fingerprint="c" * 64)))
            self.assertEqual(2, len(failures))
            self.assertIn("project root", failures[0])
            self.assertIn("rules root", failures[1])

    def test_grill_me_helpers_use_native_and_fall_back(self) -> None:
        with patch.object(NativeProbe, "request", return_value={"requested": True}) as probe:
            self.assertTrue(grill_me_requested("please grill me"))
            self.assertFalse(grill_me_requested("plain request"))
            self.assertEqual("finish-grill-me-check", probe.call_args.args[1])
        with patch.object(NativeProbe, "request", return_value={"failures": ["native grill"]}) as probe:
            self.assertEqual([], validate_grill_me_skill_evidence("grill-me session completed"))
            self.assertEqual("finish-grill-me-check", probe.call_args.args[1])
        with patch.object(NativeProbe, "request", return_value={"requested": "bad"}):
            self.assertTrue(grill_me_requested("please grill me on this"))
        with patch.object(NativeProbe, "request", return_value={"requested": False}):
            self.assertTrue(grill_me_requested("use\x1fthe grillme"))
        with patch.object(NativeProbe, "request", return_value={"failures": []}):
            self.assertTrue(validate_grill_me_skill_evidence("questions only"))
        with patch.object(NativeProbe, "request", return_value={"failures": [1]}):
            self.assertEqual([], validate_grill_me_skill_evidence("ran grill-me skill session and resolved blockers"))


if __name__ == "__main__":
    unittest.main()
