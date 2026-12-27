"""Owner-approved discard of exact worktrees: lead request, preflight binding, real gate.

Commands run only inside a temporary repository, and only after the gate
admitted them.
"""
import io
import json
import os
import shlex
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]
import agent_approved_recovery as recovery
import agent_sub_run as sub
import agent_sub_run_preflight as preflight
import test_agent_approved_recovery as base

DESTRUCTIVE = dict(requested_effect="destructive", approved_effect="destructive")


class _Drafts(base._Repository):
    """`other` and `spare` hold unique drafts; only `other` is approved."""

    def setUp(self):
        super().setUp()
        account = patch("agent_linked_checkout.authenticated_owner", return_value="owner")
        account.start()
        self.addCleanup(account.stop)
        self.git("branch", "-m", "owner/fix/other", cwd=self.other)
        self.git("branch", "develop")
        self.spare = self.other.with_name("spare")
        self.git("worktree", "add", str(self.spare))
        for work in (self.other, self.spare):
            (work / "a").write_text("unique draft\n")
            (work / "notes").write_text("unique draft\n")
        self.remove = f'git worktree remove --force "{self.other}"'
        self.approve(str(self.other))

    def request(self, *named, **options):
        options = {**DESTRUCTIVE, "target": self.repo, "wait_seconds": 0, **options}
        done = sub.request_sub_run(self.repo, "claude", "Discard the approved drafts", environ={},
                                   approved_discard=list(named), **options)
        return done["reqId"]

    def saved(self, req_id):
        return self.repo / f".moru/hq/sub-requests/{req_id}.json"

    def start(self, req_id, effect="destructive", **options):
        """Exactly what Moru Control passes: the request id, never the discard paths."""
        self.actor = self.repo / f".moru/worktrees/hq-{req_id}"
        if not self.actor.exists():
            self.git("worktree", "add", str(self.actor))
        self.run_info = preflight.prepare_sub_run_preflight(
            requesting_project=self.repo, target_repo=self.repo, work_dir=self.actor, rules=ROOT, runtime="claude",
            prompt="Discard the approved drafts", req_id=req_id, requested_effect=effect, approved_effect=effect,
            **options)
        self.marker = Path(self.run_info["evidencePath"]).with_name("sub-run-binding.json")

    def approve(self, *named):
        self.start(self.request(*named))

    def run_admitted(self, command):
        self.assertEqual("allow", self.decision(command), f"{command}\n{self.reason}")
        subprocess.run(shlex.split(command), cwd=self.actor, check=True, capture_output=True)


class ApprovedDiscardTests(_Drafts):
    def test_directory_watcher_does_not_change_discard_authority(self):
        code = ("import os,sys; fds=[os.open(p,os.O_RDONLY) for p in sys.argv[1:]]; "
                "print(len(fds),flush=True); input()")
        with subprocess.Popen([sys.executable, "-c", code, self.other, self.spare],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as watcher:
            try:
                self.assertEqual(b"2", watcher.stdout.readline().strip())
                self.refused(f'git worktree remove --force "{self.spare}"')
                self.run_admitted(self.remove)
                self.assertIsNone(watcher.poll())
                self.assertTrue((self.spare / "notes").exists())
            finally:
                watcher.communicate(b"\n")

    def test_removes_the_dirty_worktree_then_its_branch(self):
        self.assertIn(self.remove, self.run_info["prompt"])
        self.assertEqual("", self.sentence("git branch -D owner/fix/other"), "its worktree still exists")
        self.run_admitted(self.remove)
        self.assertFalse(self.other.exists())
        self.run_admitted("git branch -D owner/fix/other")
        self.assertEqual("", self.git("branch", "--list", "owner/fix/other"))
        self.assertTrue((self.spare / "notes").exists())

    def test_drafts_can_be_discarded_in_place_first(self):
        for command in (f"git -C {self.other} restore --staged --worktree -- .", f"git -C {self.other} clean -fd -- .",
                        f"git -C {self.repo} worktree remove {self.other}"):
            self.run_admitted(command)
        self.assertFalse(self.other.exists())

    def test_branch_merged_only_into_develop_is_removed(self):
        self.git("commit", "-am", "landed on develop", cwd=self.other)
        self.git("branch", "-f", "develop", "owner/fix/other")
        self.approve("other")
        self.run_admitted(self.remove)
        self.run_admitted("git branch -D owner/fix/other")

    def test_other_targets_and_command_forms_stay_refused(self):
        # A branch already merged into main needs no grant, so give this one work of its own.
        self.git("commit", "-am", "unmerged", cwd=self.spare)
        (self.spare / "a").write_text("unique draft\n")
        link = self.other.with_name("link")
        link.symlink_to(self.other)
        outside = self.repo.parent / "outside"
        self.git("worktree", "add", str(outside))
        (outside / "a").write_text("unique draft\n")
        for path in (self.spare, self.repo, self.actor, outside, link, f"{self.other}/../other",
                     f"{self.other}/../spare", f"{self.other.parent}/*", f"{self.other.parent}/oth?r", "../other"):
            with self.subTest(path):
                self.assertEqual("", self.sentence(f"git worktree remove --force {path}"))
                self.not_admitted(f"git worktree remove --force {path}")
        for command in (f"git -C {self.spare} restore -- .", f"git -C {self.spare} reset --hard",
                        "git branch -D spare", "git branch -D main",
                        f"rm -rf {self.other}", f"{self.remove} && git branch -D owner/fix/other",
                        f"git worktree remove --force --force {self.other}", f"{self.remove} {self.spare}"):
            with self.subTest(command):
                self.assertEqual("", self.sentence(command))
                self.not_admitted(command)
        self.assertEqual("", self.sentence("git branch -D develop"))
        self.assertEqual("allow", self.decision(self.remove), "control")

    def test_grant_needs_this_session_run_and_checkout(self):
        self.assertIn(self.decision(self.remove, session="different"), ("deny", "ask"))
        binding = json.loads(self.marker.read_text())
        bound = binding[recovery.GRANT_KEY][str(self.other)]
        for change in ({"coreRunId": "other"}, {"workDir": str(self.spare)}, {recovery.GRANT_KEY: {}},
                       {recovery.GRANT_KEY: {str(self.spare): bound}}):
            self.marker.write_text(json.dumps({**binding, **change}))
            with self.subTest(change):
                self.refused(self.remove)
        self.marker.write_text(json.dumps(binding))
        with patch.dict(os.environ, GIT_DIR=str(self.repo / ".git")):
            self.assertEqual("", self.sentence(self.remove))
        self.assertEqual("allow", self.decision(self.remove), "control")

    def sentence(self, command):
        import claude_pretool_gate as gate
        with patch.dict(os.environ, MORU_PRETOOL_RUNTIME="claude"):
            return recovery.approved_discard(self.actor, self.run_info["sessionId"], command, shlex.split(command),
                                             gate.session_evidence, gate.evidence_is_fresh)

    def test_worktree_with_an_open_run_is_kept(self):
        registry = self.other / ".moru/run-registry.json"
        registry.parent.mkdir(exist_ok=True)
        for state in ("running", "paused", "claiming", "failed"):
            registry.write_text(json.dumps({"runs": [{"run_id": "x", "state": state, "owner": {"pid": os.getpid()}}]}))
            with self.subTest(state):
                self.refused(self.remove)
        registry.unlink()
        status = self.repo / ".moru/hq/runs/r/status.json"
        status.parent.mkdir(parents=True)
        status.write_text(json.dumps({"state": "running", "workDir": str(self.other)}))
        self.refused(self.remove)
        status.unlink()
        self.assertEqual("allow", self.decision(self.remove), "control")

    def test_worktree_held_by_a_process_or_lock_is_kept(self):
        with (self.other / "a").open("a") as held:
            for name, options in (("cwd", {"cwd": self.other}), ("open file", {"stdout": held})):
                worker = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE, **options)
                try:
                    with self.subTest(name):
                        self.refused(self.remove)
                finally:
                    worker.communicate(b"\n")
        self.git("worktree", "lock", str(self.other))
        self.refused(self.remove)
        self.git("worktree", "unlock", str(self.other))
        with patch.object(recovery, "_open_files", side_effect=OSError):
            self.refused(self.remove)
        self.assertEqual("allow", self.decision(self.remove), "control")

    def test_commits_no_integration_branch_holds_are_kept(self):
        self.git("commit", "-am", "after approval", cwd=self.other)
        self.refused(self.remove)
        self.approve("other")
        self.run_admitted(self.remove)
        self.refused("git branch -D owner/fix/other")
        self.assertIn("other", self.git("branch", "--list", "owner/fix/other"))


class RequestTests(_Drafts):
    def test_paths_and_names_are_stored_canonically(self):
        req_id = self.request("spare", f"{self.other}/", str(self.other))
        self.assertEqual([str(self.spare), str(self.other)],
                         json.loads(self.saved(req_id).read_text())["approvedDiscard"])

    def test_start_command_takes_repeated_worktrees(self):
        argv = ["--project", str(self.repo), "start", "--runtime", "claude", "--brief-file", "-", "--wait", "0",
                "--target", str(self.repo), "--approved-discard", "other", "--approved-discard", str(self.spare)]
        effects = ["--requested-effect", "destructive", "--approved-effect", "destructive"]
        with patch("sys.stdin", io.StringIO("Discard drafts")), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0, sub.main(argv + effects))
        saved = json.loads(self.saved(json.loads(out.getvalue())["reqId"]).read_text())
        self.assertEqual([str(self.other), str(self.spare)], saved["approvedDiscard"])
        with patch("sys.stdin", io.StringIO("Discard drafts")), redirect_stderr(io.StringIO()) as error:
            self.assertEqual(1, sub.main(argv))
        self.assertIn("--approved-discard requires", error.getvalue())

    def test_unsafe_requests_are_rejected(self):
        self.other.with_name("link").symlink_to(self.other)
        self.git("worktree", "add", "--detach", str(self.other.with_name("detached")))
        self.git("worktree", "add", str(self.other.with_name("dev")), "develop")
        outside = self.repo.parent / "outside"
        self.git("worktree", "add", str(outside))
        for name in ("", ".", "..", "*", "oth?r", "missing", "link", "detached", "dev", "../worktrees/other",
                     str(self.repo), str(outside), str(self.other / ".moru"), f"{self.other}/../spare",
                     f"{self.other.parent}/*", str(self.other.parent), "/"):
            with self.subTest(name), self.assertRaises(ValueError):
                self.request(name)
        for options in (dict(requested_effect="git_write", approved_effect="git_write"),
                        dict(requested_effect=None, approved_effect=None), dict(command="feature"),
                        dict(isolation="shared"), dict(terminal=True), dict(allow_raw_agents=True),
                        dict(approved_path=str(self.other / "x"))):
            with self.subTest(options), self.assertRaises(ValueError):
                self.request("other", **options)
        self.request("other")


class PreflightTests(_Drafts):
    def test_non_destructive_run_cannot_bind_a_grant(self):
        req_id = self.request("other")
        for effect in ("local_write", "git_write"):
            with self.subTest(effect), self.assertRaises(ValueError):
                self.start(req_id, effect)
        with self.assertRaises(ValueError):
            self.start(req_id, command="feature")

    def test_changed_request_file_is_checked_again(self):
        req_id = self.request("other")
        path = self.saved(req_id)
        original = json.loads(path.read_text())
        actor = self.repo / f".moru/worktrees/hq-{req_id}"
        for change in ({"approvedDiscard": "other"}, {"approvedDiscard": [1]}, {"reqId": "subreq-x"},
                       {"approvedDiscard": [str(self.repo)]}, {"approvedDiscard": [str(actor)]}):
            path.write_text(json.dumps({**original, **change}))
            with self.subTest(change), self.assertRaises(ValueError):
                self.start(req_id)

    def test_ordinary_cleanup_gets_no_grant(self):
        self.start(self.request())
        self.assertNotIn(recovery.GRANT_KEY, json.loads(self.marker.read_text()))
        self.refused(self.remove)


class DevelopDuplicateTests(base._Repository):
    """No grant: only copies that an integration branch already holds may go."""

    def setUp(self):
        super().setUp()
        self.git("checkout", "-b", "topic")
        (self.repo / "a").write_text("landed\n")
        self.git("commit", "-am", "landed")
        self.git("checkout", "main")
        (self.other / "a").write_text("landed\n")
        self.restore = f"git -C {self.other} restore --staged --worktree -- ."

    def test_develop_and_published_branches_count(self):
        self.refused(self.restore)
        for ref in ("refs/heads/develop", "refs/remotes/origin/develop", "refs/remotes/origin/main"):
            with self.subTest(ref):
                self.git("update-ref", ref, "topic")
                self.assertEqual("allow", self.decision(self.restore), self.reason)
                (self.other / "a").write_text("unique\n")
                self.refused(self.restore)
                (self.other / "a").write_text("landed\n")
                self.git("update-ref", "-d", ref)
        for ref in ("refs/heads/develop-old", "refs/remotes/fork/develop"):
            with self.subTest(ref):
                self.git("update-ref", ref, "topic")
                self.refused(self.restore)
                self.git("update-ref", "-d", ref)


if __name__ == "__main__":
    unittest.main()
