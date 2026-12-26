"""Focused parity, negative-control, and fallback tests for moru_overhead_report native policy probes."""
from __future__ import annotations

import collections
import datetime as dt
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

import moru_overhead_report as overhead  # noqa: E402
from support import native_probe_transport
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS  # noqa: E402


class MoruOverheadReportPolicyNativeTests(unittest.TestCase):
    def test_isolated_completion_operations_register_overhead_report_policy_ops(self) -> None:
        expected = {
            "overhead-report-sample-order",
            "overhead-report-tool-ranking",
            "overhead-report-cli-plan",
            "overhead-report-filter-candidates",
            "overhead-report-budget-classify",
            "overhead-report-project-summary",
        }
        self.assertTrue(expected.issubset(_ISOLATED_COMPLETION_OPERATIONS))

    def test_sample_order_isolated_and_shared_across_quantiles(self):
        op = "overhead-report-sample-order"
        with mock.patch.dict(os.environ, {"HOME": str(ROOT), "UNRELATED": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(native_probe_transport._process_environment(
                "--completion-probe", op)))
        values = [0.0, -0.0, *range(126, 0, -1)]
        indices = sorted(range(len(values)), key=values.__getitem__)
        with (mock.patch.object(NativeProbe, "request", return_value={"indices": indices}) as probe,
              mock.patch.object(overhead, "sorted", create=True, side_effect=AssertionError("sorted twice"))):
            report = overhead.summarize([None, *values])
        probe.assert_called_once_with("--completion-probe", op, {"samples": values})
        self.assertEqual(128, report["n"])
        self.assertEqual(62.5, report["median"])
        self.assertEqual(113.3, report["p90"])

    def test_bad_sample_orders_and_declines_sort_once(self):
        values = [-0.0, 0.0, *range(1, 127)]
        order = list(range(128))
        for reply in (None, FileNotFoundError(), {"indices": order, "extra": True},
                      {"indices": [False, *order[1:]]}, {"indices": [1, 0, *order[2:]]},
                      {"indices": order[:-1]}, {"indices": [*order[:-1], 128]},
                      {"indices": [0, *order[:-1]]}, {"indices": order[::-1]}):
            with (mock.patch.object(NativeProbe, "request", side_effect=[reply]),
                  mock.patch.object(overhead, "sorted", create=True, wraps=sorted) as fallback):
                report = overhead.summarize(values)
            fallback.assert_called_once_with(values)
            self.assertEqual((62.5, 113.3), (report["median"], report["p90"]))

    def test_exceptional_and_out_of_bounds_samples_stay_local(self):
        with mock.patch.object(NativeProbe, "request") as probe:
            for value in (True, 2**53 + 1, float("inf"), float("nan")):
                samples = [value, *range(127)]
                self.assertEqual(sorted(samples), overhead._ordered_samples(samples))
            for count in (127, 4097):
                overhead.summarize([1] * count)
            probe.assert_not_called()

    def test_tool_ranking_preserves_boundary_ties_and_sends_only_counts(self):
        op = "overhead-report-tool-ranking"
        with mock.patch.dict(os.environ, {"HOME": str(ROOT), "UNRELATED": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(native_probe_transport._process_environment(
                "--completion-probe", op)))
        tools = collections.Counter({f"private-{i}": 3 for i in range(26)})
        tools["한"] = 4
        indices = [26, *range(24)]
        for reply in ({"indices": indices}, None, OSError(), {"indices": list(range(25))},
                      {"indices": [26, False, *range(1, 24)]}, {"indices": [999]},
                      {"indices": indices, "extra": True}):
            with mock.patch.object(NativeProbe, "available", return_value=True), mock.patch.object(
                NativeProbe, "request", side_effect=[reply]
            ) as request:
                self.assertEqual(tools.most_common(25), list(overhead._top_tools(tools).items()))
                request.assert_called_once_with("--completion-probe", op, {"counts": [3] * 26 + [4]})

    def test_tool_ranking_skips_small_wide_and_unsupported_samples(self):
        with mock.patch.object(NativeProbe, "request") as request:
            for size, value in ((25, 1), (4097, 1), (26, 2**63), (26, -1), (26, True), (26, 0.5), (26, 3)):
                tools = collections.Counter(dict.fromkeys(range(size), value))
                with mock.patch.object(NativeProbe, "available", return_value=value != 3):
                    self.assertEqual(tools.most_common(25), list(overhead._top_tools(tools).items()))
            request.assert_not_called()

    def test_cli_plan_resolves_worktrees_stdout_eligibility_and_rejects_forgeries(self) -> None:
        payload = {
            "checkout_path": "/w/moru-core-worktrees/branch-1",
            "moru_root": None,
            "alias_roots": ["/old/moru/", ""],
            "isolated": True,
            "stdout_encoding": "utf-8",
            "launcher_backend": "auto",
            "has_loader": True,
            "out": None,
            "md": None,
        }
        expected = overhead._plan_cli_policy_python(payload)
        self.assertEqual(expected["default_moru_root"], "/w/moru-core")
        self.assertEqual(expected["normalized_roots"], ["/w/moru-core", "/old/moru"])
        self.assertTrue(expected["native_stdout_eligible"])
        self.assertEqual(expected["output_mode"], "stdout_only")

        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value=dict(expected)) as req):
            self.assertEqual(overhead._plan_cli_policy(payload), expected)
        req.assert_called_once_with("--completion-probe", "overhead-report-cli-plan", payload)

        forged = dict(expected, native_stdout_eligible=False)
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value=forged)):
            self.assertEqual(overhead._plan_cli_policy(payload), expected)

        file_payload = dict(payload, moru_root="/custom/root/", out="r.json", md="r.md")
        file_plan = overhead._plan_cli_policy(file_payload, native=False)
        self.assertFalse(file_plan["native_stdout_eligible"])
        self.assertEqual(file_plan["output_mode"], "both")

    def test_filter_candidates_enforces_window_exclusions_chunking_and_fallback(self) -> None:
        payload = {
            "since_epoch": 1000.0,
            "exclude_sessions": ["skip"],
            "batch_size": 2,
            "candidates": [
                {"path": "/p/old.jsonl", "basename": "old.jsonl", "mtime_epoch": 900.0, "readable": True},
                {"path": "/p/skip-1.jsonl", "basename": "skip-1.jsonl", "mtime_epoch": 1200.0, "readable": True},
                {"path": "/p/bad.jsonl", "basename": "bad.jsonl", "mtime_epoch": 1200.0, "readable": False},
                {"path": "/p/a.jsonl", "basename": "a.jsonl", "mtime_epoch": 1200.0, "readable": True},
                {"path": "/p/b.jsonl", "basename": "b.jsonl", "mtime_epoch": 1300.0, "readable": True},
                {"path": "/p/c.jsonl", "basename": "c.jsonl", "mtime_epoch": 1400.0, "readable": True},
            ],
        }
        expected = overhead._filter_candidates_policy_python(payload)
        self.assertEqual(expected["eligible_count"], 3)
        self.assertEqual(expected["batches"], [["/p/a.jsonl", "/p/b.jsonl"], ["/p/c.jsonl"]])
        self.assertEqual(expected["skipped_counts"], {"before_window": 1, "excluded_session": 1, "unreadable": 1})

        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value=None) as req):
            self.assertEqual(overhead._filter_candidates_policy(payload), expected)
        req.assert_called_once_with("--completion-probe", "overhead-report-filter-candidates", payload)

    def test_budget_classify_handles_empty_healthy_elevated_over_budget_and_forgeries(self) -> None:
        cases = [
            ({"sessions": 0}, {}, "empty", []),
            ({
                "sessions": 3, "lifecycle_share_of_tool_calls_pct": 10.0,
                "injected_tokens_vs_new_input_pct": 5.0,
                "moru_hook_denials": {"n": 3, "sum": 0}, "stop_hook_blocks": {"n": 3, "sum": 0},
            }, {"start": {"n": 3, "p90": 45.0}}, "healthy", []),
            ({
                "sessions": 3, "lifecycle_share_of_tool_calls_pct": 10.0,
                "injected_tokens_vs_new_input_pct": 5.0,
                "moru_hook_denials": {"n": 3, "sum": 2}, "stop_hook_blocks": {"n": 3, "sum": 0},
            }, {"start": {"n": 3, "p90": 45.0}}, "elevated", ["moru_hook_denials_present"]),
            ({
                "sessions": 4, "lifecycle_share_of_tool_calls_pct": 30.0,
                "injected_tokens_vs_new_input_pct": 25.0,
                "moru_hook_denials": {"n": 4, "sum": 1}, "stop_hook_blocks": {"n": 4, "sum": 1},
            }, {"start": {"n": 4, "p90": 310.0}}, "over_budget", [
                "lifecycle_share_over_budget", "injected_tokens_over_budget",
                "hook_p90_latency_over_budget", "moru_hook_denials_present", "stop_hook_blocks_present",
            ]),
        ]
        for group, latency, status, findings in cases:
            with self.subTest(status=status):
                expected = overhead._classify_budget_policy(group, latency, native=False)
                self.assertEqual((expected["status"], expected["findings"]), (status, findings))
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", return_value={"status": "forged"}) as req):
                    self.assertEqual(overhead._classify_budget_policy(group, latency), expected)
                req.assert_called_once()
                self.assertEqual(req.call_args.args[:2], ("--completion-probe", "overhead-report-budget-classify"))

    def test_project_summary_covers_real_report_and_before_after_deltas(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            args = overhead.parse_args(["--projects-dir", tmp, "--timings", str(Path(tmp) / "none.jsonl")])
            report = overhead.build_report(args, dt.datetime(2026, 12, 26, tzinfo=dt.timezone.utc))
        summary = overhead._project_summary_policy("summary", {"report": report}, native=False)
        self.assertEqual(summary, {
            "sessions_by_group": {"all": 0, "moru_core": 0, "other_projects": 0},
            "timings_records": 0, "has_timings": False, "has_leaders": False,
        })

        cmp_payload = {
            "before": {
                "lifecycle_share_of_tool_calls_pct": 20.0,
                "guidance_read_share_of_reads_pct": 30.0,
                "injected_tokens_vs_new_input_pct": 15.0,
                "lifecycle_total": {"median": 4.0},
                "moru_injected_tokens_est": {"median": 500.0},
            },
            "after": {
                "lifecycle_share_of_tool_calls_pct": 12.5,
                "guidance_read_share_of_reads_pct": 30.0,
                "injected_tokens_vs_new_input_pct": 18.25,
                "lifecycle_total": {"median": 2.0},
                "moru_injected_tokens_est": {"median": 350.0},
            },
        }
        expected = overhead._project_summary_policy_python("compare", cmp_payload)
        self.assertEqual(expected["deltas"]["lifecycle_share_of_tool_calls_pct"]["direction"], "improved")
        self.assertEqual(expected["deltas"]["guidance_read_share_of_reads_pct"]["direction"], "unchanged")
        self.assertEqual(expected["deltas"]["injected_tokens_vs_new_input_pct"]["direction"], "regressed")
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value={"deltas": {}}) as req):
            self.assertEqual(overhead._project_summary_policy("compare", cmp_payload), expected)
        req.assert_called_once_with("--completion-probe", "overhead-report-project-summary",
                                    {"mode": "compare", **cmp_payload})


if __name__ == "__main__":
    unittest.main()
