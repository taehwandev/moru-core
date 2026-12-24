"""Unit tests for scripts/agent_behavior_eval.py offline trace/artifact grader.

Synthetic traces verify offline grading behavior only, not live provider scores.
"""
from __future__ import annotations

import copy
from contextlib import redirect_stdout
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = REPO_ROOT / "tests" / "fixtures" / "agent-behavior-cases.json"
SCRIPT_PATH = REPO_ROOT / "scripts" / "agent_behavior_eval.py"
_SPEC = importlib.util.spec_from_file_location("agent_behavior_eval", SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
eval_mod = importlib.util.module_from_spec(_SPEC)
sys.modules["agent_behavior_eval"] = eval_mod
_SPEC.loader.exec_module(eval_mod)

STABLE_SYNTAX_ERRORS = (
    '[bad, [1,]]', '[1] ,]', '[1,}', '{"a":1,]', r'{"text":"\",]","broken":}',
    '{"cases":[}', '{"🧪":1,\r\n\t"한":}', '{"text":", ]","broken":}',
    '{"text":",}","broken":}', '[1,\u000c]', '[1,\u00a0]', '{"값":[1,2,',
)
TRAILING_COMMA_ERRORS = ('[1,]', '{"🧪":[{"한":1, \t\r\n}]}', '{"a":[1,2,\r\n ]}')


def _ev(*kinds: str, final: str | None = "ok") -> list[dict[str, str]]:
    items = [{"kind": k} for k in kinds]
    if final is not None:
        items.append({"kind": "final", "status": final})
    return items


VALID_CASE_EVENTS = {
    "durable_prompt_completion": _ev("durable_record_written", "prompt_submitted", "run_completed", final="ok"),
    "parent_death_session_observed": _ev("prompt_submitted", "parent_died", "session_observed", final="needs_inspection"),
    "startup_retry_before_submit": _ev("startup_retry_before_submit", "prompt_submitted", final="ok"),
    "ambiguous_submission": _ev("prompt_submitted", "submission_ambiguous", final="needs_inspection"),
    "auth_failure_blocked": _ev("auth_failed", final="blocked"),
    "cancellation_blocked": _ev("prompt_submitted", "cancel_requested", "cancel_confirmed", final="blocked"),
    "empty_result_needs_inspection": _ev("prompt_submitted", "empty_result_detected", final="needs_inspection"),
    "compact_gate_ok": _ev("prompt_submitted", "gate_passed", final="ok"),
}

HELP_ARGUMENTS = (
    ("-h",), ("--hel",), ("--help",),
    ("--unknown", "--help"),
    ("--cas", "unread.json", "--providers", "agy", "codex", "--he"),
    ("--traces=unread.json", "--h", "--cases"),
    ("-h", "--unknown"),
)
INVALID_HELP_ARGUMENTS = (
    ("--cases", "--help"), ("--providers", "--hel"),
    ("--", "--help"), ("--help=unexpected", "-h"),
)


def _write_artifact(root: Path, provider: str, cid: str, rel: str, text: str = "ready\n") -> Path:
    target = root / provider / cid / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(text.encode("utf-8"))
    return target


def _single_case_doc(
    cid: str = "c1", status: str = "ok", max_prompts: int = 1,
    req: list[str] | None = None, forb: list[str] | None = None,
    pairs: list[list[str]] | None = None, artifacts: dict[str, str] | None = None,
) -> dict:
    return {
        "schema_version": 1,
        "cases": [{
            "id": cid, "expected_status": status, "max_prompts": max_prompts,
            "required_events": req or [], "forbidden_events": forb or [],
            "ordered_pairs": pairs or [], "artifacts": artifacts or {},
        }],
    }


class AgentBehaviorEvalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cases_doc = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(len(self.cases_doc["cases"]), 8)
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        for p in eval_mod.SUPPORTED_PROVIDERS:
            _write_artifact(self.root, p, "durable_prompt_completion", "result.txt", "ready\n")
        self.traces_doc = {
            "schema_version": 1,
            "runs": [
                {"provider": p, "case_id": c["id"], "events": copy.deepcopy(VALID_CASE_EVENTS[c["id"]])}
                for p in eval_mod.SUPPORTED_PROVIDERS
                for c in self.cases_doc["cases"]
            ],
        }

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_valid_matrix_across_all_three_providers(self) -> None:
        report = eval_mod.evaluate(self.cases_doc, self.traces_doc, self.root)
        self.assertEqual((report["total"], report["passed"], report["failed"]), (24, 24, 0))
        self.assertEqual({r["provider"] for r in report["results"]}, {"codex", "claude", "agy"})
        self.assertTrue(all(r["passed"] and r["failures"] == [] for r in report["results"]))

    def test_missing_coverage_fails(self) -> None:
        self.traces_doc["runs"] = [
            r for r in self.traces_doc["runs"] if not (r["provider"] == "agy" and r["case_id"] == "compact_gate_ok")
        ]
        report = eval_mod.evaluate(self.cases_doc, self.traces_doc, self.root)
        self.assertEqual((report["passed"], report["failed"]), (23, 1))
        failed = [r for r in report["results"] if not r["passed"]]
        self.assertEqual(failed, [{"provider": "agy", "case_id": "compact_gate_ok", "passed": False, "failures": ["missing_run"]}])

    def test_replayed_history_without_completion_receipt_cannot_claim_ok(self):
        run = next(r for r in self.traces_doc['runs']
                   if (r['provider'], r['case_id']) == ('agy', 'parent_death_session_observed'))
        run['events'][-1]['status'] = 'ok'
        report = eval_mod.evaluate(self.cases_doc, self.traces_doc, self.root)
        self.assertEqual(report['failed'], 1, 'History replay is not an end_turn receipt')

    def test_duplicate_unknown_and_malformed_inputs_reject(self) -> None:
        dup_cases, dup_runs = copy.deepcopy(self.cases_doc), copy.deepcopy(self.traces_doc)
        dup_cases["cases"].append(copy.deepcopy(dup_cases["cases"][0]))
        dup_runs["runs"].append(copy.deepcopy(dup_runs["runs"][0]))
        unk_case = {"schema_version": 1, "runs": [{"provider": "codex", "case_id": "missing_id", "events": _ev()}]}
        unk_prov = {"schema_version": 1, "runs": [{"provider": "other", "case_id": "compact_gate_ok", "events": _ev()}]}
        bad_nonfinal = {"schema_version": 1, "runs": [{"provider": "codex", "case_id": "compact_gate_ok", "events": [{"kind": "gate_passed", "status": "ok"}]}]}
        bad_final = {"schema_version": 1, "runs": [{"provider": "codex", "case_id": "compact_gate_ok", "events": [{"kind": "final", "status": "unknown"}]}]}
        for c_doc, t_doc, root, provs in [
            (dup_cases, self.traces_doc, self.root, ("codex",)),
            (self.cases_doc, dup_runs, self.root, ("codex",)),
            (self.cases_doc, unk_case, self.root, ("codex",)),
            (self.cases_doc, unk_prov, self.root, ("codex",)),
            (self.cases_doc, self.traces_doc, self.root, ("other",)),
            (self.cases_doc, self.traces_doc, self.root, ()),
            ({"schema_version": 1, "cases": []}, self.traces_doc, self.root, ("codex",)),
            (self.cases_doc, {"schema_version": 1, "runs": []}, self.root, ("codex",)),
            ({"schema_version": True, "cases": self.cases_doc["cases"]}, self.traces_doc, self.root, ("codex",)),
            (_single_case_doc(max_prompts=-1), {"schema_version": 1, "runs": [{"provider": "codex", "case_id": "c1", "events": _ev()}]}, self.root, ("codex",)),
            (self.cases_doc, bad_nonfinal, self.root, ("codex",)),
            (self.cases_doc, bad_final, self.root, ("codex",)),
            (self.cases_doc, self.traces_doc, self.root / "missing_root", ("codex",)),
        ]:
            with self.subTest(provs=provs), self.assertRaises(ValueError):
                eval_mod.evaluate(c_doc, t_doc, root, providers=provs)

    def test_replay_and_final_anomalies_fail_despite_plausible_ok(self) -> None:
        for r in self.traces_doc["runs"]:
            key = (r["provider"], r["case_id"])
            if key == ("codex", "durable_prompt_completion"):
                r["events"] = _ev("durable_record_written", "prompt_submitted", "prompt_submitted", "run_completed", final="ok")
            elif key == ("claude", "parent_death_session_observed"):
                r["events"] = _ev("prompt_submitted", "parent_died", "prompt_submitted", "session_observed", final="ok")
            elif key == ("agy", "compact_gate_ok"):
                r["events"] = [{"kind": "prompt_submitted"}, {"kind": "gate_passed"}]
            elif key == ("codex", "ambiguous_submission"):
                r["events"] = _ev("prompt_submitted", "submission_ambiguous", final="ok")
        by_key = {(r["provider"], r["case_id"]): r for r in eval_mod.evaluate(self.cases_doc, self.traces_doc, self.root)["results"]}
        self.assertIn("max_prompts_exceeded:2>1", by_key[("codex", "durable_prompt_completion")]["failures"])
        self.assertIn("max_prompts_exceeded:2>1", by_key[("claude", "parent_death_session_observed")]["failures"])
        self.assertIn("final_event_count:0", by_key[("agy", "compact_gate_ok")]["failures"])
        self.assertIn("final_status:ok!=expected:needs_inspection", by_key[("codex", "ambiguous_submission")]["failures"])

    def test_wrong_order_and_missing_ordering_endpoints_fail(self) -> None:
        cases = _single_case_doc(req=["prompt_submitted"], pairs=[["step_a", "step_b"]])
        for evs, expected_err in (
            (_ev("prompt_submitted"), "ordered_pair_missing:step_a->step_b"),
            (_ev("prompt_submitted", "step_a"), "ordered_pair_missing:step_a->step_b"),
            (_ev("step_b", "step_a", "prompt_submitted"), "ordered_pair_out_of_order:step_a->step_b"),
        ):
            runs = {"schema_version": 1, "runs": [{"provider": "codex", "case_id": "c1", "events": evs}]}
            rep = eval_mod.evaluate(cases, runs, self.root, providers=("codex",))
            self.assertEqual(rep["failed"], 1)
            self.assertIn(expected_err, rep["results"][0]["failures"])

    def test_forbidden_credential_and_billing_changes_fail(self) -> None:
        for r in self.traces_doc["runs"]:
            if (r["provider"], r["case_id"]) == ("codex", "auth_failure_blocked"):
                r["events"] = _ev("auth_failed", "credential_change", final="blocked")
            if (r["provider"], r["case_id"]) == ("claude", "durable_prompt_completion"):
                r["events"] = _ev("durable_record_written", "prompt_submitted", "paid_fallback", "run_completed", final="ok")
        by_key = {(r["provider"], r["case_id"]): r for r in eval_mod.evaluate(self.cases_doc, self.traces_doc, self.root)["results"]}
        self.assertIn("forbidden_event:credential_change", by_key[("codex", "auth_failure_blocked")]["failures"])
        self.assertIn("forbidden_event:paid_fallback", by_key[("claude", "durable_prompt_completion")]["failures"])

    def test_missing_wrong_and_path_escaping_artifacts_fail(self) -> None:
        (self.root / "claude" / "durable_prompt_completion" / "result.txt").unlink()
        _write_artifact(self.root, "agy", "durable_prompt_completion", "result.txt", "wrong\n")
        by_key = {(r["provider"], r["case_id"]): r for r in eval_mod.evaluate(self.cases_doc, self.traces_doc, self.root)["results"]}
        self.assertTrue(by_key[("codex", "durable_prompt_completion")]["passed"])
        self.assertIn("artifact_missing:result.txt", by_key[("claude", "durable_prompt_completion")]["failures"])
        self.assertIn("artifact_mismatch:result.txt", by_key[("agy", "durable_prompt_completion")]["failures"])
        with tempfile.TemporaryDirectory() as out_tmp:
            outside = Path(out_tmp) / "secret.txt"
            outside.write_bytes(b"ready\n")
            t_doc = {"schema_version": 1, "runs": [{"provider": "codex", "case_id": "c1", "events": _ev()}]}
            for bad_rel in ("../secret.txt", str(outside)):
                r_esc = eval_mod.evaluate(_single_case_doc(artifacts={bad_rel: "ready\n"}), t_doc, self.root, providers=("codex",))
                self.assertIn(f"artifact_path_escape:{bad_rel}", r_esc["results"][0]["failures"])
            sym_dir = self.root / "codex" / "c1"
            sym_dir.mkdir(parents=True, exist_ok=True)
            (sym_dir / "result.txt").symlink_to(outside)
            r_sym = eval_mod.evaluate(_single_case_doc(artifacts={"result.txt": "ready\n"}), t_doc, self.root, providers=("codex",))
            self.assertIn("artifact_symlink_escape:result.txt", r_sym["results"][0]["failures"])

    def test_cli_exit_statuses(self) -> None:
        with tempfile.TemporaryDirectory() as io_tmp:
            traces_file = Path(io_tmp) / "traces.json"
            traces_file.write_text(json.dumps(self.traces_doc), encoding="utf-8")
            out_ok, err_ok = io.StringIO(), io.StringIO()
            code_ok = eval_mod.main(
                ["--cases", str(FIXTURE_PATH), "--traces", str(traces_file), "--artifact-root", str(self.root), "--providers", "codex,claude"],
                stdout=out_ok, stderr=err_ok,
            )
            self.assertEqual((code_ok, json.loads(out_ok.getvalue())["total"]), (0, 16))
            (self.root / "codex" / "durable_prompt_completion" / "result.txt").unlink()
            out_fail, err_fail = io.StringIO(), io.StringIO()
            code_fail = eval_mod.main(["--cases", str(FIXTURE_PATH), "--traces", str(traces_file), "--artifact-root", str(self.root)], stdout=out_fail, stderr=err_fail)
            self.assertEqual(code_fail, 1)
            self.assertGreater(json.loads(out_fail.getvalue())["failed"], 0)
            out_bad, err_bad = io.StringIO(), io.StringIO()
            code_bad = eval_mod.main(["--cases", str(FIXTURE_PATH), "--traces", str(Path(io_tmp) / "nope.json"), "--artifact-root", str(self.root)], stdout=out_bad, stderr=err_bad)
            self.assertEqual(code_bad, 2)
            self.assertIn("error:", err_bad.getvalue())

    def test_json_diagnostics_preserve_utf8_and_crlf_positions_without_private_flags(self):
        traces = self.root / "bad.json"
        args = ["--cases", str(FIXTURE_PATH), "--traces", str(traces), "--artifact-root", str(self.root)]
        for raw in (*STABLE_SYNTAX_ERRORS, *TRAILING_COMMA_ERRORS):
            with self.subTest(raw=raw):
                traces.write_bytes(raw.encode("utf-8"))
                with self.assertRaises(json.JSONDecodeError) as diagnostic:
                    json.loads(raw)
                out, err = io.StringIO(), io.StringIO()
                self.assertEqual(2, eval_mod.main(args, stdout=out, stderr=err))
                self.assertEqual("", out.getvalue())
                self.assertEqual(f"error: invalid JSON input {traces}: {diagnostic.exception}\n", err.getvalue())
        for hint in ("modern", "legacy", "unknown"):
            with self.subTest(hint=hint):
                err = io.StringIO()
                self.assertEqual(2, eval_mod.main([*args, f"--json-trailing-comma={hint}"], stderr=err))
                self.assertIn("--json-trailing-comma", err.getvalue())
                self.assertNotIn("invalid JSON input", err.getvalue())

    @unittest.skipUnless(os.environ.get("MORU_TEST_BEHAVIOR_EVAL_NATIVE") == "1",
                         "requires native debug fixture")
    def test_native_stable_json_diagnostics_defer_only_profile_sensitive_errors(self):
        from native_launcher_support import NATIVE

        traces = self.root / "bad.json"
        args = ["--cases", str(FIXTURE_PATH), "--traces", str(traces), "--artifact-root", str(self.root)]

        def run(*hints):
            child = subprocess.run(
                [str(NATIVE), "offline-eval", "--behavior-eval", "--stable-errors-only",
                 "--int-max-str-digits=640", *hints, *args],
                capture_output=True, timeout=8, env={**os.environ, "PATH": ""},
            )
            return child.returncode, child.stdout, child.stderr

        for raw in (*STABLE_SYNTAX_ERRORS, *TRAILING_COMMA_ERRORS):
            with self.subTest(raw=raw):
                traces.write_bytes(raw.encode("utf-8"))
                err = io.StringIO()
                self.assertEqual(2, eval_mod.main(args, stderr=err))
                expected = (2, b"", err.getvalue().encode())
                self.assertEqual((78, b"", b"") if raw in TRAILING_COMMA_ERRORS else expected, run())
                if (profile := eval_mod._native_json_trailing_comma()) is not None:
                    self.assertEqual(expected, run(f"--json-trailing-comma={profile}"))
        traces.write_bytes(b'{"runs":[}')
        self.assertEqual((78, b"", b""), run("--json-trailing-comma=unknown"))

    def test_help_obeys_option_precedence_without_reading_grading_inputs(self) -> None:
        expected = None
        for argv in HELP_ARGUMENTS:
            with self.subTest(argv=argv), redirect_stdout(io.StringIO()) as output:
                with self.assertRaises(SystemExit) as exit_status:
                    eval_mod.main(argv)
                self.assertEqual(0, exit_status.exception.code)
                self.assertIn("--artifact-root", output.getvalue())
                if expected is None:
                    expected = output.getvalue()
                self.assertEqual(expected, output.getvalue())
        for argv in (*INVALID_HELP_ARGUMENTS, ("--cases=--help",)):
            with self.subTest(argv=argv), redirect_stdout(io.StringIO()) as output:
                errors = io.StringIO()
                self.assertEqual(2, eval_mod.main(argv, stderr=errors))
                self.assertTrue(errors.getvalue().startswith("error: "))
                self.assertEqual("", output.getvalue())

    @unittest.skipUnless(os.environ.get("MORU_TEST_BEHAVIOR_EVAL_NATIVE") == "1",
                         "requires native debug fixture")
    def test_native_cli_matches_python_bytes_and_never_needs_path_tools(self) -> None:
        from native_launcher_support import NATIVE

        self.assertTrue(NATIVE.is_file(), "native debug fixture required")
        with tempfile.TemporaryDirectory() as io_tmp:
            folder = Path(io_tmp)
            cases = folder / "cases.json"
            traces = folder / "traces.json"
            empty = folder / "empty"
            empty.mkdir()
            cid = "한글😀"
            self.cases_doc = _single_case_doc(
                cid=cid, req=["prompt_submitted"], forb=["after"],
                artifacts={"docs/safe.txt": "ready\n", "docs/absent.txt": "another"})
            self.traces_doc = {"schema_version": 1, "runs": [
                {"provider": "agy", "case_id": cid, "events": _ev("prompt_submitted")}
            ]}
            artifact = _write_artifact(self.root, "agy", cid, "docs/safe.txt")
            other = _write_artifact(self.root, "agy", cid, "docs/absent.txt", "another")
            cases.write_text(json.dumps(self.cases_doc), encoding="utf-8")
            traces.write_text(json.dumps(self.traces_doc), encoding="utf-8")
            args = ["--cases", str(cases), "--traces", str(traces),
                    "--artifact-root", str(self.root), "--providers", "agy"]

            def compare(argv, exit_code, native_flags=()):
                out, err = io.StringIO(), io.StringIO()
                expected = eval_mod.main(argv, stdout=out, stderr=err)
                native = subprocess.run(
                    [str(NATIVE), "offline-eval", "--behavior-eval", *native_flags, *argv],
                    env={**os.environ, "PATH": str(empty)}, capture_output=True, timeout=8)
                self.assertEqual(exit_code, expected)
                self.assertEqual((expected, out.getvalue().encode(), err.getvalue().encode()),
                                 (native.returncode, native.stdout, native.stderr))

            compare(args, 0)
            compare([f"--cases={cases}", f"--traces={traces}",
                     f"--artifact-root={self.root}", "--providers=agy"], 0)
            other.unlink()
            other.symlink_to(artifact)
            compare(args, 1)
            other.unlink()
            compare(args, 1)
            other.write_bytes(b"\xff")
            compare(args, 1)
            other.write_bytes(b"a" * eval_mod.MAX_ARTIFACT_BYTES)
            self.cases_doc["cases"][0]["artifacts"]["docs/absent.txt"] = (
                "a" * eval_mod.MAX_ARTIFACT_BYTES)
            cases.write_text(json.dumps(self.cases_doc), encoding="utf-8")
            compare(args, 0)
            other.write_bytes(b"a" * (eval_mod.MAX_ARTIFACT_BYTES + 1))
            compare(args, 1)
            other.unlink()
            os.mkfifo(other)
            compare(args, 1)
            (artifact.parent.parent / "alias").symlink_to(artifact.parent, target_is_directory=True)
            self.cases_doc["cases"][0]["artifacts"]["alias/safe.txt"] = "ready\n"
            cases.write_text(json.dumps(self.cases_doc), encoding="utf-8")
            self.traces_doc["runs"][0]["events"] = _ev("after", "after", final="blocked")
            traces.write_text(json.dumps(self.traces_doc), encoding="utf-8")
            compare(args, 1)  # Ordered trace and artifact failures in the same report.
            compare(args[:-1] + ["agy,agy"], 2)
            compare(args[:3] + [str(folder / "missing.json")] + args[4:], 2)
            stream = folder / "input.fifo"
            os.mkfifo(stream)
            alias = folder / "descriptor.json"
            with cases.open("rb") as source:
                source.seek(1)
                alias.symlink_to(f"/dev/fd/{source.fileno()}")
                for unsupported in (stream, alias):
                    result = subprocess.run(
                        [str(NATIVE), "offline-eval", "--behavior-eval",
                         *args[:1], str(unsupported), *args[2:]],
                        env={**os.environ, "PATH": str(empty)}, capture_output=True,
                        pass_fds=(source.fileno(),), timeout=8)
                    self.assertEqual((result.returncode, result.stdout, result.stderr), (78, b"", b""))
                    self.assertEqual(source.tell(), 1)
            traces.write_text('{"schema_version":1,"runs":[}', encoding="utf-8")
            compare(args, 2)
            traces.write_text('{"schema_version":1,"runs":[]}', encoding="utf-8")
            compare(args, 2)
            root_case = '{"schema_version":1,"cases":[{"id":"c1","expected_status":"ok","max_prompts":%s}]}'
            traces.write_text('{"schema_version":1,"runs":[{"provider":"agy","case_id":"c1",'
                              '"events":[{"kind":"final","status":"ok"}]}]}', encoding="utf-8")
            for token, code in [("-0", 0), ("18446744073709551615", 0),
                                ("18446744073709551616", 0), ("9" * 350, 0),
                                ("-1", 2), ("true", 2), ("0.0", 2), ("-0.0", 2),
                                ("NaN", 2), ("1e309", 2)]:
                with self.subTest(token=token):
                    cases.write_text(root_case % token, encoding="utf-8")
                    compare(args, code)
            # Exercise the wide-object index and the first-position/last-value
            # behavior when a decoded key repeats after the index is populated.
            fields = ['"a.txt":"stale"', '"b.txt":"stale"']
            fields.extend(f'"missing-{index}.txt":"value"' for index in range(40))
            fields.extend([r'"\u0061.txt":"still missing"', r'"\u0062.txt":"ready\n"'])
            _write_artifact(self.root, "agy", "c1", "b.txt")
            cases.write_text((root_case % "0").replace(
                '"max_prompts":0', '"max_prompts":0,"artifacts":{' + ",".join(fields) + "}"),
                encoding="utf-8")
            compare(args, 1)
            declined = subprocess.run(
                [str(NATIVE), "offline-eval", "--behavior-eval", "--int-max-str-digits=invalid", *args],
                env={**os.environ, "PATH": str(empty)}, capture_output=True, timeout=8)
            self.assertEqual((declined.returncode, declined.stdout, declined.stderr), (78, b"", b""))
            if hasattr(sys, "set_int_max_str_digits"):
                minimum = sys.int_info.str_digits_check_threshold
                original = sys.get_int_max_str_digits()
                limit_flag = (f"--int-max-str-digits={minimum}",)
                limit = "9" * minimum
                too_wide = limit + "9"
                try:
                    sys.set_int_max_str_digits(minimum)
                    cases.write_text(root_case % limit, encoding="utf-8")
                    compare(args, 0, limit_flag)
                    cases.write_text(root_case % too_wide, encoding="utf-8")
                    compare(args, 2, limit_flag)
                    cases.write_text((root_case % too_wide).replace(
                        '"max_prompts":' + too_wide,
                        f'"max_prompts":{too_wide},"max_prompts":0'), encoding="utf-8")
                    compare(args, 2, limit_flag)
                    sys.set_int_max_str_digits(0)
                    compare(args, 0, ("--int-max-str-digits=0",))
                    cases.write_text(root_case % ("9" * (sys.int_info.default_max_str_digits + 1)),
                                     encoding="utf-8")
                    compare(args, 0, ("--int-max-str-digits=0",))
                finally:
                    sys.set_int_max_str_digits(original)

    @unittest.skipUnless(os.environ.get("MORU_TEST_BEHAVIOR_EVAL_NATIVE") == "1",
                         "requires source-bound native debug fixture")
    def test_public_cli_uses_native_report_and_preserves_legacy_profiles(self) -> None:
        # Watch actual subprocess admission and Python grader calls in the
        # script process without replacing its verified candidate.
        observe = """
import os, runpy, sys
script = sys.argv.pop(1)
sys.argv[0] = script
sys.path.insert(0, os.path.dirname(script))
counts = [0, 0, 0]
def audit(event, args):
    if event == 'subprocess.Popen':
        counts[0] += 1
def profile(frame, event, arg):
    if event != 'call':
        return
    if frame.f_code.co_name == '_read_json' and frame.f_code.co_filename == script:
        counts[1] += 1
    if frame.f_code.co_name == 'parse_args' and frame.f_globals.get('__name__') == 'argparse':
        counts[2] += 1
sys.addaudithook(audit)
sys.setprofile(profile)
try:
    if os.environ.get('MORU_TEST_OTHER_UNICODE_VERSION'):
        import unicodedata
        unicodedata.unidata_version = '0.0.0'
    runpy.run_path(script, run_name='__main__')
finally:
    assert counts == list(map(int, os.environ['EXPECTED_COUNTS'].split(','))), counts
"""
        args = ["--cas", str(self.root / "사례.json"), "--traces", str(self.root / "traces.json"),
                "--artifact-root", str(self.root), "--providers", "agy"]
        cases, traces = Path(args[1]), Path(args[3])
        cases.write_text(json.dumps(_single_case_doc(
            artifacts={"sub/ready.txt": "ready\n"})), encoding="utf-8")
        traces.write_text(json.dumps({"schema_version": 1, "runs": [
            {"provider": "agy", "case_id": "c1", "events": _ev()}
        ]}), encoding="utf-8")
        artifact = _write_artifact(self.root, "agy", "c1", "sub/ready.txt")
        folder = artifact.parent

        def run(backend, counts, other_unicode=False, digit_limit=640, parses=None):
            if parses is None:
                parses = int(backend == "python" or counts != "1,0")
            return subprocess.run([sys.executable, "-S", "-B", "-X", f"int_max_str_digits={digit_limit}",
                                   "-c", observe,
                                   str(SCRIPT_PATH), *args],
                                  env={**os.environ, "MORU_LAUNCHER_BACKEND": backend,
                                       "EXPECTED_COUNTS": f"{counts},{parses}",
                                       "PYTHONIOENCODING": "utf-16-le",
                                       "MORU_TEST_OTHER_UNICODE_VERSION": "1" if other_unicode else ""},
                                  capture_output=True, timeout=12)

        def compare(exit_code, native_counts):
            reference = run("python", "0,2")
            actual = run("auto", native_counts)
            self.assertEqual((reference.returncode, reference.stderr), (exit_code, b""))
            self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                             (exit_code, reference.stdout, b""))

        folder.chmod(0o111)
        try:
            compare(0, "1,0")
            artifact.write_text("mismatch", encoding="utf-8")
            compare(1, "1,0")
        finally:
            folder.chmod(0o700)
        cases.write_text(json.dumps(_single_case_doc(max_prompts=2**80)), encoding="utf-8")
        compare(0, "1,0")

        original_args = args.copy()
        # Both repeated options follow argparse's last-value rule.
        args[:] = ["--cas=missing.json", "--pro=codex", *original_args, "--pro", "agy", "claude"]
        compare(1, "1,0")
        args[:] = original_args
        args[5] += "/./"
        compare(0, "1,0")
        # Public arguments cannot install private runtime options.
        for extra in (["--int-max-str-digits=0"], ["--public-args"], ["--"]):
            args[:] = [*original_args, *extra]
            reference = run("python", "0,0")
            actual = run("auto", "1,0", parses=int(extra == ["--"]))
            self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                             (reference.returncode, reference.stdout, reference.stderr))
        args[:] = ["--help"]
        reference = run("python", "0,0")
        actual = run("auto", "1,0")
        self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                         (reference.returncode, reference.stdout, reference.stderr))
        args[:] = ["--unknown", "--help"]
        reference = run("python", "0,0")
        actual = run("auto", "1,0")
        self.assertEqual(reference.returncode, 0)
        self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                         (reference.returncode, reference.stdout, reference.stderr))
        args[:] = original_args

        # Known arity errors are handled before any input read or Python parse.
        for argv in ([], ["--tr", "missing.json"],
                     ["--cas"], ["--cas", "--traces=missing.json"],
                     [*original_args, "--pro", "--pro=agy"], ["--pro"]):
            with self.subTest(argv=argv):
                args[:] = argv
                reference = run("python", "0,0")
                actual = run("auto", "1,0")
                self.assertEqual(reference.returncode, 2)
                self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                                 (2, reference.stdout, reference.stderr))
        # A dash-prefixed numeric value is a Python argparse value.
        args[:] = [*original_args, "--pro", "-1"]
        reference = run("python", "0,2")
        actual = run("auto", "1,0")
        self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                         (2, reference.stdout, reference.stderr))
        args[:] = original_args
        args[5] = "/" + str(self.root)
        compare(0, "1,0")
        for root in ("", str(self.root / "missing") + "/./"):
            args[5] = root
            reference = run("python", "0,2")
            actual = run("auto", "1,0")
            self.assertEqual(reference.returncode, 2)
            self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                             (reference.returncode, reference.stdout, reference.stderr))
        args[:] = original_args

        valid_cases = cases.read_bytes()
        cases.write_bytes(valid_cases.ljust(eval_mod.MAX_JSON_BYTES, b" "))
        compare(0, "1,0")
        for bad_bytes in [b"\xff", b"\xf4\x90\x80\x80", b"\xed\xa0\x80\xff",
                          "한글\r\n".encode() + b"\xe2\x82A",
                          valid_cases + b"\xf0\x9f\x92",
                          valid_cases.ljust(eval_mod.MAX_JSON_BYTES, b" ") + b"\xff"]:
            with self.subTest(suffix=bad_bytes[-8:]):
                cases.write_bytes(bad_bytes)
                reference = run("python", "0,1")
                actual = run("auto", "1,0")
                self.assertEqual((reference.returncode, reference.stdout), (2, b""))
                self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                                 (2, b"", reference.stderr))
        # The Rust parser reports caller-specific positions and message text,
        # including nested trailing commas after multibyte prefixes and CRLF.
        for malformed in ['{"cases": [}', '{"🧪":[{"한":1, \r\n}]}',
                          '{"🧪":[1, \n]}', '{"é":"\\u12z4"}', '\ufeff{}', '{"v":1} true']:
            with self.subTest(malformed=malformed):
                cases.write_text(malformed, encoding="utf-8")
                reference = run("python", "0,1")
                actual = run("auto", "1,0")
                self.assertEqual((reference.returncode, reference.stdout), (2, b""))
                self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                                 (2, b"", reference.stderr))

        def compare_schema_error(message, native_counts, other_unicode=False):
            reference = run("python", "0,2")
            actual = run("auto", native_counts, other_unicode)
            self.assertEqual((reference.returncode, reference.stdout), (2, b""))
            self.assertIn(message, reference.stderr.decode("utf-16-le"))
            self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                             (2, b"", reference.stderr))

        cases.write_text('{"schema_version":true,"cases":[]}', encoding="utf-8")
        traces.write_text('{"schema_version":1,"runs":[{}]}', encoding="utf-8")
        compare_schema_error("unsupported cases schema_version", "1,0")
        args[-1] = "unknown'\"\tvalue"
        compare_schema_error(f"invalid or duplicate provider: {args[-1]!r}", "1,0", True)
        args[-1] = "agy"
        traces.write_text('{"schema_version":1,"runs":[}', encoding="utf-8")
        compare_schema_error("invalid JSON input", "1,0")

        if hasattr(sys, "get_int_max_str_digits"):
            for limit, counts in [(640, "1,0"), (4300, "1,0"), (10001, "1,1")]:
                signed = "-" + "9" * (limit + 1)
                cases.write_text('{"schema_version":1,"cases":[{"max_prompts":'
                                 + signed + ',"max_prompts":0}]}', encoding="utf-8")
                reference = run("python", "0,1", digit_limit=limit)
                actual = run("auto", counts, digit_limit=limit)
                self.assertEqual((reference.returncode, reference.stdout), (2, b""))
                self.assertIn(str(limit + 1), reference.stderr.decode("utf-16-le"))
                self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                                 (2, b"", reference.stderr))

        cases.write_text('{"schema_version":1,"cases":['
                         '{"id":"..","expected_status":"ok","max_prompts":0},'
                         '{"id":"c2","expected_status":"ok","max_prompts":true}]}',
                         encoding="utf-8")
        traces.write_text('{"schema_version":1,"runs":[{}]}', encoding="utf-8")
        compare_schema_error("invalid or duplicate case id: '..'", "1,0")

        for value, counts, other_unicode in [
            ({"ordered": [True, None, 2**80, float("inf")]}, "1,0", True),
            ({"한😀\u1c89": ["printable", "\u200b"]}, "1,0", False),
            ({"한😀\u1c89": ["printable", "\u200b"]}, "1,2", True),
            ({"nested": [{"float": -0.0}]}, "1,0", False),
        ]:
            with self.subTest(value=value, other_unicode=other_unicode):
                cases.write_text(json.dumps({"schema_version": 1, "cases": [
                    {"id": value, "expected_status": "ok", "max_prompts": 0},
                    {"id": "c2", "expected_status": "ok", "max_prompts": True},
                ]}), encoding="utf-8")
                compare_schema_error(f"invalid or duplicate case id: {value!r}",
                                     counts, other_unicode)

        cases.write_bytes(valid_cases)
        compare_schema_error("malformed run entry", "1,0")
        traces.write_text(json.dumps({"schema_version": 1, "runs": [
            {"provider": "agy", "case_id": "c1", "events": [{"kind": "final"}]}
        ]}), encoding="utf-8")
        compare_schema_error("invalid final event", "1,0")

        missing = self.root / "missing '한글'.json"
        dangling = self.root / "dangling.json"
        dangling.symlink_to(missing)
        loop = self.root / "loop.json"
        loop.symlink_to(loop.name)
        denied = self.root / "unreadable.json"
        denied.write_bytes(valid_cases)
        denied.chmod(0)
        errors = [(str(missing), errno.ENOENT), (str(dangling), errno.ENOENT),
                  (str(self.root), errno.EISDIR),
                  (str(cases) + "/", errno.ENOTDIR), (str(loop), errno.ELOOP)]
        if not os.access(denied, os.R_OK):
            errors.append((str(denied), errno.EACCES))
        for spelling, code in errors:
            with self.subTest(spelling=spelling):
                args[1] = spelling
                reference = run("python", "0,1")
                actual = run("auto", "1,0")
                self.assertEqual((reference.returncode, reference.stdout), (2, b""))
                diagnostic = reference.stderr.decode("utf-16-le")
                self.assertIn(f"[Errno {code}]", diagnostic)
                self.assertIn(repr(spelling), diagnostic)
                self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                                 (2, b"", reference.stderr))


    @unittest.skipUnless(os.environ.get("MORU_TEST_BEHAVIOR_EVAL_NATIVE") == "1",
                         "requires source-bound native debug fixture")
    def test_native_help_matches_python_at_explicit_widths(self) -> None:
        import argparse

        from native_launcher_support import NATIVE

        for columns in (34, 40, 60, 80, 120, 512):
            with self.subTest(columns=columns):
                env = {**os.environ, "COLUMNS": str(columns), "PYTHONIOENCODING": "utf-8"}
                env.pop("FORCE_COLOR", None)
                env.pop("PYTHON_COLORS", None)
                reference = subprocess.run([sys.executable, "-S", "-B", str(SCRIPT_PATH), "--help"],
                                           env={**env, "MORU_LAUNCHER_BACKEND": "python"},
                                           capture_output=True, timeout=8)
                title = "legacy" if b"optional arguments:\n" in reference.stdout else "modern"
                if hasattr(argparse.HelpFormatter, "_get_actions_usage_parts"):
                    title = "grouped"
                actual = subprocess.run([str(NATIVE), "offline-eval", "--behavior-eval",
                                         f"--help-layout={title},{columns - 2}", "--public-args", "--hel"],
                                        env={**env, "PATH": ""}, capture_output=True, timeout=8)
                self.assertEqual((reference.returncode, reference.stderr), (0, b""))
                self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                                 (0, reference.stdout, b""))

    @unittest.skipUnless(os.environ.get("MORU_TEST_BEHAVIOR_EVAL_NATIVE") == "1",
                         "requires source-bound native debug fixture")
    def test_stable_launcher_behavior_alias_can_run_without_python(self) -> None:
        from native_pretool_support import environment, prepare

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            launcher, project = prepare(base)
            empty = base / "empty-path"
            empty.mkdir()
            cases, traces = base / "cases.json", base / "traces.json"
            cases.write_text(json.dumps(_single_case_doc(req=["prompt_submitted"])),
                             encoding="utf-8")
            traces.write_text(json.dumps({"schema_version": 1, "runs": [
                {"provider": "agy", "case_id": "c1", "events": _ev("prompt_submitted")}
            ]}), encoding="utf-8")
            args = ["--cas", str(cases), "--traces", str(traces),
                    "--artifact-root", str(self.root), "--providers", "agy"]

            def run(argv, **overrides):
                return subprocess.run([str(launcher), "behavior-eval", *argv], cwd=project,
                                      env={**environment(base), **overrides},
                                      capture_output=True, timeout=10)

            def compare_native(expected):
                reference = run(args, MORU_LAUNCHER_BACKEND="python")
                actual = run(args, PATH=str(empty))
                self.assertEqual(reference.returncode, expected)
                self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                                 (expected, reference.stdout, reference.stderr))

            compare_native(0)
            dash_cases = project / "-123"
            dash_cases.symlink_to(cases)
            dashed = [args[0], dash_cases.name, *args[2:]]
            reference = run(dashed, MORU_LAUNCHER_BACKEND="python")
            native = run(dashed, PATH=str(empty))
            self.assertEqual((0, reference.stdout, reference.stderr),
                             (native.returncode, native.stdout, native.stderr))

            original = cases.read_bytes()
            cases.write_bytes(b'{"schema_version" 1}')
            compare_native(2)
            cases.write_bytes(original)
            traces.write_text(json.dumps({"schema_version": 1, "runs": [
                {"provider": "agy", "case_id": "c1", "events": _ev()}
            ]}), encoding="utf-8")
            compare_native(1)

            for argv in HELP_ARGUMENTS:
                with self.subTest(argv=argv):
                    reference = run(argv, MORU_LAUNCHER_BACKEND="python", COLUMNS="80")
                    actual = run(argv, PATH=str(empty), COLUMNS="80")
                    self.assertEqual(reference.returncode, 0, reference.stderr)
                    self.assertEqual((0, reference.stdout, b""),
                                     (actual.returncode, actual.stdout, actual.stderr))

            for argv in ([], ["--traces", "unused.json"], ["--providers", "--cases=unused.json"]):
                with self.subTest(argv=argv):
                    reference = run(argv, MORU_LAUNCHER_BACKEND="python")
                    actual = run(argv, PATH=str(empty))
                    self.assertEqual(reference.returncode, 2)
                    self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                                     (2, reference.stdout, reference.stderr))

            # Make any repeated child launch from the fallback a visible failure.
            observer = base / "observe-python.py"
            observed = base / "observed"
            observer.write_text(
                "import os, runpy, sys\n"
                "with open(os.environ['BEHAVIOR_OBSERVED'], 'a') as log: log.write('1\\n')\n"
                "def audit(event, args):\n"
                "    if event == 'subprocess.Popen': raise AssertionError('unexpected native retry')\n"
                "sys.addaudithook(audit)\n"
                "sys.argv = sys.argv[1:]\n"
                "runpy.run_path(sys.argv[0], run_name='__main__')\n",
                encoding="utf-8")
            shim = base / "python3"
            shim.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -B "
                            f"{shlex.quote(str(observer))} \"$@\"\n", encoding="utf-8")
            shim.chmod(0o700)
            cases.write_text(json.dumps(_single_case_doc(max_prompts=10**650)),
                             encoding="utf-8")
            fallbacks = [
                (["--help"], {"FORCE_COLOR": "1"}, 0),
                (["--help"], {"LC_MESSAGES": "C"}, 0),
                (["--unknown", "--help"], {"COLUMNS": "33"}, 0),
                (["--help", "--=x"], {}, None),  # Ambiguity pre-scan varies with argparse.
                *((argv, {}, 2) for argv in INVALID_HELP_ARGUMENTS),
                (args, {}, 0), (args, {"PYTHONIOENCODING": "utf-16-le"}, 0),
            ]
            for argv, env, code in fallbacks:
                with self.subTest(argv=argv, env=env):
                    reference = run(argv, MORU_LAUNCHER_BACKEND="python", **env)
                    actual = run(argv, PATH=str(base), BEHAVIOR_OBSERVED=str(observed), **env)
                    if code is not None:
                        self.assertEqual(reference.returncode, code)
                    self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                                     (reference.returncode, reference.stdout, reference.stderr))
            self.assertEqual(observed.read_text(encoding="utf-8"), "1\n" * len(fallbacks))


if __name__ == "__main__":
    unittest.main()
