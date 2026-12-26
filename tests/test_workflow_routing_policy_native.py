"""Unit tests for Unit #28 workflow routing policy native dispatch, parity, and fallback."""

from __future__ import annotations

from argparse import Namespace
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import workflow  # noqa: E402
import workflow_route as route  # noqa: E402
import workflow_intent_dual_run as dual_run  # noqa: E402
import workflow_request_decision as req_decision  # noqa: E402
from support import native_probe_transport  # noqa: E402


def _empty_flags(**overrides: bool) -> dict[str, object]:
    flags: dict[str, object] = {key: False for key in req_decision._DECISION_FLAG_KEYS}
    flags.update(overrides)
    return flags


def _reference_request_decision(flags_dict: dict[str, object]) -> dict[str, object]:
    copy_flags = dict(flags_dict)
    with mock.patch.object(req_decision.NativeProbe, "request", return_value=None):
        route, grill_me, response_mode, reason = req_decision.classification_decision(copy_flags)
    return {
        "route": route,
        "grill_me": grill_me,
        "response_mode": response_mode,
        "reason": reason,
        "clarity": copy_flags["clarity"],
        "effort": copy_flags["effort"],
    }


def _reference_auto_route(payload: dict) -> dict:
    recommended = payload["recommended_shape"]
    response_mode = payload["response_mode"]
    effort = payload["effort"] or "standard"
    explicit_request = payload["explicit_request"]
    prompt = payload["prompt"]
    valid = payload["valid_commands"]
    if recommended in valid:
        command = recommended
    elif response_mode == "answer_first":
        command = "analysis"
    else:
        command = "triage"
    set_request = command != "triage" and not explicit_request
    effective_request = explicit_request if explicit_request else (prompt if set_request else "")
    return {
        "command": command,
        "effort": effort,
        "effective_request": effective_request,
        "set_request": set_request,
    }


def _reference_route_flags(payload: dict) -> dict:
    action = payload["action"]
    advisory = payload["advisory"]
    classified = payload["request_classified"]
    has_evidence = payload["has_classification_evidence"]
    if action == "route" and advisory and classified:
        err = (
            "Route --advisory does not assert request intake, so it cannot be combined "
            "with --request-classified. Drop one of the two flags."
        )
    elif classified and not has_evidence:
        prefix = "Route" if action == "route" else "Dispatch"
        err = (
            f"{prefix} --request-classified requires --classification-evidence "
            "so request intake cannot be skipped silently."
        )
    else:
        err = ""
    return {"ok": err == "", "error": err}


class WorkflowRoutingPolicyNativeTests(unittest.TestCase):
    def test_review_gate_anchor_priority_and_exact_fallback(self):
        with (
            mock.patch.object(route, "SCOPE_CHANGE_LIFECYCLE_COMMANDS", set()),
            mock.patch.object(route, "REVIEW_HOOK_REQUIRED_COMMANDS", {"task"}),
            mock.patch.object(route, "add_automatic_gates") as automatic,
            mock.patch.object(route.NativeProbe, "request") as probe,
        ):
            for gates, index in [
                (["report", "handoff", "commit readiness", "retrospective check"], 3),
                (["handoff", "commit readiness"], 1),
                (["report", "handoff", "handoff"], 1),
                (["report"], 0), (["tests"], 1), ([], 0),
            ]:
                expected = gates[:index] + ["review hook"] + gates[index:]
                automatic.side_effect = lambda *_: gates.copy()
                probe.return_value = {"gates": expected}
                self.assertIs(route.route_gates("task"), expected)
                probe.assert_called_with("--completion-probe", "workflow-review-gates", {"gates": gates})
                for reply in (None, {"gates": gates}, {"gates": False}, {"gates": expected, "extra": True},
                              {"gates": ["review hook", *gates, "review hook"]}, [expected]):
                    probe.return_value = reply
                    result = route.route_gates("task")
                    self.assertEqual(result, expected)
                    self.assertIsNot(result, expected)
            automatic.side_effect = None
            automatic.return_value = ["tests"]
            probe.side_effect = FileNotFoundError
            self.assertEqual(route.route_gates("task"), ["tests", "review hook"])
            probe.reset_mock()
            automatic.return_value = ["review hook"]
            self.assertEqual(route.route_gates("task"), ["review hook"])
            automatic.return_value = ["report"]
            self.assertEqual(route.route_gates("analysis"), ["report"])
            probe.assert_not_called()

    def test_new_workflow_probe_operations_drop_ambient_credentials(self) -> None:
        env = {"HOME": "/tmp/home", "OPENROUTER_API_KEY": "secret", "UNRELATED": "drop"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "workflow-review-gates",
                "workflow-request-decision",
                "workflow-auto-route",
                "workflow-route-flags",
                "workflow-effect-ranks",
                "workflow-dual-run-compare",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_request_decision_dispatches_native_and_preserves_in_place_clarity_effort(self) -> None:
        scenarios = (
            {"has_direct_question": True},
            {"has_direct_question": True, "has_broad": True},
            {"has_risky": True},
            {"asks_drill": True, "has_broad": True},
            {"has_branch_cleanup_action": True, "has_risky": True},
            {"has_review_action": True, "has_risky": True},
            {"has_commit_action": True, "commit_release_substep": True},
            {"has_release_action": True, "has_release_scope": True},
            {"has_workflow_setup_action": True},
            {"has_ui_feature_action": True},
            {"has_broad": True},
            {"has_refactor_action": True},
            {"has_test_action": True},
            {"has_exact": True},
            {"has_scoped": True},
            {"has_inspection": True},
            {"has_inspection": True, "has_mutation_request": True},
            {"has_follow_up_approval": True},
            {"has_vague": True},
            {},
        )
        for overrides in scenarios:
            with self.subTest(overrides=overrides):
                flags = _empty_flags(**overrides)
                expected = _reference_request_decision(flags)
                calls = []

                def fake_request(protocol, operation, payload):
                    calls.append((protocol, operation, payload))
                    return expected

                with (
                    mock.patch.object(req_decision.NativeProbe, "request", side_effect=fake_request),
                    mock.patch.object(
                        req_decision, "_intake_gate_decision",
                        side_effect=AssertionError("unexpected Python fallback"),
                    ),
                ):
                    result = req_decision.classification_decision(flags)
                self.assertEqual(
                    (expected["route"], expected["grill_me"], expected["response_mode"], expected["reason"]),
                    result,
                )
                self.assertEqual(expected["clarity"], flags["clarity"])
                self.assertEqual(expected["effort"], flags["effort"])
                self.assertEqual(1, len(calls))
                self.assertEqual(("--completion-probe", "workflow-request-decision"), calls[0][:2])
                self.assertEqual(set(req_decision._DECISION_FLAG_KEYS), set(calls[0][2]["flags"]))

    def test_request_decision_rejects_malformed_native_replies_and_falls_back(self) -> None:
        flags = _empty_flags(has_review_action=True)
        expected = _reference_request_decision(flags)
        for bad in (
            None,
            {},
            {**expected, "grill_me": 1},
            {**expected, "response_mode": "invalid"},
            {**expected, "effort": "extreme"},
            {**expected, "route": ""},
            {**expected, "extra": True},
        ):
            with self.subTest(bad=bad), mock.patch.object(
                req_decision.NativeProbe, "request", return_value=bad,
            ):
                copy_flags = dict(flags)
                result = req_decision.classification_decision(copy_flags)
                self.assertEqual(
                    (expected["route"], expected["grill_me"], expected["response_mode"], expected["reason"]),
                    result,
                )
                self.assertEqual(expected["clarity"], copy_flags["clarity"])
                self.assertEqual(expected["effort"], copy_flags["effort"])

    def test_auto_route_dispatches_native_and_handles_declines_and_malformed_replies(self) -> None:
        for shape, mode, effort, explicit, prompt, expected_cmd, expected_req in (
            ("review", "prepare_intent", "quick", "", "Review diff", "review", "Review diff"),
            ("none", "answer_first", "", "", "What does this do?", "analysis", "What does this do?"),
            ("unknown", "clarify_first", "standard", "", "do something", "triage", ""),
            ("review", "prepare_intent", "standard", "Explicit req", "Stale hook prompt", "review", "Explicit req"),
        ):
            with self.subTest(shape=shape, mode=mode, explicit=explicit):
                args = Namespace(
                    command="auto", request=explicit, continuation_scope="",
                    _hook_payload_text=json.dumps({"prompt": prompt}),
                )
                calls = []

                def fake_probe(protocol, operation, payload):
                    calls.append((protocol, operation, payload))
                    return _reference_auto_route(payload)

                with (
                    mock.patch.object(workflow, "classify_request", return_value={
                        "route_shape": shape, "response_mode": mode, "effort": effort,
                    }),
                    mock.patch.object(workflow.NativeProbe, "request", side_effect=fake_probe),
                ):
                    workflow._resolve_auto_command(args)
                self.assertEqual(expected_cmd, args.command)
                self.assertEqual(expected_req, args.request)
                self.assertEqual({"effort": effort or "standard"}, args._auto_intake_advice)
                self.assertEqual(1, len(calls))
                self.assertEqual(("--completion-probe", "workflow-auto-route"), calls[0][:2])

        # Forged unknown command or malformed reply falls back cleanly to Python.
        for bad in (
            None,
            {},
            {"command": "injected-route", "effort": "quick", "effective_request": "x", "set_request": True},
            {"command": "review", "effort": "", "effective_request": "x", "set_request": True},
            {"command": "review", "effort": "quick", "effective_request": "x", "set_request": 1},
        ):
            with self.subTest(bad=bad):
                args = Namespace(command="auto", request="Review diff", continuation_scope="")
                with (
                    mock.patch.object(workflow, "classify_request", return_value={
                        "route_shape": "review", "response_mode": "prepare_intent", "effort": "standard",
                    }),
                    mock.patch.object(workflow.NativeProbe, "request", return_value=bad),
                ):
                    workflow._resolve_auto_command(args)
                self.assertEqual("review", args.command)
                self.assertEqual({"effort": "standard"}, args._auto_intake_advice)

    def test_route_flags_native_dispatch_and_fail_closed_guard(self) -> None:
        for action, advisory, classified, has_evidence, should_fail in (
            ("route", True, True, True, True),
            ("route", False, True, False, True),
            ("dispatch", False, True, False, True),
            ("route", False, True, True, False),
            ("dispatch", False, False, False, False),
        ):
            with self.subTest(action=action, advisory=advisory, classified=classified, has_evidence=has_evidence):
                calls = []

                def fake_probe(protocol, operation, payload):
                    calls.append((protocol, operation, payload))
                    return _reference_route_flags(payload)

                with mock.patch.object(workflow.NativeProbe, "request", side_effect=fake_probe):
                    err = workflow._route_flag_error(
                        action, advisory=advisory, request_classified=classified, has_evidence=has_evidence,
                    )
                self.assertEqual(should_fail, bool(err))
                self.assertEqual(1, len(calls))
                self.assertEqual(("--completion-probe", "workflow-route-flags"), calls[0][:2])

        # Forged ok=True must never bypass a mandatory flag failure.
        with mock.patch.object(workflow.NativeProbe, "request", return_value={"ok": True, "error": ""}):
            err = workflow._route_flag_error("route", advisory=True, request_classified=True, has_evidence=True)
            self.assertIn("--advisory", err)
            err_dispatch = workflow._route_flag_error(
                "dispatch", advisory=False, request_classified=True, has_evidence=False,
            )
            self.assertIn("Dispatch --request-classified", err_dispatch)

        # End-to-end print_route / print_dispatch return code 2 on flag conflict.
        buf = io.StringIO()
        with (
            mock.patch.object(workflow.NativeProbe, "request", return_value=None),
            redirect_stderr(buf),
        ):
            code = workflow.print_route(Namespace(
                advisory=True, request_classified=True, classification_evidence="resolved",
            ))
        self.assertEqual(2, code)
        self.assertIn("--advisory", buf.getvalue())

    def test_dual_run_compare_dispatches_native_and_rejects_content_or_shape_drift(self) -> None:
        env = {"mode": "work"}
        cases = (
            (None, False, {"status": "no_legacy_result"}),
            ({"response_mode": "work"}, False, {
                "status": "agree", "legacy_response_mode": "work",
                "envelope_mode": "work", "envelope_refused": False,
            }),
            ({"response_mode": "answer_first"}, False, {
                "status": "disagree", "legacy_response_mode": "answer_first",
                "envelope_mode": "work", "envelope_refused": False,
            }),
            ({"response_mode": "clarify_first"}, False, {
                "status": "legacy_withheld", "legacy_response_mode": "clarify_first",
                "envelope_mode": "work", "envelope_refused": False,
            }),
            ({"response_mode": "clarify_first"}, True, {
                "status": "envelope_refused", "legacy_response_mode": "clarify_first",
                "envelope_mode": "work", "envelope_refused": True,
            }),
        )
        for legacy, refused, expected in cases:
            with self.subTest(legacy=legacy, refused=refused):
                calls = []

                def fake_probe(protocol, operation, payload):
                    calls.append((protocol, operation, payload))
                    return expected

                with mock.patch.object(dual_run.NativeProbe, "request", side_effect=fake_probe):
                    actual = dual_run._comparison(env, legacy, refused)
                self.assertEqual(expected, actual)
                self.assertEqual(1, len(calls))
                self.assertEqual(("--completion-probe", "workflow-dual-run-compare"), calls[0][:2])

        # Forged field drift or extra prose field is rejected fail-closed.
        for bad in (
            None,
            {"status": "agree"},
            {
                "status": "agree", "legacy_response_mode": "spoofed",
                "envelope_mode": "work", "envelope_refused": False,
            },
            {
                "status": "agree", "legacy_response_mode": "work",
                "envelope_mode": "work", "envelope_refused": False, "prompt": "secret",
            },
        ):
            with self.subTest(bad=bad), mock.patch.object(dual_run.NativeProbe, "request", return_value=bad):
                actual = dual_run._comparison(env, {"response_mode": "work"}, False)
                self.assertEqual("agree", actual["status"])
                self.assertNotIn("prompt", actual)


if __name__ == "__main__":
    unittest.main()
