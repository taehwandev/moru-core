"""Real removal only in a temporary repository."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agent_sub_run_preflight as preflight
from agent_checkout_discard import targets
import test_agent_cleanup_path
from agent_work_completion import work_completion_failures
from agent_worktree_fingerprint import worktree_fingerprint
from agent_exhaustive_scope import exhaustive_completion_failures, load_manifest


class Discard(unittest.TestCase):
    decision = test_agent_cleanup_path.CleanupTests.decision

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                               *args], cwd=cwd or self.repo, check=True, capture_output=True).stdout

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = root = Path(tmp.name).resolve()
        self.git("init", "-b", "main")
        (root / ".gitignore").write_text(".moru/\n.env\n")
        (root / "a").write_text("original")
        self.git("add", ".")
        self.git("commit", "-m", "base")
        self.actor, self.work = [root / ".moru/worktrees" / n for n in ("actor", "failed")]
        for path in (self.actor, self.work):
            self.git("worktree", "add", str(path))
        w = self.work
        (w / "a").write_text("staged")
        self.git("add", "a", cwd=w)
        (w / "a").write_text("edited")
        (w / "b").write_bytes(b"\0new")
        run = w / ".moru/runs/owner"
        run.mkdir(parents=True)
        self.registry = w / ".moru/run-registry.json"
        self.registry.write_text(json.dumps({"runs":[{"run_id":"owner", "state":"cancelled"}]}))
        (run / "preflight.json").write_text(json.dumps(dict(agent_run_id="owner", project=str(w),
            runtime_session=dict(session_id="author"), git_status=dict(stdout="", returncode=0))))
        (run / "review-attestation.json").write_text(json.dumps(dict(agent_run_id="owner",
            review_paths=["a", "b"], project_git=dict(head=self.git("rev-parse","HEAD").decode().strip(),
            worktree_fingerprint=worktree_fingerprint(w)))))
        self.run_info = info = preflight.prepare_sub_run_preflight(requesting_project=root, target_repo=root,
            work_dir=self.actor, rules=ROOT, runtime="claude", prompt="Discard failed work",
            approved_discard=[[str(w), "owner"]], command="cleanup", requested_effect="destructive", approved_effect="destructive")
        self.evidence = Path(info["evidencePath"])
        self.marker = self.evidence.with_name("sub-run-binding.json")
        self.assertIn("git worktree remove --force", info["prompt"])
        self.grant = json.loads(self.marker.read_text())
        self.command = f"git worktree remove --force {w}"

    def hook(self, action, *args):
        env = preflight._clean_start_env("claude", self.run_info["sessionId"], None, None)
        result = subprocess.run([sys.executable, str(ROOT / "scripts/agent-hook.py"), action,
                                 "--project", str(self.actor), "--rules", str(ROOT),
                                 "--evidence", str(self.evidence), *args], cwd=self.actor, env=env,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, (result.stdout + result.stderr)[-1300:])

    def close_cleanup(self):
        docs = json.loads(self.evidence.read_text())["route"]["required_docs"]
        for doc in docs:
            self.assertTrue((ROOT / doc).read_text())
        records = [
            dict(gate="source docs", evidence="Read cleanup and operating instructions", fields=dict(
                required_docs="required_docs manifest: " + ", ".join(docs), source="Bound preflight and Core",
                takeaway="Retain other checkouts and confirm the exact approved target disappeared.")),
            dict(gate="ownership", evidence="Only the owner run edited the reviewed temporary checkout."),
            dict(gate="protected branches", evidence="Main remains untouched and failed is a task branch."),
            dict(gate="merge judgment", evidence="The task shares main HEAD and the branch remains registered."),
            dict(gate="worktree state", evidence="The actor remains and the removed checkout has a verified archive."),
            dict(gate="cleanup report", evidence="Removed one temporary worktree, retained actor and all branches."),
            dict(gate="retrospective check", evidence="Scoped checkout cleanup matched the approved fixture.",
                 fields=dict(skills_checked="agent_operating_skill", outcome="no_reusable_gap",
                             observation="not_needed", alignment_evidence="One approved temporary checkout removed.",
                             causal_assessment="The manifest stayed blocked until the path and Git entry disappeared.",
                             learning_decision="Keep archive verification before admission.",
                             memory_decision="not_needed", memory_reason="Disposable checkout fixture only.",
                             efficiency="unmeasured", efficiency_evidence="This test asserts recovery and cleanup."))]
        self.hook("gate-batch", *(arg for r in records for arg in ("--gate-record", json.dumps(r))))
        self.hook("finish")

    def test_discard(self):
        self.hook("checkpoint", "--checkpoint-kind", "decision", "--work-json",
                  json.dumps(dict(objective="Discard only the approved checkout and retain its branch")))
        self.assertEqual("allow", self.decision(), self.reason)
        self.assertTrue(work_completion_failures(self.actor, self.evidence))
        self.assertEqual(load_manifest(self.evidence)["items"][str(self.work)]["status"], "blocked")
        self.git("worktree","remove","--force",str(self.work))
        self.close_cleanup()
        archive = next((self.repo / ".moru/cleanup-archives").iterdir())
        inv = json.loads((archive / "inventory.json").read_text())
        self.assertEqual(inv["untracked"], ["b"])
        self.assertIn(".moru/run-registry.json", inv["ignored"])
        self.assertEqual(inv["head"], self.git("rev-parse", "HEAD").decode().strip())
        self.assertEqual((archive / "file-0").read_bytes(), b"\0new")
        self.git("apply", "--index", str(archive / "index.patch"))
        self.assertEqual((self.repo / "a").read_text(), "staged")
        self.git("apply", str(archive / "work.patch"))
        self.assertEqual((self.repo / "a").read_text(), "edited")
        items = load_manifest(self.evidence)["items"]
        self.assertEqual("verified_done", items[str(self.work)]["status"])
        self.assertEqual("preserved", items[str(self.actor)]["status"])
        (archive / "file-0").write_bytes(b"damaged")
        self.assertTrue(exhaustive_completion_failures(self.actor, self.evidence))

    def test_scope(self):
        for arg in ("relative", "/a/../b", "/x/", "/"):
            with self.subTest(arg=arg), self.assertRaises(ValueError):
                targets([(arg, "owner")], "destructive", "cleanup", "worktree")
        for data in ({"coreRunId": "wrong"}, {"approvedDiscard": {str(self.actor): "owner"}},
                     {"approvedDiscard": {}}, {"approvedDiscard": {str(self.work): "other"}}):
            self.marker.write_text(json.dumps(dict(self.grant, **data)))
            with self.subTest(data=data):
                self.assertEqual("deny", self.decision())
        self.marker.write_text(json.dumps(self.grant))
        self.assertEqual("deny", self.decision(session="another"))
        self.assertEqual("deny", self.decision("git branch -D failed"))
        self.assertEqual("deny", self.decision(self.command + " && echo done"))
        self.assertEqual("deny", self.decision("rm -rf " + str(self.work)))
        self.assertEqual("deny", self.decision(self.command.replace(str(self.work), "../failed")))
        self.grant.pop("approvedDiscard")
        self.marker.write_text(json.dumps(self.grant))
        self.assertEqual("deny", self.decision())
        self.assertIn("uncommitted or untracked changes", self.reason)

    def test_ignored_private_input_blocks_removal_before_archive(self):
        private = self.work / ".env"
        private.write_text("ignored-test-value")
        self.assertEqual("deny", self.decision())
        self.assertEqual("ignored-test-value", private.read_text())
        self.assertFalse(list((self.repo / ".moru/cleanup-archives").glob("discard-*")))

    def test_failed_owner_is_eligible(self):
        self.registry.write_text(json.dumps({"runs": [dict(run_id="owner", state="failed")]}))
        self.assertEqual("allow", self.decision(), self.reason)

    def test_activity(self):
        original = self.registry.read_bytes()
        for state in ("running", "paused", "interrupted", "completed"):
            with self.subTest(state=state):
                self.registry.write_text(json.dumps({"runs":[dict(run_id="owner", state=state)]}))
                self.assertEqual("deny", self.decision())
        self.registry.write_bytes(original)
        with (self.work / "a").open():
            self.assertEqual("deny", self.decision())
        self.git("worktree", "lock", str(self.work))
        self.assertEqual("deny", self.decision())
        self.git("worktree", "unlock", str(self.work))
        hq = self.repo / ".moru/hq/runs/live"
        hq.mkdir(parents=True)
        (hq / "status.json").write_text(json.dumps(dict(workDir=str(self.work), state="running")))
        self.assertEqual("deny", self.decision())

    def test_foreign(self):
        for name in ("a", "b", "other"):
            with self.subTest(path=name):
                path = self.work / name
                old = path.read_bytes() if path.exists() else None
                path.write_text("foreign")
                self.assertEqual("deny", self.decision())
                if old is None:
                    path.unlink()
                else:
                    path.write_bytes(old)
        other = self.work / ".moru/runs/other"
        other.mkdir()
        (other / "preflight.json").write_text(json.dumps(dict(agent_run_id="other", project=str(self.work),
            runtime_session=dict(session_id="someone"), git_status=dict(stdout="", returncode=0))))
        self.registry.write_text(json.dumps({"runs":[dict(run_id="other", state="completed"),
                                                     dict(run_id="owner", state="cancelled")]}))
        self.assertEqual("deny", self.decision())

    def test_refs(self):
        self.git("branch", "-m", "trunk", cwd=self.work)
        self.assertEqual("deny", self.decision())
        self.git("checkout", "--detach", cwd=self.work)
        self.git("commit", "--allow-empty", "-m", "unreachable", cwd=self.work)
        self.assertEqual("deny", self.decision())

    def test_archive_failure(self):
        with patch("agent_checkout_archive.verify_discard", side_effect=OSError):
            self.assertEqual("deny", self.decision())
        self.git("worktree", "remove", "--force", str(self.work))
        self.assertTrue(exhaustive_completion_failures(self.actor, self.evidence))
