"""Regression tests for P3 tree-hash incremental finish verification."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from agent_incremental_finish import compute_scoped_tree_hashes, verify_incremental_scope
from support.native_probe_transport import NativeProbe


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

    def test_native_probe_success_and_fail_closed_fallback_on_inconsistent_response(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_text("x = 1\n", encoding="utf-8")

            captured: list[tuple[str, str, dict]] = []

            def fake_request(protocol: str, operation: str, payload: dict) -> dict | None:
                captured.append((protocol, operation, payload))
                if operation == "incremental-scope-hashes":
                    return {"hashes": {"a.py": "0" * 64}}
                if operation == "incremental-scope-verify":
                    return {"valid": True, "changed_paths": [], "out_of_scope_dirty": ["noise.log"]}
                return None

            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", side_effect=fake_request
            ):
                hashes = compute_scoped_tree_hashes(root, ["a.py"])
                self.assertEqual(hashes, {"a.py": "0" * 64})
                verdict = verify_incremental_scope(root, hashes, current_dirty_paths=["a.py", "noise.log"])
                self.assertTrue(verdict.valid)
                self.assertEqual(verdict.out_of_scope_dirty, ("noise.log",))
            self.assertEqual([op for _, op, _ in captured], ["incremental-scope-hashes", "incremental-scope-verify"])

            # Negative control: malformed/inconsistent native response (valid=True with changed_paths)
            # must fall back to Python verification and detect the real mismatch.
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe,
                "request",
                return_value={"valid": True, "changed_paths": ["a.py"], "out_of_scope_dirty": []},
            ):
                verdict_bad = verify_incremental_scope(root, {"a.py": "0" * 64})
                self.assertFalse(verdict_bad.valid)
                self.assertEqual(verdict_bad.changed_paths, ("a.py",))


if __name__ == "__main__":
    unittest.main()
