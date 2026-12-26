"""Document platform hints are advisory and never transmit request text."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import workflow_platform_inference as hints


class PlatformHintTests(unittest.TestCase):
    def test_fact_parity_and_decline(self):
        cases = [
            ("without changing existing behavior in Android app", "", ["android"], True, False, False, "android"),
            ("fix layout", "macOS project", ["swift"], True, False, False, "swift"),
            ("웹 앱 제외", "", ["web"], True, True, False, None),
            ("maybe Flutter app", "", ["flutter"], True, False, True, None),
            ("Kotlin Multiplatform", "", ["kmp"], False, False, False, None),
            ("iOS app", "Android module", ["android", "ios"], False, False, False, None),
            ("iOS app. never deploy", "", ["ios"], True, False, False, "ios"),
            ("Android app. exclude Android", "", ["android"], True, True, False, None),
        ]
        for request, scope, names, scoped, excluded, uncertain, expected in cases:
            for reply in (None, {"platform": expected}):
                with self.subTest(request=request, reply=reply), patch.object(
                    hints.NativeProbe, "request", return_value=reply
                ) as probe:
                    self.assertEqual(hints.infer_platform(request, scope), expected)
                    probe.assert_called_once_with("--completion-probe", "workflow-platform-hint", {
                        "mentions": names, "scoped": scoped, "excluded": excluded, "uncertain": uncertain,
                    })

    def test_wrong_or_malformed_replies_cannot_override_the_hint(self):
        for reply in ([], {}, {"platform": True}, {"platform": "web"}, {"platform": None},
                      {"platform": "ios", "approval": True}, {"platform": "ios"}):
            with self.subTest(reply=reply), patch.object(hints.NativeProbe, "request", return_value=reply):
                self.assertEqual(hints.infer_platform("iOS app"), "ios")
                self.assertIsNone(hints.infer_platform("not iOS app"))
                self.assertIsNone(hints.infer_platform("Android app and iOS app"))

    def test_no_mentions_skip_transport_and_missing_binary_falls_back(self):
        with patch.object(hints.NativeProbe, "request") as probe:
            self.assertIsNone(hints.infer_platform("fix layout"))
            probe.assert_not_called()
        with patch.object(hints.NativeProbe, "available", return_value=False), patch("subprocess.run") as run:
            self.assertEqual(hints.infer_platform("web project"), "web")
            run.assert_not_called()

    def test_isolated_transport(self):
        output = json.dumps({"schema_version": 1, "result": {"platform": "web"}}).encode()
        with patch.dict(os.environ, {"AMBIENT_CANARY": "test"}, clear=True), patch.object(
            hints.NativeProbe, "available", return_value=True
        ), patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, output, b"")) as run:
            self.assertEqual(hints.infer_platform("private request", "web app"), "web")
        self.assertNotIn("AMBIENT_CANARY", run.call_args.kwargs["env"])
        self.assertEqual(run.call_args.args[0][-2:], ["--completion-probe", "workflow-platform-hint"])
        self.assertEqual(json.loads(run.call_args.kwargs["input"]), {
            "mentions": ["web"], "scoped": True, "excluded": False, "uncertain": False,
        })
