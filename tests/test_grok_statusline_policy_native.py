from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import grok_statusline
from support import grok_setup
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS, _process_environment


class GrokStatuslinePolicyNativeTests(unittest.TestCase):
    def test_isolated_completion_operations_register_grok_statusline_policy_ops(self) -> None:
        for op in (
            "grok-refresh-line",
            "grok-refresh-session",
            "grok-statusline-render-policy",
            "grok-statusline-segment-policy",
            "grok-statusline-setup-plan",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_refresh_session_exact_isolated_and_no_usage_read(self):
        op = "grok-refresh-session"
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        with (patch.object(grok_statusline.grok_plan_usage, "refresh_cache"),
              patch.object(grok_statusline.grok_hook_state, "_marker_snapshot", return_value=({}, None)),
              patch.object(grok_statusline.grok_plan_usage, "_cache_snapshot", return_value=None),
              patch.object(grok_statusline, "session_usage_file", side_effect=AssertionError),
              patch.object(grok_statusline, "location_segment", return_value=""),
              patch.object(NativeProbe, "available") as available,
              patch.object(NativeProbe, "request") as request):
            for cost, count, display in ((0.004, 2500, "2k"), (0.125, 3500, "$0.12 4k"),
                                         (1.5, 1250000, "$1.50 1.2M"), (0, 999, "999")):
                payload = json.dumps({"trigger": "refresh_interval", "model": {"display_name": "G"},
                                      "cost": {"total_cost_usd": cost}, "private": "omit",
                                      "context_window": {"session_input_tokens": count - 1, "session_output_tokens": 1}})
                available.return_value = False
                request.reset_mock()
                line = grok_statusline.render(payload)
                self.assertEqual(line, f"G · {display} tok")
                request.assert_not_called()
                available.return_value = True
                request.return_value = {"line": line}
                self.assertIs(grok_statusline.render(payload), line)
                request.assert_called_once_with("--completion-probe", op, {
                    "segments": ["G", "", "", "", ""], "total": cost, "tokens": count})
                for reply in (None, {}, {"line": False}, {"line": "G"}, {"line": line, "extra": True}):
                    request.return_value = reply
                    result = grok_statusline.render(payload)
                    self.assertEqual(result, line)
                    self.assertIsNot(result, line)

    def test_refresh_line_isolated_and_exact(self):
        op = "grok-refresh-line"
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        payload = json.dumps({"trigger": "refresh_interval", "model": {"display_name": "한"}})
        overlays = ("", "\x1b[33mlimit\x1b[0m", "한")
        line = "한 · " + overlays[1] + " · 한"
        with (
            patch.object(grok_statusline.grok_plan_usage, "refresh_cache") as refresh,
            patch.object(grok_statusline, "location_segment", return_value=""),
            patch.object(grok_statusline, "_overlay_segments", return_value=overlays),
            patch.object(NativeProbe, "available", return_value=False) as available,
            patch.object(NativeProbe, "request") as request,
        ):
            self.assertEqual(grok_statusline.render(payload), line)
            request.assert_not_called()
            refresh.assert_called_once_with(None)
            available.return_value = True
            request.return_value = {"line": line}
            self.assertIs(grok_statusline.render(payload), line)
            request.assert_called_once_with("--completion-probe", op, {"segments": ["한", "", "", *overlays]})
            for reply in (None, {}, {"line": False}, {"line": "한"}, {"line": line, "extra": True}):
                request.return_value = reply
                result = grok_statusline.render(payload)
                self.assertEqual(result, line)
                self.assertIsNot(result, line)

    def test_render_policy_composes_base_limit_plan_and_rejects_forgeries(self) -> None:
        payload = {
            "payload_text": json.dumps({
                "model": {"display_name": "Grok 4.7"},
                "workspace": {"current_dir": "/w/demo"},
                "context_window": {
                    "used_percentage": 16,
                    "session_input_tokens": 452844,
                    "session_output_tokens": 7925,
                },
                "cost": {"total_cost_usd": 0.364566},
                "trigger": "state",
            }),
            "home": "/home/someone",
            "color": False,
            "usage_raw": "",
            "plan_raw": json.dumps({"fetched_at": 100, "data": {"week": {"percent": 90}}}),
            "now": 200.0,
            "limit_text": "limit hit 09:00",
        }
        expected = grok_statusline._render_policy(payload, native=False)
        self.assertEqual(expected["base"], "Grok 4.7 · /w/demo · ctx 16% · $0.36 461k tok")
        self.assertTrue(expected["plan"].startswith("!7d "))
        self.assertIn("461k tok · limit hit 09:00 · !7d ", expected["line"])
        self.assertTrue(expected["write_stdout"])
        self.assertTrue(expected["trailing_newline"])
        self.assertEqual(expected["exit_code"], 0)

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as req,
        ):
            self.assertEqual(grok_statusline._render_policy(payload), expected)
            req.assert_called_once_with("--completion-probe", "grok-statusline-render-policy", payload)

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={**expected, "line": "forged"}),
        ):
            self.assertEqual(grok_statusline._render_policy(payload), expected)

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=None),
        ):
            self.assertEqual(grok_statusline._render_policy(payload), expected)

    def test_segment_policy_handles_context_session_trigger_and_negative_controls(self) -> None:
        warn_payload = {"used": 80.0, "threshold": 0.0, "color": True}
        warn = grok_statusline._segment_policy("context", warn_payload, native=False)
        self.assertEqual(warn, {"text": "\x1b[33mctx 80%\x1b[0m", "warn": True})

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=warn) as req,
        ):
            self.assertEqual(grok_statusline._segment_policy("context", warn_payload), warn)
            req.assert_called_once_with(
                "--completion-probe",
                "grok-statusline-segment-policy",
                {"mode": "context", **warn_payload},
            )

        # Reject forged suppression of high-context warning.
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"text": "ctx 80%", "warn": False}),
        ):
            self.assertEqual(grok_statusline._segment_policy("context", warn_payload), warn)

        # Ties-to-even rounding and wide integer preservation.
        self.assertEqual(
            grok_statusline._segment_policy("context", {"used": -0.5, "threshold": None, "color": False}, native=False),
            {"text": "ctx 0%", "warn": False},
        )
        self.assertEqual(
            grok_statusline._segment_policy("session", {
                "total": None, "tokens": 0.0, "ticks": 3645660000.0, "file_tokens": 460769.0,
            }, native=False)["text"],
            "$0.36 461k tok",
        )
        self.assertEqual(
            grok_statusline._segment_policy("session", {
                "total": 0.004, "tokens": 1500.0, "ticks": None, "file_tokens": None,
            }, native=False)["text"],
            "2k tok",
        )
        self.assertEqual(
            grok_statusline._segment_policy("session", {
                "total": 0.005, "tokens": 1500000.0, "ticks": None, "file_tokens": None,
            }, native=False)["text"],
            "$0.01 1.5M tok",
        )

        # Trigger & output contract (trailing newline always true for Grok).
        trigger = grok_statusline._segment_policy(
            "trigger_output", {"trigger": "refresh_interval", "line": ""}, native=False
        )
        self.assertEqual(
            trigger,
            {"refresh_cache": True, "write_stdout": False, "trailing_newline": True, "exit_code": 0},
        )
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=None),
        ):
            self.assertEqual(
                grok_statusline._segment_policy("trigger_output", {"trigger": "refresh_interval", "line": ""}),
                trigger,
            )

    def test_setup_plan_merges_toml_honors_conflict_and_rejects_forgeries(self) -> None:
        update_payload = {
            "original": "[compat.claude]\nhooks = true\nskills = true\n\n[cli]\nx = 1\n",
            "table": "compat.claude",
            "entries": [["hooks", "false"]],
            "dry_run": False,
            "has_conflict": False,
        }
        expected = grok_setup._merge_table_policy(update_payload, native=False)
        self.assertEqual(expected["status"], "installed")
        self.assertTrue(expected["should_write"])
        self.assertEqual(
            expected["updated_text"],
            "[compat.claude]\nhooks = false\nskills = true\n\n[cli]\nx = 1\n",
        )

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as req,
        ):
            self.assertEqual(grok_setup._merge_table_policy(update_payload), expected)
            req.assert_called_once_with("--completion-probe", "grok-statusline-setup-plan", update_payload)

        # Conflict cannot be overridden into an install by a forged native reply.
        conflict_payload = {**update_payload, "has_conflict": True}
        conflict_expected = {"status": "conflict", "should_write": False, "updated_text": None}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected),
        ):
            self.assertEqual(grok_setup._merge_table_policy(conflict_payload), conflict_expected)

        # Dry run never authorizes writing.
        dry_payload = {**update_payload, "dry_run": True}
        dry_expected = {"status": "would_update", "should_write": False, "updated_text": None}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected),
        ):
            self.assertEqual(grok_setup._merge_table_policy(dry_payload), dry_expected)

        # Native decline falls back cleanly.
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=None),
        ):
            self.assertEqual(grok_setup._merge_table_policy(update_payload), expected)


if __name__ == "__main__":
    unittest.main()
