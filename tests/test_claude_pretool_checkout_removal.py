"""A checkout holding work or an open Moru run is not deleted through the gate.

Reproduces the loss of a task worktree whose branch had no commits of its own
(so it sat at an ancestor of main and looked merged) while it held modified
files, an untracked test and a running Moru run. `git worktree remove --force`
and `rm -rf` were deferred to the runtime's permission flow, which sees none
of that. Ordinary cleanup of a finished, clean, merged worktree stays allowed.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_claude_pretool_gate import _decide, _write_preflight  # also puts scripts/ on sys.path
from support.global_state import STATE_HOME_ENV
import agent_run_registry
from agent_repository_checkouts import (
    SETTLED_RUN_STATES, STALE_RUN_STATES, checkout_keeps_unfinished_work, checkout_removal_hazard,
    checkouts_with_run_state, unsettled_run_states,
)
from agent_worktree_identity import WorktreeSessionError, new_worktree_path, resolve_base_ref
from agent_worktree_session import create_worker_worktree, remove_worker_worktree
from agent_checkout_judgment import integration_evidence
from claude_pretool_checkout_removal import checkout_removal_denial, merged_worktree_removal


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


def _write_registry(checkout: Path, *states: str) -> None:
    runs = [{"run_id": f"{index:032x}", "state": state} for index, state in enumerate(states)]
    path = checkout / ".moru" / "run-registry.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema_version": 1, "runs": runs}), encoding="utf-8")


class _Repository(unittest.TestCase):
    def setUp(self) -> None:
        account = patch("agent_linked_checkout.authenticated_owner", return_value="owner")
        account.start()
        self.addCleanup(account.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        state_home = tempfile.TemporaryDirectory()
        self.addCleanup(state_home.cleanup)
        previous = os.environ.get(STATE_HOME_ENV)
        os.environ[STATE_HOME_ENV] = state_home.name
        self.addCleanup(
            lambda: os.environ.pop(STATE_HOME_ENV, None)
            if previous is None else os.environ.__setitem__(STATE_HOME_ENV, previous)
        )
        self.base = Path(temporary.name).resolve()
        self.main = self.base / "repo"
        self.main.mkdir()
        _git(self.main, "init", "-q", "-b", "main")
        _git(self.main, "config", "user.email", "tests@example.invalid")
        _git(self.main, "config", "user.name", "Moru Tests")
        (self.main / ".gitignore").write_text(".moru/\n", encoding="utf-8")
        (self.main / "module.py").write_text("value = 1\n", encoding="utf-8")
        _git(self.main, "add", "-A")
        _git(self.main, "commit", "-qm", "initial")
        self.worktrees = self.base / "repo-worktrees"
        self.task = self.worktrees / "task"
        # A task branch with no commits of its own: at main, so it looks merged.
        _git(self.main, "worktree", "add", "-q", "-b", "owner/fix/task", str(self.task), "main")

    def decision(self, command: str) -> tuple[str, str]:
        code, out = _decide(
            {
                "tool_name": "Bash",
                "cwd": str(self.main),
                "session_id": "removal-guard",
                "tool_input": {"command": command},
            }
        )
        self.assertEqual(0, code)
        if not out:
            return "silent", ""
        output = json.loads(out)["hookSpecificOutput"]
        return (
            output.get("permissionDecision", "defer"),
            output.get("permissionDecisionReason") or output.get("additionalContext", ""),
        )

    def removal_commands(self) -> list[str]:
        return [
            f"git worktree remove --force {self.task}",
            f"git worktree remove -f -f {self.task}",
            f"git -C {self.main} worktree remove --force ../repo-worktrees/task",
            f"rm -rf {self.task}",
            f"cd {self.worktrees} && rm -fr task",
            f"rm -r -f {self.worktrees}",
            f"git worktree remove --force {self.task} && git branch -D owner/fix/task",
        ]


class ReleaseBranchCleanupTests(_Repository):
    def test_named_local_release_requires_published_ancestry_and_preserves_tag(self):
        origin = self.base / "origin"
        _git(self.main, "clone", "-q", "--bare", ".", str(origin))
        _git(self.main, "remote", "add", "origin", str(origin))
        _git(self.main, "fetch", "origin")
        branch = "release/temporary"
        _git(self.main, "branch", branch)
        _git(self.main, "tag", branch)
        tag = _git(self.main, "rev-parse", f"refs/tags/{branch}")

        def denial(name, flag="-d"):
            return checkout_removal_denial(["git", "branch", flag, "--", name], self.main)

        self.assertTrue(denial("main"))
        self.assertTrue(denial(branch, "-D"))
        _git(self.main, "push", "origin", f"refs/heads/{branch}")
        self.assertTrue(denial(branch))
        _git(self.main, "push", "origin", f":refs/heads/{branch}")
        _git(self.main, "commit", "--allow-empty", "-qm", "local only")
        _git(self.main, "branch", "-f", branch, "HEAD")
        self.assertTrue(denial(branch))
        _git(self.main, "push", "origin", "main")
        self.assertEqual("", denial(branch))
        _git(self.main, "branch", "-d", "--", branch)
        self.assertEqual(tag, _git(self.main, "rev-parse", f"refs/tags/{branch}"))
        self.assertTrue(denial(branch), "tag alone must not satisfy branch lookup")


class DirtyCheckoutIsKeptTests(_Repository):
    def test_modified_and_untracked_files_refuse_every_removal_form(self) -> None:
        (self.task / "module.py").write_text("value = 2\n", encoding="utf-8")
        (self.task / "test_new.py").write_text("pass\n", encoding="utf-8")
        for command in self.removal_commands():
            with self.subTest(command=command):
                verdict, reason = self.decision(command)
                self.assertEqual("deny", verdict)
                self.assertIn("uncommitted or untracked changes", reason)
                self.assertIn(str(self.task), reason)
        self.assertTrue((self.task / "test_new.py").is_file())

    def test_untracked_file_alone_is_work(self) -> None:
        (self.task / "test_new.py").write_text("pass\n", encoding="utf-8")
        self.assertEqual("it has uncommitted or untracked changes", checkout_removal_hazard(self.task))

    def test_ignored_files_alone_are_not_work(self) -> None:
        (self.task / ".moru").mkdir()
        (self.task / ".moru" / "cache.txt").write_text("x\n", encoding="utf-8")
        self.assertEqual("", checkout_removal_hazard(self.task))


class UnsettledRunIsKeptTests(_Repository):
    def test_active_run_on_merged_looking_branch_refuses_even_plain_remove(self) -> None:
        # Clean as far as git can tell, and its branch is an ancestor of main.
        _write_registry(self.task, "completed", "running")
        _git(self.main, "merge-base", "--is-ancestor", "owner/fix/task", "main")
        for command in [f"git worktree remove {self.task}", *self.removal_commands()]:
            with self.subTest(command=command):
                verdict, reason = self.decision(command)
                self.assertEqual("deny", verdict)
                self.assertIn("unsettled Moru run (running)", reason)

    def test_every_unfinished_state_is_protected(self) -> None:
        for state in ("paused", "resuming", "interrupted", "blocked", "failed",
                      "reconcile_required", "claiming"):
            with self.subTest(state=state):
                _write_registry(self.task, state)
                self.assertIn(state, checkout_removal_hazard(self.task))

    def test_unreadable_registry_keeps_the_checkout(self) -> None:
        path = self.task / ".moru" / "run-registry.json"
        path.parent.mkdir(parents=True)
        path.write_text("{not json", encoding="utf-8")
        self.assertIn("unreadable", checkout_removal_hazard(self.task))

    def test_settled_states_match_the_registry(self) -> None:
        self.assertEqual(agent_run_registry.SETTLED_RUN_STATES, SETTLED_RUN_STATES)


class FinishedCleanCheckoutIsRemovableTests(_Repository):
    def test_local_default_cleanup_requires_separate_nonforced_steps(self):
        _git(self.main, "remote", "add", "origin", "https://example.invalid/r.git")
        remote = "refs/remotes/origin/main"
        _git(self.main, "update-ref", remote, "HEAD")
        (self.task / "module.py").write_text("value = 2\n")
        _git(self.task, "commit", "-qam", "task")
        _write_registry(self.task, "completed")
        worker = self.main / ".moru/worktrees/worker"
        _git(self.main, "worktree", "add", "-qb", "worker", str(worker))
        _write_preflight(worker, "removal-guard", command="cleanup")
        evidence, = (worker / ".moru/runs").glob("*/preflight.json")
        record = json.loads(evidence.read_text())
        remove = f"git worktree remove {self.task}"
        delete = "git branch -d owner/fix/task"
        _git(self.main, "branch", "owner/fix/copy", "owner/fix/task")
        copy = "git branch -d owner/fix/copy"

        def check(command, expected="deny"):
            with self.subTest(command=command, expected=expected):
                _, out = _decide({"tool_name": "Bash", "cwd": str(worker), "session_id": "removal-guard",
                                  "tool_input": {"command": command}})
                output = json.loads(out)["hookSpecificOutput"] if out else {}
                verdict = output.get("permissionDecision")
                reason = output.get("permissionDecisionReason")
                self.assertEqual(expected, verdict, reason)

        record["route"]["request_classification"] = {"intent_envelope": {
            "authority": "envelope", "effective_effect": "destructive", "schema_valid": True, "failures": []}}
        evidence.write_text(json.dumps(record))
        check(remove)
        check(copy)
        _git(self.main, "merge", "--ff-only", "owner/fix/task")
        check(delete)
        check(f"git worktree remove --force {self.task}")
        check("git branch -D owner/fix/copy")
        _write_registry(self.task, "running")
        check(remove)
        _write_registry(self.task, "completed")
        with patch("agent_linked_checkout.authenticated_owner", return_value="other"):
            check(remove)
            check(copy)
        _git(self.main, "update-ref", remote, _git(
            self.main, "commit-tree", "HEAD~1^{tree}", "-p", "HEAD~1", "-m", "diverged").strip())
        check(remove)
        check(copy)
        _git(self.main, "update-ref", remote, "HEAD~1")
        check(remove, "allow")
        _git(self.main, "worktree", "remove", str(self.task))
        check(delete, "allow")
        record["route"]["request_classification"]["intent_envelope"]["effective_effect"] = "git_write"
        evidence.write_text(json.dumps(record))
        check(delete)

    def test_worker_literal_cleanup(self):
        worker = self.main / ".moru/worktrees/worker"
        target = worker.parent / "finished"
        _git(self.main, "worktree", "add", "-qb", "worker", str(worker))
        _git(self.main, "worktree", "add", "-qb", "owner/fix/finished", str(target))
        _write_preflight(worker, "cleanup-worker", command="cleanup")
        evidence, = (worker / ".moru/runs").glob("*/preflight.json")
        record = json.loads(evidence.read_text())

        def check(command, expected):
            _, out = _decide({"tool_name": "Bash", "cwd": str(worker), "session_id": "cleanup-worker",
                              "tool_input": {"command": command}})
            verdict = json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else "silent"
            self.assertEqual(expected, verdict, command)

        git = f'git -C "{self.main}"'
        remove = f'{git} worktree remove "{target}"'
        check(remove, "deny")
        check(f"{git} branch -D owner/fix/finished", "deny")
        record["route"]["request_classification"] = {"intent_envelope": {
            "authority": "envelope", "effective_effect": "destructive", "schema_valid": True, "failures": []}}
        evidence.write_text(json.dumps(record))
        foreign = self.base / "foreign"
        _git(self.base, "clone", "-q", str(self.main), str(foreign))
        other = foreign / ".moru/worktrees/finished"
        _git(foreign, "worktree", "add", "-qb", "finished", str(other))
        for bad in (f"git -C {foreign} worktree remove {other}", f"git -C {foreign} branch -D owner/fix/finished",
                    f"{remove} && echo unsafe", f"{remove}; echo unsafe", f"{remove} $(echo unsafe)",
                    f"{git} branch -D main"):
            check(bad, "deny")
        (target / "module.py").write_text("unpublished\n")
        check(f"{git} worktree remove --force {target}", "deny")
        (target / "module.py").write_text("value = 1\n")
        check(f"git worktree remove {target}", "allow")
        check(remove, "allow")
        _git(self.main, "worktree", "remove", str(target))
        for flag in ("-d", "-D"):
            check(f"{git} branch {flag} owner/fix/finished", "allow")
        _git(self.main, "branch", "-d", "owner/fix/finished")
        self.assertFalse(target.exists())
        self.assertFalse(_git(self.main, "branch", "--list", "owner/fix/finished"))

    def test_published_squash_uses_same_judgment_at_removal(self) -> None:
        for name in ("first", "second"):
            (self.task / name).write_text(name + "\n")
            _git(self.task, "add", name)
            _git(self.task, "commit", "-qm", name)
        branch = "owner/fix/task"
        _git(self.main, "switch", "-qc", "published")
        _git(self.main, "merge", "--squash", branch)
        _git(self.main, "commit", "-qm", "publish as one commit")
        _git(self.main, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(self.main, "switch", "-q", "main")
        remove = ["git", "worktree", "remove", str(self.task)]
        discard = ["git", "branch", "-D", branch]
        self.assertEqual("unchanged merge tree",
                         integration_evidence(self.main, branch, "origin/main"))
        self.assertTrue(merged_worktree_removal(remove, self.main))
        self.assertEqual("", checkout_removal_denial(discard, self.main, session={}))

        (self.task / "second").write_text("second\nunpublished\n")
        self.assertFalse(merged_worktree_removal(remove, self.main))
        _git(self.task, "add", "second")
        _git(self.task, "commit", "-qm", "unpublished line")
        self.assertFalse(merged_worktree_removal(remove, self.main))
        self.assertIn("unmerged work", checkout_removal_denial(discard, self.main, session={}))

    def test_recommitted_patch_uses_local_default_without_remote(self) -> None:
        (self.task / "extra").write_text("same patch\n")
        _git(self.task, "add", "extra")
        _git(self.task, "commit", "-qm", "original task")
        (self.main / "extra").write_text("same patch\n")
        _git(self.main, "add", "extra")
        _git(self.main, "commit", "-qm", "recommitted")
        self.assertEqual("patch equivalence",
                         integration_evidence(self.main, "owner/fix/task", "main"))
        remove = ["git", "worktree", "remove", str(self.task)]
        self.assertTrue(merged_worktree_removal(remove, self.main))
        _write_registry(self.task, "running")
        self.assertFalse(merged_worktree_removal(remove, self.main))

    def test_finished_clean_merged_worktree_is_still_removed(self) -> None:
        _write_registry(self.task, "completed", "cancelled")
        command = f"git worktree remove {self.task}"
        for each in [command, *self.removal_commands()]:
            with self.subTest(command=each):
                # The task's `.moru/` makes it a Moru project, so the existing
                # workflow-entry rules still apply; this guard adds nothing.
                self.assertNotIn("deletes the checkout", self.decision(each)[1])
                self.assertEqual("", checkout_removal_hazard(self.task))
        _git(self.main, "worktree", "remove", str(self.task))
        _git(self.main, "branch", "-d", "owner/fix/task")
        self.assertFalse(self.task.exists())

    def test_unrelated_recursive_removal_is_not_read_as_a_checkout(self) -> None:
        (self.task / "module.py").write_text("value = 2\n", encoding="utf-8")
        (self.task / "build").mkdir()
        self.assertEqual("", checkout_removal_denial(["rm", "-rf", "build"], self.task))
        self.assertEqual("", checkout_removal_denial(["rm", str(self.task / "module.py")], self.main))
        self.assertEqual("", checkout_removal_denial(["git", "worktree", "prune"], self.main))
        self.assertEqual(
            "", checkout_removal_denial(["git", "worktree", "remove", str(self.base / "gone")], self.main)
        )

    def test_a_symlink_to_a_checkout_removes_only_the_link(self) -> None:
        (self.task / "module.py").write_text("value = 2\n", encoding="utf-8")
        link = self.base / "link"
        link.symlink_to(self.task)
        self.assertEqual("", checkout_removal_denial(["rm", "-rf", str(link)], self.base))


class MergedCleanupWithoutRunTests(_Repository):
    def setUp(self) -> None:
        super().setUp()
        (self.main / ".moru").mkdir()
        (self.main / "AGENTS.md").write_text("Use moru-hook.\n")
        _git(self.main, "add", "AGENTS.md")
        _git(self.main, "commit", "-qm", "workflow policy")

    def test_plain_removal_of_settled_merged_worktree_is_approved(self) -> None:
        _write_registry(self.task, "completed")
        self.assertEqual("allow", self.decision(f"git worktree remove {self.task}")[0])
        self.assertEqual("silent", self.decision(f"git worktree remove -f {self.task}")[0])

    def test_clean_merged_forced_removal_then_branch_delete_need_no_run(self) -> None:
        _write_registry(self.task, "completed")
        for command in (f"git worktree remove --force {self.task}",
                        f"git -C {self.main} worktree remove -f ../repo-worktrees/task"):
            with self.subTest(command=command):
                self.assertIn(self.decision(command)[0], {"allow", "silent"})
        _git(self.main, "worktree", "remove", "--force", str(self.task))
        self.assertIn(self.decision("git branch -d owner/fix/task")[0], {"allow", "silent"})
        _git(self.main, "branch", "-d", "owner/fix/task")
        self.assertFalse(self.task.exists())

    def test_branch_owner_is_required_only_when_a_remote_exists(self) -> None:
        _write_registry(self.task, "completed")
        for remote in _git(self.main, "remote").split():
            _git(self.main, "remote", "remove", remote)
        remove = ["git", "worktree", "remove", str(self.task)]
        with patch("agent_linked_checkout.authenticated_owner", side_effect=ValueError("unknown")):
            self.assertTrue(merged_worktree_removal(remove, self.main))
            # A remote with the same integrated history, but no provable account.
            _git(self.main, "remote", "add", "origin", "https://example.invalid/r.git")
            _git(self.main, "update-ref", "refs/remotes/origin/main", "HEAD")
            self.assertFalse(merged_worktree_removal(remove, self.main))
            verdict, reason = self.decision(f"git worktree remove {self.task}")
            self.assertEqual("deny", verdict)
            self.assertIn("ownership could not be verified", reason)
            self.assertNotIn("not merged into the default integration branch", reason)
        self.assertTrue(merged_worktree_removal(remove, self.main))

    def test_clean_settled_worktree_merged_into_local_main_ahead_of_origin_is_allowed(self) -> None:
        _write_registry(self.task, "completed")
        origin_base = _git(self.main, "rev-parse", "HEAD").strip()
        _git(self.main, "remote", "add", "origin", "https://example.invalid/r.git")
        _git(self.main, "update-ref", "refs/remotes/origin/main", origin_base)
        # Task branch commits work and merges locally into main without pushing to origin.
        (self.task / "module.py").write_text("value = 2\n")
        _git(self.task, "commit", "-qam", "local integrated work")
        _git(self.main, "merge", "-q", "--no-edit", "owner/fix/task")
        for flag in ("", "--force"):
            with self.subTest(flag=flag):
                self.assertIn(self.decision(f"git worktree remove {flag} {self.task}")[0], {"allow", "silent"})

        # Negative control 1: unmerged commit on task branch stays denied even when local main is ahead.
        (self.task / "module.py").write_text("value = 3\n")
        _git(self.task, "commit", "-qam", "unmerged work")
        self.assertEqual("deny", self.decision(f"git worktree remove {self.task}")[0])
        _git(self.task, "reset", "-q", "--hard", "HEAD~1")

        # Negative control 2: active run on locally merged worktree stays denied.
        _write_registry(self.task, "running")
        self.assertEqual("deny", self.decision(f"git worktree remove {self.task}")[0])
        _write_registry(self.task, "completed")

        # Negative control 3: diverged origin/main (not an ancestor of local main) stays denied.
        _git(self.main, "checkout", "-q", "-b", "origin-diverge", origin_base)
        (self.main / "other.py").write_text("x = 1\n")
        _git(self.main, "add", "other.py")
        _git(self.main, "commit", "-qm", "remote diverge")
        diverged = _git(self.main, "rev-parse", "HEAD").strip()
        _git(self.main, "checkout", "-q", "main")
        _git(self.main, "update-ref", "refs/remotes/origin/main", diverged)
        self.assertEqual("deny", self.decision(f"git worktree remove {self.task}")[0])

    def test_relative_git_cwd_is_applied_once(self) -> None:
        (self.main / "subdir").mkdir()
        self.assertIn(self.decision(
            f"git -C subdir worktree remove --force ../../repo-worktrees/task"
        )[0], {"allow", "silent"})

    def test_config_overrides_unknown_flags_and_unavailable_status_are_not_admitted(self) -> None:
        import claude_pretool_checkout_removal as removal

        for tokens in (["git", "-c", "core.worktree=elsewhere", "worktree", "remove", "--force", str(self.task)],
                       ["git", "worktree", "remove", "--unknown", str(self.task)]):
            self.assertFalse(merged_worktree_removal(tokens, self.main))
        read = removal._git_output
        with patch.object(removal, "_git_output", side_effect=lambda root, args:
                          None if args[0] == "status" else read(root, args)):
            self.assertFalse(merged_worktree_removal(
                ["git", "worktree", "remove", "--force", str(self.task)], self.main))

    def test_unmerged_worktree_head_refuses_plain_and_forced_removal(self) -> None:
        (self.task / "module.py").write_text("value = 2\n")
        _git(self.task, "commit", "-qam", "unmerged work")
        for flag in ("", "--force", "-f"):
            with self.subTest(flag=flag):
                self.assertEqual("deny", self.decision(f"git worktree remove {flag} {self.task}")[0])
        self.assertTrue(self.task.is_dir())

    def test_patch_equivalent_checkout_removal(self) -> None:
        (self.task / "module.py").write_text("value = 2\n")
        _git(self.task, "commit", "-qam", "topic")
        _git(self.main, "cherry-pick", "owner/fix/task")
        self.assertNotEqual(_git(self.main, "rev-parse", "HEAD"), _git(self.task, "rev-parse", "HEAD"))
        self.assertEqual("allow", self.decision(f"git worktree remove {self.task}")[0])
        (self.task / "module.py").write_text("value = 3\n")
        self.assertEqual("deny", self.decision(f"git worktree remove {self.task}")[0])

    def test_named_destructive_discard(self) -> None:
        (self.task / "module.py").write_text("value = 2\n")
        _git(self.task, "commit", "-qam", "unique")
        evidence = self.base / "preflight.json"
        record = {"route": {"command": "cleanup", "request_classification": {"intent_envelope": {
            "authority": "envelope", "effective_effect": "destructive",
            "schema_valid": True, "failures": []}}},
            "request_intake": {"request": "Discard branch owner/fix/task"}}
        session_id = "12345678-1234-1234-1234-123456789abc"
        session = {"runtime": "claude", "session_id": session_id}
        path = self.base / ".claude" / "projects" / "repo" / f"{session_id}.jsonl"
        path.parent.mkdir(parents=True)
        prompt = "이 브랜치 지워줘 (owner/fix/task)"
        row = {"type": "user", "sessionId": session_id, "uuid": "one", "cwd": str(self.main),
               "promptSource": "typed", "turnOrigin": "human", "origin": {"kind": "human"}}
        remove = ["git", "worktree", "remove", str(self.task)]
        discard = ["git", "branch", "-D", "owner/fix/task"]
        with patch("agent_runtime_session.resolve_runtime_evidence", return_value=evidence), \
                patch("agent_checkout_owner_message.Path.home", return_value=self.base):
            for label, content, changes, claim_changes, expected in (
                ("natural request", prompt, {}, {}, True),
                ("legacy phrasing", "Discard branch owner/fix/task", {}, {}, True),
                ("agent request only", prompt, {}, None, False),
                ("inline prefix", prompt.replace("task)", "task-more)"), {}, {}, False),
                ("punctuation prefix", prompt.replace("(owner/fix/task)", "owner/fix/task)more"), {}, {}, False),
                ("wrong quote", prompt, {}, {"quote": prompt + "!"}, False),
                ("other session", prompt, {"sessionId": "other"}, {}, False),
                ("other cwd", prompt, {"cwd": str(self.base)}, {}, False),
                ("ticket", prompt, {"type": "attachment"}, {}, False),
                ("tool output", prompt, {"isMeta": True}, {}, False),
                ("quoted AI reply", "> " + prompt, {}, {}, False),
                ("fenced AI reply", "~~~text\n" + prompt + "\n~~~", {}, {}, False),
                ("paste metadata", prompt, {"promptSource": "paste"}, {}, False),
            ):
                with self.subTest(label=label):
                    path.write_text(json.dumps({**row, **changes, "message": {"content": content}}) + "\n")
                    claim = None if claim_changes is None else {
                        "session_id": session_id, "message_id": "one", "quote": content, **claim_changes}
                    record["request_intake"]["owner_message"] = claim
                    evidence.write_text(json.dumps(record))
                    for command in (remove, discard):
                        self.assertEqual(expected, not checkout_removal_denial(command, self.main, session=session))
            path.write_text(json.dumps({**row, "message": {"content": prompt}}) + "\n")
            record["request_intake"]["owner_message"] = {
                "session_id": session_id, "message_id": "one", "quote": prompt}
            envelope = record["route"]["request_classification"]["intent_envelope"]
            envelope["effective_effect"] = "external_write"
            evidence.write_text(json.dumps(record))
            self.assertTrue(checkout_removal_denial(discard, self.main, session=session))
            envelope["effective_effect"] = "destructive"
            evidence.write_text(json.dumps(record))
            _git(self.main, "worktree", "lock", str(self.task))
            self.assertTrue(checkout_removal_denial(
                ["git", "worktree", "remove", "--force", str(self.task)], self.main, session=session))

    def test_dirty_merged_worktree_stays_denied(self) -> None:
        (self.task / "module.py").write_text("value = 2\n")
        self.assertEqual("deny", self.decision(f"git worktree remove --force {self.task}")[0])

    def test_codex_hq_parent_owner_message(self) -> None:
        (self.task / "module.py").write_text("value = 2\n")
        _git(self.task, "commit", "-qam", "unique")
        branch = "retire/topic"
        _git(self.main, "branch", branch, "owner/fix/task")
        _git(self.task, "reset", "-q", "--hard", "HEAD~1")
        worker_id = "00000000-0000-0000-0000-000000000001"
        parent_id = "00000000-0000-0000-0000-000000000002"
        session = {"runtime": "codex", "session_id": worker_id}
        run = f"hqrun-{worker_id}"
        status_path = self.main / ".moru" / "hq" / "runs" / run / "status.json"
        status_path.parent.mkdir(parents=True)
        status = {"runId": run, "origin": "lead_sub", "sessionId": worker_id, "runtime": "codex",
                  "parentSessionId": parent_id, "targetRepo": str(self.main), "workDir": str(self.task)}
        path = self.base / ".codex" / "sessions" / "2026" / "12" / "21" / f"rollout-date-{parent_id}.jsonl"
        path.parent.mkdir(parents=True)
        prompt = f"Please get rid of `{branch}`."
        metadata = {"type": "session_meta", "payload": {"id": parent_id, "source": "cli", "cwd": str(self.main)}}
        item = {"type": "UserMessage", "id": "parent-message",
                "content": [{"type": "text", "text": prompt, "text_elements": []}]}
        evidence = self.base / "preflight.json"
        evidence.write_text(json.dumps({"route": {"command": "cleanup", "request_classification": {
            "intent_envelope": {"authority": "envelope", "effective_effect": "destructive",
                                "schema_valid": True, "failures": []}}},
            "request_intake": {"request": "Retire unique work", "owner_message": {
                "session_id": parent_id, "message_id": "parent-message", "quote": prompt}}}))
        command = ["git", "-C", str(self.main), "branch", "-D", branch]
        foreign = self.base / "foreign"
        _git(self.base, "clone", "-q", str(self.main), str(foreign))
        with patch("agent_runtime_session.resolve_runtime_evidence", return_value=evidence), \
                patch("agent_checkout_owner_message.Path.home", return_value=self.base), \
                patch.dict(os.environ, {"MORU_HQ_ATTEMPT_RUN_ID": run}):
            for label, metadata_changes, item_changes, status_changes, expected in (
                ("verified parent", {}, {}, {}, True),
                ("different repository", {"cwd": str(foreign)}, {}, {}, False),
                ("agent-launched exec", {"source": "exec"}, {}, {}, False),
                ("assistant response", {}, {"type": "AgentMessage"}, {}, False),
                ("unlinked worker", {}, {}, {"sessionId": parent_id}, False),
                ("incorrect checkout", {}, {}, {"workDir": str(self.main)}, False),
                ("paste element", {}, {"content": [
                    {"type": "text", "text": prompt, "text_elements": [{"placeholder": "paste"}]}]}, {}, False),
            ):
                with self.subTest(label=label):
                    status_path.write_text(json.dumps({**status, **status_changes}))
                    rows = [{**metadata, "payload": {**metadata["payload"], **metadata_changes}},
                            {"type": "event_msg", "payload": {"type": "item_completed",
                                                            "item": {**item, **item_changes}}}]
                    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
                    self.assertEqual(expected, not checkout_removal_denial(command, self.task, session=session))

    def test_agy_and_grok_owner_messages_allow_only_native_human_input(self) -> None:
        (self.task / "module.py").write_text("value = 2\n")
        _git(self.task, "commit", "-qam", "unique")
        branch = "retire/topic"
        _git(self.main, "branch", branch, "owner/fix/task")
        _git(self.task, "reset", "-q", "--hard", "HEAD~1")
        foreign = self.base / "foreign"
        _git(self.base, "clone", "-q", str(self.main), str(foreign))
        worker_id = "00000000-0000-0000-0000-000000000001"
        parent_id = "00000000-0000-0000-0000-000000000002"
        run = f"hqrun-{worker_id}"
        status_path = self.main / ".moru" / "hq" / "runs" / run / "status.json"
        status_path.parent.mkdir(parents=True)
        status = {"runId": run, "origin": "lead_sub", "sessionId": worker_id,
                  "parentSessionId": parent_id, "targetRepo": str(self.main), "workDir": str(self.task)}
        evidence = self.base / "preflight.json"
        command = ["git", "-C", str(self.main), "branch", "-D", branch]
        prompt = f"Please get rid of `{branch}`."

        def check(expected, quote=prompt, message_id="0", session=None, **reference):
            claim = {"session_id": parent_id, "quote": quote, **(reference or {"message_id": message_id})}
            evidence.write_text(json.dumps({"route": {"command": "cleanup", "request_classification": {
                "intent_envelope": {"authority": "envelope", "effective_effect": "destructive",
                                    "schema_valid": True, "failures": []}}},
                "request_intake": {"request": "Retire unique work", "owner_message": claim}}))
            denial = checkout_removal_denial(command, self.task, session=session)
            self.assertEqual(expected, not denial)

        def jsonl(path, *rows):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))

        agy = self.base / ".gemini" / "antigravity-cli"
        transcript = agy / "brain" / parent_id / ".system_generated" / "logs" / "transcript.jsonl"
        history = agy / "history.jsonl"
        user = {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
                "created_at": "2026-12-21T00:00:00Z",
                "content": f"<USER_REQUEST>\n{prompt}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n</ADDITIONAL_METADATA>"}
        typed = {"display": prompt, "timestamp": 1, "workspace": str(self.main), "conversationId": parent_id}
        grok = self.base / ".grok" / "sessions" / "encoded" / parent_id
        summary = {"info": {"id": parent_id, "cwd": str(self.main)}}

        def chunk(meta=None, session_id=parent_id, kind="user_message_chunk", text=prompt):
            return {"timestamp": 7, "method": "session/update", "params": {
                "sessionId": session_id, "_meta": {"eventId": "0"},
                "update": {"sessionUpdate": kind, "content": {"type": "text", "text": text},
                           "_meta": {"promptIndex": 0, **(meta or {})}}}}

        with patch("agent_runtime_session.resolve_runtime_evidence", return_value=evidence), \
                patch("agent_checkout_owner_message.Path.home", return_value=self.base), \
                patch.dict(os.environ, {"MORU_HQ_ATTEMPT_RUN_ID": run}):
            for worker, recorded in (("claude", "claude"), ("antigravity", "agy"), ("grok", "grok")):
                session = {"runtime": worker, "session_id": worker_id}
                status_path.write_text(json.dumps({**status, "runtime": recorded}))
                for label, row, entry, expected in (
                    ("typed by owner", {}, {}, True),
                    ("subagent input", {"source": "SYSTEM_SDK"}, {}, False),
                    ("system message", {"type": "SYSTEM_MESSAGE"}, {}, False),
                    ("print mode, no history", {}, {"display": "other"}, False),
                    ("other conversation", {}, {"conversationId": worker_id}, False),
                    ("other project", {}, {"workspace": str(foreign)}, False),
                    ("slash command", {}, {"type": "slash_command"}, False),
                ):
                    with self.subTest(worker=worker, runtime="antigravity", label=label):
                        jsonl(transcript, {**user, **row})
                        jsonl(history, {**typed, **entry})
                        check(expected, session=session)
                jsonl(transcript, user)
                jsonl(history, typed)
                check(True, session=session, timestamp="2026-12-21T00:00:00Z")
                check(False, session=session, quote=prompt + "!")
                check(False, session=session, message_id="1")
                for path in (transcript, history):
                    real = path.with_name("forged")
                    path.rename(real)
                    path.symlink_to(real)
                    with self.subTest(worker=worker, symlink=path.name):
                        check(False, session=session)
                    path.unlink()
                    real.rename(path)
                brief = f"[Moru Sub-Run Preflight] remove `{branch}`."
                jsonl(transcript, {**user, "content": f"<USER_REQUEST>\n{brief}\n</USER_REQUEST>"})
                jsonl(history, {**typed, "display": brief})
                check(False, session=session, quote=brief)
                transcript.unlink()

                for label, row, changes, expected in (
                    ("typed by owner", chunk(), {}, True),
                    ("synthetic", chunk({"syntheticPrompt": True}), {}, False),
                    ("image attached", chunk({"imageNumbers": [1]}), {}, False),
                    ("agent reply", chunk(kind="agent_message_chunk"), {}, False),
                    ("other session row", chunk(session_id=worker_id), {}, False),
                    ("headless", chunk(), {"session_kind": "headless"}, False),
                    ("subagent", chunk(), {"session_kind": "subagent"}, False),
                    ("other project", chunk(), {"info": {"id": parent_id, "cwd": str(foreign)}}, False),
                    ("copied summary", chunk(), {"info": {"id": worker_id, "cwd": str(self.main)}}, False),
                ):
                    with self.subTest(worker=worker, runtime="grok", label=label):
                        jsonl(grok / "updates.jsonl", row)
                        (grok / "summary.json").write_text(json.dumps({**summary, **changes}))
                        check(expected, session=session)
                jsonl(grok / "updates.jsonl", chunk())
                (grok / "summary.json").write_text(json.dumps(summary))
                real = grok / "forged"
                (grok / "updates.jsonl").rename(real)
                (grok / "updates.jsonl").symlink_to(real)
                check(False, session=session)
                (grok / "updates.jsonl").unlink()

            # The same session's own input, under either spelling of the AGY runtime name.
            jsonl(transcript, user)
            jsonl(history, typed)
            status_path.write_text("{}")
            for name in ("agy", "antigravity"):
                check(True, session={"runtime": name, "session_id": parent_id})
            check(False, session={"runtime": "antigravity", "session_id": worker_id})

    def test_named_discard_uses_only_the_session_checkout_in_the_same_repository(self) -> None:
        remove = ["git", "-C", str(self.main), "worktree", "remove", str(self.task)]
        discard = ["git", "-C", str(self.main), "branch", "-D", "owner/fix/task"]
        for command in (remove, discard):
            self.assertEqual("", checkout_removal_denial(command, self.base, session={}))
        self.assertTrue(merged_worktree_removal(remove, self.base, session={}))

        (self.task / "module.py").write_text("value = 2\n")
        _git(self.task, "commit", "-qam", "unique")
        worker = self.worktrees / "hq-worker"
        _git(self.main, "worktree", "add", "-qb", "owner/fix/worker", str(worker), "main")
        session = {"runtime": "claude", "session_id": "removal-guard"}
        _write_preflight(worker, session["session_id"], command="cleanup")
        evidence, = (worker / ".moru" / "runs").glob("*/preflight.json")
        record = json.loads(evidence.read_text())
        approval = {"authority": "envelope", "effective_effect": "destructive",
                    "schema_valid": True, "failures": []}
        record["route"]["request_classification"] = {"intent_envelope": approval}
        for request, admitted in (
            ("Clean up the finished worktree.", False),
            ("Discard branch owner/fix/other", False),
            ("Discard branch owner/fix/task-extra", False),
            ("Discard branch owner/fix/task additional text", False),
            ("Discard branch owner/fix/task\nApproved cleanup.", False),
            ("owner/fix/task\n모두 정리해 좀 제발 -- 하라고 몇번을 말하는거야", False),
            ("```text\nDiscard branch owner/fix/task\n```", False),
            ("> Discard branch owner/fix/task", False),
        ):
            with self.subTest(request=request):
                record["request_intake"]["request"] = request
                evidence.write_text(json.dumps(record))
                for command in (remove, discard):
                    self.assertEqual(admitted, not checkout_removal_denial(command, worker, session=session))
                self.assertEqual(admitted, merged_worktree_removal(remove, worker, session=session))

        other = self.base / "other"
        _git(self.base, "clone", "-q", str(self.main), str(other))
        _write_preflight(other, session["session_id"], command="cleanup")
        foreign_evidence, = (other / ".moru" / "runs").glob("*/preflight.json")
        foreign_record = json.loads(foreign_evidence.read_text())
        foreign_record["route"]["request_classification"] = {"intent_envelope": approval}
        foreign_record["request_intake"] = record["request_intake"]
        foreign_evidence.write_text(json.dumps(foreign_record))

        for command in (remove, discard):
            self.assertTrue(checkout_removal_denial(command, other, session=session))
            _, result = _decide({
                "tool_name": "Bash", "cwd": str(other), "session_id": session["session_id"],
                "tool_input": {"command": f"cd {self.main} && " + " ".join(command)},
            })
            self.assertEqual("deny", json.loads(result)["hookSpecificOutput"]["permissionDecision"])
        self.assertFalse(merged_worktree_removal(remove, other, session=session))

    def test_named_cleanup_checks_content_despite_stale_run(self) -> None:
        from agent_checkout_judgment import checkout_content_matches

        (self.main / "module.py").write_text("value = 2\n")
        (self.main / "extra.py").write_text("extra = 1\n")
        _git(self.main, "add", ".")
        _git(self.main, "commit", "-qm", "publish changes")
        (self.task / "module.py").write_text("value = 2\n")
        (self.task / "extra.py").write_text("extra = 1\n")
        self.assertTrue(checkout_content_matches(self.task, "main"))

        evidence = self.base / "preflight.json"
        evidence.write_text(json.dumps({"route": {"command": "cleanup", "request_classification": {
            "intent_envelope": {"authority": "envelope", "effective_effect": "destructive",
                                "schema_valid": True, "failures": []}}},
            "request_intake": {"request": "owner/fix/task"}}))
        registry = self.task / ".moru" / "run-registry.json"
        registry.parent.mkdir(exist_ok=True)
        registry.write_text(json.dumps({"runs": [{"state": "running"}]}))
        command = ["git", "worktree", "remove", "--force", str(self.task)]
        session = {"session_id": "test"}
        with patch("agent_runtime_session.resolve_runtime_evidence", return_value=evidence), \
                patch("agent_aux_worktrees._cwd_paths", return_value=[]):
            self.assertEqual("", checkout_removal_denial(command, self.main, session=session))
            self.assertTrue(merged_worktree_removal(command, self.main, session=session))
            (self.task / "extra.py").write_text("extra = 9\n")
            self.assertTrue(checkout_removal_denial(command, self.main, session=session))
            self.assertFalse(merged_worktree_removal(command, self.main, session=session))

    def test_branch_capital_d_and_force_stay_governed(self) -> None:
        for options in ("-D", "-d --force", "-df"):
            with self.subTest(options=options):
                self.assertNotIn(self.decision(f"git branch {options} owner/fix/task")[0],
                                 {"allow", "silent"})

    def test_branch_delete_leaves_unmerged_branch_to_git_refusal(self) -> None:
        _git(self.task, "commit", "--allow-empty", "-qm", "unmerged work")
        _git(self.main, "branch", "unmerged", "owner/fix/task")
        # -d is self-protecting: admission does not turn it into a forced deletion.
        self.assertIn(self.decision("git branch -d unmerged")[0], {"allow", "silent"})
        result = subprocess.run(["git", "branch", "-d", "unmerged"], cwd=self.main,
                                capture_output=True, text=True, timeout=10)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("not fully merged", result.stderr)
        _git(self.main, "show-ref", "--verify", "refs/heads/unmerged")

    def test_cross_repository_branch_discard_requires_bound_target_cleanup(self) -> None:
        branch = "rescue/unique"
        for value, name in enumerate((branch, branch + "-extra"), start=2):
            # Each branch holds work no surviving branch carries.
            (self.task / "module.py").write_text(f"value = {value}\n")
            _git(self.task, "commit", "-qam", name)
            _git(self.main, "branch", name, "owner/fix/task")
            _git(self.task, "reset", "-q", "--hard", "HEAD~1")
        other = self.base / "other"
        _git(self.base, "clone", "-q", str(self.main), str(other))
        _git(other, "branch", branch, "origin/" + branch)
        session = {"runtime": "claude", "session_id": "removal-guard"}
        _write_preflight(self.main, session["session_id"], command="cleanup")
        evidence, = (self.main / ".moru" / "runs").glob("*/preflight.json")
        record = json.loads(evidence.read_text())
        record["route"]["request_classification"] = {"intent_envelope": {
            "authority": "envelope", "effective_effect": "destructive",
            "schema_valid": True, "failures": [],
        }}
        for label, target, name, request, session_id, route, expected in (
            ("agent request without owner evidence", self.main, branch, f"Discard branch {branch}",
             "removal-guard", "cleanup", False),
            ("no directive", self.main, branch, "Inspect the branch.",
             "removal-guard", "cleanup", False),
            ("different branch", self.main, branch, "Discard branch rescue/other",
             "removal-guard", "cleanup", False),
            ("longer branch", self.main, branch + "-extra", f"Discard branch {branch}",
             "removal-guard", "cleanup", False),
            ("unapproved target", other, branch, f"Discard branch {branch}",
             "removal-guard", "cleanup", False),
            ("different session", self.main, branch, f"Discard branch {branch}",
             "other-session", "cleanup", False),
            ("different route", self.main, branch, f"Discard branch {branch}",
             "removal-guard", "feature", False),
            ("exact list cleanup", self.main, branch,
             f"{branch}\nrescue/other\n모두 정리해 좀 제발 -- 하라고 몇번을 말하는거야",
             "removal-guard", "cleanup", False),
            ("list without intent", self.main, branch, f"{branch}\nInspect the list.",
             "removal-guard", "cleanup", False),
            ("partial list name", self.main, branch, f"{branch}-extra\nDelete them.",
             "removal-guard", "cleanup", False),
            ("prefix list name", self.main, branch + "-extra", f"{branch}\nDelete them.",
             "removal-guard", "cleanup", False),
            ("inline list name", self.main, branch, f"Branch {branch} is listed.\nDelete them.",
             "removal-guard", "cleanup", False),
            ("negated deletion", self.main, branch, f"{branch}\nDo not delete these branches.",
             "removal-guard", "cleanup", False),
            ("foreign repository list", other, branch, f"{branch}\n버려줘",
             "removal-guard", "cleanup", False),
            ("different session list", self.main, branch, f"{branch}\n삭제해줘",
             "other-session", "cleanup", False),
            ("different route list", self.main, branch, f"{branch}\nDiscard them.",
             "removal-guard", "feature", False),
            *(("affirmative list", self.main, branch, f"{branch}\n{directive}",
               "removal-guard", "cleanup", False)
              for directive in ("버려줘", "지워주세요", "모두 삭제", "Discard them.", "Please delete these branches.")),
        ):
            with self.subTest(label=label):
                record["request_intake"]["request"] = request
                record["route"]["command"] = route
                evidence.write_text(json.dumps(record))
                command = ["git", "-C", str(target), "branch", "-D", name]
                cwd = self.main if target == other else other
                self.assertEqual(expected, not checkout_removal_denial(
                    command, cwd, session={**session, "session_id": session_id},
                ))

    def test_forced_branch_delete_requires_exact_discard_for_unique_work(self) -> None:
        _git(self.task, "commit", "--allow-empty", "-qm", "unique")
        _git(self.main, "branch", "unique", "owner/fix/task")
        _git(self.task, "reset", "-q", "--hard", "HEAD~1")
        self.assertEqual("deny", self.decision("git branch -D unique")[0])


class WorkerWorktreeRunTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve() / "project"
        self.project.mkdir()
        (self.project / ".gitignore").write_text(".moru/\n", encoding="utf-8")
        (self.project / "tracked.txt").write_text("tracked\n", encoding="utf-8")
        _git(self.project, "init", "-q")
        _git(self.project, "config", "user.email", "tests@example.invalid")
        _git(self.project, "config", "user.name", "Moru Tests")
        _git(self.project, "add", "-A")
        _git(self.project, "commit", "-qm", "initial")
        self.worktree = new_worktree_path(self.project)
        create_worker_worktree(self.project, resolve_base_ref(self.project), self.worktree)

    def test_forced_removal_still_keeps_an_unsettled_run(self) -> None:
        _write_registry(self.worktree, "running")
        with self.assertRaises(WorktreeSessionError):
            remove_worker_worktree(self.project, self.worktree, force=True)
        self.assertTrue(self.worktree.is_dir())

    def test_settled_run_does_not_block_removal(self) -> None:
        _write_registry(self.worktree, "completed")
        self.assertTrue(remove_worker_worktree(self.project, self.worktree))
        self.assertFalse(self.worktree.exists())


if __name__ == "__main__":
    unittest.main()


class StaleRunOnMergedCheckoutTests(_Repository):
    """A run left interrupted, blocked or failed gives way once the remote integration branch has the checkout."""

    def setUp(self) -> None:
        super().setUp()
        remote = self.base / "remote.git"
        _git(self.base, "init", "-q", "--bare", str(remote))
        _git(self.main, "remote", "add", "origin", str(remote))
        (self.task / "module.py").write_text("value = 2\n", encoding="utf-8")
        _git(self.task, "commit", "-qam", "task")
        _git(self.task, "push", "-q", "origin", "HEAD:main")
        _git(self.main, "fetch", "-q", "origin")
        _git(self.main, "merge", "-q", "--ff-only", "origin/main")

    def test_stale_states_on_a_clean_checkout_the_remote_has_are_removable(self) -> None:
        for state in sorted(STALE_RUN_STATES):
            with self.subTest(state=state):
                _write_registry(self.task, "completed", state)
                self.assertEqual("", checkout_removal_hazard(self.task))
        self.assertNotIn("deletes the checkout", self.decision(f"git worktree remove {self.task}")[1])

    def test_a_live_run_still_keeps_the_merged_checkout(self) -> None:
        for state in ("running", "paused", "resuming", "claiming", "reconcile_required"):
            with self.subTest(state=state):
                _write_registry(self.task, "interrupted", state)
                self.assertIn(state, checkout_removal_hazard(self.task))

    def test_local_changes_or_an_unpushed_commit_still_keep_it(self) -> None:
        _write_registry(self.task, "interrupted")
        (self.task / "scratch.txt").write_text("x\n", encoding="utf-8")
        self.assertIn("unsettled Moru run (interrupted)", checkout_removal_hazard(self.task))
        (self.task / "scratch.txt").unlink()
        (self.task / "module.py").write_text("value = 3\n", encoding="utf-8")
        _git(self.task, "commit", "-qam", "local only")
        self.assertIn("unsettled Moru run (interrupted)", checkout_removal_hazard(self.task))
        verdict, reason = self.decision(f"git worktree remove {self.task}")
        self.assertEqual("deny", verdict)
        self.assertIn("unsettled Moru run", reason)

    def test_disposable_checkouts_keep_the_old_rule(self) -> None:
        _write_registry(self.task, "blocked")
        self.assertIn("blocked", checkout_removal_hazard(self.task, count_changes=False))
