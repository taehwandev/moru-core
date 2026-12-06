"""Regression tests for stale-safe probe memoization and git common-dir fast path."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import agent_pending_publication as publication
import agent_repository_checkouts as checkouts
import agent_repository_key as repo_key
import agent_review_structure as review_structure
import agent_runtime_session as runtime_session
import claude_continuation_hook as cont_hook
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

    def test_fast_worktree_roots_matches_git_worktree_list(self):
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
            (wt_repo / ".moru").mkdir()
            (wt_repo / ".moru" / "run-registry.json").write_text('{"runs":[]}', encoding="utf-8")
            (main_repo / ".moru").mkdir()
            (main_repo / ".moru" / "run-registry.json").write_text('{"runs":[]}', encoding="utf-8")

            self.assertEqual([wt_repo.resolve()], checkouts.checkouts_with_run_state(main_repo))
            self.assertEqual([main_repo.resolve()], checkouts.checkouts_with_run_state(wt_repo))
            with patch.dict(os.environ, {"GIT_DIR": str(main_repo / ".git")}):
                self.assertIsNone(checkouts._fast_worktree_roots(main_repo))

    def test_resolve_followup_evidence_single_pass_classifies_states(self):
        with tempfile.TemporaryDirectory() as td:
            project = Path(td).resolve()
            ev_done = project / ".moru" / "runs" / ("a" * 32) / "preflight.json"
            ev_done.parent.mkdir(parents=True)
            ev_done.write_text("{}", encoding="utf-8")
            key_done = runtime_session.evidence_binding_key(project, ev_done)
            bindings = {key_done: {"state": "completed", "run_id": "a" * 32, "evidence_name": "preflight.json"}}
            with patch.object(runtime_session, "active_run_bindings", return_value=bindings) as mock_bind, \
                 patch.object(runtime_session, "registered_session_matches", return_value=(ev_done,)) as mock_match:
                status, path = runtime_session.resolve_followup_evidence(
                    project, {"runtime": "claude", "session_id": "s1"}, frozenset({"interrupted", "blocked"})
                )
                self.assertEqual(("completed", ev_done), (status, path))
                self.assertEqual(1, mock_bind.call_count)
                self.assertEqual(1, mock_match.call_count)

                bindings[key_done]["state"] = "interrupted"
                status2, path2 = runtime_session.resolve_followup_evidence(
                    project, {"runtime": "claude", "session_id": "s1"}, frozenset({"interrupted", "blocked"})
                )
                self.assertEqual(("blocked", None), (status2, path2))

    def test_batch_git_show_head_matches_git_show_and_skips_missing(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
            (repo / "a.txt").write_text("alpha\nbeta\n", encoding="utf-8")
            (repo / "b.txt").write_text("gamma\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "a.txt", "b.txt"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

            paths, sources = review_structure._batch_git_show_head(repo, ["a.txt", "missing.txt", "b.txt"])
            self.assertEqual(["a.txt", "b.txt"], paths)
            self.assertEqual([["alpha", "beta"], ["gamma"]], sources)

    def test_claude_continuation_post_mutation_skips_read_only_tools_before_session_lookup(self):
        with patch.object(cont_hook, "_event_project") as mock_proj, \
             patch.object(cont_hook, "_session_evidence") as mock_ev:
            res = cont_hook.ClaudeContinuationAdapter.post_mutation(
                {"hook_event_name": "PostToolUse", "tool_name": "Read", "session_id": "s1", "cwd": "/tmp"}
            )
            self.assertIsNone(res)
            mock_proj.assert_not_called()
            mock_ev.assert_not_called()


if __name__ == "__main__":
    unittest.main()
