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
