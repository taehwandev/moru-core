"""Unit tests for Unit #78 agent_aux_worktrees native policies, negative controls, and fallbacks."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_aux_worktrees as aux
from support import native_probe_transport


class AuxWorktreesPolicyNativeTests(unittest.TestCase):
    def test_aux_worktree_policy_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(ROOT), "OPENAI_API_KEY": "sk-secret", "MORU_SESSION_TOKEN": "tok-secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "aux-worktree-owner-policy",
                "aux-worktree-guard-policy",
                "aux-worktree-cwd-policy",
                "aux-worktree-cli-policy",
            ):
                self.assertIn(op, native_probe_transport._ISOLATED_COMPLETION_OPERATIONS)
                isolated = native_probe_transport._process_environment("--completion-probe", op)
                self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_owner_provenance_and_registry_reject_forged_settlement(self) -> None:
        seen: list[str] = []

        def forged(_protocol: str, operation: str, _payload: dict):
            seen.append(operation)
            return {"valid": True, "matched": True, "error": None}

        with mock.patch.object(aux.NativeProbe, "request", side_effect=forged):
            bad_sibling = aux._validate_provenance(False, "owner", "owner", "a" * 40)
            self.assertFalse(bad_sibling["valid"])
            self.assertEqual(bad_sibling["error"], "owner is not a direct sibling")

            bad_tip = aux._validate_provenance(True, "owner", "owner", "not-hex")
            self.assertFalse(bad_tip["valid"])
            self.assertEqual(bad_tip["error"], "invalid archive provenance")

            good = aux._validate_provenance(True, "owner", "owner", "a" * 64)
            self.assertEqual(good, {"valid": True, "matched": True, "error": None})

            # Duplicate settled records and running records must never count as settled.
            self.assertFalse(aux._match_registry_runs(
                [{"run_id": "done", "state": "completed"}, {"run_id": "done", "state": "completed"}],
                "done", "settled",
            ))
            self.assertFalse(aux._match_registry_runs([{"run_id": "done", "state": "running"}], "done", "settled"))
            self.assertTrue(aux._match_registry_runs([{"run_id": "done", "state": "cancelled"}], "done", "settled"))
            self.assertTrue(aux._match_registry_runs([{"run_id": "r1", "state": "running"}], "r1", "running"))
        self.assertTrue(all(op == "aux-worktree-owner-policy" for op in seen))

    def test_porcelain_guard_cwd_and_cli_block_forged_removals_and_fall_back(self) -> None:
        seen: list[str] = []

        def forged(_protocol: str, operation: str, _payload: dict):
            seen.append(operation)
            return {
                "candidate": True, "reason": "", "tip": "a" * 40,
                "ok": True, "error": None, "paths": [], "in_use": False,
                "valid": True, "path": "/forged", "removed": True, "kept": "",
            }

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(aux.NativeProbe, "request", side_effect=forged):
            root = Path(tmp).resolve() / ".moru" / "worktrees"
            work = root / "base"
            work.mkdir(parents=True)
            sha = "a" * 40

            locked = aux._classify_porcelain_block(
                [f"worktree {work}", f"HEAD {sha}", "detached", "locked"], work, root, None
            )
            self.assertEqual(locked, {"candidate": True, "reason": "locked, missing or unsafe path", "tip": None})

            bad_head = aux._classify_porcelain_block(
                [f"worktree {work}", "HEAD not-a-sha", "detached"], work, root, None
            )
            self.assertEqual(bad_head["reason"], "unverified detached registration")

            self.assertTrue(aux._cwd_in_use(work, [work / "nested"]))
            self.assertFalse(aux._cwd_in_use(work, [work.with_name("base-2")]))

            failed_lsof = subprocess.CompletedProcess(["lsof"], 1, stdout="", stderr="denied")
            with mock.patch.object(subprocess, "run", return_value=failed_lsof):
                with self.assertRaisesRegex(RuntimeError, "process cwd inspection unavailable"):
                    aux._cwd_paths()

            bad_age = argparse.Namespace(minimum_age=-5, create=None, dry_run=False, owner_project=None, run_id=None)
            self.assertEqual(aux._validate_cli(bad_age), {"valid": False, "error": "minimum age must be nonnegative"})
            bad_create = argparse.Namespace(minimum_age=0, create="wt", dry_run=True, owner_project="/p", run_id="r")
            self.assertEqual(aux._validate_cli(bad_create)["error"], "creation requires owner project and run id")
            row = aux._format_reclaim_row(work, "dirty or ignored files", False)
            self.assertEqual(row, {"path": str(work), "removed": False, "kept": "dirty or ignored files"})

        self.assertIn("aux-worktree-guard-policy", seen)
        self.assertIn("aux-worktree-cwd-policy", seen)
        self.assertIn("aux-worktree-cli-policy", seen)

        with mock.patch.object(aux.NativeProbe, "request", return_value=None):
            self.assertEqual(
                aux._format_reclaim_row(Path("/tmp/wt"), "", True),
                {"path": "/tmp/wt", "removed": False, "kept": "eligible"},
            )


if __name__ == "__main__":
    unittest.main()
