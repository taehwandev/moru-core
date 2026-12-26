"""Unit tests for Unit #16 project-memory policy probes, parity, and fail-closed fallbacks."""

from __future__ import annotations

import io
import json
import os
import shlex
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_project_memory as memory  # noqa: E402
import agent_project_memory_consolidate as consolidate  # noqa: E402
from support import native_probe_transport  # noqa: E402


class ScopedRecallTests(unittest.TestCase):
    def test_scope_admission_projects_only_slugs_and_flags(self):
        args = memory._memory_parser().parse_args([
            "--project", ".", "capture", "--role", "dev", "--domain", "api-2",
            "--source", "private", "--source-path", "private.py", "--review-on", "2027-01-01",
        ])
        probe = native_probe_transport.NativeProbe
        exact = {"scope": "rd_dev_api-2", "error": None}
        for reply in (exact, None, OSError(), {}, dict(exact, scope="rd_admin_api-2"),
                      dict(exact, error="source"), dict(exact, extra=True)):
            with mock.patch.object(probe, "available", return_value=True), mock.patch.object(
                    probe, "request", side_effect=[reply]) as req:
                self.assertEqual(memory._scope_admission(args), exact["scope"])
                req.assert_called_once_with("--completion-probe", "memory-scope-admission", {
                    "role": "dev", "domain": "api-2", "capture": True, "conflict": False,
                    "has_path": True, "has_source": True,
                })

    def test_forged_scope_cannot_bypass_admission(self):
        args = memory._memory_parser().parse_args(["--project", ".", "recall", "--role", "a" * 18, "--domain", "api"])
        probe = native_probe_transport.NativeProbe
        with mock.patch.object(probe, "available", return_value=False), mock.patch.object(probe, "request") as req:
            self.assertEqual(memory._scope_admission(args), "rd_" + "a" * 18 + "_api")
            req.assert_not_called()
        with mock.patch.object(probe, "available", return_value=True), mock.patch.object(
                probe, "request", return_value={"scope": "rd_dev_api", "error": None}):
            args.command, args.source_path, args.source = "capture", ["p"], " "
            with self.assertRaisesRegex(ValueError, "project source"):
                memory._scope_admission(args)
            for args.role in (None, "a" * 19, "Dev", "a_b", "한"):
                with self.assertRaisesRegex(ValueError, "lowercase slugs"):
                    memory._scope_admission(args)
            args.scope = ""
            with self.assertRaisesRegex(ValueError, "cannot be combined"):
                memory._scope_admission(args)

    def test_exact_scope_order_and_forged_admission(self):
        scope = "rd_reviewer_queue"
        row = dict(scope=scope, status="active", source="project: private", body="private",
                   source_files=["private"])
        ranked = [row, dict(row, scope="rd_dev_queue"), dict(row, scope="rd_reviewer_other"),
                  dict(row, status="pending"), dict(row, analysis=None), dict(row, source="project:x"),
                  dict(row, source_files=[]), dict(row, body="second")]
        probe = native_probe_transport.NativeProbe
        with mock.patch.object(probe, "available", return_value=False), mock.patch.object(probe, "request") as req:
            expected = memory._scoped_candidates(scope, ranked)
            self.assertEqual(expected, [row, ranked[-1]])
            req.assert_not_called()
        for reply in ({"mask": "10000001"}, None, OSError(), {"mask": "11111111"},
                      {"mask": "1"}, {"mask": True}, {"mask": "00000000", "extra": 1}):
            with (self.subTest(reply=reply), mock.patch.object(probe, "available", return_value=True),
                  mock.patch.object(probe, "request", side_effect=[reply]) as req):
                actual = memory._scoped_candidates(scope, ranked)
                self.assertEqual(actual, expected)
                self.assertIs(actual[0], row)
                req.assert_called_once()
                protocol, operation, payload = req.call_args.args
                self.assertEqual((protocol, operation), ("--completion-probe", "memory-scoped-recall"))
                self.assertEqual(payload["scope"], scope)
                self.assertEqual(len(payload["rows"]), len(ranked))
                self.assertNotIn("private", json.dumps(payload))

    def test_isolated_environment(self):
        with mock.patch.dict(os.environ, {"HOME": str(ROOT), "PRIVATE": "hidden"}, clear=True):
            for op in ("memory-scoped-recall", "memory-scope-admission"):
                env = native_probe_transport._process_environment("--completion-probe", op)
                self.assertEqual(set(env), {"HOME", "MORU_HOME"})


class RecallWindowTests(unittest.TestCase):
    def setUp(self):
        self.rows = [{"body": "비공개"}, {"body": "private"}]
        self.bases = [json.dumps(row, ensure_ascii=False) for row in self.rows]
        self.widths = list(map(len, self.bases))
        self.selection = dict(selected=self.rows, parents=[], window=(1, self.widths))
        fields = mock.patch.object(memory, "_context_fields", side_effect=lambda row, parents: row)
        fields.start()
        self.addCleanup(fields.stop)

    def test_exact_budget_and_local_materialization(self):
        probe = native_probe_transport.NativeProbe
        budget = self.widths[0]
        with mock.patch.object(memory, "MAX_RECALL_CHARS", budget):
            with mock.patch.object(probe, "available", return_value=False):
                expected = memory._prepare_ranked_window(self.selection)
            self.assertEqual(expected["prefix"], ["- " + self.bases[0]])
            self.assertEqual(expected["bases"], self.bases[1:])
            for reply in ({"prefix": 1}, None, {"prefix": 2}, {"prefix": None}, {"prefix": 0, "extra": 1}):
                with (self.subTest(reply=reply), mock.patch.object(probe, "available", return_value=True),
                      mock.patch.object(probe, "request", return_value=reply) as request):
                    result = memory._prepare_ranked_window(self.selection)
                    self.assertEqual(result, expected)
                    self.assertIs(result["selected"][0], self.rows[1])
                    request.assert_called_once_with("--completion-probe", "memory-recall-window", {
                        "start": 1, "costs": self.widths, "widths": self.widths, "budget": budget,
                    })

    def test_forged_prefix_cannot_bypass_budget_or_tail_width(self):
        probe = native_probe_transport.NativeProbe
        for budget, costs in ((self.widths[0] - 1, self.widths), (1200, [self.widths[0], 1])):
            selection = dict(self.selection, window=(1, costs))
            with (mock.patch.object(memory, "MAX_RECALL_CHARS", budget),
                  mock.patch.object(probe, "available", return_value=True),
                  mock.patch.object(probe, "request", return_value={"prefix": 1})):
                self.assertIs(memory._prepare_ranked_window(selection), selection)


class AnalysisFreshnessTests(unittest.TestCase):
    def setUp(self):
        self.current = "a" * 64
        self.snapshots = ["b" * 64, self.current, "c" * 64, self.current]
        self.rows = [dict(id=str(i), body="private", analysis={"inputs": value})
                     for i, value in enumerate(self.snapshots)]
        self.outputs = [dict(item={"id": row["id"]}, size=20) for row in self.rows]

    def test_current_positions_preserve_rank_and_projection_identity(self):
        from support.native_memory_status import filter_analysis_snapshots

        with mock.patch.object(native_probe_transport.NativeProbe, "request",
                               return_value={"positions": [1, 3]}) as probe:
            rows, outputs = filter_analysis_snapshots(self.rows, self.outputs, self.current)
        probe.assert_called_once_with("--completion-probe", "memory-analysis-freshness",
                                      {"current": self.current, "snapshots": self.snapshots})
        self.assertEqual(2, len(rows))
        for offset, index in enumerate((1, 3)):
            self.assertIs(self.rows[index], rows[offset])
            self.assertIs(self.outputs[index], outputs[offset])

    def test_decline_or_bad_positions_leave_python_in_charge(self):
        from support.native_memory_status import filter_analysis_snapshots

        for reply in (None, {}, *({"positions": p} for p in (
            [], [1], [3, 1], [1, 1], [0, 3], [True, 3], [1, 4], None
        ))):
            with self.subTest(reply=reply), mock.patch.object(
                native_probe_transport.NativeProbe, "request", return_value=reply
            ):
                rows, outputs = filter_analysis_snapshots(self.rows, self.outputs, self.current)
                self.assertIs(self.rows, rows)
                self.assertIs(self.outputs, outputs)

    def test_analysis_recall_checks_sources_after_snapshot_selection(self):
        from support.native_memory_status import NativeMemoryStatus

        for row in self.rows:
            row["source_files"] = [{"path": row["id"], "blob": "a" * 40}]
        for reply in (None, {"positions": [1, 3]}, {"positions": [0, 3]}):
            with (
                self.subTest(reply=reply),
                mock.patch.object(memory, "_analysis_lookup", return_value=(self.rows, self.outputs)),
                mock.patch.object(memory.EvidenceInputs, "capture", return_value=self.current),
                mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=reply),
                mock.patch.object(NativeMemoryStatus, "_request", return_value=None),
                mock.patch.object(NativeMemoryStatus, "evaluate", return_value=None),
                mock.patch.object(memory, "_source_blob", side_effect=["b" * 40, "a" * 40]) as status,
            ):
                result = memory._analysis_recall(ROOT, "analysis", "Q", "C")
                self.assertEqual([{"id": "3"}], result)
                self.assertEqual(["1", "3"], [call.args[1] for call in status.call_args_list])

    def test_malformed_and_already_current_batches_skip_dispatch(self):
        from support.native_memory_status import filter_analysis_snapshots

        with mock.patch.object(native_probe_transport.NativeProbe, "request") as probe:
            filter_analysis_snapshots(self.rows[1::2], None, self.current)
            self.rows[-1]["analysis"]["inputs"] = "X" * 64
            filter_analysis_snapshots(self.rows, None, self.current)
            probe.assert_not_called()


class ProjectMemoryPolicyNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name).resolve()
        env = mock.patch.dict(os.environ, {"MORU_STATE_HOME": str(self.project / "state-home")})
        env.start()
        self.addCleanup(env.stop)
        self.review_on = (date.today() + timedelta(days=30)).isoformat()

    def _capture_sample(self, body: str = "Use checked contracts.") -> dict:
        return memory._capture(
            self.project, body=body, source="design note", scope="task", review_on=self.review_on,
        )

    def test_memory_policy_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.project), "OPENROUTER_API_KEY": "secret", "ANTHROPIC_API_KEY": "secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in ("memory-retire-policy", "memory-cli-guard", "memory-summary-notice",
                       "memory-analysis-freshness", "memory-recall-window"):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_retire_dispatches_native_blocks_forged_skip_and_keeps_idempotency(self) -> None:
        rec = self._capture_sample()
        forged_noop = {
            "already_retired": True, "write_needed": False, "next_status": "retired",
            "set_retired_at": None, "set_replaced_by": None,
        }
        with mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=forged_noop) as req:
            retired = memory._retire(self.project, rec["id"])
        self.assertEqual("retired", retired["status"])
        self.assertTrue(retired.get("retired_at"))
        # The subsequent atomic write may also probe capsule outbound policy.
        calls = [call.args[:2] for call in req.call_args_list]
        self.assertEqual(1, calls.count(("--completion-probe", "memory-retire-policy")))

        # Second retire is idempotent even if a forged reply asks to rewrite.
        forged_rewrite = {
            "already_retired": False, "write_needed": True, "next_status": "retired",
            "set_retired_at": "2099-01-01T00:00:00+00:00", "set_replaced_by": "0123456789abcdef",
        }
        with (
            mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=forged_rewrite),
            mock.patch.object(memory, "atomic_write_json", side_effect=AssertionError("must not rewrite")),
        ):
            again = memory._retire(self.project, rec["id"])
        self.assertEqual(retired["retired_at"], again["retired_at"])
        self.assertNotIn("replaced_by", again)

        # Native decline (None) falls back cleanly on a fresh record.
        rec2 = self._capture_sample("Second record.")
        with mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=None):
            retired2 = memory._retire(self.project, rec2["id"], replaced_by=rec["id"])
        self.assertEqual("retired", retired2["status"])
        self.assertEqual(rec["id"], retired2["replaced_by"])

    def test_cli_guard_blocks_forged_valid_on_bad_retire_id_mixed_recall_and_negative_days(self) -> None:
        forged_valid = {"valid": True, "mode": "retire", "mutating": True, "error": None}
        stderr = io.StringIO()
        with (
            mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=forged_valid) as req,
            redirect_stderr(stderr),
        ):
            with self.assertRaises(SystemExit) as exc:
                memory._main(["--project", str(self.project), "retire", "BAD-ID"])
        self.assertEqual(2, exc.exception.code)
        self.assertIn("invalid memory id", stderr.getvalue())
        self.assertEqual(("--completion-probe", "memory-cli-guard"), req.call_args.args[:2])

        forged_recall = {"valid": True, "mode": "analysis", "mutating": False, "error": None}
        stderr2 = io.StringIO()
        with (
            mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=forged_recall) as req2,
            redirect_stderr(stderr2),
        ):
            with self.assertRaises(SystemExit) as exc2:
                memory._main([
                    "--project", str(self.project), "recall",
                    "--analysis-question", "Q?", "--analysis-context", "C", "--request", "mix",
                ])
        self.assertEqual(2, exc2.exception.code)
        self.assertIn("cannot be mixed", stderr2.getvalue())
        self.assertEqual(("--completion-probe", "memory-cli-guard"), req2.call_args.args[:2])

        with mock.patch.object(
            native_probe_transport.NativeProbe, "request",
            return_value={"valid": True, "mode": "consolidate", "mutating": False, "error": None},
        ) as req3:
            with self.assertRaisesRegex(ValueError, "--within-days must not be negative"):
                consolidate.findings([], 0, today=date.today(), within_days=-5)
        self.assertEqual(("--completion-probe", "memory-cli-guard"), req3.call_args.args[:2])

    def test_summary_notice_dispatches_native_quotes_paths_and_blocks_forged_notice(self) -> None:
        empty_report = {
            "expired": [], "expiring": [], "duplicate_groups": [],
            "shared_source_groups": [], "unfinished_replacements": [],
        }
        forged = {"line": "Project memory upkeep: expired=9 -> fake", "command": "fake", "has_findings": True}
        with mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=forged) as req:
            self.assertEqual("", consolidate.summary_line(empty_report, self.project, "moru-hook"))
        self.assertEqual(("--completion-probe", "memory-summary-notice"), req.call_args.args[:2])

        non_empty = {**empty_report, "expired": [{"id": "a"}], "duplicate_groups": [{"ids": ["a", "b"]}]}
        tricky_project = Path("/tmp/o'brien 한글 repo")
        launcher = "/home/u/.moru/bin/moru-hook"
        expected_cmd = shlex.join([launcher, "project-memory", "--project", str(tricky_project), "consolidate"])
        expected_line = (
            f"Project memory upkeep: expired=1 expiring=0 duplicates=1 shared_source=0 unfinished=0 -> {expected_cmd}"
        )
        exact_reply = {"line": expected_line, "command": expected_cmd, "has_findings": True}
        with mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=exact_reply):
            self.assertEqual(expected_line, consolidate.summary_line(non_empty, tricky_project, launcher))
        with mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=None):
            self.assertEqual(expected_line, consolidate.summary_line(non_empty, tricky_project, launcher))

    def test_retire_cli_succeeds_end_to_end_on_native_decline(self) -> None:
        rec = self._capture_sample()
        stdout = io.StringIO()
        with (
            mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=None),
            redirect_stdout(stdout),
        ):
            code = memory._main(["--project", str(self.project), "retire", rec["id"]])
        self.assertEqual(0, code)
        self.assertEqual("retired", json.loads(stdout.getvalue())["status"])


if __name__ == "__main__":
    unittest.main()
