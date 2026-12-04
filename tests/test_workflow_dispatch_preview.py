from __future__ import annotations

import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from workflow_dispatch_launch import print_dispatch_manifest


class DispatchPreviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest = {
            "work_profile": {
                "work_kind": "implementation",
                "codex_model": "gpt-5.6-terra",
                "reasoning_effort": "medium",
            },
            "handoff_state": {"execution_capsule": {"reusable": True}},
            "authoring_policy": "code authoring allowed",
            "execution_mode": "native",
            "selection_reason": "private selection evidence",
            "native_worker": {"message": "private worker prompt"},
            "codex_exec_argv": ["private command"],
            "codex_exec_command": "private command",
        }

    def render(self, output_format: str = "markdown") -> str:
        captured = io.StringIO()
        with redirect_stdout(captured):
            print_dispatch_manifest(self.manifest, output_format)
        return captured.getvalue()

    def test_native_summary_keeps_worker_arguments_and_selection_in_python(self) -> None:
        with patch("workflow_dispatch_launch.NativeProbe.request", return_value=None) as request:
            expected = self.render()
            request.assert_called_once_with(
                "--completion-probe",
                "dispatch-preview-summary",
                {
                    "work_kind": "implementation",
                    "codex_model": "gpt-5.6-terra",
                    "reasoning_effort": "medium",
                    "authoring_policy": "code authoring allowed",
                    "execution_mode": "native",
                    "reusable": True,
                },
            )
            summary = expected.split("- Selection:", 1)[0].removesuffix("\n")
            request.return_value = {"summary": summary}
            self.assertEqual(expected, self.render())
            request.return_value = {"summary": "native summary"}
            self.assertTrue(self.render().startswith("native summary\n- Selection:"))
            request.return_value = {"summary": []}
            self.assertEqual(expected, self.render())
        self.assertIn('\n\n## Native Worker Arguments\n{\n  "message": "private worker prompt"\n}\n', expected)
        self.assertIn("## Execution Boundary\n", expected)

    def test_custom_model_and_json_preview_keep_existing_local_rendering(self) -> None:
        self.manifest["work_profile"]["codex_model"] = "custom-model"
        with patch("workflow_dispatch_launch.NativeProbe.request") as request:
            self.assertIn("- Codex model: `custom-model`", self.render())
            payload = json.loads(self.render("json"))
            request.assert_not_called()
        self.assertEqual([], payload["codex_exec_argv"])
        self.assertEqual("", payload["codex_exec_command"])
