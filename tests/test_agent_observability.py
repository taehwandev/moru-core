from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from agent_observability import _bind_run_metrics, _trend_groups, discover_governed_projects, efficiency_trend_snapshot, status_snapshot
from agent_run_registry import register_run
from agent_scheduler import enqueue_task
from native_pretool_support import environment, prepare
from support.native_probe_transport import NativeProbe, _process_environment


class EfficiencySnapshotBatchTests(unittest.TestCase):
    def test_period_slices_count_characters_and_convert_decimal_days(self):
        from agent_observability import _period_bucket

        for stamp, expected in (("한2026-1-０٨", "한2026-1-W2"), ("2026-10-00", "2026-10-W0"),
                                ("2026-10-٣١", "2026-10-W4"), ("한2026", "unknown")):
            self.assertEqual(expected, _period_bucket(stamp, single_month=True))
        self.assertEqual("2026-10", _period_bucket("2026-10-²²", single_month=False))
        with self.assertRaises(ValueError):
            _period_bucket("2026-10-²²", single_month=True)

    def test_normalized_database_rows_keep_event_ties_and_skip_empty_stamps(self):
        from agent_observability import _load_codex_threads, _load_spill_events

        threads = [["s", " model ", " HIGH "], ["t", "m", " "]]
        events = [["s", "b", " x ", 1.5, 3, 1], ["s", "", "skip", 0, 0, 0],
                  ["s", "a", "first", 1, 2, 0], ["s", "b", "y", 2, 4, 0]]
        with patch("agent_observability._native_trend_db_rows", side_effect=[threads, events]):
            self.assertEqual({"s": ("model", "high"), "t": ("m", "unknown")},
                             _load_codex_threads(Path(__file__), {"s", "t"}))
            self.assertEqual([("a", "first", 1, 2, 0), ("b", "x", 1.5, 3, 1), ("b", "y", 2, 4, 0)],
                             _load_spill_events(Path(__file__), {"s"})["s"])

    def test_spill_counter_types_and_timestamp_filter_match_sqlite_reference(self):
        from contextlib import closing
        from agent_observability import _load_spill_events

        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "spill.sqlite"
            with closing(sqlite3.connect(db)) as conn:
                conn.executescript("""
                    CREATE TABLE token_usage_events(run_id, created_at, model,
                        accounting_uncached_input_tokens, accounting_cache_creation_input_tokens,
                        accounting_cache_read_input_tokens, output_tokens, total_tokens,
                        accounting_reasoning_output_tokens);
                    INSERT INTO token_usage_events VALUES
                        ('s','2026-11-01','a',1,0,0,0,12.75,'-03'),
                        ('s','  ','ignored',1,0,0,0,'invalid',1e400),
                        ('s','2026-11-01','b',2,0,0,0,'+14',-1.9),
                        ('s','2026-11-01','c',0,0,0,0,'',NULL),
                        ('other','2026-11-01','d',0,0,0,0,'invalid',NULL);
                """)
            with patch.object(NativeProbe, "available", return_value=False):
                expected = _load_spill_events(db, {"s"})
                with self.assertRaises(ValueError):
                    _load_spill_events(db, {"s", "other"})
            stamp = "2026-11-01T00:00:00+00:00"
            rows = [["s", stamp, "a", 1.0, 12, -3], ["s", stamp, "b", 2.0, 14, -1],
                    ["s", stamp, "c", 0.0, 0, 0]]
            self.assertEqual({"s": [tuple(row[1:]) for row in rows]}, expected)
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value={"rows": rows}),
                  patch.object(sqlite3, "connect", side_effect=AssertionError)):
                self.assertEqual(expected, _load_spill_events(db, {"s"}))
            with closing(sqlite3.connect(db)) as conn:
                conn.executescript("UPDATE token_usage_events SET total_tokens=CAST(x'ff' AS TEXT) WHERE run_id='other'")
            with patch.object(NativeProbe, "available", return_value=False):
                self.assertEqual({}, _load_spill_events(db, {"s"}))

    def test_sqlite_optional_stores_preserve_selection_and_missing_tables(self):
        from agent_observability import _load_codex_threads, _load_spill_events

        with tempfile.TemporaryDirectory() as directory, patch.object(NativeProbe, "available", return_value=False):
            db = Path(directory) / "local.sqlite"
            with sqlite3.connect(db) as connection:
                connection.execute("CREATE TABLE threads(id, model, reasoning_effort)")
                connection.executemany("INSERT INTO threads VALUES(?,?,?)", [
                    ("a", " model ", "HIGH"), ("b", "unused", "low"), ("a", "last", "low"),
                ])
            connection.close()
            readers = [sqlite3.connect(f"file:{db}?mode=ro", uri=True) for _ in range(2)]
            with patch.object(sqlite3, "connect", side_effect=readers) as connect:
                self.assertEqual({"a": ("last", "low")}, _load_codex_threads(db, {"a"}))
                self.assertEqual({}, _load_codex_threads(db, set()))
                self.assertEqual({}, _load_spill_events(db, {"a"}))
            self.assertEqual(connect.call_count, 2)
            for reader in readers:
                with self.assertRaises(sqlite3.ProgrammingError):
                    reader.execute("SELECT 1")

    def test_database_projection_rejects_partial_batches(self):
        from agent_observability import _native_trend_db_rows

        for dataset, row in (("codex", ["id", '한\n"', "high"]),
                             ("spill", ["id", "t", '한\n"', 0.1, 3, 2])):
            for rows in ([row], [row, row[:-1]], [row, ["other", *row[1:]]]):
                with (patch.object(NativeProbe, "available", return_value=True),
                      patch.object(NativeProbe, "request", return_value={"rows": rows})):
                    result = _native_trend_db_rows(dataset, Path("unused"), {"id"})
                    self.assertEqual([row] if len(rows) == 1 else None, result)

    def test_projected_run_rows_are_accepted_only_as_a_complete_batch(self):
        from agent_observability import _trend_run_sources

        state = Path("/example/.moru")
        row = ["한글", {}, {"timestamp": 'a\n"b'}, 3, 4]
        for reply in ({"runs": [row]}, None, {"runs": [row, row[:-1]]}):
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value=reply),
                  patch("agent_observability._trend_run_sources_reference", return_value=[]) as fallback):
                accepted = reply == {"runs": [row]}
                self.assertEqual([row] if accepted else [], list(_trend_run_sources(state)))
                self.assertEqual(0 if accepted else 1, fallback.call_count)

    def test_interleaved_period_ties_use_first_seen_model(self):
        from agent_observability import _trend_groups_reference

        rows = [{"period_bucket": "2026-10", "runtime": "codex", "model": model,
                 "reasoning_effort": "high", "same_work_mode": "fresh", "route": "fix",
                 "turns": 1, "weighted_tokens": 1, "reasoning_tokens": 0, "state": "completed",
                 "required_docs_count": 1, "reused_gate_count": 0} for model in ("z", "a", "a", "z")]
        report = _trend_groups_reference(rows)
        self.assertEqual(["a", "z"], [r["model"] for r in report["cohorts"]])
        self.assertEqual(["z", "a"], [r["model"] for r in report["period_trends"]])
        self.assertEqual(4, report["route_cohorts"][0]["run_count"])
        rows[-1].update(required_docs_count=4, state="paused")
        mixed = _trend_groups_reference(rows)["route_cohorts"][0]
        self.assertEqual(3, mixed["completed_runs"])
        self.assertEqual(1.75, mixed["avg_required_docs"])
        del rows[-1]["route"]
        with self.assertRaises(KeyError):
            _trend_groups_reference(rows)

    def test_large_trend_totals_round_once_and_keep_integer_means(self):
        from agent_observability import _summarize_runs

        row = {"turns": 1, "weighted_tokens": 0, "reasoning_tokens": 0, "state": "completed",
               "required_docs_count": 2**63 - 1, "reused_gate_count": 0}
        numerator = 2**53 + 1
        result = _summarize_runs([row, row, {**row, "reasoning_tokens": numerator}])
        self.assertEqual(3002399751580331.0, result["reasoning_tokens_per_turn"])
        self.assertNotEqual(float(numerator) / 3, result["reasoning_tokens_per_turn"])
        self.assertEqual(2**63 - 1, result["avg_required_docs"])
        self.assertIs(type(result["avg_required_docs"]), int)

    def test_missing_events_keep_thread_model_without_inventing_usage(self):
        from agent_observability import _bind_run_metrics_reference

        row = {"started_at": "2026-10-01", "runtime": "codex", "session_id": "s",
               "spill_run_id": "k", "stamped_model": "", "stamped_effort": ""}
        with patch.object(NativeProbe, "available", return_value=False):
            result = _bind_run_metrics_reference([row], {}, {"s": ("thread", "high")}, month="")
        self.assertEqual("thread", result[0]["model"])
        self.assertEqual("high", result[0]["reasoning_effort"])
        self.assertEqual(0, result[0]["turns"])
        self.assertEqual(0, result[0]["weighted_tokens"])

    def test_adjacent_windows_skip_gaps_and_keep_duplicate_boundary_events(self):
        from agent_observability import _trend_window_reference

        events = [(stamp, "m", 1.0, 1, 0) for stamp in ("09", "10", "12", "14", "15", "20", "20", "22")]
        windows = [("10", "12"), ("15", "20"), ("20", "20"), ("20", "22")]
        self.assertEqual([1, 1, 0, 2], [
            _trend_window_reference(events, start, end)["turns"] for start, end in windows
        ])

    def test_session_windows_exclude_equal_starts_and_settlement(self):
        from agent_observability import _trend_window_reference

        events = [("10", "m", 2.5, 3, 1), ("12", "later", 1.0, 4, 0)]
        self.assertEqual(0, _trend_window_reference(events, "10", "10")["turns"])
        self.assertEqual({
            "event_model": "m", "turns": 1, "weighted_tokens": 2.5,
            "raw_tokens": 3, "reasoning_tokens": 1,
        }, _trend_window_reference(events, "10", "12"))

    def test_monthly_session_projection_preserves_next_month_events_and_window_end(self):
        from agent_observability import _bind_run_metrics_reference

        runs = [
            {"runtime": "claude", "session_id": key, "spill_run_id": key, "started_at": stamp,
             "stamped_model": "", "stamped_effort": ""}
            for key, stamp in (("old", "2026-09-01"), ("cross", "2026-09-30"),
                               ("cross", "2026-10-31"), ("cross", "2026-11-02"))
        ]
        events = {
            "old": [("2026-10-15", "other", 3.0, 30, 3)],
            "cross": [
                ("2026-10-01", "previous", 3.0, 30, 3),
                ("2026-11-01", "first", 1.0, 10, 1),
                ("2026-11-01", "last", 2.0, 20, 2),
                ("2026-11-02", "next", 9.0, 90, 9),
            ],
        }
        with patch.object(NativeProbe, "available", return_value=False):
            full = _bind_run_metrics_reference(runs, events, {}, month="2026-10")
            projected = _bind_run_metrics_reference(runs, {"cross": events["cross"]}, {}, month="2026-10")
            self.assertEqual(full, projected)
            self.assertEqual([], _bind_run_metrics_reference(runs, events, {}, month="2026-08"))
        self.assertEqual([("cross", "last", 2, 30)], [
            (row["session_id"], row["model"], row["turns"], row["raw_tokens"]) for row in projected
        ])

    def test_route_candidates_ignore_non_strings_in_priority_order(self):
        from agent_observability import _extract_route_name

        reg = {"command": ["ignored"]}
        preflight = {"route_command": {"command": ["ignored", "ignored", "route", "test", "ignored"]}}
        route = {"command": {"ignored": True}, "workflow_command": "review"}
        self.assertEqual("review", _extract_route_name(reg, preflight, route))
        route["workflow_command"] = 1.5
        self.assertEqual("test", _extract_route_name(reg, preflight, route))
        self.assertEqual("unknown", _extract_route_name(reg, {}, route))

    def test_generation_selects_source_before_truncation(self):
        from agent_observability import _collect_runs_reference

        session = {"resume_generation": 3}
        preflight = {"timestamp": "2024-01-01", "runtime_session": session}
        for value, generation in ((0.5, 0), (-0.0, 3), (1.75, 1), (-2.75, -2), ([], 3), ({}, 3)):
            rows = [["a", {"resume_generation": value, "started_at": [], "state": -0.0}, preflight, 0, 0]]
            with patch("agent_observability._trend_run_sources", return_value=rows):
                result, = _collect_runs_reference([ROOT])
            self.assertEqual(generation, result["resume_generation"])
            self.assertEqual("2024-01-01T00:00:00+00:00", result["started_at"])
            self.assertEqual("unknown", result["state"])
            self.assertEqual("continuation" if generation > 0 else "fresh", result["same_work_mode"])

    def test_resume_generation_reference_handles_separators_and_invalid_values(self):
        from agent_observability import _safe_int

        for raw, expected in (
            (" +0_03\t", 3), ("-1_000", -1000), ("1__2", 0), ("+_2", 0),
            ("1_", 0), ("1.5", 0), ("\x1c2", 0), ("unknown", 0),
            ("１２", 12), ("9223372036854775808", 2**63),
            ("\u2003+١_２\xa0", 12), ("²", 0), ("１__٢", 0),
            (-3.9, -3), (-0.0, 0), (1.75, 1), ("９223372036854775808", 2**63),
        ):
            self.assertEqual(expected, _safe_int(raw))

    def test_short_timestamp_reference_preserves_month_rollover(self):
        from agent_observability import _utc_iso

        for raw, expected in (
            ("2024-02-29", "2024-02-29T00:00:00+00:00"),
            ("2024-01-01T00+00:00:01", "2023-12-31T23:59:59+00:00"),
            ("2024-02-29 23-01:15", "2024-03-01T00:15:00+00:00"),
            ("2024-01-01T09Z", "2024-01-01T09:00:00+00:00"),
            ("2024-01-01T25", "2024-01-01T25"),
            ("2024-03-01T00:15+01:00", "2024-02-29T23:15:00+00:00"),
            (" 2024-12-31 23:59Z ", "2024-12-31T23:59:00+00:00"),
            ("2025-02-29", "2025-02-29"),
            (" 2025-02-29 ", "2025-02-29"),
            ("2024-01-01 12:60", "2024-01-01 12:60"),
            ("2024-01-01T12:00:60", "2024-01-01T12:00:60"),
            ("2024-03-01T00:00:00.000001+00:00:01.000002", "2024-02-29T23:59:58.999999+00:00"),
        ):
            self.assertEqual(expected, _utc_iso(raw))

    def test_timestamp_profile_acceptance_and_overflow(self):
        from datetime import datetime, timezone
        from agent_observability import _utc_iso

        for raw in ("2024-03-01T24:00", "2024-03-01T00:00:00.123456789+01:30",
                    "20240301T000000+0100", "2024-03-01T00.123"):
            try:
                stamp = datetime.fromisoformat(raw)
            except ValueError:
                expected = raw
            else:
                expected = (stamp.astimezone(timezone.utc) if stamp.tzinfo
                            else stamp.replace(tzinfo=timezone.utc)).isoformat()
            self.assertEqual(expected, _utc_iso(raw))
        with self.assertRaises(OverflowError):
            _utc_iso("0001-01-01T00:00:00+01:00")

    def test_spill_short_fraction_matches_interpreter_grammar(self):
        from datetime import datetime
        from agent_observability import _utc_iso

        raw = "2026-10-05T10:01:00.1Z"
        try:
            datetime.fromisoformat("20000229T123456.1")  # Same profile check as build.rs.
        except ValueError:
            self.assertEqual(raw, _utc_iso(raw))
        else:
            self.assertEqual("2026-10-05T10:01:00.100000+00:00", _utc_iso(raw))
        invalid = "2024-13-41T12:00:00.123"
        self.assertEqual(invalid, _utc_iso(invalid))

    def test_unmatched_rows_contribute_only_to_coverage(self):
        from agent_observability import _trend_report_reference

        unmatched = {"session_id": "a", "runtime": "codex", "turns": 0, "same_work_mode": "fresh"}
        matched = {
            **unmatched, "session_id": "b", "turns": 1, "same_work_mode": "continuation",
            "route": "task", "state": "completed", "model": "m", "reasoning_effort": "high",
            "period_bucket": "2026-10", "weighted_tokens": 4, "reasoning_tokens": 1,
            "required_docs_count": 2, "reused_gate_count": 0,
        }
        with patch.object(NativeProbe, "available", return_value=False):
            report = _trend_report_reference([unmatched, matched], "", 1)
            single = _trend_report_reference([matched], "", 1)
        self.assertEqual(0.5, report["binding_coverage_ratio"])
        self.assertEqual((0, 1), (report["fresh_runs"], report["continuation_runs"]))
        for key in ("cohorts", "route_cohorts", "period_trends"):
            self.assertEqual(single[key], report[key])

    def test_one_request_for_normal_and_multi_project_reports(self) -> None:
        from agent_observability import _trend_report_reference

        base = ROOT.resolve()
        matched = {
            "runtime": "codex", "session_id": "private", "route": "task", "state": "completed",
            "work_id": "private-work", "run_id": "private-run", "spill_run_id": "private-spill",
            "turns": 2, "weighted_tokens": 42, "reasoning_tokens": 3, "required_docs_count": 4,
            "reused_gate_count": 1, "model": "sample", "same_work_mode": "fresh",
            "period_bucket": "2026-10-W1", "reasoning_effort": "high",
        }
        for projects in ([base], [base / "z", base, base / "z"]):
            with patch.object(NativeProbe, "available", return_value=False):
                expected = _trend_report_reference([matched], "2026-10", len(projects))
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value=expected,
            ) as probe, patch("agent_observability._collect_runs", side_effect=AssertionError("second scan")):
                result = efficiency_trend_snapshot(
                    iter(projects), month=" 2026-10 ", spill_db=base / "spill", codex_db=base / "codex",
                )
            self.assertTrue(result.pop("captured_at"))
            self.assertEqual(expected, result)
            self.assertNotIn("private", json.dumps(result))
            probe.assert_called_once_with("--completion-probe", "status-trend-snapshot", {
                "projects": list(map(str, projects)), "month": "2026-10",
                "spill_db": str(base / "spill"), "codex_db": str(base / "codex"),
            })

    def test_decline_or_malformed_report_uses_existing_project_reader(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}), patch.object(
                NativeProbe, "request", side_effect=AssertionError("forced Python"),
            ):
                expected = efficiency_trend_snapshot([project])
            expected.pop("captured_at")
            for reply in (None, {**expected, "schema_version": True}, {**expected, "project_count": 0},
                          {**expected, "cohorts": [{"session_id": "private"}]}):
                with patch.object(NativeProbe, "available", return_value=True), patch.object(
                    NativeProbe, "request", side_effect=[reply, {"runs": []}, expected],
                ) as probe:
                    result = efficiency_trend_snapshot([project])
                result.pop("captured_at")
                self.assertEqual(expected, result)
                self.assertEqual(["status-trend-snapshot", "status-trend-metadata", "status-trend-report"],
                                 [call.args[1] for call in probe.call_args_list])

    @staticmethod
    def _metadata_row(run):
        return {"run_id": run, "work_id": run, "runtime": "codex", "session_id": "private-session",
                "spill_run_id": "private-spill", "stamped_model": "", "stamped_effort": "", "route": "task",
                "state": "completed", "same_work_mode": "fresh", "started_at": "2026-01-02", "settled_at": "",
                "resume_generation": 0, "required_docs_count": 1, "reused_gate_count": 0}

    def test_metadata_groups_keep_alias_order_and_one_probe_for_eight_projects(self):
        from agent_observability import _collect_runs

        projects = [ROOT / name for name in ("한글", "a", "b", "a", "c", "d", "e", "f")]
        states = [str(p / ".moru") for p in projects]
        groups = [{"index": i, "state_dir": path, "runs": [self._metadata_row(str(i))]}
                  for i, path in enumerate(states)]
        with (patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", return_value={"groups": groups}) as probe,
              patch("agent_observability._collect_runs_reference", side_effect=AssertionError("second read"))):
            rows = _collect_runs(projects)
        self.assertEqual([str(i) for i in range(8)], [row["run_id"] for row in rows])
        probe.assert_called_once_with("--completion-probe", "status-trend-metadata", {"state_dirs": states})
        self.assertNotIn("private", json.dumps(probe.call_args.args[2]))

    def test_declined_snapshot_reads_ten_projects_in_two_bounded_groups(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            projects = [root / str(i) for i in range(10)]
            states = [str(project / ".moru") for project in projects]
            replies = [{"groups": [{"index": i, "state_dir": state, "runs": []}
                                   for i, state in enumerate(batch)]} for batch in (states[:8], states[8:])]
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=[None, *replies, None]) as probe,
                  patch("agent_observability._collect_runs_reference", side_effect=AssertionError("second read"))):
                report = efficiency_trend_snapshot(projects, spill_db=root / "spill", codex_db=root / "codex")
        self.assertEqual(["status-trend-snapshot", "status-trend-metadata", "status-trend-metadata",
                          "status-trend-report"], [call.args[1] for call in probe.call_args_list])
        self.assertEqual([{"state_dirs": states[:8]}, {"state_dirs": states[8:]}],
                         [call.args[2] for call in probe.call_args_list[1:3]])
        self.assertEqual((10, 0), (report["project_count"], report["total_runs"]))
        self.assertNotIn(str(root), json.dumps(report))

    def test_metadata_groups_decline_individual_slots_without_replaying_successes(self):
        from agent_observability import _collect_runs

        a, b = self._metadata_row("a"), self._metadata_row("b")
        samples = ([a], [], None, [dict(a, prompt="private")], [dict(a, reused_gate_count=True)],
                   [b, a], [a, a], [b])
        projects = [ROOT / str(i) for i in range(len(samples))]
        groups = [{"index": i, "state_dir": str(project / ".moru"), "runs": samples[i]}
                  for i, project in enumerate(projects)]
        with (patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", return_value={"groups": groups}) as probe,
              patch("agent_observability._collect_runs_reference",
                    side_effect=lambda paths: [self._metadata_row(paths[0].name)]) as local):
            rows = _collect_runs(projects)
        self.assertEqual(["a", "2", "3", "4", "5", "6", "b"], [row["run_id"] for row in rows])
        self.assertEqual(projects[2:7], [call.args[0][0] for call in local.call_args_list])
        probe.assert_called_once()

    def test_metadata_groups_only_reread_the_oversized_middle_project(self):
        from agent_observability import _collect_runs

        projects = [ROOT / name for name in ("a", "b", "big", "empty", "z")]
        states = [str(project / ".moru") for project in projects]
        runs = [[self._metadata_row("a")], [self._metadata_row("b")], None, [], [self._metadata_row("z")]]
        groups = [{"index": i, "state_dir": state, "runs": runs[i]} for i, state in enumerate(states)]
        with (patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", return_value={"groups": groups}) as probe,
              patch("agent_observability._collect_runs_reference", return_value=[self._metadata_row("big")]) as local):
            rows = _collect_runs(projects)
        self.assertEqual(["a", "b", "big", "z"], [row["run_id"] for row in rows])
        probe.assert_called_once_with("--completion-probe", "status-trend-metadata", {"state_dirs": states})
        local.assert_called_once_with([projects[2]])

    def test_metadata_groups_reject_unbound_or_legacy_batches_only_once(self):
        from agent_observability import _collect_runs

        projects = [ROOT / str(i % 2) for i in range(17)]
        states = [str(project / ".moru") for project in projects]
        groups = [{"index": i, "state_dir": state, "runs": []} for i, state in enumerate(states[:8])]
        for bad in (None, {"runs": []}, {"groups": groups[:-1]}, {"groups": list(reversed(groups))},
                    {"groups": [dict(groups[0], state_dir="other"), *groups[1:]]},
                    {"groups": [dict(groups[0], index=False), *groups[1:]]},
                    {"groups": [groups[2], groups[1], groups[0], *groups[3:]]}):
            singles = [{"runs": [self._metadata_row(str(i))]} for i in range(len(states))]
            with (self.subTest(reply=bad), patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=[bad, *singles]) as probe):
                rows = _collect_runs(projects)
            self.assertEqual([str(i) for i in range(len(states))], [row["run_id"] for row in rows])
            self.assertEqual([{"state_dirs": states[:8]}] + [{"state_dir": path} for path in states],
                             [call.args[2] for call in probe.call_args_list])

    def test_snapshot_environment_is_isolated(self) -> None:
        with patch.dict(os.environ, {"HOME": str(ROOT), "UNRELATED": "excluded"}, clear=True):
            for operation in ("status-trend-snapshot", "status-trend-metadata"):
                env = _process_environment("--completion-probe", operation)
                self.assertEqual({"HOME", "MORU_HOME"}, set(env))
                with patch.dict(os.environ, {"PYTHONPATH": str(ROOT)}):
                    self.assertIsNone(_process_environment("--completion-probe", operation))

    def test_relative_database_override_keeps_original_path_resolution(self) -> None:
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", side_effect=[{"runs": []}, None],
        ) as probe, patch("agent_observability._load_spill_events", return_value={}) as read_spill:
            report = efficiency_trend_snapshot([ROOT], spill_db=Path("relative.sqlite"))
        self.assertEqual(0, report["total_runs"])
        read_spill.assert_called_once_with(Path("relative.sqlite"), set())
        self.assertEqual(["status-trend-metadata", "status-trend-report"],
                         [call.args[1] for call in probe.call_args_list])


class AgentObservabilityTests(unittest.TestCase):
    def test_snapshot_exposes_only_aggregated_runtime_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            run = register_run(project, project / "preflight.json", {"command": "task"}, {})
            enqueue_task(project, run["run_id"])
            snapshot = status_snapshot(project)
            self.assertEqual(2, snapshot["api_version"])
            self.assertTrue(snapshot["snapshot_id"])
            self.assertTrue(snapshot["captured_at"])
            self.assertEqual("project-state-lock", snapshot["consistency"])
            self.assertEqual(1, snapshot["api_contract"]["contract_version"])
            self.assertEqual(1, snapshot["active_runs"])
            self.assertEqual({"queued": 1}, snapshot["task_counts"])
            self.assertTrue(snapshot["events"]["run.started"])
            self.assertNotIn("request", str(snapshot))

    def test_efficiency_trend_snapshot_aggregates_cohorts_and_weekly_periods_content_free(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            ws = Path(directory).resolve()
            project = ws / "sample-repo"
            runs_dir = project / ".moru" / "runs"
            runs_dir.mkdir(parents=True)

            codex_session_id = "019a0500-0000-7000-8000-000000000001"
            codex_spill_id = "run_" + hashlib.sha256(codex_session_id.encode("utf-8")).hexdigest()[:24]
            claude_session_id = "claude-sess-oct-01"
            agy_session_id = "4e644c99-bbab-4318-a995-df2558c6a0c1"
            agy_spill_id = "run_" + hashlib.sha256(agy_session_id.encode("utf-8")).hexdigest()[:24]

            (project / ".moru" / "run-registry.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "runs": [
                            {"run_id": "run_fresh_codex", "started_at": "2026-09-01", "state": "failed"},
                            {"run_id": "empty-preflight", "started_at": "2026-10-05"},
                            {"run_id": "missing-preflight", "started_at": "2026-10-05"},
                            {
                                "run_id": "run_fresh_codex",
                                "command": "task",
                                "state": "completed",
                                "started_at": "2026-10-05T10:00:00+00:00",
                                "resume_generation": 0,
                            },
                            {
                                "run_id": "run_cont_codex",
                                "command": "small-change",
                                "state": "completed",
                                "started_at": "2026-10-16T10:00:00+00:00",
                                "resume_generation": 1,
                            },
                            {
                                "run_id": "run_fresh_claude",
                                "command": "analysis",
                                "state": "completed",
                                "started_at": "2026-10-20T12:00:00+00:00",
                                "resume_generation": 0,
                            },
                            {
                                "run_id": "run_fresh_agy",
                                "command": "small-change",
                                "state": "completed",
                                "started_at": "2026-10-23T05:00:00+00:00",
                                "resume_generation": 0,
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )

            for run_id, runtime, sess_id, ts, prev_action, docs, reused in [
                ("run_fresh_codex", "codex", codex_session_id, "2026-10-05T10:00:00+00:00", "", ["a.md", "b.md", "c.md"], False),
                ("run_cont_codex", "codex", codex_session_id, "2026-10-16T10:00:00+00:00", "run_fresh_codex", ["a.md"], True),
                ("run_fresh_claude", "claude", claude_session_id, "2026-10-20T12:00:00+00:00", "", ["x.md", "y.md"], False),
                ("run_fresh_agy", "agy", agy_session_id, "2026-10-23T05:00:00+00:00", "", ["s1.md", "s2.md"], False),
            ]:
                rdir = runs_dir / run_id
                rdir.mkdir(parents=True)
                (rdir / "preflight.json").write_text(
                    json.dumps(
                        {
                            "timestamp": ts,
                            "request_fingerprint": "secret_prompt_fingerprint_should_never_leak",
                            "runtime_session": {"runtime": runtime, "session_id": sess_id},
                            "work": {"id": "work_1", "previous_action": prev_action},
                            "route": {} if run_id == "run_fresh_claude" else {"command": "small-change" if prev_action else "task", "required_docs": docs},
                            "route_command": {
                                "command": ["python3", "workflow.py", "route", "analysis", "--request", "secret_prompt_fingerprint_should_never_leak"]
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                gate_entry = (
                    {"gate": "tests", "status": "SUCCESS", "source": "reuse", "reuse_provenance": {"run_id": prev_action, "reason": "same inputs"}}
                    if reused
                    else {"gate": "tests", "status": "SUCCESS", "source": "hook"}
                )
                (rdir / "gate-evidence.json").write_text(
                    json.dumps({"entries": [gate_entry]}),
                    encoding="utf-8",
                )

            codex_db = ws / "state_5.sqlite"
            with sqlite3.connect(codex_db) as conn:
                conn.execute("CREATE TABLE threads (id TEXT, model TEXT, reasoning_effort TEXT)")
                conn.execute("INSERT INTO threads VALUES (?, ?, ?)", (codex_session_id, "old-model", "low"))
                conn.execute("INSERT INTO threads VALUES (?, ?, ?)", (codex_session_id, "gpt-6.1-sol", "xhigh"))
                conn.execute("INSERT INTO threads VALUES (?, ?, ?)", ("unused-thread", "unused-model", None))

            spill_db = ws / "events.sqlite3"
            with sqlite3.connect(spill_db) as conn:
                conn.execute(
                    "CREATE TABLE token_usage_events ("
                    "run_id TEXT, created_at TEXT, model TEXT, "
                    "accounting_uncached_input_tokens INTEGER, accounting_cache_creation_input_tokens INTEGER, "
                    "accounting_cache_read_input_tokens INTEGER, output_tokens INTEGER, "
                    "total_tokens INTEGER, accounting_reasoning_output_tokens INTEGER)"
                )
                conn.executemany(
                    "INSERT INTO token_usage_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        (codex_spill_id, "2026-10-05T09:50:00Z", "gpt-6.1-sol", 999999, 0, 0, 99999, 1099998, 9999),
                        (codex_spill_id, "2026-10-04 23:01:00.125-11:00", "gpt-6.1-sol", 100000, 0, 500000, 10000, 610000, 4000),
                        (codex_spill_id, "2026-10-05T10:02:00+00:00", "gpt-6.1-sol", 100000, 0, 500000, 10000, 610000, 4000),
                        (codex_spill_id, "2026-10-16T10:01:00+00:00", "gpt-6.1-sol", 50000, 0, 200000, 5000, 255000, 1500),
                        (claude_session_id, "2026-10-20T12:01:00+00:00", "claude-opus-5-5", 2000, 10000, 100000, 3000, 115000, 0),
                        (agy_spill_id, "2026-10-23T05:01:00-00:00", "gemini-4-argon", 5000, 0, 95000, 1000, 101000, 0),
                        ("unused-spill", "2026-10-23T05:01:00+00:00", "unused-model", 97, 0, 0, 0, 97, 0),
                    ],
                )

            discovered = discover_governed_projects(ws)
            self.assertEqual([project.resolve()], discovered)
            (runs_dir / "missing-preflight").mkdir()
            (runs_dir / "empty-preflight").mkdir()
            (runs_dir / "empty-preflight" / "preflight.json").write_text("{}")

            native_home = ws / "native-probe"
            native_home.mkdir()
            launcher, _ = prepare(native_home)
            env = environment(native_home)
            discovery_root = ws / "discovery-only"
            alias_target = discovery_root / "z-project"
            registry_only = discovery_root / "a-project"
            (alias_target / ".moru" / "runs").mkdir(parents=True)
            (registry_only / ".moru").mkdir(parents=True)
            (registry_only / ".moru" / "run-registry.json").write_text("{}")
            (discovery_root / "00-link").symlink_to(alias_target, target_is_directory=True)
            with patch.dict(os.environ, env, clear=True), patch(
                "agent_observability._discover_governed_projects_reference", side_effect=AssertionError("native discovery declined"),
            ):
                self.assertEqual([alias_target, registry_only, alias_target], discover_governed_projects(discovery_root))
                self.assertEqual(discovered, discover_governed_projects(ws))
            with patch.dict(os.environ, {**env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
                report = efficiency_trend_snapshot(discovered, spill_db=spill_db, codex_db=codex_db, month="2026-10")
            with patch.dict(os.environ, env, clear=True), patch(
                "agent_observability._collect_runs", side_effect=AssertionError("native snapshot batch declined"),
            ), patch(
                "agent_observability._trend_groups_reference", side_effect=AssertionError("native declined"),
            ), patch(
                "agent_observability._trend_window_reference", side_effect=AssertionError("native window declined"),
            ), patch("sqlite3.connect", side_effect=AssertionError("native database read declined")), patch(
                "agent_observability._trend_report_reference", side_effect=AssertionError("native report declined"),
            ), patch(
                "agent_observability._trend_run_sources_reference", side_effect=AssertionError("native run files declined"),
            ), patch(
                "agent_observability._collect_runs_reference", side_effect=AssertionError("native run metadata declined"),
            ), patch(
                "agent_observability._bind_run_metrics_reference", side_effect=AssertionError("native run binding declined"),
            ):
                native = efficiency_trend_snapshot(discovered, spill_db=spill_db, codex_db=codex_db, month="2026-10")
            self.assertEqual({**report, "captured_at": native["captured_at"]}, native)
            self.assertEqual("2026-10", report["month_filter"])
            self.assertEqual(4, report["total_runs"])
            self.assertEqual(4, report["spill_matched_runs"])
            self.assertEqual(1.0, report["binding_coverage_ratio"])
            self.assertEqual(3, report["fresh_runs"])
            self.assertEqual(1, report["continuation_runs"])

            by_mode = {(c["runtime"], c["model"], c["reasoning_effort"], c["same_work_mode"]): c for c in report["cohorts"]}
            fresh_codex = by_mode[("codex", "gpt-6.1-sol", "xhigh", "fresh")]
            cont_codex = by_mode[("codex", "gpt-6.1-sol", "xhigh", "continuation")]
            fresh_agy = by_mode[("antigravity", "gemini-4-argon", "unknown", "fresh")]
            self.assertEqual(2.0, fresh_codex["turns_p50"])
            self.assertEqual(1.0, cont_codex["turns_p50"])
            self.assertEqual(1.0, cont_codex["avg_reused_gates"])
            self.assertEqual(3.0, fresh_codex["avg_required_docs"])
            self.assertEqual(1.0, fresh_agy["turns_p50"])
            self.assertEqual(2.0, fresh_agy["avg_required_docs"])

            periods = {p["period"] for p in report["period_trends"]}
            self.assertEqual({"2026-10-W1", "2026-10-W3", "2026-10-W4"}, periods)
            self.assertNotIn("secret_prompt_fingerprint_should_never_leak", json.dumps(report))

            from native_runtime_status_support import invoke
            args = ["--efficiency-trends", "--all-projects", "--workspace-root", str(ws),
                    "--month", "2026-10", "--spill-db", str(spill_db), "--codex-db", str(codex_db)]
            reference = invoke(launcher, native_home, project, args, backend="python")
            actual = invoke(launcher, native_home, project, args, PATH="")
            for process in (reference, actual):
                self.assertEqual((0, b""), (process.returncode, process.stderr))
            reference_report, actual_report = (json.loads(proc.stdout) for proc in (reference, actual))
            self.assertEqual(4, actual_report["spill_matched_runs"])
            self.assertRegex(actual_report["captured_at"], r"^\d{4}-\d\d-\d\dT")
            self.assertEqual(actual.stdout, reference.stdout.replace(
                json.dumps(reference_report["captured_at"]).encode(),
                json.dumps(actual_report["captured_at"]).encode(), 1,
            ))

            with patch.dict(os.environ, env, clear=True):
                native_sources = NativeProbe.request("--completion-probe", "status-trend-run-files", {
                    "state_dir": str(project / ".moru"),
                })
            self.assertEqual(4, len(native_sources["runs"]))
            self.assertNotIn("secret_prompt_fingerprint_should_never_leak", json.dumps(native_sources))
            self._check_spill_fraction_rows(env, spill_db, codex_spill_id)

    def _check_spill_fraction_rows(self, env, spill_db, run_id):
        from agent_observability import _utc_iso

        def probe(raw):
            with sqlite3.connect(spill_db) as conn:
                conn.execute("UPDATE token_usage_events SET created_at = ? WHERE run_id = ?", (raw, run_id))
            with patch.dict(os.environ, env, clear=True):
                return NativeProbe.request("--completion-probe", "status-trend-db-utc", {
                    "dataset": "spill", "path": str(spill_db), "ids": [run_id],
                })

        raw = "2026-10-05T10:01:00.1Z"
        stamp = _utc_iso(raw)
        if stamp == raw:
            self.assertIsNone(probe(raw))
        else:
            self.assertEqual({"rows": [
                [run_id, stamp, "gpt-6.1-sol", 1099998.0, 1099998, 9999],
                [run_id, stamp, "gpt-6.1-sol", 160000.0, 610000, 4000],
                [run_id, stamp, "gpt-6.1-sol", 160000.0, 610000, 4000],
                [run_id, stamp, "gpt-6.1-sol", 75000.0, 255000, 1500],
            ]}, probe(raw))
        self.assertIsNone(probe("2024-13-41T12:00:00.123"))

    def test_native_trend_ties_keep_report_order_and_even_percentile_rank(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            prepare(base)
            rows = [
                {"runtime": "codex", "model": model, "reasoning_effort": "high",
                 "same_work_mode": "fresh", "route": "task", "period_bucket": "2026-10",
                 "state": "completed", "turns": count, "weighted_tokens": count * 1234.5,
                 "reasoning_tokens": 2 * count, "required_docs_count": count,
                 "reused_gate_count": 0, "session_id": "must-not-be-sent"}
                for model in ("z-model", "a-model")
                for count in range(1, 7)
            ]
            env = environment(base)
            with patch.dict(os.environ, {**env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
                reference = _trend_groups(rows)
            with patch.dict(os.environ, env, clear=True), patch(
                "agent_observability._trend_groups_reference", side_effect=AssertionError("native declined"),
            ):
                native = _trend_groups(rows)
            self.assertEqual(reference, native)
            self.assertEqual(["a-model", "z-model"], [row["model"] for row in native["cohorts"]])
            self.assertEqual(["z-model", "a-model"], [row["model"] for row in native["period_trends"]])
            self.assertEqual(5.0, native["period_trends"][0]["turns_p90"])
            self.assertEqual(3.5, native["period_trends"][0]["turns_p50"])
            self.assertNotIn("must-not-be-sent", json.dumps(native))

    def test_native_windows_preserve_equal_starts_and_next_month_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            prepare(base)
            first = "2026-10-01T00:00:00+00:00"
            second = "2026-10-31T23:59:59+00:00"
            outside = "2026-11-01T00:00:00+00:00"
            session = "session-id-not-in-wire"
            spill_id = "spill-id-not-in-wire"
            runs = [
                {"runtime": "codex", "session_id": session, "spill_run_id": spill_id, "run_id": name,
                 "started_at": stamp, "stamped_model": "", "stamped_effort": ""}
                for name, stamp in (("later", second), ("empty-tie", first), ("tie-winner", first),
                                    ("next-month", outside))
            ]
            events = {spill_id: [
                ("2026-09-30T23:59:59+00:00", "too-early", 100.0, 100, 100),
                (first, "initial", 0.1, 10, 1),
                (first, "latest-label", 0.2, 20, 2),
                (first, "", 0.3, 30, 3),
                (second, "last", 1.0, 50, 4),
                (outside, "outside", 100.0, 100, 100),
            ]}
            env = environment(base)
            with patch.dict(os.environ, {**env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
                reference = _bind_run_metrics(runs, events, {}, month="2026-10")
            from support.native_probe_transport import NativeProbe
            with patch.dict(os.environ, env, clear=True), patch(
                "agent_observability._trend_window_reference", side_effect=AssertionError("native declined"),
            ), patch.object(NativeProbe, "request", wraps=NativeProbe.request) as transport:
                native = _bind_run_metrics(runs, events, {}, month="2026-10")
            self.assertEqual(reference, native)
            self.assertEqual(["empty-tie", "tie-winner", "later"], [row["run_id"] for row in native])
            self.assertEqual([0, 3, 1], [row["turns"] for row in native])
            self.assertEqual(["unknown", "latest-label", "last"], [row["model"] for row in native])
            self.assertEqual([0, 60, 50], [row["raw_tokens"] for row in native])
            payload = json.dumps(transport.call_args.args[2])
            self.assertNotIn(session, payload)
            self.assertNotIn(spill_id, payload)

    def test_run_window_ends_when_the_run_settles(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            prepare(base)
            spill_id = "spill-settle"
            stamp = "2026-10-{}T10:00:00+00:00".format
            runs = [
                {"runtime": "claude", "session_id": "s", "spill_run_id": spill_id, "run_id": name,
                 "started_at": start, "settled_at": settled, "stamped_model": "m", "stamped_effort": ""}
                for name, start, settled in (
                    ("first", stamp("01"), stamp("02")),   # finished before the next run starts
                    ("open", stamp("05"), stamp("10")),    # settle cannot extend past the next start
                    ("late", stamp("08"), stamp("09")),    # last run in the session, finished
                )
            ]
            events = {spill_id: [(stamp(day), "m", 1.0, 1, 0)
                                 for day in ("01", "02", "03", "05", "06", "08", "09", "10", "20")]}
            env = environment(base)
            with patch.dict(os.environ, {**env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
                reference = _bind_run_metrics(runs, events, {}, month="2026-10")
            # Usage at or after settlement is unattributed until the next run.
            self.assertEqual({"first": 1, "open": 2, "late": 1},
                             {row["run_id"]: row["turns"] for row in reference})
            from support.native_probe_transport import NativeProbe
            with patch.dict(os.environ, env, clear=True), patch(
                "agent_observability._trend_window_reference", side_effect=AssertionError("native declined"),
            ), patch.object(NativeProbe, "request", wraps=NativeProbe.request) as transport:
                native = _bind_run_metrics(runs, events, {}, month="2026-10")
            self.assertEqual(reference, native)
            projected = transport.call_args.args[2]["runs"]
            allowed = {"runtime", "session_id", "spill_run_id", "started_at", "settled_at",
                       "stamped_model", "stamped_effort", "index"}
            self.assertTrue(all(set(row) <= allowed for row in projected))
            self.assertEqual(
                [(stamp("01"), stamp("02")), (stamp("05"), stamp("10")), (stamp("08"), stamp("09"))],
                [(row["started_at"], row["settled_at"]) for row in projected],
            )


if __name__ == "__main__":
    unittest.main()
