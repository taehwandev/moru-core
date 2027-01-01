import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_retire_delivery as delivery
import agent_checkout_archive as archive


class MarkerBatchTests(unittest.TestCase):
    first = '앱\tone/build.gradle.kts'.encode()
    names = [first, b'swift/Package.swift', b'game/ProjectSettings/ProjectVersion.txt']
    directories = ['앱\tone/build'.encode(), '앱\tone/.gradle'.encode(), b'swift/.build', b'game/.utmp']

    def _check(self, listing, reply, *, directories=None):
        status = b''.join(b'!! ' + directory + b'/\0' for directory in (directories or self.directories))
        calls = []

        def git(work, *args):
            if args[0] == 'status':
                return status
            self.assertEqual(args[:5], ('--literal-pathspecs', 'ls-files', '--stage', '-z', '--'))
            calls.append(args[5:])
            return listing

        with tempfile.TemporaryDirectory() as root, patch.object(
            delivery.NativeProbe, 'request', return_value=reply,
        ) as probe:
            leftovers = archive.checkout_leftovers(Path(root), git, marker_probe=delivery._marker_offsets)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(calls[0]), len(set(calls[0])))
        return leftovers, probe

    @staticmethod
    def _row(name, *, mode=b'100644', stage=b'0'):
        return mode + b' ' + b'a' * 40 + b' ' + stage + b'\t' + name + b'\0'

    def test_original_byte_offsets_cover_shared_and_multibyte_names(self):
        first, swift, game = map(self._row, self.names)
        listing = first + swift + game
        reply = {'offsets': [0, 0, len(first), len(first + swift)]}
        with patch.object(archive, '_regular_marker', wraps=archive._regular_marker) as verified:
            leftovers, probe = self._check(listing, reply)
        self.assertEqual(leftovers, [])
        self.assertEqual([call.args[0] for call in verified.call_args_list],
                         [row[:-1] for row in (first, first, swift, game)])
        self.assertEqual(probe.call_args.args[:2], ('--completion-probe', 'checkout-retirement'))
        self.assertEqual(probe.call_args.args[2]['build_index'], listing.decode())
        for bad in (None, {'offsets': [False] * 4}, {'offsets': [-1]}, {'value': 'attached'}):
            self.assertEqual(self._check(listing, bad)[0], [])

    def test_forged_witnesses_cannot_cover_untracked_symlink_or_conflicted_paths(self):
        first, swift, game = map(self._row, self.names)
        base = first + swift
        forged = self._row(b'other\t' + game[:-1])
        for tail, offset in (
            (b'', 0), (self._row(self.names[-1], mode=b'120000'), len(base)),
            (self._row(self.names[-1], stage=b'2'), len(base)),
            (game.replace(b'a' * 40, b'bad'), len(base)),
            (game.replace(b'a' * 40, b'g' * 64), len(base)),
            (forged, len(base) + forged.index(game)),
        ):
            reply = {'offsets': [0, 0, len(first), offset]}
            self.assertEqual(self._check(base + tail, reply)[0], ['!! game/.utmp/'])

    def test_sha256_markers_are_supported_with_or_without_a_witness(self):
        rows = [self._row(name).replace(b'a' * 40, b'b' * 64) for name in self.names]
        for reply in (None, {'offsets': [0, 0, len(rows[0]), len(rows[0] + rows[1])]}):
            self.assertEqual(self._check(b''.join(rows), reply)[0], [])

    def test_undecodable_path_uses_original_git_bytes_without_another_read(self):
        listing = b''.join(map(self._row, self.names + [b'\xff/Package.swift']))
        leftovers, probe = self._check(listing, None, directories=self.directories + [b'\xff/.build'])
        self.assertEqual(leftovers, [])
        probe.assert_not_called()

    def test_partial_listing_never_authorizes_removal(self):
        listing = b''.join(map(self._row, self.names))[:-1]
        leftovers, probe = self._check(listing, None)
        self.assertEqual(len(leftovers), 4)
        probe.assert_not_called()

    def test_small_and_oversized_groups_use_individual_literal_paths(self):
        for count in (3, 129):
            status = b''.join(f'!! pkg{i}/build/\0'.encode() for i in range(count))
            with tempfile.TemporaryDirectory() as root, patch.object(delivery, '_git') as git, \
                    patch.object(delivery, '_marker_offsets') as probe:
                git.side_effect = [status] + [self._row(f'pkg{i}/build.gradle'.encode()) for i in range(count)]
                self.assertEqual([], archive.checkout_leftovers(Path(root), git, marker_probe=probe))
                self.assertEqual(git.call_count, count + 1)
                probe.assert_not_called()


class RetirementTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.repo, self.work, self.remote = root / "repo", root / "task", root / "origin"
        self.branch = "tester/fix/topic"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Tester")
        self.git("config", "user.email", "tester@example.org")
        (self.repo / ".gitignore").write_text(".moru/\n")
        self.git("add", ".")
        self.git("commit", "-qm", "initial")
        self.git("clone", "-q", "--bare", ".", str(self.remote))
        self.git("remote", "add", "origin", str(self.remote))
        self.git("worktree", "add", "-b", self.branch, str(self.work))
        self.tip = self.git("rev-parse", "HEAD")
        self.git("push", "origin", self.branch)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, capture_output=True,
                              check=True, text=True).stdout.strip()

    def cleanup(self, **options):
        with patch.object(delivery, "_forge"):
            delivery.retire(self.repo, self.work, self.branch, self.tip, **options)

    def test_local_default_preserves_origin_and_archives_evidence(self):
        self.run_receipt()
        (self.repo / ".git/info/exclude").write_text("macos/.build/\n.vibeguard/\n")
        build = self.work / "macos/.build"
        build.mkdir(parents=True)
        (build / "product").touch()
        audit = self.work / ".vibeguard"
        audit.mkdir()
        (audit / "report").touch()
        self.cleanup()
        self.assertFalse(self.work.exists())
        self.assertFalse(self.git("branch", "--list", self.branch))
        self.assertIn(self.tip, self.git("ls-remote", "origin", self.branch))
        archive = next((self.repo / ".moru" / "cleanup-archives").iterdir())
        self.assertEqual("proof", (archive / "runs/receipt").read_text())
        self.assertTrue((archive / ".vibeguard/report").is_file())
        self.assertFalse((archive / "macos").exists())
        self.cleanup(delete_remote=True)
        self.assertFalse(self.git("ls-remote", "origin", self.branch))

    def test_failed_integration_preserves_lock_and_task(self):
        main = self.git("rev-parse", "main")
        (self.work / "change").write_text("task")
        self.git("-C", str(self.work), "add", "change")
        self.git("-C", str(self.work), "commit", "-qm", "task")
        self.tip = self.git("-C", str(self.work), "rev-parse", "HEAD")
        lock = self.repo / ".git/index.lock"
        lock.write_text("in use")
        with self.assertRaisesRegex(ValueError, "could not acquire .git/index.lock"):
            self.cleanup(integrate=True)
        self.assertEqual("in use", lock.read_text())
        self.assertEqual(main, self.git("rev-parse", "main"))
        self.assertEqual(self.tip, self.git("rev-parse", self.branch))
        self.assertTrue(self.work.is_dir())

    def test_retirement_allows_ignored_build_directories_only_with_tracked_project_markers(self):
        markers = ("unity/ProjectSettings/ProjectVersion.txt", "swift/Package.swift",
                   "gradle/settings.gradle.kts", "gradle/app/build.gradle.kts")
        for name in markers:
            marker = self.repo / name
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
        (self.repo / ".gitignore").write_text(".moru/\n.utmp/\n.build/\n.gradle/\nbuild/\n")
        self.git("add", ".")
        self.git("commit", "-qm", "project markers")
        self.git("-C", str(self.work), "merge", "--ff-only", "main")
        self.tip = self.git("rev-parse", "main")
        for name in ("unity/.utmp", "swift/.build", "gradle/.gradle", "gradle/app/build"):
            output = self.work / name
            output.mkdir()
            (output / "generated").touch()

        unrelated = self.work / "private/build"
        unrelated.mkdir(parents=True)
        (unrelated / "keep").touch()
        with self.assertRaisesRegex(ValueError, "ignored files require inspection"):
            self.cleanup(local_only=True)
        self.assertTrue((unrelated / "keep").exists())
        unrelated.rename(self.repo.parent / "retained")
        marker = self.work / markers[-1]
        marker.write_text("tracked change")
        with self.assertRaisesRegex(ValueError, "uncommitted or untracked changes"):
            self.cleanup(local_only=True)
        marker.write_text("")
        with patch.object(delivery, "_git", wraps=delivery._git) as git:
            self.cleanup(local_only=True)
        # Once per clean check, including the recheck immediately before removal.
        self.assertEqual(3, sum(call.args[1:4] == ("--literal-pathspecs", "ls-files", "--stage")
                                for call in git.call_args_list))
        self.assertFalse(self.work.exists())

    def test_retirement_recognizes_extended_kotlin_unity_and_swiftpm_caches_and_rejects_secrets(self):
        import agent_checkout_judgment as judgment

        markers = ("unity/ProjectSettings/ProjectVersion.txt", "swift/Package.swift",
                   "gradle/settings.gradle.kts", "gradle/app/build.gradle.kts")
        for name in markers:
            marker = self.repo / name
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
        (self.repo / ".gitignore").write_text(
            ".moru/\n.kotlin/\n.swiftpm/\nLibrary/\nTemp/\nLogs/\nobj/\n.env\n*.key\nuser-output/\n"
        )
        self.git("add", ".")
        self.git("commit", "-qm", "extended project markers")
        self.git("-C", str(self.work), "merge", "--ff-only", "main")
        self.tip = self.git("rev-parse", "main")

        caches = (
            "gradle/.kotlin",
            "gradle/app/.kotlin",
            "unity/Library",
            "unity/Temp",
            "unity/Logs",
            "unity/obj",
            "swift/.swiftpm",
        )
        for name in caches:
            output = self.work / name
            output.mkdir(parents=True, exist_ok=True)
            (output / "generated").touch()
            self.assertTrue(judgment._generated_checkout_path(self.work, name + "/"))

        self.assertEqual([], archive.checkout_leftovers(self.work, delivery._git))

        for bad_dir in ("unrelated/Library", "unrelated/Temp", "unrelated/Logs",
                        "unrelated/obj", "unrelated/.kotlin", "unrelated/.swiftpm",
                        "unity/user-output"):
            bad = self.work / bad_dir
            bad.mkdir(parents=True, exist_ok=True)
            (bad / "keep").touch()
            self.assertFalse(judgment._generated_checkout_path(self.work, bad_dir + "/"))
            with self.assertRaisesRegex(ValueError, "ignored files require inspection"):
                self.cleanup(local_only=True)
            (bad / "keep").unlink()
            bad.rmdir()

        for secret in ("unity/.env", "gradle/signing.key", "swift/.env"):
            path = self.work / secret
            path.write_text("do-not-delete")
            self.assertFalse(judgment._generated_checkout_path(self.work, secret))
            with self.assertRaisesRegex(ValueError, "ignored files require inspection"):
                self.cleanup(local_only=True)
            path.unlink()

        self.cleanup(local_only=True)
        self.assertFalse(self.work.exists())

    def test_merge_diagnostics_do_not_expose_stderr(self):
        for command, error, message in (
            ("merge", b"Unable to create '/private/.git/index.lock'", "could not acquire"),
            ("merge", b"Unable to create '.git/index.lock'", "could not acquire"),
            ("merge", b"Unable to create '/private/.git/index.lock.old'", "merge failed"),
            ("merge", b"Not possible to fast-forward, aborting.", "cannot fast-forward"),
            ("merge", b"Unable to create '/private/refs/heads/index.lock'", "merge failed"),
            ("fetch", b"Unable to create '/private/.git/index.lock'", "fetch failed"),
        ):
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                    [], 1, stderr=error + b" private-details")):
                with self.assertRaisesRegex(ValueError, message) as failure:
                    delivery._git(self.repo, command, "--ff-only", self.tip)
                self.assertNotIn("private", str(failure.exception))

    def test_integration_automatically_retires_only_the_local_pair(self):
        self.git("-C", str(self.work), "commit", "--allow-empty", "-qm", "task")
        self.tip = self.git("-C", str(self.work), "rev-parse", "HEAD")
        self.cleanup(integrate=True)
        self.assertEqual(self.tip, self.git("rev-parse", "main"))
        self.assertFalse(self.work.exists())
        self.assertFalse(self.git("branch", "--list", self.branch))
        self.assertTrue(self.git("ls-remote", "origin", self.branch))

    def test_local_only_preserves_unrelated_staged_unstaged_and_untracked_files(self):
        self.git("commit", "--allow-empty", "-qm", "later integration")
        main = self.git("rev-parse", "HEAD")
        tracked = self.repo / ".gitignore"
        tracked.write_text(".moru/\nstaged/\n")
        self.git("add", ".gitignore")
        tracked.write_text(".moru/\nstaged/\nworking/\n")
        (self.repo / "private").write_text("unchanged")
        before = self.git("status", "--porcelain")
        staged = self.git("write-tree")
        self.cleanup(local_only=True)
        self.assertFalse(self.work.exists())
        self.assertFalse(self.git("branch", "--list", self.branch))
        self.assertEqual(main, self.git("rev-parse", "HEAD"))
        self.assertEqual(staged, self.git("write-tree"))
        self.assertEqual(before, self.git("status", "--porcelain"))
        self.assertEqual(tracked.read_text(), ".moru/\nstaged/\nworking/\n")
        self.assertEqual((self.repo / "private").read_text(), "unchanged")
        self.assertIn(self.tip, self.git("ls-remote", "origin", self.branch))

    def test_dirty_primary_never_permits_merging_remote_cleanup_or_unmerged_discard(self):
        (self.repo / "private").write_text("keep")
        for mode in ({}, {"integrate": True}, {"delete_remote": True}):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "dirty integration checkout"):
                self.cleanup(**mode)
        self.git("-C", str(self.work), "commit", "--allow-empty", "-qm", "not integrated")
        self.tip = self.git("-C", str(self.work), "rev-parse", "HEAD")
        with patch.object(delivery, "integration_evidence", return_value="ancestry"), \
                self.assertRaisesRegex(ValueError, "exact local ancestry"):
            self.cleanup(local_only=True)
        self.assertEqual(self.tip, self.git("rev-parse", self.branch))
        self.assertTrue(self.work.exists())

    def test_local_only_still_protects_dirty_and_locked_task_and_moving_main(self):
        (self.repo / "private").touch()
        (self.work / "keep").touch()
        with self.assertRaises(ValueError):
            self.cleanup(local_only=True)
        (self.work / "keep").unlink()
        self.git("worktree", "lock", str(self.work))
        with self.assertRaises(ValueError):
            self.cleanup(local_only=True)
        self.git("worktree", "unlock", str(self.work))
        with patch.object(delivery, "_archive", side_effect=lambda *_: self.git(
                "commit", "--allow-empty", "-qm", "moved main")), \
                self.assertRaisesRegex(ValueError, "integration branch moved"):
            self.cleanup(local_only=True)
        self.assertTrue(self.work.exists())
        self.assertEqual(self.tip, self.git("rev-parse", self.branch))

    def test_primary_index_must_never_own_files_inside_nested_task(self):
        nested = self.repo / ".moru/worktrees/task"
        nested.parent.mkdir(parents=True)
        self.git("worktree", "move", str(self.work), str(nested))
        self.work = nested
        oid = self.git("rev-parse", "HEAD:.gitignore")
        self.git("update-index", "--add", "--cacheinfo", f"100644,{oid},.moru/worktrees/task/.gitignore")
        with self.assertRaisesRegex(ValueError, "tracks files inside"):
            self.cleanup(local_only=True)
        self.assertTrue(self.work.exists())
        self.git("update-index", "--force-remove", ".moru/worktrees/task/.gitignore")
        (self.repo / "other").touch()
        self.cleanup(local_only=True)
        self.assertFalse(self.work.exists())
        self.assertTrue((self.repo / "other").exists())

    def test_conflict_in_primary_index_prevents_local_retirement(self):
        oid = self.git("rev-parse", "HEAD:.gitignore")
        subprocess.run(["git", "update-index", "--index-info"], cwd=self.repo, check=True,
                       input=f"100644 {oid} 2\tconflict\n", text=True)
        with self.assertRaisesRegex(ValueError, "unresolved integration checkout"):
            self.cleanup(local_only=True)
        self.assertTrue(self.work.exists())
        self.assertIn("conflict", self.git("ls-files", "--unmerged"))

    def test_published_retirement_works_with_diverged_local_main(self):
        self.git("-C", str(self.work), "commit", "--allow-empty", "-qm", "published task")
        self.tip = self.git("-C", str(self.work), "rev-parse", "HEAD")
        self.git("push", "origin", self.branch, f"{self.tip}:main")
        self.git("commit", "--allow-empty", "-qm", "unpublished main")
        local = self.git("rev-parse", "main")
        self.cleanup()
        self.assertEqual(local, self.git("rev-parse", "main"))
        self.assertFalse(self.work.exists())
        self.assertFalse(self.git("branch", "--list", self.branch))

    def test_perf_requires_integration_then_retires_only_the_local_pair(self):
        self.branch = "tester/perf/page-source-size"
        self.git("-C", str(self.work), "branch", "-m", self.branch)
        (self.work / "perf").write_text("unpublished\n")
        self.git("-C", str(self.work), "add", "perf")
        self.git("-C", str(self.work), "commit", "-qm", "perf")
        self.tip = self.git("-C", str(self.work), "rev-parse", "HEAD")
        self.git("push", "origin", self.branch)
        with self.assertRaisesRegex(ValueError, "expected owner/type/task"):
            self.cleanup(delete_remote=True)
        with self.assertRaisesRegex(ValueError, "not integrated"):
            self.cleanup(local_only=True)
        self.assertTrue(self.work.exists())
        self.git("merge", "--ff-only", self.tip)
        self.cleanup(local_only=True)
        self.assertFalse(self.work.exists())
        self.assertFalse(self.git("branch", "--list", self.branch))
        self.assertIn(self.tip, self.git("ls-remote", "origin", self.branch))

    def test_other_documented_work_units_support_local_integration(self):
        for unit in ("build", "ci", "security", "release", "spike"):
            with self.subTest(unit=unit):
                branch = f"tester/{unit}/topic"
                path = self.repo.parent / unit
                self.git("worktree", "add", "-b", branch, str(path))
                with patch.object(delivery, "_forge"):
                    delivery.retire(self.repo, path, branch, self.tip, integrate=True)
                self.assertFalse(path.exists())
                self.assertFalse(self.git("branch", "--list", branch))

    def test_invalid_and_protected_branches_stop_before_forge_access(self):
        with patch.object(delivery, "_forge") as forge:
            for name in ("main", "release/fix/topic", "perf/topic", "tester/unknown/topic"):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    delivery.retire(self.repo, self.work, name, self.tip, local_only=True)
            forge.assert_not_called()
        self.assertTrue(self.work.exists())

    def test_resolve_registered_branch_requires_exact_tip_and_linked_checkout(self):
        resolve = delivery.registered_checkout
        self.assertEqual(self.work, resolve(self.repo, self.branch, self.tip))
        for branch, tip in ((self.branch, "0" * 40), ("main", self.tip), ("unknown", self.tip)):
            with self.assertRaises(ValueError):
                resolve(self.repo, branch, tip)

    def test_remote_and_local_cleanup(self):
        self.git("branch", "--set-upstream-to", "origin/" + self.branch, self.branch)
        self.cleanup(delete_remote=True)
        self.assertFalse(self.git("ls-remote", "origin", self.branch))
        self.assertFalse(self.work.exists())
        self.assertFalse(self.git("branch", "--list", self.branch))
        self.assertFalse(self.git("branch", "-r", "--list", "origin/" + self.branch))
        self.assertIn(self.tip, self.git("ls-remote", "origin", "main"))

    def test_stale_dead_shell_run_does_not_block_retirement_while_live_owner_blocks(self):
        import os
        run_dir = self.work / ".moru/shell-runs/dead-run"
        run_dir.mkdir(parents=True)
        # Live current PID blocks retirement.
        (run_dir / "status.json").write_text(json.dumps({"state": "starting", "ownerPid": os.getpid()}))
        with self.assertRaisesRegex(ValueError, "active build"):
            self.cleanup(local_only=True)
        self.assertTrue(self.work.exists())
        # Dead PID does not block retirement.
        (run_dir / "status.json").write_text(json.dumps({"state": "starting", "ownerPid": 99999999}))
        self.git("merge", "--ff-only", self.tip)
        self.cleanup(local_only=True)
        self.assertFalse(self.work.exists())
        self.assertFalse(self.git("branch", "--list", self.branch))

    def test_dirty_and_locked_preserve_everything(self):
        self.git("worktree", "lock", str(self.work))
        with self.assertRaises(ValueError):
            self.cleanup(delete_remote=True)
        self.git("worktree", "unlock", str(self.work))
        (self.work / "keep").write_text("work")
        with self.assertRaises(ValueError):
            self.cleanup(delete_remote=True)
        self.assertIn(self.tip, self.git("ls-remote", "origin", self.branch))
        self.assertTrue(self.work.exists())

    def test_lease_rejects_racing_remote_update(self):
        self.git("commit", "--allow-empty", "-qm", "other")
        self.git("push", "origin", "main")
        moved = self.git("rev-parse", "HEAD")
        original = delivery._remote

        def race(*args):
            seen = original(*args)
            self.git("push", "origin", "main:refs/heads/" + self.branch)
            return seen

        with patch.object(delivery, "_remote", race), self.assertRaises(ValueError):
            self.cleanup(delete_remote=True)
        self.assertIn(moved, self.git("ls-remote", "origin", self.branch))
        self.assertTrue(self.work.exists())

    def test_unmerged_tip_and_ignored_work_block_deletion(self):
        receipt = self.run_receipt()
        (self.work / "pending").write_text("unpublished\n")
        self.git("-C", str(self.work), "add", "pending")
        self.git("-C", str(self.work), "commit", "-qm", "pending")
        self.tip = self.git("-C", str(self.work), "rev-parse", "HEAD")
        with self.assertRaises(ValueError):
            self.cleanup(local_only=True)
        self.assertEqual("proof", receipt.read_text())
        self.git("merge", "--ff-only", self.tip)
        (self.repo / ".git/info/exclude").write_text("private.tmp\n")
        (self.work / "private.tmp").write_text("keep")
        with self.assertRaisesRegex(ValueError, "ignored"):
            self.cleanup(local_only=True)
        self.assertTrue(self.work.exists())
        self.assertEqual("proof", receipt.read_text())

    def run_receipt(self):
        path = self.work / ".moru/runs/receipt"
        path.parent.mkdir(parents=True)
        path.write_text("proof")
        return path

    def repair_receipt(self):
        directory = self.work / ".moru/repair-verification"
        directory.mkdir(parents=True)
        core = dict(schema_version=1, checkpoint="tests", failure_signature="failure",
                    preflight_evidence_sha256="a" * 64, route_fingerprint="route",
                    target_scope="project", target_relative="script.py", target_sha256="b" * 64,
                    verification_kind="py_compile", test_selector="", returncode=0, status="SUCCESS")
        digest = hashlib.sha256(json.dumps(core, sort_keys=True, separators=(",", ":")).encode())
        receipt_id = digest.hexdigest()[:24]
        path = directory / f"{receipt_id}.json"
        path.write_text(json.dumps(dict(core, receipt_id=receipt_id, created_at="2026-12-23T00:00:00Z")))
        return path

    def test_repair_verification_is_archived_with_merged_checkout(self):
        path = self.repair_receipt()
        original = path.read_bytes()
        self.cleanup()
        archive, = (self.repo / ".moru/cleanup-archives").iterdir()
        self.assertEqual(original, (archive / "repair-verification" / path.name).read_bytes())
        self.assertFalse(self.work.exists())
        self.assertFalse(self.git("branch", "--list", self.branch))

    def test_repair_directory_with_unverified_content_keeps_checkout(self):
        path = self.repair_receipt()
        other = path.parent / "notes"
        other.write_text("private")
        with self.assertRaisesRegex(ValueError, "ignored"):
            self.cleanup()
        self.assertEqual(other.read_text(), "private")
        other.unlink()
        other.symlink_to(path)
        with self.assertRaisesRegex(ValueError, "ignored"):
            self.cleanup()
        other.unlink()
        path.write_text(path.read_text().replace("SUCCESS", "FAIL"))
        with self.assertRaisesRegex(ValueError, "ignored"):
            self.cleanup()
        self.assertTrue(path.is_file())
        self.assertEqual(self.tip, self.git("rev-parse", self.branch))

    def test_unknown_ignored_metadata_is_preserved_with_run_records(self):
        receipt = self.run_receipt()
        private = self.work / ".moru/.env"
        private.touch()
        with self.assertRaisesRegex(ValueError, "ignored"):
            self.cleanup()
        self.assertEqual("proof", receipt.read_text())
        self.assertTrue(private.exists())
        self.assertEqual(self.tip, self.git("rev-parse", self.branch))

    def test_mid_archive_failure_restores_records_and_keeps_checkout(self):
        receipt = self.run_receipt()
        (receipt.parents[1] / "hq").mkdir()
        rename = Path.rename
        moved = []

        def fail_second_archive_move(source, destination):
            if source.parent == receipt.parents[1]:
                if moved:
                    raise OSError("simulated archive failure")
                moved.append(source)
            return rename(source, destination)

        with patch.object(Path, "rename", fail_second_archive_move), self.assertRaises(OSError):
            self.cleanup()
        self.assertEqual("proof", receipt.read_text())
        self.assertTrue((receipt.parents[1] / "hq").is_dir())
        self.assertEqual(self.tip, self.git("rev-parse", self.branch))

    def test_foreign_owner_and_open_pr_refused(self):
        url = "https://github.com/tester/repo.git"
        with patch.object(delivery, "_run", return_value=b"other"), self.assertRaises(ValueError):
            delivery._forge(self.repo, url, self.branch, "main", self.tip)
        with patch.object(delivery, "_run", side_effect=[b"tester", b'[{"merged_at":null}]']):
            with self.assertRaises(ValueError):
                delivery._forge(self.repo, url, self.branch, "main", self.tip)
