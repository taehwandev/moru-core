import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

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
        self.assertTrue(done.exists() and draft.exists())


if __name__ == "__main__":
    unittest.main()
