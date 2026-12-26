"""Synthetic, real Git regressions for the mutation transaction."""
from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_agent_continuation_checkpoint import Fixture, initialize_git
import agent_continuation_checkpoint as checkpoint
import agent_continuation_git as observations
import agent_continuation_store as store
import agent_worktree_fingerprint as fingerprint
from agent_continuation_mutation_state import MutationCheckpointState
from agent_continuation_packet import ContinuationPacketError
from agent_execution_capsule_state import git_states_for_paths
from support.git_read_scope import git_read_scope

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
        self.packet = f.binding_path.with_name("continuation.json")
        self.baseline = f.binding_path.with_name(".mutation-baseline.json")
        self.ignore = self.project / ".gitignore"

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

    def test_batch_does_not_authorize_the_tracked_sibling(self):
        for tracked, ignored in ((self.packet, self.baseline), (self.baseline, self.packet)):
            if tracked == self.baseline:
                tracked.write_bytes(b"{}")
                self.git(self.project, "restore", "--staged", str(self.packet))
            self.git(self.project, "add", "-f", str(tracked))
            snapshot = store.IgnoreSnapshot(self.project, self.packet, self.baseline)
            self.assertFalse(snapshot.includes(self.project, tracked))
            self.assertTrue(snapshot.includes(self.project, ignored))
            self.assertFalse(snapshot.includes(self.rules, ignored))
            self.assertFalse(snapshot.includes(self.project, self.fixture.binding_path))
        self.refused("mutation_baseline_not_git_ignored")
        self.assertEqual(b"{}", self.baseline.read_bytes())

    def test_partial_or_failed_git_output_is_not_proof(self):
        name = os.fsencode(self.packet)
        for status, output in ((0, name), (0, name+b"\0other\0"), (124, name+b"\0")):
            with patch.object(store, "run_git", return_value=subprocess.CompletedProcess([], status, output)):
                snapshot = store.IgnoreSnapshot(self.project, self.packet, self.baseline)
            self.assertFalse(snapshot.includes(self.project, self.packet))

    def refused(self, rule, *, post=False):
        before = self.packet.read_bytes()
        with self.assertRaises(ContinuationPacketError) as caught:
            if post:
                self.fixture.checkpoint("post_mutation")
            else:
                self.fixture.checkpoint("pre_mutation", mutation=EDIT)
        self.assertEqual(rule, caught.exception.failures[0]["rule"])
        self.assertEqual(before, self.packet.read_bytes())

    def test_packet_becomes_visible_while_waiting_for_transaction(self):
        original = checkpoint.state_lock

        @contextmanager
        def entered(path):
            with original(path):
                if path.name == ".checkpoint-transaction":
                    self.ignore.write_bytes(b"")
                yield

        with git_read_scope(), patch.object(checkpoint, "state_lock", entered):
            self.refused("not_git_ignored")
        self.assertFalse(self.baseline.exists())

    def test_sidecar_becomes_visible_after_first_post_read(self):
        self.fixture.checkpoint("pre_mutation", mutation=EDIT)
        original = checkpoint.first_unfinished_checkpoint

        def change_ignore(*args, **kwargs):
            self.ignore.write_text(".moru/runs/*/continuation.json\n")
            return original(*args, **kwargs)

        with patch.object(checkpoint, "first_unfinished_checkpoint", change_ignore):
            self.refused("missing_mutation_baseline", post=True)

    def test_registry_lock_rechecks_packet_and_baseline_ignore(self):
        original = checkpoint.read_registry_state
        for contents, rule in (("", "checkpoint_generation_changed"),
                               (".moru/runs/*/continuation.json\n", "mutation_baseline_not_git_ignored")):
            self.ignore.write_text(".moru/\n")
            calls = 0

            def after_lock(*args):
                nonlocal calls
                calls += 1
                if calls == 2:
                    self.ignore.write_text(contents)
                return original(*args)

            with self.subTest(rule=rule), patch.object(checkpoint, "read_registry_state", after_lock):
                self.refused(rule)
                self.assertEqual(2, calls)
                self.assertFalse(self.baseline.exists())

    def test_baseline_becomes_visible_while_validating_candidate(self):
        original = checkpoint.validate_continuation_packet

        def change_ignore(*args):
            self.ignore.write_text(".moru/runs/*/continuation.json\n")
            return original(*args)

        with patch.object(checkpoint, "validate_continuation_packet", change_ignore):
            self.refused("mutation_baseline_not_git_ignored")
        self.assertFalse(self.baseline.exists())

    def test_predecessor_generation_changes_before_registry_lock(self):
        newer = dict(self.initial, generation=1)
        original = checkpoint.first_unfinished_checkpoint

        def replace_packet(*args, **kwargs):
            store.write_continuation_packet(self.project, newer)
            return original(*args, **kwargs)

        with patch.object(checkpoint, "first_unfinished_checkpoint", replace_packet):
            with self.assertRaises(ContinuationPacketError) as caught:
                self.fixture.checkpoint("pre_mutation", mutation=EDIT)
        self.assertEqual("checkpoint_generation_changed", caught.exception.failures[0]["rule"])
        self.assertEqual(newer, self.fixture.packet())
        self.assertFalse(self.baseline.exists())

    def test_post_directory_open_is_a_new_observation(self):
        self.fixture.checkpoint("pre_mutation", mutation=EDIT)
        original = store._open_private_run_directory

        def after_open(*args):
            fd = original(*args)
            self.ignore.write_bytes(b"")
            return fd

        with git_read_scope(), patch.object(store, "_open_private_run_directory", after_open):
            self.refused("not_git_ignored", post=True)
        self.assertTrue(self.baseline.exists())

    def test_processes_per_lock_window_for_two_git_roots(self):
        if observations.opening_status(self.project, self.rules) is None:
            self.skipTest("Git did not supply the repository identity")
        calls = []
        original = subprocess.Popen

        def record(argv, *args, **kwargs):
            if argv[0] == "git":
                calls.append(argv[1])
            return original(argv, *args, **kwargs)

        with patch.object(subprocess, "Popen", record):
            self.fixture.checkpoint("pre_mutation", mutation=EDIT)
            self.target.write_text("edited\n")
            self.fixture.checkpoint("post_mutation")
        strong = ["status", "diff", "status", "diff", "status", "status"]
        guard = ["check-ignore"] * 2
        self.assertEqual(guard + strong + guard + guard + strong + ["check-ignore", "status"] + guard,
                         calls)


if __name__ == "__main__":
    unittest.main()
