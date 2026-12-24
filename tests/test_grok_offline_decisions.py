"""Offline caller fixtures for the prepared Grok probe boundary."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import grok_hook_state
import grok_statusline
from support import grok_plan_usage
from support.native_probe_transport import NativeProbe, _process_environment


class GrokOfflineDecisionsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)

    def _render_with_overlays(self, reply, plan, *, marker=True):
        (self.base / "usage.json").write_text(json.dumps({
            "session": {"totalTokens": 5000, "costUsdTicks": 5000000000, "sessionId": "local"},
        }))
        path = self.base / "marker"
        if marker:
            path.write_text(json.dumps({"at": 100, "sessionId": "local", "error": "private"}))
        cache = self.base / "cache"
        cache.write_text(json.dumps({"fetched_at": 100, "data": plan}))
        payload = json.dumps({"transcript_path": str(self.base / "updates.jsonl")})
        with (patch.object(grok_hook_state, "_rate_limit_path", return_value=path),
              patch.object(grok_plan_usage, "cache_path", return_value=cache),
              patch.object(grok_statusline.time, "time", return_value=200),
              patch.object(Path, "read_text", autospec=True, side_effect=Path.read_text) as read,
              patch.object(NativeProbe, "request", return_value=reply) as request):
            line = grok_statusline.render(payload)
        self.assertCountEqual([self.base / "usage.json", path, cache], [call.args[0] for call in read.call_args_list])
        return line, request

    def test_render_batches_session_limit_and_plan_once_without_private_metadata(self):
        plan = {"week": {"percent": 10}}
        reply = {
            "grok-session-totals": {"total": 1.0, "tokens": 8000.0},
            "grok-limit-marker": {"valid": False},
            "grok-cached-windows": {"windows": [["1d", 22.0]]},
        }
        line, request = self._render_with_overlays(reply, plan)
        # All three rows have the right types but belong to another snapshot.
        clock = grok_statusline.datetime.fromtimestamp(100).strftime("%H:%M")
        self.assertEqual(f"$0.50 5k tok · limit hit {clock} · " + grok_statusline.plan_segment([("7d", 10.0)]), line)
        request.assert_called_once_with("--completion-probe", "grok-statusline-batch", {
            "grok-session-totals": {"total": None, "tokens": 0.0, "ticks": 5000000000.0, "file_tokens": 5000.0},
            "grok-limit-marker": {"at": 100, "now": 200, "max_age": 86400},
            "grok-cached-windows": {"now": 200, "max_age": 3600, "fetched": 100.0, "data": plan, "display": True},
        })

    def test_unsupported_plan_row_preserves_cost_and_marker_without_retry(self):
        reply = {
            "grok-session-totals": {"total": 0.5, "tokens": 5000.0},
            "grok-limit-marker": {"valid": True},
            "grok-cached-windows": {},
        }
        line, request = self._render_with_overlays(reply, {"week": {"percent": "Infinity"}})
        clock = grok_statusline.datetime.fromtimestamp(100).strftime("%H:%M")
        self.assertEqual(f"$0.50 5k tok · limit hit {clock} · " + grok_statusline.plan_segment([("7d", 100.0)]), line)
        request.assert_called_once()
        self.assertIn("grok-cached-windows", request.call_args.args[2])

    def test_declines_and_malformed_batches_use_snapshots_without_more_probes(self):
        plan = {"limits": [{"name": "five_hour", "used_percent": 40}]}
        for reply in [None, {"grok-session-totals": {"total": 1.0, "tokens": 8000.0}},
                      {"grok-session-totals": False, "grok-cached-windows": []}]:
            with self.subTest(reply=reply):
                line, request = self._render_with_overlays(reply, plan, marker=False)
                self.assertEqual("$0.50 5k tok · " + grok_statusline.plan_segment([("5h", 40.0)]), line)
                request.assert_called_once()
                self.assertEqual("grok-statusline-batch", request.call_args.args[1])

    def test_unknown_plan_metadata_stays_local_and_other_overlays_still_batch(self):
        plan = {"week": {"percent": 10}, "account": "local"}
        line, request = self._render_with_overlays(None, plan)
        clock = grok_statusline.datetime.fromtimestamp(100).strftime("%H:%M")
        self.assertEqual(f"$0.50 5k tok · limit hit {clock} · " + grok_statusline.plan_segment([("7d", 10.0)]), line)
        request.assert_called_once()
        self.assertEqual({"grok-session-totals", "grok-limit-marker"}, set(request.call_args.args[2]))

    def test_batch_transport_is_isolated(self):
        with patch.dict(os.environ, {"HOME": str(self.base), "PRIVATE_SETTING": "fixture"}, clear=True):
            env = _process_environment("--completion-probe", "grok-statusline-batch")
        self.assertEqual({"HOME": str(self.base), "MORU_HOME": str(Path(__file__).resolve().parents[1])}, env)

    def test_without_overlays_no_probe_is_added(self):
        payload = {"cost": {"total_cost_usd": 1}, "context_window": {"session_input_tokens": 2000}}
        with (patch.dict(os.environ, {"HOME": str(self.base)}),
              patch.object(NativeProbe, "request") as request):
            self.assertEqual("$1.00 2k tok", grok_statusline.render(json.dumps(payload)))
            request.assert_not_called()

    def test_session_uses_prepared_reply_or_exact_file_fallback(self):
        (self.base / "usage.json").write_text(
            json.dumps({"session": {"totalTokens": 5000, "costUsdTicks": 5000000000}})
        )
        payload = {"transcript_path": str(self.base / "updates.jsonl"), "cost": {"total_cost_usd": 0}}
        for reply, expected in [
            ({"total": 0.0, "tokens": 5000.0}, "5k tok"),
            ({"total": 0.0, "tokens": 8000.0}, "5k tok"),
            ({"total": 0.7, "tokens": 5000.0}, "5k tok"),
            ({"total": 0.0, "tokens": True}, "5k tok"),
            (None, "5k tok"),
        ]:
            with self.subTest(reply=reply), patch.object(NativeProbe, "request", return_value=reply) as request:
                self.assertEqual(expected, grok_statusline.session_segment(payload))
                request.assert_called_once_with("--completion-probe", "grok-session-totals", {
                    "total": 0.0, "tokens": 0.0, "ticks": 5000000000.0, "file_tokens": 5000.0,
                })

    def test_cache_rejects_omitted_wrong_or_expired_windows(self):
        cache = self.base / "cache"
        data = {"week": {"percent": 10}, "daily": {"usedFraction": 0.25}}
        cache.write_text(json.dumps({"fetched_at": "100", "data": data}))
        with patch.object(grok_plan_usage, "cache_path", return_value=cache):
            expected = [("7d", 10.0), ("1d", 25.0)]
            for reply in (
                {"windows": []}, {"windows": [["1d", 22.0]]}, {"windows": [["1d", True]]},
                {"windows": [["1d", 25.0], ["7d", 10.0]]}, {"windows": [["7d", 10.0], ["1d", 25.0]]}, None,
            ):
                with self.subTest(reply=reply), patch.object(NativeProbe, "request", return_value=reply) as request:
                    self.assertEqual(expected, grok_plan_usage.cached_windows(now=3700))
                    request.assert_called_once_with("--completion-probe", "grok-cached-windows", {
                        "fetched": 100.0, "now": 3700, "max_age": 3600, "data": data,
                    })
            with patch.object(NativeProbe, "request", return_value={"windows": [["7d", 10.0], ["1d", 25.0]]}):
                self.assertEqual([], grok_plan_usage.cached_windows(now=3701))

    def test_render_batches_cached_window_gauges_with_legacy_reply_fallback(self):
        cache = self.base / "cache"
        data = {"week": {"percent": 10}, "daily": {"usedFraction": 0.85}}
        cache.write_text(json.dumps({"fetched_at": 100, "data": data}))
        windows = [["7d", 10.0], ["1d", 85.0]]
        display = [{"remaining": 90, "eighths": 58, "level": "normal"},
                   {"remaining": 15, "eighths": 10, "level": "low"}]
        expected = grok_statusline.plan_segment([(label, used) for label, used in windows], color=True)
        for facts, accepted in [(display, True), ([{}, None], False), (None, False)]:
            reply = {"windows": windows} if facts is None else {"windows": windows, "display": facts}
            with (self.subTest(facts=facts),
                  patch.object(grok_plan_usage, "cache_path", return_value=cache),
                  patch.object(grok_plan_usage.time, "time", return_value=100),
                  patch.object(grok_hook_state, "_rate_limit_path", return_value=self.base / "absent"),
                  patch.object(NativeProbe, "request", return_value=reply) as request,
                  patch.object(grok_statusline, "gauge", wraps=grok_statusline.gauge) as gauge):
                self.assertEqual(expected, grok_statusline.render("{}", color=True))
                request.assert_called_once_with("--completion-probe", "grok-cached-windows", {
                    "now": 100, "max_age": 3600, "fetched": 100.0, "data": data, "display": True,
                })
                self.assertEqual(gauge.call_count, 0 if accepted else 2)

    def test_depleted_window_cannot_display_a_full_bar_or_normal_level(self):
        windows = [("5h", 100.0)]
        expected = grok_statusline.plan_segment(windows, color=True)
        for bad in ({"remaining": 100, "eighths": 64, "level": "normal"},
                    {"remaining": 0, "eighths": 64, "level": "low"},
                    {"remaining": 0, "eighths": 0, "level": "normal"}):
            with self.subTest(display=bad):
                self.assertEqual(expected, grok_statusline.plan_segment(windows, color=True, display_facts=[bad]))

    def test_marker_keeps_metadata_local_and_falls_back_on_malformed_reply(self):
        path = self.base / "marker"
        marker = {"at": 10, "error": "rate_limit", "sessionId": "opaque"}
        path.write_text(json.dumps(marker))
        now = 10 + grok_hook_state.RATE_LIMIT_MAX_AGE_SECONDS
        with patch.object(grok_hook_state, "_rate_limit_path", return_value=path):
            for reply, expected in [({"valid": False}, marker), ({"valid": True}, marker),
                                    ({"valid": 1}, marker), (None, marker)]:
                with self.subTest(reply=reply), patch.object(NativeProbe, "request", return_value=reply) as request:
                    self.assertEqual(expected, grok_hook_state.rate_limit_marker(now=now))
                    request.assert_called_once_with("--completion-probe", "grok-limit-marker", {
                        "now": now, "at": 10, "max_age": grok_hook_state.RATE_LIMIT_MAX_AGE_SECONDS,
                    })
            with patch.object(NativeProbe, "request", return_value={"valid": True}):
                self.assertEqual({}, grok_hook_state.rate_limit_marker(now=now + 1))
