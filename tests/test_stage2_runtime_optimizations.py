"""Regression tests for Stage 2 runtime optimizations:
1) auto-bootstrap exhaustive manifest on start,
2) per-session Project entry dedupe in Grok/AGY,
3) incremental scope tree-hash admission only for local Git writes,
4) auto-start short-confirmation prompt preservation.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import agent_exhaustive_scope
import claude_pretool_auto_start
import grok_hook_state
from agent_publication_admission import PublicationAdmission


class Stage2RuntimeOptimizationTests(unittest.TestCase):
    def test_start_auto_bootstraps_exhaustive_worktree_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-1"
            run_dir.mkdir()
            evidence = run_dir / "preflight.json"
            evidence.write_text("{}", encoding="utf-8")

            with mock.patch.object(agent_exhaustive_scope, "enumerate_worktrees", return_value=["/wt/1", "/wt/2"]):
                note = agent_exhaustive_scope.maybe_bootstrap_exhaustive_manifest(
                    Path(tmp), evidence, "여기 있는 워크트리 전부 정리해줘"
                )
            self.assertIsNotNone(note)
            self.assertIn("2 items locked", note or "")
            manifest = agent_exhaustive_scope.load_manifest(evidence)
            assert manifest is not None
            self.assertEqual(list(manifest["items"].keys()), ["/wt/1", "/wt/2"])

            # Non-exhaustive request must not create a manifest
            evidence2 = run_dir / "preflight2.json"
            evidence2.write_text("{}", encoding="utf-8")
            self.assertIsNone(
                agent_exhaustive_scope.maybe_bootstrap_exhaustive_manifest(Path(tmp), evidence2, "README 오타 수정")
            )

    def test_grok_entry_already_delivered_dedupes_identical_project_entry_per_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(grok_hook_state, "state_dir", return_value=Path(tmp)):
                entry = "status: selected\nproject: /repo/moru-core"
                self.assertFalse(grok_hook_state.entry_already_delivered("sid-1", entry))
                self.assertTrue(grok_hook_state.entry_already_delivered("sid-1", entry))
                # Different project entry is delivered once
                entry2 = "status: selected\nproject: /repo/Moru"
                self.assertFalse(grok_hook_state.entry_already_delivered("sid-1", entry2))

    def test_auto_start_preserves_work_prompt_across_short_confirmations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(claude_pretool_auto_start, "global_state_dir", return_value=Path(tmp)),
                mock.patch.object(claude_pretool_auto_start, "user_store_write_error", return_value=""),
            ):
                claude_pretool_auto_start.record_request(
                    json.dumps({"session_id": "s-confirm", "prompt": "사이드바 그룹핑 구현해줘"})
                )
                claude_pretool_auto_start.record_request(
                    json.dumps({"session_id": "s-confirm", "prompt": "y"})
                )
                claude_pretool_auto_start.record_request(
                    json.dumps({"session_id": "s-confirm", "prompt": "응"})
                )
                self.assertEqual(
                    claude_pretool_auto_start.current_request("s-confirm"),
                    "사이드바 그룹핑 구현해줘",
                )

    def test_publication_admission_accepts_unrelated_dirty_file_when_scoped_hashes_match_and_rejects_in_scope_edit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "proj"
            rules = root / "rules"
            project.mkdir()
            rules.mkdir()
            (project / "owned.py").write_text("x = 1\n", encoding="utf-8")
            (project / "other.py").write_text("y = 1\n", encoding="utf-8")
            (rules / "AGENTS.md").write_text("# rules\n", encoding="utf-8")

            evidence = project / "preflight.json"
            evidence.write_text(json.dumps({"project": str(project), "rules": str(rules)}), encoding="utf-8")
            from agent_incremental_finish import compute_scoped_tree_hashes
            import hashlib
            receipt = {
                "schema_version": 1,
                "evidence_sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
                "effect": "external_write",
                "project": str(project.resolve()),
                "rules": str(rules.resolve()),
                "project_content": "old-full-tree-digest",
                "rules_content": "same-rules-digest",
                "scoped_tree_hashes": compute_scoped_tree_hashes(project, ["owned.py"]),
            }
            evidence.with_name("publication.json").write_text(json.dumps(receipt), encoding="utf-8")

            def fake_capture(path: Path) -> str:
                return "same-rules-digest" if path == rules.resolve() else "new-full-tree-digest"

            with mock.patch.object(PublicationAdmission, "_capture", side_effect=fake_capture):
                # Only local Git writes may reuse matching scoped hashes.
                (project / "other.py").write_text("y = 999\n", encoding="utf-8")
                self.assertEqual(PublicationAdmission.refusal(project, evidence, "git_write"), "")
                self.assertEqual(PublicationAdmission.refusal(project, evidence, "external_write"), "project_changed")

                # Negative control: 1-byte change inside owned.py MUST refuse with project_changed
                (project / "owned.py").write_text("x = 2\n", encoding="utf-8")
                self.assertEqual(PublicationAdmission.refusal(project, evidence, "git_write"), "project_changed")
                self.assertEqual(PublicationAdmission.refusal(project, evidence, "external_write"), "project_changed")


if __name__ == "__main__":
    unittest.main()
