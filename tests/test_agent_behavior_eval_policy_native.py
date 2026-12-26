"""Focused parity, rubric/grading negative-control, and fallback tests for agent_behavior_eval native policy probes."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_behavior_eval as eval_mod  # noqa: E402
from support import native_probe_transport  # noqa: E402
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS  # noqa: E402


class AgentBehaviorEvalPolicyNativeTests(unittest.TestCase):
    def test_isolated_completion_operations_register_behavior_eval_policy_ops(self) -> None:
        expected = {
            "behavior-eval-matrix",
            "behavior-eval-output",
            "behavior-eval-cli-parse",
            "behavior-eval-validate-rubric",
            "behavior-eval-grade-trace",
            "behavior-eval-project-report",
        }
        self.assertTrue(expected.issubset(_ISOLATED_COMPLETION_OPERATIONS))

    def test_output_exact_text_and_exit_code(self):
        op = "behavior-eval-output"
        with mock.patch.dict(os.environ, {"HOME": str(ROOT), "OTHER": "drop"}, clear=True):
            env = native_probe_transport._process_environment("--completion-probe", op)
            self.assertEqual(set(env), {"HOME", "MORU_HOME"})
        row = dict(provider="codex", case_id="a", passed=True, failures=[])
        failed = dict(row, case_id="b", passed=False, failures=["missing_run"])
        with (mock.patch.object(NativeProbe, "available", return_value=True) as available,
              mock.patch.object(NativeProbe, "request") as probe):
            for rows, count, code in (([], 0, 1), ([row], 1, 0), ([row, failed], 1, 1)):
                report = dict(total=len(rows), passed=count, failed=len(rows)-count, results=rows)
                text = json.dumps(report, indent=2) + "\n"
                expected = {"text": text, "exit_code": code}
                probe.return_value = expected
                self.assertIs(eval_mod._cli_output(report, True), expected)
                probe.assert_called_with("--completion-probe", op, {"results": rows})
                for bad in (None, {}, dict(expected, extra=1), dict(expected, text=text.rstrip()),
                            dict(expected, exit_code=1-code), dict(expected, exit_code=bool(code))):
                    probe.return_value = bad
                    result = eval_mod._cli_output(report, True)
                    self.assertEqual(result, expected)
                    self.assertIs(type(result["exit_code"]), int)
            probe.reset_mock()
            self.assertEqual(eval_mod._cli_output(report, False), expected)
            available.return_value = False
            self.assertEqual(eval_mod._cli_output(report, True), expected)
            probe.assert_not_called()

    def test_matrix_isolation_and_offline_fallback(self):
        with mock.patch.dict(os.environ, {"HOME": str(ROOT), "OPENROUTER_API_KEY": "drop", "OTHER": "drop"}, clear=True):
            env = native_probe_transport._process_environment("--completion-probe", "behavior-eval-matrix")
            self.assertEqual(set(env), {"HOME", "MORU_HOME"})
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(NativeProbe, "request") as probe, \
                mock.patch.object(NativeProbe, "available", return_value=False):
            expected = self._matrix(tmp, allow=False)
            self.assertEqual(self._matrix(tmp), expected)
            probe.assert_not_called()

    def _matrix(self, root, allow=True):
        case = {"id": "c1", "expected_status": "ok", "max_prompts": 1,
                "artifacts": {"result.txt": "private contents"}}
        run = {"provider": "codex", "case_id": "c1", "events": [{"kind": "final", "status": "blocked"}]}
        return eval_mod.evaluate({"schema_version": 1, "cases": [case]},
                                 {"schema_version": 1, "runs": [run]}, root,
                                 ("codex", "claude"), _allow_probe=allow)

    def test_matrix_requires_exact_order_types_and_totals(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(NativeProbe, "available", return_value=True), \
                mock.patch.object(NativeProbe, "request") as probe:
            expected = self._matrix(tmp, allow=False)
            rows = expected["results"]
            self.assertEqual(rows[0]["failures"], ["final_status:blocked!=expected:ok", "artifact_missing:result.txt"])
            self.assertEqual(rows[1]["failures"], ["missing_run"])
            rollup = eval_mod._project_report_policy_python(rows)
            reply = json.loads(json.dumps({"results": rows, "rollup": rollup}, sort_keys=True))
            probe.return_value = reply
            actual = self._matrix(tmp)
            self.assertEqual(json.dumps(actual), json.dumps(expected))
            self.assertIs(actual["results"][0]["failures"], reply["results"][0]["failures"])
            self.assertEqual(probe.call_count, 1)
            self.assertEqual(probe.call_args.args[:2], ("--completion-probe", "behavior-eval-matrix"))
            payload = probe.call_args.args[2]
            self.assertNotIn("private contents", repr(payload))
            self.assertEqual(payload["rows"][0]["artifact_failures"], ["artifact_missing:result.txt"])
            self.assertIsNone(payload["rows"][1]["events"])
            for bad in (None, {}, dict(reply, extra=True), dict(reply, results=rows[::-1]),
                        dict(reply, results=[dict(rows[0], passed=0), rows[1]]),
                        dict(reply, rollup=dict(rollup, failed=0)), dict(reply, results=rows[:1])):
                probe.return_value = bad
                self.assertEqual(json.dumps(self._matrix(tmp)), json.dumps(expected))

    def test_cli_parse_covers_abbreviations_providers_help_forgeries_and_declines(self) -> None:
        cases = [
            (["--cas", "c.json", "--tr=t.json", "--art", "/tmp/r", "--pro", "codex, claude", "agy"],
             "ok", "c.json", "t.json", "/tmp/r", ["codex", "claude", "agy"], None),
            (["--cases", "c.json", "--traces", "t.json", "--artifact-root", "/tmp/r"],
             "ok", "c.json", "t.json", "/tmp/r", None, None),
            (["--unknown", "--he"], "help", None, None, None, None, None),
            (["-h"], "help", None, None, None, None, None),
            (["--help=unexpected"], "error", None, None, None, None, "ignored_argument"),
            (["--cases", "--help"], "error", None, None, None, None, "expected_argument"),
            (["--cases", "c.json", "--traces", "t.json"], "error", None, None, None, None, "missing_required"),
            (["--cases", "c.json", "--traces", "t.json", "--artifact-root", "/r", "--providers", "codex,"],
             "error", None, None, None, None, "empty_provider_token"),
            (["--cases", "c.json", "--traces", "t.json", "--artifact-root", "/r", "--providers", "codex,codex"],
             "error", None, None, None, None, "invalid_provider"),
            (["--cases", "c.json", "--traces", "t.json", "--artifact-root", "/r", "--", "--help"],
             "error", None, None, None, None, "unrecognized_arguments"),
        ]
        for argv, status, cases_p, traces_p, root_p, provs, err_kind in cases:
            with self.subTest(argv=argv):
                expected = eval_mod._parse_cli_args_python(argv)
                self.assertIsNotNone(expected)
                assert expected is not None
                self.assertEqual(expected["status"], status)
                self.assertEqual(expected["cases"], cases_p)
                self.assertEqual(expected["traces"], traces_p)
                self.assertEqual(expected["artifact_root"], root_p)
                self.assertEqual(expected["providers"], provs)
                self.assertEqual(expected["error_kind"], err_kind)
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", return_value=dict(expected)) as req):
                    self.assertEqual(eval_mod._parse_cli_args(argv), expected)
                req.assert_called_once_with("--completion-probe", "behavior-eval-cli-parse", {"argv": argv})

        with mock.patch.object(NativeProbe, "request") as req:
            self.assertIsNone(eval_mod._parse_cli_args(["-hx"]))
        req.assert_not_called()

        forged = eval_mod._cli_reply("ok", cases="forged", traces="forged", artifact_root="/tmp")
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value=forged)):
            self.assertEqual(eval_mod._parse_cli_args(["--cases", "c.json"]),
                             eval_mod._parse_cli_args_python(["--cases", "c.json"]))

    def test_validate_rubric_enforces_cases_traces_and_artifact_escape_guards(self) -> None:
        valid_cases = {"schema_version": 1, "cases": [{"id": "c1", "expected_status": "ok", "max_prompts": 1}]}
        self.assertEqual(eval_mod._validate_rubric_policy("cases", {"doc": valid_cases}),
                         {"valid": True, "error": None, "case_ids": ["c1"]})

        bad_cases = {"schema_version": 1, "cases": [{"id": "../escape", "expected_status": "ok", "max_prompts": 1}]}
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value={"valid": True, "error": None, "case_ids": ["../escape"]})):
            got = eval_mod._validate_rubric_policy("cases", {"doc": bad_cases})
        self.assertEqual(got, {"valid": False, "error": "invalid or duplicate case id", "case_ids": []})

        bad_traces = {"schema_version": 1, "runs": [
            {"provider": "codex", "case_id": "c1", "events": [{"kind": "step", "status": "ok"}]}
        ]}
        self.assertEqual(
            eval_mod._validate_rubric_policy("traces", {"doc": bad_traces, "case_ids": ["c1"]}),
            {"valid": False, "error": "status is only valid on final events", "run_count": 0},
        )

        for rel, safe in (("docs/result.txt", True), ("../secret.txt", False), ("/abs/path.txt", False),
                          ("C:drive.txt", False), ("sub\\win.txt", False)):
            with self.subTest(rel=rel):
                got = eval_mod._validate_rubric_policy("artifact_path", {"rel_path": rel})
                self.assertEqual(got["safe"], safe)
                self.assertEqual(got["error"], None if safe else f"artifact_path_escape:{rel}")

    def test_grade_trace_and_project_report_reject_forgeries_and_wire_main(self) -> None:
        case = {
            "id": "c1", "expected_status": "ok", "max_prompts": 1,
            "required_events": ["prompt_submitted"], "forbidden_events": ["paid_fallback"],
            "ordered_pairs": [["a", "b"]],
        }
        events = [
            {"kind": "b"}, {"kind": "a"}, {"kind": "prompt_submitted"},
            {"kind": "paid_fallback"}, {"kind": "final", "status": "ok"},
        ]
        expected = {
            "provider": "codex", "case_id": "c1", "passed": False,
            "failures": ["forbidden_event:paid_fallback", "ordered_pair_out_of_order:a->b",
                         "artifact_missing:result.txt"],
        }
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value={**expected, "passed": True, "failures": []}) as req):
            self.assertEqual(
                eval_mod._grade_trace_policy("codex", case, events, ["artifact_missing:result.txt"]),
                expected,
            )
        req.assert_called_once_with("--completion-probe", "behavior-eval-grade-trace", {
            "provider": "codex", "case": case, "events": events,
            "artifact_failures": ["artifact_missing:result.txt"],
        })

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases_f, traces_f = root / "cases.json", root / "traces.json"
            cases_f.write_text(json.dumps({
                "schema_version": 1,
                "cases": [{"id": "c1", "expected_status": "ok", "max_prompts": 1}],
            }), encoding="utf-8")
            traces_f.write_text(json.dumps({
                "schema_version": 1,
                "runs": [{"provider": "codex", "case_id": "c1", "events": [{"kind": "final", "status": "ok"}]}],
            }), encoding="utf-8")
            seen_ops: list[str] = []

            def fake_request(_flag: str, op: str, _payload: dict):
                seen_ops.append(op)
                return None

            out, err = io.StringIO(), io.StringIO()
            with (mock.patch.object(NativeProbe, "available", return_value=True),
                  mock.patch.object(NativeProbe, "request", side_effect=fake_request)):
                rc = eval_mod.main(
                    ["--cases", str(cases_f), "--traces", str(traces_f), "--artifact-root", str(root),
                     "--providers", "codex"],
                    stdout=out, stderr=err,
                )
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue())["passed"], 1)
            self.assertEqual(seen_ops, ["behavior-eval-cli-parse", "behavior-eval-project-report",
                                        "behavior-eval-output"])


if __name__ == "__main__":
    unittest.main()
