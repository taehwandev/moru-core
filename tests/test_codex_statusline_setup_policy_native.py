from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from support import codex_statusline_setup as statusline
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS, _process_environment


class CodexStatuslineSetupPolicyNativeTests(unittest.TestCase):
    def test_isolated_completion_operations_register_codex_statusline_policy_ops(self) -> None:
        for op in (
            "codex-statusline-append",
            "codex-statusline-insert",
            "codex-statusline-setup-plan",
            "codex-statusline-merge-policy",
            "codex-statusline-cli-report",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_append_plan_exact_layout_without_config_text(self):
        op = "codex-statusline-append"
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})

        def append(body):
            return statusline._append_array_items("[" + body + "]", 0, len(body) + 1, ["x"])

        body = '\n  "한" # private\n'
        expected = '[\n  "한", # private\n  "x"\n]'
        with (patch.object(NativeProbe, "available", return_value=False) as available,
              patch.object(NativeProbe, "request") as request):
            self.assertEqual(append(body), expected)
            request.assert_not_called()
            available.return_value = True
            request.return_value = {"insert": 6, "separator": "\n"}
            self.assertEqual(append(body), expected)
            request.assert_called_once_with("--completion-probe", op, {
                "length": len(body), "last": 5, "comma": False, "multiline": True, "blank": False,
            })
            for reply in (None, {}, {"insert": 6.0, "separator": "\n"}, {"insert": 7, "separator": "\n"},
                          {"insert": 6, "separator": " "}, {"insert": None, "separator": "\n"}):
                request.return_value = reply
                self.assertEqual(append(body), expected)
            request.return_value = None
            self.assertEqual(append(""), '["x"]')
            self.assertEqual(append('"a",'), '["a", "x"]')
            self.assertEqual(append('  "a"\n\n'), '[  "a",\n  "x"\n]')

    def test_insert_plan_isolated_layout_only(self):
        op = "codex-statusline-insert"
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        text = "# 한\n[tui.theme]\n"
        expected = '# 한\ntui.status_line = ["x"]\n[tui.theme]\n'
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request") as request:
            request.return_value = {"offset": 4, "prefix": "tui."}
            self.assertEqual(statusline._insert_status_line(text, ("x",)), expected)
            request.assert_called_once_with("--completion-probe", op, {
                "length": len(text), "first_table": 4, "tui_end": None,
                "nested": True, "conflict": False, "newline": True,
            })
            for reply in (None, {}, {"offset": 6, "prefix": "tui."}, {"offset": 4, "prefix": ""},
                          {"offset": 4.0, "prefix": "tui."}, {"offset": 4, "prefix": "tui.", "extra": 1}):
                request.return_value = reply
                self.assertEqual(statusline._insert_status_line(text, ("x",)), expected)
            request.return_value = {"offset": 0, "prefix": "tui."}
            self.assertIsNone(statusline._insert_status_line("tui = false\n", ("x",)))

    def test_insert_plan_without_native_or_with_custom_defaults(self):
        with patch.object(NativeProbe, "available", return_value=False) as available, \
                patch.object(NativeProbe, "request") as request:
            for text, prefix in (("", "[tui]\n"), ("[tui]", "[tui]\n"),
                                 ("# x\n", "# x\n\n[tui]\n"), ("# x", "# x\n\n[tui]\n")):
                self.assertEqual(statusline._insert_status_line(text, ("x",)), prefix + 'status_line = ["x"]\n')
            available.return_value = True
            with patch.object(statusline, "DEFAULT_STATUS_ITEMS", ("custom",)):
                self.assertIn('"custom"', statusline._merge_text_reference("")[1])
            request.assert_not_called()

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
