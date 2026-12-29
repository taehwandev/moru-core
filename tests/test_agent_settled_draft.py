"""HQ retirement of a checkout that only holds a superseded draft or check files."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_settled_draft as drafts  # noqa: E402
import agent_sub_run as sub  # noqa: E402
import test_agent_sub_run as base  # noqa: E402


class SettledDraftTests(unittest.TestCase):
    git = base.SubRunTests.git
    finished_worktree_run = base.SubRunTests.finished_worktree_run
    branch = "tester/feat/hq-subreq-9"

    def setUp(self):
        base.SubRunTests.setUp(self)
        self.work = self.finished_worktree_run(branch=self.branch)
        (self.work / "hello.sh").chmod(0o755)
        self.status = self.hq / "runs/hqrun-9/status.json"
        self.status.write_text(json.dumps({"runId": "hqrun-9", "state": "done", "inboxId": "leadreq-a"}))
        # A later run commits a different, reviewed version from its own checkout.
        (self.project / "README.md").write_text("# demo\n\n## Reviewed usage\n")
        self.git(self.project, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qam", "reviewed")
        self.main = self.git(self.project, "rev-parse", "HEAD").strip()
        self.receipt = self.hq / "lead-inbox/leadreq-a.done.json"
        self.receipt.parent.mkdir()
        self.close()

    def close(self, *, landed=True, **change):
        rows = [{"runId": "hqrun-9", "state": "uncommitted"}]
        if landed:
            rows.append({"runId": "hqrun-10", "state": "main-integrated", "targetRepo": str(self.project),
                         "mainRef": "refs/heads/main", "mainSha": self.main, "reviewedSha": self.main})
        self.receipt.write_text(json.dumps({
            "schema": 1, "id": "leadreq-a", "state": "done", "deliveries": rows,
            "checkouts": [{"runId": "hqrun-9", "worktreeRemoved": False}], **change}))

    def retire(self):
        return sub.retire_finished_checkout(self.project, "hqrun-9")

    def retire_in_two_passes(self):
        first = self.retire()
        self.assertEqual((False, "draft archived; checkout removal deferred"), (first["worktreeRemoved"], first["kept"]))
        self.assertEqual("", self.git(self.work, "status", "--porcelain"))
        second = self.retire()
        self.assertTrue(second["worktreeRemoved"], second)
        return first

    def archives(self):
        return list((self.project / ".moru/cleanup-archives").glob("draft-*"))

    def assertKept(self):
        before = (self.work / "README.md").read_bytes()
        result = self.retire()
        self.assertFalse(result["worktreeRemoved"], result)
        self.assertEqual(before, (self.work / "README.md").read_bytes())
        self.assertTrue((self.work / "hello.sh").exists())
        self.assertEqual([], self.archives())

    def test_draft_is_archived_restorable_and_the_checkout_retired(self):
        self.git(self.work, "add", "README.md")
        with (self.work / "README.md").open("a") as stream:
            stream.write("unstaged\n")
        draft = (self.work / "README.md").read_bytes()
        head = self.git(self.work, "rev-parse", "HEAD").strip()
        result = self.retire_in_two_passes()
        self.assertFalse(self.work.exists())
        self.assertEqual("", self.git(self.project, "branch", "--list", self.branch))
        archive, = self.archives()
        self.assertEqual(result["archivedDraft"], archive.name)
        copy = self.project / "restored"
        self.git(self.project, "worktree", "add", "-q", "--detach", str(copy), head)
        for name in ("index.patch", "work.patch"):
            self.git(copy, "apply", str(archive / name))
        self.assertEqual(draft, (copy / "README.md").read_bytes())
        self.assertEqual("echo hello\n", (archive / "untracked/hello.sh").read_text())
        self.assertEqual(0o755, json.loads((archive / "modes.json").read_text())["hello.sh"])
        self.assertTrue(list((self.project / ".moru/cleanup-archives").glob("hq-subreq-9-*/runs/x.json")))

    def test_check_files_are_archived_without_build_output_or_link_targets(self):
        outside = self.project / "outside"
        outside.write_text("keep\n")
        qa = self.work / ".moru/qa"
        (qa / "build").mkdir(parents=True)
        (qa / "build/app.o").write_text("object\n")
        (qa / "result.txt").write_text("passed\n")
        (qa / "link").symlink_to(outside)
        with patch.object(drafts, "_MAX_CHECK_FILE", 100):
            (qa / "big.bin").write_bytes(b"x" * 101)
            self.retire_in_two_passes()
        archive, = self.archives()
        self.assertEqual(["result.txt"], [path.name for path in (archive / "check-files").rglob("*") if path.is_file()])
        self.assertEqual([".moru/qa/big.bin (101 bytes)", ".moru/qa/build", ".moru/qa/link"],
                         sorted(json.loads((archive / "inventory.json").read_text())["listed_only"]))
        self.assertEqual("keep\n", outside.read_text())

    def test_subfolder_run_state_and_tool_caches_do_not_block_retirement(self):
        (self.project / ".git/info/exclude").write_text(".moru/\n.pytest_cache/*\n")
        log = self.work / "app/.moru/shell-runs/one/output.log"
        cache = self.work / ".pytest_cache/README.md"
        for path in (log, cache):
            path.parent.mkdir(parents=True)
            path.write_text("done\n")
        self.retire_in_two_passes()
        archive, = self.archives()
        self.assertEqual("done\n", (archive / "check-files" / log.relative_to(self.work)).read_text())
        self.assertFalse((archive / "check-files/.pytest_cache").exists())

    def test_request_without_proven_integration_keeps_the_draft(self):
        cases = {
            "open request": lambda: self.receipt.unlink(),
            "failed request": lambda: self.close(state="failed"),
            "draft only": lambda: self.close(landed=False),
            "explicit keep": lambda: self.close(checkouts=[{"runId": "hqrun-9", "keepReason": "owner"}]),
            "other request": lambda: self.close(id="leadreq-b"),
            "unlisted run": lambda: self.close(deliveries=json.loads(self.receipt.read_text())["deliveries"][1:]),
            "damaged receipt": lambda: self.receipt.write_text("{"),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.close()
                change()
                self.assertKept()

    def test_other_repository_and_unpublished_main_keep_the_draft(self):
        rows = json.loads(self.receipt.read_text())["deliveries"]
        self.close(deliveries=[rows[0], {**rows[1], "targetRepo": str(self.project.parent)}])
        self.assertKept()
        self.close()
        self.git(self.project, "remote", "add", "origin", "https://example.test/demo.git")
        self.git(self.project, "update-ref", "refs/remotes/origin/main", "HEAD~1")
        self.assertKept()

    def test_unmerged_commit_private_file_and_open_run_keep_the_draft(self):
        registry = self.work / ".moru/run-registry.json"
        registry.write_text(json.dumps({"runs": [{"state": "running"}]}))
        self.assertKept()
        registry.unlink()
        (self.project / ".git/info/exclude").write_text(".moru/\n.env.local\n")
        (self.work / ".env.local").write_text("private\n")
        self.assertKept()
        (self.work / ".env.local").unlink()
        self.git(self.work, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "own")
        self.assertKept()

    def test_live_process_and_linked_files_keep_the_draft(self):
        for name in ("cwd", "open file"):
            with self.subTest(name), (self.work / "hello.sh").open() as held:
                using = {"cwd": self.work} if name == "cwd" else {"stdin": held}
                with subprocess.Popen(["sleep", "60"], **using) as process:
                    try:
                        self.assertKept()
                    finally:
                        process.kill()
        os.link(self.work / "hello.sh", self.project / "alias")
        self.assertKept()

    def test_change_or_reopen_while_archiving_keeps_everything(self):
        store = drafts._store

        def reopen(*args):
            archive = store(*args)
            self.receipt.unlink()
            return archive

        def edit(*args):
            archive = store(*args)
            (self.work / "late.txt").write_text("late\n")
            return archive

        for change in (reopen, edit):
            with self.subTest(change.__name__), patch.object(drafts, "_store", change):
                self.close()
                self.assertKept()
        self.assertEqual("late\n", (self.work / "late.txt").read_text())

    def test_followup_chain_tail_delivery_and_terminal_draft_states_retire(self):
        # 1. Chain predecessor retires when .done.json deliveries only records the chain tail.
        (self.hq / "sub-requests/subreq-9b.processed.json").write_text(json.dumps({
            "reqId": "subreq-9b", "runId": "hqrun-9b", "previousRunId": "hqrun-9",
            "inboxId": "leadreq-a", "workDir": str(self.work), "branch": self.branch,
        }))
        (self.hq / "runs/hqrun-9b").mkdir(parents=True, exist_ok=True)
        (self.hq / "runs/hqrun-9b/status.json").write_text(json.dumps({
            "runId": "hqrun-9b", "state": "done", "inboxId": "leadreq-a",
        }))
        rows = [
            {"runId": "hqrun-9b", "state": "uncommitted"},
            {"runId": "hqrun-10", "state": "main-integrated", "targetRepo": str(self.project),
             "mainRef": "refs/heads/main", "mainSha": self.main, "reviewedSha": self.main},
        ]
        self.close(deliveries=rows)
        self.retire_in_two_passes()
        self.assertFalse(self.work.exists())

    def test_stopped_or_failed_draft_retires_when_closed_request_is_integrated(self):
        for state in ("stopped", "superseded", "failed"):
            with self.subTest(state=state):
                self.tearDown()
                self.setUp()
                self.status.write_text(json.dumps({
                    "runId": "hqrun-9", "state": state, "inboxId": "leadreq-a",
                }))
                # Negative control: failed request still keeps the draft.
                self.close(state="failed")
                self.assertKept()
                # Closed integrated request archives and retires the terminal draft.
                self.close(state="done")
                self.retire_in_two_passes()
                self.assertFalse(self.work.exists())


if __name__ == "__main__":
    unittest.main()
