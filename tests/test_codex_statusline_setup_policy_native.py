from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from support import codex_statusline_setup as statusline
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS


class CodexStatuslineSetupPolicyNativeTests(unittest.TestCase):
    def test_isolated_completion_operations_register_codex_statusline_policy_ops(self) -> None:
        for op in (
            "codex-statusline-setup-plan",
            "codex-statusline-merge-policy",
            "codex-statusline-cli-report",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_setup_plan_guards_home_delegation_ambiguous_apply_and_forgeries(self) -> None:
        plan_payload = {"home": "/tmp/home", "target": "/tmp/home/.codex/config.toml", "dry_run": True}
        expected_plan = statusline._setup_plan_policy("delegate_home", plan_payload, native=False)
        self.assertEqual(expected_plan, {"delegate": True, "operation": "codex-status-line-plan"})

        self.assertEqual(
            statusline._setup_plan_policy(
                "delegate_home",
                {"home": "/tmp/home", "target": "/tmp/other/config.toml", "dry_run": False},
                native=False,
            ),
            {"delegate": False, "operation": None},
        )
        self.assertEqual(
            statusline._setup_plan_policy(
                "validate_setup_reply",
                {"dry_run": False, "reply": {"status": "would_update"}},
                native=False,
            ),
            {
                "action": "raise_os_error",
                "status": None,
                "error": "native Codex statusline apply outcome could not be determined",
            },
        )
        self.assertEqual(
            statusline._setup_plan_policy(
                "validate_setup_reply",
                {"dry_run": True, "reply": {"status": "installed"}},
                native=False,
            ),
            {"action": "fallback", "status": None, "error": None},
        )

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected_plan) as req,
        ):
            self.assertEqual(statusline._setup_plan_policy("delegate_home", plan_payload), expected_plan)
            req.assert_called_once_with(
                "--completion-probe",
                "codex-statusline-setup-plan",
                {"mode": "delegate_home", **plan_payload},
            )

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"action": "return", "status": "installed", "error": None}),
        ):
            checked = statusline._setup_plan_policy(
                "validate_setup_reply",
                {"dry_run": False, "reply": {"status": "would_update"}},
            )
            self.assertEqual(checked["action"], "raise_os_error")

    def test_merge_policy_rejects_inconsistent_receipts_and_falls_back(self) -> None:
        valid_payload = {
            "original_text": "[tui]\n",
            "reply": {"status": "changed", "text": "[tui]\nstatus_line = []\n"},
        }
        expected_valid = statusline._merge_policy("validate_merge_reply", valid_payload, native=False)
        self.assertEqual(expected_valid, {"valid": True, "status": "changed"})

        for bad_reply in (
            {},
            {"status": "ok", "text": "different"},
            {"status": "changed", "text": "[tui]\n"},
            {"status": "installed", "text": "[tui]\n"},
            {"status": "missing", "text": "[tui]\n", "extra": 1},
        ):
            self.assertFalse(
                statusline._merge_policy(
                    "validate_merge_reply",
                    {"original_text": "[tui]\n", "reply": bad_reply},
                    native=False,
                )["valid"]
            )

        self.assertEqual(
            statusline._merge_policy("write_transition", {"merge_status": "changed", "dry_run": True}, native=False),
            {"should_write": False, "final_status": "would_update"},
        )
        self.assertEqual(
            statusline._merge_policy("write_transition", {"merge_status": "changed", "dry_run": False}, native=False),
            {"should_write": True, "final_status": "installed"},
        )

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=None),
        ):
            self.assertEqual(statusline._merge_policy("validate_merge_reply", valid_payload), expected_valid)

    def test_cli_report_projects_args_and_status_output_even_without_json_global(self) -> None:
        self.assertEqual(
            statusline._cli_report_policy("cli_args", {"args": ["--help"]}, native=False),
            {"action": "help", "exit_code": 0, "stdout": "usage: moru-hook codex-statusline-setup\n", "stderr": None},
        )
        self.assertEqual(
            statusline._cli_report_policy("cli_args", {"args": ["--unknown"]}, native=False)["exit_code"],
            2,
        )
        expected_ok = statusline._cli_report_policy(
            "format_result", {"status": "installed", "target": "/tmp/config.toml"}, native=False
        )
        self.assertEqual(
            expected_ok,
            {"stdout_line": "Codex quota status line: installed (/tmp/config.toml)", "exit_code": 0},
        )
        self.assertEqual(
            statusline._cli_report_policy(
                "format_result", {"status": "missing", "target": "/tmp/config.toml"}, native=False
            )["exit_code"],
            1,
        )

        # Ensure deleting the module `json` global never breaks policy serialization.
        original_json = statusline.json
        del statusline.json
        try:
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=expected_ok),
            ):
                self.assertEqual(
                    statusline._cli_report_policy(
                        "format_result", {"status": "installed", "target": "/tmp/config.toml"}
                    ),
                    expected_ok,
                )
        finally:
            statusline.json = original_json


if __name__ == "__main__":
    unittest.main()
