"""Focused native-caller contract tests for review structure policy, preview, and subjects."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_review_structure as structure_mod
import agent_review_structure_policy as policy_mod
import agent_review_structure_preview as preview_mod
import agent_review_subjects as subjects_mod
from support.native_probe_transport import NativeProbe


class NativeReviewStructurePolicyTests(unittest.TestCase):
    def test_no_untracked_additions_preserves_empty_plan_and_rejects_bad_listings(self):
        commands = {}
        observations = {key: {"returncode": 0, "stdout": "demo.py\0"} for key in
                        ("diff_deleted_paths", "ls_files_copy_candidates")}
        with patch.object(NativeProbe, "request", side_effect=AssertionError):
            self.assertTrue(structure_mod._apply_unstaged_plan(
                ROOT, structure_mod.review_runtime_command, observations, commands, {"demo.py": {"status": "M"}}))
            for key in ("unstaged_move_detection", "unstaged_copy_detection"):
                self.assertEqual({"matches": [], "similarity_threshold": 0.8}, commands[key])
            for bad in ("unterminated", None):
                observations["diff_deleted_paths"]["stdout"] = bad
                self.assertFalse(structure_mod._apply_unstaged_plan(
                    ROOT, structure_mod.review_runtime_command, observations, {}, {}))

    def test_resolve_policy_uses_native_reply_and_falls_back_on_malformed(self) -> None:
        cfg = {
            "limits": {"max_source_file_lines": 600},
            "exclude_paths": ["assets/**"],
            "creative_paths": ["scenes/**"],
            "exclude_blender_scripts": False,
            "config_base_ref": "HEAD",
            "config_base_label": "HEAD",
            "config_base_fallback": True,
            "config_present": True,
        }
        expected_policy = {
            "max_file_lines": 600,
            "max_block_lines": 120,
            "max_added_lines": 300,
            "public_owner_limit": 1,
            "visible_owner_limit": 4,
            "new_file_pressure_limit": 20,
            "exclude_paths": ["assets/**"],
            "creative_paths": ["scenes/**"],
            "exclude_blender_scripts": False,
            "repo_configured_limits": {"max_source_file_lines": 600},
            "relaxed_keys": [
                "limits.max_source_file_lines=600 (default 500)",
                "exclude_paths=assets/**",
                "creative_paths=scenes/**",
            ],
            "config_base_ref": "HEAD",
            "config_base_label": "HEAD",
            "config_base_fallback": True,
            "warnings": ["native-warning"],
        }
        kwargs = dict(
            default_file_lines=500,
            default_block_lines=120,
            default_added_lines=300,
            default_public_owners=1,
            default_visible_owners=4,
            default_new_file_pressure=20,
            run_command=lambda _cmd, _cwd: {"returncode": 1, "stdout": "", "stderr": ""},
        )
        with patch.object(policy_mod, "load_structure_limits_config", return_value=(cfg, [])), \
                patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value=expected_policy) as probe:
            policy, failures = policy_mod.resolve_repo_structure_policy(
                Path("."), 500, 120, 300, **kwargs,
            )
            self.assertEqual([], failures)
            self.assertEqual(["native-warning"], policy["warnings"])
            self.assertEqual(
                ("--completion-probe", "review-structure-policy-resolve"),
                probe.call_args.args[:2],
            )
            for bad in (None, {"max_file_lines": "bad"}, {**expected_policy, "warnings": [1]}):
                probe.return_value = bad
                fallback, _ = policy_mod.resolve_repo_structure_policy(
                    Path("."), 500, 120, 300, **kwargs,
                )
                self.assertEqual(600, fallback["max_file_lines"])
                self.assertTrue(any("HEAD fallback" in w for w in fallback["warnings"]))

    def test_file_size_batch_reuses_threshold_rows_and_declines_missing_entries(self):
        files = [{"path": "big.py", "line_count": 520, "max_file_lines": 500,
                  "review_warning_file_lines": 300, "metadata": {"status": "M", "additions": 12}}]
        entries = [{"path": "big.py", "line_count": 520, "limit": 500, "added_lines": 12}]
        layout = {"added": 0, "copied": 0, "warnings": [], "structure_review_files": entries}
        reply = {"findings": [[[], []]], "source_layout": layout}
        with patch.object(NativeProbe, "request", return_value=reply) as probe:
            _, returned = structure_mod._file_findings(files, source_layout={"paths": []})
            self.assertEqual(entries, structure_mod._review_threshold_entries(files, returned))
            self.assertEqual(1, probe.call_count)
            self.assertTrue(probe.call_args.args[2]["include_review_files"])
        for bad in (None, [], [dict(entries[0], path="other.py")], [dict(entries[0], added_lines=True)]):
            with patch.object(structure_mod, "_structure_review_files", return_value=entries) as legacy:
                self.assertEqual(entries, structure_mod._review_threshold_entries(
                    files, dict(layout, structure_review_files=bad)))
                legacy.assert_called_once_with(files)

    def test_structure_review_files_batches_via_native_and_falls_back(self) -> None:
        rows = [
            {
                "path": "big.py",
                "line_count": 520,
                "max_file_lines": 500,
                "review_warning_file_lines": 300,
                "metadata": {"status": "M", "additions": 12},
            },
        ]
        native_rows = [{"path": "big.py", "line_count": 520, "limit": 500, "added_lines": 12}]
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value={"structure_review_files": native_rows}) as probe:
            self.assertEqual(native_rows, structure_mod._structure_review_files(rows))
            self.assertEqual(
                ("--completion-probe", "review-structure-path-batch"),
                probe.call_args.args[:2],
            )
            probe.return_value = {"structure_review_files": [{"path": "big.py"}]}
            self.assertEqual(native_rows, structure_mod._structure_review_files(rows))


class NativeReviewStructurePreviewTests(unittest.TestCase):
    def test_preview_probes_with_review_files_and_falls_back(self) -> None:
        fake_structure = {
            "discovery": {"path_metadata": {"big.py": {"status": "M"}}},
            "failures": [],
            "warnings": ["big.py over 300 lines"],
            "structure_review_files": [{"path": "big.py", "line_count": 321, "limit": 300, "added_lines": 1}],
        }
        with patch.object(preview_mod, "structure_review", return_value=fake_structure), \
                patch.object(NativeProbe, "request", return_value={"lines": ["native-line"]}) as probe:
            self.assertEqual(["native-line"], preview_mod.structure_review_preview(Path(".")))
            self.assertEqual(
                ("--completion-probe", "review-structure-preview-advisory"),
                probe.call_args.args[:2],
            )
            self.assertEqual(
                [{"path": "big.py", "line_count": 321, "limit": 300}],
                probe.call_args.args[2]["review_files"],
            )
            probe.return_value = None
            fallback = preview_mod.structure_review_preview(Path("."))
            self.assertEqual(1, len(fallback))
            self.assertIn("Structure-review files: big.py (321 lines, >300).", fallback[0])


class NativeReviewSubjectsTests(unittest.TestCase):
    def test_clean_subject_gates_probe_and_fail_closed_on_decline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            doc = root / "notes.md"
            doc.write_text("ok\n", encoding="utf-8")
            ev = root / "preflight.json"
            ev.write_text(json.dumps({
                "execution_mode": {"read_only": True},
                "route": {
                    "command": "task",
                    "concerns": ["branch"],
                    "request_classification": {"intent_envelope": {"effective_effect": "destructive"}},
                    "surface_candidates": {"dirty_paths": ["notes.md"]},
                },
            }), encoding="utf-8")
            args = SimpleNamespace(project=root, review_scope="pathspec", evidence=ev)
            with patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value={"allowed": True}) as probe:
                self.assertTrue(
                    subjects_mod.clean_read_only_pathspec_review(args, {"kind": "working-tree"}, ["notes.md"])
                )
                self.assertEqual("read_only_pathspec", probe.call_args.args[2]["mode"])
                probe.return_value = {"allowed": "not-bool"}
                self.assertTrue(
                    subjects_mod.clean_read_only_pathspec_review(args, {"kind": "working-tree"}, ["notes.md"])
                )
                self.assertFalse(
                    subjects_mod.explicit_existing_review_paths(root, ["*.md"])
                )

    def test_ordinary_working_tree_cannot_use_clean_scope_exceptions(self):
        args = SimpleNamespace(project=Path("."), review_scope="working-tree", evidence="unused")
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", side_effect=AssertionError
        ):
            for check in (subjects_mod.clean_read_only_pathspec_review, subjects_mod.clean_restored_pathspec_review,
                          subjects_mod.clean_task_setup_pathspec_review, subjects_mod.clean_repo_hygiene_review):
                self.assertFalse(check(args, {"kind": "working-tree"}, []))

    def test_refusal_details_probe_and_fallback(self) -> None:
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value={"details": ["native-refusal"]}) as probe:
            self.assertEqual(
                ["native-refusal"],
                subjects_mod.empty_review_scope_invocation_failure_details("no changes", "working-tree"),
            )
            self.assertEqual("empty_scope", probe.call_args.args[2]["kind"])
            probe.return_value = None
            lines = subjects_mod.empty_review_scope_invocation_failure_details("no changes", "working-tree")
            self.assertTrue(any("branch or state or worktree" in line for line in lines))


if __name__ == "__main__":
    unittest.main()
