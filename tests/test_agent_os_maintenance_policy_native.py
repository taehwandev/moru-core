#!/usr/bin/env python3
"""Focused tests for MaintenancePolicy native dispatch, parity, negative controls, and fallback."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_os_maintenance as maint
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS
from support.native_probe_transport import _process_environment


class MaintenancePolicyNativeTests(unittest.TestCase):
    def test_scan_children_exact_indexes_and_fallback(self):
        names = ["z", ".hidden", "node_modules", "Build", "build", "dist", "target", "a"]
        expected = [0, 3, 7]
        with patch.object(NativeProbe, "available", return_value=False), patch.object(NativeProbe, "request") as req:
            self.assertEqual(maint._scan_child_indexes(names), expected)
            req.assert_not_called()
        with patch.object(NativeProbe, "available", return_value=True), patch.object(NativeProbe, "request") as req:
            self.assertEqual(maint._scan_child_indexes([]), [])
            self.assertEqual(maint._scan_child_indexes([".hidden"] * 4097), [])
            req.assert_not_called()
            req.return_value = {"indexes": expected}
            self.assertIs(maint._scan_child_indexes(names), expected)
            req.assert_called_once_with("--completion-probe", "maintenance-scan-children", {"names": names})
            for reply in (None, [], {"indexes": [False, 3, 7]}, {"indexes": [0, 3, 7], "extra": True},
                          {"indexes": [7, 3, 0]}, {"indexes": [1, 4]}, {"indexes": [-1, 8]}):
                with self.subTest(reply=reply):
                    req.return_value = reply
                    result = maint._scan_child_indexes(names)
                    self.assertEqual(result, expected)
                    self.assertTrue(all(type(i) is int for i in result))
            req.side_effect = FileNotFoundError
            self.assertEqual(maint._scan_child_indexes(names), expected)

    def test_forged_selection_cannot_visit_excluded_children(self):
        root = Path("/fixture/.explicit")
        children = [root / "build", root / "src", root / ".hidden"]
        with (
            patch.object(Path, "is_dir", return_value=True),
            patch.object(maint, "ordered_paths", return_value=children),
            patch.object(maint, "_has_run_state", return_value=True) as state,
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"indexes": [0, 2]}),
        ):
            self.assertEqual(maint._projects_under(root), [root, children[1]])
            self.assertEqual([c.args[0] for c in state.call_args_list], [root, children[1]])

    def test_scan_environment(self):
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "fixture"}, clear=True):
            env = _process_environment("--completion-probe", "maintenance-scan-children")
        self.assertEqual(set(env), {"HOME", "MORU_HOME"})

    def test_operations_are_registered_as_isolated_completion_probes(self) -> None:
        for op in (
            "maintenance-cli-validate",
            "maintenance-retention-options",
            "maintenance-checkout-sweep-admit",
            "maintenance-batch-summary",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_cli_validate_handles_abbreviations_ambiguity_and_forged_replies(self) -> None:
        argv = ["--project", "/tmp/moru", "--all-projects", "--dry", "--max-records=50"]
        expected = {
            "status": "ok", "project": "/tmp/moru", "all_projects": True,
            "projects_registry": None, "dry_run": True,
            "stale_after_seconds": 3600, "retention_seconds": maint.DEFAULT_RETENTION_SECONDS,
            "orphan_after_seconds": maint.DEFAULT_ORPHAN_AFTER_SECONDS, "max_records": 50,
            "exit_code": 0, "error_kind": None, "error_detail": None,
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as probe,
        ):
            self.assertIs(expected, maint.validate_maintenance_cli_args(argv, default_project="/cwd"))
            probe.assert_called_once_with("--completion-probe", "maintenance-cli-validate", {
                "argv": argv, "default_project": "/cwd",
            })

        # Ambiguous --pro prefix, invalid int, inline flag value, and forged ok fail closed.
        for bad_argv, expected_kind in (
            (["--pro", "/tmp/moru"], "ambiguous_option"),
            (["--max-records", "abc"], "invalid_int"),
            (["--dry-run=1"], "ignored_argument"),
            (["extra-pos"], "unrecognized_arguments"),
        ):
            for forged in (None, expected, {**expected, "exit_code": False}):
                with (
                    patch.object(NativeProbe, "available", return_value=True),
                    patch.object(NativeProbe, "request", return_value=forged),
                ):
                    res = maint.validate_maintenance_cli_args(bad_argv, default_project="/cwd")
                    self.assertEqual("error", res["status"])
                    self.assertEqual(expected_kind, res["error_kind"])
                    self.assertIs(2, res["exit_code"])

    def test_retention_options_and_sweep_admission_protect_privacy_folders(self) -> None:
        forged_valid = {
            "valid": True, "reasons": [], "skill_curation_scope": "batch_once",
            "evidence_orphan_within_retention": True, "mode_label": "applied",
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_valid) as probe,
        ):
            res = maint.evaluate_maintenance_retention_options(
                stale_after_seconds=-1, retention_seconds=100, orphan_after_seconds=200,
                max_records=-5, dry_run=False, all_projects=True, curate_skills=True,
            )
            self.assertFalse(res["valid"])
            self.assertEqual(["negative_stale_after", "negative_max_records"], res["reasons"])
            self.assertFalse(res["evidence_orphan_within_retention"])
            self.assertEqual("maintenance-retention-options", probe.call_args.args[1])

        entries = [
            {"path": "/home/Documents", "name": "Documents", "is_dir": True, "is_default_root": True,
             "is_explicit_candidate": False, "is_worktree": False, "has_state_dir": True,
             "has_run_registry": True, "has_runs_dir": True},
            {"path": "/src/node_modules", "name": "node_modules", "is_dir": True, "is_default_root": False,
             "is_explicit_candidate": False, "is_worktree": False, "has_state_dir": True,
             "has_run_registry": True, "has_runs_dir": True},
            {"path": "/src/app", "name": "app", "is_dir": True, "is_default_root": False,
             "is_explicit_candidate": True, "is_worktree": False, "has_state_dir": True,
             "has_run_registry": False, "has_runs_dir": False},
            {"path": "/src/app", "name": "app", "is_dir": True, "is_default_root": False,
             "is_explicit_candidate": True, "is_worktree": False, "has_state_dir": True,
             "has_run_registry": True, "has_runs_dir": True},
        ]
        forged_admit_all = {
            "admitted": ["/home/Documents", "/src/node_modules", "/src/app"], "skipped": [],
            "admitted_count": 3, "skipped_count": 0,
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_admit_all) as probe,
        ):
            sweep = maint.plan_maintenance_checkout_sweep(entries)
            self.assertEqual(["/src/app"], sweep["admitted"])
            self.assertEqual(
                ["privacy_protected_home_folder", "excluded_scan_name", "duplicate_checkout"],
                [row["reason"] for row in sweep["skipped"]],
            )
            self.assertEqual("maintenance-checkout-sweep-admit", probe.call_args.args[1])

    def test_batch_summary_and_unavailable_fallback(self) -> None:
        projects = {
            "/ok": {"dry_run": True, "settled_runs": 2, "pruned": {"runs": 3},
                    "pruned_run_evidence": {"removable": 4, "removable_bytes": 512}},
            "/err": {"error": "OSError"},
        }
        expected = {
            "checkout_count": 2, "succeeded_count": 1, "failed_count": 1,
            "total_settled_runs": 2, "total_pruned_runs": 3,
            "total_evidence_count": 4, "total_removable_bytes": 512,
            "exit_code": 1, "status": "failed",
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as probe,
        ):
            self.assertIs(expected, maint.summarize_maintenance_batch(projects, dry_run=True))
            self.assertEqual("maintenance-batch-summary", probe.call_args.args[1])

        # Forged exit_code=0 or bool exit_code fails closed.
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={**expected, "exit_code": True}),
        ):
            safe = maint.summarize_maintenance_batch(projects, dry_run=True)
            self.assertEqual(expected, safe)
            self.assertIs(int, type(safe["exit_code"]))

        with (
            patch.object(NativeProbe, "available", return_value=False),
            patch.object(NativeProbe, "request", side_effect=AssertionError("should not invoke native")),
        ):
            self.assertEqual("help", maint.validate_maintenance_cli_args(["--help"])["status"])
            self.assertEqual(expected, maint.summarize_maintenance_batch(projects, dry_run=True))


if __name__ == "__main__":
    unittest.main()
