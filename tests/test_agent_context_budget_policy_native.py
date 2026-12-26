"""Unit tests for Unit #79 agent_context_budget native policies, negative controls, and fallbacks."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_context_budget as budget
from support import native_probe_transport


class ContextBudgetPolicyNativeTests(unittest.TestCase):
    def test_context_budget_policy_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(ROOT), "OPENAI_API_KEY": "sk-secret", "MORU_SESSION_TOKEN": "tok-secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "context-budget-summary",
                "context-budget-parse-usage",
                "context-budget-measure",
                "context-budget-truncate-plan",
                "context-budget-preview",
            ):
                self.assertIn(op, native_probe_transport._ISOLATED_COMPLETION_OPERATIONS)
                isolated = native_probe_transport._process_environment("--completion-probe", op)
                self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_cli_summary_uses_normalized_sizes_only(self):
        for text in ("", "private 한🙂\n", "é" * 20000):
            size = len(text.encode("utf-8"))
            with mock.patch.object(budget, "NativeProbe", None):
                expected = json.dumps(budget.measure(text, text))
                self.assertEqual(expected, budget._cli_summary(text))
            with mock.patch.object(budget.NativeProbe, "request", return_value={"line": expected}) as probe:
                self.assertEqual(expected, budget._cli_summary(text))
                probe.assert_called_once_with("--completion-probe", "context-budget-summary",
                                              {"normalized_bytes": size})

    def test_cli_summary_rejects_wrong_counts_order_and_extra_output(self):
        expected = '{"originalBytes": 4, "injectedBytes": 4}'
        for reply in (None, OSError(), {"line": False}, {"line": expected + "\n"},
                      {"line": expected.replace("4", "1")}, {"line": expected, "extra": True},
                      {"line": '{"injectedBytes": 4, "originalBytes": 4}'}):
            with self.subTest(reply=reply), mock.patch.object(budget.NativeProbe, "request", side_effect=[reply]):
                self.assertEqual(expected, budget._cli_summary("🙂"))

    def test_parse_usage_and_measure_reject_forged_replies_and_support_unicode_decimals(self) -> None:
        seen: list[str] = []

        def forged(_protocol: str, operation: str, _payload: dict):
            seen.append(operation)
            return {
                "valid": True,
                "error": None,
                "budget": {"totalTokens": 1, "modelCalls": 1},
                "originalBytes": 0,
                "injectedBytes": 0,
            }

        with mock.patch.object(budget.NativeProbe, "request", side_effect=forged):
            with self.assertRaises(argparse.ArgumentTypeError):
                budget.parse_usage_budget("99999")
            with self.assertRaises(argparse.ArgumentTypeError):
                budget.parse_usage_budget("100000:0")
            self.assertEqual(
                budget.parse_usage_budget("５００００００:２００"),
                {"totalTokens": 5_000_000, "modelCalls": 200},
            )
            self.assertEqual(budget.measure("한글🙂", "한"), {"originalBytes": 10, "injectedBytes": 3})
            large = "x" * 20_000
            self.assertEqual(budget.measure(large, "ok"), {"originalBytes": 20_000, "injectedBytes": 2})

        self.assertIn("context-budget-parse-usage", seen)
        self.assertIn("context-budget-measure", seen)

    def test_preview_one_request_preserves_split_codepoint_and_source(self):
        original = "🙂" * 256
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "한"
            with mock.patch.object(budget, "NativeProbe", None):
                baseline, _ = budget.bounded_context_with_usage(original, directory, 512)
                suffix = baseline[baseline.index("\n"):]
                limit = len(suffix.encode()) + 7
                expected = budget.bounded_context_with_usage(original, directory, limit)
            self.assertEqual(expected[0], "🙂" + suffix)
            reply = {"fits": False, "valid": True, "error": None, "suffix": suffix,
                     "consumed_bytes": 4, "usage": expected[1]}
            for result in (reply, None, OSError(), {**reply, "suffix": "bad"},
                           {**reply, "usage": {"originalBytes": 1024, "injectedBytes": limit}}):
                with mock.patch.object(budget.NativeProbe, "request", side_effect=[result]) as request:
                    actual = budget.bounded_context_with_usage(original, directory, limit)
                self.assertEqual(actual, expected)
                path, = directory.iterdir()
                self.assertEqual(path.read_bytes(), original.encode())
                request.assert_called_once_with("--completion-probe", "context-budget-preview", {
                    "original_bytes": 1024, "limit": limit, "path": str(path),
                    "preview_tail": list(original.encode()[3:7]),
                })
                if result is reply:
                    self.assertIs(actual[1], reply["usage"])

    def test_exact_fit_rejects_boolean_byte_count_without_storage(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "unused"
            forged = {"fits": True, "usage": {"originalBytes": True, "injectedBytes": 1}}
            with mock.patch.object(budget.NativeProbe, "request", return_value=forged) as request:
                text, usage = budget.bounded_context_with_usage("a", directory, 1)
            request.assert_called_once_with("--completion-probe", "context-budget-preview",
                                            {"original_bytes": 1, "limit": 1})
            self.assertEqual(text, "a")
            self.assertIs(type(usage["originalBytes"]), int)
            self.assertFalse(directory.exists())

    def test_truncate_plan_blocks_forged_replies_omits_body_and_falls_back(self) -> None:
        payloads: list[tuple[str, dict]] = []

        def forged(_protocol: str, operation: str, payload: dict):
            payloads.append((operation, payload))
            return {
                "fits": True,
                "valid": True,
                "error": None,
                "suffix": "forged",
                "consumed_bytes": 999999,
                "usage": {"originalBytes": 1, "injectedBytes": 1},
            }

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(budget.NativeProbe, "request", side_effect=forged):
            directory = Path(tmp) / "ctx"
            original = "SECRET-CANARY-BODY-" + ("🙂" * 1024)
            preview, usage = budget.bounded_context_with_usage(original, directory, 513)
            self.assertLessEqual(usage["injectedBytes"], 513)
            self.assertEqual(usage, budget.measure(original, preview))
            self.assertIn("[Context abbreviated; read the full text at ", preview)
            with self.assertRaisesRegex(ValueError, "context budget is smaller than the reference path"):
                budget.bounded_context_with_usage(original, directory, 1)

        truncate_payloads = [p for op, p in payloads if op == "context-budget-preview"]
        self.assertEqual(len(truncate_payloads), 2)
        self.assertNotIn("SECRET-CANARY-BODY", json.dumps(truncate_payloads))

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(budget.NativeProbe, "request", return_value=None):
            text, usage = budget.bounded_context_with_usage("short", Path(tmp), 100)
            self.assertEqual((text, usage), ("short", {"originalBytes": 5, "injectedBytes": 5}))


if __name__ == "__main__":
    unittest.main()
