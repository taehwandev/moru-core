"""Focused parity, security, and fallback tests for live_device native policy probes."""
from __future__ import annotations

import contextlib
import io
import json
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

import live_device  # noqa: E402
import live_device_arm  # noqa: E402
from support.native_probe_transport import _ISOLATED_COMPLETION_OPERATIONS, _process_environment  # noqa: E402


class LiveDevicePolicyNativeTests(unittest.TestCase):
    def test_isolated_completion_operations_register_live_device_policy_ops(self) -> None:
        expected = {
            "live-device-cli-parse",
            "live-device-active",
            "live-device-ready-selection",
            "live-device-outcome-policy",
            "live-device-describe-policy",
            "live-device-arm-policy",
        }
        self.assertTrue(expected.issubset(_ISOLATED_COMPLETION_OPERATIONS))

    def test_active_devices_keep_histories_and_reject_forged_indices(self):
        op = "live-device-active"
        with mock.patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        entries = [{"platform": "ios", "device": name, "event": {"event": kind, "private": "omit"}}
                   for name, kind in [("A", "stopped"), ("B", "ready"), ("C", "failed"),
                                      ("B", "stopped"), ("A", "ready")]]
        expected = {"ios A": [entries[0], entries[4]], "ios C": [entries[2]]}
        with (mock.patch.object(live_device.NativeProbe, "available", return_value=False) as available,
              mock.patch.object(live_device.NativeProbe, "request") as probe):
            self.assertEqual(live_device.live_devices(entries), expected)
            probe.assert_not_called()
            available.return_value = True
            probe.return_value = {"indices": [0, 2]}
            result = live_device.live_devices(entries)
            self.assertEqual(list(result.items()), list(expected.items()))
            self.assertIs(result["ios A"][1], entries[4])
            probe.assert_called_once_with("--completion-probe", op, {"stopped": [False, True, False]})
            for reply in (None, {}, {"indices": [2, 0]}, {"indices": [0, 1]}, {"indices": [0, 0]},
                          {"indices": [0, 3]}, {"indices": [0, 2], "extra": True}, {"indices": [0.0, 2]}):
                probe.return_value = reply
                self.assertEqual(list(live_device.live_devices(entries).items()), list(expected.items()))
            probe.side_effect = OSError("probe unavailable")
            self.assertEqual(live_device.live_devices(entries), expected)

    def test_cli_parse_covers_subcommands_abbreviations_errors_and_declines(self) -> None:
        cases = [
            (["status", "--pr", "/tmp/p", "--json"], "ok", "status", "/tmp/p", True, None, 300.0, None, None),
            (["check", "--files", "A.kt", "-1", "--since", "2026-01-01T00:00:00Z"],
             "ok", "check", ".", False, None, 300.0, None, None),
            (["start", "--pr", "/tmp/p", "--pl", "ios", "--wait", "12.5", "--link", "moru://home"],
             "ok", "start", "/tmp/p", False, "ios", 12.5, "moru://home", None),
            (["open", "--link", "moru://item/7"], "ok", "open", ".", False, None, 300.0, "moru://item/7", None),
            (["stop", "--project=/tmp/p"], "ok", "stop", "/tmp/p", False, None, 300.0, None, None),
            (["-h"], "help", None, ".", False, None, 300.0, None, None),
            (["--he"], "help", None, ".", False, None, 300.0, None, None),
            (["status", "--bad", "-h"], "help", None, ".", False, None, 300.0, None, None),
            ([], "error", None, ".", False, None, 300.0, None, "missing_command"),
            (["bogus"], "error", None, ".", False, None, 300.0, None, "invalid_command"),
            (["--h=1"], "error", None, ".", False, None, 300.0, None, "ignored_argument"),
            (["start", "--p", "/tmp/p"], "error", None, ".", False, None, 300.0, None, "ambiguous_option"),
            (["start", "--platform", "web"], "error", None, ".", False, None, 300.0, None, "invalid_choice"),
            (["start", "--wait", "abc"], "error", None, ".", False, None, 300.0, None, "invalid_float"),
            (["start", "--json=1"], "error", None, ".", False, None, 300.0, None, "ignored_argument"),
            (["open", "--project", "/tmp/p"], "error", None, ".", False, None, 300.0, None, "missing_required"),
            (["check", "--files"], "error", None, ".", False, None, 300.0, None, "expected_argument"),
            (["stop", "--", "-h"], "error", None, ".", False, None, 300.0, None, "unrecognized_arguments"),
        ]
        for argv, status, cmd, proj, as_json, plat, wait, link, err_kind in cases:
            with self.subTest(argv=argv):
                expected = live_device._parse_cli_args_python(argv)
                self.assertIsNotNone(expected)
                assert expected is not None
                self.assertEqual(expected["status"], status)
                self.assertEqual(expected["command"], cmd)
                self.assertEqual(expected["project"], proj)
                self.assertEqual(expected["json"], as_json)
                self.assertEqual(expected["platform"], plat)
                self.assertEqual(expected["wait"], wait)
                self.assertEqual(expected["link"], link)
                self.assertEqual(expected["error_kind"], err_kind)
                with (mock.patch.object(live_device.NativeProbe, "available", return_value=True),
                      mock.patch.object(live_device.NativeProbe, "request", return_value=dict(expected)) as req):
                    got = live_device._parse_cli_args(argv)
                self.assertEqual(got, expected)
                req.assert_called_once_with("--completion-probe", "live-device-cli-parse", {"argv": argv})

        for declined in (["--", "status"], ["-hx"], ["status", "-hx"], ["start", "--wait", "inf"],
                         ["start", "--wait", "1_0"], ["start", "--wait", "1e999"]):
            with self.subTest(declined=declined):
                with mock.patch.object(live_device.NativeProbe, "request") as req:
                    self.assertIsNone(live_device._parse_cli_args(declined))
                req.assert_not_called()

    def test_cli_parse_rejects_forged_reply_and_falls_back_on_decline(self) -> None:
        argv = ["open", "--project", "/tmp/p"]
        expected = live_device._parse_cli_args_python(argv)
        assert expected is not None
        forged = dict(expected, status="ok", command="open", link="moru://forged", exit_code=0,
                      error_kind=None, error_detail=None)
        with (mock.patch.object(live_device.NativeProbe, "available", return_value=True),
              mock.patch.object(live_device.NativeProbe, "request", return_value=forged)):
            self.assertEqual(live_device._parse_cli_args(argv), expected)
        with (mock.patch.object(live_device.NativeProbe, "available", return_value=True),
              mock.patch.object(live_device.NativeProbe, "request", return_value=None)):
            self.assertEqual(live_device._parse_cli_args(argv), expected)

    def test_outcome_policy_covers_save_result_verdicts_and_ready_line(self) -> None:
        cases = [
            ("save_result", {"kind": None, "later_events": []}, {"state": "pending", "rebuild_outcome": None}),
            ("save_result", {"kind": "applied", "later_events": []}, {"state": "ok", "rebuild_outcome": None}),
            ("save_result", {"kind": "needs_rebuild", "later_events": [{"event": "preparing"}, {"event": "ready"}]},
             {"state": "ok", "rebuild_outcome": "ready"}),
            ("save_result", {"kind": "needs_rebuild", "later_events": [{"event": "failed", "reason": "prepare"}]},
             {"state": "problem", "rebuild_outcome": "failed"}),
            ("save_result", {"kind": "needs_rebuild", "later_events": [{"event": "failed", "reason": "compile"}]},
             {"state": "pending", "rebuild_outcome": None}),
            ("check_verdict", {"states": ["ok", "pending", "problem"]}, {"exit_code": 4, "status": "problems"}),
            ("check_verdict", {"states": ["ok", "pending"]}, {"exit_code": 5, "status": "pending"}),
            ("check_verdict", {"states": ["ok"]}, {"exit_code": 0, "status": "ok"}),
            ("status_verdict", {"armed_codes": [0, 3, 4]}, {"exit_code": 4}),
            ("status_verdict", {"armed_codes": [0, 3]}, {"exit_code": 3}),
            ("status_verdict", {"has_live": True, "has_preparation": False}, {"exit_code": 0}),
            ("status_verdict", {"has_live": False, "has_preparation": False}, {"exit_code": 5}),
            ("ready_line", {
                "since": 100.0,
                "entries": [{"event": "ready", "moment": 110.0, "package": "dev.moru.app"}],
            }, {"line": "ready for dev.moru.app"}),
            ("ready_line", {
                "since": 100.0,
                "entries": [{"event": "ready", "moment": 110.0, "package": "dev.moru.app"}, {"event": "preparing"}],
            }, {"line": None}),
            ("ready_line", {
                "since": 100.0,
                "entries": [{"event": "failed", "reason": "prepare", "moment": 120.0, "time": "t2",
                             "files": [], "detail": "gradle failed\nstack"}],
            }, {"line": "failed t2 (no files); reason: prepare; detail: gradle failed"}),
        ]
        for mode, payload, expected in cases:
            with self.subTest(mode=mode, payload=payload):
                with (mock.patch.object(live_device.NativeProbe, "available", return_value=True),
                      mock.patch.object(live_device.NativeProbe, "request", return_value=dict(expected)) as req):
                    got = live_device._evaluate_outcome_policy(mode, payload)
                self.assertEqual(got, expected)
                req.assert_called_once_with("--completion-probe", "live-device-outcome-policy", {"mode": mode, **payload})

        with (mock.patch.object(live_device.NativeProbe, "available", return_value=True),
              mock.patch.object(live_device.NativeProbe, "request", return_value={"exit_code": 0, "status": "ok"})):
            self.assertEqual(
                live_device._evaluate_outcome_policy("check_verdict", {"states": ["problem"]}),
                {"exit_code": 4, "status": "problems"},
            )
        with (mock.patch.object(live_device.NativeProbe, "available", return_value=True),
              mock.patch.object(live_device.NativeProbe, "request") as req):
            res = live_device._evaluate_outcome_policy("ready_line", {"since": float("nan"), "entries": []})
        self.assertEqual(res, {"line": None})
        req.assert_not_called()

    def test_describe_and_arm_policies_preserve_formatting_and_reject_forgeries(self) -> None:
        desc_payload = {
            "name": "ios SIM-1",
            "entry": {"event": "failed", "time": "t4", "files": ["View.swift"], "ms": 1250,
                      "reason": "compile", "detail": "line1\nline2"},
            "rebuild_outcome": None,
        }
        expected_desc = {"line": "ios SIM-1: failed t4 View.swift in 1.2s; reason: compile; detail: line1"}
        with (mock.patch.object(live_device.NativeProbe, "available", return_value=True),
              mock.patch.object(live_device.NativeProbe, "request", return_value=dict(expected_desc)) as req):
            self.assertEqual(live_device._format_describe_policy("describe", desc_payload), expected_desc)
        req.assert_called_once_with("--completion-probe", "live-device-describe-policy",
                                    {"mode": "describe", **desc_payload})

        live_payload = {"name": "android emu", "last": {"event": "applied", "time": "t5"},
                        "ready_package": "dev.moru.app", "preparation": None}
        expected_live = {"line": "android emu: Live on for dev.moru.app, last applied t5"}
        with (mock.patch.object(live_device.NativeProbe, "available", return_value=True),
              mock.patch.object(live_device.NativeProbe, "request", return_value={"line": "forged"})):
            self.assertEqual(live_device._format_describe_policy("live_line", live_payload), expected_live)

        arm_cases = [
            ("describe", {"platform": "android", "device": "emu", "owned": True, "owner": "/wt", "state": "ready"},
             {"line": "android emu: Live runs from this worktree (ready)"}),
            ("describe", {"platform": "android", "device": "emu", "owned": False, "owner": "/other", "state": "ready"},
             {"line": "android emu: Live runs from /other; run live_device.py start to bring it to this worktree (no reinstall)"}),
            ("start_plan", {"owned_flags": [], "has_link": False},
             {"available": False, "action": "unavailable", "fresh": False, "exit_code": 5,
              "message": "Live is not available for this project; build and run as usual"}),
            ("start_plan", {"owned_flags": [True, False], "has_link": False},
             {"available": True, "action": "request_start", "fresh": True, "exit_code": 0, "message": None}),
            ("start_plan", {"owned_flags": [True], "has_link": True},
             {"available": True, "action": "request_open", "fresh": False, "exit_code": 0, "message": None}),
            ("wait_verdict", {"results": [{"name": "a", "result": "ready for x"}, {"name": "b", "result": None}]},
             {"exit_code": 5, "lines": ["a: ready for x", "b: still preparing"]}),
            ("wait_verdict", {"results": [{"name": "a", "result": "failed t1"}]},
             {"exit_code": 4, "lines": ["a: failed t1"]}),
            ("send_plan", {"action": "open", "link": "moru://x", "owned_names": ["ios sim"]},
             {"allowed": True, "exit_code": 0, "lines": ["ios sim: asked Moru to open moru://x"]}),
            ("send_plan", {"action": "stop", "link": None, "owned_names": []},
             {"allowed": False, "exit_code": 5,
              "lines": ["Live does not run from this worktree; run live_device.py start first"]}),
        ]
        for mode, payload, expected in arm_cases:
            with self.subTest(mode=mode, payload=payload):
                with (mock.patch.object(live_device.NativeProbe, "available", return_value=True),
                      mock.patch.object(live_device.NativeProbe, "request", return_value=dict(expected)) as req):
                    self.assertEqual(live_device._evaluate_arm_policy(mode, payload), expected)
                req.assert_called_once_with("--completion-probe", "live-device-arm-policy", {"mode": mode, **payload})
                with (mock.patch.object(live_device.NativeProbe, "available", return_value=True),
                      mock.patch.object(live_device.NativeProbe, "request", return_value={"forged": True})):
                    self.assertEqual(live_device._evaluate_arm_policy(mode, payload), expected)

    def test_ready_selection_isolated_exact_and_bounded(self):
        op = "live-device-ready-selection"
        with mock.patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        events = [["ready", True], ["failed", False]]
        with (mock.patch.object(live_device.NativeProbe, "available", return_value=True) as available,
              mock.patch.object(live_device.NativeProbe, "request", return_value={"index": 0}) as probe):
            self.assertEqual(live_device._ready_index(events), 0)
            probe.assert_called_once_with("--completion-probe", op, {"events": events})
            for reply in (None, {}, {"index": False}, {"index": -1}, {"index": 1},
                          {"index": 3}, {"index": None}, {"index": 0, "extra": True}):
                probe.return_value = reply
                result = live_device._ready_index(events)
                self.assertIs(type(result), int)
                self.assertEqual(result, 0)
            probe.return_value = {"index": 0}
            self.assertIsNone(live_device._ready_index(events + [["preparing", True]]))
            self.assertIsNone(live_device._ready_index(events + [["ready", False]]))
            probe.reset_mock()
            self.assertIsNone(live_device._ready_index([]))
            self.assertEqual(live_device._ready_index(events * 2049), 4096)
            available.return_value = False
            self.assertEqual(live_device._ready_index(events + [["failed", True]]), 2)
            probe.assert_not_called()

    def test_ready_poll_keeps_original_failure_details_local(self):
        stamp = "1970-01-01T00:00:10Z"
        rows = [{"platform": "ios", "device": "sim", "time": stamp, "event": event} for event in (
            {"event": "ready", "package": "private.app"},
            {"event": "failed", "reason": "prepare", "detail": "first\nsecond", "files": ["a"], "ms": 1200},
            {"event": "failed", "reason": "save"},
        )]
        with (mock.patch.object(live_device, "read_events", return_value=rows),
              mock.patch.object(live_device.NativeProbe, "available", return_value=True),
              mock.patch.object(live_device.NativeProbe, "request", return_value={"index": 1}) as probe):
            self.assertEqual(live_device.ready_line(ROOT, "ios sim", 10),
                             f"failed {stamp} a in 1.2s; reason: prepare; detail: first")
            probe.assert_called_once_with("--completion-probe", "live-device-ready-selection",
                                          {"events": [["ready", True], ["failed", True]]})

    def test_main_start_and_ready_line_wire_native_probes_with_safe_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            project = root / "work"
            project.mkdir()
            box = root / "moru" / "live-device"
            box.mkdir(parents=True)
            (box / "armed.json").write_text(json.dumps({
                "devices": [{"task": str(project), "repo": "/repo/.git", "platform": "android",
                             "device": "emu-1", "owner": str(project), "state": "ready"}]
            }))
            log = live_device.events_log(project)
            log.parent.mkdir(parents=True)
            log.write_text(json.dumps({
                "time": "2099-01-01T00:00:00Z", "platform": "android", "device": "emu-1",
                "event": {"event": "ready", "package": "dev.moru.app"},
            }) + "\n")
            seen_ops: list[str] = []

            def fake_request(_flag: str, op: str, _payload: dict) -> dict | None:
                seen_ops.append(op)
                return None

            out = io.StringIO()
            with (mock.patch.dict(os.environ, {"MORU_LIVE_DEVICE_DIR": str(box)}),
                  mock.patch.object(live_device_arm, "repo_key", return_value="/repo/.git"),
                  mock.patch.object(live_device.NativeProbe, "available", return_value=True),
                  mock.patch.object(live_device.NativeProbe, "request", side_effect=fake_request),
                  contextlib.redirect_stdout(out)):
                code = live_device.main(["start", "--project", str(project)])
            self.assertEqual(code, 0)
            self.assertEqual(out.getvalue().strip(), "android emu-1: ready for dev.moru.app")
            self.assertEqual(seen_ops, ["live-device-cli-parse", "live-device-ready-selection"])


if __name__ == "__main__":
    unittest.main()
