import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agent_context_budget import bounded_context, measure
import agent_sub_run as sub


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

    def test_start_records_context_and_budget(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            result = sub.request_sub_run(project, "codex", "한글" * 4000,
                                         wait_seconds=0, environ={}, usage_budget=100000)
            self.assertEqual(result["usageBudget"], {"totalTokens": 100000, "modelCalls": 500})
            self.assertEqual(result["contextUsage"]["originalBytes"], 24000)
            self.assertLessEqual(result["contextUsage"]["injectedBytes"], 8192)
