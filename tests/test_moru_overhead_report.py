"""The overhead report aggregates sessions inside the requested window only."""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from moru_overhead_report import aggregate, build_report, parse_args, render_markdown
from support.native_overhead_report import NativeProbe, NativeOverheadReport

NOW = dt.datetime(2026, 10, 18, tzinfo=dt.timezone.utc)


def _session(cwd: str, stamp: str, command: str) -> str:
    entry = {
        "type": "assistant", "timestamp": stamp, "cwd": cwd,
        "message": {"id": stamp, "usage": {"input_tokens": 100},
                    "content": [{"type": "tool_use", "id": stamp, "name": "Bash", "input": {"command": command}}]},
    }
    return json.dumps(entry) + "\n"


class OverheadReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        projects = self.base / "projects" / "p"
        projects.mkdir(parents=True)
        (projects / "inside.jsonl").write_text(
            _session("/w/moru-core", "2026-10-10T00:00:00Z", "moru-hook start") +
            _session("/w/moru-core", "2026-10-10T00:01:00Z", "ls"), encoding="utf-8")
        (projects / "other.jsonl").write_text(
            _session("/w/app", "2026-10-11T00:00:00Z", "moru-hook review"), encoding="utf-8")
        old = projects / "old.jsonl"
        old.write_text(_session("/w/app", "2026-08-01T00:00:00Z", "moru-hook finish"), encoding="utf-8")
        stamp = dt.datetime(2026, 8, 1, tzinfo=dt.timezone.utc).timestamp()
        os.utime(old, (stamp, stamp))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _report(self, *extra: str) -> dict:
        args = parse_args([
            "--projects-dir", str(self.base / "projects"), "--timings", str(self.base / "none.jsonl"),
            "--moru-root", "/w/moru-core", "--until", NOW.isoformat(), *extra,
        ])
        return build_report(args, NOW)

    def test_subagents_follow_all_direct_files_and_hidden_files_are_skipped(self):
        from moru_overhead_report import NativeOverhead, collect_sessions

        projects = self.base / "projects"
        nested = projects / "p" / "session" / "subagents"
        nested.mkdir(parents=True)
        for name in ("child.jsonl", ".hidden.jsonl", "child.jsonl.bak"):
            (nested / name).touch()
        (projects / "q").mkdir()
        (projects / "q" / "direct.jsonl").touch()
        for flag in (False, True):
            args = parse_args(["--projects-dir", str(projects)])
            args.include_subagents = flag
            with patch.object(NativeOverhead, "measure_many", return_value=[]) as measure:
                collect_sessions(args, [], dt.datetime.fromtimestamp(0, dt.timezone.utc), NOW, {})
            names = [Path(path).name for path in measure.call_args.args[0]]
            if flag:
                self.assertEqual(names.pop(), "child.jsonl")
            self.assertCountEqual(names, ["inside.jsonl", "other.jsonl", "old.jsonl", "direct.jsonl"])

    def test_session_timestamp_ties_retain_first_offsets_in_both_directions(self):
        from claude_transcript_overhead import SessionTally, new_shared_counters

        endpoints = ["2026-12-01T09:00:00.000001+09:00", "2026-12-01T09:00:00.010000+09:00"]
        for order in (endpoints, endpoints[::-1]):
            tally = SessionTally("x", [], new_shared_counters())
            for stamp in [*order, "2026-12-01T00:00:00.000001Z", "2026-12-01T00:00:00.010000Z"]:
                tally.add({"timestamp": stamp})
            row = tally.finish()
            self.assertEqual(endpoints, [row[key].isoformat() for key in ("first_ts", "last_ts")])

    def test_session_batch_validates_every_row_before_updating_counters(self):
        from claude_transcript_overhead import SessionTally, new_shared_counters
        from support.native_overhead import NativeOverhead

        paths = ["/p/a.jsonl", "/p/b.jsonl"]
        items = []
        for index, path in enumerate(paths):
            row = SessionTally(path, [], new_shared_counters()).finish()
            delta = {"notes": {"note": 1}, "denials": {}, "hook_latency": {"hook": [index]}}
            items.append(json.loads(json.dumps({"row": row, "shared": delta})))
        shared = new_shared_counters()
        for invalid in (items[:1], items[::-1], [items[0], {}], [items[0], {"fallback": True}],
                        [items[0], {"fallback": 0}], [{"fallback": 0}, {}]):
            with patch.object(NativeProbe, "request", return_value={"sessions": invalid}):
                self.assertIsNone(NativeOverhead.measure_many(paths, [], shared, (None, NOW)))
                self.assertEqual(new_shared_counters(), shared)
        with patch.object(NativeProbe, "request", return_value={"sessions": items}) as probe:
            rows = NativeOverhead.measure_many(paths, [], shared, (None, NOW))
            probe.assert_called_once_with("--overhead-probe", "session", {
                "paths": paths, "roots": [], "window": [None, NOW.isoformat()]})
        self.assertEqual(["a.jsonl", "b.jsonl"], [row["file"] for row in rows])
        self.assertEqual(2, shared["notes"]["note"])
        self.assertEqual([0, 1], shared["hook_latency"]["hook"])

        shared = new_shared_counters()
        def fallback(path, roots, counters, window):
            counters["hook_latency"]["hook"].append(10)
            return {"file": "other.jsonl"}

        mixed = [items[0], {"fallback": 1}, items[1]]
        with patch.object(NativeProbe, "request", return_value={"sessions": mixed}), patch(
            "claude_transcript_overhead._read_session", side_effect=fallback,
        ) as replay:
            rows = NativeOverhead.measure_many([paths[0], "/p/other.jsonl", paths[1]], [], shared, (None, NOW))
        replay.assert_called_once_with("/p/other.jsonl", [], shared, (None, NOW))
        self.assertEqual(["a.jsonl", "other.jsonl", "b.jsonl"], [row["file"] for row in rows])
        self.assertEqual([0, 10, 1], shared["hook_latency"]["hook"])
        self.assertEqual(2, shared["notes"]["note"])

    def test_declined_transcripts_are_read_once_without_single_file_retries(self):
        from claude_transcript_overhead import measure_session, new_shared_counters
        from support.native_overhead import NativeOverhead

        paths = [str(self.base / "projects" / "p" / name) for name in ("inside.jsonl", "other.jsonl")]
        roots, window = ["/w/moru-core"], (None, NOW)
        expected, shared = new_shared_counters(), new_shared_counters()
        with patch.object(NativeProbe, "request", return_value=None):
            rows = [measure_session(path, roots, expected, window) for path in paths]
        declines = {"sessions": [{"fallback": 0}, {"fallback": 1}]}
        with patch.object(NativeProbe, "request", side_effect=[declines]) as probe:
            self.assertEqual(rows, NativeOverhead.measure_many(paths, roots, shared, window))
        probe.assert_called_once()
        self.assertEqual(expected, shared)
        with patch.object(NativeProbe, "request", return_value={"sessions": [{"fallback": 0}, {}]}):
            self.assertIsNone(NativeOverhead.measure_many(["/missing", paths[1]], roots, shared, window))
        self.assertEqual(expected, shared)

    def test_collection_replays_only_selected_rows_of_a_full_batch_in_order(self):
        import claude_transcript_overhead as transcript
        from moru_overhead_report import collect_sessions

        projects = self.base / "projects"
        paths = [str(projects / "p" / f"{i}.jsonl") for i in range(8)]
        args = parse_args(["--projects-dir", str(projects), "--min-turns", "0"])
        roots = ["/w/moru-core"]
        window = (dt.datetime.fromtimestamp(0, dt.timezone.utc), NOW)
        shared = transcript.new_shared_counters()
        items = []
        for i, path in enumerate(paths):
            Path(path).touch()
            if i in (0, 3, 7):
                items.append({"fallback": i})
                continue
            row = transcript.SessionTally(path, roots, shared).finish()
            delta = {"notes": {}, "denials": {}, "hook_latency": {"hook": [i]}}
            items.append(json.loads(json.dumps({"row": row, "shared": delta})))

        def replay(path, roots, counters, window):
            counters["hook_latency"]["hook"].append(paths.index(path))
            return transcript.SessionTally(path, roots, counters, window).finish()

        with (patch("moru_overhead_report.glob.glob", return_value=paths),
              patch.object(NativeProbe, "request", side_effect=[{"sessions": items}]) as probe,
              patch.object(transcript, "_read_session", side_effect=replay) as read):
            rows = collect_sessions(args, roots, *window, shared)
        probe.assert_called_once()
        self.assertEqual(paths, probe.call_args.args[2]["paths"])
        self.assertEqual([paths[i] for i in (0, 3, 7)], [call.args[0] for call in read.call_args_list])
        self.assertEqual([Path(path).name for path in paths], [row["file"] for row in rows])
        self.assertEqual(list(range(8)), shared["hook_latency"]["hook"])

    def test_dual_output_uses_one_request_and_rejects_partial_pairs(self):
        from moru_overhead_report import main

        report = self._report()
        with patch.object(NativeProbe, "available", return_value=False):
            expected = {"json": json.dumps(report, indent=2, ensure_ascii=False),
                        "markdown": render_markdown(report)}
        out, md = self.base / "report.json", self.base / "report.md"
        for reply in (expected, {"json": "wrong", "markdown": False}, None):
            with (patch("moru_overhead_report.build_report", return_value=report),
                  patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=[reply, None, None]) as probe):
                self.assertEqual(0, main(["--out", str(out), "--md", str(md)]))
                self.assertEqual(1 if reply is expected else 3, probe.call_count)
                self.assertEqual("json-markdown", probe.call_args_list[0].args[2]["format"])
                self.assertEqual(expected["json"] + "\n", out.read_text(encoding="utf-8"))
                self.assertEqual(expected["markdown"], md.read_text(encoding="utf-8"))

    def test_analysis_batches_timings_and_retries_only_missing_or_invalid_summary(self):
        with patch.object(NativeProbe, "request", return_value=None):
            empty = aggregate([])
        base = dict.fromkeys(("all", "moru_core", "other_projects"), empty)
        base["moru_hook_latency_ms_from_transcripts"] = {}
        timing = {"records": 0, "per_hook_ms": {}, "status": {}}
        for extra, expected in (
            ({"timings_jsonl": timing}, ["analyze"]),
            ({}, ["analyze", "timings"]),
            ({"timings_jsonl": {**timing, "records": 2}}, ["analyze", "timings"]),
        ):
            def request(protocol, operation, data):
                if operation == "analyze":
                    self.assertEqual({"path": str(self.base / "none.jsonl")}, data["timings"])
                    return {**base, **extra}
                return timing

            with patch("moru_overhead_report.collect_sessions", return_value=[]), patch.object(
                NativeProbe, "request", side_effect=request,
            ) as probe:
                report = self._report()
            self.assertEqual(timing, report["timings_jsonl"])
            self.assertEqual(expected, [call.args[1] for call in probe.call_args_list])

    def test_batched_leaders_preserve_ties_and_decline_invalid_counts(self):
        with patch.object(NativeProbe, "request", return_value=None):
            empty = aggregate([])
        base = dict.fromkeys(("all", "moru_core", "other_projects"), empty)
        base["moru_hook_latency_ms_from_transcripts"] = {}
        notes = {"z": 1, "a": 1}
        leaders = {"top_policy_notes": [{"message": k, "count": 1} for k in notes],
                   "top_hook_denials": []}
        for extra in ({"leaders": leaders}, {}, {"leaders": {**leaders, "top_hook_denials": [False]}}):
            with patch.object(NativeProbe, "request", return_value={**base, **extra}) as probe:
                result = NativeOverheadReport.analyze([], {}, counters=(notes, {}))
                probe.assert_called_once()
                self.assertEqual(["z", "a"], list(probe.call_args.args[2]["leaders"]["notes"]))
                self.assertEqual({**base, **extra} if extra.get("leaders") == leaders else base, result)

    def test_wide_minimum_turns(self):
        self.assertEqual(0, self._report("--min-turns=+９_223372036854775808")["all"]["sessions"])
        self.assertEqual(2, self._report("--min-turns=-9223372036854775809")["all"]["sessions"])
        self.assertEqual(2, self._report("--min-turns=9223372036854775808", "--min-turns=1")["all"]["sessions"])
        with patch("sys.stderr"), self.assertRaises(SystemExit) as exit_info:
            parse_args(["--min-turns=9223372036854775808__0"])
        self.assertEqual(2, exit_info.exception.code)

    def test_window_and_project_split(self) -> None:
        report = self._report("--days", "30")
        self.assertEqual(2, report["all"]["sessions"])
        self.assertEqual(1, report["moru_core"]["sessions"])
        self.assertEqual(50.0, report["moru_core"]["lifecycle_share_of_tool_calls_pct"])
        self.assertEqual({"start": 1, "review": 1}, report["all"]["lifecycle_calls_by_subcommand_total"])
        self.assertEqual(0, report["timings_jsonl"]["records"])

    def test_since_excludes_earlier_sessions_and_markdown_renders(self) -> None:
        report = self._report("--since", "2026-10-11T00:00:00+00:00")
        self.assertEqual(1, report["all"]["sessions"])
        text = render_markdown(report)
        self.assertIn("| lifecycle (launcher) Bash calls | 1.0 |", text)
        self.assertIn("Sessions: all=1, moru-core=0, other=1", text)

    def test_analysis_session_projection_excludes_paths_and_unrelated_fields(self):
        row = dict.fromkeys(NativeOverheadReport.NUMERIC, 0)
        row.update(tok_input=2**63 - 1, tools={"Read": 2}, lifecycle_calls={}, moru_core=True,
                   file="secret.jsonl", cwd="/private", project_dir="internal")
        expected = {key: value for key, value in row.items() if key not in ("file", "cwd", "project_dir")}
        self.assertEqual([expected], NativeOverheadReport._rows([row], core=True))
        row["tools"]["Read"] = True
        self.assertIsNone(NativeOverheadReport._rows([row], core=True))

    def test_top_tools_keep_ties_and_use_reads_outside_top_25(self):
        row = dict.fromkeys(NativeOverheadReport.NUMERIC, 0)
        names = ["z\n한", "a"] + [str(i) for i in range(24)]
        row.update(tools={**dict.fromkeys(names, 3), "Read": 2},
                   lifecycle_calls={}, guidance_reads=1, tok_input=0, tok_total=0, moru_core=True)
        with patch.object(NativeProbe, "request", return_value=None):
            result = aggregate([row])
        self.assertEqual(names[:25], list(result["tool_calls_by_name_total"]))
        self.assertEqual(50, result["guidance_read_share_of_reads_pct"])
        row["tools"]["Read"] = False
        self.assertIsNone(NativeOverheadReport._rows([row], core=True))

    def test_partitions_keep_session_order_and_require_boolean_membership(self):
        row = dict.fromkeys(NativeOverheadReport.NUMERIC, 0)
        row.update(tok_input=0, tok_total=0, lifecycle_calls={})
        rows = [dict(row, moru_core=flag, tools={name: 1}) for flag, name in
                ((True, "z"), (False, "m"), (True, "a"))]
        with patch.object(NativeProbe, "request", return_value=None):
            for group, keys in ((rows, ["z", "m", "a"]), (rows[::2], ["z", "a"]),
                                (rows[1::2], ["m"]), ([], [])):
                result = aggregate(group)
                self.assertEqual(keys, list(result["tool_calls_by_name_total"]))
                self.assertEqual(len(keys), result["sessions"])
        rows[1]["moru_core"] = 1
        self.assertIsNone(NativeOverheadReport._rows(rows, core=True))

    def test_session_columns_keep_empty_and_fractional_statistics(self):
        row = dict.fromkeys(NativeOverheadReport.NUMERIC, 0)
        row.update(tok_input=0, tok_total=0, tools={}, lifecycle_calls={}, moru_core=True)
        with patch.object(NativeProbe, "request", return_value=None):
            self.assertEqual({"n": 0}, aggregate([])["tool_calls"])
            result = aggregate([row, dict(row, tool_calls=5), dict(row, tool_calls=2)])
        self.assertEqual({"n": 3, "sum": 7, "median": 2, "mean": 2.33, "p90": 4.4},
                         result["tool_calls"])
        row["tool_calls"] = 1.5
        self.assertIsNone(NativeOverheadReport._rows([row], core=True))

    def test_wide_report_shares_round_only_after_integer_division(self):
        numerator, denominator = 382355608363755, 9007199254740991
        self.assertEqual(4.25, round(float(100 * numerator) / denominator, 2))
        row = dict.fromkeys(NativeOverheadReport.NUMERIC, 0)
        row.update(tok_input=0, lifecycle_total=numerator, tool_calls=denominator, guidance_reads=63500754745924,
                   tools={"Read": 1 << 53}, lifecycle_calls={}, moru_core=True)
        other = dict.fromkeys(NativeOverheadReport.NUMERIC, 0)
        other.update(tok_input=0, tools={"Read": 1}, lifecycle_calls={}, moru_core=False)
        with patch.object(NativeProbe, "request", return_value=None):
            result = aggregate([row, other])
            self.assertEqual(4.24, result["lifecycle_share_of_tool_calls_pct"])
            self.assertEqual(0.70, result["guidance_read_share_of_reads_pct"])
            self.assertEqual(300.0, aggregate([dict(other, lifecycle_total=3)])["lifecycle_share_of_tool_calls_pct"])

    def test_wide_token_aggregates_require_exact_integer_sums(self):
        wide = 2**53 + 1
        row = dict.fromkeys(NativeOverheadReport.NUMERIC, 0)
        row.update(tok_input=wide, tok_total=wide, tools={}, lifecycle_calls={}, moru_core=True)
        with patch.object(NativeProbe, "request", return_value=None):
            expected = aggregate([row, row])
            empty = aggregate([])
        self.assertEqual(2 * wide, expected["tok_total"]["sum"])
        self.assertEqual(wide, expected["tok_total"]["mean"])
        result = {"all": expected, "moru_core": expected, "other_projects": empty,
                  "moru_hook_latency_ms_from_transcripts": {}}
        with patch.object(NativeProbe, "request", return_value=result):
            self.assertEqual(result, NativeOverheadReport.analyze([row, row], {}))
        with patch.object(NativeProbe, "request", return_value=expected):
            self.assertEqual(expected, NativeOverheadReport.aggregate([row, row]))
            for bad in (float(2 * wide), True, 2**64, -2**63 - 1):
                expected["tok_total"]["sum"] = bad
                self.assertIsNone(NativeOverheadReport.aggregate([row, row]))

    def test_exact_sample_limits_keep_interpolation_order(self):
        from moru_overhead_report import summarize

        limit = 1 << 53
        for values in ([limit, 1 - limit], [1 - limit, None, limit]):
            result = summarize(values)
            self.assertEqual(1.0, result["median"])
            self.assertEqual(0.5, result["mean"])
        self.assertEqual({"n": 0}, summarize([None]))

    def test_private_timings_reject_nonfinite_or_inexact_statistics(self):
        summary = {"n": 1, "median": -0.0, "mean": -0.0, "p90": -0.0, "sum": 0}
        result = {"records": 1, "per_hook_ms": {"한": summary}, "status": {"한:ok": 1}}
        with patch.object(NativeProbe, "request", return_value=result):
            valid = NativeOverheadReport.timings("local.jsonl")
            self.assertEqual(-1, math.copysign(1, valid["per_hook_ms"]["한"]["median"]))
            for value in (math.inf, -math.inf, math.nan, 2**64, -(2**63)-1):
                summary["sum"] = value
                self.assertIsNone(NativeOverheadReport.timings("local.jsonl"))

    def test_component_sums_and_explicit_total_precedence(self):
        from moru_overhead_report import read_timings

        path = self.base / "components.jsonl"
        rows = [{"a": True, "b": False, "c": 2.5, "d": "8"},
                {"hook_total": False, "c": 10}, {"hook_total": [], "c": 10}]
        path.write_text("".join(json.dumps({"hook": "a", "timings": row}) + "\n"
                                for row in rows), encoding="utf-8")
        with patch.object(NativeProbe, "request", return_value=None):
            stats = read_timings(str(path))["per_hook_ms"]["a"]
        self.assertEqual(3.5, stats["sum"])
        self.assertEqual(2, stats["n"])

    def test_hook_order_includes_invalid_first_samples_but_status_counts_do_not(self):
        from moru_overhead_report import read_timings

        path = self.base / "ordered.jsonl"
        path.write_text("".join(json.dumps({"hook": hook, "status": status,
                                            "timings": {"hook_total": value}}) + "\n"
                                for hook, status, value in [
                                    ("z", "bad", "bad"), ("한", "ok", 1), ("z", "err", 2),
                                    ("한", "ok", 3), ("empty", "skip", [])]), encoding="utf-8")
        with patch.object(NativeProbe, "request", return_value=None):
            report = read_timings(str(path))
        self.assertEqual(["z", "한", "empty"], list(report["per_hook_ms"]))
        self.assertEqual({"n": 0}, report["per_hook_ms"]["empty"])
        self.assertEqual([("한:ok", 2), ("z:err", 1)], list(report["status"].items()))
        self.assertEqual(3, report["records"])

    def test_nan_order_uses_adjacent_comparisons_and_short_insertions(self):
        timings = self.base / "mixed.jsonl"
        groups = {"run": [5, "NaN", 1, 2, 4], "insert": [1, 5, 2, "NaN", 3, 4, 0],
                  "tied": [1, 1, 5, 2, "NaN", 3, 4, 0]}
        timings.write_text("".join(
            json.dumps({"hook": hook, "timings": {"hook_total": value}}) + "\n"
            for hook, values in groups.items() for value in values
        ), encoding="utf-8")
        stats = self._report("--timings", str(timings))["timings_jsonl"]["per_hook_ms"]
        self.assertEqual((1, 3.2), (stats["run"]["median"], stats["run"]["p90"]))
        self.assertEqual(3, stats["tied"]["median"])
        self.assertTrue(math.isnan(stats["tied"]["p90"]))
        self.assertEqual(3, stats["insert"]["median"])
        self.assertTrue(math.isnan(stats["insert"]["p90"]))
        self.assertTrue(all(math.isnan(row[key]) for row in stats.values() for key in ("mean", "sum")))

    def test_single_nan_timing_keeps_all_report_statistics(self) -> None:
        timings = self.base / "nan.jsonl"
        timings.write_text('{"hook":"start","timings":{"hook_total":"NaN"}}\n', encoding="utf-8")
        report = self._report("--timings", str(timings))
        stats = report["timings_jsonl"]["per_hook_ms"]["start"]
        self.assertEqual(1, stats["n"])
        self.assertTrue(all(math.isnan(stats[key]) for key in ("median", "p90", "mean", "sum")))


if __name__ == "__main__":
    unittest.main()
