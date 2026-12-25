from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import agy_statusline
from support import agy_setup, statusline
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS


class AgyStatuslinePolicyNativeTests(unittest.TestCase):
    def test_isolated_completion_operations_register_agy_statusline_policy_ops(self) -> None:
        for op in (
            "agy-statusline-render-policy",
            "agy-statusline-merge-policy",
            "agy-statusline-cli-policy",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_render_policy_composes_segments_and_rejects_forgeries(self) -> None:
        payload = {
            "payload_text": '{"cwd":"/nowhere","rate_limits":{"five_hour":{"used_percentage":65}}}',
            "home": "/home/someone",
            "color": False,
            "chained_output": "theirs",
        }
        expected = statusline._render_policy(payload, native=False)
        self.assertEqual(expected["mine"], "/nowhere · 5h ██▊░░░░░  35%")
        self.assertEqual(expected["line"], "/nowhere · 5h ██▊░░░░░  35%  theirs")

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as req,
        ):
            self.assertEqual(statusline._render_policy(payload), expected)
            req.assert_called_once_with("--completion-probe", "agy-statusline-render-policy", payload)

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"mine": "forged", "line": "forged"}),
        ):
            self.assertEqual(statusline._render_policy(payload), expected)

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=None),
        ):
            self.assertEqual(statusline._render_policy(payload), expected)

    def test_merge_policy_preserves_chain_unwraps_managed_and_enforces_vocabulary(self) -> None:
        managed = "MORU_STATUSLINE=1 '/moru/bin/moru-hook' agy-statusline"
        chained_payload = {
            "existing_statusline": {"type": "command", "command": "node spill.mjs --chain 'orca.sh'"},
            "command": "moru statusline",
            "dry_run": False,
        }
        expected = agy_setup._merge_statusline_policy(chained_payload, native=False)
        self.assertEqual(expected["status"], "installed")
        self.assertTrue(expected["should_write"])
        self.assertEqual(
            expected["desired_command"],
            "moru statusline --chain 'node spill.mjs --chain '\\''orca.sh'\\'''",
        )

        dry = agy_setup._merge_statusline_policy(
            {"existing_statusline": None, "command": managed, "dry_run": True}, native=False
        )
        self.assertEqual(dry["status"], "would_update")
        self.assertFalse(dry["should_write"])

        same = agy_setup._merge_statusline_policy(
            {
                "existing_statusline": {"type": "command", "command": f"{managed} --chain 'node spill.mjs'"},
                "command": managed,
                "dry_run": False,
            },
            native=False,
        )
        self.assertEqual(same["status"], "ok")
        self.assertFalse(same["should_write"])

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={**same, "status": "unchanged"}),
        ):
            self.assertEqual(
                agy_setup._merge_statusline_policy(
                    {
                        "existing_statusline": {"type": "command", "command": f"{managed} --chain 'node spill.mjs'"},
                        "command": managed,
                        "dry_run": False,
                    }
                )["status"],
                "ok",
            )

    def test_cli_policy_parses_chain_flags_no_color_and_output_plan(self) -> None:
        for val in ("-", "-1", "-.25", "-٣.٤", "", "printf unused"):
            res = agy_statusline._cli_policy(
                "parse_chain", {"argv": ["--ch", val, "--c=printf final=value"]}, native=False
            )
            self.assertEqual(res, {"parsed": True, "chain": "printf final=value"})

        for bad in (["--help"], ["--unknown"], ["--chain"], ["--chain", "--help"]):
            res = agy_statusline._cli_policy("parse_chain", {"argv": bad}, native=False)
            self.assertEqual(res, {"parsed": False, "chain": None})

        self.assertEqual(agy_statusline._cli_policy("color_enabled", {"no_color": "1"}, native=False), {"color": False})
        self.assertEqual(agy_statusline._cli_policy("color_enabled", {"no_color": "  "}, native=False), {"color": True})
        self.assertEqual(
            agy_statusline._cli_policy("output_plan", {"line": ""}, native=False),
            {"write_stdout": False, "exit_code": 0},
        )


if __name__ == "__main__":
    unittest.main()
