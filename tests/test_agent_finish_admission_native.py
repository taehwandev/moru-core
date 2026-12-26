"""Unit tests for Unit #4 finish admission native dispatch, parity, and security fallbacks."""

from __future__ import annotations

from argparse import Namespace
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import agent_finish_check_steps as steps  # noqa: E402
from support import native_probe_transport  # noqa: E402
from workflow_effect_policy import ROUTE_MINIMUM_EFFECT  # noqa: E402


def _load_finish():
    spec = importlib.util.spec_from_file_location(
        "agent_finish_check_b7", ROOT / "scripts" / "agent-finish-check.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


finish = _load_finish()


def _ref_worker_boundary(payload: dict) -> dict:
    if payload["parent_readonly"] == "1":
        return {
            "ok": False,
            "error": "reusable worker capsule cannot run a finish check against parent evidence",
            "evidence": None,
        }
    expected = payload["expected_evidence"]
    actual = payload["actual_evidence"]
    if not expected:
        return {"ok": True, "error": "", "evidence": actual}
    if actual is not None and actual != expected:
        return {
            "ok": False,
            "error": "worker finish check must use the launcher-issued isolated evidence path",
            "evidence": None,
        }
    return {"ok": True, "error": "", "evidence": expected}


class FinishAdmissionPolicyNativeTests(unittest.TestCase):
    def test_required_signals_exact_replay_and_bounds(self):
        rows = [["SUCCESS", "executed"], ["FAIL", "missed"]]
        with mock.patch.object(steps.NativeProbe, "request") as probe:
            self.assertEqual(steps._required_signals([]), [])
            self.assertEqual(steps._required_signals([False] * 257), [rows[1]] * 257)
            probe.assert_not_called()
            probe.return_value = {"signals": rows}
            self.assertIs(steps._required_signals([True, False]), rows)
            for reply in (None, [], {"signals": True}, {"signals": rows[::-1]},
                          {"signals": rows[:1]}, {"signals": rows, "extra": True}):
                with self.subTest(reply=reply):
                    probe.return_value = reply
                    actual = steps._required_signals([True, False])
                    self.assertEqual(actual, rows)
                    self.assertIsNot(actual, rows)
            probe.side_effect = FileNotFoundError
            self.assertEqual(steps._required_signals([True, False]), rows)

    def test_forged_success_cannot_hide_missing_or_invalid_evidence(self):
        def validate(*args, missing, **kwargs):
            missing.append("review hook")
            return ["invalid tests"]

        signals, failures = [], []
        with (
            mock.patch.object(steps, "validate_gate_evidence", side_effect=validate),
            mock.patch.object(steps, "validate_delegation_plan_evidence", return_value=[]),
            mock.patch.object(steps.NativeProbe, "request", return_value={
                "signals": [["SUCCESS", "executed"]] * 2,
            }) as probe,
        ):
            steps.check_required_gates({"gates": ["tests", "review hook"]},
                                       {"tests": "private record"}, signals, failures)
        probe.assert_called_once_with("--completion-probe", "finish-required-signals", {"present": [True, False]})
        self.assertEqual([s["status"] for s in signals], ["executed", "missed", "failed"])
        self.assertEqual([s["evidence"] for s in signals], ["private record", "missing evidence", "invalid tests"])
        self.assertEqual(failures, ["missing required gate evidence: review hook", "invalid tests"])

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_new_finish_admission_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "UNRELATED": "drop"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "finish-drift-receipts",
                "finish-failure-plan",
                "finish-pending-verification",
                "finish-exempt-route",
                "finish-required-signals",
                "finish-worker-boundary",
                "finish-retrospective-decision",
                "finish-read-only-mode",
                "finish-no-change-exemption",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_drift_receipts_exact_order_and_fallback(self):
        size, digest = finish._DRIFT_PREFIXES
        failures = [size + "b", digest + "a", size + "a", "unrelated"]
        current = {"sha256": "new", "size_bytes": 0}
        lines = [
            "required-doc drift recovery for a: baseline_sha256=old final_sha256=new final_size_bytes=0",
            "required-doc drift recovery for b: baseline_sha256 unavailable (no trusted snapshot "
            "record for this document; a receipt cannot bind without one); current bytes are "
            "unreadable from the rules root, so compute final_sha256 and final_size_bytes "
            "from the document itself",
        ]
        for reply in (None, {"lines": lines}, {"lines": lines[::-1]}, {"lines": [False]},
                      {"lines": ["forged"]}, {"lines": lines, "extra": True}, []):
            with (
                self.subTest(reply=reply),
                mock.patch.object(finish, "required_doc_baseline_sha256", side_effect=["old", None]),
                mock.patch.object(finish, "_current_doc_record",
                                  side_effect=[dict(current, private="local"), None]),
                mock.patch.object(finish.NativeProbe, "request", return_value=reply) as probe,
            ):
                result = finish._required_doc_drift_recovery(
                    self.root, failures, evidence_path=self.root / "run", preflight={"private": "local"},
                )
                probe.assert_called_once_with("--completion-probe", "finish-drift-receipts", {
                    "documents": [
                        {"path": "a", "baseline": "old", "current": current},
                        {"path": "b", "baseline": None, "current": None},
                    ],
                })
                self.assertEqual(result.split("snapshot check; ")[-1], "; ".join(lines))

    def test_pending_verification_preserves_only_completed_test_evidence(self):
        message = "tests verification has 65 pending targets; run the next verification batch (first: a)"
        for count, batch in ((0, []), (65, ["a", "private"])):
            exact = {"withdraw": bool(count), "failure": message if count else None}
            for reply in (None, {}, exact, dict(exact, extra=True), dict(exact, failure="forged"),
                          {"withdraw": False, "failure": None}, {"withdraw": True, "failure": message},
                          {"withdraw": 1, "failure": None}, []):
                evidence = {"tests": "local", "review hook": "ok"}
                ledger = {"has_observed_test_attempt": True}
                failures = []
                with (
                    self.subTest(count=count, reply=reply),
                    mock.patch.object(finish, "merge_gate_evidence_from_ledger", return_value=(evidence, ledger)),
                    mock.patch.object(finish, "incomplete_gate_evidence_failures", return_value=[]),
                    mock.patch("agent_next_action.pending_observed_batch", return_value=(count, batch)),
                    mock.patch.object(finish, "enforce_review_hook_attestation"),
                    mock.patch.object(finish, "_no_change_test_exemption", return_value=False),
                    mock.patch("agent_observed_tests.enforce_observed_test_execution"),
                    mock.patch.object(finish.NativeProbe, "request", return_value=reply) as probe,
                ):
                    result, _ = finish._validated_gate_evidence(
                        route={}, project=self.root, rules=self.root,
                        evidence_path=self.root / "run", failures=failures,
                    )
                    probe.assert_called_once_with("--completion-probe", "finish-pending-verification",
                                                  {"count": count, "first": "a" if count else None})
                    self.assertEqual(result, {"review hook": "ok"} if count else
                                     {"tests": "local", "review hook": "ok"})
                    self.assertEqual(failures, [message] if count else [])

    def test_exempt_route_preserves_other_gates_and_requires_local_verification(self):
        gates = ["tests", "review hook", "tests", "docs", "docs"]
        remaining = ["review hook", "docs", "docs"]
        signal = {"gate": "tests", "signal": "SUCCESS", "status": "not applicable",
                  "evidence": "verified no-change review"}
        exact = {"gates": remaining, "signal": signal}
        for verified in (False, True):
            for reply in (None, exact, {}, dict(exact, gates=[]), dict(exact, gates=remaining[::-1]),
                          dict(exact, extra=True), dict(exact, signal=dict(signal, status="executed"))):
                route = {"gates": gates.copy(), "command": "build"}
                ledger = {"tests_not_applicable": verified, "private": "local"}
                with (
                    self.subTest(verified=verified, reply=reply),
                    mock.patch.object(finish, "_validated_gate_evidence", return_value=({}, ledger)),
                    mock.patch.object(finish, "canonical_skill_ids", return_value=[]),
                    mock.patch.object(finish, "check_required_gates", return_value=([], [], [])) as check,
                    mock.patch.object(finish, "check_request_intake", return_value=False) as intake,
                    mock.patch.object(finish.NativeProbe, "request", return_value=reply) as probe,
                ):
                    result = finish._evaluate_route_gates(
                        route=route, project=self.root, rules=self.root, evidence_path=self.root / "run",
                        preflight={}, delegation_plan=None, failures=[],
                    )
                    self.assertEqual(check.call_args.args[0], {
                        "command": "build", "gates": remaining if verified else gates,
                    })
                    self.assertEqual(result[2], [signal] if verified else [])
                    self.assertIs(intake.call_args.args[0], route)
                    self.assertEqual(route["gates"], gates)
                    if verified:
                        probe.assert_called_once_with("--completion-probe", "finish-exempt-route",
                                                      {"gates": gates, "tests_not_applicable": True})
                    else:
                        probe.assert_not_called()

    def test_worker_boundary_dispatches_native_and_rejects_forged_allow(self) -> None:
        worker_ev = self.root / "worker/preflight.json"
        other_ev = self.root / "other/preflight.json"
        cases = (
            ({}, None, "", None),
            ({"MORU_PARENT_EVIDENCE_READONLY": "1"}, None, "reusable worker capsule", None),
            ({"MORU_WORKER_EVIDENCE": str(worker_ev)}, other_ev, "isolated evidence path", other_ev),
            ({"MORU_WORKER_EVIDENCE": str(worker_ev)}, None, "", worker_ev),
            ({"MORU_WORKER_EVIDENCE": str(worker_ev)}, worker_ev, "", worker_ev),
        )
        for env, initial, expected_err, expected_ev in cases:
            with self.subTest(env=env, initial=initial):
                args = Namespace(evidence=initial)
                calls = []

                def fake_probe(protocol, operation, payload):
                    calls.append((protocol, operation, payload))
                    return _ref_worker_boundary(payload)

                with (
                    mock.patch.dict(os.environ, env, clear=True),
                    mock.patch.object(finish.NativeProbe, "request", side_effect=fake_probe),
                ):
                    err = finish._apply_worker_evidence_boundary(args)
                if expected_err:
                    self.assertIn(expected_err, err)
                else:
                    self.assertEqual("", err)
                    self.assertEqual(expected_ev, args.evidence)
                self.assertEqual([("--completion-probe", "finish-worker-boundary")], [c[:2] for c in calls])

        # Forged ok=True must never bypass parent readonly or mismatched worker evidence.
        for env, initial, needle in (
            ({"MORU_PARENT_EVIDENCE_READONLY": "1"}, None, "reusable worker capsule"),
            ({"MORU_WORKER_EVIDENCE": str(worker_ev)}, other_ev, "isolated evidence path"),
        ):
            with (
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch.object(
                    finish.NativeProbe, "request",
                    return_value={"ok": True, "error": "", "evidence": str(other_ev)},
                ),
            ):
                self.assertIn(needle, finish._apply_worker_evidence_boundary(Namespace(evidence=initial)))

    def test_retrospective_decision_dispatches_native_and_rejects_suppressed_retro_or_drift(self) -> None:
        analysis_drift = (
            "read-only execution was declared but the project root changed after start; "
            "the recorded worktree state no longer matches, so the analysis route is "
            "intrinsically read-only; wait for concurrent writers to settle, then rerun "
            "start and finish with refreshed workspace fingerprints"
        )
        scenarios = (
            (["review hook"], [], ["review hook attestation project worktree binding is stale", "missing required gate evidence: review hook"], False, True, []),
            ([], [], [analysis_drift], False, False, []),
            ([], [], ["execution capsule required doc hash changed: b.md", "execution capsule required doc size changed: a.md"], True, False, ["a.md", "b.md"]),
            (["tests"], [], ["missing required gate evidence: tests"], True, False, []),
            ([], [], [], False, False, []),
        )
        for missed, policy, fails, exp_retro, exp_stale, exp_drifted in scenarios:
            with self.subTest(fails=fails):
                calls = []
                working_fails = list(fails)

                def fake_probe(protocol, operation, payload):
                    calls.append((protocol, operation, payload))
                    return {
                        "retrospective_required": exp_retro,
                        "stale_review_only": exp_stale,
                        "drifted_required_docs": exp_drifted,
                    }

                with (
                    mock.patch.object(finish.NativeProbe, "request", side_effect=fake_probe),
                    mock.patch.object(finish, "write_retrospective_candidate", return_value={"created": False}),
                    mock.patch.object(finish, "_required_doc_drift_recovery", return_value="recovery-guidance"),
                ):
                    retro, _ = finish.process_failure_learning(
                        preflight={"agent_run_id": "run-1"},
                        missed_gates=missed,
                        gate_policy_failures=policy,
                        gate_signals=[],
                        failures=working_fails,
                        rules=ROOT,
                    )
                self.assertIs(exp_retro, retro)
                self.assertEqual(bool(exp_drifted), "recovery-guidance" in working_fails)
                self.assertEqual([("--completion-probe", "finish-retrospective-decision")], [c[:2] for c in calls])

        # Forged reply attempting to suppress retrospective_required or drop doc drift fails closed.
        forged = {"retrospective_required": False, "stale_review_only": False, "drifted_required_docs": []}
        fails = ["execution capsule required doc hash changed: a.md"]
        with (
            mock.patch.object(finish.NativeProbe, "request", return_value=forged),
            mock.patch.object(finish, "write_retrospective_candidate", return_value={"created": False}),
            mock.patch.object(finish, "_required_doc_drift_recovery", return_value="recovery-guidance"),
        ):
            retro, _ = finish.process_failure_learning(
                preflight={}, missed_gates=[], gate_policy_failures=[],
                gate_signals=[], failures=fails, rules=ROOT,
            )
        self.assertTrue(retro)
        self.assertIn("recovery-guidance", fails)

    def test_finish_read_only_mode_dispatches_native_and_blocks_forged_bypass(self) -> None:
        for command, floor in (*ROUTE_MINIMUM_EFFECT.items(), ("", "external_write"), ("unknown-route", "external_write")):
            for declared in (False, True):
                expected = declared or floor == "read"
                calls = []

                def fake_probe(protocol, operation, payload, *, _f=floor, _e=expected):
                    calls.append((protocol, operation, payload))
                    return {"route_minimum_effect": _f, "read_only": _e}

                with mock.patch.object(finish.NativeProbe, "request", side_effect=fake_probe):
                    actual = finish.effective_read_only(
                        {"execution_mode": {"read_only": declared}}, {"command": command},
                    )
                self.assertIs(expected, actual)
                self.assertEqual([("--completion-probe", "finish-read-only-mode")], [c[:2] for c in calls])

        # Forged reply cannot mark writable route read-only at finish.
        for bad in (
            {"route_minimum_effect": "read", "read_only": True},
            {"route_minimum_effect": "local_write", "read_only": True},
            {"route_minimum_effect": "local_write", "read_only": 1},
            None,
        ):
            with self.subTest(bad=bad), mock.patch.object(finish.NativeProbe, "request", return_value=bad):
                self.assertFalse(finish.effective_read_only({}, {"command": "bugfix"}))

    def test_no_change_exemption_dispatches_native_and_blocks_forged_exemption(self) -> None:
        route = {"gates": ["tests", "review hook"]}
        evidence = {"review hook": "ok"}
        valid_ledger = {
            "review_attestation": {"valid": True},
            "entry_fields": {"review hook": {"review_scope": "no-change"}},
        }
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return {"eligible": True}

        with (
            mock.patch.object(finish.NativeProbe, "request", side_effect=fake_probe),
            mock.patch("agent_hook_runtime.git_status", return_value=("", 0)),
            mock.patch("agent_review_hook._verified_no_change_scope", return_value=True) as verified,
        ):
            self.assertTrue(
                finish._no_change_test_exemption(route, self.root, self.root / "preflight.json", evidence, valid_ledger)
            )
        verified.assert_called_once()
        self.assertEqual([("--completion-probe", "finish-no-change-exemption")], [c[:2] for c in calls])

        # Forged eligible=True cannot exempt tests when attestation is invalid or scope is working-tree.
        for bad_ledger in (
            {"review_attestation": {"valid": False}, "entry_fields": {"review hook": {"review_scope": "no-change"}}},
            {"review_attestation": {"valid": True}, "entry_fields": {"review hook": {"review_scope": "working-tree"}}},
            {**valid_ledger, "has_observed_test_attempt": True},
            {**valid_ledger, "failed_gates": {"tests": "failed"}},
        ):
            with (
                self.subTest(bad_ledger=bad_ledger),
                mock.patch.object(finish.NativeProbe, "request", return_value={"eligible": True}),
                mock.patch("agent_review_hook._verified_no_change_scope", side_effect=AssertionError("must not exempt")),
            ):
                self.assertFalse(
                    finish._no_change_test_exemption(route, self.root, self.root / "preflight.json", evidence, bad_ledger)
                )


if __name__ == "__main__":
    unittest.main()
