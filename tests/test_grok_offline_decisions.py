"""Offline caller fixtures for the prepared Grok probe boundary."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import grok_hook_state
import grok_statusline
from support import grok_plan_usage
from support.native_probe_transport import NativeProbe


class GrokOfflineDecisionsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)

    def test_session_uses_prepared_reply_or_exact_file_fallback(self):
        (self.base / "usage.json").write_text(
            json.dumps({"session": {"totalTokens": 5000, "costUsdTicks": 5000000000}})
        )
        payload = {"transcript_path": str(self.base / "updates.jsonl"), "cost": {"total_cost_usd": 0}}
        for reply, expected in [
            ({"total": 0.0, "tokens": 8000.0}, "8k tok"),
            ({"total": 0.0, "tokens": True}, "5k tok"),
            (None, "5k tok"),
        ]:
            with self.subTest(reply=reply), patch.object(NativeProbe, "request", return_value=reply) as request:
                self.assertEqual(expected, grok_statusline.session_segment(payload))
                request.assert_called_once_with("--completion-probe", "grok-session-totals", {
                    "total": 0.0, "tokens": 0.0, "ticks": 5000000000.0, "file_tokens": 5000.0,
                })

    def test_cache_distinguishes_empty_native_windows_from_fallback(self):
        cache = self.base / "cache"
        data = {"week": {"percent": 10}, "daily": {"usedFraction": 0.25}}
        cache.write_text(json.dumps({"fetched_at": "100", "data": data}))
        with patch.object(grok_plan_usage, "cache_path", return_value=cache):
            for reply, expected in [
                ({"windows": []}, []),
                ({"windows": [["1d", 22.0]]}, [("1d", 22.0)]),
                ({"windows": [["1d", True]]}, [("7d", 10.0), ("1d", 25.0)]),
                (None, [("7d", 10.0), ("1d", 25.0)]),
            ]:
                with self.subTest(reply=reply), patch.object(NativeProbe, "request", return_value=reply) as request:
                    self.assertEqual(expected, grok_plan_usage.cached_windows(now=3700))
                    request.assert_called_once_with("--completion-probe", "grok-cached-windows", {
                        "fetched": 100.0, "now": 3700, "max_age": 3600, "data": data,
                    })
            with patch.object(NativeProbe, "request", return_value=None):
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
                  patch.object(grok_statusline, "limit_segment", return_value=""),
                  patch.object(NativeProbe, "request", return_value=reply) as request,
                  patch.object(grok_statusline, "gauge", wraps=grok_statusline.gauge) as gauge):
                self.assertEqual(expected, grok_statusline.render("{}", color=True))
                request.assert_called_once_with("--completion-probe", "grok-cached-windows", {
                    "now": 100, "max_age": 3600, "fetched": 100.0, "data": data, "display": True,
                })
                self.assertEqual(gauge.call_count, 0 if accepted else 2)

    def test_marker_keeps_metadata_local_and_falls_back_on_malformed_reply(self):
        path = self.base / "marker"
        marker = {"at": 10, "error": "rate_limit", "sessionId": "opaque"}
        path.write_text(json.dumps(marker))
        now = 10 + grok_hook_state.RATE_LIMIT_MAX_AGE_SECONDS
        with patch.object(grok_hook_state, "_rate_limit_path", return_value=path):
            for reply, expected in [({"valid": False}, {}), ({"valid": True}, marker),
                                    ({"valid": 1}, marker), (None, marker)]:
                with self.subTest(reply=reply), patch.object(NativeProbe, "request", return_value=reply) as request:
                    self.assertEqual(expected, grok_hook_state.rate_limit_marker(now=now))
                    request.assert_called_once_with("--completion-probe", "grok-limit-marker", {
                        "now": now, "at": 10, "max_age": grok_hook_state.RATE_LIMIT_MAX_AGE_SECONDS,
                    })
            with patch.object(NativeProbe, "request", return_value=None):
                self.assertEqual({}, grok_hook_state.rate_limit_marker(now=now + 1))
