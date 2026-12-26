from __future__ import annotations

import io
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "figma-handoff"))

import live_smoke
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS


class FigmaLiveSmokePolicyNativeTests(unittest.TestCase):
    def test_frame_environment(self):
        from support.native_probe_transport import _process_environment
        with patch.dict(os.environ, {"HOME": "/fixture", "FIGMA_TOKEN": "fixture"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", "figma-smoke-receipt"),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
            self.assertEqual(_process_environment("--completion-probe", "figma-smoke-frame-list"),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})

    def test_sample_receipt_exact_dispatch_and_fallback(self):
        names = ["frames/a.png"]
        missing = live_smoke._MISSING_SVG
        receipt = dict(frames=names, failures=[missing, "private"], sample="(1, 2)", svg_count=0, png_count=1)
        with (patch.object(live_smoke, "_frame_probe", return_value=receipt),
              patch.object(NativeProbe, "available", return_value=True)):
            for reply in ({"valid": True}, None, OSError(), {"valid": False}, {"valid": 0}):
                with patch.object(NativeProbe, "request", side_effect=[reply]) as request:
                    self.assertIs(live_smoke._discovered_frames({}, ROOT, 1, False), receipt)
                    request.assert_called_once_with("--completion-probe", "figma-smoke-receipt", {
                        "frames": names, "sample": "(1, 2)", "quick": False,
                        "svg_count": 0, "missing_svg_count": 1,
                    })
            with patch.object(NativeProbe, "available", return_value=False), patch.object(NativeProbe, "request") as request:
                self.assertIs(live_smoke._discovered_frames({}, ROOT, 1, False), receipt)
                request.assert_not_called()

    def test_forged_sample_admission(self):
        missing = live_smoke._MISSING_SVG
        base = dict(frames=["frames/a.png"], failures=[missing], sample="(1, 2)", svg_count=0, png_count=0)
        for change in (dict(sample="(１, 2)"), dict(sample="(1,2)"), dict(frames=[]),
                       dict(failures=[]), dict(failures=[missing, missing]), dict(svg_count=1),
                       dict(frames=["frames/b.png", "frames/a.png"])):
            with (self.subTest(change=change), patch.object(live_smoke, "_frame_probe", return_value={**base, **change}),
                  patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value={"valid": True})):
                self.assertIsNone(live_smoke._discovered_frames({}, ROOT, 1, False))

    def test_frame_dispatch_and_fallback(self):
        names = ["frames/a.png", "frames/한.png"]
        receipt = dict(frames=names, failures=[], svg_count=1, png_count=0)
        with patch.object(live_smoke, "_frame_probe", return_value=receipt):
            for reply in (None, {"valid": True}, {"valid": False}, {"valid": 0}, {"valid": False, "extra": 1}):
                with (self.subTest(reply=reply), patch.object(NativeProbe, "available", return_value=True),
                      patch.object(NativeProbe, "request", return_value=reply) as req):
                    self.assertIs(live_smoke._discovered_frames({}, ROOT, 1, False), receipt)
                    req.assert_called_once_with("--completion-probe", "figma-smoke-frame-list", {"frames": names})
            with patch.object(NativeProbe, "available", return_value=False), patch.object(NativeProbe, "request") as req:
                self.assertIs(live_smoke._discovered_frames({}, ROOT, 1, False), receipt)
                req.assert_not_called()

    def test_forged_frame_admission_cannot_override_invalid_names(self):
        for names in (["frames/a.png"] * 2, ["frames/b.png", "frames/a.png"],
                      ["frames/../a.png"], ["frames/a\0.png"], ["other/a.png"], ["frames/a.PNG"], [1]):
            receipt = dict(frames=names, failures=[], svg_count=1, png_count=0)
            with (self.subTest(names=names), patch.object(live_smoke, "_frame_probe", return_value=receipt),
                  patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value={"valid": True})):
                self.assertIsNone(live_smoke._discovered_frames({}, ROOT, 1, False))

    def test_isolated_completion_operations_register_figma_live_smoke_policy_ops(self) -> None:
        for op in (
            "figma-smoke-cli-plan",
            "figma-smoke-coverage-policy",
            "figma-smoke-report-policy",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_cli_plan_policy_enforces_skip_url_command_and_rejects_forgeries(self) -> None:
        skip_payload = {
            "url": None, "env_url": None, "scale": 3.0, "token_env": "FIGMA_TOKEN",
            "quick": False, "has_token": False,
            "python_executable": None, "tool_path": None, "tmp_dir": None,
        }
        skip = live_smoke._cli_plan_policy(skip_payload, native=False)
        self.assertEqual(skip["action"], "skip")
        self.assertEqual(skip["exit_code"], 0)
        self.assertIn("FIGMA_TOKEN", skip["stdout_line"])

        missing_url = live_smoke._cli_plan_policy({**skip_payload, "has_token": True}, native=False)
        self.assertEqual(missing_url["action"], "error")
        self.assertEqual(missing_url["exit_code"], 2)

        run_payload = {
            "url": None, "env_url": "https://www.figma.com/design/FILE/Demo?node-id=1-2",
            "scale": 1.25, "token_env": "MOCK_TOKEN", "quick": False, "has_token": True,
            "python_executable": "/usr/bin/python3",
            "tool_path": "/repo/figma-handoff.py",
            "tmp_dir": "/tmp/figma-smoke-1",
        }
        expected_run = live_smoke._cli_plan_policy(run_payload, native=False)
        self.assertEqual(expected_run["action"], "run")
        self.assertIn("--export-assets", expected_run["command"])
        self.assertNotIn("secret", " ".join(expected_run["command"]))

        quick_run = live_smoke._cli_plan_policy({**run_payload, "quick": True}, native=False)
        self.assertNotIn("--export-assets", quick_run["command"])

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected_run) as req,
        ):
            self.assertEqual(live_smoke._cli_plan_policy(run_payload), expected_run)
            req.assert_called_once_with("--completion-probe", "figma-smoke-cli-plan", run_payload)

        forged = {**skip, "action": "run", "command": ["evil"]}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged),
        ):
            self.assertEqual(live_smoke._cli_plan_policy(skip_payload), skip)

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=None),
        ):
            self.assertEqual(live_smoke._cli_plan_policy(run_payload), expected_run)

    def test_coverage_policy_enforces_layout_image_fill_svg_and_fallback(self) -> None:
        failing_payload = {
            "screens": 2, "layout_total": 0, "quick": False,
            "image_fill_total": 4, "image_fill_with_path": 3,
            "min_pct": 100, "svg_count": 0,
        }
        expected = live_smoke._coverage_policy(failing_payload, native=False)
        self.assertFalse(expected["ready"])
        self.assertEqual(expected["image_fill_pct"], 75)
        self.assertEqual(
            expected["all_failures"],
            [
                "no vector SVG assets exported (asset split broken?)",
                "layout coverage is empty for a non-empty handoff",
                "image-fill recovery 3/4 (75%) < 100%",
            ],
        )

        quick_ok = live_smoke._coverage_policy(
            {**failing_payload, "layout_total": 3, "quick": True}, native=False
        )
        self.assertTrue(quick_ok["ready"])
        self.assertEqual(quick_ok["all_failures"], [])

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={**expected, "ready": True}),
        ):
            self.assertEqual(live_smoke._coverage_policy(failing_payload), expected)

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=None),
        ):
            self.assertEqual(live_smoke._coverage_policy(failing_payload), expected)

    def test_report_policy_projects_tails_summary_finish_and_inspect_args(self) -> None:
        tail_payload = {"stdout": "  " + ("a" * 700) + " ", "stderr": "\n" + ("e" * 900), "returncode": 1}
        tail = live_smoke._report_policy("extractor_tail", tail_payload, native=False)
        self.assertTrue(tail["failed"])
        self.assertEqual(tail["exit_code"], 1)
        self.assertEqual(len(tail["stdout_tail"]), 600)
        self.assertEqual(len(tail["stderr_tail"]), 800)
        self.assertEqual(tail["status_line"], "FAIL: tool exited non-zero")

        line = live_smoke._report_policy(
            "summary_line", {"frame_count": 2, "sample": "(10, 20)", "svg_count": 1, "png_count": 3}, native=False
        )
        self.assertEqual(line["line"], "frames=2 (for example: (10, 20)) assets: svg=1 png=3")

        out = io.StringIO()
        self.assertEqual(live_smoke._finish_report([], stream=out), 0)
        self.assertEqual(out.getvalue(), "LIVE SMOKE PASS ✅\n")

        out_fail = io.StringIO()
        self.assertEqual(live_smoke._finish_report(["bad scale"], stream=out_fail), 1)
        self.assertEqual(out_fail.getvalue(), "LIVE SMOKE FAILURES:\n - bad scale\n")

        bad_args = live_smoke._report_policy(
            "inspect_existing_args", {"args": ["relative/smoke", "1", "2.0"]}, native=False
        )
        self.assertFalse(bad_args["valid"])
        self.assertEqual(bad_args["exit_code"], 2)

        ok_args = live_smoke._report_policy(
            "inspect_existing_args", {"args": ["/tmp/smoke", "0", "3.0"]}, native=False
        )
        self.assertTrue(ok_args["valid"])
        self.assertFalse(ok_args["quick"])
        self.assertEqual(ok_args["scale"], 3.0)

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=ok_args) as req,
        ):
            self.assertEqual(
                live_smoke._report_policy("inspect_existing_args", {"args": ["/tmp/smoke", "0", "3.0"]}),
                ok_args,
            )
            req.assert_called_once_with(
                "--completion-probe",
                "figma-smoke-report-policy",
                {"mode": "inspect_existing_args", "args": ["/tmp/smoke", "0", "3.0"]},
            )


if __name__ == "__main__":
    unittest.main()
