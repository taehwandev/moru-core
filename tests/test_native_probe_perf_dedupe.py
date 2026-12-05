"""Regression tests for stale-safe probe memoization and git common-dir fast path."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import agent_pending_publication as publication
import agent_repository_key as repo_key
from support import native_probe_transport as transport
import workflow_doc_resolution as doc_res


class NativeProbePerfDedupeTests(unittest.TestCase):
    def test_fast_git_common_dir_matches_git_for_repo_and_linked_worktree(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            main_repo = root / "main"
            wt_repo = root / "wt"
            main_repo.mkdir()
            subprocess.run(["git", "-C", str(main_repo), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(main_repo), "config", "user.email", "t@example.com"], check=True)
            subprocess.run(["git", "-C", str(main_repo), "config", "user.name", "Test"], check=True)
            (main_repo / "README.md").write_text("hi\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(main_repo), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(main_repo), "commit", "-q", "-m", "init"], check=True)
            subprocess.run(["git", "-C", str(main_repo), "worktree", "add", "-q", "-b", "wt", str(wt_repo)], check=True)

            for checkout in (main_repo, wt_repo):
                expected = subprocess.run(
                    ["git", "-C", str(checkout), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                    capture_output=True, text=True, check=True,
                ).stdout.strip()
                self.assertEqual(expected, repo_key._fast_git_common_dir(checkout))
            self.assertEqual(repo_key.repository_key(main_repo), repo_key.repository_key(wt_repo))

            with patch.dict(os.environ, {"GIT_DIR": str(main_repo / ".git")}):
                self.assertIsNone(repo_key._fast_git_common_dir(main_repo))

    def test_first_seen_docs_skips_probe_when_already_unique(self):
        with patch.object(doc_res.NativeProbe, "request") as req:
            self.assertEqual(["a.md"], doc_res._first_seen_docs(["a.md"]))
            self.assertEqual(["b.md", "a.md"], doc_res._first_seen_docs(["b.md", "a.md"]))
            req.assert_not_called()

    def test_native_probe_bindings_memo_invalidates_on_registry_change(self):
        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td)
            reg = state_dir / "run-registry.json"
            reg.write_text('{"v":1}', encoding="utf-8")
            payload = {"state_dir": str(state_dir), "legacy_key": "k", "states": ["completed"]}
            k1 = transport._read_memo_key("--registry-read-probe", "bindings", payload)
            k2 = transport._read_memo_key("--registry-read-probe", "bindings", payload)
            self.assertIsNotNone(k1)
            self.assertEqual(k1, k2)

            reg.write_text('{"v":2,"extra":true}', encoding="utf-8")
            k3 = transport._read_memo_key("--registry-read-probe", "bindings", payload)
            self.assertNotEqual(k1, k3)

    def test_pending_session_reason_preserves_order_across_parallel_checkouts(self):
        roots = [Path("/tmp/a"), Path("/tmp/b"), Path("/tmp/c")]
        with patch("agent_repository_checkouts.checkouts_with_run_state", return_value=roots[1:]), \
             patch.object(publication, "_pending_checkout_reason", side_effect=lambda p, _i: f"r:{p.name}"):
            result = publication.pending_session_reason(roots[0], {"runtime": "claude", "session_id": "s1"})
            self.assertEqual("r:a\nr:b\nr:c", result)


if __name__ == "__main__":
    unittest.main()
