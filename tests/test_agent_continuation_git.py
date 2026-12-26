"""Synthetic, real Git regressions for the mutation transaction."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_agent_continuation_checkpoint import Fixture, initialize_git
import agent_continuation_checkpoint as checkpoint
import agent_continuation_git as observations
import agent_worktree_fingerprint as fingerprint
from agent_continuation_mutation_state import MutationCheckpointState
from agent_continuation_packet import ContinuationPacketError
from agent_execution_capsule_state import git_states_for_paths

EDIT = {"kind": "update", "paths": ["src/module.py"]}


class MutationGitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fixture = f = Fixture(str(Path(tmp.name).resolve()))
        self.project, self.rules = f.project, f.rules
        self.target = self.project / EDIT["paths"][0]
        for root in (self.project, self.rules):
            initialize_git(root)
        self.initial = f.checkpoint("initial")

    def snapshot(self):
        first = observations.opening_status(self.project, self.rules)
        self.assertIsNotNone(first)
        return observations.mutation_snapshot(self.project, first, rules=self.rules)

    def git(self, root, *args):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, timeout=15)

    def test_two_strong_observations_match_the_original_bytes(self):
        self.git(self.project, "mv", "src/module.py", "# branch.oid synthetic")
        renamed = self.project / "# branch.oid synthetic"
        renamed.write_text("partial\n")
        (self.project / "line\nbreak").write_bytes(b"untracked")
        (self.rules / "notes").write_text("changed\n")
        expected = git_states_for_paths(self.project, self.rules)
        sample = self.snapshot()
        self.assertEqual(expected, sample.states)
        self.assertEqual(
            MutationCheckpointState.capture_baseline(self.project, ["src"]),
            MutationCheckpointState.capture_baseline(self.project, ["src"], porcelain=sample.closing),
        )

    def test_uncertain_roots_keep_general_capture(self):
        self.assertIsNone(observations.opening_status(self.project / "src", self.rules))
        with patch.dict(os.environ, {"GIT_TRACE2_EVENT": "0"}):
            self.assertEqual(self.initial["drift"], self.fixture.checkpoint("pre_mutation", mutation=EDIT)["drift"])
        for trace in (b"", b'{"event":"def_repo","repo":1,"worktree":"another"}', b'{"def_repo":'):
            self.assertFalse(observations._root_reported(trace, self.project))

    def race(self, root, *, move_head):
        original = fingerprint.hash_git_component
        count = 0

        def change_after_diff(digest, label, path, *args):
            nonlocal count
            original(digest, label, path, *args)
            if path == root:
                count += 1
                if move_head:
                    self.git(root, "commit", "--allow-empty", "-qm", "synthetic")
                else:
                    target = self.target if root == self.project else root / "guidance.md"
                    target.write_text("another session\n" * count)

        # Same change after every diff defeats bounded retries on both paths.
        for reference in (True, False):
            count = 0
            with self.subTest(reference=reference), patch.object(fingerprint, "hash_git_component", change_after_diff):
                with self.assertRaisesRegex(RuntimeError, "changed during execution-capsule"):
                    if reference:
                        git_states_for_paths(self.project, self.rules)
                    else:
                        self.fixture.checkpoint("pre_mutation", mutation=EDIT)
                self.assertGreaterEqual(count, 2)
                self.assertEqual(self.initial, self.fixture.packet())
                self.assertFalse(self.fixture.binding_path.with_name(".mutation-baseline.json").exists())

    def test_project_head_moves_between_observations(self):
        self.race(self.project, move_head=True)

    def test_rules_head_moves_between_observations(self):
        self.race(self.rules, move_head=True)

    def test_project_files_change_between_observations(self):
        self.race(self.project, move_head=False)

    def test_rules_files_change_between_observations(self):
        self.race(self.rules, move_head=False)

    def test_one_retry_replaces_the_whole_candidate(self):
        original = fingerprint.hash_git_component
        other = self.project / "other.txt"

        def write_once(*args):
            original(*args)
            if not other.exists():
                other.write_text("new\n")

        with patch.object(fingerprint, "hash_git_component", write_once):
            sample = self.snapshot()
        self.assertEqual(git_states_for_paths(self.project, self.rules), sample.states)
        self.assertIn(b"? other.txt\0", sample.closing)

    def test_other_session_edit_after_drift_capture_refuses_completion(self):
        f = self.fixture
        pending = f.checkpoint("pre_mutation", mutation=EDIT)
        self.target.write_text("edited\n")
        original = checkpoint.first_unfinished_checkpoint

        def concurrent_edit(*args, **kwargs):
            (self.project / "other.txt").write_text("other session\n")
            return original(*args, **kwargs)

        with patch.object(checkpoint, "first_unfinished_checkpoint", concurrent_edit):
            with self.assertRaises(ContinuationPacketError) as error:
                f.checkpoint("post_mutation")
        self.assertEqual("undeclared_changed_path", error.exception.failures[0]["rule"])
        self.assertEqual(pending, f.packet())

    def test_post_tool_reopens_sidecar_after_the_first_scope_read(self):
        f = self.fixture
        pending = f.checkpoint("pre_mutation", mutation=EDIT)
        self.target.write_text("edited\n")
        original = checkpoint.first_unfinished_checkpoint

        def change_permission(*args, **kwargs):
            f.binding_path.with_name(".mutation-baseline.json").chmod(0o644)
            return original(*args, **kwargs)

        with patch.object(checkpoint, "first_unfinished_checkpoint", change_permission):
            with self.assertRaises(ContinuationPacketError) as error:
                f.checkpoint("post_mutation")
        self.assertEqual("missing_mutation_baseline", error.exception.failures[0]["rule"])
        self.assertEqual(pending, f.packet())


if __name__ == "__main__":
    unittest.main()
