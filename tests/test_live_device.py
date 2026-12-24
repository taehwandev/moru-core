"""live_device.py tells an agent whether Android/iOS Live runs and whether its save reached the app.

The costly mistakes are calling a failed save done, missing that Live is on
(and rebuilding the app under it), and reading a stale result from before the
save. Each rule is tested through the CLI entry point on a hand-written log.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import live_device  # noqa: E402


class LiveDeviceTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.project = Path(directory.name).resolve()
        armed = patch.object(live_device.live_device_arm, "armed_devices", return_value=[])
        self.addCleanup(armed.stop)
        armed.start()

    def log(self, platform: str, device: str, time: str, event: dict) -> None:
        path = live_device.events_log(self.project)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as handle:
            handle.write(json.dumps({"time": time, "platform": platform, "device": device, "event": event}) + "\n")

    def run_cli(self, *args: str) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = live_device.main([args[0], "--project", str(self.project), *args[1:]])
        return code, output.getvalue().strip()

    def start_both(self) -> None:
        self.log("android", "emulator-5554", "2026-10-16T01:00:00Z", {"event": "ready", "package": "dev.moru.market", "pid": 1})
        self.log("ios", "SIM-1", "2026-10-16T01:00:02Z", {"event": "ready", "package": "dev.moru.market", "pid": 2})

    def test_status_is_off_without_a_log_or_after_every_device_stopped(self) -> None:
        self.assertEqual(self.run_cli("status"), (live_device.MISSING_EXIT, "Live is off"))
        self.start_both()
        self.log("android", "emulator-5554", "2026-10-16T01:05:00Z", {"event": "stopped", "reason": "asked"})
        code, output = self.run_cli("status")
        self.assertEqual(code, 0)
        self.assertEqual(output, "ios SIM-1: Live on for dev.moru.market, last ready 2026-10-16T01:00:02Z")
        self.log("ios", "SIM-1", "2026-10-16T01:06:00Z", {"event": "stopped", "reason": "stopped"})
        self.assertEqual(self.run_cli("status")[0], live_device.MISSING_EXIT)

    def test_check_is_ok_only_when_every_live_device_applied_the_saved_files(self) -> None:
        self.start_both()
        self.log("android", "emulator-5554", "2026-10-16T01:01:00Z", {"event": "applied", "files": ["app/src/main/java/Banner.kt"], "ms": 1564})
        code, output = self.run_cli("check", "--files", "Banner.kt", "MoruMarket/Banner.swift")
        self.assertEqual(code, live_device.MISSING_EXIT, "iOS has not answered yet")
        self.assertIn("ios SIM-1: no result yet", output)
        self.log("ios", "SIM-1", "2026-10-16T01:01:01Z", {"event": "applied", "files": ["MoruMarket/Banner.swift"], "ms": 1253})
        code, output = self.run_cli("check", "--files", "Banner.kt", "MoruMarket/Banner.swift")
        self.assertEqual(code, 0)
        self.assertIn("android emulator-5554: applied 2026-10-16T01:01:00Z app/src/main/java/Banner.kt in 1.6s", output)

    def test_a_compile_error_or_a_failed_rebuild_is_a_problem_but_a_rebuild_is_not(self) -> None:
        self.start_both()
        self.log("ios", "SIM-1", "2026-10-16T01:02:00Z", {"event": "failed", "files": ["Card.swift"], "reason": "compile",
                                                          "detail": "Card.swift:11:30: error: no member 'nam'\nmore"})
        self.log("android", "emulator-5554", "2026-10-16T01:02:00Z", {"event": "needs_rebuild", "files": ["res/values/strings.xml"], "reason": "resources"})
        code, output = self.run_cli("check")
        self.assertEqual(code, live_device.PROBLEM_EXIT)
        self.assertIn("detail: Card.swift:11:30: error: no member 'nam'", output)
        self.assertIn("rebuilding and relaunching by itself", output)
        code, output = self.run_cli("check", "--files", "strings.xml", "--json")
        self.assertEqual(code, live_device.MISSING_EXIT, "the plugin is still rebuilding")
        self.log("android", "emulator-5554", "2026-10-16T01:02:09Z", {"event": "failed", "files": [], "reason": "prepare",
                                                                      "detail": "Gradle failed"})
        code, output = self.run_cli("check", "--files", "strings.xml")
        self.assertEqual(code, live_device.PROBLEM_EXIT)
        self.assertIn("reason: prepare; detail: Gradle failed", output)
        self.log("android", "emulator-5554", "2026-10-16T01:02:30Z", {"event": "ready", "package": "dev.moru.market", "pid": 4})
        self.log("ios", "SIM-1", "2026-10-16T01:03:00Z", {"event": "needs_rebuild", "files": ["Card.swift"], "reason": "storage"})
        self.log("ios", "SIM-1", "2026-10-16T01:03:05Z", {"event": "ready", "package": "dev.moru.market", "pid": 3})
        code, output = self.run_cli("check", "--files", "Card.swift")
        self.assertEqual(code, live_device.MISSING_EXIT, "Android never saw Card.swift")
        self.assertIn("rebuilt and relaunched", output)

    def test_since_ignores_results_from_before_the_save_and_applying_is_pending(self) -> None:
        self.start_both()
        for device, platform in (("emulator-5554", "android"), ("SIM-1", "ios")):
            self.log(platform, device, "2026-10-16T01:01:00Z", {"event": "applied", "files": ["Price.kt", "Price.swift"]})
        self.assertEqual(self.run_cli("check", "--since", "2026-10-16T01:02:00Z")[0], live_device.MISSING_EXIT)
        self.log("ios", "SIM-1", "2026-10-16T01:02:01Z", {"event": "applying", "files": ["Price.swift"]})
        code, output = self.run_cli("check", "--files", "Price.swift", "--json")
        self.assertEqual(code, live_device.MISSING_EXIT)
        self.assertEqual(json.loads(output)["devices"]["ios SIM-1"]["state"], "pending")

    def test_status_native_snapshot_preserves_order_rows_and_preparation_exit(self) -> None:
        self.start_both()
        self.log("android", "emulator-5554", "2026-10-16T01:01:00Z", {"event": "applied"})
        self.log("ios", "SIM-1", "2026-10-16T01:01:01Z", {"event": "failed", "reason": "prepare"})
        self.log("ios", "SIM-2", "2026-10-16T01:01:02Z", {"event": "stopped"})
        android_ready, ios_ready, android_applied, ios_failed, _ = (
            live_device.events_log(self.project).read_text().splitlines()
        )
        projection = {"devices": [
            [android_applied, android_ready, None], [ios_failed, ios_ready, ios_failed],
        ]}
        for options in ((), ("--json",)):
            with self.subTest(options=options):
                with patch.object(live_device.NativeProbe, "available", return_value=False):
                    expected = self.run_cli("status", *options)
                with (patch.object(live_device.NativeProbe, "available", return_value=True),
                      patch.object(live_device.NativeProbe, "request", return_value=projection) as probe,
                      patch.object(live_device, "read_events",
                                   side_effect=AssertionError("unexpected Python read"))):
                    self.assertEqual(self.run_cli("status", *options), expected)
                    probe.assert_called_once_with("--completion-probe", "live-device-status-snapshot", {
                    "project": str(self.project),
                })
                with (patch.object(live_device.NativeProbe, "available", return_value=True),
                      patch.object(live_device.NativeProbe, "request", return_value={"devices": [[9, None, None]]})):
                    self.assertEqual(self.run_cli("status", *options), expected)
                self.assertEqual(expected[0], live_device.PROBLEM_EXIT)

    def test_armed_status_projects_once_in_armed_order_and_respects_owners(self) -> None:
        self.start_both()
        self.log("android", "emulator-5554", "t3", {"event": "applied"})
        self.log("ios", "SIM-1", "t4", {"event": "failed", "reason": "prepare", "detail": "build\nignored"})
        self.log("ios", "SIM-2", "t5", {"event": "preparing"})
        android, ios, applied, failed, foreign = live_device.events_log(self.project).read_text().splitlines()
        reply = {"devices": [[applied, android, None], [failed, ios, failed], [foreign, None, foreign]]}
        other = str(self.project / "other")
        armed = [
            {"platform": "ios", "device": "SIM-2", "owner": other},
            {"platform": "ios", "device": "SIM-1", "owner": str(self.project)},
            {"platform": "android", "device": "emulator-5554", "owner": str(self.project)},
        ]
        with patch.object(live_device.live_device_arm, "armed_devices", return_value=armed):
            with patch.object(live_device.NativeProbe, "available", return_value=False):
                expected = self.run_cli("status")
            self.assertEqual(expected[0], live_device.PROBLEM_EXIT)
            self.assertEqual(expected[1].splitlines(), [
                f"ios SIM-2: Live runs from {other}; run live_device.py start to bring it to this worktree (no reinstall)",
                "ios SIM-1: failed t4 (no files); reason: prepare; detail: build",
                "android emulator-5554: Live on for dev.moru.market, last applied t3",
            ])
            with (patch.object(live_device.NativeProbe, "available", return_value=True),
                  patch.object(live_device.NativeProbe, "request", return_value=reply) as probe,
                  patch.object(live_device, "read_events", side_effect=AssertionError("unexpected Python read"))):
                self.assertEqual(self.run_cli("status"), expected)
                probe.assert_called_once_with("--completion-probe", "live-device-status-snapshot",
                                              {"project": str(self.project)})
                armed[:] = armed[:1]
                self.assertEqual(self.run_cli("status"), (live_device.ARMED_EXIT, expected[1].splitlines()[0]))
                self.assertEqual(probe.call_count, 1)
                code, output = self.run_cli("status", "--json")
                self.assertEqual(code, live_device.PROBLEM_EXIT)
                self.assertEqual(list(json.loads(output)), ["android emulator-5554", "ios SIM-1", "ios SIM-2"])

    def test_armed_status_bad_or_foreign_snapshot_falls_back_to_log(self) -> None:
        self.start_both()
        self.log("android", "emulator-5554", "t3", {"event": "preparing"})
        android, ios, preparing = live_device.events_log(self.project).read_text().splitlines()
        armed = [{"platform": "android", "device": "emulator-5554", "owner": str(self.project)}]
        with (patch.object(live_device.live_device_arm, "armed_devices", return_value=armed),
              patch.object(live_device.NativeProbe, "available", return_value=True)):
            for reply in (None, [], {"project": "/other", "devices": []},
                          {"devices": [[preparing, ios, preparing]]},
                          {"devices": [[android, android, preparing]]},
                          {"devices": [[preparing, android, None]]},
                          {"devices": [[android, android, "null"]]},
                          {"devices": [[preparing, android, "{"]]}):
                with (self.subTest(reply=reply), patch.object(live_device.NativeProbe, "request", return_value=reply),
                      patch.object(live_device, "read_events", wraps=live_device.read_events) as read):
                    self.assertEqual(self.run_cli("status"), (
                        live_device.PROBLEM_EXIT, "android emulator-5554: preparing t3 (no files)"))
                    read.assert_called_once_with(self.project)
            with patch.object(live_device.NativeProbe, "request", side_effect=OSError("probe unavailable")):
                self.assertEqual(self.run_cli("status")[0], live_device.PROBLEM_EXIT)

    def test_armed_check_reuses_empty_log_but_observes_new_events(self) -> None:
        armed = [{"platform": "ios", "device": "SIM-1", "owner": str(self.project), "state": "armed"}]
        path = live_device.events_log(self.project)
        with (patch.object(live_device.live_device_arm, "armed_devices", return_value=armed),
              patch.object(live_device.NativeProbe, "available", return_value=True),
              patch.object(live_device.NativeProbe, "request") as probe):
            for empty in (False, True):
                if empty:
                    path.parent.mkdir(parents=True)
                    path.touch()
                with patch.object(live_device, "read_events", wraps=live_device.read_events) as read:
                    self.assertEqual(self.run_cli("check"), (
                        live_device.ARMED_EXIT, "ios SIM-1: Live runs from this worktree (armed)"))
                    read.assert_called_once_with(self.project)
            probe.assert_not_called()

        def append_before_answer(project):
            self.log("ios", "SIM-1", "t1", {"event": "failed", "reason": "prepare"})
            return armed

        with (patch.object(live_device.live_device_arm, "armed_devices", side_effect=append_before_answer),
              patch.object(live_device.NativeProbe, "available", return_value=False)):
            self.assertEqual(self.run_cli("check"), (
                live_device.PROBLEM_EXIT, "ios SIM-1: failed t1 (no files); reason: prepare"))

    def test_status_never_launches_a_probe_for_missing_or_empty_event_log(self) -> None:
        with (patch.object(live_device.NativeProbe, "available", return_value=True),
              patch.object(live_device.NativeProbe, "request") as probe):
            self.assertEqual(self.run_cli("status"), (live_device.MISSING_EXIT, "Live is off"))
            path = live_device.events_log(self.project)
            path.parent.mkdir(parents=True)
            path.touch()
            self.assertEqual(self.run_cli("status"), (live_device.MISSING_EXIT, "Live is off"))
        probe.assert_not_called()

    def test_check_native_selection_preserves_time_cutoff_and_python_rebuild_outcome(self) -> None:
        self.start_both()
        self.log("android", "emulator-5554", "2026-10-16T01:02:00Z",
                 {"event": "needs_rebuild", "files": ["/app/Price.kt/"]})
        self.log("android", "emulator-5554", "2026-10-16T01:02:01Z", {"event": "ready"})
        self.log("android", "emulator-5554", "2026-10-16T01:02:02Z",
                 {"event": "failed", "files": ["LowPrice.kt"], "reason": "compile"})
        self.log("ios", "SIM-1", "2026-10-16T01:03:00Z", {"event": "applied", "files": ["Price.kt"]})
        self.log("ios", "SIM-1", "bad time", {"event": "unchanged", "files": ["Other.kt"]})
        args = ("check", "--files", "Price.kt", "--since", "2026-10-16T01:02:00Z")
        with patch.object(live_device.NativeProbe, "request", return_value=None):
            expected = self.run_cli(*args)
        with (patch.object(live_device.NativeProbe, "request",
                           return_value={"indices": [[None, 1], [None, None]]}) as probe,
              patch.object(live_device, "result_for", side_effect=AssertionError("unexpected Python scan"))):
            self.assertEqual(self.run_cli(*args), expected)
        probe.assert_called_once_with("--completion-probe", "live-device-check-selection", {
            "files": ["Price.kt"], "since": live_device._since_epoch(args[-1]),
            "prepare_failed": [[False] * 4, [False] * 3],
            "groups": [
                [("ready", live_device._since_epoch("2026-10-16T01:00:00Z"), []),
                 ("needs_rebuild", live_device._since_epoch("2026-10-16T01:02:00Z"), ["/app/Price.kt/"]),
                 ("ready", live_device._since_epoch("2026-10-16T01:02:01Z"), []),
                 ("failed", live_device._since_epoch("2026-10-16T01:02:02Z"), ["LowPrice.kt"])],
                [("ready", live_device._since_epoch("2026-10-16T01:00:02Z"), []),
                 ("applied", live_device._since_epoch("2026-10-16T01:03:00Z"), ["Price.kt"]),
                 ("unchanged", None, ["Other.kt"])],
            ],
        })
        for reply in ([[1], [None]], [[None, True], [None, None]], [[None, 1], [None, 1]],
                      [[None, 3], [None, None]], [[None, None], [None, None]]):
            with self.subTest(reply=reply), patch.object(live_device.NativeProbe, "request",
                                                        return_value={"indices": reply}):
                self.assertEqual(self.run_cli(*args), expected)
        self.assertEqual(expected[0], live_device.MISSING_EXIT)
        self.assertIn("rebuilt and relaunched", expected[1])
        self.assertIn("ios SIM-1: no result yet", expected[1])

    def test_check_pairs_bind_preparation_and_latest_save_to_each_device(self) -> None:
        self.start_both()
        self.log("android", "emulator-5554", "2026-10-16T01:01:00Z", {"event": "failed", "reason": "prepare"})
        self.log("ios", "SIM-1", "2026-10-16T01:01:00Z", {"event": "preparing"})
        self.log("ios", "SIM-1", "2026-10-16T01:01:30Z", {"event": "ready"})
        for platform, device in (("android", "emulator-5554"), ("ios", "SIM-1")):
            self.log(platform, device, "2026-10-16T01:02:00Z", {"event": "applied", "files": ["Price.kt"]})
        self.log("ios", "SIM-1", "2026-10-16T01:03:00Z",
                 {"event": "failed", "reason": "compile", "files": ["Price.kt"]})
        args = ("check", "--files", "Price.kt", "--since", "2026-10-16T01:02:00Z", "--json")
        with patch.object(live_device.NativeProbe, "request", return_value=None):
            expected = self.run_cli(*args)
        self.assertEqual(expected[0], live_device.PROBLEM_EXIT)
        devices = json.loads(expected[1])["devices"]
        self.assertEqual(devices["android emulator-5554"]["entry"]["event"]["reason"], "prepare")
        self.assertEqual(devices["ios SIM-1"]["entry"]["event"]["reason"], "compile")
        with (patch.object(live_device.NativeProbe, "request",
                           return_value={"indices": [[1, None], [None, 4]]}) as probe,
              patch.object(live_device, "result_for", side_effect=AssertionError("unexpected fallback"))):
            self.assertEqual(self.run_cli(*args), expected)
            self.assertEqual(probe.call_args.args[2]["prepare_failed"],
                             [[False, True, False], [False] * 5])
        for reply in ({"indices": [[None, 2], [None, 4]]}, {"indices": [[1, 2], [None, 4]]},
                      {"indices": [[1, None], [None, 3]]}, {"indices": [[1, None], [1, None]]},
                      {"indices": [[0, None], [None, 4]]}, {"indices": [[1, None]]}, ["indices"]):
            with self.subTest(reply=reply), patch.object(live_device.NativeProbe, "request", return_value=reply):
                self.assertEqual(self.run_cli(*args), expected)

    def test_malformed_lines_are_skipped(self) -> None:
        self.start_both()
        with live_device.events_log(self.project).open("a") as handle:
            handle.write("not json\n{\"event\": 3}\n")
        self.assertEqual(self.run_cli("status")[0], 0)

    def test_prepare_failure_reports_problem_without_claiming_live_is_running(self) -> None:
        self.log("android", "DEVICE-1", "2026-10-16T04:26:19Z", {"event": "preparing", "step": "build"})
        self.log("android", "DEVICE-1", "2026-10-16T04:26:25Z", {
            "event": "failed", "files": [], "reason": "prepare",
            "detail": "Cannot locate tasks that match ':app:installDebug': installDebug is ambiguous.",
        })
        for command in ("status", "check"):
            with self.subTest(command=command):
                arguments = ["--files", "Tabs.kt"] if command == "check" else []
                code, output = self.run_cli(command, *arguments)
                self.assertEqual(code, live_device.PROBLEM_EXIT)
                self.assertIn("installDebug is ambiguous", output)
                self.assertNotIn("Live on", output)
                self.assertNotIn("waits for Rebuild", output)
                code, output = self.run_cli(command, "--json")
                self.assertEqual(code, live_device.PROBLEM_EXIT)
                self.assertIn("prepare", output)

    def test_preparing_is_not_ready_and_stop_clears_preparation_failure(self) -> None:
        self.log("android", "DEVICE-1", "2026-10-16T04:26:19Z", {"event": "preparing", "step": "build"})
        self.assertEqual(self.run_cli("status")[0], live_device.PROBLEM_EXIT)
        self.assertNotIn("Live on", self.run_cli("status")[1])
        self.log("android", "DEVICE-1", "2026-10-16T04:26:25Z", {"event": "failed", "reason": "prepare"})
        self.log("android", "DEVICE-1", "2026-10-16T04:27:00Z", {"event": "stopped"})
        self.assertEqual(self.run_cli("status"), (live_device.MISSING_EXIT, "Live is off"))

    def test_ready_recovers_preparation_and_mixed_device_failure_still_blocks_success(self) -> None:
        self.start_both()
        self.log("android", "emulator-5554", "2026-10-16T04:26:19Z", {"event": "preparing", "step": "build"})
        self.log("android", "emulator-5554", "2026-10-16T04:26:25Z", {"event": "failed", "reason": "prepare"})
        self.assertEqual(self.run_cli("status")[0], live_device.PROBLEM_EXIT)
        self.assertEqual(self.run_cli("check")[0], live_device.PROBLEM_EXIT)
        self.log("android", "emulator-5554", "2026-10-16T04:27:00Z", {"event": "ready", "package": "dev.moru.market"})
        self.assertEqual(self.run_cli("status")[0], 0)


if __name__ == "__main__":
    unittest.main()
