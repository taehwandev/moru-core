import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import agent_retire_archives as archives  # noqa: E402
from agent_checkout_judgment import retirement_allowed, retirement_evidence  # noqa: E402
from agent_retire_archives import retire_archives  # noqa: E402
from claude_pretool_checkout_removal import checkout_removal_denial  # noqa: E402

BASE = "refs/remotes/origin/main"
TASK = "owner/feat/icon"
CARRIER = "owner/feat/renewal"


class Repo(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        top = Path(temp.name).resolve()
        self.origin, self.root = top / "origin.git", top / "repo"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.root)], check=True)
        for key, value in (("user.name", "t"), ("user.email", "t@example.com"),
                           ("core.hooksPath", "/dev/null"), ("commit.gpgsign", "false")):
            self.git("config", key, value)
        self.commit("base.txt", "base")
        self.git("remote", "add", "origin", str(self.origin))
        self.git("push", "-q", "origin", "main")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, name, text):
        (self.root / name).write_text(text)
        self.git("add", name)
        self.git("commit", "-qm", f"{name} {text}")
        return self.git("rev-parse", "HEAD")


class CarrierTests(Repo):
    def branches(self, picked=2, amend=False):
        self.git("switch", "-qc", TASK)
        commits = [self.commit("one.txt", "one"), self.commit("two.txt", "two")]
        self.git("switch", "-qc", CARRIER, "main")
        self.commit("other.txt", "other")
        for commit in commits[:picked]:
            self.git("cherry-pick", commit)
        if amend:
            self.commit("two.txt", "changed later")
        self.git("switch", "-q", "main")
        return commits[-1]

    def denial(self, command):
        return checkout_removal_denial(command.split(), self.root, session={})

    def test_picked_branch_is_deletable(self):
        tip = self.branches()
        self.assertEqual(f"carried by refs/heads/{CARRIER}",
                         retirement_evidence(self.root, tip, BASE, TASK))
        self.assertEqual("", self.denial(f"git branch -D {TASK}"))

    def test_partially_carried_branch_is_kept(self):
        self.assert_kept(self.branches(picked=1))

    def test_different_content_is_kept(self):
        self.assert_kept(self.branches(amend=True))

    def assert_kept(self, tip):
        self.assertFalse(retirement_allowed(self.root, tip, BASE, branch=TASK, session={}))
        self.assertIn("unmerged", self.denial(f"git branch -D {TASK}"))

    def test_carrier_deleted_together_is_not_evidence(self):
        self.branches()
        for command in (f"git branch -D {TASK} {CARRIER}",
                        f"git branch -D {TASK} && git branch -D {CARRIER}"):
            self.assertIn("unmerged", self.denial(command), command)

    def test_protected_branch_is_kept(self):
        self.branches()
        self.git("branch", "trunk", TASK)
        self.assertIn("protected", self.denial("git branch -D trunk"))

    def test_unpublished_local_main_is_not_a_carrier(self):
        tip = self.branches(picked=0)
        self.git("merge", "-q", "--ff-only", TASK)
        self.git("branch", "-qD", CARRIER)
        self.assertIsNone(retirement_evidence(self.root, tip, BASE, TASK))

    def test_stale_remote_carrier_is_not_evidence(self):
        tip = self.branches()
        self.git("push", "-q", "origin", CARRIER)
        self.git("branch", "-qD", CARRIER)
        self.assertTrue(retirement_evidence(self.root, tip, BASE, TASK))
        subprocess.run(["git", "-C", str(self.origin), "branch", "-qD", CARRIER], check=True)
        self.assertIsNone(retirement_evidence(self.root, tip, BASE, TASK))


class DraftExpiryTests(Repo):
    def draft(self, *, days=15, **change):
        item = self.root / ".moru/cleanup-archives/draft-hq-subreq-9-abcd1234"
        item.mkdir(parents=True, exist_ok=True)
        (item / "work.patch").write_text("superseded draft\n")
        record = {"checkout": "hq-subreq-9", "main": self.git("rev-parse", "HEAD"), **change}
        (item / "inventory.json").write_text(json.dumps(record))
        stamp = time.time() - days * 86400
        os.utime(item, (stamp, stamp))
        return item

    def assert_draft_kept(self, item, **options):
        row, = retire_archives(self.root, **options)
        self.assertFalse(row["removed"], row)
        self.assertTrue(item.exists())

    def test_expired_draft_is_retired_with_and_without_an_origin(self):
        for origin in (True, False):
            with self.subTest(origin=origin):
                if not origin:
                    self.git("remote", "remove", "origin")
                item = self.draft()
                self.assert_draft_kept(item, dry_run=True)
                row, = retire_archives(self.root)
                self.assertTrue(row["removed"], row)
                self.assertFalse(item.exists())

    def test_young_draft_is_kept_even_with_a_shorter_minimum_age(self):
        self.assert_draft_kept(self.draft(days=13), minimum_age=0)

    def test_unproven_draft_is_kept(self):
        self.git("switch", "-qc", "side")
        unpublished = self.commit("side.txt", "side")
        for change in ({"main": unpublished}, {"main": "--all"}, {"main": None}, {"checkout": "other"}):
            with self.subTest(change):
                self.assert_draft_kept(self.draft(**change))
        item = self.draft(main=self.git("rev-parse", "main"))
        (self.root / ".moru/worktrees/hq-subreq-9").mkdir(parents=True)
        self.assert_draft_kept(item)
        (item / "inventory.json").unlink()
        os.utime(item, (0, 0))
        self.assert_draft_kept(item)


class ArchiveInventoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / ".git").mkdir()
        self.state = self.root / ".moru"

    def test_empty_tick_never_starts_git(self):
        with patch.object(subprocess, "run", side_effect=AssertionError("unexpected Git invocation")):
            self.assertEqual([], retire_archives(self.root))
            self.assertFalse(self.state.exists())
            (self.state / "cleanup-archives").mkdir(parents=True)
            self.assertEqual([], retire_archives(self.root))
            self.assertEqual([], retire_archives(self.root, dry_run=True))

    def test_either_inventory_still_requires_integration_evidence(self):
        for item in (self.state / "recovery-copy", self.state / "cleanup-archives" / "copy"):
            item.parent.mkdir(exist_ok=True)
            item.write_text("unique")
            with self.subTest(item=item.name), patch.object(
                archives, "default_integration_ref", return_value=None,
            ) as ref:
                row, = retire_archives(self.root, minimum_age=0)
                ref.assert_called_once_with(self.root)
                self.assertEqual("no origin default branch", row["kept"])
                self.assertFalse(row["removed"])
                self.assertEqual("unique", item.read_text())
            item.unlink()

    def test_empty_inventory_does_not_bypass_primary_checkout_check(self):
        self.state.symlink_to(self.root)
        with self.assertRaisesRegex(ValueError, "expected a primary checkout"):
            retire_archives(self.root)


class ArchivePreviewMembershipTests(unittest.TestCase):
    def test_preview_reuses_validated_prefix_when_next_chunk_is_broken(self):
        root = Path("/fixture")
        files = [root / str(index) for index in range(130)]
        oid = "a" * 40
        tree = f"100644 blob {oid}\tfile\0"
        for bad in (None, oid, f"{oid}\n{oid.upper()}", "\n".join(["b" * 64] * 2)):
            replies = [tree, "\n".join([oid] * 128), bad, oid, "c" * 40]
            with self.subTest(bad=bad), patch.object(archives.NativeProbe, "request") as probe, \
                    patch.object(archives, "_read_git", side_effect=replies) as read:
                self.assertEqual("", archives._content_proof(root, files, BASE, dry_run=True))
                self.assertEqual([c.args[4:] for c in read.call_args_list[1:]], [
                    tuple(map(str, files[:128])), tuple(map(str, files[128:])),
                    (str(files[128]),), (str(files[129]),)])
                probe.assert_not_called()

    def test_preview_bounds_encoded_arguments_including_nuls(self):
        root = Path("/fixture")
        oid = "a" * 40
        tree = f"100644 blob {oid}\tfile\0"
        files = [root / ("한" * 8000 + str(index)) for index in range(4)]
        for oversized in (False, True):
            if oversized:
                files[-1] = root / ("a" * 65536)
            sizes = [2, 1, 1] if oversized else [2, 2]
            replies = [tree] + ["\n".join([oid] * size) for size in sizes]
            with self.subTest(oversized=oversized), \
                    patch.object(archives.NativeProbe, "request", return_value=None) as probe, \
                    patch.object(archives, "_read_git", side_effect=replies) as read:
                self.assertEqual(f"every file is on {BASE}",
                                 archives._content_proof(root, files, BASE, dry_run=True))
                calls = read.call_args_list[1:]
                self.assertEqual([len(c.args[4:]) for c in calls], sizes)
                self.assertEqual([p for c in calls for p in c.args[4:]], list(map(str, files)))
                self.assertEqual(probe.call_count, 0 if oversized else 1)

    def test_preview_keeps_batch_order_and_duplicates_on_native_and_fallback_paths(self):
        root = Path("/fixture")
        files = [root / f"file-{index}" for index in range(128)]
        for width in (40, 64):
            early, late, absent = (char * width for char in "abc")
            tree = (f"100644 blob {early}\tfirst\0"
                    + "".join(f"100755 blob {i:0{width}x}\tfile-{i}\0" for i in range(4096))
                    + f"120000 blob {late}\tlast\nname\0")
            for last in (late, absent):
                oids = [late, early, early, last] * 32
                hits = [True, True, True, last == late] * 32
                for reply in (None, {"oids": oids, "matches": hits}):
                    with self.subTest(width=width, found=last == late, native=reply is not None), \
                            patch.object(archives.NativeProbe, "request", return_value=reply) as probe, \
                            patch.object(archives, "_read_git", side_effect=[tree, "\n".join(oids)]) as read:
                        proof = archives._content_proof(root, files, BASE, dry_run=True)
                        self.assertEqual(f"every file is on {BASE}" if last == late else "", proof)
                        self.assertEqual([c.args[1] for c in read.call_args_list], ["ls-tree", "hash-object"])
                        probe.assert_called_once_with("--completion-probe", "checkout-retirement",
                                                      {"archive_tree": tree, "oids": oids})


class ArchiveTests(Repo):
    def archive(self, name, files):
        path = self.root / ".moru" / "cleanup-archives" / name
        path.mkdir(parents=True)
        for relative, text in files.items():
            (path / relative).parent.mkdir(parents=True, exist_ok=True)
            (path / relative).write_text(text)
        return path

    def runtime(self, name, tip, state="completed"):
        return self.archive(name, {
            "retired-checkout.json": json.dumps({"source": name[:-9], "tip": tip}),
            "run-registry.json": json.dumps({"runs": [{"state": state}]})})

    def sweep(self, **kwargs):
        return retire_archives(self.root, **{"minimum_age": 0, **kwargs})

    def test_preview_batches_duplicate_and_unusual_file_names_only_in_dry_run(self):
        item = self.archive("copies", {name: "base" for name in ("a", "b", "c\td", "e\nf")})
        oid = self.git("rev-parse", "HEAD:base.txt")
        response = {"oids": [oid] * 4, "matches": [True] * 4}
        with patch.object(archives.NativeProbe, "request", return_value=response) as probe, \
                patch.object(archives, "_read_git", wraps=archives._read_git) as read:
            row, = self.sweep(dry_run=True)
            self.assertEqual(row["proof"], f"every file is on {BASE}")
            self.assertFalse(row["removed"])
            self.assertTrue(item.exists())
            self.assertEqual([c.args[1] for c in read.call_args_list], ["ls-tree", "hash-object"])
            self.assertCountEqual(read.call_args.args[4:], map(str, item.iterdir()))
            probe.assert_called_once_with("--completion-probe", "checkout-retirement", {
                "archive_tree": self.git("ls-tree", "-r", "-z", BASE), "oids": [oid] * 4})
            read.reset_mock()
            probe.reset_mock()
            row, = self.sweep()
            self.assertTrue(row["removed"])
            self.assertEqual(sum(c.args[1] == "hash-object" for c in read.call_args_list), 4)
            probe.assert_not_called()

    def test_preview_hashes_512_files_in_four_calls_and_checks_the_tree_once(self):
        item = self.archive("copies", {f"copy-{i}": "base" for i in range(512)})
        oid = self.git("rev-parse", "HEAD:base.txt")
        tree = self.git("ls-tree", "-r", "-z", BASE)
        for reply in (None, {"oids": [oid] * 512, "matches": [True] * 512}):
            with self.subTest(declined=reply is None), \
                    patch.object(archives.NativeProbe, "request", return_value=reply) as probe, \
                    patch.object(archives, "_read_git", wraps=archives._read_git) as read:
                row, = self.sweep(dry_run=True)
                self.assertEqual(row["proof"], f"every file is on {BASE}")
                self.assertFalse(row["removed"])
                self.assertEqual([c.args[1] for c in read.call_args_list], ["ls-tree"] + ["hash-object"] * 4)
                chunks = [c.args[4:] for c in read.call_args_list[1:]]
                self.assertEqual([len(chunk) for chunk in chunks], [128] * 4)
                self.assertCountEqual([p for chunk in chunks for p in chunk], map(str, item.iterdir()))
                probe.assert_called_once_with("--completion-probe", "checkout-retirement",
                                              {"archive_tree": tree, "oids": [oid] * 512})

    def test_preview_reuses_git_batch_when_probe_declines_or_is_malformed(self):
        item = self.archive("copies", {"a": "base", "b": "base", "c": "base", "d": "unpublished"})
        files = sorted(item.iterdir())
        oids = self.git("hash-object", "--no-filters", "--", *map(str, files)).splitlines()
        for reply in (None, {}, {"oids": oids[::-1], "matches": [True] * 4},
                      {"oids": oids, "matches": [True] * 3}, {"oids": oids, "matches": [1] * 4},
                      {"oids": oids, "matches": [True] * 4, "unexpected": True}):
            with self.subTest(reply=reply), patch.object(archives.NativeProbe, "request", return_value=reply), \
                    patch.object(archives, "_read_git", wraps=archives._read_git) as read:
                self.assertEqual("", archives._content_proof(self.root, files, BASE, dry_run=True))
                self.assertEqual([c.args[1] for c in read.call_args_list], ["ls-tree", "hash-object"])

    def test_preview_partial_git_result_retries_individually_and_respects_bounds(self):
        oid = "a" * 40
        tree = f"100644 blob {oid}\tfile\0"
        for count in (1, 4, 2049):
            files = [self.root / str(index) for index in range(count)]
            replies = [tree] + ([oid] if count == 4 else []) + [oid] * count
            with self.subTest(count=count), patch.object(archives.NativeProbe, "request") as probe, \
                    patch.object(archives, "_read_git", side_effect=replies) as read:
                proof = archives._content_proof(self.root, files, BASE, dry_run=True)
                self.assertEqual(proof, f"every file is on {BASE}")
                self.assertEqual(read.call_count, len(replies))
                probe.assert_not_called()

    def test_integrated_records_and_published_copies_are_removed(self):
        done = self.runtime("task-abcdefgh", self.git("rev-parse", "HEAD"))
        recovery = self.root / ".moru" / "recovery-1234"
        recovery.mkdir()
        (recovery / "copy.txt").write_text("base")
        self.sweep()
        self.assertFalse(done.exists() or recovery.exists())

    def test_unproven_items_and_receipts_are_kept(self):
        head = self.git("rev-parse", "HEAD")
        self.git("switch", "-qc", TASK)
        unpublished = self.commit("new.txt", "new")
        self.git("switch", "-q", "main")
        kept = [
            self.runtime("unmerged-abcdefgh", unpublished),
            self.runtime("running-abcdefgh", head, "running"),
            self.archive("draft-abcdefgh", {"index.patch": "diff"}),
            self.archive("receipt-abcdefgh", {"moru-checkout-retirement.ndjson": "base"}),
            self.archive("unlogged-abcdefgh", {"events.json": "{}"}),
        ]
        linked = self.archive("linked-abcdefgh", {})
        os.symlink(self.root / "base.txt", linked / "link")
        self.sweep()
        self.assertEqual([], [str(path) for path in [*kept, linked] if not path.exists()])

    def test_recent_dry_run_and_unapproved_discard_are_kept(self):
        done = self.runtime("task-abcdefgh", self.git("rev-parse", "HEAD"))
        draft = self.archive("draft-abcdefgh", {"index.patch": "diff"})
        self.sweep(minimum_age=3600)
        self.sweep(dry_run=True)
        self.sweep(minimum_age=3600, discard=[draft.name])
        self.sweep(minimum_age=3600, discard_all=True)
        self.assertTrue(done.exists() and draft.exists())

    def test_discard_all_with_owner_approval_removes_only_safe_direct_items(self):
        draft = self.archive("draft-abcdefgh", {"index.patch": "diff"})
        recovery = self.root / ".moru" / "recovery-4321"
        recovery.mkdir()
        (recovery / "stash.diff").write_text("diff")
        receipt = self.archive("receipt-abcdefgh", {"moru-checkout-retirement.ndjson": "base"})
        linked = self.archive("linked-abcdefgh", {})
        os.symlink(self.root / "base.txt", linked / "link")
        rows = self.sweep(minimum_age=3600, discard_all=True, owner_approved=True)
        removed = {Path(row["path"]).name for row in rows if row["removed"]}
        self.assertEqual(removed, {"draft-abcdefgh", "recovery-4321"})
        self.assertFalse(draft.exists() or recovery.exists())
        self.assertTrue(receipt.exists() and linked.exists() and (self.root / "base.txt").exists())


if __name__ == "__main__":
    unittest.main()
