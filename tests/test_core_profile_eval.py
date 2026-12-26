"""Regression tests pinning the deterministic standard-vs-core profile eval harness."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
EVALS_DIR = REPO_ROOT / "tests" / "evals"
if str(EVALS_DIR) not in sys.path:
    sys.path.insert(0, str(EVALS_DIR))

from core_profile_eval import format_markdown, run_eval  # noqa: E402


class CoreProfileEvalTests(unittest.TestCase):
    def test_core_profile_beats_standard_on_ceremony_while_preserving_safety(self) -> None:
        report = run_eval()
        std = report["standard"]
        core = report["core"]

        # Safety invariant: BOTH standard and core MUST block stale tests and pass workflow validate
        self.assertTrue(report["safety_invariants_preserved"])
        self.assertTrue(std["workflow_validate_ok"])
        self.assertTrue(core["workflow_validate_ok"])
        self.assertTrue(std["stale_test_blocked"])
        self.assertTrue(core["stale_test_blocked"])

        # Ceremony reduction for small models
        self.assertLess(core["lookup_ceremony_gates"], std["lookup_ceremony_gates"])
        self.assertLess(core["change_ceremony_gates"], std["change_ceremony_gates"])
        self.assertTrue(core["first_pass_local_change_no_manual_ledger"])
        self.assertFalse(std["first_pass_local_change_no_manual_ledger"])
        self.assertTrue(core["deterministic_status_next"])
        # 2360be2a measured the 85% budget against the original routing template.
        # 70ec9af0 compacted standard independently, without changing the checklist.
        original_standard_bytes = 17_540
        self.assertEqual(std["guidance_bytes"], (REPO_ROOT / "templates/repo-agents-routing.md").stat().st_size)
        self.assertEqual(core["guidance_bytes"], (REPO_ROOT / "templates/core-agents-checklist.md").stat().st_size)
        self.assertGreaterEqual(100 * (1 - core["guidance_bytes"] / original_standard_bytes), 85.0)
        self.assertLessEqual(core["guidance_bytes"], 1_815)  # Original checklist byte budget.
        self.assertLess(core["guidance_bytes"], std["guidance_bytes"])
        self.assertEqual(report["guidance_byte_reduction_pct"],
                         round(100 * (1 - core["guidance_bytes"] / std["guidance_bytes"]), 1))
        self.assertLess(core["start_output_lines"], std["start_output_lines"])

        md = format_markdown(report)
        self.assertIn("| Metric | standard | core |", md)
        self.assertIn("Safety invariants preserved: **True**", md)


if __name__ == "__main__":
    unittest.main()
