from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from agent_skill_curator import curate_observations
from agent_skill_learning import record_observation, review_candidate


SPEC = importlib.util.spec_from_file_location(
    "agent_finish_skill_followup_under_test",
    SCRIPTS / "agent-finish-check.py",
)
assert SPEC and SPEC.loader
finish_check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(finish_check)


class AgentFinishSkillFollowupTests(unittest.TestCase):
    def test_failure_plan_preserves_checkpoint_order_and_exit_on_decline_or_forgery(self):
        gates = ["tests", "review", "tests", "finish"]
        groups = [("review", ["private"]), ("tests", ["other"])]
        for pending, code in ((False, 1), (True, 3)):
            exact = {"exit_code": code, "checkpoints": gates}
            for reply in (exact, None, {}, dict(exact, exit_code=True), dict(exact, exit_code=0),
                          dict(exact, exit_code=4-code), dict(exact, checkpoints=gates[::-1]),
                          dict(exact, extra=True)):
                with (
                    self.subTest(reply=reply, pending=pending),
                    patch.object(finish_check.NativeProbe, "request", return_value=reply) as probe,
                    patch.object(finish_check, "finish_policy_groups", return_value=groups),
                    patch.object(finish_check, "record_failure_checkpoints") as record,
                    redirect_stderr(io.StringIO()) as errors,
                ):
                    result = finish_check._report_finish_failures(
                        failures=["private"], gate_policy_failures=["private"], required_gates=[],
                        missed_gates=["tests"], gate_evidence={}, evidence_path=ROOT,
                        preflight={}, pending_closeout=pending,
                    )
                    self.assertIs(type(result), int)
                    self.assertEqual(result, code)
                    self.assertEqual(errors.getvalue(), "FAIL: private\n")
                    self.assertEqual(record.call_args.kwargs["checkpoints"], gates)
                    probe.assert_called_once_with("--completion-probe", "finish-failure-plan", {
                        "pending_closeout": pending, "missed": ["tests"], "rejected": ["review", "tests"],
                    })

    def test_clean_finish_needs_no_failure_plan(self):
        with patch.object(finish_check.NativeProbe, "request") as probe:
            result = finish_check._report_finish_failures(
                failures=[], gate_policy_failures=[], required_gates=[], missed_gates=[],
                gate_evidence={}, evidence_path=ROOT, preflight={}, pending_closeout=True,
            )
        self.assertEqual(result, 0)
        probe.assert_not_called()

    def test_skill_followup_signal_parity_and_isolation(self):
        from support.native_probe_transport import _process_environment

        op = "finish-skill-followup"
        with patch.dict("os.environ", {"HOME": "/tmp", "UNRELATED": "drop"}, clear=True):
            self.assertEqual(set(_process_environment("--completion-probe", op)), {"HOME", "MORU_HOME"})
        base = {"gate": "skill learning follow-up", "signal": "FAIL", "status": "failed"}
        for count in (None, 2):
            pending = ["private-a", "private-b"] if count else ["skill follow-up state unavailable"]
            expected = [dict(base, evidence=value) for value in pending]
            rows = [dict(base, evidence=i) for i in range(2)] if count else expected
            for reply in (None, {"signals": rows}, {"signals": []}, {"signals": rows, "extra": True},
                          {"signals": [dict(rows[0], signal="SUCCESS"), *rows[1:]]},
                          {"signals": [dict(rows[0], evidence=False), *rows[1:]]},
                          {"signals": rows[::-1]}):
                with (
                    self.subTest(count=count, reply=reply),
                    patch.object(finish_check, "state_home", return_value=ROOT),
                    patch.object(finish_check, "skill_followup_failures", return_value=pending,
                                 side_effect=None if count else OSError("private")),
                    patch.object(finish_check.NativeProbe, "request", return_value=reply) as probe,
                ):
                    signals, failures = [], []
                    result = finish_check.process_skill_followup(
                        preflight={}, gate_signals=signals, failures=failures,
                    )
                    probe.assert_called_once_with("--completion-probe", op, {"pending_count": count})
                    self.assertEqual(result, pending)
                    self.assertEqual(failures, pending)
                    self.assertEqual(signals, expected)

    def test_current_threshold_candidate_blocks_clean_finish(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            candidate = self._observe_twice(state)
            curate_observations(state)
            failures: list[str] = []
            signals: list[dict[str, str]] = []

            with patch.object(finish_check, "state_home", return_value=state):
                pending = finish_check.process_skill_followup(
                    preflight={"agent_run_id": "current-run"},
                    gate_signals=signals,
                    failures=failures,
                )

            expected = f"skill follow-up bounded review pending: candidate={candidate}"
            self.assertEqual([expected], pending)
            self.assertEqual([expected], failures)
            self.assertEqual("skill learning follow-up", signals[0]["gate"])
            self.assertEqual("FAIL", signals[0]["signal"])

    def test_no_change_terminal_outcome_allows_finish(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            candidate = self._observe_twice(state)
            curate_observations(state)
            review_candidate(state, candidate, decision="no_change")
            failures: list[str] = []

            with patch.object(finish_check, "state_home", return_value=state):
                pending = finish_check.process_skill_followup(
                    preflight={"agent_run_id": "current-run"},
                    gate_signals=[],
                    failures=failures,
                )

            self.assertEqual([], pending)
            self.assertEqual([], failures)

    def test_unrelated_existing_failure_defers_skill_closeout_check(self) -> None:
        failures = ["missing required gate evidence: tests"]

        with patch.object(
            finish_check,
            "skill_followup_failures",
            side_effect=AssertionError("must not mask the first failed checkpoint"),
        ):
            pending = finish_check.process_skill_followup(
                preflight={"agent_run_id": "current-run"},
                gate_signals=[],
                failures=failures,
            )

        self.assertEqual([], pending)
        self.assertEqual(["missing required gate evidence: tests"], failures)

    def test_pending_closeout_has_distinct_finish_check_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as directory, redirect_stderr(io.StringIO()):
            evidence = Path(directory) / "preflight.json"
            preflight = {"route": {"command": "task", "gates": []}}
            evidence.write_text(json.dumps(preflight), encoding="utf-8")
            code = finish_check._report_finish_failures(
                failures=["skill follow-up bounded review pending: candidate=0123456789abcdef"],
                gate_policy_failures=[],
                required_gates=[],
                missed_gates=[],
                gate_evidence={},
                evidence_path=evidence,
                preflight=preflight,
                pending_closeout=True,
            )

        self.assertEqual(3, code)

    def test_finish_main_refuses_current_threshold_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            evidence = project / ".moru" / "preflight.json"
            evidence.parent.mkdir(parents=True)
            preflight = {
                "agent_run_id": "current-run",
                "route": {"command": "task", "gates": []},
            }
            evidence.write_text(json.dumps(preflight), encoding="utf-8")
            state = root / "state"
            candidate = self._observe_twice(state)
            curate_observations(state)
            args = SimpleNamespace(
                project=project,
                rules=project,
                evidence=evidence,
                output=project / ".moru" / "finish.json",
                allow_vibeguard_review=None,
            )
            stderr = io.StringIO()

            parser = SimpleNamespace(parse_args=lambda: args)
            with (
                patch.object(finish_check, "build_parser", return_value=parser),
                patch.object(
                    finish_check,
                    "resolve_paths",
                    return_value=(project, project, evidence, args.output),
                ),
                patch.object(finish_check, "read_preflight", return_value=preflight),
                patch.object(finish_check, "read_delegation_plan", return_value={}),
                patch.object(
                    finish_check,
                    "_validated_gate_evidence",
                    return_value=({}, {}),
                ),
                patch.object(
                    finish_check,
                    "check_required_gates",
                    return_value=([], [], []),
                ),
                patch.object(
                    finish_check,
                    "route_gate_capsule_binding_failures",
                    return_value=[],
                ),
                patch.object(finish_check, "check_request_intake", return_value=False),
                patch.object(finish_check, "check_preflight_vibeguard"),
                patch.object(finish_check, "check_read_only_execution"),
                patch.object(
                    finish_check,
                    "run_final_checks",
                    return_value=({}, {}, {"overall": "Ready"}, "Ready"),
                ),
                patch.object(
                    finish_check,
                    "_revalidate_review_attestation_after_final_checks",
                ),
                patch.object(
                    finish_check,
                    "process_failure_learning",
                    return_value=(False, {}),
                ),
                patch.object(finish_check, "state_home", return_value=state),
                patch.object(finish_check, "canonical_skill_ids", return_value=set()),
                patch.object(finish_check, "write_json"),
                patch.object(finish_check, "print_result"),
                redirect_stderr(stderr),
            ):
                code = finish_check.main()

            self.assertEqual(3, code)
            self.assertIn(candidate, stderr.getvalue())

    def _observe_twice(self, state: Path) -> str:
        first = record_observation(
            state,
            occurrence_id="prior-run",
            skill_id="request_triage",
            signal="ambiguous_decision",
        )
        second = record_observation(
            state,
            occurrence_id="current-run",
            skill_id="request_triage",
            signal="ambiguous_decision",
        )
        self.assertEqual(first["candidate_id"], second["candidate_id"])
        return str(second["candidate_id"])


if __name__ == "__main__":
    unittest.main()
