"""Exercise Git registration and cleanup end to end. Only hosting and the session identity are simulated."""
import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_checkout_judgment as judgment
import agent_lead_worktree as lead
import agent_linked_checkout as linked
import agent_retire_delivery as delivery
import agent_sub_run_preflight as creation
import claude_hq_lead_command as gate


class RegisteredCheckoutTests(unittest.TestCase):
    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.root, text=True,
                              check=True, capture_output=True).stdout.strip()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "repo"
        self.root.mkdir()
        self.git("init", "-q", "-b", "develop")
        self.git("config", "user.name", "Not the branch owner")
        self.git("config", "user.email", "example@example.invalid")
        (self.root / ".gitignore").write_text(".moru/\n")
        (self.root / "source").write_text("base")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.actor = self.root / ".moru/worktrees/actor"
        self.git("worktree", "add", "-qb", "alice/ops/cleanup", str(self.actor))
        self.evidence = self.actor / ".moru/runs/run/preflight.json"
        self.evidence.parent.mkdir(parents=True)
        envelope = dict(authority="envelope", effective_effect="destructive", schema_valid=True, failures=[])
        self.evidence.write_text(json.dumps(dict(route=dict(command="cleanup",
            request_classification=dict(intent_envelope=envelope)))))
        for mock in (patch.object(linked, "authenticated_owner", return_value="alice"),
                     patch.object(lead, "leader_project", return_value=self.root),
                     patch("agent_runtime_session.resolve_runtime_evidence", return_value=self.evidence)):
            mock.start()
            self.addCleanup(mock.stop)
        self.external = self.base / "repo-worktrees" / "topic"
        self.branch = "alice/feature/PROJ-123"
        self.git("worktree", "add", "-qb", self.branch, str(self.external))

    def verdict(self, path):
        tokens = ["git", "-C", str(self.root), "worktree", "remove", str(path)]
        return judgment.cleanup_command_verdict(self.actor, {"session_id": "test"}, shlex.join(tokens), tokens, True)

    def test_registered_internal_and_sibling_cleanup(self):
        inside = self.root / ".moru/worktrees/other"
        self.git("worktree", "add", "-qb", "alice/hotfix/issue", str(inside))
        for work in (inside, self.external):
            with self.subTest(work=work):
                self.assertEqual((self.root, work), creation._verify_target_and_workdir(self.root, work, "worktree", None))
                self.assertTrue(gate._names_task_worktree(["--target", str(self.root), "--worktree", str(work)]))
                self.assertEqual("allow", self.verdict(work))
                result = lead.retire_worktree(self.root, str(self.root), str(work))
                self.assertTrue(result["worktreeRemoved"] and result["branchRemoved"])
                self.assertFalse(work.exists())
                self.assertFalse(self.git("branch", "--list", result["branch"]))

    def test_foreign_repo_alias_traversal_and_fake_registration(self):
        alias = self.base / "link"
        alias.symlink_to(self.external.parent)
        other = self.base / "other"
        self.git("clone", "-q", str(self.root), str(other))
        foreign = self.base / "foreign"
        self.git("worktree", "add", "-qb", "alice/fix/foreign", str(foreign), cwd=other)
        fake = self.base / "fake"
        fake.mkdir()
        (fake / ".git").write_bytes((self.external / ".git").read_bytes())
        for path in (self.root, self.actor, alias / "topic", self.external / "../topic", foreign, other, fake):
            with self.subTest(path=path):
                self.assertEqual("deny", self.verdict(path))
        with self.assertRaises(ValueError):
            creation._verify_target_and_workdir(self.root, alias / "topic", "worktree", None)
        self.assertTrue(foreign.is_dir())

    def test_other_owner_protected_and_locked(self):
        for branch in ("bob/feature/PROJ-123", "alice/stable"):
            self.git("branch", "-m", branch, cwd=self.external)
            if branch == "alice/stable":
                config = self.root / ".agents/shared/worktree-policy.json"
                config.parent.mkdir(parents=True)
                config.write_text(json.dumps(dict(schema_version=1, require_linked_worktree=True,
                                                   protected_branches=[branch])))
            self.assertEqual("deny", self.verdict(self.external))
            with self.assertRaises(ValueError):
                lead.retire_worktree(self.root, str(self.root), str(self.external))
        self.git("branch", "-m", self.branch, cwd=self.external)
        self.git("worktree", "lock", str(self.external))
        self.assertEqual("deny", self.verdict(self.external))

    def test_dirty_active_build_session_unmerged_and_stale_tip(self):
        work = self.external
        for name, data in ((".moru/shell-runs/build/status.json", '{"state":"running"}'),
                           (".moru/run-registry.json", '{"runs":[{"state":"running"}]}'),
                           ("untracked", "keep")):
            file = work / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(data)
            self.assertEqual("deny", self.verdict(work))
            file.unlink()
        status = self.root / ".moru/hq/runs/active/status.json"
        status.parent.mkdir(parents=True)
        status.write_text(json.dumps(dict(state="running", workDir=str(work))))
        self.assertEqual("deny", self.verdict(work))
        with self.assertRaises(ValueError):
            lead.retire_worktree(self.root, str(self.root), str(work))
        status.unlink()
        tip = self.git("rev-parse", "HEAD")
        (work / "source").write_text("unique")
        self.git("update-index", "--assume-unchanged", "source", cwd=work)
        self.assertEqual("deny", self.verdict(work))
        self.git("update-index", "--no-assume-unchanged", "source", cwd=work)
        self.git("commit", "-qam", "task", cwd=work)
        self.assertEqual("deny", self.verdict(work))
        with self.assertRaises(ValueError):
            delivery.registered_checkout(self.root, self.branch, tip)
        self.assertTrue(work.exists())

    def test_local_project_default_and_owner_fail_closed(self):
        self.git("branch", "-m", "integration/team")
        self.git("config", "init.defaultBranch", "integration/team")
        self.git("branch", "main")
        (self.external / "source").write_text("local")
        self.git("commit", "-qam", "local", cwd=self.external)
        self.git("branch", "-f", "main", self.branch)
        self.assertEqual("deny", self.verdict(self.external))
        with self.assertRaises(ValueError):
            lead.retire_worktree(self.root, str(self.root), str(self.external))
        self.git("merge", "--ff-only", self.branch)
        with patch.object(linked, "authenticated_owner", side_effect=ValueError("unknown")):
            self.assertEqual("deny", self.verdict(self.external))
        self.assertEqual("allow", self.verdict(self.external))
        self.assertTrue(self.external.exists())

    def test_owner_required_for_branch_and_no_remote_deletion(self):
        self.git("branch", "bob/ops/other")
        self.git("branch", "alice/ops/merged")
        for args, expected in ((["branch", "-d", "bob/ops/other"], "deny"),
                               (["branch", "-D", "develop"], "deny"),
                               (["branch", "-d", "alice/ops/merged"], "allow"),
                               (["push", "origin", "--delete", self.branch], "deny")):
            tokens = ["git", "-C", str(self.root), *args]
            self.assertEqual(expected, judgment.cleanup_command_verdict(
                self.actor, {"session_id": "test"}, shlex.join(tokens), tokens, True))

    def test_published_default_with_slash_local_retirement_preserves_remote(self):
        self.git("branch", "-m", "integration/team")
        remote = self.base / "remote"
        self.git("clone", "--bare", "-q", ".", str(remote))
        self.git("remote", "add", "origin", str(remote))
        self.git("fetch", "origin")
        self.git("remote", "set-head", "origin", "-a")
        tip = self.git("rev-parse", "HEAD")
        self.git("push", "origin", self.branch)
        with patch.object(delivery, "_forge") as forge:
            delivery.retire(self.root, self.external, self.branch, tip, local_only=True)
        self.assertEqual("integration/team", forge.call_args.args[3])
        self.assertTrue(self.git("ls-remote", "origin", self.branch))
        self.assertFalse(self.external.exists())
