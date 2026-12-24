from __future__ import annotations

import copy
from contextlib import redirect_stdout
from datetime import date
import importlib.util
import io
import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("agent_experience_eval", ROOT / "scripts/agent_experience_eval.py")
assert SPEC and SPEC.loader
evaluator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(evaluator)


class ExperienceEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "fixture.json"
        self.fixture = {
            "schema_version": 1, "description": "Synthetic arithmetic fixture.",
            "records": [
                {"id": "0000000000000001", "body": "First.", "source": "synthetic fixture"},
                {"id": "0000000000000002", "body": "Second.", "source": "synthetic fixture"},
                {"id": "0000000000000003", "body": "Third.", "source": "synthetic fixture"},
            ],
            "cases": [{"id": "mixed", "category": "arithmetic", "request": "first",
                       "expected_relevant": ["0000000000000001", "0000000000000002"]}],
        }

    def load(self, fixture=None):
        self.path.write_text(json.dumps(fixture or self.fixture), encoding="utf-8")
        return evaluator.load_fixture(self.path)

    def engine(self, rendered):
        def lines(project, scope, **context):
            self.assertEqual(len(context["records"]), 3)
            return ["reference header", *["- " + json.dumps({"id": item}) for item in rendered]]
        return SimpleNamespace(_digest=lambda record: "fixture-digest",
                               _recall=lambda project, scope, **context: context["records"],
                               recall_lines=lines)

    def _kana_fixture(self):
        fixture = copy.deepcopy(self.fixture)
        fixture["records"][0]["body"] = "「ガイド」を読み、てすと。"
        fixture["cases"][0]["request"] = "ガイド てすと"
        return self.load(fixture)

    def test_reference_kana_and_dash_paths_and_leading_help(self):
        self._kana_fixture()
        for word in ("-", "-2", "-.5", "-1.5"):
            with self.subTest(word=word), patch.object(
                    evaluator, "_default_report", return_value="{}") as report, redirect_stdout(io.StringIO()):
                self.assertEqual(0, evaluator.main(["--fixture", word]))
                report.assert_called_once_with(Path(word))
        with patch.object(evaluator, "_default_report") as report, redirect_stdout(io.StringIO()), \
                self.assertRaises(SystemExit) as result:
            evaluator.main(["--help", "--unsupported", "--fixture"])
        self.assertEqual(0, result.exception.code)
        report.assert_not_called()
        output = io.StringIO()
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}), redirect_stdout(output):
            self.assertEqual(0, evaluator.main(["--fixture", str(self.path)]))
        self.assertEqual(["0000000000000001"], json.loads(output.getvalue())["cases"][0]["rendered_ids"])

    def test_help_and_ambiguous_prefix_order_before_fixture_loading(self):
        def cli(*args):
            proc = subprocess.run(
                [sys.executable, "-B", str(ROOT / "scripts/agent_experience_eval.py"), *args],
                env={"COLUMNS": "80", "LC_ALL": "C", "NO_COLOR": "1"},
                input=b"", capture_output=True, timeout=10,
            )
            return proc.returncode, proc.stdout, proc.stderr

        error = cli("--=x", "--=y")
        self.assertEqual((2, b""), error[:2])
        self.assertIn(b"ambiguous option: --=x could match --help, --engine-root, --fixture", error[2])
        help_result = cli("--help")
        self.assertEqual((0, b""), (help_result[0], help_result[2]))
        self.assertEqual(help_result, cli("--hel", "--", "--=x"))
        self.assertIn(cli("--help", "--=x", "--=y"), (error, help_result))

    def test_metrics_count_rendered_context_instead_of_all_ranked_candidates(self):
        rendered = ["0000000000000001", "0000000000000003"]
        report = evaluator.evaluate(self.engine(rendered), self.load(), ROOT)
        metrics = report["metrics"]
        self.assertEqual((metrics["precision"], metrics["recall"]), (0.5, 0.5))
        self.assertEqual((metrics["irrelevant_selections"], metrics["misses"]), (1, 1))
        self.assertEqual(metrics["payload_characters"], sum(len(json.dumps({"id": item})) for item in rendered))
        self.assertEqual(report["cases"][0]["missed_ids"], ["0000000000000002"])
        self.assertEqual(len(report["cases"][0]["ranked_ids"]), 3)

    def test_empty_denominators_are_unknown_instead_of_perfect_scores(self):
        fixture = self.load()
        fixture["cases"][0]["expected_relevant"] = []
        report = evaluator.evaluate(self.engine([]), fixture, ROOT)
        self.assertIsNone(report["metrics"]["precision"])
        self.assertIsNone(report["metrics"]["recall"])

    def test_context_free_listing_does_not_inflate_retrieval_metrics(self):
        fixture = self.load()
        fixture["cases"].append({"id": "listing", "category": "listing",
                                  "expected_relevant": ["0000000000000001"]})
        report = evaluator.evaluate(self.engine(["0000000000000001"]), fixture, ROOT)
        self.assertEqual(report["case_count"], 2)
        self.assertEqual(report["retrieval_case_count"], 1)
        self.assertEqual(report["metrics"]["expected"], 2)
        self.assertEqual(report["metrics"]["recall"], 0.5)
        self.assertEqual(report["total_payload_characters"], 2 * report["metrics"]["payload_characters"])

    def test_conditions_and_expiry_are_materialized_without_mutating_fixture(self):
        fixture = self.load()
        fixture["records"][0].update(applies_when="A qualifying symptom.", review_in_days=0)
        original = copy.deepcopy(fixture)
        observed = []
        engine = self.engine([])
        engine._digest = lambda record: observed.append(dict(record)) or "digest"
        evaluator.evaluate(engine, fixture, ROOT)
        self.assertEqual(fixture, original)
        self.assertEqual(observed[0]["applies_when"], "A qualifying symptom.")
        self.assertEqual(observed[0]["review_on"], evaluator.date.today().isoformat())
        self.assertNotIn("review_in_days", observed[0])

    def test_invalid_fixture_fields_are_rejected(self):
        mutations = [
            lambda value: value.update(schema_version=2),
            lambda value: value.update(schema_version=True),
            lambda value: value["records"][1].update(id="0000000000000001"),
            lambda value: value["records"][0].update(source_files=[]),
            lambda value: value["records"][0].update(applies_when="x" * 161),
            lambda value: value["records"][0].update(not_when="two\nlines"),
            lambda value: value["records"][0].update(review_in_days=True),
            lambda value: value["records"][0].update(status=[]),
            lambda value: value["records"][0].update(replaces="ffffffffffffffff"),
            lambda value: value["records"][0].update(replaces=[]),
            lambda value: value["cases"][0].update(expected_relevant=["ffffffffffffffff"]),
            lambda value: value["cases"][0].update(target_paths="not-a-list"),
        ]
        for mutate in mutations:
            with self.subTest(mutation=mutate):
                invalid = copy.deepcopy(self.fixture)
                mutate(invalid)
                with self.assertRaises(ValueError):
                    self.load(invalid)

    def test_unknown_or_duplicate_rendered_ids_are_rejected(self):
        for rendered in [["ffffffffffffffff"], ["0000000000000001"] * 2]:
            with self.subTest(rendered=rendered), self.assertRaises(ValueError):
                evaluator.evaluate(self.engine(rendered), self.load(), ROOT)

    def test_checked_in_fixture_has_explicit_limitations(self):
        fixture = evaluator.load_fixture(evaluator.DEFAULT_FIXTURE)
        self.assertEqual(len(fixture["cases"]), 14)
        limits = [case for case in fixture["cases"] if case["category"] == "known_lexical_limit"]
        self.assertEqual({case["id"] for case in limits}, {"generic_overlap", "zero_overlap_paraphrase"})
        self.assertTrue(all(case.get("applicability_expectation") for case in limits))

    def test_engine_root_loads_the_requested_module(self):
        engine_dir = Path(self.directory.name)
        (engine_dir / "agent_project_memory.py").write_text("MARKER = 'historical fixture'\n", encoding="utf-8")
        self.assertEqual(evaluator.load_engine(engine_dir).MARKER, "historical fixture")

    def test_eval_batch_prepares_records_and_scores_all_cases_in_one_request(self):
        with patch.object(sys, "path", [str(evaluator.SCRIPTS), *sys.path]):
            from support.native_probe_transport import NativeProbe

        engine = self.engine(["0000000000000001"])
        engine.MAX_RECALL_ITEMS, engine.MAX_RECALL_CHARS, engine.MAX_PREVIOUS_CHARS = 2, 500, 40
        self.fixture["records"][0].update(review_in_days=0, body="검증 🚀")
        self.fixture["cases"].append({"id": "all", "category": "listing", "expected_relevant": []})
        fixture = self.load()
        original = copy.deepcopy(fixture)
        with patch.object(NativeProbe, "request") as request:
            expected = evaluator.evaluate(engine, fixture, ROOT)
            request.assert_not_called()
            request.return_value = {key: expected[key] for key in (
                "case_count", "retrieval_case_count", "total_payload_characters", "metrics", "cases")}
            with patch.object(evaluator, "_evaluation_records", side_effect=AssertionError("separate preparation")):
                actual = evaluator.evaluate(engine, fixture, ROOT, native=True)
        request.assert_called_once_with("--memory-probe", "experience-evaluate", {
            "unicode": evaluator.unicodedata.unidata_version, "today": expected["evaluation_date"],
            "records": original["records"], "cases": original["cases"],
            "limits": {"items": 2, "chars": 500, "previous": 40},
        })
        self.assertEqual(json.dumps(expected), json.dumps(actual))
        self.assertEqual(original, fixture)

    def test_eval_batch_decline_bad_reply_and_date_change_preserve_fallbacks(self):
        with patch.object(sys, "path", [str(evaluator.SCRIPTS), *sys.path]):
            from support.native_probe_transport import NativeProbe

        engine = self.engine([])
        engine.MAX_RECALL_ITEMS, engine.MAX_RECALL_CHARS, engine.MAX_PREVIOUS_CHARS = 1, 100, 20
        fixture = self.load()
        today, tomorrow = date(2024, 2, 29), date(2024, 3, 1)
        with patch.object(evaluator, "date") as clock:
            clock.today.return_value = today
            expected = evaluator.evaluate(engine, fixture, ROOT)
        stale = {"case_count": 1, "retrieval_case_count": 1, "total_payload_characters": 0,
                 "metrics": {}, "cases": [{"id": "stale"}]}
        for reply, after in ((None, today), (dict(stale, case_count=2), today),
                             (dict(stale, cases=None), today), (stale, tomorrow)):
            with (self.subTest(reply=reply, after=after), patch.object(evaluator, "date") as clock,
                  patch.object(NativeProbe, "available", return_value=False),
                  patch.object(NativeProbe, "request", side_effect=[reply, None, None]) as request):
                clock.today.side_effect = [today, after, after, after]
                self.assertEqual(expected, evaluator.evaluate(engine, fixture, ROOT, native=True))
                self.assertEqual(["experience-evaluate", "experience-records", "experience-recall-metrics"],
                                 [args.args[1] for args in request.call_args_list])
                self.assertEqual(after.isoformat(), request.call_args.args[2]["today"])

    def test_eval_batch_isolates_environment(self):
        with patch.object(sys, "path", [str(evaluator.SCRIPTS), *sys.path]):
            from support.native_probe_transport import _process_environment
        with patch.dict(os.environ, {"HOME": self.directory.name, "UNRELATED": "omitted"}, clear=True):
            env = _process_environment("--memory-probe", "experience-evaluate")
            self.assertEqual({"HOME", "MORU_HOME"}, set(env))
            os.environ["PYTHONPATH"] = "unsupported"
            self.assertIsNone(_process_environment("--memory-probe", "experience-evaluate"))

    @patch.object(sys, "path", [str(evaluator.SCRIPTS), *sys.path])
    def test_default_report_checks_custom_fixture_identity_and_order(self):
        from support.native_probe_transport import NativeProbe
        fixture = self.load()
        output = io.StringIO()
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}), redirect_stdout(output):
            self.assertEqual(evaluator.main(["--fixture", str(self.path)]), 0)
        report = json.loads(output.getvalue())
        packet = {"text": output.getvalue().rstrip("\n"), "case_count": 1,
                  "evaluation_date": report["evaluation_date"]}
        engine = evaluator.load_engine(evaluator.SCRIPTS)
        with patch.object(NativeProbe, "request", return_value=packet):
            self.assertEqual(evaluator._native_report(engine, fixture, self.path), packet["text"])
            self.assertIsNone(evaluator._native_report(engine, fixture, evaluator.DEFAULT_FIXTURE))
            packet["text"] = json.dumps(dict(report, cases=[{"id": "other"}]))
            self.assertIsNone(evaluator._native_report(engine, fixture, self.path))
            report["inputs"]["fixture"]["sha256"] = "short"
            packet["text"] = json.dumps(report)
            self.assertIsNone(evaluator._native_report(engine, fixture, self.path))

    @patch.object(sys, "path", [str(evaluator.SCRIPTS), *sys.path])
    def test_default_report_avoids_fixture_roundtrip_and_declines_stale_replies(self):
        from support.native_probe_transport import NativeProbe

        expected = io.StringIO()
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}), redirect_stdout(expected):
            self.assertEqual(evaluator.main([]), 0)
        report = json.loads(expected.getvalue())
        packet = {"text": expected.getvalue().rstrip("\n"), "case_count": report["case_count"],
                  "evaluation_date": report["evaluation_date"]}
        actual = io.StringIO()
        with patch.object(NativeProbe, "request", return_value=packet) as probe, redirect_stdout(actual), \
                patch.object(evaluator, "load_engine", side_effect=AssertionError("engine import")), \
                patch.object(evaluator, "load_fixture", side_effect=AssertionError("fixture reload")):
            self.assertEqual(evaluator.main([]), 0)
        self.assertEqual(actual.getvalue(), expected.getvalue())
        probe.assert_called_once()
        self.assertNotIn("evaluation", probe.call_args.args[2])
        for bad in (dict(packet, text="{"), dict(packet, case_count=0),
                    dict(packet, evaluation_date="2000-01-01"), None):
            with patch.object(NativeProbe, "request", return_value=bad):
                self.assertIsNone(evaluator._default_report())

    def test_custom_snapshot_avoids_second_read_and_binds_case_order(self):
        from support.native_probe_transport import NativeProbe

        self.fixture["cases"].append({"id": "목록", "category": "listing", "expected_relevant": []})
        self.load()
        args = ["--fixture", str(self.path)]
        expected = io.StringIO()
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}), redirect_stdout(expected):
            self.assertEqual(evaluator.main(args), 0)
        report = json.loads(expected.getvalue())
        packet = {"text": expected.getvalue().rstrip("\n"), "case_count": 2,
                  "evaluation_date": report["evaluation_date"], "case_ids": ["mixed", "목록"]}
        actual = io.StringIO()
        with patch.object(NativeProbe, "request", return_value=packet) as probe, redirect_stdout(actual), \
                patch.object(evaluator, "load_engine", side_effect=AssertionError("engine import")), \
                patch.object(evaluator, "load_fixture", side_effect=AssertionError("fixture reload")):
            self.assertEqual(evaluator.main(args), 0)
        self.assertEqual(expected.getvalue(), actual.getvalue())
        probe.assert_called_once()
        protocol, operation, payload = probe.call_args.args
        self.assertEqual(("--memory-probe", "experience-report"), (protocol, operation))
        self.assertEqual(str(self.path), payload["fixture"])
        self.assertIs(payload["case_ids"], True)
        self.assertNotIn("evaluation", payload)

        for ids in (None, [], ["mixed"], ["목록", "mixed"], ["mixed", "mixed"], [0], [[]]):
            with self.subTest(ids=ids), patch.object(NativeProbe, "request", return_value=dict(packet, case_ids=ids)):
                self.assertIsNone(evaluator._default_report(self.path))
        with patch.object(NativeProbe, "request", return_value=packet):
            self.assertIsNone(evaluator._default_report(self.path.with_name("other.json")))

    def test_custom_snapshot_decline_and_historical_engine_use_original_paths(self):
        self.load()
        args = ["--fixture", str(self.path)]
        with patch.object(evaluator, "_default_report", return_value=None) as direct, \
                patch.object(evaluator, "_native_report", return_value="legacy") as legacy, \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(0, evaluator.main(args))
            self.assertEqual("legacy\n", output.getvalue())
            direct.assert_called_once_with(self.path)
            legacy.assert_called_once()
        historical = self.path.parent
        (historical / "agent_project_memory.py").write_text(
            "def _digest(record): return 'historical'\n"
            "def _recall(*args, **kwargs): return []\n"
            "def recall_lines(*args, **kwargs): return []\n", encoding="utf-8")
        with patch.object(evaluator, "_default_report", side_effect=AssertionError("historical engine")), \
                patch.object(evaluator, "_native_report", side_effect=AssertionError("wrong evaluator")), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(0, evaluator.main([*args, "--engine-root", str(historical)]))
            self.assertEqual([], json.loads(output.getvalue())["cases"][0]["ranked_ids"])

    def test_default_cli_native_metrics_match_python_report_bytes(self):
        from native_launcher_support import NATIVE
        from native_pretool_support import environment, prepare

        if not NATIVE.is_file():
            self.skipTest("source-bound native fixture unavailable")
        base = Path(self.directory.name)
        prepare(base)
        env = environment(base)
        python_output, native_output = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, {**env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            with redirect_stdout(python_output):
                self.assertEqual(0, evaluator.main([]))
        with patch.dict(os.environ, env, clear=True), redirect_stdout(native_output):
            with (patch.object(evaluator, "_python_metrics", side_effect=AssertionError("native metrics missing")),
                  patch.object(evaluator, "_evaluation_records", side_effect=AssertionError("separate preparation")),
                  patch.object(evaluator, "_python_records", side_effect=AssertionError("native records missing")),
                  patch.object(evaluator, "_observe", side_effect=AssertionError("native batch missing")),
                  patch.object(evaluator, "_validate_fixture", side_effect=AssertionError("native validation missing"))):
                self.assertEqual(0, evaluator.main([]))
        self.assertEqual(python_output.getvalue(), native_output.getvalue())

    def test_stable_experience_cli_runs_without_python_and_preserves_reference_fallback(self):
        from native_launcher_support import NATIVE
        from native_pretool_support import environment, prepare, result

        if not NATIVE.is_file():
            self.skipTest("source-bound native fixture unavailable")
        base = Path(self.directory.name)
        entry, project = prepare(base)
        empty = base / "empty-path"
        empty.mkdir()
        with_python = base / "python-path"
        with_python.mkdir()
        (with_python / "python3").symlink_to(sys.executable)

        def invoke(args, *, selected_path, zone, backend="auto", **overrides):
            env = {**environment(base), "PATH": str(selected_path), "TZ": zone,
                   "MORU_LAUNCHER_BACKEND": backend, **overrides}
            return result(subprocess.run([str(entry), "experience-eval", *args], input=b"", cwd=project,
                                         env=env, capture_output=True, timeout=10))

        alias = project / "relative fixture.json"
        alias.symlink_to(evaluator.DEFAULT_FIXTURE)
        engine_link = project / "current engine"
        engine_link.symlink_to(evaluator.SCRIPTS, target_is_directory=True)
        normal = (
            ("Pacific/Kiritimati", []),
            ("America/Los_Angeles", ["--fixture", alias.name]),
            ("UTC0", ["--fixture", alias.name + "/"]),
            ("UTC0", ["--f", "nonexistent.json", f"--fix={alias.name}", f"--e={engine_link}"]),
            ("UTC0", ["--engine-root", "missing", "--engine-root", str(engine_link)]),
        )
        for zone, args in normal:
            with self.subTest(zone=zone, args=args):
                expected = invoke(args, selected_path=with_python, zone=zone, backend="python")
                native = invoke(args, selected_path=empty, zone=zone)
                self.assertEqual(0, native[0], native[2])
                self.assertEqual(expected, native)
                inputs = json.loads(native[1])["inputs"]
                self.assertEqual(str(evaluator.DEFAULT_FIXTURE.resolve()), inputs["fixture"]["path"])
        self._kana_fixture()
        for arg in ("-", "-2", "-.5", "-1.5"):
            (project / arg).symlink_to(self.path)
            args = ["--fixture", arg]
            expected = invoke(args, selected_path=with_python, zone="UTC0", backend="python")
            self.assertEqual(0, expected[0], expected[2])
            self.assertEqual(expected, invoke(args, selected_path=empty, zone="UTC0"))
        help_args = ["--help", "--unsupported", "--fixture"]
        self.assertEqual(invoke(help_args, selected_path=with_python, zone="UTC0", backend="python"),
                         invoke(help_args, selected_path=empty, zone="UTC0"))
        for args in (["--=x", "--=y"], ["--help", "--=x"], ["--hel", "--", "--=x"]):
            with self.subTest(ambiguity=args):
                self.assertEqual(invoke(args, selected_path=with_python, zone="UTC0", backend="python"),
                                 invoke(args, selected_path=empty, zone="UTC0"))
        dotted = copy.deepcopy(self.fixture)
        dotted["records"][0]["body"] = "Inspect src/codec..v2.py"
        dotted["cases"][0]["request"] = "Review src/codec..v2.py"
        self.load(dotted)
        dotted_args = ["--fixture", str(self.path)]
        expected = invoke(dotted_args, selected_path=with_python, zone="UTC0", backend="python")
        native = invoke(dotted_args, selected_path=empty, zone="UTC0")
        self.assertEqual(0, native[0], native[2])
        self.assertEqual(expected, native)
        self.assertEqual(["0000000000000001"], json.loads(native[1])["cases"][0]["rendered_ids"])

        dotted["cases"][0]["request"] = "Review src/..codec"
        self.load(dotted)
        self.assertEqual(
            invoke(dotted_args, selected_path=with_python, zone="UTC0", backend="python"),
            invoke(dotted_args, selected_path=with_python, zone="UTC0"),
        )

        for columns, flag in (("80", "--help"), ("48", "-h"), ("120", "--hel")):
            with self.subTest(columns=columns, flag=flag):
                expected = invoke([flag], selected_path=with_python, zone="UTC0", backend="python", COLUMNS=columns)
                native = invoke([flag], selected_path=empty, zone="UTC0", COLUMNS=columns)
                self.assertEqual(0, native[0], native[2])
                self.assertEqual(expected, native)
        multilingual = project / "multilingual.json"
        document = json.loads(evaluator.DEFAULT_FIXTURE.read_text(encoding="utf-8"))
        document["cases"][0]["request"] += " café Über 中文 漢字"
        multilingual.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
        multilingual_args = ["--fixture", multilingual.name]
        reference = invoke(multilingual_args, selected_path=with_python, zone="UTC0", backend="python")
        self.assertEqual(0, reference[0], reference[2])
        self.assertEqual(reference, invoke(multilingual_args, selected_path=empty, zone="UTC0"))
        colored = {"FORCE_COLOR": "1"}
        self.assertEqual(
            invoke(["--help"], selected_path=with_python, zone="UTC0", backend="python", **colored),
            invoke(["--help"], selected_path=with_python, zone="UTC0", **colored),
        )
        broken = project / "broken.json"
        broken.symlink_to(project / "missing.json")
        directory = project / "fixture directory"
        directory.mkdir()
        wrong_schema = project / "schema.json"
        wrong_schema.write_text('{"schema_version": true}', encoding="utf-8")
        bad_json = project / "invalid.json"
        bad_json.write_bytes('{"name": "한글",\r\n "value": }'.encode())
        diagnostics = (
            ["--fi"], ["--engine-root"],
            ["--fixture=./missing//quote'file.json"],
            ["--fixture", directory.name + "/"], ["--fixture="],
            ["--fixture=" + broken.name], ["--fixture", wrong_schema.name], ["--fixture", bad_json.name],
        )
        for args in diagnostics:
            with self.subTest(native_error=args):
                expected = invoke(args, selected_path=with_python, zone="UTC0", backend="python", COLUMNS="48")
                native = invoke(args, selected_path=empty, zone="UTC0", COLUMNS="48")
                self.assertEqual((2, b""), native[:2], native[2])
                self.assertEqual(expected, native)

        trailing = project / "trailing.json"
        trailing.write_text('{"schema_version":1,}', encoding="utf-8")
        malformed = project / "invalid-utf8.json"
        malformed.write_bytes(b'{"name":"\xff"}')
        invalid_utf8_args = ["--fixture", malformed.name]
        invalid_utf8 = invoke(invalid_utf8_args, selected_path=empty, zone="UTC0")
        self.assertEqual(2, invalid_utf8[0], invalid_utf8[2])
        self.assertEqual(invoke(invalid_utf8_args, selected_path=with_python, zone="UTC0", backend="python"),
                         invalid_utf8)
        historic = project / "historical"
        historic.mkdir()
        (historic / "agent_project_memory.py").write_text(
            "def _digest(record): return 'historical'\n"
            "def _recall(*args, **kwargs): return []\n"
            "def recall_lines(*args, **kwargs): return []\n", encoding="utf-8")
        historic_args = ["--engine-root", str(historic)]
        historic_report = invoke(historic_args, selected_path=with_python, zone="UTC0")
        self.assertEqual(0, historic_report[0], historic_report[2])
        self.assertEqual([], json.loads(historic_report[1])["cases"][0]["ranked_ids"])
        self.assertEqual(historic_report, invoke(historic_args, selected_path=with_python, zone="UTC0", backend="python"))
        for args in (["--unsupported"], ["--fixture", "--help"], ["--fixture", trailing.name],
                     ["--fixture", malformed.name], ["--help=1"], ["--"], ["--help", "--unsupported"]):
            with self.subTest(fallback=args):
                expected = invoke(args, selected_path=with_python, zone="UTC0", backend="python")
                self.assertEqual(expected, invoke(args, selected_path=with_python, zone="UTC0"))

    def test_native_records_match_python_order_digest_and_calendar_overflow(self):
        from native_launcher_support import NATIVE
        from native_pretool_support import environment, prepare

        if not NATIVE.is_file():
            self.skipTest("source-bound native fixture unavailable")
        base = Path(self.directory.name)
        prepare(base)
        engine = evaluator.load_engine(evaluator.SCRIPTS)
        items = self.fixture["records"]
        items[0] = {"id": items[0]["id"], "review_in_days": 1,
                    "body": '한글 "quote" \\ 🚀 é', "source": "synthetic fixture",
                    "scope": "all", "status": "approved", "not_when": "예외"}
        items[1]["review_in_days"] = -1
        with patch.dict(os.environ, environment(base), clear=True):
            for today, expected_date in (
                (date(2000, 2, 28), "2000-02-29"),
                (date(2100, 2, 28), "2100-03-01"),
                (date(2024, 12, 31), "2025-01-01"),
                (date(2024, 1, 1), "2024-01-02"),
            ):
                with self.subTest(today=today):
                    expected = evaluator._python_records(engine, items, today)
                    native = evaluator._native_records(items, today)
                    self.assertEqual(json.dumps(expected, ensure_ascii=False),
                                     json.dumps(native, ensure_ascii=False))
                    self.assertEqual(expected_date, native[0]["review_on"])
                    self.assertNotIn("review_in_days", native[0])
                    self.assertEqual("active", native[1]["status"])
                    self.assertEqual("task", native[1]["scope"])
            for today in (date.min, date.max):
                with self.subTest(today=today):
                    self.assertIsNone(evaluator._native_records(items, today))
                    with self.assertRaises(OverflowError):
                        evaluator._evaluation_records(engine, items, today, native=True)

    def test_native_recall_batch_keeps_ranked_ids_when_unicode_budget_skips_rows(self):
        from native_launcher_support import NATIVE
        from native_pretool_support import environment, prepare

        if not NATIVE.is_file():
            self.skipTest("source-bound native fixture unavailable")
        base = Path(self.directory.name)
        prepare(base)
        engine = evaluator.load_engine(evaluator.SCRIPTS)
        items = self.fixture["records"]
        items[0]["body"] = "큰 기록 🚀 " * 12
        items[1]["body"] = "짧은 기록 🚀"
        case = self.fixture["cases"][0]
        case["request"] = ""
        records = evaluator._python_records(engine, items, date.today())
        short = {key: records[1][key] for key in ("id", "body", "source", "review_on")}
        budget = len(json.dumps(short, ensure_ascii=False))

        env = environment(base)
        with patch.object(engine, "MAX_RECALL_ITEMS", 1), patch.object(engine, "MAX_RECALL_CHARS", budget):
            with patch.dict(os.environ, {**env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
                expected = evaluator._python_metrics(evaluator._observe(engine, [case], ROOT, records))
            with patch.dict(os.environ, env, clear=True):
                native = evaluator._native_recall_metrics(engine, [case], records)
                unsupported = dict(case, id="unsupported", scope=None)
                self.assertIsNone(evaluator._native_recall_metrics(engine, [case, unsupported], records))
                self.assertIsNone(evaluator._native_recall_metrics(engine, [case] * 200, records * 100))
                with patch.object(evaluator, "date") as clock:
                    clock.today.side_effect = [date(2024, 1, 1), date(2024, 1, 2)]
                    self.assertIsNone(evaluator._native_recall_metrics(engine, [case], records))
        self.assertEqual(json.dumps(expected), json.dumps(native))
        self.assertEqual([record["id"] for record in records], native["cases"][0]["ranked_ids"])
        self.assertEqual([short["id"]], native["cases"][0]["rendered_ids"])
        self.assertEqual(budget, native["total_payload_characters"])
        self.assertEqual(0.5, native["metrics"]["recall"])

    def test_native_validation_preserves_first_errors_and_unsupported_profile_fallback(self):
        from native_launcher_support import NATIVE
        from native_pretool_support import environment, prepare

        if not NATIVE.is_file():
            self.skipTest("source-bound native fixture unavailable")
        base = Path(self.directory.name)
        prepare(base)
        with patch.dict(os.environ, environment(base), clear=True):
            valid = copy.deepcopy(self.fixture)
            valid["records"][0].update(replaces=valid["records"][1]["id"], review_in_days=-365)
            valid["cases"][0].update(request="", target_summary="한글 🚀 é")
            self.path.write_text(json.dumps(valid), encoding="utf-8")
            with patch.object(evaluator, "_validate_fixture", side_effect=AssertionError("native validation missing")):
                self.assertEqual(valid, evaluator.load_fixture(self.path, native=True))

            def second_record_invalid(fixture):
                fixture["records"][0]["replaces"] = "ffffffffffffffff"
                fixture["records"][1]["id"] = "000000000000000A"

            def reference_before_case(fixture):
                fixture["records"][0]["replaces"] = fixture["records"][0]["id"]
                fixture["cases"][0]["target_paths"] = None

            changes = (
                lambda fixture: fixture.update(schema_version=True, description="\u00a0"),
                lambda fixture: fixture.update(schema_version=1.0),
                lambda fixture: fixture.update(description="\u00a0"),
                lambda fixture: fixture["records"][0].update(status=None),
                lambda fixture: fixture["records"][0].update(review_in_days=366),
                lambda fixture: fixture["records"][0].update(review_in_days=-365.0),
                second_record_invalid,
                reference_before_case,
                lambda fixture: fixture["cases"][0].update(request=None, target_paths=None),
                lambda fixture: fixture["cases"][0].update(target_paths=None),
                lambda fixture: fixture["cases"][0]["expected_relevant"].append(fixture["records"][0]["id"]),
            )
            for mutate in changes:
                fixture = copy.deepcopy(valid)
                mutate(fixture)
                self.path.write_text(json.dumps(fixture), encoding="utf-8")
                with self.subTest(mutation=mutate), self.assertRaises(ValueError) as python:
                    evaluator.load_fixture(self.path)
                with patch.object(evaluator, "_validate_fixture", side_effect=AssertionError("native validation missing")):
                    with self.assertRaises(ValueError) as native:
                        evaluator.load_fixture(self.path, native=True)
                self.assertEqual(str(python.exception), str(native.exception))

            self.path.write_text(json.dumps(valid), encoding="utf-8")
            with (patch.object(evaluator.unicodedata, "unidata_version", "unsupported"),
                  patch.object(evaluator, "_validate_fixture", wraps=evaluator._validate_fixture) as fallback):
                self.assertEqual(valid, evaluator.load_fixture(self.path, native=True))
                fallback.assert_called_once_with(valid)

    def test_native_metrics_count_raw_unicode_and_keep_empty_denominators(self):
        from native_launcher_support import NATIVE
        from native_pretool_support import environment, prepare

        if not NATIVE.is_file():
            self.skipTest("source-bound native fixture unavailable")
        base = Path(self.directory.name)
        prepare(base)
        expected = "0000000000000001"
        rendered = "0000000000000002"
        raw = '{"id": "' + rendered + '", "text": "한국 🚀 é \\u0041"}'
        observations = [
            ({"id": "empty", "category": "retrieval", "expected_relevant": []}, [], [], []),
            ({"id": "listing", "category": "listing", "expected_relevant": [expected]},
             [expected, rendered], [rendered], [raw]),
        ]
        python = evaluator._python_metrics(observations)
        with patch.dict(os.environ, environment(base), clear=True):
            with patch.object(evaluator, "_python_metrics", side_effect=AssertionError("native metrics missing")):
                native = evaluator._native_metrics(iter(observations))
        self.assertEqual(python, native)
        self.assertEqual(len(raw), native["total_payload_characters"])
        self.assertEqual(0, native["metrics"]["payload_characters"])
        self.assertIsNone(native["metrics"]["precision"])
        self.assertIsNone(native["metrics"]["recall"])

    def test_native_loader_preserves_numeric_types_duplicate_order_and_python_file_errors(self):
        from native_launcher_support import NATIVE
        from native_pretool_support import environment, prepare

        if not NATIVE.is_file():
            self.skipTest("source-bound native fixture unavailable")
        base = Path(self.directory.name)
        prepare(base)
        fixture_json = json.dumps(self.fixture, ensure_ascii=False)
        raw = ('{\r\n"extra":{"first":1,"second":-0.0,"first":-0,'
               '"max":18446744073709551615,"float":1.0},\r' + fixture_json[1:]).encode()
        self.path.write_bytes(raw)
        expected = evaluator.load_fixture(self.path)
        with patch.dict(os.environ, environment(base), clear=True):
            with patch.object(type(self.path), "read_text", side_effect=AssertionError("Python read")):
                loaded = evaluator.load_fixture(self.path, native=True)
            self.assertEqual(json.dumps(expected), json.dumps(loaded))
            self.assertEqual(["first", "second", "max", "float"], list(loaded["extra"]))
            self.assertIs(int, type(loaded["extra"]["first"]))
            self.assertIs(float, type(loaded["extra"]["float"]))
            self.assertEqual(-1.0, math.copysign(1.0, loaded["extra"]["second"]))

            fallback_inputs = (
                raw.replace(b"18446744073709551615", b"18446744073709551616"),
                raw.replace(b"1.0", b"NaN"),
                raw + b" " * (512 * 1024),
            )
            read_text = type(self.path).read_text
            for data in fallback_inputs:
                self.path.write_bytes(data)
                expected = evaluator.load_fixture(self.path)
                with patch.object(type(self.path), "read_text", autospec=True, side_effect=read_text) as fallback:
                    loaded = evaluator.load_fixture(self.path, native=True)
                    fallback.assert_called_once_with(self.path, encoding="utf-8")
                self.assertEqual(json.dumps(expected), json.dumps(loaded))

            cases = ((b"{", json.JSONDecodeError), (b"\xff", UnicodeDecodeError),
                     (b"\xef\xbb\xbf" + raw, json.JSONDecodeError), (None, FileNotFoundError))
            for data, error in cases:
                if data is None:
                    self.path.unlink()
                else:
                    self.path.write_bytes(data)
                with self.subTest(error=error), self.assertRaises(error) as legacy:
                    evaluator.load_fixture(self.path)
                with self.assertRaises(error) as native:
                    evaluator.load_fixture(self.path, native=True)
                self.assertEqual(str(legacy.exception), str(native.exception))


if __name__ == "__main__":
    unittest.main()
