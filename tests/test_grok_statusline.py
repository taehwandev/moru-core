"""Grok status line: payload segments, usage.json fallback and the plan-usage cache."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import grok_statusline  # noqa: E402
from support import grok_plan_usage  # noqa: E402


class GrokStatuslineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = patch.dict(os.environ, {"HOME": str(self.home)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def payload(self, **extra) -> str:
        base = {"session_id": "s", "model": {"id": "grok-4.7", "display_name": "Grok 4.7"},
                "workspace": {"current_dir": "/w/demo"},
                "context_window": {"used_percentage": 16, "session_input_tokens": 452844,
                                   "session_output_tokens": 7925},
                "cost": {"total_cost_usd": 0.364566}, "trigger": "state"}
        base.update(extra)
        return json.dumps(base)

    def test_local_utf8_state_output_preserves_newline(self):
        payload = {"trigger": "state", "model": {"display_name": "한글"}}
        for encoding in ("UTF8", "utf_8:strict", "utf-8", "utf8:ignore", "utf8:replace",
                         "utf8:surrogateescape", "utf8:backslashreplace"):
            env = {**os.environ, "NO_COLOR": "1", "MORU_LAUNCHER_BACKEND": "python",
                   "PYTHONIOENCODING": encoding}
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts/grok_statusline.py")],
                input=json.dumps(payload, ensure_ascii=False).encode(), env=env,
                capture_output=True, check=True,
            )
            self.assertEqual("한글\n".encode(), result.stdout)

    def test_renders_model_location_context_cost_and_tokens(self):
        with patch.object(grok_plan_usage, "fetch_plan_usage", side_effect=AssertionError("state run must not fetch")):
            line = grok_statusline.render(self.payload())
        self.assertEqual("Grok 4.7 · /w/demo · ctx 16% · $0.36 461k tok", line)

    def test_missing_or_malformed_usage_keeps_known_cost(self):
        usage = self.home / "usage.json"
        payload = {"transcript_path": str(self.home / "events.jsonl"), "cost": {"total_cost_usd": 1.25}}
        for raw in (None, "{", "[]", '{"session":false}'):
            if raw is not None:
                usage.write_text(raw, encoding="utf-8")
            self.assertEqual("$1.25", grok_statusline.render(json.dumps(payload)))

    def test_falls_back_to_the_session_usage_file(self):
        session = self.home / "sessions" / "s"
        session.mkdir(parents=True)
        (session / "usage.json").write_text(json.dumps({"session": {"totalTokens": 460769,
                                                                    "costUsdTicks": 3645660000}}))
        line = grok_statusline.render(self.payload(cost={}, context_window={"used_percentage": 3},
                                                   transcript_path=str(session / "updates.jsonl")))
        self.assertIn("$0.36 461k tok", line)

    def test_session_file_only_supplies_missing_totals(self):
        transcript = str(self.home / "updates.jsonl")
        usage = self.home / "usage.json"
        usage.write_text(json.dumps({"session": {"totalTokens": 2400, "costUsdTicks": 15000000000}}))
        self.assertEqual("$1.50 461k tok", grok_statusline.session_segment(
            json.loads(self.payload(cost={}, transcript_path=transcript))))
        self.assertEqual("$0.36 2k tok", grok_statusline.session_segment(
            json.loads(self.payload(context_window={}, transcript_path=transcript))))
        usage.write_text("{")
        self.assertEqual("", grok_statusline.session_segment({"transcript_path": transcript}))

    def test_missing_fields_shorten_the_line(self):
        self.assertEqual("", grok_statusline.render("not json"))
        self.assertEqual("/w", grok_statusline.render(json.dumps({"workspace": {"current_dir": "/w"}})))

    def test_wide_local_rounding_keeps_integer_digits(self):
        window = {"used_percentage": 2**64, "session_input_tokens": -(2**64)}
        payload = {"context_window": window}
        self.assertEqual("ctx 18446744073709551616%", grok_statusline.context_segment(payload))
        self.assertEqual("-18446744073709551616 tok", grok_statusline.session_segment(payload))
        window["used_percentage"] = -0.5
        self.assertEqual("ctx 0%", grok_statusline.context_segment(payload))
        window["used_percentage"] = float("inf")
        with self.assertRaises(OverflowError):
            grok_statusline.context_segment(payload)

    def prepare_launcher(self, base):
        from native_launcher_support import NATIVE
        from native_pretool_support import prepare
        from support.stable_launcher import _launcher_script_text

        debug = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / ".moru/cargo")) / "debug/moru-native-launcher"
        if not (debug.is_file() or NATIVE.is_file()):
            self.skipTest("source-bound native test fixture unavailable")
        launcher, project = prepare(base)
        if debug.is_file():
            launcher.write_text(_launcher_script_text(native=True))
            binary = launcher.with_name("moru-hook-native")
            binary.unlink(missing_ok=True)
            binary.symlink_to(debug.resolve())
        return launcher, project

    def test_launcher_renders_ordinary_status_without_python(self):
        from native_pretool_support import invoke, result

        base = self.home.resolve()
        launcher, project = self.prepare_launcher(base)
        empty = base / "empty-path"
        empty.mkdir()
        session = base / "session"
        session.mkdir()
        (session / "usage.json").write_text(json.dumps({
            "session": {"totalTokens": 2400, "costUsdTicks": 15000000000}}))
        transcript = str(session / "updates.jsonl")
        payloads = [
            self.payload(cost={}, context_window={}, transcript_path=transcript),
            self.payload(cost={}, transcript_path=transcript),
            self.payload(context_window={}, transcript_path=transcript),
            self.payload(transcript_path=str(base / "updates.jsonl")),
            self.payload(workspace={"project_dir": str(base / "home" / "checkout")},
                         context_window={"used_percentage": 92.5, "auto_compact_threshold_percent": 91,
                                         "session_input_tokens": 1_000_000, "session_output_tokens": 250_000},
                         cost={"total_cost_usd": 0.005}),
            self.payload(cost={}, context_window={"session_input_tokens": 2_500}),
            self.payload(context_window={"used_percentage": 2**64, "session_input_tokens": -(2**64)}),
            "not json",
        ]
        for payload in payloads:
            for color in ("1", ""):
                with self.subTest(payload=payload, no_color=color):
                    expected = invoke(launcher, base, project, "grok-statusline", payload.encode(),
                                      backend="python", NO_COLOR=color)
                    observed = invoke(launcher, base, project, "grok-statusline", payload.encode(),
                                      PATH=str(empty), NO_COLOR=color)
                    self.assertEqual(0, expected.returncode, expected.stderr)
                    self.assertEqual(result(expected), result(observed))

        # Missing and malformed optional snapshots preserve payload segments.
        (session / "usage.json").write_text("{")
        for path in (transcript, str(base / "updates.jsonl")):
            payload = self.payload(cost={}, transcript_path=path).encode()
            expected = invoke(launcher, base, project, "grok-statusline", payload, backend="python")
            observed = invoke(launcher, base, project, "grok-statusline", payload, PATH=str(empty))
            self.assertEqual(0, observed.returncode)
            self.assertEqual(result(expected), result(observed))
        large = base / "large"
        large.mkdir()
        (large / "usage.json").write_text(" " * (128 * 1024) + "{}")
        # A timer with a possible fetch must defer before running the command.
        executable = base / "home/.grok/bin/grok"
        executable.parent.mkdir(parents=True)
        executable.write_text("#!/bin/sh\nexit 1\n")
        executable.chmod(0o700)
        for payload in (self.payload(trigger="refresh_interval"),
                        self.payload(context_window={"used_percentage": float("inf")}),
                        self.payload(cost={}, transcript_path=str(large / "updates.jsonl"))):
            observed = invoke(launcher, base, project, "grok-statusline", payload.encode(), PATH=str(empty))
            self.assertEqual(127, observed.returncode)
            self.assertEqual(b"", observed.stdout)

        overlay = base / "home" / ".moru/grok-statusline/plan-usage.json"
        overlay.parent.mkdir(parents=True)
        for fetched in (1, 4102444800):
            overlay.write_text(json.dumps({"fetched_at": fetched, "data": {
                "five_hour": {"used_percent": 40}, "week": {"percent": 90}}}))
            for color in ("1", ""):
                expected = invoke(launcher, base, project, "grok-statusline", self.payload().encode(),
                                  backend="python", NO_COLOR=color)
                observed = invoke(launcher, base, project, "grok-statusline", self.payload().encode(),
                                  PATH=str(empty), NO_COLOR=color)
                self.assertEqual(0, observed.returncode)
                self.assertEqual(result(expected), result(observed))
        marker = base / "home" / ".moru/grok-hook/rate-limit.json"
        marker.parent.mkdir(parents=True, exist_ok=True)
        for at in (1, 2000000000.125):
            marker.write_text(json.dumps({"at": at, "sessionId": "private"}))
            for color in ("1", ""):
                expected = invoke(launcher, base, project, "grok-statusline", self.payload().encode(),
                                  backend="python", NO_COLOR=color)
                observed = invoke(launcher, base, project, "grok-statusline", self.payload().encode(),
                                  PATH=str(empty), NO_COLOR=color)
                self.assertEqual(0, observed.returncode)
                self.assertEqual(result(expected), result(observed))
                self.assertNotIn(b"private", observed.stdout)
        overlay.write_text("{}")
        expected = invoke(launcher, base, project, "grok-statusline", self.payload().encode(), backend="python")
        observed = invoke(launcher, base, project, "grok-statusline", self.payload().encode(), PATH=str(empty))
        self.assertEqual(0, observed.returncode)
        self.assertEqual(result(expected), result(observed))

    def test_relative_session_and_invalid_utf8_snapshots_without_python(self):
        from native_pretool_support import invoke, result

        base = self.home.resolve()
        launcher, project = self.prepare_launcher(base)
        empty = base / "empty-path"
        empty.mkdir()
        session = project / "한글 session"
        session.mkdir()
        for directory in (project, session):
            (directory / "usage.json").write_text(json.dumps({
                "session": {"totalTokens": 2400, "costUsdTicks": 15000000000}}))
        for relative in ("updates.jsonl", "./한글 session/updates.jsonl"):
            payload = self.payload(cost={}, context_window={}, transcript_path=relative).encode()
            expected = invoke(launcher, base, project, "grok-statusline", payload, backend="python", NO_COLOR="1")
            observed = invoke(launcher, base, project, "grok-statusline", payload, PATH=str(empty), NO_COLOR="1")
            self.assertEqual(0, expected.returncode)
            self.assertIn(b"$1.50 2k tok", expected.stdout)
            self.assertEqual(result(expected), result(observed))

        for path in (session / "usage.json", base / "home/.moru/grok-hook/rate-limit.json",
                     base / "home/.moru/grok-statusline/plan-usage.json"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'{"session":{"totalTokens":999}}\xff')
        payload = self.payload(cost={}, transcript_path="./한글 session/updates.jsonl").encode()
        expected = invoke(launcher, base, project, "grok-statusline", payload, backend="python", NO_COLOR="1")
        observed = invoke(launcher, base, project, "grok-statusline", payload, PATH=str(empty), NO_COLOR="1")
        self.assertIn(b"461k tok", expected.stdout)
        self.assertEqual(result(expected), result(observed))

        (project / "link").symlink_to(session, target_is_directory=True)
        for relative in ("link/updates.jsonl", "../updates.jsonl"):
            payload = self.payload(cost={}, transcript_path=relative).encode()
            observed = invoke(launcher, base, project, "grok-statusline", payload, PATH=str(empty))
            self.assertEqual(127, observed.returncode)

    def test_malformed_overlays_leave_the_local_line_intact(self):
        cache = grok_plan_usage.cache_path()
        marker = self.home / ".moru" / "grok-hook" / "rate-limit.json"
        cache.parent.mkdir(parents=True)
        marker.parent.mkdir(parents=True)
        expected = grok_statusline.render(self.payload())
        for raw in ("", "{", "null", "[]", "{}", '{"at":true}', '{"at":"100"}', '{"data":null}'):
            marker.write_text(raw, encoding="utf-8")
            cache.write_text(raw, encoding="utf-8")
            self.assertEqual(expected, grok_statusline.render(self.payload()))

    def test_marker_expiry_and_local_plan_order(self):
        import grok_hook_state as state

        now = 2000000000.125
        state.record_rate_limit("private", "rate_limit", now - 86400)
        cache = grok_plan_usage.cache_path()
        cache.parent.mkdir(parents=True)
        cache.write_text(json.dumps({"fetched_at": now, "data": {"week": {"percent": 90}}}))
        with patch("time.time", return_value=now):
            line = grok_statusline.render(self.payload())
            self.assertIn("tok · limit hit ", line)
            self.assertIn(" · !7d ", line)
            self.assertNotIn("private", line)
        with patch("time.time", return_value=now + 1):
            self.assertNotIn("limit hit", grok_statusline.render(self.payload()))

    def test_local_cache_timestamp_coercion(self):
        cache = grok_plan_usage.cache_path()
        cache.parent.mkdir(parents=True)
        for stamp, time in [(" 1_0.5 ", 3610.5), (True, 3601), ([], 3600), (None, 3600)]:
            cache.write_text(json.dumps({"fetched_at": stamp, "data": {"week": {"percent": 90}}}))
            with self.subTest(stamp=stamp), patch("time.time", return_value=time):
                self.assertIn("!7d ", grok_statusline.render(self.payload()))
            with patch("time.time", return_value=time + 0.1):
                self.assertNotIn("!7d ", grok_statusline.render(self.payload()))

    def test_sparse_local_segments_have_no_empty_separators(self):
        for data, expected in (
            ({}, ""),
            ({"cwd": "here", "cost": {"total_cost_usd": 0.005}}, "here · $0.01"),
            ({"context_window": {"session_output_tokens": 1500000}}, "1.5M tok"),
            ({"model": "m", "cost": {"total_cost_usd": 0.004},
              "context_window": {"session_input_tokens": 1500}}, "m · 2k tok"),
        ):
            self.assertEqual(expected, grok_statusline.render(json.dumps(data)))

    def test_local_plan_unicode_labels(self):
        rows = [{"name": "가나다라마바사아자", "percent": 10}, {"name": "가나다라마바사아!", "percent": 20},
                {"name": "남은_WEEK", "percent": 90}]
        self.assertEqual([("가나다라마바사아", 10.0), ("7d", 90.0)], grok_plan_usage.plan_windows(rows))
        self.assertEqual([], grok_plan_usage.plan_windows({"가나다라마바사아!": {"percent": 50}, "___": {"percent": 1}}))

    def test_local_plan_structured_alias_priority(self):
        data = [{"name": ["daily", "week"], "percent": 40},
                {"name": {"five_hour": "사용"}, "percent": 25},
                {"name": [1, 2], "kind": "custom", "percent": 50},
                {"name": 2.5, "label": "late", "percent": 95},
                {"name": {"other": "text"}, "period": "monthly", "percent": 60}]
        self.assertEqual(grok_plan_usage.plan_windows(data), [("7d", 40.0), ("5h", 25.0), ("30d", 60.0)])
        for name in (2.5, ["custom"], {"label": "custom"}):
            self.assertEqual(grok_plan_usage.plan_windows({"name": name, "type": "other", "percent": 90}), [])

    def test_local_plan_numeric_strings(self):
        data = [{"window_minutes": "３_００", "used_percent": "\x1c４_０ %%", "percent": 80},
                {"name": "week", "remainingPercent": "١٠%"},
                {"name": "daily", "used_fraction": "０.２５"}]
        self.assertEqual([("5h", 40.0), ("7d", 90.0), ("1d", 25.0)], grok_plan_usage.plan_windows(data))
        for bad in ("_5", "1__0", "5\x1c%"):
            self.assertEqual([], grok_plan_usage.plan_windows({"week": {"percent": bad}}))

    def test_local_plan_numeric_alias_precedence(self):
        for invalid in ("_5", "1__0", "5\x1c%", "bad", ""):
            entry = {"week": {"used_percent": invalid, "percent": "１２%"}}
            self.assertEqual([("7d", 12.0)], grok_plan_usage.plan_windows(entry))
        rows = [
            {"window_minutes": "bad", "periodMinutes": "３００", "used_percentage": "_", "ratio": 0.25},
            {"name": "week", "used_fraction": "2", "remainingPercent": "10%"},
            {"name": "daily", "used": "invalid", "usage": 2, "limit": "unknown", "max": 4},
        ]
        self.assertEqual([("5h", 25.0), ("7d", 90.0), ("1d", 50.0)], grok_plan_usage.plan_windows(rows))
        nested = {"percent": "?", "child": {"name": "week", "percent": 55}}
        self.assertEqual([("7d", 55.0)], grok_plan_usage.plan_windows(nested))

    def test_local_plan_generated_labels_keep_units_and_distinct_windows(self):
        data = [{"window_minutes": 10000001, "percent": 10}, {"window_minutes": 10000002, "percent": 90},
                {"name": "abcdefghij", "percent": 30}]
        cache = grok_plan_usage.cache_path()
        cache.parent.mkdir(parents=True)
        cache.write_text(json.dumps({"fetched_at": 100, "data": data}))
        with patch.object(grok_plan_usage, "fetch_plan_usage", side_effect=AssertionError("offline")), \
                patch("time.time", return_value=100):
            line = grok_statusline.render(self.payload())
            self.assertIn("10000001m ", line)
            self.assertIn(" · !10000002m ", line)
            self.assertIn(" · abcdefgh ", line)
            self.assertNotIn("abcdefghij", line)

    def test_local_plan_expiry_and_low_remaining_display(self):
        cache = grok_plan_usage.cache_path()
        cache.parent.mkdir(parents=True)
        cache.write_text(json.dumps({"fetched_at": 100, "data": {
            "five_hour": {"used_percent": 40}, "week": {"percent": 90}}}))
        with patch.object(grok_plan_usage, "fetch_plan_usage", side_effect=AssertionError("offline")):
            with patch("time.time", return_value=3700):
                line = grok_statusline.render(self.payload())
                self.assertIn("5h ", line)
                self.assertIn("60% · !7d ", line)
                self.assertTrue(line.endswith("10%"))
            with patch("time.time", return_value=3701):
                self.assertNotIn("5h ", grok_statusline.render(self.payload()))

    def test_refresh_run_fetches_and_state_runs_read_the_cache(self):
        usage = {"limits": [{"name": "five_hour", "used_percent": 40}, {"window_minutes": 10080, "utilization": 90}]}
        with patch.object(grok_plan_usage, "fetch_plan_usage", return_value=usage) as fetch:
            line = grok_statusline.render(self.payload(trigger="refresh_interval"))
            fetch.assert_called_once()
        self.assertIn("5h", line)
        self.assertIn("60%", line)
        self.assertIn("!7d", line)
        with patch.object(grok_plan_usage, "fetch_plan_usage", side_effect=AssertionError("no fetch")):
            self.assertIn("60%", grok_statusline.render(self.payload()))

    def test_failed_fetch_keeps_last_reading_and_stale_reading_is_dropped(self):
        with patch.object(grok_plan_usage, "fetch_plan_usage", return_value={"week": {"percent": 10}}):
            grok_plan_usage.refresh_cache(now=1000.0)
        with patch.object(grok_plan_usage, "fetch_plan_usage", return_value=None):
            grok_plan_usage.refresh_cache(now=2000.0)
        self.assertEqual([("7d", 10.0)], grok_plan_usage.cached_windows(now=1500.0))
        self.assertEqual([], grok_plan_usage.cached_windows(now=1000.0 + grok_plan_usage.MAX_AGE_SECONDS + 1))

    def test_unrecognised_or_unavailable_plan_usage_draws_nothing(self):
        self.assertEqual([], grok_plan_usage.plan_windows({"message": "Usage limits are managed by your team."}))
        self.assertEqual([], grok_plan_usage.plan_windows(None))
        self.assertEqual([("1d", 25.0)], grok_plan_usage.plan_windows({"daily": {"used": 25, "limit": 100}}))
        self.assertIsNone(grok_plan_usage.fetch_plan_usage(binary=str(self.home / "missing-grok")))
        fake = self.home / "grok"
        fake.write_text("#!/bin/sh\necho \"Error: can't show your plan's usage here yet\" >&2\nexit 1\n")
        fake.chmod(0o755)
        self.assertIsNone(grok_plan_usage.fetch_plan_usage(binary=str(fake)))


    def test_local_marker_rounds_after_expiry_check(self):
        import grok_hook_state as state

        for at, second in ((59.9999998, 60), (59.9999992, 59)):
            state.record_rate_limit("local", "rate_limit", at)
            expected = "limit hit " + grok_statusline.datetime.fromtimestamp(second).strftime("%H:%M")
            self.assertEqual(expected, grok_statusline.limit_segment(now=61))
            self.assertEqual("", grok_statusline.limit_segment(now=86460))

    def test_limit_marker_shows_until_cleared(self):
        import grok_hook_state as state

        state.record_rate_limit("s", "rate_limit", 1_000_000.0)
        expected = "limit hit " + grok_statusline.datetime.fromtimestamp(1_000_000.0).strftime("%H:%M")
        self.assertEqual(expected, grok_statusline.limit_segment(now=1_000_100.0))
        self.assertEqual("", grok_statusline.limit_segment(now=1_000_000.0 + 2 * 24 * 3600))
        state.clear_rate_limit()
        self.assertEqual("", grok_statusline.limit_segment(now=1_000_100.0))


if __name__ == "__main__":
    unittest.main()
