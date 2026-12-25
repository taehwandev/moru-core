#!/usr/bin/env python3
"""Focused tests for RetireArchivesPolicy native dispatch, parity, negative controls, and fallback."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_retire_archives as ra
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS


class RetireArchivesPolicyNativeTests(unittest.TestCase):
    def test_operations_are_registered_as_isolated_completion_probes(self) -> None:
        for op in (
            "retire-archives-cli-validate",
            "retire-archives-classify-item",
            "retire-archives-runtime-proof",
            "retire-archives-project-report",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_cli_validate_dispatches_native_and_enforces_no_abbrev(self) -> None:
        argv = ["/tmp/repo", "--discard", "item-a", "--discard=item-b", "--minimum-age", "-5", "--dry-run"]
        expected = {
            "status": "ok", "project": "/tmp/repo", "discard": ["item-a", "item-b"],
            "minimum_age": -5, "effective_minimum_age": 0, "dry_run": True,
            "exit_code": 0, "error_kind": None, "error_detail": None,
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as probe,
        ):
            self.assertIs(expected, ra.validate_retire_archives_cli_args(argv))
            probe.assert_called_once_with("--completion-probe", "retire-archives-cli-validate", {"argv": argv})

        # Negative controls: abbreviations rejected (allow_abbrev=False), missing project, invalid int, forged ok.
        for bad_argv, expected_kind in (
            (["/tmp/repo", "--dry"], "unrecognized_arguments"),
            (["/tmp/repo", "--dis", "x"], "unrecognized_arguments"),
            (["--dry-run"], "missing_required"),
            (["/tmp/repo", "--minimum-age", "abc"], "invalid_int"),
            (["/tmp/repo", "--dry-run=1"], "ignored_argument"),
        ):
            for forged in (None, expected, {**expected, "exit_code": False}):
                with (
                    patch.object(NativeProbe, "available", return_value=True),
                    patch.object(NativeProbe, "request", return_value=forged),
                ):
                    res = ra.validate_retire_archives_cli_args(bad_argv)
                    self.assertEqual("error", res["status"])
                    self.assertEqual(expected_kind, res["error_kind"])
                    self.assertIs(2, res["exit_code"])

    def test_classify_item_and_runtime_proof_reject_forged_removal_approvals(self) -> None:
        forged_eligible = {"eligible": True, "proof": "forged", "kept": "", "mode": "runtime", "runtime_only": True}
        cases = [
            (dict(path_resolved_matches=False), "unsafe path"),
            (dict(has_link_or_special=True), "judgment or removal failed"),
            (dict(file_names=["moru-checkout-retirement.ndjson"], in_discard=True, owner_named_discard=True),
             "holds a deletion receipt"),
            (dict(file_names=["draft.txt"], in_discard=True, owner_named_discard=False),
             "no owner message names this item"),
            (dict(file_names=["a.txt"], age_seconds=10, minimum_age=86400, base="refs/remotes/origin/main"),
             "recent"),
            (dict(file_names=["a.txt"], age_seconds=90000, minimum_age=86400, base="refs/heads/main"),
             "no origin default branch"),
        ]
        for kwargs, expected_kept in cases:
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=forged_eligible) as probe,
            ):
                verdict = ra.classify_archive_item_policy(**kwargs)
                self.assertFalse(verdict["eligible"])
                self.assertEqual(expected_kept, verdict["kept"])
                self.assertEqual("retire-archives-classify-item", probe.call_args.args[1])

        log_line = json.dumps({"path": "/repo/.moru/worktrees/task", "reason": "HQ landed checkout"})
        valid_proof = {"eligible": True, "proof": "retirement log: HQ landed checkout", "reason": None}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=valid_proof) as probe,
        ):
            res = ra.evaluate_runtime_archive_proof(
                "task-abcdefgh", "refs/remotes/origin/main",
                worktree_listing="worktree /repo\n", run_states=["completed", "cancelled"],
                retirement_log_lines=[log_line],
            )
            self.assertIs(valid_proof, res)
            self.assertEqual("retire-archives-runtime-proof", probe.call_args.args[1])

            # Active worktree or running state cannot be overridden by forged eligible reply.
            blocked_wt = ra.evaluate_runtime_archive_proof(
                "task-abcdefgh", "refs/remotes/origin/main",
                worktree_listing="worktree /repo/.moru/worktrees/task\n",
                run_states=["completed"], retirement_log_lines=[log_line],
            )
            self.assertEqual({"eligible": False, "proof": "", "reason": "worktree_still_active"}, blocked_wt)

            blocked_run = ra.evaluate_runtime_archive_proof(
                "task-abcdefgh", "refs/remotes/origin/main",
                worktree_listing="worktree /repo\n", run_states=["running"],
                retirement_log_lines=[log_line],
            )
            self.assertEqual({"eligible": False, "proof": "", "reason": "unsettled_runs"}, blocked_run)

    def test_report_projection_and_unavailable_fallback(self) -> None:
        rows = [
            {"path": "/a", "removed": False, "proof": "every file is on refs/remotes/origin/main", "kept": ""},
            {"path": "/b", "removed": False, "proof": "", "kept": "recent"},
        ]
        expected = {"valid": True, "rows": rows, "total": 2, "eligible_count": 1, "removed_count": 0, "kept_count": 1}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as probe,
        ):
            self.assertIs(expected, ra.project_retire_archives_report(rows))
            self.assertEqual("retire-archives-project-report", probe.call_args.args[1])

            bad = [{"path": "/a", "removed": True, "proof": "", "kept": "recent"}]
            self.assertFalse(ra.project_retire_archives_report(bad)["valid"])

        with (
            patch.object(NativeProbe, "available", return_value=False),
            patch.object(NativeProbe, "request", side_effect=AssertionError("should not invoke native")),
        ):
            self.assertEqual("help", ra.validate_retire_archives_cli_args(["--help"])["status"])
            self.assertEqual(expected, ra.project_retire_archives_report(rows))


if __name__ == "__main__":
    unittest.main()
