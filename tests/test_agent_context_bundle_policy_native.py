#!/usr/bin/env python3
"""Focused tests for ContextBundlePolicy native dispatch, parity, negative controls, and fallback."""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from scripts import agent_context_bundle as acb
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS


class ContextBundlePolicyNativeTests(unittest.TestCase):
    def test_term_weights_preserve_unicode_multiplicity_and_isolate_query(self):
        from support.native_probe_transport import _process_environment

        op = "context-bundle-term-weights"
        terms = ["İ", "  ", "Private", "i\u0307", " private ", "PRIVATE"]
        expected = {"i\u0307": 2, "private": 2, " private ": 1}
        with patch.dict(os.environ, {"HOME": str(ROOT), "UNRELATED": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(_process_environment("--completion-probe", op)))
        for reply in ({"weights": [2, 2, 1]}, None, FileNotFoundError(), {"weights": [2, 2, True]},
                      {"weights": [1, 2, 2]}, {"weights": [2]}, {"weights": [2, 2, 1], "extra": 0}):
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=[reply]) as probe):
                weights = acb._term_weights(terms)
            probe.assert_called_once_with("--completion-probe", op, {"ids": [0, 1, 0, 2, 1]})
            self.assertEqual(expected, weights)
            self.assertIs(type(weights[" private "]), int)
            for text in ("i\u0307", "private", " private ", "other"):
                score = sum(term.lower() in text for term in terms if term.strip())
                self.assertEqual(score, sum(n for term, n in weights.items() if term in text))

    def test_term_weight_probe_bounds_and_absence(self):
        with patch.object(NativeProbe, "request") as probe:
            with patch.object(NativeProbe, "available", return_value=False):
                self.assertEqual({"a": 2}, acb._term_weights(["a", "A"]))
            with patch.object(NativeProbe, "available", return_value=True):
                self.assertEqual({}, acb._term_weights([" "]))
                self.assertEqual({"a": 1, "b": 1}, acb._term_weights(["a", "b"]))
                self.assertEqual({"a": 4097}, acb._term_weights(["a"] * 4097))
            probe.assert_not_called()

    def test_local_selection_is_stable_and_score_only(self):
        from support.native_probe_transport import _process_environment

        op = "context-bundle-selection"
        rows = [(score, {"id": i, "summary": "private"}) for i, score in enumerate([2, 1, 2, 3, 2])]
        expected = [item for _, item in sorted(rows, key=lambda pair: -pair[0])[:3]]
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"indices": [3, 0, 2]}
        ) as request:
            self.assertEqual(expected, acb._bounded_memories(rows))
            request.assert_called_once_with("--completion-probe", op, {"scores": [2, 1, 2, 3, 2], "max_items": 3})
        with patch.dict(os.environ, {"HOME": str(ROOT), "UNRELATED": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(_process_environment("--completion-probe", op)))

    def test_local_selection_rejects_invalid_plans_before_clipping(self):
        rows = [(1, {"summary": "😀" * 50}), (1, {"summary": "later"}),
                (2, {"summary": "x" * 1160}), (1, {"summary": "last"})]
        expected = [rows[2][1], {"summary": "😀" * 37 + "..."}]
        for reply in (None, OSError(), {"indices": [2, 1, 0]}, {"indices": [2, 0, 99]},
                      {"indices": [2, False, 1]}, {"indices": [2, 0, 1], "extra": True}):
            with self.subTest(reply=reply), patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", side_effect=[reply]
            ) as request:
                self.assertEqual(expected, acb._bounded_memories(rows))
                request.assert_called_once()
        with patch.object(NativeProbe, "available", return_value=False), patch.object(NativeProbe, "request") as request:
            self.assertEqual(expected, acb._bounded_memories(rows))
            request.assert_not_called()

    def test_local_selection_skips_small_and_oversized_batches(self):
        with patch.object(NativeProbe, "available", return_value=True), patch.object(NativeProbe, "request") as request:
            for size in (0, 3, 4097):
                rows = [(1, {"summary": str(i)}) for i in range(size)]
                self.assertEqual([item for _, item in rows[:3]], acb._bounded_memories(rows))
            request.assert_not_called()

    def test_operations_are_registered_as_isolated_completion_probes(self) -> None:
        for op in (
            "context-bundle-term-weights",
            "context-bundle-selection",
            "context-bundle-cli-parse",
            "context-bundle-terms-policy",
            "context-bundle-budget-policy",
            "context-bundle-validate-bundle",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_cli_parse_matches_argparse_dispatches_native_and_rejects_forged_replies(self) -> None:
        cases = [
            ["--project", "."],
            ["--p", ".", "--re=a", "--req", "a", "--ro", "feature", "--q", "-.5", "--w", "-"],
            ["--project=.", "--r=ambiguous"],
            ["--project=.", "--r", "ambiguous"],
            ["--project=.", "--query=--literal"],
            ["--project=.", "--query", "-not-a-number"],
            ["--project", "--help"],
            ["--unknown", "--help"],
            ["--project=.", "--", "--help"],
            ["--project=.", "-h"],
            ["-hx"],
            ["--help=1"],
            [],
        ]
        for argv in cases:
            expected = acb._parse_cli_args_python(argv)
            parser = argparse.ArgumentParser(prog="agent_context_bundle.py", exit_on_error=False)
            parser.add_argument("--project", required=True)
            parser.add_argument("--route", default="small-change")
            parser.add_argument("--required-doc", action="append", default=[])
            parser.add_argument("--query", default="")
            parser.add_argument("--worker-id", default=None)
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                try:
                    ns = parser.parse_args(argv)
                    self.assertEqual("ok", expected["status"], argv)
                    self.assertEqual(ns.project, expected["project"], argv)
                    self.assertEqual(ns.route, expected["route"], argv)
                    self.assertEqual(ns.required_doc, expected["required_docs"], argv)
                    self.assertEqual(ns.query, expected["query"], argv)
                    self.assertEqual(ns.worker_id, expected["worker_id"], argv)
                except SystemExit as exc:
                    if exc.code == 0:
                        self.assertEqual("help", expected["status"], argv)
                    else:
                        self.assertEqual("error", expected["status"], argv)
                        self.assertEqual(2, expected["exit_code"], argv)
                except argparse.ArgumentError:
                    self.assertEqual("error", expected["status"], argv)
                    self.assertEqual(2, expected["exit_code"], argv)

        valid_reply = {
            "status": "ok", "project": "/tmp/p", "route": "feature",
            "required_docs": ["AGENTS.md"], "query": "auth", "worker_id": "w1",
            "exit_code": 0, "error_kind": None, "error_detail": None,
        }
        argv = ["--project", "/tmp/p", "--route=feature", "--required-doc", "AGENTS.md",
                "--query", "auth", "--worker-id=w1"]
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=valid_reply) as probe,
        ):
            self.assertIs(valid_reply, acb._parse_cli_args(argv))
            probe.assert_called_once_with("--completion-probe", "context-bundle-cli-parse", {"argv": argv})

        for forged in (
            None,
            {**valid_reply, "exit_code": False},
            {**valid_reply, "project": "/etc/passwd"},
            {**valid_reply, "required_docs": []},
        ):
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=forged),
            ):
                safe = acb._parse_cli_args(argv)
                self.assertEqual(valid_reply, safe)
                self.assertIsNot(safe, forged)

    def test_terms_and_budget_policies_dispatch_native_and_reject_forged_replies(self) -> None:
        terms_reply = {"terms": ["src/a.py", "src/b.py"], "source": "worker_scope"}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=terms_reply) as probe,
        ):
            out = acb.ContextBundleCompiler.resolve_terms("x", {"owned_scope": ["src/a.py", "src/b.py"]})
            self.assertEqual(["src/a.py", "src/b.py"], out)
            probe.assert_called_once_with(
                "--completion-probe", "context-bundle-terms-policy",
                {"query": "x", "worker_scope_terms": ["src/a.py", "src/b.py"]},
            )

        scored = [
            (1, {"id": "a", "summary": "한" * 1160}),
            (1, {"id": "b", "summary": "🧪" * 41}),
            (1, {"id": "c", "summary": "ignored"}),
        ]
        budget_reply = {
            "selected": [
                {"index": 0, "summary": "한" * 1160, "truncated": False},
                {"index": 1, "summary": "🧪" * 37 + "...", "truncated": True},
            ],
            "used_chars": 1200,
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=budget_reply) as probe,
        ):
            bounded = acb.ContextBundleCompiler.bound_memories(scored)
            self.assertEqual(["a", "b"], [row["id"] for row in bounded])
            self.assertEqual("🧪" * 37 + "...", bounded[1]["summary"])
            self.assertEqual("context-bundle-budget-policy", probe.call_args.args[1])

        # Forged budget reply (oversized summary or bool/int confusion) fails closed to reference.
        for forged in (
            None,
            {**budget_reply, "used_chars": True},
            {"selected": [{"index": 2, "summary": "forged", "truncated": False}], "used_chars": 6},
        ):
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=forged),
            ):
                safe = acb.ContextBundleCompiler.bound_memories(scored)
                self.assertEqual(["a", "b"], [row["id"] for row in safe])
                self.assertEqual("🧪" * 37 + "...", safe[1]["summary"])

    def test_validate_bundle_and_main_dispatch_native_and_block_forged_approval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            bundle = {
                "schema_version": 1,
                "stage": "lead_pre_execution",
                "project": str(root),
                "route": "bugfix",
                "required_docs": ["AGENTS.md"],
                "project_memory": [
                    {"id": "m1", "review_on": "2026-12-25", "source_path": "a.py", "summary": "expired"}
                ],
                "memory_limits": {"max_items": 3, "max_chars": 1200},
                "worker_slice": None,
            }
            # Forged {"valid": True} on an expired memory item must fail closed.
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"valid": True, "reason": None}) as probe,
            ):
                verdict = acb.ContextBundleCompiler.validate_bundle(
                    bundle, expected_project=str(root), expected_route="bugfix",
                    expected_required_docs=["AGENTS.md"], expected_worker_id=None,
                    today_iso="2026-12-26",
                )
            self.assertEqual({"valid": False, "reason": "memory_invalid"}, verdict)
            self.assertEqual("context-bundle-validate-bundle", probe.call_args.args[1])

            buf = io.StringIO()
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=None) as probe,
                redirect_stdout(buf),
            ):
                rc = acb.main(["--project", str(root), "--route", "bugfix", "--required-doc", "AGENTS.md"])
            self.assertEqual(0, rc)
            out = json.loads(buf.getvalue())
            self.assertEqual(str(root), out["project"])
            self.assertEqual(["AGENTS.md"], out["required_docs"])
            ops = [call.args[1] for call in probe.call_args_list]
            self.assertEqual("context-bundle-cli-parse", ops[0])
            self.assertEqual("context-bundle-validate-bundle", ops[-1])


if __name__ == "__main__":
    unittest.main()
