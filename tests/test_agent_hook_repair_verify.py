from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
SPEC = importlib.util.spec_from_file_location("repair_hook_test", ROOT / "scripts" / "agent-hook.py")
HOOK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HOOK)


@patch.dict("os.environ", {"MORU_WORKFLOW_PROFILE": "standard", "MORU_COMPACT_HOOKS": "0"})
class RepairVerifyCliTests(unittest.TestCase):
    def test_review_gate_alias_is_canonical_for_verification_and_resume(self):
        for command in ("repair-verify", "review"):
            args = HOOK.build_parser().parse_args([command, "--resume-checkpoint", "review hook"])
            self.assertEqual("review", args.resume_checkpoint)

    def test_other_checkpoint_names_are_not_guessed(self):
        for checkpoint in ("tests", "review", "unknown hook"):
            args = HOOK.build_parser().parse_args(["repair-verify", "--resume-checkpoint", checkpoint])
            self.assertEqual(checkpoint, args.resume_checkpoint)

    def test_failed_verification_prints_diagnostic_and_remains_failed(self):
        args = HOOK.build_parser().parse_args(["repair-verify"])
        result = {"created": True, "status": "FAIL", "returncode": 1,
                  "diagnostic": "unittest could not import the selected module"}
        with patch.object(HOOK, "preflight_evidence_path", return_value=Path("/nonexistent/preflight.json")), \
             patch("agent_repair_verification.create_repair_receipt", return_value=result), \
             patch.object(HOOK, "promote_lessons_for_repair") as promote, \
             patch.object(HOOK, "finish_with_result", wraps=HOOK.finish_with_result) as finish, \
             contextlib.redirect_stdout(io.StringIO()) as output:
            code = HOOK._run_repair_verify_hook(args)
        self.assertEqual(1, code)
        promote.assert_not_called()
        self.assertFalse(finish.call_args.args[1])
        self.assertIn(result["diagnostic"], "\n".join(finish.call_args.args[2]))
        self.assertIn(result["diagnostic"], output.getvalue())

    def test_successful_verification_reports_auto_recorded_documentation_receipt(self):
        args = HOOK.build_parser().parse_args(["repair-verify"])
        result = {
            "created": True,
            "status": "SUCCESS",
            "returncode": 0,
            "receipt_id": "a" * 24,
            "receipt_path": "/tmp/receipt.json",
            "documentation_receipt": {
                "recorded": True,
                "target": "common/skills/agent-operating-skill/SKILL.md",
            },
        }
        with patch.object(HOOK, "preflight_evidence_path", return_value=Path("/nonexistent/preflight.json")), \
             patch("agent_repair_verification.create_repair_receipt", return_value=result), \
             patch.object(HOOK, "promote_lessons_for_repair", return_value={"promoted": []}) as promote, \
             patch.object(HOOK, "finish_with_result", wraps=HOOK.finish_with_result) as finish, \
             contextlib.redirect_stdout(io.StringIO()) as output:
            code = HOOK._run_repair_verify_hook(args)
        self.assertEqual(0, code)
        promote.assert_called_once_with("", result["receipt_id"])
        self.assertTrue(finish.call_args.args[1])
        message = "documentation drift receipt recorded: common/skills/agent-operating-skill/SKILL.md"
        self.assertIn(message, finish.call_args.args[2])
        self.assertIn(message, output.getvalue())


if __name__ == "__main__":
    unittest.main()
