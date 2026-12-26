from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import agent_execution_capsule_state as capsule_state
from agent_execution_capsule_state import git_state, git_states_for_paths
from agent_finish_final_checks import (
    record_successful_review_workflow_validation,
    reusable_review_workflow_validation,
)
from agent_worktree_fingerprint import (
    WorktreeSnapshot,
    WorktreeFingerprintLimitExceeded,
    capture_worktree_state,
    worktree_fingerprint_excluding_path,
    worktree_signature,
)


class WorktreeFingerprintTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.project = Path(self.temporary_directory.name) / "project"
        self.project.mkdir()
        (self.project / ".gitignore").write_text(".moru/\n", encoding="utf-8")
        (self.project / "tracked.txt").write_text("tracked\n", encoding="utf-8")
        self._git("init", "-q")
        self._git("config", "user.email", "tests@example.invalid")
        self._git("config", "user.name", "Moru Core Tests")
        self._git("add", "-A")
        self._git("commit", "-qm", "initial")

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_capsule_binding_binds_only_required_fields(self):
        docs = [{"\U00010000": "😀", "\uffff": "한글\x7f\n\u2028", "a": [True, 0, 2**64 - 1, -2**63]}]
        snapshot = {"required_docs": docs, "schema_version": True,
                    "request_fingerprint": "request", "route_fingerprint": "route"}
        capsule = {**snapshot, "schema_version": 4, "phase": "ready",
                   "preflight_evidence": {"sha256": "hash", "filename": "preflight.json"},
                   "reuse_policy": {"gate_effect": "none"}}
        for kind, record, binding in (
            ("preflight", snapshot, capsule_state.preflight_snapshot_binding_fingerprint),
            ("capsule", capsule, capsule_state.execution_capsule_binding_fingerprint),
        ):
            with self.subTest(kind=kind):
                for value in (*docs, 2**64, -2**63 - 1, -0.0, float("nan"), "\ud800", {0: "legacy"}):
                    sample = {**record, "required_docs": [value]}
                    encoded = json.dumps(sample, sort_keys=True, separators=(",", ":")).encode()
                    self.assertEqual(hashlib.sha256(encoded).hexdigest(), binding({**sample, "unbound": object()}))
        self.assertIsNone(capsule_state.execution_capsule_binding_fingerprint({**capsule, "phase": "preflight"}))
        self.assertIsNone(capsule_state.preflight_snapshot_binding_fingerprint({**snapshot, "schema_version": 2}))

    def test_partial_staging_and_byte_paths_preserve_index(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.project), *args],
                           capture_output=True, check=True, timeout=8)

        old = self.project / "old\n이름.txt"
        changed = self.project / "partial.txt"
        removed = self.project / "removed"
        for path in (old, changed, removed):
            path.write_text("base\n")
        git("add", ".")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit", "-m", "base")
        renamed = self.project / "new\t이름.txt"
        git("mv", old.name, renamed.name)
        changed.write_bytes(b"staged\0")
        git("add", changed.name)
        changed.write_bytes(b"unstaged\0\xff")
        removed.unlink()
        (self.project / "link").symlink_to("missing")
        (self.project / "🐈").write_bytes(b"untracked\0")

        index = self.project / ".git/index"
        index_before = index.read_bytes()
        snapshot = capture_worktree_state(self.project)
        self.assertEqual(worktree_signature(self.project), snapshot.signature)
        self.assertEqual(snapshot, capsule_state.capture_head_and_state(self.project)[1])
        for excluded in (old.name, renamed.name, changed.name, "🐈", "*.txt", "not-present"):
            original = worktree_fingerprint_excluding_path(self.project, excluded)
            self.assertEqual(original == snapshot.fingerprint, excluded == "not-present")
        self.assertEqual(index_before, index.read_bytes())

    def test_unborn_head_partial_staging_tracks_unstaged_bytes(self):
        project = self.project / "empty"
        project.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        file = project / "new.bin"
        file.write_bytes(b"staged\0")
        subprocess.run(["git", "add", file.name], cwd=project, check=True)
        first = capture_worktree_state(project)
        file.write_bytes(b"unstaged\0\xff")
        second = capture_worktree_state(project)
        self.assertNotEqual(first.fingerprint, second.fingerprint)
        self.assertEqual(("unborn", second), capsule_state.capture_head_and_state(project))

    def test_each_fresh_capture_binds_head_to_both_status_reads(self):
        tracked = self.project / "tracked.txt"
        with patch.object(subprocess, "Popen", wraps=subprocess.Popen) as spawn:
            before = git_state(self.project)
            tracked.write_text("updated\n")
            after = git_state(self.project)
        calls = [call.args[0] for call in spawn.call_args_list]
        self.assertEqual(["status", "diff", "status"] * 2, [call[1] for call in calls])
        self.assertTrue(all("--branch" in call for call in calls if call[1] == "status"))
        self.assertNotEqual(before["worktree_fingerprint"], after["worktree_fingerprint"])
        self.assertEqual(capsule_state._capture_git_state(self.project, None)[0], after)

    def test_change_between_status_reads_retries_then_refuses(self):
        import agent_worktree_fingerprint as owner
        scan = owner.hash_git_component
        edits = []

        def change(*args, **kwargs):
            scan(*args, **kwargs)
            edits.append("edit")
            (self.project / "tracked.txt").write_text("".join(edits))

        with patch.object(owner, "hash_git_component", side_effect=change):
            with self.assertRaisesRegex(RuntimeError, "^worktree changed during execution-capsule fingerprint capture$"):
                git_state(self.project)
        self.assertEqual(owner.MAX_CAPTURE_ATTEMPTS, len(edits))

    def test_head_change_between_status_reads_cannot_pass_on_identical_bytes(self):
        import agent_worktree_fingerprint as owner
        scan = owner.hash_git_component

        def advance(*args, **kwargs):
            scan(*args, **kwargs)
            self._git("commit", "--allow-empty", "-qm", "advance")

        with patch.object(owner, "hash_git_component", side_effect=advance):
            with self.assertRaisesRegex(RuntimeError, "^git HEAD changed during execution-capsule state capture$"):
                git_state(self.project)

    def test_head_retry_still_has_its_own_worktree_retry(self):
        import agent_worktree_fingerprint as owner
        scan = owner.hash_git_component
        tracked = self.project / "tracked.txt"
        attempts = []

        def change(*args, **kwargs):
            scan(*args, **kwargs)
            attempts.append(None)
            if len(attempts) == 1:
                self._git("commit", "--allow-empty", "-qm", "advance")
            elif len(attempts) == 2:
                tracked.write_text("updated\n")

        with patch.object(owner, "hash_git_component", side_effect=change):
            observed = git_state(self.project)
        self.assertEqual(3, len(attempts))
        self.assertEqual(capsule_state._capture_git_state(self.project, None)[0], observed)

    def test_ambiguous_head_path_keeps_git_refusal(self):
        (self.project / "HEAD").write_text("ambiguous")
        with self.assertRaises(RuntimeError):
            git_state(self.project)

    def test_filename_equal_to_pinned_commit_is_not_an_ambiguous_head(self):
        head = capsule_state.git_output(self.project, "rev-parse", "--verify", "HEAD").strip()
        (self.project / head).write_text("untracked")
        expected = capsule_state._capture_git_state(self.project, None)[0]
        self.assertEqual(expected, git_state(self.project))

    def test_unchanged_record_reuses_strong_fingerprint(self) -> None:
        (self.project / "untracked.txt").write_text("local\n", encoding="utf-8")
        recorded = git_state(self.project)

        with patch(
            "agent_execution_capsule_state.capture_worktree_state",
            side_effect=AssertionError("unchanged state must not repeat the strong scan"),
        ):
            current = git_state(self.project, recorded)

        self.assertEqual(recorded, current)

    def test_same_dirty_status_with_changed_content_runs_strong_scan(self) -> None:
        tracked = self.project / "tracked.txt"
        tracked.write_text("dirty-one\n", encoding="utf-8")
        recorded = git_state(self.project)
        tracked.write_text("dirty-two\n", encoding="utf-8")

        with patch(
            "agent_execution_capsule_state.capture_worktree_state",
            wraps=capture_worktree_state,
        ) as strong_capture:
            current = git_state(self.project, recorded)

        strong_capture.assert_called_once_with(self.project)
        self.assertNotEqual(
            recorded["worktree_fingerprint"], current["worktree_fingerprint"]
        )

    def test_head_change_during_reuse_retries_instead_of_returning_stale_record(self) -> None:
        recorded = git_state(self.project)
        old_head = recorded["head"]
        new_head = "f" * 40
        refreshed = WorktreeSnapshot(fingerprint="a" * 64, signature="b" * 64)

        with patch(
            "agent_execution_capsule_state.git_output",
            side_effect=[old_head, new_head, new_head, new_head],
        ), patch(
            "agent_execution_capsule_state.worktree_signature",
            return_value=recorded["worktree_signature"],
        ), patch(
            "agent_execution_capsule_state.capture_worktree_state",
            return_value=refreshed,
        ) as strong_capture:
            current = git_state(self.project, recorded)

        strong_capture.assert_called_once_with(self.project)
        self.assertEqual(new_head, current["head"])
        self.assertEqual(refreshed.fingerprint, current["worktree_fingerprint"])

    def test_same_size_replacement_with_restored_mtime_invalidates_signature(self) -> None:
        local = self.project / "untracked.txt"
        local.write_text("first\n", encoding="utf-8")
        before = local.stat()
        signature = worktree_signature(self.project)

        local.unlink()
        local.write_text("other\n", encoding="utf-8")
        os.utime(local, ns=(before.st_atime_ns, before.st_mtime_ns))

        self.assertNotEqual(signature, worktree_signature(self.project))

    def test_untracked_file_count_limit_stops_strong_scan(self) -> None:
        (self.project / "one.txt").write_text("1", encoding="utf-8")
        (self.project / "two.txt").write_text("2", encoding="utf-8")

        with patch("agent_worktree_fingerprint.MAX_UNTRACKED_FILES", 1):
            with self.assertRaises(WorktreeFingerprintLimitExceeded):
                capture_worktree_state(self.project)

    def test_untracked_byte_limit_stops_signature_and_strong_scan(self) -> None:
        (self.project / "large.bin").write_bytes(b"1234")

        with patch("agent_worktree_fingerprint.MAX_UNTRACKED_BYTES", 3):
            with self.assertRaises(WorktreeFingerprintLimitExceeded):
                worktree_signature(self.project)
            with self.assertRaises(WorktreeFingerprintLimitExceeded):
                capture_worktree_state(self.project)

    def test_staged_object_change_invalidates_signature(self) -> None:
        tracked = self.project / "tracked.txt"
        tracked.write_text("staged-one\n", encoding="utf-8")
        self._git("add", "tracked.txt")
        signature = worktree_signature(self.project)
        tracked.write_text("staged-two\n", encoding="utf-8")
        self._git("add", "tracked.txt")

        self.assertNotEqual(signature, worktree_signature(self.project))

    def test_staging_the_same_tracked_bytes_preserves_state_identity(self) -> None:
        tracked = self.project / "tracked.txt"
        tracked.write_text("changed\n", encoding="utf-8")
        before = capture_worktree_state(self.project)

        self._git("add", "tracked.txt")

        self.assertEqual(before, capture_worktree_state(self.project))

    def test_staging_the_same_new_file_preserves_state_identity(self) -> None:
        (self.project / "new.txt").write_text("new\n", encoding="utf-8")
        before = capture_worktree_state(self.project)

        self._git("add", "new.txt")

        self.assertEqual(before, capture_worktree_state(self.project))

    def test_staging_the_same_rename_preserves_state_identity(self) -> None:
        (self.project / "tracked.txt").rename(self.project / "moved.txt")
        before = capture_worktree_state(self.project)

        self._git("add", "--all")

        self.assertEqual(before, capture_worktree_state(self.project))

    def test_untracked_symlink_removal_during_capture_retries_safely(self) -> None:
        local = self.project / "local-link"
        local.symlink_to("missing-target")
        original_readlink = os.readlink

        def raced_readlink(path: Path) -> str:
            if path == local:
                local.unlink(missing_ok=True)
                raise FileNotFoundError(path)
            return original_readlink(path)

        with patch("agent_worktree_fingerprint.os.readlink", raced_readlink):
            snapshot = capture_worktree_state(self.project)

        self.assertRegex(snapshot.fingerprint, r"^[0-9a-f]{64}$")

    def test_pathspec_capture_measures_only_in_scope_paths_ignoring_large_untracked_renders(self) -> None:
        (self.project / "src").mkdir()
        (self.project / "src" / "a.js").write_text("export const a = 1;\n", encoding="utf-8")
        (self.project / "src" / "b.js").write_text("export const b = 2;\n", encoding="utf-8")
        (self.project / "renders").mkdir()
        (self.project / "renders" / "frame0001.png").write_bytes(b"x" * 1024)

        with patch("agent_worktree_fingerprint.MAX_UNTRACKED_BYTES", 200):
            # Positive case: pathspec covering only the 2 in-scope source files succeeds.
            scoped = capture_worktree_state(self.project, paths=["src/a.js", "src/b.js"])
            self.assertRegex(scoped.fingerprint, r"^[0-9a-f]{64}$")
            state = git_state(self.project, paths=["src/a.js", "src/b.js"])
            self.assertEqual(scoped.fingerprint, state["worktree_fingerprint"])
            reused = git_state(self.project, state, paths=["src/a.js", "src/b.js"])
            self.assertEqual(state, reused)
            proj_state, _ = git_states_for_paths(
                self.project, self.project, project_paths=["src/a.js", "src/b.js"]
            )
            self.assertEqual(scoped.fingerprint, proj_state["worktree_fingerprint"])

            # Negative control 1: full-repo capture still enforces the byte limit.
            with self.assertRaises(WorktreeFingerprintLimitExceeded) as full_err:
                capture_worktree_state(self.project)
            message = str(full_err.exception)
            self.assertIn("untracked byte size exceeds execution-capsule limit", message)
            self.assertIn(".gitignore", message)
            self.assertIn(".git/info/exclude", message)
            self.assertNotIn("delete ", message.lower())
            self.assertNotIn("remove ", message.lower())

            # Negative control 2: an oversized file INSIDE the pathspec still fails.
            with self.assertRaises(WorktreeFingerprintLimitExceeded):
                capture_worktree_state(self.project, paths=["renders/frame0001.png"])

    def test_pathspec_review_workflow_validation_persists_and_reuses_scoped_state(self) -> None:
        from agent_review_attestation import ReviewAttestation

        (self.project / "src").mkdir()
        (self.project / "src" / "a.js").write_text("export const a = 1;\n", encoding="utf-8")
        (self.project / "src" / "out_of_scope.js").write_text("export const b = 1;\n", encoding="utf-8")
        self._git("add", "src/out_of_scope.js")
        self._git("commit", "-m", "track out_of_scope")
        (self.project / "renders").mkdir()
        (self.project / "renders" / "big.bin").write_bytes(b"x" * 1024)
        evidence = self.project / ".moru" / "preflight.json"
        evidence.parent.mkdir(parents=True, exist_ok=True)
        route = {"command": "bugfix", "gates": ["tests", "review hook"]}
        preflight = {"agent_run_id": "run1", "route": route}
        evidence.write_text(json.dumps(preflight) + "\n", encoding="utf-8")

        with patch("agent_worktree_fingerprint.MAX_UNTRACKED_BYTES", 200):
            states = record_successful_review_workflow_validation(
                self.project,
                self.project,
                evidence,
                {"returncode": 0},
                {"returncode": 0},
                "pathspec: src/a.js",
                review_paths=["src/a.js"],
            )
            self.assertIsNotNone(states)
            attestation = ReviewAttestation.record(
                project=self.project,
                rules=self.project,
                evidence_path=evidence,
                preflight=preflight,
                review_scope="pathspec: src/a.js",
                review_paths=["src/a.js"],
                changed_path_count=1,
                checks={
                    "review_outcome": "pass",
                    "workflow_validate": {"returncode": 0},
                    "diff_check": {"returncode": 0},
                    "vibeguard": {"returncode": 0, "overall": {"status": "Ready"}},
                    "worktree_unchanged": True,
                },
                git_records=states,
            )
            ledger_fields = ReviewAttestation.ledger_fields(attestation)
            reused = reusable_review_workflow_validation(self.project, self.project)
            self.assertIsNotNone(reused)
            self.assertTrue(reused["reused"])
            self.assertEqual(
                [],
                ReviewAttestation.failures(
                    project=self.project,
                    rules=self.project,
                    evidence_path=evidence,
                    route=route,
                    ledger_fields=ledger_fields,
                    ledger_source="review",
                ),
            )
            # I6 integration negative control: editing an OUT-OF-SCOPE tracked file
            # after pathspec review MUST invalidate BOTH workflow validation reuse AND
            # review attestation freshness for finish!
            (self.project / "src" / "out_of_scope.js").write_text(
                "export const b = 999;\n", encoding="utf-8"
            )
            self.assertIsNone(reusable_review_workflow_validation(self.project, self.project))
            stale_failures = ReviewAttestation.failures(
                project=self.project,
                rules=self.project,
                evidence_path=evidence,
                route=route,
                ledger_fields=ledger_fields,
                ledger_source="review",
            )
            self.assertTrue(
                any("worktree binding is stale" in f for f in stale_failures),
                stale_failures,
            )

    def _git(self, *args: str) -> None:
        subprocess.run(
            ["git", *args],
            cwd=self.project,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )


if __name__ == "__main__":
    unittest.main()
