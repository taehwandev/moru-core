"""Regression tests for P3 tree-hash incremental finish verification."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from agent_incremental_finish import compute_scoped_tree_hashes, verify_incremental_scope


class AgentIncrementalFinishTests(unittest.TestCase):
    def test_unrelated_dirty_files_outside_reviewed_scope_preserve_finish_attestation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_text("print('ok')\n", encoding="utf-8")
            (root / "unrelated.log").write_text("noise\n", encoding="utf-8")

            attested = compute_scoped_tree_hashes(root, ["a.py"])
            # Unrelated file changes after finish -> reviewed scope is still valid
            (root / "unrelated.log").write_text("more noise\n", encoding="utf-8")
            verdict = verify_incremental_scope(root, attested, current_dirty_paths=["a.py", "unrelated.log"])
            self.assertTrue(verdict.valid)
            self.assertEqual(verdict.changed_paths, ())
            self.assertEqual(verdict.out_of_scope_dirty, ("unrelated.log",))

    def test_one_byte_change_or_deletion_inside_reviewed_scope_strictly_invalidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_text("x = 1\n", encoding="utf-8")
            (root / "b.py").write_text("y = 2\n", encoding="utf-8")

            attested = compute_scoped_tree_hashes(root, ["a.py", "b.py"])

            # Negative control 1: 1-byte mutation (including late background task write)
            (root / "a.py").write_text("x = 2\n", encoding="utf-8")
            verdict = verify_incremental_scope(root, attested)
            self.assertFalse(verdict.valid)
            self.assertEqual(verdict.changed_paths, ("a.py",))

            # Negative control 2: deletion of attested file
            (root / "a.py").write_text("x = 1\n", encoding="utf-8")
            (root / "b.py").unlink()
            verdict2 = verify_incremental_scope(root, attested)
            self.assertFalse(verdict2.valid)
            self.assertEqual(verdict2.changed_paths, ("b.py",))


if __name__ == "__main__":
    unittest.main()
