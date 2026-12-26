"""Offline Figma validator: exact reference output, refusals and no-Python proof."""
import copy
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
import random
import shlex
import shutil
import struct
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from native_pretool_support import PROJECT, environment, prepare, result
from native_launcher_support import copied_build_root
from test_figma_validate import _valid_summary, _valid_v4_summary


class LoadedFigmaReceipt(unittest.TestCase):
    def test_individual_style_packet_and_decline(self):
        import figma_style_parse as parser
        item = {"style_type": "FILL", "node_id": "2-3"}
        styles = {"meta": {"styles": [{"style_type": "TEXT"}, item, item]}}
        docs = {"2:3": {"fills": [], "children": [1]}}
        parse = parser.StyleParser.parse_named_color_styles
        with patch.object(parser, "extraction_rows", return_value=None):
            expected = parse(styles, docs)
        self.assertEqual([row["nodeId"] for row in expected], ["2:3", "2:3"])
        with patch.object(parser, "extraction_rows", return_value=expected) as probe:
            self.assertEqual(parse(styles, docs), expected)
            probe.assert_called_once_with("figma-named-fill", {"named": [
                [item, item], {"2:3": {"fills": []}}]}, parser.__file__)
        with patch.object(parser, "extraction_rows", side_effect=[[{}, {}], None]):
            self.assertEqual(parse(styles, docs), expected)

    def test_variable_projection_preserves_duplicate_ids_and_fallback(self):
        import figma_variable_parse as parser

        source = {"meta": {"variables": {
            "first": {"id": "x", "name": "old", "description": "x" * (1024 * 1024)},
            "second": {"id": "x", "name": "new", "valuesByMode": {"m": {"hex": "red"}}},
            "link": {"valuesByMode": {"m": {"type": "VARIABLE_ALIAS", "id": "x"}}},
        }}}
        expected = parser._parse_variables_reference(source)

        def probe(operation, payload, path):
            self.assertEqual(operation, "figma-variables")
            self.assertLess(len(json.dumps(payload)), 512)
            return {"variables_json": json.dumps(parser._parse_variables_reference(payload))}

        with patch.object(parser, "_probe", probe):
            self.assertEqual(expected, parser.parse_variables(source))
        with patch.object(parser, "_probe", return_value={"variables_json": "{"}), patch.object(
                parser, "_parse_variables_reference", wraps=parser._parse_variables_reference) as fallback:
            self.assertEqual(expected, parser.parse_variables(source))
            self.assertIs(fallback.call_args.args[0], source)

    def test_loaded_status(self):
        import figma_validate
        for code in (0, 1):
            with patch.object(figma_validate, "_probe", return_value={"code": code, "report": "report"}) as probe:
                self.assertEqual(("report", code), figma_validate._native_loaded_report({}))
                self.assertEqual(("figma-validate-loaded", {}), probe.call_args.args[:2])
        for receipt in (None, {"code": True, "report": "bad"}, {"code": 2, "report": "bad"},
                        {"code": 0, "report": None}, {"report": "old", "problems": []}):
            with patch.object(figma_validate, "_probe", return_value=receipt):
                self.assertIsNone(figma_validate._native_loaded_report({}))


class NativeFigmaValidate(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="native-figma-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.entry, self.project = prepare(self.base)
        self.env = environment(self.base)
        self.empty_path = self.base / "no-executables"
        self.empty_path.mkdir()
        self.summary = self.base / "summary 한글.json"

    def cache_extractor(self, script):
        entry = (Path(self.env["HOME"]) / ".moru/addons/figma-handoff"
                 / "moru-figma-handoff-v0.1.0/moru-figma-handoff")
        scripts = entry.parent / "scripts"
        scripts.mkdir(parents=True)
        (scripts / "figma-handoff.py").write_text(script)
        entry.write_text('#!/bin/sh\nexec "${0%/*}/scripts/figma-handoff.py" "$@"\n')
        (scripts / "figma-handoff.py").chmod(0o700)
        entry.chmod(0o700)

    def call(self, args, backend="auto", **overrides):
        env = {**self.env, "MORU_LAUNCHER_BACKEND": backend, **overrides}
        env = {k: v for k, v in env.items() if v is not None}
        return subprocess.run([str(self.entry), "figma-validate", *args],
            cwd=self.project, env=env,
            stdin=subprocess.DEVNULL, capture_output=True, timeout=20)

    def parity(self, payload):
        self.summary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        before = self.summary.read_bytes()
        args = [str(self.summary)]
        expected = self.call(args, backend="python")
        self.assertIn(expected.returncode, (0, 1), expected.stderr)
        self.assertEqual(result(expected), result(self.call(args)))
        self.assertEqual(result(expected), result(self.call(args, PATH=str(self.empty_path))))
        self.assertEqual(before, self.summary.read_bytes())
        self.assertTrue(expected.stdout.endswith(b"\n\n"))
        return expected

    def test_valid_and_nonobject_summaries(self):
        for payload in (_valid_summary(), _valid_v4_summary(), [], None, False, 123, "text"):
            with self.subTest(payload=payload):
                self.parity(payload)

    def test_extractor_dry_run_resolves_targets_through_real_probe(self):
        executable = self.entry.with_name("moru-hook-native")
        real = executable.with_name("original-native")
        executable.rename(real)
        log = self.base / "target-probes"
        executable.write_text(f'#!/bin/sh\n{shlex.quote(str(real))} "$@"\nstatus=$?\n'
                              f'printf "%s %s\\n" "$3" "$status" >> {shlex.quote(str(log))}\nexit "$status"\n')
        executable.chmod(0o700)
        script = PROJECT / "scripts/figma-handoff/figma-handoff.py"
        env = {**self.env, "PATH": str(self.empty_path), "SYNTHETIC_ABSENT_TOKEN": ""}
        options = ["--file-key", "FILE", "--node-id", "5-6", "--name", "한글 Release / A",
                   "--out", "출력 dir", "--format", "svg", "--scale", "1.25", "--max-assets", "17",
                   "--max-flow-depth", "0", "--timeout", "13", "--no-images", "--export-assets",
                   "--include-image-fills", "--token-env", "SYNTHETIC_ABSENT_TOKEN"]
        cases = [
            (["--url", "https://www.figma.com/file/F/A?node_id=7-8&node-id=1-2&node-id=3-4",
              "--node-id", "9-9", "--file-key", "IGNORED"], ("F", "1:2"), 0),
            (["--url", "https://www.figma.com/design/D/F?node-id=I2%252D3%253B4%252D5"], ("D", "I2:3;4:5"), 0),
            (["--url", "https://www.figma.com/proto/P/S?node-id=&node_id=5-6"], ("P", "5:6"), 0),
            (["--url", "https://www.figma.com/design/EMPTY/S"], None, 0),
            (["--url", "https://[::1]/design/UNUSUAL/S?node-id=1-2"], ("UNUSUAL", "1:2"), 125),
            (options, ("FILE", "5:6"), 0),
        ]
        for args, target, probe_status in cases:
            command = [sys.executable, "-B", str(script), "--dry-run", *args]
            with self.subTest(args=args):
                log.write_text("")
                expected = subprocess.run(command, env={**env, "MORU_LAUNCHER_BACKEND": "python"}, cwd=self.project,
                                          capture_output=True, timeout=8)
                self.assertEqual("", log.read_text())
                observed = subprocess.run(command, env=env, cwd=self.project, capture_output=True, timeout=8)
                self.assertEqual(result(expected), result(observed))
                probes = [f"figma-plan {probe_status}"]
                if probe_status == 125:
                    probes.append("figma-target 125")
                self.assertEqual(probes, log.read_text().splitlines())
                if target is None:
                    self.assertNotEqual(0, observed.returncode)
                    self.assertIn(b"Missing Figma node id.", observed.stderr)
                else:
                    self.assertEqual(0, observed.returncode, observed.stderr)
                    plan = json.loads(observed.stdout)
                    self.assertEqual(target, (plan["fileKey"], plan["startNodeId"]))
        huge_args = [sys.executable, "-B", str(script), "--dry-run", *options, "--max-assets", str(10**80)]
        log.write_text("")
        expected = subprocess.run(huge_args, env={**env, "MORU_LAUNCHER_BACKEND": "python"}, cwd=self.project,
                                  capture_output=True, timeout=8)
        observed = subprocess.run(huge_args, env=env, cwd=self.project, capture_output=True, timeout=8)
        self.assertEqual(result(expected), result(observed))
        self.assertEqual(10**80, json.loads(observed.stdout)["maxAssets"])
        self.assertEqual(["figma-plan 0"], log.read_text().splitlines())

        log.write_text("")
        missing = subprocess.run([sys.executable, "-B", str(script), *options], env=env, cwd=self.project,
                                 capture_output=True, timeout=8)
        self.assertEqual((2, b"", b"ERROR: Set SYNTHETIC_ABSENT_TOKEN before running this command.\n"), result(missing))
        self.assertEqual(["figma-target 0"], log.read_text().splitlines())

    def test_public_handoff_alias_dry_run_without_python(self):
        target = ["--file-key", "FILE", "--node-id", "1-2"]
        env = {**self.env, "SYNTHETIC_ABSENT_TOKEN": ""}

        def invoke(args, backend="auto", **extra):
            return subprocess.run([str(self.entry), "figma-handoff", *args], cwd=self.project,
                                  env={**env, "MORU_LAUNCHER_BACKEND": backend, **extra},
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=8)

        for args in ([*target, "--dry-run"],
                     ["--dry-run", "--url", "https://www.figma.com/design/FILE/A?node-id=4-5",
                      "--name", "한글 A / B", "--out", "결과 dir", "--scale", "1.25", "--format", "pdf",
                      "--max-assets", "0", "--max-flow-depth", "0", "--timeout", "7", "--no-images",
                      "--include-image-fills", "--export-assets"]):
            with self.subTest(args=args):
                expected = invoke(args, "python")
                self.assertEqual(0, expected.returncode, expected.stderr)
                self.assertEqual(result(expected), result(invoke(args, PATH=str(self.empty_path))))
        for args in ([*target, "--dry-run", "--scale", "invalid"], [*target, "--dry-run", "--unexpected"]):
            with self.subTest(args=args):
                expected = invoke(args, "python")
                self.assertEqual(2, expected.returncode)
                self.assertEqual(result(expected), result(invoke(args)))
                self.assertEqual(127, invoke(args, PATH=str(self.empty_path)).returncode)
        abbreviated = [*target, "--dry"]
        expected = invoke(abbreviated, "python")
        self.assertEqual(0, expected.returncode, expected.stderr)
        self.assertEqual(result(expected), result(invoke(abbreviated)))
        self.assertFalse((Path(self.env["HOME"]) / ".moru/addons").exists())
        self.assertFalse((self.project / "결과 dir").exists())

    def test_public_handoff_uses_cached_addon_and_preserves_arguments(self):
        self.cache_extractor("#!/bin/sh\nprintf '%s\\n' \"$@\"\nexit 19\n")
        fake_git = self.empty_path / "git"
        fake_git.write_text("#!/bin/sh\nexit 97\n")
        fake_git.chmod(0o700)
        args = ["--file-key", "FILE", "--node-id", "1-2", "--name", "한글 A / B"]
        observed = subprocess.run([str(self.entry), "figma-handoff", *args], cwd=self.project,
                                  env={**self.env, "PATH": str(self.empty_path)},
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=8)
        self.assertEqual((19, "".join(f"{arg}\n" for arg in ["extract", *args]).encode(), b""),
                         result(observed))

    def test_public_live_smoke_alias_handles_offline_dispatch(self):
        clean = {k: v for k, v in self.env.items()
                 if k not in ("FIGMA_TOKEN", "FIGMA_SMOKE_URL", "MOCK_TOKEN",
                              "FORCE_COLOR", "PYTHON_COLORS", "LANGUAGE")}

        def invoke(args, backend="auto", **extra):
            return subprocess.run([str(self.entry), "figma-live-smoke", *args], cwd=self.project,
                                  env={**clean, "MORU_LAUNCHER_BACKEND": backend, **extra},
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=8)

        for args, variable, env in (([], "FIGMA_TOKEN", {}), (["--quick"], "FIGMA_TOKEN", {"FIGMA_TOKEN": ""}),
                                    (["--q", "--tok", "MOCK_TOKEN"], "MOCK_TOKEN", {}),
                                    (["--scale= +٢_١e-1 "], "FIGMA_TOKEN", {}),
                                    (["--scale", " １_２.５ "], "FIGMA_TOKEN", {}),
                                    (["--token-env", "MOCK_TOKEN"], "MOCK_TOKEN", {"FIGMA_TOKEN": "synthetic"})):
            with self.subTest(args=args):
                expected = invoke(args, "python", **env)
                self.assertEqual((0, f"SKIP: {variable} is not set — live smoke needs network + token.\n".encode(),
                                  b""), result(expected))
                self.assertEqual(result(expected), result(invoke(args, PATH=str(self.empty_path), **env)))
        for width in ("80", "120"):
            for args in (["--help"], ["-h"], ["--he"]):
                with self.subTest(args=args, width=width):
                    options = {"COLUMNS": width, "LC_ALL": "C"}
                    expected = invoke(args, "python", **options)
                    self.assertEqual(0, expected.returncode, expected.stderr)
                    self.assertEqual(result(expected), result(invoke(args, PATH=str(self.empty_path), **options)))
        for args, env in ((["--scale", "invalid"], {}), (["--scale", "1__2"], {}), (["--unknown"], {})):
            with self.subTest(args=args):
                expected = invoke(args, "python", **env)
                self.assertEqual(2, expected.returncode)
                self.assertEqual(result(expected), result(invoke(args, **env)))
                self.assertEqual(127, invoke(args, PATH=str(self.empty_path), **env).returncode)

        for args, url_env in (([], {}), ([], {"FIGMA_SMOKE_URL": ""}),
                              (["--url="], {"FIGMA_SMOKE_URL": "unused"})):
            with self.subTest(args=args, url_env=url_env):
                env = {"FIGMA_TOKEN": "synthetic", **url_env}
                expected = invoke(args, "python", **env)
                self.assertEqual(2, expected.returncode, expected.stderr)
                self.assertEqual(result(expected), result(invoke(args, PATH=str(self.empty_path), **env)))
        if os.name == "posix":
            actual = invoke([], PATH=str(self.empty_path), FIGMA_TOKEN="synthetic",
                            FIGMA_SMOKE_URL=b"\xff")
            self.assertEqual(127, actual.returncode, actual.stderr)

    def test_public_live_smoke_runs_synthetic_extractor_once_and_cleans_up(self):
        import live_smoke

        stub = self.empty_path / "python3"
        log = self.base / "extractor-args.jsonl"
        fixture = self.base / "bundle"
        (fixture / "summary").mkdir(parents=True)
        (fixture / "summary/design-summary.json").write_text(json.dumps(_valid_summary()))
        (fixture / "frames").mkdir()
        (fixture / "frames/1.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(8) + struct.pack(">II", 1, 1))
        (fixture / "assets").mkdir()
        (fixture / "assets/1.svg").touch()
        stub.write_text(f"#!{sys.executable}\n" + '''import json, os, shutil, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ["TEST_LOG"]).open("a") as records:
    print(json.dumps(args), file=records)
if len(args) == 5 and Path(args[0]).name == "live_smoke.py" and args[1] == "--moru-inspect-bundle":
    os.execv(sys.executable, [sys.executable, *args])
if not args or Path(args[0]).name not in ("figma-handoff.py", "extract"):
    sys.exit(94)
root = Path(args[args.index("--out") + 1])
assert root.is_dir()
print("  " + "표" * 610 + "  ")
print("  " + "오" * 810 + "  ", file=sys.stderr)
if os.environ["TEST_CHILD_STATUS"] == "fail":
    sys.exit(19)
shutil.copytree(os.environ["TEST_BUNDLE"], root / "smoke")
if os.environ["TEST_CHILD_STATUS"] == "compat":
    (root / "smoke/frames/link.png").symlink_to("1.png")
''')
        stub.chmod(0o700)
        self.cache_extractor(stub.read_text())
        url = "https://example.invalid/synthetic"
        for quick, status in ((False, "success"), (True, "success"), (False, "fail"), (True, "compat")):
            args = ["--token-env", "MOCK_TOKEN", "--scale", "1.25", "--url", url] + (["--quick"] if quick else [])
            env = {**self.env, "PATH": str(self.empty_path), "MOCK_TOKEN": "synthetic", "TEST_LOG": str(log),
                   "TEST_CHILD_STATUS": status, "TEST_BUNDLE": str(fixture)}
            stdout, stderr = io.StringIO(), io.StringIO()
            with self.subTest(quick=quick, status=status), patch.dict(os.environ, {
                    **env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True), patch.object(
                    sys, "executable", str(stub)), patch.object(sys, "argv", ["live_smoke.py", *args]), \
                    redirect_stdout(stdout), redirect_stderr(stderr):
                expected_code = live_smoke.main()
            self.assertEqual(int(status == "fail"), expected_code, stderr.getvalue())
            log.write_text("")
            observed = subprocess.run([str(self.entry), "figma-live-smoke", *args], env=env, cwd=self.project,
                                      capture_output=True, stdin=subprocess.DEVNULL, timeout=8)
            self.assertEqual((expected_code, stdout.getvalue().encode(), stderr.getvalue().encode()), result(observed))
            records = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual(2 if status == "compat" else 1, len(records))
            child = records[0]
            out = Path(child[child.index("--out") + 1])
            self.assertEqual(["extract", "--url", url, "--name", "smoke", "--out", str(out),
                              "--scale", "1.25", "--token-env", "MOCK_TOKEN"] +
                             ([] if quick else ["--export-assets"]), child)
            self.assertFalse(out.exists())
            if status == "compat":
                self.assertEqual([str(Path(live_smoke.__file__).resolve()), "--moru-inspect-bundle",
                                  str(out / "smoke"), "1", "1.25"], records[1])

    def test_native_paint_candidates_preserve_binding_indices_and_gradient_sources(self):
        import figma_color_analysis as color

        red = {"r": 1, "g": 0, "b": 0}
        solid = {"type": "SOLID", "color": red}
        gradient = {"type": "GRADIENT_LINEAR", "opacity": 0, "gradientStops": [{"position": 0, "color": red}]}
        nodes = [{"name": "먼저", "boundVariables": {"fills": ["wrong", "wrong", "node", "wrong"]},
                  "background": [gradient], "fills": [{**solid, "visible": False}, {**solid, "opacity": 0},
                                                      solid, {**solid, "boundVariables": {"color": {"id": "paint"}}}]},
                 {"name": "다음", "strokes": [gradient, solid], "backgroundColor": red}]
        variables = {"collections": [{"id": "C", "name": "색"}],
                     "variables": [{"id": key, "collectionId": "C", "name": key} for key in ("node", "paint")]}
        with patch.dict(os.environ, {**self.env, "PATH": str(self.empty_path)}, clear=True), patch.object(
                color, "_summarize_colors", side_effect=AssertionError("Python colors")), patch.object(
                color, "_summarize_gradients", side_effect=AssertionError("Python gradients")), patch.object(
                subprocess, "run", wraps=subprocess.run) as child:
            colors, gradients, effects = color.ColorAnalysis.summarize_paint_effect_candidates(nodes, variables)
        child.assert_called_once()
        self.assertEqual("figma-paint-candidates", child.call_args.args[0][-1])
        self.assertEqual([], effects)
        self.assertEqual([{"hex": "#FF0000", "count": 4, "sources": ["먼저 (fills)", "다음 (strokes)", "다음 (backgroundColor)"],
                           "boundVariableIds": ["node", "paint"], "boundVariableNames": ["색/node", "색/paint"]}], colors)
        self.assertEqual([{"type": "GRADIENT_LINEAR", "stops": [{"position": 0, "hex": "#FF000000"}],
                           "handlePositions": [], "count": 2, "sources": ["먼저 (background)", "다음 (strokes)"]}], gradients)

    def test_native_paint_candidate_compatibility_cases(self):
        import figma_color_analysis as color

        cases = {
            "decimal channels and opacity": [
                {"type": "SOLID", "color": {"r": " 1e0 ", "g": ".5", "b": "0", "a": ".5"},
                 "opacity": "+.5"},
            ],
            "iterable gradient stops and handles": [
                {"type": "GRADIENT_LINEAR", "gradientStops": {"ignored": {}},
                 "gradientHandlePositions": "ignored"},
            ],
        }
        for label, fills in cases.items():
            with self.subTest(case=label):
                nodes = [{"name": "sample", "fills": fills}]
                expected = (color._summarize_colors(nodes, {}), color._summarize_gradients(nodes), [])
                with patch.dict(os.environ, self.env, clear=True), patch.object(
                        color, "_summarize_colors", side_effect=AssertionError("Python colors")), patch.object(
                        color, "_summarize_gradients", side_effect=AssertionError("Python gradients")):
                    self.assertEqual(expected, color.ColorAnalysis.summarize_paint_effect_candidates(nodes, {}))

    def test_native_variable_compatibility_cases(self):
        import figma_variable_parse as parser

        def alias(target):
            return {"type": "VARIABLE_ALIAS", "id": target}

        def row(key, value):
            return {"id": key, "valuesByMode": {"m": value}}

        chain = {str(i): row(str(i), alias(str(i + 1))) for i in range(140)}
        chain["140"] = row("140", {"hex": "#FF0000"})
        cases = {
            "mixed color channels": {"variables": {"v": {
                **row("v", {"r": "　０.５　", "g": "0.2_5", "b": "invalid", "a": {}}),
                "resolvedType": "COLOR",
            }}},
            "iterable collection modes": {"variableCollections": {"c": {"modes": {"ignored": {}}}}},
            "deep alias chain": {"variables": chain},
            "structured terminal metadata": {"variables": {
                "alias": row("alias", alias("terminal")), "terminal": row("terminal", {"hex": ["red"]}),
                "other": row("other", alias("named")), "named": row("named", {"aliasName": {"name": "blue"}}),
            }},
        }
        for label, meta in cases.items():
            with self.subTest(case=label):
                payload = {"meta": meta}
                expected = parser._parse_variables_reference(copy.deepcopy(payload))
                with patch.dict(os.environ, self.env, clear=True), patch.object(
                        parser, "_parse_variables_reference", side_effect=AssertionError("Python variables")):
                    self.assertEqual(expected, parser.parse_variables(payload))

    def test_native_effect_candidates_match_reference_order_rounding_and_sources(self):
        import figma_color_analysis as color

        shadow = {"type": "DROP_SHADOW", "color": {"r": 0, "g": 0, "b": 0, "a": 0.25},
                  "offset": {"x": 0.0004, "y": 2.675}, "radius": 4.0, "spread": True}
        nodes = [{"name": "카드", "effects": [shadow, {**shadow, "visible": False}, "skip",
                                             {"type": "LAYER_BLUR", "radius": 8.123}]},
                 {"name": "카드", "effects": [{**shadow, "radius": 4}, {"type": "INNER_SHADOW", "color": {"r": 1}}]},
                 {"effects": [{"type": "BACKGROUND_BLUR"}, {"type": None}, {}]},
                 {"name": "빈", "effects": {}}, {"name": "", "effects": [{"type": "LAYER_BLUR", "radius": 8.123}]}]
        with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            expected = color.ColorAnalysis.summarize_effects(nodes)
        with patch.dict(os.environ, {**self.env, "PATH": str(self.empty_path)}, clear=True), patch.object(
                color, "_summarize_colors", side_effect=AssertionError("Python colors")), patch.object(
                color, "_summarize_gradients", side_effect=AssertionError("Python gradients")), patch.object(
                color, "_summarize_effects", side_effect=AssertionError("Python effects")), patch.object(
                subprocess, "run", wraps=subprocess.run) as child:
            colors, gradients, effects = color.ColorAnalysis.summarize_paint_effect_candidates(nodes, {})
        child.assert_called_once()
        self.assertEqual("figma-paint-candidates", child.call_args.args[0][-1])
        self.assertEqual(([], []), (colors, gradients))
        self.assertEqual(json.dumps(expected, ensure_ascii=False), json.dumps(effects, ensure_ascii=False))
        self.assertEqual([("DROP_SHADOW", 2, ["카드"]), ("LAYER_BLUR", 2, ["카드"])],
                         [(row["type"], row["count"], row["sources"]) for row in effects[:2]])
        self.assertEqual({"type": "DROP_SHADOW", "color": "#00000040", "offsetX": 0, "offsetY": 2.67,
                          "radius": 4, "spread": None}, {k: effects[0][k] for k in effects[0] if k not in ("count", "sources")})
        self.assertEqual({"type": "INNER_SHADOW", "color": None, "offsetX": None, "offsetY": None, "radius": None,
                          "spread": None, "count": 1, "sources": ["카드"]}, effects[2])
        self.assertEqual([{"type": "BACKGROUND_BLUR", "radius": None, "count": 1, "sources": []},
                          {"type": None, "count": 1, "sources": []}, {"type": "", "count": 1, "sources": []}], effects[3:])

    def test_native_effect_decline_keeps_native_paint_and_defers_python_effects(self):
        import figma_color_analysis as color

        red = {"type": "SOLID", "color": {"r": 1, "g": 0, "b": 0}}
        for effect in ({"type": "DROP_SHADOW", "offset": None}, {"type": ["DROP_SHADOW"]}):
            nodes = [{"name": "n", "fills": [red], "effects": [effect]}]
            with self.subTest(effect=effect), patch.dict(os.environ, {**self.env, "PATH": str(self.empty_path)},
                                                         clear=True), patch.object(
                    color, "_summarize_colors", side_effect=AssertionError("Python colors")), patch.object(
                    color, "_summarize_effects", side_effect=AssertionError("eager Python effects")), patch.object(
                    subprocess, "run", wraps=subprocess.run) as child:
                result = color.ColorAnalysis.summarize_paint_effect_candidates(nodes, {})
            child.assert_called_once()
            self.assertEqual(([{"hex": "#FF0000", "count": 1, "sources": ["n (fills)"],
                                "boundVariableNames": [], "boundVariableIds": []}], [], None), result)
            with self.assertRaises((AttributeError, TypeError)):
                color.ColorAnalysis.summarize_effects(nodes)

    def test_native_text_style_groups_and_code_point_run_boundaries(self):
        import figma_color_analysis as color
        import figma_layout_analysis as layout

        base = {"fontFamily": "본문", "fontSize": 15, "fontWeight": 400}
        node = {"id": "1-2", "name": "레이블", "type": "TEXT", "style": base, "characters": "😀A\n끝",
                "styleOverrideTable": {"1": {"fontWeight": 700}, "2": {"fontFamily": None}},
                "characterStyleOverrides": [1, 2, 2, 2, 2, 2, 0]}
        nodes = [node, {"type": "TEXT", "style": base, "characters": "둘째"}]
        with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            expected = (color.ColorAnalysis.summarize_text_styles(nodes), layout.LayoutAnalysis.summarize_text_runs(nodes))
        with patch.dict(os.environ, {**self.env, "PATH": str(self.empty_path)}, clear=True), patch.object(
                color, "_summarize_text_styles_reference", side_effect=AssertionError("Python styles")), patch.object(
                layout, "_summarize_text_runs_reference", side_effect=AssertionError("Python runs")), patch.object(
                subprocess, "run", wraps=subprocess.run) as child:
            styles = color.ColorAnalysis.summarize_text_styles(nodes)
            runs = layout.LayoutAnalysis.summarize_text_runs(nodes)
        self.assertEqual(["figma-text-styles", "figma-text-runs"], [call.args[0][-1] for call in child.call_args_list])
        self.assertEqual(json.dumps(expected, ensure_ascii=False), json.dumps((styles, runs), ensure_ascii=False))
        self.assertEqual([(2, "본문", 400), (1, "본문", 700), (1, None, 400)],
                         [(style["count"], style["fontFamily"], style["fontWeight"]) for style in styles])
        self.assertEqual(["😀A 끝", "둘째"], styles[0]["samples"])
        self.assertEqual([("😀", 0, 1, "본문"), ("A\n끝", 1, 6, None)],
                         [(run["text"], run["range"]["start"], run["range"]["end"], run["resolvedStyle"]["fontFamily"])
                          for run in runs])
        self.assertEqual([15, 15], [run["resolvedStyle"]["fontSize"] for run in runs])

    def test_native_layout_nodes_merge_overlaps_and_keep_ordered_paints(self):
        import figma_layout_analysis as layout

        red = {"r": 1, "g": 0, "b": 0}
        child_node = {"id": "1-2", "type": "RECTANGLE", "name": "처음", "opacity": 0,
                      "absoluteBoundingBox": {"x": 2.675, "width": 7.9998},
                      "fills": [{"type": "SOLID", "color": red}, {"type": "IMAGE", "visible": False},
                                {"type": "GRADIENT_LINEAR", "gradientStops": [{"position": 0.125, "color": red}]},
                                {"type": "IMAGE", "imageRef": "synthetic", "scaleMode": "FIT",
                                 "imageTransform": [[1, 0, 2.675]]}]}
        initial = {"id": "1-1", "name": "first", "children": [child_node]}
        overlap = {"id": "9-9", "visible": False, "opacity": 0, "children": [
            {**initial, "name": "later", "children": [{**child_node, "name": "duplicate"}]}]}
        docs = [initial, overlap]
        with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            expected = layout.LayoutAnalysis.summarize_layout_nodes(docs)
        with patch.dict(os.environ, {**self.env, "PATH": str(self.empty_path)}, clear=True), patch.object(
                layout, "_summarize_layout_nodes_reference", side_effect=AssertionError("Python layout traversal")), \
                patch.object(subprocess, "run", wraps=subprocess.run) as child:
            rows = layout.LayoutAnalysis.summarize_layout_nodes(docs)
        child.assert_called_once()
        self.assertEqual("figma-layout-nodes", child.call_args.args[0][-1])
        self.assertEqual(json.dumps(expected, ensure_ascii=False), json.dumps(rows, ensure_ascii=False))
        self.assertEqual(["1:1", "1:2", "9:9"], [row["id"] for row in rows])
        inherited = ["ancestor:9:9.visible=false", "ancestor:9:9.opacity=0"]
        self.assertEqual(("first", None, 0, inherited), (rows[0]["name"], rows[0]["parentId"], rows[0]["depth"],
                                                         rows[0]["visibilityReasons"]))
        self.assertEqual(["self.opacity=0", *inherited], rows[1]["visibilityReasons"])
        self.assertEqual({"x": 2.67, "width": 8}, rows[1]["absoluteBoundingBox"])
        self.assertEqual([{"type": "SOLID", "hex": "#FF0000"},
                          {"type": "GRADIENT_LINEAR", "gradient": {"type": "GRADIENT_LINEAR",
                           "stops": [{"position": 0.12, "hex": "#FF0000"}], "handlePositions": []}},
                          {"type": "IMAGE", "imageRef": "synthetic", "scaleMode": "FIT", "imageTransform": [[1, 0, 2.67]]}],
                         rows[1]["renderedPaints"]["fills"])

    def test_native_layout_metric_ties_and_visibility_identity(self):
        import figma_layout_analysis as layout
        import figma_visibility_analysis as visibility

        nodes = [{"itemSpacing": 8.0, "cornerRadius": 99, "rectangleCornerRadii": [4, 1.25, 4.0, 1.25],
                  "layoutMode": "VERTICAL"}, {"itemSpacing": 2.675, "cornerRadius": 7,
                  "rectangleCornerRadii": [0, 0, 0], "layoutMode": "HORIZONTAL"},
                 {"itemSpacing": True, "paddingLeft": "3"}, {"itemSpacing": 8}, {"itemSpacing": 2.67}]
        visible = [{"id": "z", "effectiveVisible": True}, {"id": "a", "effectiveVisible": True},
                   {"id": "z", "effectiveVisible": True}, {"id": "x", "effectiveVisible": 1},
                   {"id": "x", "effectiveVisible": 0}, {"effectiveVisible": False},
                   {"id": "z", "name": "숨김", "effectiveVisible": False, "visibilityReasons": ["ancestor"]},
                   {"id": "z", "type": "FRAME", "effectiveVisible": False}]
        with patch.dict(os.environ, {**self.env, "PATH": str(self.empty_path)}, clear=True), patch.object(
                layout, "_summarize_layout_metrics_reference", side_effect=AssertionError("Python metrics")), patch.object(
                visibility, "_build_inventory_reference", side_effect=AssertionError("Python inventory")), patch.object(
                subprocess, "run", wraps=subprocess.run) as child:
            metrics = layout.LayoutAnalysis.summarize_layout_metrics(nodes)
            inventory = layout.LayoutAnalysis.build_implementation_inventory(visible)
        self.assertEqual(["figma-layout-metrics", "figma-visibility-inventory"], [call.args[0][-1] for call in child.call_args_list])
        self.assertEqual(["itemSpacing", "cornerRadius", "layoutMode"], list(metrics))
        self.assertEqual({"itemSpacing": [{"value": "8", "count": 2}, {"value": "2.67", "count": 2}],
                          "cornerRadius": [{"value": "4", "count": 2}, {"value": "1.25", "count": 2},
                                           {"value": "7", "count": 1}],
                          "layoutMode": [{"value": "VERTICAL", "count": 1}, {"value": "HORIZONTAL", "count": 1}]}, metrics)
        self.assertEqual({"renderedNodeIds": ["z", "a", "z"], "excludedNodes": [
            {"id": "z", "name": "숨김", "type": "", "reasons": ["ancestor"]},
            {"id": "z", "name": "", "type": "FRAME", "reasons": []}]}, inventory)

    def test_native_asset_fallback_uses_first_owner_and_counts_screen_hops(self):
        import figma_summary

        icon = {"id": "1-8", "name": "Vector 1", "type": "VECTOR"}
        orphan = {"type": "VECTOR", "name": "no id"}
        inner = {"id": "1:4", "name": "inner", "componentId": "9-2",
                 "children": [{"children": [icon]}]}
        screen = {"id": "1:3", "name": "screen", "children": [inner]}
        outer = {"id": "1:2", "name": "outer", "componentId": "9-1", "children": [screen]}
        top = {"id": "1:1", "name": "top", "children": [outer]}
        second = {"id": "2:1", "name": "later screen", "componentId": "9-3", "children": [dict(icon)]}
        documents = {"0:1": {"id": "0:1", "children": [top]}, "1:3": screen, "2:1": second}
        labels = {"9:1": "outer component", "9:3": "later component"}
        with patch.dict(os.environ, {**self.env, "PATH": str(self.empty_path)}, clear=True), patch.object(
                figma_summary, "_asset_candidates_with_fallback_reference", side_effect=AssertionError("Python ancestry")), \
                patch.object(subprocess, "run", wraps=subprocess.run) as child:
            results, inventory = figma_summary._asset_candidates_with_fallback([icon, orphan], documents, labels)
        child.assert_called_once()
        self.assertEqual("figma-asset-candidates", child.call_args.args[0][-1])
        self.assertTrue(inventory)
        self.assertEqual(["1:8", ""], [row["id"] for row in results])
        self.assertEqual([{"id": "1:4", "name": "inner"}, {"id": "1:2", "name": "outer"}],
                         results[0]["renderFallbackIds"])
        self.assertNotIn("nearestComponentName", results[0])
        self.assertNotIn("renderFallbackIds", results[1])
        self.assertNotIn("nearestComponentName", results[1])

    def test_native_asset_hashes_and_inventory_representative_order(self):
        import figma_asset_analysis as assets

        vector = {"id": "1-1", "type": "VECTOR", "name": "경로",
                  "fills": [{"opacity": 1.0, "color": {"z": 3, "a": 1}}],
                  "fillGeometry": [{"path": "M 0 0", "windingRule": "NONZERO"}]}
        reordered = {**vector, "id": "1-2", "fills": [{"color": {"a": 1, "z": 3}, "opacity": 1.0}],
                     "fillGeometry": [{"windingRule": "NONZERO", "path": "M 0 0"}]}
        paints = [{"type": "IMAGE", "imageRef": ref} for ref in ("z", "a", "z")]
        picture = {"id": "2-1", "type": "RECTANGLE", "name": "Vector 1", "fills": paints[:2], "strokes": paints[2:]}
        nodes = [vector, reordered, picture, {**picture, "id": "2-2", "name": "사진"}, {"id": "skip", "type": "TEXT"}]
        vector_key = "vec:fd70d3e26e79169e6870af674cd11ea54e6df5b7"
        image_key = "img:a,z,z"
        with patch.dict(os.environ, {**self.env, "PATH": str(self.empty_path)}, clear=True), patch.object(
                assets, "_summarize_asset_candidates_reference", side_effect=AssertionError("Python candidates")), patch.object(
                assets, "_build_asset_inventory_reference", side_effect=AssertionError("Python inventory")), patch.object(
                subprocess, "run", wraps=subprocess.run) as child:
            candidates = assets.AssetAnalysis.summarize_asset_candidates(nodes)
            self.assertEqual([vector_key, vector_key, image_key, image_key], [row["dedupKey"] for row in candidates])
            self.assertEqual(["z", "a", "z"], candidates[2]["imageRefs"])
            candidates[2]["nearestComponentName"] = "첫 부모"
            group = [{"id": name, "type": "VECTOR", "dedupKey": "generic", "name": "Group 1",
                      "nearestComponentName": parent} for name, parent in (("3", "처음"), ("4", "다음"), ("5", "셋"))]
            inventory = assets.AssetAnalysis.build_asset_inventory([*candidates, *group])
        self.assertEqual(["figma-asset-candidates", "figma-asset-inventory"], [call.args[0][-1] for call in child.call_args_list])
        self.assertEqual([("generic", 3, "처음", True), (image_key, 2, "사진", False), (vector_key, 2, "경로", False)],
                         [(row["dedupKey"], row["usageCount"], row["name"], row["nameUnclear"]) for row in inventory])
        self.assertEqual(("첫 부모", ["2:1", "2:2"], ["z", "a", "z"]),
                         (inventory[1]["nearestComponentName"], inventory[1]["nodeIds"], inventory[1]["imageRefs"]))

    def test_variable_alias_modes_and_cycles_through_native(self):
        import figma_variable_parse as parser

        def alias(key):
            return {"type": "VARIABLE_ALIAS", "id": key}

        def variable(key, modes, collection="C", kind="COLOR"):
            return {"id": key, "name": key, "variableCollectionId": collection,
                    "resolvedType": kind, "valuesByMode": modes}

        red = {"r": 1, "g": 0, "b": 0, "a": 0.5}
        green = {"r": 0, "g": 1, "b": 0}
        rows = [variable("기본", {"shared": alias("paint"), "other": alias("paint"),
                                "first": alias("unordered"), "missing": alias("absent")}),
                variable("paint", {"z": {"r": 0, "g": 0, "b": 1}, "normal": green, "shared": red}),
                variable("unordered", {"z": red, "a": green}, collection="unset"),
                variable("left", {"m": alias("right")}), variable("right", {"m": alias("left")}),
                variable("number", {"m": 10**40}, kind="FLOAT")]
        payload = {"meta": {"variableCollections": {"C": {"id": "C", "name": "팔레트", "defaultModeId": "normal"}},
                            "variables": {row["id"]: row for row in rows}}}
        with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            expected = parser.parse_variables(payload)
        with patch.dict(os.environ, {**self.env, "PATH": str(self.empty_path)}, clear=True), patch.object(
                parser, "_parse_variables_reference", side_effect=AssertionError("Python variable fallback")), \
                patch.object(subprocess, "run", wraps=subprocess.run) as child:
            actual = parser.parse_variables(payload)
        child.assert_called_once()
        self.assertEqual("figma-variables", child.call_args.args[0][-1])
        self.assertEqual(json.dumps(expected, ensure_ascii=False), json.dumps(actual, ensure_ascii=False))
        variables = {row["id"]: row["valuesByMode"] for row in actual["variables"]}
        modes = variables["기본"]
        self.assertEqual(["#FF000080", "#00FF00", "#FF000080"], [modes[k]["resolvedHex"] for k in ("shared", "other", "first")])
        self.assertEqual("팔레트/paint", modes["shared"]["aliasName"])
        self.assertEqual({"alias": "absent", "aliasId": "absent", "aliasName": "absent"}, modes["missing"])
        self.assertNotIn("resolvedHex", variables["left"]["m"])
        self.assertEqual("팔레트/left", variables["right"]["m"]["aliasName"])
        self.assertEqual(10**40, variables["number"]["m"])

        raw = {"aliasId": "paint"}
        passthrough = variable("custom", {"shared": raw}, kind="FLOAT")
        with patch.dict(os.environ, self.env, clear=True), patch.object(
                parser, "_parse_variables_reference", wraps=parser._parse_variables_reference) as reference:
            parser.parse_variables({"meta": {**payload["meta"], "variables": {"custom": passthrough, "paint": rows[1]}}})
        reference.assert_called_once()
        self.assertEqual("팔레트/paint", raw["aliasName"])
        self.assertEqual("#FF000080", raw["resolvedHex"])

    def test_prototype_interaction_action_order_and_duration_through_native(self):
        import figma_interaction_analysis as analysis

        trigger = {"type": "ON_CLICK"}
        actions = [
            {"type": "NODE", "destinationId": "3-4", "destinationID": "5-6", "destinationNodeID": "7-8",
             "transition": {"duration": 2.675, "easing": {"type": "EASE_IN"}}},
            {"type": "NODE", "destinationID": "5-6", "transition": {"duration": 1.9995}},
            {"type": "NODE", "destinationNodeID": "7-8", "transition": {"duration": 125},
             "metadata": {"largeInteger": 2 ** 80 + 1}},
        ]
        nodes = [{"id": "1-2", "name": "시작", "transitionNodeID": "9-10", "transitionDuration": 375,
                  "interactions": [{"trigger": trigger, "actions": actions}, {"trigger": trigger},
                                   {"trigger": trigger, "actions": "invalid"}, {"actions": [17]}]}]
        with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            expected = analysis.summarize_flow_interactions(nodes)
        with patch.dict(os.environ, {**self.env, "PATH": str(self.empty_path)}, clear=True), patch.object(
                analysis, "_summarize_flow_interactions_reference", side_effect=AssertionError("Python interactions")), \
                patch.object(subprocess, "run", wraps=subprocess.run) as child:
            observed = analysis.summarize_flow_interactions(nodes)
        child.assert_called_once()
        self.assertEqual("figma-prototype-interactions", child.call_args.args[0][-1])
        self.assertEqual(json.dumps(expected, ensure_ascii=False), json.dumps(observed, ensure_ascii=False))
        self.assertEqual([("3:4", "action.destinationId", 2.67), ("5:6", "action.destinationID", 2),
                          ("7:8", "action.destinationNodeID", 0.12), ("9:10", "transitionNodeID", 0.38),
                          ("9:10", "transitionNodeID", 0.38)],
                         [(row["toNodeId"], row["destinationSource"], row["transition"]["durationSeconds"])
                          for row in observed])
        self.assertEqual([*actions, None, None], [row["rawAction"] for row in observed])
        with patch.dict(os.environ, self.env, clear=True), patch.object(
                subprocess, "run", side_effect=AssertionError("nonfinite child launch")), self.assertRaises(OverflowError):
            analysis.summarize_flow_interactions([{"id": "1", "transitionDuration": float("inf")}])

    def test_fidelity_bundle_candidate_and_layout_markdown_sections(self):
        import figma_manifest
        import figma_markdown
        from figma_bundle_output import FigmaBundleOutput
        from figma_report import build_summary
        from test_figma_fidelity_harness import _fixture_documents, _fixture_variables

        summary = build_summary(file_key="FILE", start_node_id="1:1", source_url="",
                                node_documents=_fixture_documents(), flow_edges=[], image_paths={},
                                named_styles={}, style_node_details={}, variables=_fixture_variables(),
                                file_styles={}, warnings=[])
        summary["components"] = [{"componentId": "C", "name": "동작", "usageCount": 1, "instanceNodeIds": [],
                                  "variantProperties": {"모드": "dark"}}]
        args = SimpleNamespace(format="png", scale=1, max_flow_depth=1, no_images=True, include_image_fills=False)
        output = FigmaBundleOutput(self.base / "rich-bundle")
        output.create_directories()
        path = output.root / "summary/design-handoff.md"
        with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            output.persist(copy.deepcopy(summary), [], args)
        expected = path.read_bytes()
        self.assertIn("동작 [모드=dark]".encode(), expected)
        self.assertIn(b"Overlay", expected)
        native_probe = figma_manifest._probe
        receipts = []

        def record(operation, payload, source):
            self.assertEqual("figma-bundle-prepare", operation)
            reply = native_probe(operation, payload, source)
            receipts.append(reply)
            return reply

        refs = {"markdown_candidates": figma_markdown._markdown_candidates_reference,
                "markdown_layout": figma_markdown._markdown_layout_reference}
        with patch.dict(os.environ, self.env, clear=True), patch.object(figma_manifest, "_probe", side_effect=record), \
                patch.object(figma_markdown, "_markdown_candidates_reference", side_effect=AssertionError("Python candidates")), \
                patch.object(figma_markdown, "_markdown_layout_reference", side_effect=AssertionError("Python layout")):
            output.persist(copy.deepcopy(summary), [], args)
        self.assertEqual(expected, path.read_bytes())
        self.assertEqual(1, len(receipts))
        receipt = receipts[0]
        for key, fn in refs.items():
            self.assertEqual(fn(summary), receipt[key])
            legacy = {k: v for k, v in receipt.items() if k != key}
            for reply in (legacy, {**receipt, key: [False]}):
                with self.subTest(key=key), patch.object(figma_manifest, "_probe", return_value=reply), \
                        patch.object(figma_markdown, fn.__name__, wraps=fn) as fallback:
                    output.persist(copy.deepcopy(summary), [], args)
                fallback.assert_called_once()
                self.assertEqual(expected, path.read_bytes())

    def test_imported_schema_reaches_native_for_bundle_and_offline_smoke(self):
        import figma_bundle_output
        import figma_manifest
        import figma_markdown
        import figma_summary_validate as schema
        from figma_bundle_output import FigmaBundleOutput
        import live_smoke

        summary = {"warnings": [], "메모": ["e\u0301", 1, 1.0, -0.0, 1.25], **_valid_summary()}
        styles = {"colorStyles": [{"name": "강조", "hexValues": ["#00AABB"]}],
                  "textStyles": [{"name": "본문", "fontFamily": "한글", "fontSize": 12, "fontWeight": 500}],
                  "effectStyles": [{"name": "흐림", "effects": [{"type": "LAYER_BLUR", "radius": 3.5}]}]}
        summary["designTokens"].update(styles, variables={
            "collections": [{"id": "C", "name": "팔레트"}],
            "variables": [{"name": f"토큰-{i:02}", "collectionId": "C", "resolvedType": "STRING",
                           "valuesByMode": {"z": "첫 모드", "a": "다른 모드"}} for i in range(62)]})
        summary["referencedStyles"] = {key: [{**rows[0], "name": "참조-" + rows[0]["name"], "remote": True}]
                                       for key, rows in styles.items()}
        summary["meta"].update(fileKey="", startNodeId="", sourceUrl="https://example.invalid/화면")
        summary["screens"] = [{"id": "1", "name": "시작", "type": "FRAME", "width": 3.5,
                               "height": 7, "imagePath": "frames/1.png"}]
        summary["implementationInventory"] = {"renderedNodeIds": ["1", "2"], "excludedNodes": [
            {"id": "3", "name": "숨김", "type": "FRAME", "reasons": ["hidden", "ancestor"]}]}
        summary["flowEdges"] = [{"fromNodeId": "1", "fromName": "시작", "toNodeId": "2", "toName": "끝"}]
        summary["flowInteractions"] = [{"fromNodeId": "1", "fromName": f"동작-{i:03}", "toNodeId": "2",
                                        "triggerType": "ON_CLICK", "actionType": "NODE", "navigation": "NAVIGATE",
                                        "transition": {"type": "DISSOLVE", "easingType": "LINEAR", "durationSeconds": 0.2}}
                                       for i in range(123)]
        before = copy.deepcopy(summary)
        expected = ["meta.fileKey missing", "meta.startNodeId missing"]
        output = FigmaBundleOutput(self.base / "bundle")
        output.create_directories()
        args = SimpleNamespace(format="png", scale=1, max_flow_depth=1, no_images=True, include_image_fills=False)
        with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            reference = figma_manifest.build_manifest(before, args)
        manifest_bytes = json.dumps(reference, indent=2, ensure_ascii=False).encode()
        summary_bytes = json.dumps({**before, "warnings": ["existing", *["schema: " + p for p in expected]]},
                                   indent=2, ensure_ascii=False).encode()
        fake_token = "synthetic-only!"
        real_run = subprocess.run
        calls = []
        raw_summary = None

        def inspect_native(argv, **kwargs):
            self.assertIn(argv[-1], ("figma-summary-schema", "figma-smoke-file-result", "figma-smoke-result",
                                     "figma-smoke-verdict", "figma-smoke-frames", "figma-bundle-manifest",
                                     "figma-bundle-prepare", "figma-bundle-projection"))
            self.assertNotIn("CUSTOM_SMOKE_TOKEN", kwargs["env"])
            self.assertNotIn(fake_token.encode(), kwargs["input"])
            calls.append(argv[-1])
            done = real_run(argv, **kwargs)
            if argv[-1] == "figma-bundle-projection":
                calls[-1] = (argv[-1], json.loads(json.loads(kwargs["input"])["text"])[0])
                self.assertEqual((0, b""), (done.returncode, done.stderr))
            if argv[-1] in ("figma-bundle-manifest", "figma-bundle-prepare"):
                self.assertEqual((0, b""), (done.returncode, done.stderr))
            if argv[-1] == "figma-bundle-prepare":
                receipt = json.loads(done.stdout)["result"]
                self.assertEqual(figma_overview, receipt["markdown_overview"])
                self.assertEqual(figma_tokens, receipt["markdown_tokens"])
                self.assertEqual(summary_bytes, receipt["summary_json"].encode())
                self.assertEqual(manifest_bytes, receipt["manifest_json"].encode())
            if argv[-1] in ("figma-smoke-file-result", "figma-smoke-result"):
                request = json.loads(json.loads(kwargs["input"])["text"])
                keys = {"quick", "bundle_root", "scale"}
                if argv[-1] == "figma-smoke-result":
                    keys.add("summary")
                else:
                    self.assertLess(len(kwargs["input"]), 4096)
                self.assertEqual(keys, set(request))
                self.assertIs(type(request["quick"]), bool)
                self.assertEqual("smoke", Path(request["bundle_root"]).name)
                if raw_summary is not None:
                    self.assertEqual(125, done.returncode)
                    return done
                self.assertEqual((0, b""), (done.returncode, done.stderr))
                self.assertEqual({"stdout", "code", "after_cleanup"}, set(json.loads(done.stdout)["result"]))
            if argv[-1] == "figma-smoke-verdict":
                self.assertEqual((0, b""), (done.returncode, done.stderr))
                verdict = json.loads(done.stdout)["result"]
                self.assertEqual({"problems", "report", "coverage_failures"}, set(verdict))
            if argv[-1] == "figma-smoke-frames":
                request = json.loads(json.loads(kwargs["input"])["text"])
                self.assertIs(request["discover"], True)
                self.assertNotIn("frames", request)
                self.assertEqual((0, b""), (done.returncode, done.stderr))
            return done

        def fake_extractor(argv, **kwargs):
            self.assertEqual(str(live_smoke.TOOL), argv[1])
            root = Path(argv[argv.index("--out") + 1]) / "smoke"
            (root / "summary").mkdir(parents=True)
            (root / "summary/design-summary.json").write_text(raw_summary or json.dumps(smoke_summary))
            if with_assets:
                (root / "assets").mkdir()
                (root / "assets/.hidden.svg").write_text("<svg/>")
                (root / "assets/directory.svg").mkdir()
                (root / "assets/icon.png").touch()
                (root / "assets/ignored.SVG").touch()
            (root / "frames").mkdir()
            (root / "frames/one.png").write_bytes(bytes.fromhex(
                "89504e470d0a1a0a0000000d494844520000000100000001"))
            (root / "frames/.hidden.png").write_bytes(bytes.fromhex(
                "89504e470d0a1a0a0000000d494844520000000200000003"))
            (root / "frames/ignored.PNG").write_bytes(b"ignored")
            if not with_assets:
                for name in ("z.png", "a.png"):
                    (root / "frames" / name).write_bytes(b"bad")
            return subprocess.CompletedProcess(argv, 0, "", "")

        figma_overview = figma_markdown._markdown_overview_reference(before)
        figma_tokens = figma_markdown._markdown_tokens_reference(before)
        with patch.dict(os.environ, {**self.env, "PATH": str(self.empty_path), "CUSTOM_SMOKE_TOKEN": fake_token},
                        clear=True), patch.object(schema, "_validate_summary_reference",
                        side_effect=AssertionError("unexpected Python schema fallback")), patch.object(
                        subprocess, "run", side_effect=inspect_native):
            self.assertEqual(expected, schema.validate_summary(summary))
            self.assertEqual(before, summary)
            with patch.object(figma_manifest, "_build_manifest_reference", side_effect=AssertionError("Python manifest")):
                self.assertEqual(reference, figma_manifest.build_manifest(before, args))
                with patch.object(figma_bundle_output, "write_json", side_effect=AssertionError("Python JSON writer")), \
                        patch.object(figma_markdown, "_markdown_overview_reference", side_effect=AssertionError("Python overview")), \
                        patch.object(figma_markdown, "_markdown_tokens_reference", side_effect=AssertionError("Python tokens")):
                    self.assertEqual(expected, output.persist(summary, ["existing"], args))
            self.assertEqual({**before, "warnings": ["existing", *["schema: " + p for p in expected]]}, summary)
        self.assertEqual(["figma-summary-schema", "figma-bundle-manifest", "figma-bundle-prepare"], calls)
        self.assertEqual(manifest_bytes, (output.root / "manifest.json").read_bytes())
        self.assertEqual(3, reference["schemaVersion"])
        self.assertIs(reference["arguments"]["exportAssets"], False)
        self.assertEqual(2, reference["summary"]["renderedNodeCount"])
        wrong_counts = {**reference["summary"], "renderedNodeCount": True}
        artifacts = ("summary/design-summary.json", "summary/design-handoff.md", "manifest.json")
        with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            baseline = FigmaBundleOutput(self.base / "reference")
            baseline.create_directories()
            baseline.persist(copy.deepcopy(before), ["existing"], args)
        files = [(baseline.root / name).read_bytes() for name in artifacts]
        self.assertEqual(files, [(output.root / name).read_bytes() for name in artifacts])
        markdown = files[1].decode()
        for excerpt in ("https://example.invalid/화면", "3.5x7", "`3` 숨김 (FRAME) — hidden, ancestor",
                        "`1` 시작 -> `2` 끝", "동작-119", "DISSOLVE, 0.2s, LINEAR", "... and 3 more"):
            self.assertIn(excerpt, markdown)
        self.assertNotIn("동작-120", markdown)
        for excerpt in ("참조-강조", "참조-본문", "참조-흐림", "LAYER_BLUR(r=3.5)", "팔레트/토큰-59",
                        "(STRING) = 첫 모드", "2 more (see raw/variables.json)"):
            self.assertIn(excerpt, markdown)
        self.assertNotIn("토큰-60", markdown)
        self.assertNotIn("다른 모드", markdown)
        probe = figma_manifest._probe
        valid_receipt = {"problems": expected, "manifest": reference, "summary_json": summary_bytes.decode(),
                         "manifest_json": manifest_bytes.decode()}
        for optional, absent in (({"markdown_tokens": figma_tokens}, "_markdown_overview_reference"),
                                 ({"markdown_overview": figma_overview}, "_markdown_tokens_reference")):
            with patch.object(figma_manifest, "_probe", return_value={**valid_receipt, **optional}) as request, \
                    patch.object(figma_markdown, absent, wraps=getattr(figma_markdown, absent)) as fallback:
                output.persist(copy.deepcopy(before), ["existing"], args)
            fallback.assert_called_once()
            request.assert_called_once()
            self.assertEqual(files[1], (output.root / artifacts[1]).read_bytes())
        for corrupt in ({"problems": expected, "manifest": reference},
                        valid_receipt, {**valid_receipt, "markdown_overview": ["# Figma Handoff", False]},
                        {**valid_receipt, "markdown_tokens": [False]},
                        {**valid_receipt, "problems": ["untrusted"], "manifest": {**reference, "summary": wrong_counts}},
                        {**valid_receipt, "problems": [False]}, {**valid_receipt, "manifest_json": False},
                        {**valid_receipt, "summary_json": '{"truncated":'}):
            def corrupt_prepare(operation, payload, source):
                return corrupt if operation == "figma-bundle-prepare" else probe(operation, payload, source)

            candidate = copy.deepcopy(before)
            # Decline the independent dense Markdown probe as well so the
            # malformed preparation exercises the Python overview fallback.
            with patch.dict(os.environ, self.env, clear=True), patch.object(
                    schema, "_probe", side_effect=corrupt_prepare) as markdown_probe, patch.object(
                    figma_manifest, "_probe", side_effect=corrupt_prepare) as intercepted, patch.object(
                    figma_markdown, "_markdown_overview_reference", wraps=figma_markdown._markdown_overview_reference) as fallback:
                self.assertEqual(expected, output.persist(candidate, ["existing"], args))
            self.assertEqual(1, sum(call.args[0] == "figma-bundle-prepare"
                                    for call in markdown_probe.call_args_list))
            fallback.assert_called_once()
            self.assertIn("figma-bundle-prepare", [call.args[0] for call in intercepted.call_args_list])
            self.assertEqual(summary, candidate)
            self.assertEqual(files, [(output.root / name).read_bytes() for name in artifacts])
        failures = []
        for backend in ("python", "auto"):
            partial = FigmaBundleOutput(self.base / ("partial-" + backend))
            partial.create_directories()
            bad_args = SimpleNamespace(format="png")
            candidate = copy.deepcopy(before)
            with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": backend}, clear=True), self.assertRaises(
                    AttributeError) as raised:
                partial.persist(candidate, ["existing"], bad_args)
            failures.append(str(raised.exception))
            self.assertEqual(summary, candidate)
            self.assertEqual(files[:2], [(partial.root / name).read_bytes() for name in artifacts[:2]])
            self.assertFalse((partial.root / "manifest.json").exists())
        self.assertEqual(failures[0], failures[1])
        for malformed in (None, {"manifest": []}, {"manifest": {**reference, "summary": wrong_counts}},
                          {"manifest": dict(reversed(list(reference.items())))}):
            with self.subTest(manifest=malformed), patch.object(figma_manifest, "_probe", return_value=malformed):
                actual = figma_manifest.build_manifest(summary, args)
                self.assertEqual(manifest_bytes, json.dumps(actual, ensure_ascii=False, indent=2).encode())
        invalid_summary = {**summary, "screens": None}
        with patch.dict(os.environ, self.env, clear=True), self.assertRaises(TypeError) as observed_error:
            figma_manifest.build_manifest(invalid_summary, args)
        with self.assertRaises(TypeError) as expected_error:
            figma_manifest._build_manifest_reference(invalid_summary, args)
        self.assertEqual(str(expected_error.exception), str(observed_error.exception))

        def run_smoke(backend, quick=False):
            stream = io.StringIO()
            with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": backend, "PATH": str(self.empty_path),
                                         "CUSTOM_SMOKE_TOKEN": fake_token}, clear=True), patch.object(
                live_smoke, "subprocess", SimpleNamespace(run=fake_extractor)
            ), patch.object(subprocess, "run", side_effect=inspect_native), patch.object(
                sys, "argv", ["live_smoke.py", "--token-env", "CUSTOM_SMOKE_TOKEN",
                              "--url", "https://example.invalid/synthetic"] + (["--quick"] if quick else [])), redirect_stdout(stream):
                return live_smoke.main(), stream.getvalue()

        incomplete = _valid_summary()
        incomplete["screens"] = [{"id": "1", "name": "screen", "type": "FRAME"}]
        incomplete["assetCandidates"] = [
            {"id": str(i), "imageRefs": ["ref"], "assetPath": "a.png" if i < 199 else ""} for i in range(200)]
        large = {**_valid_summary(), "padding": "x" * (1024 * 1024 + 1)}
        for smoke_summary, status, with_assets in ((_valid_summary(), 0, True), (large, 0, True), (incomplete, 1, False)):
            with self.subTest(status=status):
                calls.clear()
                reference = run_smoke("python")
                self.assertEqual([], calls)
                observed = run_smoke("auto")
                self.assertEqual(reference, observed)
                self.assertEqual(status, observed[0])
                self.assertEqual(["figma-smoke-file-result"], calls)
                if status:
                    self.assertIn("frames=4 (for example: (2, 3)) assets: svg=0 png=0", observed[1])
                    self.assertLess(observed[1].index("invalid PNG: a.png"), observed[1].index("invalid PNG: z.png"))
                    self.assertLess(observed[1].index("layout coverage is empty for a non-empty handoff"),
                                    observed[1].index("image-fill recovery 199/200 (99%) < 100%"))
                else:
                    self.assertIn("frames=2 (for example: (2, 3)) assets: svg=2 png=1", observed[1])
        smoke_summary = incomplete
        expected_quick = run_smoke("python", quick=True)
        calls.clear()
        self.assertEqual(expected_quick, run_smoke("auto", quick=True))
        self.assertEqual(["figma-smoke-file-result"], calls)
        self.assertEqual(1, expected_quick[0])
        self.assertIn("layout coverage is empty for a non-empty handoff", expected_quick[1])
        self.assertNotIn("image-fill recovery", expected_quick[1])
        self.assertNotIn("no vector SVG assets exported", expected_quick[1])
        expected_failure = run_smoke("python")
        real_probe = live_smoke._probe
        def decline_file(operation, payload, source):
            return None if operation == "figma-smoke-file-result" else real_probe(operation, payload, source)

        with patch.object(live_smoke, "_probe", side_effect=decline_file):
            calls.clear()
            self.assertEqual(expected_failure, run_smoke("auto"))
            self.assertEqual(["figma-smoke-result"], calls)
        combined = {"stdout": "untrusted", "after_cleanup": "untrusted", "code": 0}
        for invalid in (None, {**combined, "code": True}, {**combined, "code": 2},
                        {**combined, "stdout": False}, {**combined, "after_cleanup": []}):
            def result_reply(operation, payload, source):
                if operation == "figma-smoke-file-result":
                    return None
                return invalid if operation == "figma-smoke-result" else real_probe(operation, payload, source)

            with self.subTest(result=invalid), patch.object(live_smoke, "_probe", side_effect=result_reply):
                calls.clear()
                self.assertEqual(expected_failure, run_smoke("auto"))
                self.assertEqual(["figma-smoke-verdict", "figma-smoke-frames"], calls)
        receipt = {"problems": [], "report": "untrusted", "coverage_failures": []}
        for malformed in (None, {**receipt, "report": None}, {**receipt, "coverage_failures": "invalid"},
                          {**receipt, "coverage_failures": [False]}, {**receipt, "problems": [17]}):
            def analysis_reply(operation, payload, source):
                if operation in ("figma-smoke-file-result", "figma-smoke-result"):
                    return None
                return malformed if operation == "figma-smoke-verdict" else real_probe(operation, payload, source)

            with self.subTest(reply=malformed), patch.object(live_smoke, "_probe", side_effect=analysis_reply):
                calls.clear()
                self.assertEqual(expected_failure, run_smoke("auto"))
                self.assertEqual(["figma-smoke-frames", ("figma-bundle-projection", "asset-coverage"),
                                  ("figma-bundle-projection", "validation-report")], calls)
        discovered = {"frames": ["frames/a.png"], "failures": [], "svg_count": 0, "png_count": 0}
        for bad in ({**discovered, "svg_count": True}, {**discovered, "frames": ["../outside.png"]},
                    {**discovered, "frames": ["frames/z.png", "frames/a.png"]}):
            def malformed_discovery(operation, payload, source):
                if operation in ("figma-smoke-file-result", "figma-smoke-result"):
                    return None
                return bad if operation == "figma-smoke-frames" else real_probe(operation, payload, source)

            with self.subTest(discovery=bad), patch.object(live_smoke, "_probe", side_effect=malformed_discovery):
                calls.clear()
                self.assertEqual(expected_failure, run_smoke("auto"))
                self.assertEqual(["figma-smoke-verdict"], calls)
        raw_summary = "{truncated"
        errors = []
        calls.clear()
        for backend in ("python", "auto"):
            with self.assertRaises(json.JSONDecodeError) as exc:
                run_smoke(backend)
            errors.append(str(exc.exception))
        self.assertEqual(errors[0], errors[1])
        self.assertEqual(["figma-smoke-file-result"], calls)

    def test_file_smoke_rejects_symlink_and_fifo_without_waiting_for_writer(self):
        import live_smoke

        root = self.base / "bundle"
        path = root / "summary/design-summary.json"
        path.parent.mkdir(parents=True)
        self.summary.write_text(json.dumps(_valid_summary()))
        real_run = subprocess.run

        def require_decline(*args, **kwargs):
            result = real_run(*args, **kwargs)
            self.assertEqual((125, b"", b""), (result.returncode, result.stdout, result.stderr))
            return result

        with patch.dict(os.environ, self.env, clear=True):
            for kind in ("symlink", "fifo"):
                with self.subTest(kind=kind):
                    if kind == "symlink":
                        path.symlink_to(self.summary)
                    else:
                        os.mkfifo(path)
                    with patch.object(subprocess, "run", side_effect=require_decline) as launched:
                        self.assertIsNone(live_smoke._bundle_receipt("figma-smoke-file-result", root, False, 1, {}))
                    self.assertEqual(1, launched.call_count)
                    path.unlink()

    def test_smoke_screen_numbers_match_from_file_memory_and_frame_probe(self):
        import live_smoke

        root = self.base / "bundle"
        path = root / "summary/design-summary.json"
        path.parent.mkdir(parents=True)
        frame = root / "frames/a.png"
        frame.parent.mkdir()
        frame.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(8) + struct.pack(">II", 10, 11))
        screen = {"id": 2**64 - 1, "imagePath": "frames/a.png", "width": 3.4999999999999996, "height": 2.5}
        summary = {**_valid_summary(), "screens": [screen]}
        with patch.dict(os.environ, self.env, clear=True):
            for number, supported in ((-2**63, True), (2**64 - 1, True), (-2**63 - 1, False), (2**64, False)):
                with self.subTest(number=number):
                    # Even an unobserved field must not be silently converted to a rounded float.
                    screen["extra"] = [{"number": number}]
                    path.write_text(json.dumps(summary), encoding="utf-8")
                    output = io.StringIO()
                    with redirect_stdout(output):
                        self.assertEqual(live_smoke._inspect_existing([str(root), "1", "1"]), 0)
                    reference = json.loads(output.getvalue())
                    mismatch = "frame scale mismatch for 18446744073709551615: actual=(10, 11) expected=(3, 2)"
                    self.assertIn(mismatch, reference["after_cleanup"])
                    self.assertEqual(reference if supported else None, live_smoke._bundle_receipt(
                        "figma-smoke-file-result", root, True, 1, {}))
                    self.assertEqual(reference if supported else None,
                                     live_smoke._native_smoke_result(summary, root, True, 1))
                    self.assertEqual({"failures": [mismatch]} if supported else None, live_smoke._frame_probe(
                        summary, root, 1, {"frames": ["frames/a.png"]}))

    def test_native_frame_headers_rounding_order_and_declines(self):
        import live_smoke

        root = self.base / "bundle"
        frames_dir = root / "frames"
        frames_dir.mkdir(parents=True)
        for name, dimensions in [("a", (3, 1)), ("b", None), ("c", (0, 1)), ("d", (2, 4))]:
            header = b"not-png" if dimensions is None else (
                b"\x89PNG\r\n\x1a\n" + bytes(8) + struct.pack(">II", *dimensions))
            (frames_dir / (name + ".png")).write_bytes(header)
        frames = sorted(frames_dir.glob("*.png"))
        screens = [{"id": item, "imagePath": f"frames/{item}.png", "width": 3.5, "height": 2.5}
                   for item in ("a", "d")]
        summary = {"screens": screens}
        with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            expected = live_smoke._frame_failures(summary, root, frames, 1.0)
        self.assertEqual(["invalid PNG: b.png", "empty PNG dimensions: c.png (0, 1)",
                          "frame scale mismatch for d: actual=(2, 4) expected=(4, 2)"], expected)
        with patch.dict(os.environ, self.env, clear=True):
            with patch.object(live_smoke, "_png_size", side_effect=AssertionError("Python read PNG")):
                self.assertEqual(expected, live_smoke._frame_failures(summary, root, frames, 1.0))
            for malformed in ({"failures": "wrong"}, {"failures": [False]}, {"failures": [], "extra": 7}):
                with self.subTest(reply=malformed), patch.object(live_smoke, "_probe", return_value=malformed):
                    self.assertEqual(expected, live_smoke._frame_failures(summary, root, frames, 1.0))
            for alternate_screens in (None, [{**screens[0], "width": True, "height": False}]):
                with self.subTest(screens=alternate_screens):
                    alternate = {"screens": alternate_screens}
                    reference = live_smoke._frame_failures_reference(alternate, root, frames, 1.0)
                    with patch.object(live_smoke, "_png_size", side_effect=AssertionError("Python read PNG")):
                        self.assertEqual(reference, live_smoke._frame_failures(alternate, root, frames, 1.0))
            outside = self.base / "outside.png"
            outside.write_bytes(frames[0].read_bytes())
            (frames_dir / "link.png").symlink_to(outside)
            os.mkfifo(frames_dir / "pipe.png")
            request = {"bundle_root": str(root), "frames": [], "screens": [], "scale": 1.0}
            for path in ("../outside.png", str(outside), "frames/link.png", "frames/pipe.png"):
                with self.subTest(path=path):
                    self.assertIsNone(live_smoke._probe("figma-smoke-frames", {**request, "frames": [path]},
                                                        live_smoke.__file__))

    def test_imported_schema_falls_back_for_non_json_objects_and_bad_replies(self):
        import figma_summary_validate as schema

        summary = _valid_summary()
        summary["meta"]["fileKey"] = ""
        with patch.dict(os.environ, self.env, clear=True):
            for value in (("tuple",), {1, 2}):
                summary["extra"] = value
                with patch.object(subprocess, "run", side_effect=AssertionError("unsafe value sent")):
                    self.assertEqual(["meta.fileKey missing"], schema.validate_summary(summary))
                self.assertIs(value, summary["extra"])
            del summary["extra"]
            for malformed in (None, {"problems": "oops"}, {"problems": [None]}, {"problems": [], "extra": 0}):
                with self.subTest(reply=malformed), patch.object(schema, "_probe", return_value=malformed):
                    self.assertEqual(["meta.fileKey missing"], schema.validate_summary(summary))

    def test_large_plain_summaries_use_actual_schema_and_smoke_probes(self):
        import figma_summary_validate as schema
        import live_smoke

        real_run = subprocess.run
        calls = []

        def observe(argv, **kwargs):
            calls.append((argv[-1], len(kwargs["input"])))
            return real_run(argv, **kwargs)

        for size in (45_000, 600 * 1024):
            with self.subTest(size=size), patch.dict(os.environ, self.env, clear=True), patch.object(
                schema, "_validate_summary_reference", side_effect=AssertionError("unexpected Python fallback")
            ), patch.object(subprocess, "run", side_effect=observe):
                summary = _valid_summary()
                summary["extra"] = "a" * size
                calls.clear()
                self.assertEqual([], schema.validate_summary(summary))
                self.assertEqual([], live_smoke._native_analysis(summary)["problems"])
                self.assertEqual(["figma-summary-schema", "figma-smoke-analysis"], [name for name, _ in calls])
                self.assertTrue(all(size < wire_size <= 1024 * 1024 for _, wire_size in calls))

    def test_escaped_wire_overflow_and_custom_values_decline_before_process(self):
        import figma_summary_validate as schema
        import live_smoke

        class OpaqueDict(dict):
            def forbidden(self, *args):
                raise AssertionError("custom object protocol was invoked")

            __iter__ = __len__ = __bool__ = __repr__ = __str__ = items = forbidden

        escaped = "\\" * 285_000
        text = json.dumps({"extra": escaped})
        self.assertLess(len(text), 1024 * 1024)
        self.assertGreater(len(json.dumps({"text": text})), 1024 * 1024)
        with patch.dict(os.environ, self.env, clear=True), patch.object(
            subprocess, "run", side_effect=AssertionError("declined input was transmitted")
        ):
            for value in (escaped, OpaqueDict()):
                summary = _valid_summary()
                summary["extra"] = value
                self.assertEqual([], schema.validate_summary(summary))
                self.assertIsNone(live_smoke._native_analysis(summary))
                self.assertIs(value, summary["extra"])

    def test_hidden_node_leaks_and_inventory_disagreement(self):
        base = _valid_v4_summary()
        variants = [base]
        for key in ("assetCandidates", "flowEdges", "flowInteractions", "components"):
            value = {"id": "1:2", "fromNodeId": "1:2", "componentId": "C",
                     "instanceNodeIds": ["1:2"], "usageCount": 1}
            item = copy.deepcopy(base)
            item[key] = [value]
            variants.append(item)
        for rendered in (["1:1", "1:2"], [], ["missing"], [None, {}, "1:1"]):
            item = copy.deepcopy(base)
            item["implementationInventory"]["renderedNodeIds"] = rendered
            variants.append(item)
        for payload in variants:
            with self.subTest(payload=payload):
                self.parity(payload)

    def test_rich_coverage_deduplicates_first_asset_and_keeps_warning_overlap(self):
        payload = _valid_summary()
        payload.update(
            components=[{"componentId": "C", "usageCount": 2 ** 160, "variantProperties": [1]},
                        {"componentId": "D", "usageCount": -(2 ** 160) + 9}],
            componentBlueprints=[{"componentId": "C", "structure": []}],
            assetCandidates=[{"id": "a", "imageRefs": [1]}, {"id": "a", "assetPath": "ignored"},
                             {"id": "b", "assetPath": "b.svg", "imageRefs": [2],
                              "renderFallbackIds": [1], "nearestComponentName": "Icon"}],
            assetInventory=[{"dedupKey": "b", "usageCount": 2, "nameUnclear": True,
                             "nearestComponentName": "Icon"}],
            layoutNodes=[{"id": "n", "type": "FRAME", "opacity": 0, "strokeWeight": 0,
                          "rotation": False, "absoluteRenderBounds": {}, "constraints": []}],
            designTokens={"variables": {"variables": [None, {}]}},
            warnings=["Variables not renderable standalone", "variables", 7],
        )
        self.parity(payload)

    def test_required_container_shapes(self):
        base = _valid_summary()
        for key in base:
            for value in (None, True, 2, "wrong", {}, []):
                payload = copy.deepcopy(base)
                payload[key] = value
                with self.subTest(key=key, value=value):
                    self.parity(payload)

    def test_layout_fields_numbers_and_hex_boundaries(self):
        values = [None, False, -1, 0, 1, 1.001, 1.002, 2 ** 200, -(2 ** 200),
                  float("nan"), float("inf"), "1", [], {}]
        for field in ("visible", "opacity", "strokeWeight", "absoluteBoundingBox",
                      "effectiveVisible", "visibilityReasons", "renderedPaints"):
            for value in values:
                payload = _valid_v4_summary()
                payload["layoutNodes"][0][field] = value
                with self.subTest(field=field, value=value):
                    self.parity(payload)
        for hex_value in ("#AABBCC", "#AABBCCDD", "#aabbcc", "#ABCDEF\n", "#ABCDEF\n\n", 3, []):
            payload = _valid_summary()
            payload["colors"] = [{"hex": hex_value}]
            payload["gradients"] = [{"stops": [{"position": float("nan"), "hex": hex_value}]}]
            self.parity(payload)

    def test_schema_and_component_counts(self):
        for value in (None, True, False, -1, 0, 1, 4, 4.0, 2 ** 200, "4", [], {}):
            payload = _valid_summary()
            payload["schemaVersion"] = value
            with self.subTest(value=value):
                self.parity(payload)
        for counts in ([1, 2, 3], [0.5, 1.5], [True, False, None, "2"],
                       [2 ** 180, -(2 ** 180), 1], [-0.0], [1.0, 2.0]):
            payload = _valid_summary()
            payload["components"] = [{"componentId": str(i), "usageCount": n}
                                     for i, n in enumerate(counts)]
            self.parity(payload)

    def test_usage_is_argc_only(self):
        for args in ([], ["one", "two"], ["--help", "extra"]):
            expected = self.call(args, backend="python")
            self.assertEqual(2, expected.returncode)
            self.assertEqual(result(expected), result(self.call(args, PATH=str(self.empty_path))))

    def test_surrogate_and_exception_boundaries_defer_without_partial_output(self):
        args = [str(self.summary)]
        self.summary.write_bytes(b'"\\ud800"')
        self.assert_deferred(args)
        for bad_id in ([], {}):
            with self.subTest(bad_id=bad_id):
                payload = _valid_v4_summary()
                payload["assetCandidates"] = [{"id": bad_id}]
                self.summary.write_text(json.dumps(payload))
                expected = self.call(args, backend="python")
                self.assertEqual(1, expected.returncode)
                self.assertEqual(result(expected), result(self.call(args, PATH=str(self.empty_path))))

    def assert_deferred(self, args):
        expected = self.call(args, backend="python")
        self.assertEqual(result(expected), result(self.call(args)))
        absent = self.call(args, PATH=str(self.empty_path))
        self.assertEqual(127, absent.returncode)
        self.assertEqual(b"", absent.stdout)

    def test_environment_and_source_selection_remain_authoritative(self):
        self.summary.write_text(json.dumps(_valid_summary()))
        for overrides in ({"PYTHONVERBOSE": "1"}, {"MORU_HOME": str(self.project)}):
            done = self.call([str(self.summary)], PATH=str(self.empty_path), **overrides)
            self.assertEqual(127, done.returncode)
            self.assertEqual(b"", done.stdout)

    def test_rounding_sensitive_and_nonfinite_sums_match_without_python(self):
        cases = [[1e16, 1.0, 1.0], [float("nan")], [float("inf")], [2 ** 160, 0.5],
                 [1e16, 1.0, -1e16], [1e308, 1e308, -1e308],
                 [float("inf"), -float("inf")], [-0.0, -0.0],
                 [1.0, 2 ** 160], [2 ** 160 + 1, -(2 ** 160), 0.5],
                 [2 ** 63 - 1, 1, -2 ** 63, 0.5], [5e-324] * 5,
                 [0.1] * 10, [1e308, 1.0, -1e308, 1.0]]
        rng = random.Random(4815)
        values = [0.1, 0.5, 1e16, -1e16, 5e-324, 2 ** 65, -(2 ** 65), 1.0, -0.0, 1e308]
        cases.extend([[rng.choice(values) for _ in range(12)] for _ in range(24)])
        for counts in cases:
            payload = _valid_summary()
            payload["components"] = [{"componentId": str(i), "usageCount": value}
                                     for i, value in enumerate(counts)]
            with self.subTest(counts=counts):
                self.parity(payload)

    def test_integer_to_float_overflow_still_preserves_exception_fallback(self):
        for counts in ([10 ** 400, 0.5], [0.5, 10 ** 400]):
            payload = _valid_summary()
            payload["components"] = [{"componentId": str(i), "usageCount": value}
                                     for i, value in enumerate(counts)]
            self.summary.write_text(json.dumps(payload))
            self.assert_deferred([str(self.summary)])

    def test_file_read_errors_match_without_python(self):
        self.summary.write_text("{}")
        loop = self.base / "loop"
        loop.symlink_to(loop.name)
        dangling = self.base / "dangling"
        dangling.symlink_to(self.base / "missing-target")
        paths = [str(self.base / "missing"), str(self.base), "--help", "", ".",
                 "missing 한글'\n\u200b", str(self.summary / "child"), str(loop),
                 str(dangling), str(self.base / ("a" * 300)), str(self.summary) + "/"]
        denied = self.base / "denied"
        denied.write_text("{}")
        denied.chmod(0)
        self.addCleanup(denied.chmod, 0o600)
        if os.geteuid() != 0:
            paths.append(str(denied))
        for path in paths:
            with self.subTest(path=path):
                expected = self.call([path], backend="python")
                self.assertEqual(2, expected.returncode, expected.stderr)
                self.assertEqual(result(expected), result(self.call([path], PATH=str(self.empty_path))))

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux filesystem byte names")
    def test_non_utf8_missing_path_reports_original_spelling_without_python(self):
        path = os.fsdecode(b"./both-\"\x80'.json")
        expected = self.call([path], backend="python", PYTHONUTF8="1")
        self.assertEqual(2, expected.returncode, expected.stderr)
        self.assertIn(repr(path).encode(), expected.stderr)
        actual = self.call([path], PATH=str(self.empty_path), PYTHONUTF8="1")
        self.assertEqual(result(expected), result(actual))

    def test_no_token_no_python_locale_and_regular_symlink(self):
        self.summary.write_text(json.dumps(_valid_summary()))
        linked = self.base / "linked-summary"
        linked.symlink_to(self.summary)
        for locale in ("C", "POSIX"):
            overrides = {"PYTHONUTF8": None, "LC_ALL": locale, "LANG": locale}
            expected = self.call([str(linked)], backend="python", **overrides)
            actual = self.call([str(linked)], PATH=str(self.empty_path), **overrides)
            self.assertEqual(result(expected), result(actual))
        done = self.call([str(linked)], PATH=str(self.empty_path), PYTHONIOENCODING="ascii")
        self.assertEqual(127, done.returncode)
        self.assertEqual(b"", done.stdout)

    def test_fifo_declines_without_consuming_or_waiting(self):
        fifo = self.base / "summary-fifo"
        os.mkfifo(fifo)
        done = self.call([str(fifo)], PATH=str(self.empty_path))
        self.assertEqual(127, done.returncode)
        self.assertEqual(b"", done.stdout)

    def test_descriptor_input_preserves_offset_when_native_declines(self):
        self.summary.write_bytes(b"x" + json.dumps(_valid_summary()).encode())
        linked = self.base / "descriptor-summary"
        linked.symlink_to("/dev/fd/0")
        for path in ("/dev/fd/0", str(linked)):
            outputs = []
            offsets = []
            for backend in ("python", "auto"):
                with self.summary.open("rb") as incoming:
                    incoming.seek(1)
                    done = subprocess.run([str(self.entry), "figma-validate", path],
                        stdin=incoming, capture_output=True, cwd=self.project,
                        env={**self.env, "MORU_LAUNCHER_BACKEND": backend}, timeout=20)
                    outputs.append(result(done))
                    offsets.append(incoming.tell())
            self.assertEqual(outputs[0], outputs[1])
            self.assertEqual(offsets[0], offsets[1])
            with self.summary.open("rb") as incoming:
                incoming.seek(1)
                absent = subprocess.run([str(self.entry), "figma-validate", path],
                    stdin=incoming, capture_output=True, cwd=self.project,
                    env={**self.env, "PATH": str(self.empty_path)}, timeout=20)
                self.assertEqual(127, absent.returncode)
                self.assertEqual(b"", absent.stdout)
                self.assertEqual(1, incoming.tell())

    def test_source_byte_drift_declines_native(self):
        source = copied_build_root(self.base / "source")
        shutil.copytree(PROJECT / "scripts", source / "scripts", dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("AGENTS.md", "index.md"):
            shutil.copy2(PROJECT / name, source / name)
        isolated = self.base / "isolated"
        isolated.mkdir()
        entry, project = prepare(isolated, source)
        self.summary.write_text(json.dumps(_valid_summary()))
        env = {**environment(isolated, source), "PATH": str(self.empty_path)}
        args = [str(entry), "figma-validate", str(self.summary)]
        before = subprocess.run(args, cwd=project, env=env, capture_output=True, timeout=20)
        self.assertEqual(0, before.returncode, before.stderr)
        handoff = [str(entry), "figma-handoff", "--dry-run", "--file-key", "FILE", "--node-id", "1-2"]
        valid = subprocess.run(handoff, cwd=project, env=env, capture_output=True, timeout=8)
        self.assertEqual(0, valid.returncode, valid.stderr)
        cli = source / "scripts/figma-handoff/figma_cli.py"
        with cli.open("ab") as changed:
            changed.write(b"\n# synthetic source drift\n")
        declined = subprocess.run(handoff, cwd=project, env=env, capture_output=True, timeout=8)
        self.assertEqual((127, b""), (declined.returncode, declined.stdout))
        shutil.copy2(PROJECT / "scripts/figma-handoff/figma_cli.py", cli)
        smoke_args = [str(entry), "figma-live-smoke"]
        smoke_env = {k: v for k, v in env.items() if k not in ("FIGMA_TOKEN", "FIGMA_SMOKE_URL")}
        smoke_before = subprocess.run(smoke_args, cwd=project, env=smoke_env, capture_output=True, timeout=8)
        self.assertEqual(0, smoke_before.returncode, smoke_before.stderr)
        smoke_script = source / "scripts/figma-handoff/live_smoke.py"
        with smoke_script.open("ab") as changed:
            changed.write(b"\n# synthetic source drift\n")
        smoke_decline = subprocess.run(smoke_args, cwd=project, env=smoke_env, capture_output=True, timeout=8)
        self.assertEqual((127, b""), (smoke_decline.returncode, smoke_decline.stdout))
        shutil.copy2(PROJECT / "scripts/figma-handoff/live_smoke.py", smoke_script)

        # Record the real binary's decision, distinguishing a successful probe
        # from the same report printed by the Python fallback after a decline.
        executable = entry.with_name("moru-hook-native")
        real = executable.with_name("original-native")
        executable.rename(real)
        log = isolated / "probes"
        executable.write_text(f'#!/bin/sh\n{shlex.quote(str(real))} "$@"\nstatus=$?\n'
                              f'printf "%s %s\\n" "$3" "$status" >> {shlex.quote(str(log))}\nexit "$status"\n')
        executable.chmod(0o700)
        script = source / "scripts/figma-handoff/figma_validate.py"
        command = [sys.executable, "-B", str(script), str(self.summary)]

        def direct_parity(expected_code, probe_status, invocation=command):
            log.write_text("")
            original_input = self.summary.read_bytes()
            reference = subprocess.run(invocation, cwd=project, env={**env, "MORU_LAUNCHER_BACKEND": "python"},
                                       capture_output=True, timeout=20)
            self.assertEqual("", log.read_text())
            actual = subprocess.run(invocation, cwd=project, env=env, capture_output=True, timeout=20)
            self.assertEqual(expected_code, actual.returncode, actual.stderr)
            self.assertEqual(result(reference), result(actual))
            probes = [f"figma-validate-cli {probe_status}"]
            if probe_status == 125:
                probes.extend(["figma-validate-cli 125", "figma-bundle-projection 125"])
            self.assertEqual(probes, log.read_text().splitlines())
            self.assertEqual(original_input, self.summary.read_bytes())

        for raw, code in ((self.summary.read_bytes(), 0), (b"null", 1), (b"{", 2)):
            with self.subTest(raw=raw[:12]):
                self.summary.write_bytes(raw)
                direct_parity(code, 0)
        self.summary.write_text(json.dumps(_valid_summary()))
        changed_limit = ("import os,runpy,sys; sys.setrecursionlimit(sys.getrecursionlimit()+1); "
                         "sys.argv=sys.argv[1:]; sys.path.insert(0,os.path.dirname(sys.argv[0])); "
                         "runpy.run_path(sys.argv[0],run_name='__main__')")
        direct_parity(0, 125, [sys.executable, "-B", "-c", changed_limit, str(script), str(self.summary)])

        pointer = entry.parent.parent / "moru-root"
        original_pointer = pointer.read_bytes()
        pointer.write_text(str(PROJECT))
        try:
            direct_parity(0, 125)
        finally:
            pointer.write_bytes(original_pointer)
        policy = source / "scripts/figma-handoff/figma_summary_validate.py"
        policy.write_bytes(policy.read_bytes() + b"\n# changed contract\n")
        direct_parity(0, 125)
        after = subprocess.run(args, cwd=project, env=env, capture_output=True, timeout=20)
        self.assertEqual(127, after.returncode)
        self.assertEqual(b"", after.stdout)


if __name__ == "__main__":
    unittest.main()
