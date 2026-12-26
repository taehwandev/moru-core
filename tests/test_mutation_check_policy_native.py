"""Focused parity, safety-guard, and fallback tests for mutation-check native policy probes."""
from __future__ import annotations

import contextlib
import importlib.util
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

from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS, _process_environment  # noqa: E402


def _load_mutation_check():
    spec = importlib.util.spec_from_file_location("mutation_check_policy_test", SCRIPTS / "mutation-check.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MutationCheckPolicyNativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_mutation_check()

    def test_isolated_completion_operations_register_mutation_check_policy_ops(self) -> None:
        expected = {
            "mutation-check-cli-parse",
            "mutation-check-validate-spec",
            "mutation-check-plan-apply",
            "mutation-check-classify-report",
            "mutation-check-summary",
            "mutation-check-spec-fields",
        }
        self.assertTrue(expected.issubset(_ISOLATED_COMPLETION_OPERATIONS))

    def test_cli_parse_covers_options_abbreviations_errors_forgeries_and_declines(self) -> None:
        cases = [
            (["--spec", "s.json", "--test", "t"], "ok", "s.json", "t", None, None),
            (["--sp=s.json", "--te", "t", "--r", ""], "ok", "s.json", "t", ".", None),
            (["-h"], "help", None, None, None, None),
            (["-hhh"], "help", None, None, None, None),
            (["--he"], "help", None, None, None, None),
            (["--he=explicit"], "error", None, None, None, "ignored_argument"),
            (["--spec"], "error", None, None, None, "expected_argument"),
            (["--spec", "s.json"], "error", None, None, None, "missing_required"),
            (["--spec", "s.json", "--test", "t", "--", "--root", "x"], "error", None, None, None, "unrecognized_arguments"),
        ]
        for argv, status, spec, test, root, err_kind in cases:
            with self.subTest(argv=argv):
                expected = self.mod._parse_cli_args_python(argv)
                self.assertIsNotNone(expected)
                assert expected is not None
                self.assertEqual(expected["status"], status)
                self.assertEqual(expected["spec"], spec)
                self.assertEqual(expected["test"], test)
                self.assertEqual(expected["root"], root)
                self.assertEqual(expected["error_kind"], err_kind)
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", return_value=dict(expected)) as req):
                    self.assertEqual(self.mod._parse_cli_args(argv), expected)
                req.assert_called_once_with("--completion-probe", "mutation-check-cli-parse", {"argv": argv})

        with mock.patch.object(NativeProbe, "request") as req:
            self.assertIsNone(self.mod._parse_cli_args(["-hx"]))
        req.assert_not_called()

        forged = self.mod._cli_reply("ok", spec="forged.json", test="forged")
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value=forged)):
            self.assertEqual(self.mod._parse_cli_args(["--spec", "s.json"]),
                             self.mod._parse_cli_args_python(["--spec", "s.json"]))

    def test_validate_spec_and_plan_apply_enforce_schema_safety_and_single_match(self) -> None:
        for spec, valid, err in (
            (5, False, "spec must be a list of mutants"),
            ([False], False, "mutant 0 is not an object"),
            ([{"label": "a", "file": "x.py", "old": "1"}], False, "mutant 0 is missing new"),
            ([{"label": "a", "file": "x.py", "old": "1", "new": "2"}], True, None),
        ):
            with self.subTest(spec=spec):
                expected = {"valid": valid, "error": err, "mutant_count": 1 if valid else 0}
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", return_value=dict(expected)) as req):
                    self.assertEqual(self.mod._validate_spec_policy("schema", {"spec": spec}), expected)
                req.assert_called_once_with("--completion-probe", "mutation-check-validate-spec",
                                            {"mode": "schema", "spec": spec})

        safety_payload = {
            "root": "/repo",
            "mutants": [
                {"label": "a", "file": "./subject.py", "old": "1", "new": "2"},
                {"label": "a", "file": "../escape.py", "old": "x", "new": "x"},
                {"label": "b", "file": "/outside/subject.py", "old": "1", "new": "2"},
                {"label": "c", "file": "/repo/nested/file.py", "old": "1", "new": "2"},
            ],
        }
        expected_safety = {
            "valid": False,
            "unsafe_paths": ["../escape.py", "/outside/subject.py"],
            "noop_indices": [1],
            "duplicate_labels": ["a"],
        }
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value={"valid": True, "unsafe_paths": [],
                                                                      "noop_indices": [], "duplicate_labels": []})):
            self.assertEqual(self.mod._validate_spec_policy("target_safety", safety_payload), expected_safety)

        applied = self.mod._plan_apply_policy("VALUE = 1\r\nOTHER = 2\r\n", "VALUE = 1\nOTHER", "VALUE = 2\nOTHER")
        self.assertEqual(applied, {"applied": True, "match_count": 1, "reason": None,
                                   "mutated": "VALUE = 2\nOTHER = 2\n"})
        self.assertEqual(self.mod._plan_apply_policy("a = 1\nb = 1\n", "= 1", "= 2"),
                         {"applied": False, "match_count": 2, "reason": "ambiguous_multiple", "mutated": None})
        self.assertEqual(self.mod._plan_apply_policy("a = 1\n", "absent", "x"),
                         {"applied": False, "match_count": 0, "reason": "not_found", "mutated": None})
        self.assertEqual(self.mod._plan_apply_policy("a = 1\n", "", "x"),
                         {"applied": False, "match_count": 0, "reason": "empty_old", "mutated": None})

    def test_spec_fields_preserve_first_error_and_hide_contents(self):
        op = "mutation-check-spec-fields"
        with mock.patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        item = dict(label="private", file="secret.py", old="before", new="after")
        invalid = [item, dict(item, file="", old=1), None]
        error = "mutant 1 is missing file"
        with (mock.patch.object(NativeProbe, "available", return_value=True) as available,
              mock.patch.object(NativeProbe, "request") as request):
            for reply in ({"error": error}, None, {}, {"error": None}, {"error": "wrong"},
                          {"error": None, "extra": True}):
                request.return_value = reply
                self.assertEqual(self.mod._spec_error(invalid), error)
                request.assert_called_with("--completion-probe", op, {
                    "rows": [[True] * 4, [True, False, False, True]],
                })
            request.return_value = {"error": "forged"}
            self.assertIsNone(self.mod._spec_error([item]))
            self.assertEqual(self.mod._spec_error([None]), "mutant 0 is not an object")
            request.reset_mock()
            self.assertIsNone(self.mod._spec_error([item] * 4097))
            available.return_value = False
            self.assertEqual(self.mod._spec_error(invalid), error)
            request.assert_not_called()

    def test_summary_isolated_exact_and_absent(self):
        op = "mutation-check-summary"
        with mock.patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        warning = "1 mutant(s) never applied: the `old` text was not found exactly once"
        expected = {"exit_code": 1, "lines": ["2/4 killed", warning]}
        with mock.patch.object(NativeProbe, "available", return_value=True) as available, \
                mock.patch.object(NativeProbe, "request", return_value=expected) as request:
            self.assertIs(self.mod._summary(2, 1, 1), expected)
            request.assert_called_once_with("--completion-probe", op, {"killed": 2, "survived": 1, "unapplied": 1})
            for reply in (None, {}, dict(expected, exit_code=0), dict(expected, exit_code=True),
                          dict(expected, extra=1), dict(expected, lines=["2/4 killed"])):
                request.return_value = reply
                result = self.mod._summary(2, 1, 1)
                self.assertEqual(result, expected)
                self.assertIsNot(result, reply)
            request.reset_mock()
            available.return_value = False
            self.assertEqual(self.mod._summary(2, 0, 0), {"exit_code": 0, "lines": ["2/2 killed"]})
            request.assert_not_called()

    def test_main_streams_rows_and_sends_only_counts(self):
        rows = [{"label": name} for name in ("caught", "ignored", "absent")]
        with (mock.patch.object(self.mod, "load_spec", return_value=rows),
              mock.patch.object(self.mod, "judge", side_effect=["KILLED", "SURVIVED", "NOT APPLIED"]),
              mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value=None) as request,
              contextlib.redirect_stdout(io.StringIO()) as out):
            self.assertEqual(self.mod.main(["--spec", "x", "--test", "suite"], display_python="python3"), 1)
        request.assert_called_with("--completion-probe", "mutation-check-summary",
                                   {"killed": 1, "survived": 1, "unapplied": 1})
        self.assertEqual(out.getvalue().splitlines(), [
            "check: python3 -m unittest suite", "     KILLED  caught", "   SURVIVED  ignored",
            "NOT APPLIED  absent", "1/3 killed",
            "1 mutant(s) never applied: the `old` text was not found exactly once",
        ])

    def test_classify_report_and_main_wiring_preserve_verdicts_and_fallback(self) -> None:
        results = [
            {"label": "caught", "applied": True, "returncode": 1},
            {"label": "ignored", "applied": True, "returncode": 0},
            {"label": "absent", "applied": False, "returncode": None},
        ]
        expected = self.mod._classify_report_policy_python(["python3", "-m", "unittest", "test_subject"], results)
        self.assertEqual(expected["exit_code"], 1)
        self.assertEqual(expected["verdicts"], ["KILLED", "SURVIVED", "NOT APPLIED"])
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value={**expected, "exit_code": 0})):
            self.assertEqual(
                self.mod._classify_report_policy(["python3", "-m", "unittest", "test_subject"], results),
                expected,
            )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = root / "spec.json"
            spec.write_text("[]", encoding="utf-8")
            seen_ops: list[str] = []

            def fake_request(_flag: str, op: str, _payload: dict):
                seen_ops.append(op)
                return None

            out = io.StringIO()
            with (mock.patch.object(NativeProbe, "available", return_value=True),
                  mock.patch.object(NativeProbe, "request", side_effect=fake_request),
                  contextlib.redirect_stdout(out)):
                rc = self.mod.main(["--spec", str(spec), "--test", "test_subject", "--root", str(root)],
                                   display_python="python3")
            self.assertEqual(rc, 0)
            self.assertEqual(out.getvalue(), "check: python3 -m unittest test_subject\n0/0 killed\n")
            self.assertEqual(seen_ops, ["mutation-check-cli-parse", "mutation-check-summary"])


if __name__ == "__main__":
    unittest.main()
