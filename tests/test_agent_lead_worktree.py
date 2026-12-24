"""`agent_sub_run.py retire-worktree`: the leader gate, then the real command, in temporary repositories."""
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]
import agent_lead_worktree as lead
import agent_sub_run as sub
import claude_pretool_gate as gate
from moru_project_leader import shell_allowed

POLICY = {"schema_version": 1, "require_linked_worktree": True,
          "protected_branches": ["main"], "require_workflow_entry": True}
LEADER = "fixture-leader"


class _Leader(unittest.TestCase):
    """`project` is led by this session; `member` is registered; `stranger` is not."""

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *args],
                              cwd=cwd or self.project, check=True, capture_output=True, text=True).stdout

    def repository(self, name):
        repo = self.base / name
        policy = repo / ".agents/shared/worktree-policy.json"
        policy.parent.mkdir(parents=True)
        policy.write_text(json.dumps(POLICY))
        (repo / ".gitignore").write_text(".moru/\n__pycache__/\n.env\n")
        (repo / "AGENTS.md").write_text("uses moru-hook\n")
        (repo / "a").write_text("base\n")
        self.git("init", "-b", "main", cwd=repo)
        self.git("add", ".", cwd=repo)
        self.git("commit", "-m", "base", cwd=repo)
        return repo

    def worktree(self, name, repo=None):
        repo = repo or self.project
        path = repo / ".moru/worktrees" / name
        self.git("worktree", "add", "-b", f"dev/feat/{name}", str(path), cwd=repo)
        return path

    def setUp(self):
        account = patch("agent_linked_checkout.authenticated_owner", return_value="dev")
        account.start()
        self.addCleanup(account.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.project, self.member, self.stranger = map(self.repository, ("project", "member", "stranger"))
        self.work = self.worktree("hq-subreq-1")
        self.owner = self.project / ".moru/hq/owner.json"
        self.owner.parent.mkdir(parents=True)
        self.lead_as()
        registry = self.base / "projects.json"
        registry.write_text(json.dumps({"projects": [{"root": str(self.project)}, {"root": str(self.member)}]}))
        environment = patch.dict(os.environ, {"MORU_PROJECT_REGISTRY": str(registry), "MORU_SESSION_ID": LEADER,
                                              "MORU_PRETOOL_RUNTIME": "claude"})
        environment.start()
        self.addCleanup(environment.stop)

    def lead_as(self, **changes):
        self.owner.write_text(json.dumps({"schema": 1, "kind": "leader", "state": "running", "sessionId": LEADER,
                                          **changes}))

    def branches(self, repo=None):
        return self.git("for-each-ref", "--format=%(refname:short)", "refs/heads/", cwd=repo).split()

    def run_cli(self, worktree=None, *options, target=None):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as error:
            code = sub.main(["--project", str(self.project), "retire-worktree", "--target",
                             str(target or self.project), "--worktree", str(worktree or self.work), *options])
        self.error = error.getvalue()
        return json.loads(out.getvalue()) if code == 0 else None

    def kept(self, reason, *options, worktree=None, target=None):
        self.assertIsNone(self.run_cli(worktree, *options, target=target))
        self.assertIn(reason, self.error)
        self.assertTrue(self.work.is_dir())
        self.assertIn("dev/feat/hq-subreq-1", self.branches())


class RetireTests(_Leader):
    def test_merged_clean_worktree_and_branch_are_removed(self):
        cache = self.work / "__pycache__"
        cache.mkdir()
        (cache / "x.pyc").write_bytes(b"x" * 20000)
        (self.work / ".moru/runs").mkdir(parents=True)
        (self.work / ".moru/runs/log").write_text("kept evidence\n")
        result = self.run_cli("hq-subreq-1")
        self.assertTrue(result and result["worktreeRemoved"] and result["branchRemoved"], self.error)
        self.assertGreater(result["freedBytes"], 0)
        self.assertEqual("kept evidence\n", (Path(result["archive"]) / "runs/log").read_text())
        self.assertFalse(self.work.exists())
        self.assertEqual(["main"], self.branches())

    def test_unmerged_commit_needs_an_integration_branch(self):
        (self.work / "a").write_text("work\n")
        self.git("commit", "-am", "work", cwd=self.work)
        self.kept("not merged")
        for ref in ("refs/heads/develop", "refs/remotes/origin/develop", "refs/remotes/origin/main"):
            self.git("update-ref", ref, "dev/feat/hq-subreq-1")
            with self.subTest(ref):
                self.assertTrue(lead._merged_into(self.project, self.git("rev-parse", "HEAD", cwd=self.work).strip()))
            self.git("update-ref", "-d", ref)
        self.git("update-ref", "refs/heads/develop", "dev/feat/hq-subreq-1")
        self.assertTrue(self.run_cli()["branchRemoved"])

    def test_uncommitted_work_is_kept_without_discard(self):
        cases = {
            "modified": lambda: (self.work / "a").write_text("draft\n"),
            "untracked": lambda: (self.work / "notes").write_text("draft\n"),
            "private ignored file": lambda: (self.work / ".env").write_text("LOCAL=1\n"),
        }
        for name, change in cases.items():
            with self.subTest(name):
                change()
                self.kept("--discard only after the owner approved")
                self.git("reset", "--hard", cwd=self.work)
                self.git("clean", "-fdx", cwd=self.work)
        (self.work / "a").write_text("hidden draft\n")
        self.git("update-index", "--assume-unchanged", "a", cwd=self.work)
        self.kept("hidden")

    def test_discard_removes_only_the_named_dirty_worktree(self):
        other = self.worktree("hq-subreq-2")
        for path in (self.work, other):
            (path / "a").write_text("draft\n")
            (path / "notes").write_text("draft\n")
        result = self.run_cli(self.work, "--discard")
        self.assertTrue(result and result["worktreeRemoved"] and result["branchRemoved"], self.error)
        self.assertEqual(2, result["discardedCount"])
        self.assertEqual("draft\n", (other / "notes").read_text())
        self.assertEqual(["dev/feat/hq-subreq-2", "main"], self.branches())

    def test_discard_never_drops_unmerged_commits(self):
        (self.work / "a").write_text("work\n")
        self.git("commit", "-am", "work", cwd=self.work)
        (self.work / "a").write_text("draft\n")
        result = self.run_cli(self.work, "--discard")
        self.assertTrue(result["worktreeRemoved"])
        self.assertFalse(result["branchRemoved"])
        self.assertIn("outside the integration history", result["branchKept"])
        self.assertEqual(result["head"], self.git("rev-parse", result["branch"]).strip())

    def test_registered_member_repository_only(self):
        member = self.worktree("hq-subreq-3", self.member)
        self.worktree("hq-subreq-4", self.stranger)
        self.kept("registered repository", "--discard", worktree="hq-subreq-4", target=self.stranger)
        self.assertTrue(self.run_cli(member, target=self.member)["branchRemoved"])
        self.assertEqual(["main"], self.branches(self.member))


class RefusalTests(_Leader):
    def test_primary_escaping_linked_and_locked_paths(self):
        outside = self.base / "outside"
        self.git("worktree", "add", "-b", "other/feat/outside", str(outside))
        root = self.work.parent
        (root / "link").symlink_to(self.work)
        (root / "plain").mkdir()
        self.git("worktree", "add", "--detach", str(root / "detached"))
        self.git("worktree", "add", "-b", "develop", str(root / "dev"))
        for path in (self.project, root, outside, root / "link", "link", "plain", "detached", "dev", "missing", ".",
                     "..", "../..", f"{root}/../..", f"{self.work}/../hq-subreq-1", self.work / ".moru", "/", ""):
            for options in ((), ("--discard",)):
                with self.subTest(path=path, options=options):
                    with redirect_stderr(io.StringIO()), self.assertRaises((ValueError, OSError)):
                        lead.retire_worktree(self.project, str(self.project), str(path), discard=bool(options))
        self.assertTrue(outside.is_dir() and (root / "dev").is_dir() and (self.project / "a").is_file())
        for target in (f"{self.project}/../project", self.work, "."):
            with self.subTest(target=target), self.assertRaises(ValueError):
                lead.retire_worktree(self.project, str(target), "hq-subreq-1", discard=True)
        self.git("worktree", "lock", str(self.work))
        self.kept("unlocked", "--discard")
        self.git("worktree", "unlock", str(self.work))
        self.assertTrue(self.run_cli(), "control")

    def test_active_worktree_is_kept_even_with_discard(self):
        registry = self.work / ".moru/run-registry.json"
        registry.parent.mkdir()
        for state in ("running", "paused", "claiming", "failed"):
            registry.write_text(json.dumps({"runs": [{"run_id": "x", "state": state, "owner": {"pid": os.getpid()}}]}))
            for options in ((), ("--discard",)):
                with self.subTest(state=state, options=options):
                    self.kept("in use", *options)
        registry.unlink()
        status = self.project / ".moru/hq/runs/r/status.json"
        status.parent.mkdir(parents=True)
        status.write_text(json.dumps({"state": "running", "workDir": str(self.work)}))
        self.kept("in use", "--discard")
        status.unlink()
        with (self.work / "a").open("a") as held:
            for name, options in (("cwd", {"cwd": self.work}), ("open file", {"stdout": held})):
                worker = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE, **options)
                try:
                    with self.subTest(name):
                        self.kept("in use", "--discard")
                finally:
                    worker.communicate(b"\n")
        self.assertTrue(self.run_cli(), "control")

    def test_changes_during_inspection_stop_the_removal(self):
        def edit(_):
            (self.work / "late").write_text("new work\n")
            return 0
        with patch.object(lead, "_size", edit):
            self.kept("changed during inspection", "--discard")

    def test_only_the_running_leader_may_run_it(self):
        for change in ({"sessionId": "another"}, {"state": "stopped"}, {"kind": "worker"}):
            self.lead_as(**change)
            with self.subTest(change):
                self.kept("HQ leader session", "--discard")
        self.lead_as()
        with patch.dict(os.environ, GIT_DIR=str(self.project / ".git")), self.assertRaises(ValueError):
            lead.retire_worktree(self.project, str(self.project), "hq-subreq-1")
        self.assertTrue(self.run_cli(), "control")


class GateTests(_Leader):
    def setUp(self):
        super().setUp()
        self.cli = shlex.join(["python3", str(ROOT / "scripts/agent_sub_run.py"), "--project", str(self.project)])
        self.retire = f"{self.cli} retire-worktree --target {self.project} --worktree"

    def decision(self, command, cwd=None):
        payload = {"tool_name": "Bash", "cwd": str(cwd or self.project), "session_id": LEADER,
                   "tool_input": {"command": command}}
        with redirect_stdout(io.StringIO()) as out:
            gate.decide(payload)
        # A silent answer lets the call run; a deferred one carries context without a decision.
        self.answer = out.getvalue()
        if not self.answer.strip():
            return "allow"
        return json.loads(self.answer)["hookSpecificOutput"].get("permissionDecision", "defer")

    def test_leader_command_is_admitted(self):
        for command in (f"{self.retire} hq-subreq-1", f"{self.retire} {self.work} --discard",
                        f"{self.cli} retire-worktree --discard --worktree=hq-subreq-1 --target={self.member}"):
            with self.subTest(command):
                self.assertEqual("allow", self.decision(command))
                self.assertTrue(shell_allowed(command, self.project))

    def test_other_targets_and_shapes_are_not_admitted(self):
        for tail in (self.project, "..", ".", "../hq-subreq-1", self.base / "outside", f"{self.work}/../../..",
                     f"{self.work}/.moru", f"{self.work.parent}/", f"{self.member}/.moru/worktrees/x", "'*'", "/",
                     "hq-subreq-1 --force", "hq-subreq-1 --worktree x", f"hq-subreq-1 --target {self.member}",
                     "hq-subreq-1 extra", "hq-subreq-1 && touch x", "hq-subreq-1 > out", "$(echo x)", ""):
            command = f"{self.retire} {tail}"
            with self.subTest(command):
                self.assertIsNone(gate.hq_lead_effect(command, cwd=self.project))
                self.assertEqual("deny", self.decision(command))
        for command in (f"{self.cli} retire-worktree --worktree hq-subreq-1",
                        f"{self.cli} retire-worktree --target . --worktree hq-subreq-1",
                        f"echo x | {self.retire} hq-subreq-1"):
            with self.subTest(command):
                self.assertEqual("deny", self.decision(command))

    def test_direct_removal_stays_blocked_for_the_leader(self):
        for command in (f"rm -rf {self.work}", f"git worktree remove {self.work}",
                        f"git worktree remove --force {self.work}", "git branch -D dev/feat/hq-subreq-1",
                        f"git -C {self.work} reset --hard", f"touch {self.project}/x"):
            with self.subTest(command):
                self.assertEqual("deny", self.decision(command))

    def test_sessions_that_do_not_lead_are_not_admitted(self):
        command = f"{self.retire} hq-subreq-1 --discard"
        evidence = self.base / "readonly.json"
        evidence.write_text(json.dumps({"route": {"command": "analysis"}, "execution_mode": {"read_only": True}}))
        with patch.object(gate, "session_evidence", return_value=evidence):
            self.assertEqual("deny", self.decision(command), "leader with an open read-only run")
        self.lead_as(sessionId="another")
        for cwd in (self.project, self.work):
            for spelled in (command, f"MORU_SESSION_ID=another {command}", f"env MORU_SESSION_ID=another {command}",
                            f"cd {self.project} && {command}"):
                with self.subTest(cwd=cwd, command=spelled):
                    self.assertIsNone(gate.hq_lead_effect(spelled, cwd=cwd))
                    self.assertEqual("deny", self.decision(spelled, cwd))
                    with patch.object(gate, "session_evidence", return_value=evidence):
                        self.assertEqual("deny", self.decision(spelled, cwd))
        # Only the action itself is refused, never text that mentions it.
        self.assertEqual("allow", self.decision(f"grep -rn 'agent_sub_run.py retire-worktree' {self.project}"))
        self.assertEqual("allow", self.decision(f"{self.cli} retire-worktree --help"))


if __name__ == "__main__":
    unittest.main()
