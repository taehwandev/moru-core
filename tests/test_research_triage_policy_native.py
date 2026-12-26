"""Unit tests for Unit #49 microsoft_decision policy probes, parity, and fail-closed fallbacks."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from support import native_probe_transport  # noqa: E402

SCRIPT = ROOT / "scripts" / "research-triage" / "microsoft_decision.py"
SPEC = importlib.util.spec_from_file_location("microsoft_decision_b19", SCRIPT)
adapter = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(adapter)


def _sample_response(relevance: float = 0.8, cost: float | None = 0.001) -> dict:
    return {
        "model": "inception/mercury-decide-test",
        "provider": "Inception",
        "answers": {
            "relevant": {"type": "noul", "noul": relevance},
            "source_kind": {
                "type": "choice",
                "choice": "review",
                "probabilities": {
                    "official": 0.0, "paper": 0.0, "review": 1.0, "marketing": 0.0, "other": 0.0,
                },
            },
        },
        "usage": {"cost": cost},
    }


def _sample_source(identifier: str, text: str = "Relevant evidence.", *, required: bool = False) -> dict:
    row = {"id": identifier, "url": f"https://example.org/{identifier}", "title": "Title", "text": text}
    if required:
        row["required"] = True
    return row


class ResearchTriagePolicyNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.input_path = self.root / "input.json"
        self.cache_dir = self.root / "cache"
        self.payload = {
            "query": "Which architecture reduces latency?",
            "sources": [_sample_source("a"), _sample_source("b", "More evidence.", required=True)],
        }
        self.input_path.write_text(json.dumps(self.payload), encoding="utf-8")

    def test_triage_policy_probes_drop_openrouter_and_ambient_credentials(self) -> None:
        env = {
            "HOME": str(self.root),
            "OPENROUTER_API_KEY": "sk-secret",
            "ANTHROPIC_API_KEY": "secret",
            "OPENAI_API_KEY": "secret",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "triage-cli-policy",
                "triage-item-gate",
                "triage-error-classify",
                "triage-report-assemble",
                "triage-source-ranking",
                "triage-source-validation",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_source_validation_first_error_and_private_fields(self):
        source = dict(id="private", url="url", title="title", text="text")
        payload = {"query": "private", "sources": [source]}
        with (mock.patch.object(adapter.NativeProbe, "available", return_value=False) as available,
              mock.patch.object(adapter.NativeProbe, "request") as request):
            self.assertIs(adapter.validate_input(payload), payload)
            request.assert_not_called()
            available.return_value = True
            request.return_value = {"error": "forged"}
            self.assertIs(adapter.validate_input(payload), payload)
            request.assert_called_once_with("--completion-probe", "triage-source-validation",
                                            {"checks": [[True] * 5]})
            for row, message in ((None, "Each source must be an object"),
                                 (dict(source, text=" "), "Each source needs id, url, title, and text"),
                                 (dict(source, required=1), "Source ids must be unique"),
                                 (dict(source, id="b", required=1, published_at=1), "required must be a boolean"),
                                 (dict(source, id="b", published_at=None), "published_at must be a string")):
                payload["sources"] = [source, row, None]
                for reply in (None, {"error": None}, {"error": False}, {"error": message, "extra": 1},
                              {"error": message}):
                    request.return_value = reply
                    with self.assertRaisesRegex(ValueError, f"^{message}$"):
                        adapter.validate_input(payload)
                    self.assertEqual(len(request.call_args.args[2]["checks"]), 2)

    def test_ranking_exact_priority_ties_and_fallback(self):
        rows = [[False, False, 1], [False, True, 0], [True, False, -0.0], [True, False, 0.5]]
        results = [
            {"id": name, "required": required, "status": "unscored" if missing else "cached",
             "answers": {"relevant": {"noul": score}}}
            for name, (required, missing, score) in zip("abcd", rows)
        ]
        expected = (["d", "b", "c", "a"], 1)
        good = {"order": [3, 1, 2, 0], "unscored": 1}
        with (mock.patch.object(adapter.NativeProbe, "available", return_value=True) as available,
              mock.patch.object(adapter.NativeProbe, "request", return_value=good) as request,
              mock.patch.object(adapter, "sorted", wraps=sorted, create=True) as fallback):
            self.assertEqual(adapter._decision_summary(results), expected)
            request.assert_called_once_with("--completion-probe", "triage-source-ranking", {"rows": rows})
            fallback.assert_not_called()
            for reply in (None, {}, dict(good, unscored=True), dict(good, unscored=2), dict(good, extra=0),
                          dict(good, order=[3, 2, 1, 0]), dict(good, order=[0, 3, 1, 2]),
                          dict(good, order=[1, 3, 2, 0]), dict(good, order=[3, True, 2, 0]),
                          dict(good, order=[3, 1, 1, 0]), dict(good, order=[3, 1, 2, 4])):
                request.return_value = reply
                fallback.reset_mock()
                self.assertEqual(adapter._decision_summary(results), expected)
                fallback.assert_called_once()
            request.reset_mock()
            self.assertEqual(adapter._decision_summary([]), ([], 0))
            available.return_value = False
            self.assertEqual(adapter._decision_summary(results), expected)
            request.assert_not_called()

    def test_cli_policy_dispatches_native_and_blocks_forged_valid_on_bad_bounds(self) -> None:
        forged_valid = {
            "valid": True, "mode": "execute", "paid_model": False, "ttl_seconds": 3600.0, "refresh": False,
        }
        for bad_flags in (["--max-calls", "-1"], ["--ttl-hours", "0"], ["--ttl-hours", "nan"]):
            with self.subTest(flags=bad_flags):
                stderr = io.StringIO()
                with (
                    mock.patch.object(adapter, "_read_only_cli_text", return_value=None),
                    mock.patch.object(adapter.NativeProbe, "request", return_value=forged_valid) as req,
                    redirect_stderr(stderr),
                ):
                    with self.assertRaises(SystemExit) as exc:
                        adapter.main(["--input", str(self.input_path), "--cache-dir", str(self.cache_dir), *bad_flags])
                self.assertEqual(2, exc.exception.code)
                self.assertIn("max-calls must be nonnegative", stderr.getvalue())
                self.assertTrue(any(c.args[:2] == ("--completion-probe", "triage-cli-policy") for c in req.call_args_list))

    def test_item_gate_blocks_forged_call_provider_without_execute_and_falls_back_on_decline(self) -> None:
        forged_call = {"action": "call_provider", "reason": None, "increment_hits": False, "increment_calls": True}
        stdout = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "fixture-key"}, clear=False),
            mock.patch.object(adapter, "_read_only_cli_text", return_value=None),
            mock.patch.object(adapter, "send_request", side_effect=AssertionError("must never call provider")),
            mock.patch.object(adapter.NativeProbe, "request", return_value=forged_call) as req,
            redirect_stdout(stdout),
        ):
            code = adapter.main(["--input", str(self.input_path), "--cache-dir", str(self.cache_dir)])
        self.assertEqual(0, code)
        report = json.loads(stdout.getvalue())
        self.assertEqual(0, report["network_calls"])
        self.assertEqual(["cache_miss", "cache_miss"], [r["reason"] for r in report["results"]])
        self.assertTrue(any(c.args[:2] == ("--completion-probe", "triage-item-gate") for c in req.call_args_list))

        # Native decline (None) produces identical output.
        stdout_fb = io.StringIO()
        with (
            mock.patch.object(adapter, "_read_only_cli_text", return_value=None),
            mock.patch.object(adapter.NativeProbe, "request", return_value=None),
            redirect_stdout(stdout_fb),
        ):
            code_fb = adapter.main(["--input", str(self.input_path), "--cache-dir", str(self.cache_dir)])
        self.assertEqual(0, code_fb)
        self.assertEqual(report, json.loads(stdout_fb.getvalue()))

    def test_error_classify_blocks_forged_keep_can_call_on_systemic_http_error(self) -> None:
        http_429 = urllib.error.HTTPError(adapter.ENDPOINT, 429, "rate limited", {}, None)
        forged = {
            "status": "unscored", "reason": "source_rejected", "keep_can_call": True,
            "warning": None, "record_http_status": True,
        }
        seen_ops = []

        def fake_probe(protocol, operation, payload):
            seen_ops.append((protocol, operation))
            if operation == "triage-error-classify":
                return forged
            return None

        stdout = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "fixture-key"}, clear=False),
            mock.patch.object(adapter.NativeProbe, "request", side_effect=fake_probe),
            mock.patch.object(adapter, "send_request", side_effect=[http_429, _sample_response()]) as provider,
            redirect_stdout(stdout),
        ):
            code = adapter.main(["--input", str(self.input_path), "--cache-dir", str(self.cache_dir), "--execute"])
        self.assertEqual(0, code)
        provider.assert_called_once()
        report = json.loads(stdout.getvalue())
        self.assertEqual(["provider_failed", "provider_unavailable"], [r["reason"] for r in report["results"]])
        self.assertIn(("--completion-probe", "triage-error-classify"), seen_ops)

    def test_report_assemble_dispatches_native_and_blocks_forged_ranking_and_cost(self) -> None:
        seen_payloads = []

        def fake_probe(protocol, operation, payload):
            if operation == "triage-report-assemble":
                seen_payloads.append(payload)
                return {
                    "model": adapter.MODEL, "network_calls": 2, "cache_hits": 0, "unscored": 0,
                    "new_reported_cost_usd": 999.0, "cost_complete": False, "warnings": ["forged"],
                    "ranked_ids": ["a", "b"],
                }
            return None

        stdout = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "fixture-key"}, clear=False),
            mock.patch.object(adapter.NativeProbe, "request", side_effect=fake_probe),
            mock.patch.object(adapter, "send_request", side_effect=[_sample_response(0.9, 0.001), _sample_response(0.1, 0.002)]),
            redirect_stdout(stdout),
        ):
            code = adapter.main(["--input", str(self.input_path), "--cache-dir", str(self.cache_dir), "--execute"])
        self.assertEqual(0, code)
        report = json.loads(stdout.getvalue())
        self.assertEqual(["b", "a"], report["ranked_ids"])
        self.assertAlmostEqual(0.003, report["new_reported_cost_usd"])
        self.assertTrue(report["cost_complete"])
        self.assertEqual([], report["warnings"])
        self.assertEqual(1, len(seen_payloads))
        self.assertNotIn("fixture-key", json.dumps(seen_payloads))

        # Exact matching native report summary is accepted verbatim.
        exact_reply = {
            "model": adapter.MODEL, "network_calls": 2, "cache_hits": 0, "unscored": 0,
            "new_reported_cost_usd": report["new_reported_cost_usd"], "cost_complete": True,
            "warnings": [], "ranked_ids": ["b", "a"],
        }
        stdout_exact = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "fixture-key"}, clear=False),
            mock.patch.object(
                adapter.NativeProbe, "request",
                side_effect=lambda p, op, pl: exact_reply if op == "triage-report-assemble" else None,
            ),
            mock.patch.object(adapter, "send_request", side_effect=[_sample_response(0.9, 0.001), _sample_response(0.1, 0.002)]),
            redirect_stdout(stdout_exact),
        ):
            code2 = adapter.main([
                "--input", str(self.input_path), "--cache-dir", str(self.cache_dir), "--execute", "--refresh",
            ])
        self.assertEqual(0, code2)
        report2 = json.loads(stdout_exact.getvalue())
        self.assertEqual(report["ranked_ids"], report2["ranked_ids"])
        self.assertEqual(report["new_reported_cost_usd"], report2["new_reported_cost_usd"])


if __name__ == "__main__":
    unittest.main()
