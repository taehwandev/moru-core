import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agent_context_budget import bounded_context, bounded_context_with_usage, measure
import agent_sub_run as sub
import agent_sub_run_preflight as preflight
from support.stable_launcher import _launcher_script_text


class ContextBudgetTests(unittest.TestCase):
    def test_sub_run_budget_needs_a_token_count(self):
        import argparse
        from agent_context_budget import parse_usage_budget
        for invalid in ("120", "99999", "120:50"):
            with self.assertRaisesRegex(argparse.ArgumentTypeError, r"TOKENS\[:CALLS\].*5000000:200"):
                parse_usage_budget(invalid)
        self.assertEqual(100000, parse_usage_budget("100000")["totalTokens"])
        self.assertEqual(200, parse_usage_budget("5000000:200")["modelCalls"])

    def test_short_context_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / "context"
            self.assertEqual(bounded_context("brief", directory, 1024), "brief")
            self.assertFalse(directory.exists())

    def test_unicode_context_has_bounded_preview_and_exact_source(self):
        original = "한글🙂" * 2000
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            preview = bounded_context(original, directory, 8192)
            source, = directory.glob("*.txt")
            self.assertIn(str(source), preview)
            self.assertEqual(source.read_text(), original)
            self.assertEqual(source.stat().st_mode & 0o777, 0o600)
            self.assertLessEqual(measure(original, preview)["injectedBytes"], 8192)
            self.assertEqual(bounded_context(original, directory, 8192), preview)

    def test_preview_counts_only_complete_utf8_code_points(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / "한글"
            original = "🙂" * 1024
            for limit in range(512, 516):
                preview, usage = bounded_context_with_usage(original, directory, limit)
                self.assertEqual(usage, measure(original, preview))
                self.assertLessEqual(usage["injectedBytes"], limit)
                self.assertGreater(usage["injectedBytes"], limit - 4)
            with self.assertRaises(UnicodeEncodeError):
                bounded_context_with_usage(original + "\ud800", directory, 512)
            with self.assertRaises(ValueError):
                bounded_context_with_usage(original, directory, 1)

    def test_request_excerpt_limits_only_the_first_three_lines(self):
        for ending in ("\r\n", "\r", "\n", "\u2028"):
            for length in (399, 400, 401):
                first = "a\nb\n" + "한" * (length - 4 - len(ending)) + ending
                expected = first if length <= 400 else first[:398] + " …"
                self.assertEqual(expected, preflight._request_excerpt(first + "more\n" * 10000))

    def test_preflight_formats_once_and_keeps_exact_worker_usage(self):
        class Brief(str):
            def splitlines(self, *args, **kwargs):
                raise AssertionError("split the entire unbounded brief")

        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder).resolve()
            rules = Path(__file__).resolve().parents[1]
            evidence = project / "증거.json"
            render = preflight.format_worker_prompt
            for original in ("  한글\r\n", "  🙂\r\n" * 10000):
                with patch.object(preflight, "_start_bound_run", return_value=("abc", evidence)), \
                        patch.object(preflight, "format_worker_prompt", wraps=render) as formatter:
                    result = preflight.prepare_sub_run_preflight(
                        requesting_project=project, target_repo=project, work_dir=project,
                        rules=rules, runtime="codex", isolation="readonly", prompt=Brief(original),
                        session_id="bound", rebind_to_runtime_session=True)
                formatter.assert_called_once()
                header = render("", result)
                self.assertTrue(result["prompt"].startswith(header))
                self.assertEqual(result["contextUsage"], measure(render(original, result), result["prompt"]))
                if len(original) < 8192:
                    self.assertEqual(render(original, result), result["prompt"])
                else:
                    source, = (project / "context").glob("*.txt")
                    self.assertIn(str(source), result["prompt"])
                    self.assertEqual(source.read_bytes(), original.encode())
                    self.assertEqual(source.stat().st_mode & 0o777, 0o600)
                    self.assertLessEqual(len(result["prompt"][len(header):].encode()), 8192)

    def test_start_records_context_and_budget(self):
        class Brief(str):
            encodings = 0

            def encode(self, *args, **kwargs):
                self.encodings += 1
                return super().encode(*args, **kwargs)

        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            original = Brief("한글" * 4000)
            result = sub.request_sub_run(project, "codex", original,
                                         wait_seconds=0, environ={}, usage_budget=100000)
            self.assertEqual(original.encodings, 1)
            self.assertEqual(result["usageBudget"], {"totalTokens": 100000, "modelCalls": 500})
            self.assertEqual(result["contextUsage"]["originalBytes"], 24000)
            self.assertLessEqual(result["contextUsage"]["injectedBytes"], 8192)


class ContextBudgetLauncherTests(unittest.TestCase):
    def test_python_cli_counts_large_context_across_chunk_boundaries(self):
        script = Path(__file__).resolve().parents[1] / "scripts/agent_context_budget.py"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "context.txt"
            block = b"x" * ((16 << 10) - 1)
            data = (block + b"\r\n" + "한🙂\ré\r\n".encode()) * 65
            path.write_bytes(data)
            result = subprocess.run([sys.executable, str(script), str(path)], capture_output=True, check=True)
            size = len(data) - 2 * 65
            self.assertEqual(result.stdout, f'{{"originalBytes": {size}, "injectedBytes": {size}}}\n'.encode())
            self.assertEqual(path.read_bytes(), data)
            path.write_bytes(data + b"\xf0\x9f\x99")
            invalid = subprocess.run([sys.executable, str(script), str(path)], capture_output=True)
            self.assertNotEqual(invalid.returncode, 0)
            self.assertIn(b"UnicodeDecodeError", invalid.stderr)
            self.assertEqual(invalid.stdout, b"")

    def test_dash_and_negative_names_are_files_without_separator(self):
        script = Path(__file__).resolve().parents[1] / "scripts/agent_context_budget.py"
        with tempfile.TemporaryDirectory() as folder:
            def run(*args):
                return subprocess.run([sys.executable, str(script), *args], cwd=folder,
                                      capture_output=True, stdin=subprocess.DEVNULL)
            for name in ("-", "-42", "-.5", "-1.25", "-１２", "-bad"):
                path = Path(folder) / name
                path.write_bytes(b"ok\r\n")
                result = run(name)
                if name == "-bad":
                    self.assertEqual(result.returncode, 2)
                    result = run("--", name)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, b'{"originalBytes": 3, "injectedBytes": 3}\n')
                self.assertEqual(path.read_bytes(), b"ok\r\n")

    def test_auto_forwards_arguments_and_python_measures_without_writing(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            launcher = base / "moru-hook"
            launcher.write_text(_launcher_script_text(native=True), encoding="utf-8")
            native = base / "moru-hook-native"
            native.write_text('#!/bin/sh\nshift\nprintf "%s\\n" "$@"\n', encoding="utf-8")
            native.chmod(0o755)
            source = base / "-한 글.txt"
            data = "\ufeff한🙂\r\n\r\n\r".encode()
            source.write_bytes(data)
            args = ["context-budget", "--", source.name]
            env = {**os.environ, "MORU_HOME": str(Path(__file__).resolve().parents[1])}
            for backend, expected in [
                ("auto", ("\n".join(args) + "\n").encode()),
                ("python", b'{"originalBytes": 13, "injectedBytes": 13}\n'),
            ]:
                with self.subTest(backend=backend):
                    result = subprocess.run(
                        ["/bin/sh", str(launcher), *args], cwd=base, capture_output=True,
                        env={**env, "MORU_LAUNCHER_BACKEND": backend}, check=True,
                    )
                    self.assertEqual(result.stdout, expected)
                    self.assertEqual(source.read_bytes(), data)
