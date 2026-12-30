"""A finished worktree run admits the fast-forward that brings it home.

The goal loop finishes in `<repo>/.moru/worktrees/<slice>` and then runs
`git -C <repo> merge --ff-only <sha>`. That merge used to need a second
lifecycle in the main checkout, because publication admission covered only
add/commit/push/tag and looked the finish up against the checkout the command
names rather than the worktree that held the run.
"""

from __future__ import annotations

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
sys.path.insert(0, str(ROOT / "scripts"))
# This checkout's `tests` package, not whichever one the shell happens to sit
# in: the suite runs from a linked worktree beside the main checkout, and both
# hold a directory of this name.
sys.path.insert(0, str(ROOT))

import importlib.util

import claude_pretool_gate as gate
from agent_publication_admission import PublicationAdmission
from agent_run_registry import transition_run
from agent_runtime_session import resolve_runtime_evidence
from support.global_state import STATE_HOME_ENV

from tests.test_claude_pretool_gate import _write_preflight
from tests.test_agent_land_commit import fail_ref_commit, reported_stash_fixture

_HOOK_SPEC = importlib.util.spec_from_file_location(
    "agent_hook_fast_forward_line", ROOT / "scripts" / "agent-hook.py"
)
agent_hook = importlib.util.module_from_spec(_HOOK_SPEC)
_HOOK_SPEC.loader.exec_module(agent_hook)


_STATE_HOME: "tempfile.TemporaryDirectory | None" = None
_OUTER_STATE_HOME: "str | None" = None


def setUpModule() -> None:
    """Keep the session-project index out of the developer's own `~/.moru`."""

    global _STATE_HOME, _OUTER_STATE_HOME
    _OUTER_STATE_HOME = os.environ.get(STATE_HOME_ENV)
    _STATE_HOME = tempfile.TemporaryDirectory()
    os.environ[STATE_HOME_ENV] = _STATE_HOME.name


def tearDownModule() -> None:
    if _OUTER_STATE_HOME is None:
        os.environ.pop(STATE_HOME_ENV, None)
    else:
        os.environ[STATE_HOME_ENV] = _OUTER_STATE_HOME
    if _STATE_HOME is not None:
        _STATE_HOME.cleanup()


def _gate_environment() -> dict:
    """Only what the gate needs to run, so no ambient hint decides a verdict.

    `PATH` and `HOME` stay because the admission shells out to git and reads
    the host-config rule against the home directory; clearing them would make
    every repository read fail for a reason the case is not about.
    """

    kept = {
        name: os.environ[name]
        for name in ("PATH", "HOME", STATE_HOME_ENV)
        if name in os.environ
    }
    return kept


class FinishedWorktreeIntegrationTests(unittest.TestCase):
    """The admission itself: one repository, one finished worktree, one commit."""

    SESSION = "worktree-finish-session"

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.main = (Path(self.temp.name).resolve() / "main")
        self.main.mkdir()
        self.git(self.main, "init", "-q", "-b", "main")
        self.git(self.main, "config", "user.email", "test@example.invalid")
        self.git(self.main, "config", "user.name", "Test")
        (self.main / ".gitignore").write_text(".moru/\n")
        (self.main / "AGENTS.md").write_text("uses moru-hook\n")
        (self.main / "source").write_text("original")
        self.git(self.main, "add", ".")
        self.git(self.main, "commit", "-qm", "base")
        self.worktree = self.main / ".moru" / "worktrees" / "slice"
        self.git(self.main, "worktree", "add", "-q", "-b", "slice", str(self.worktree))
        self.worktree = self.worktree.resolve()
        self.evidence = self.worktree / ".moru" / "runs" / "example" / "preflight.json"
        self.evidence.parent.mkdir(parents=True)

    def git(self, root: Path, *arguments: str) -> str:
        return subprocess.run(
            ["git", "-C", str(root), *arguments],
            check=True, capture_output=True, text=True,
        ).stdout

    def finish(self, effect: str = "git_write") -> bool:
        """Write the receipt a passing finish writes, for the given route effect."""

        self.evidence.write_text(json.dumps({
            "rules": str(self.worktree),
            "route": {"request_classification": {"intent_envelope": {
                "authority": "envelope", "schema_valid": True,
                "failures": [], "effective_effect": effect,
            }}},
        }))
        return PublicationAdmission.record_finish(self.worktree, self.evidence)

    def slice_commit(self) -> str:
        """The reviewed change, attested, then committed exactly as finished."""

        (self.worktree / "source").write_text("reviewed change")
        assert self.finish()
        self.git(self.worktree, "add", "-A")
        self.git(self.worktree, "commit", "-qm", "slice work")
        return self.git(self.worktree, "rev-parse", "HEAD").strip()

    def evidence_lookup(self, root: Path, session_id: str) -> "Path | None":
        if Path(root).resolve() == self.worktree and session_id == self.SESSION:
            return self.evidence
        return None

    def admits(self, command: str, cwd: "Path | None" = None) -> bool:
        tokens = shlex.split(command)
        with patch.object(gate, "finished_session_evidence", self.evidence_lookup):
            return gate.publishes_finished_work(
                self.main, self.SESSION, tokens, cwd if cwd is not None else self.worktree
            )

    def admits_command(self, command: str, cwd: "Path | None" = None) -> bool:
        with patch.object(gate, "finished_session_evidence", self.evidence_lookup):
            return gate.publishes_finished_command(
                self.main, self.SESSION, command,
                cwd if cwd is not None else self.worktree,
            )

    def test_fast_forward_of_the_finished_commit_is_admitted(self) -> None:
        sha = self.slice_commit()
        command = f"git -C {shlex.quote(str(self.main))} merge --ff-only {sha}"

        self.assertTrue(self.admits(command))
        self.assertTrue(self.admits_command(command))

    def test_the_branch_name_names_the_same_commit(self) -> None:
        self.slice_commit()
        command = f"git -C {shlex.quote(str(self.main))} merge --ff-only slice"

        self.assertTrue(self.admits(command))
        self.assertTrue(self.admits_command(command))

    def test_quiet_and_no_edit_stay_the_same_reference_move(self) -> None:
        sha = self.slice_commit()
        target = shlex.quote(str(self.main))

        for command in (
            f"git -C {target} merge --ff-only -q {sha}",
            f"git -C {target} merge --quiet --ff-only {sha}",
            f"git -C {target} merge --ff-only --no-edit {sha}",
        ):
            with self.subTest(command=command):
                self.assertTrue(self.admits(command))

    def test_the_admission_holds_when_the_shell_sits_in_the_main_checkout(self) -> None:
        sha = self.slice_commit()
        command = f"git -C {shlex.quote(str(self.main))} merge --ff-only {sha}"

        self.assertTrue(self.admits(command, cwd=self.main))

    def test_an_edit_after_finish_is_refused(self) -> None:
        sha = self.slice_commit()
        (self.worktree / "source").write_text("unreviewed")
        command = f"git -C {shlex.quote(str(self.main))} merge --ff-only {sha}"

        self.assertFalse(self.admits(command))
        self.assertFalse(self.admits_command(command))

    def test_an_untracked_file_after_finish_is_refused(self) -> None:
        """A clean worktree is what binds the commit to the attested bytes."""

        sha = self.slice_commit()
        (self.worktree / "scratch.py").write_text("print('x')\n")
        command = f"git -C {shlex.quote(str(self.main))} merge --ff-only {sha}"

        self.assertFalse(self.admits(command))

    def test_a_worktree_that_moved_past_the_commit_is_refused(self) -> None:
        sha = self.slice_commit()
        (self.worktree / "source").write_text("later work")
        self.git(self.worktree, "commit", "-qam", "after the finish")
        command = f"git -C {shlex.quote(str(self.main))} merge --ff-only {sha}"

        self.assertFalse(self.admits(command))

    def test_a_diverged_target_is_refused(self) -> None:
        """`--ff-only` would fail there, and the gate must not say otherwise."""

        sha = self.slice_commit()
        (self.main / "other").write_text("main moved on")
        self.git(self.main, "add", "-A")
        self.git(self.main, "commit", "-qm", "main work")
        command = f"git -C {shlex.quote(str(self.main))} merge --ff-only {sha}"

        self.assertFalse(self.admits(command))

    def test_raw_autostash_is_refused_even_for_exact_leftovers(self) -> None:
        sha = self.slice_commit()
        (self.main / "source").write_text("reviewed change")
        command = f"git -C {shlex.quote(str(self.main))} merge --ff-only --autostash {sha}"

        self.assertFalse(self.admits(command))
        self.assertFalse(self.admits_command(command))
        self.git(self.main, "config", "merge.autostash", "true")
        self.assertFalse(self.admits(command.replace(" --autostash", "")))
        self.assertTrue(self.admits(command.replace("--autostash", "--no-autostash")))

    def test_autostash_over_a_change_the_commit_lacks_is_refused(self) -> None:
        sha = self.slice_commit()
        target = shlex.quote(str(self.main))

        (self.main / "source").write_text("someone else's work")
        self.assertFalse(self.admits(f"git -C {target} merge --ff-only --autostash {sha}"))
        self.git(self.main, "checkout", "--", "source")
        (self.main / "AGENTS.md").write_text("another session's edit\n")
        self.assertFalse(self.admits(f"git -C {target} merge --ff-only --autostash {sha}"))
        self.git(self.main, "checkout", "--", "AGENTS.md")
        (self.main / "source").unlink()
        self.assertFalse(self.admits(f"git -C {target} merge --ff-only --autostash {sha}"))

    def test_autostash_needs_the_fast_forward_flag(self) -> None:
        sha = self.slice_commit()

        self.assertFalse(self.admits(f"git -C {shlex.quote(str(self.main))} merge --autostash {sha}"))

    def test_an_already_integrated_commit_is_still_admitted(self) -> None:
        """Target HEAD equal to the commit is a no-op, not a divergence."""

        sha = self.slice_commit()
        self.git(self.main, "merge", "--ff-only", sha)
        command = f"git -C {shlex.quote(str(self.main))} merge --ff-only {sha}"

        self.assertTrue(self.admits(command))

    def test_every_other_integration_shape_is_refused(self) -> None:
        sha = self.slice_commit()
        target = shlex.quote(str(self.main))

        for command in (
            f"git -C {target} merge {sha}",
            f"git -C {target} merge --no-ff {sha}",
            f"git -C {target} merge --ff-only --no-commit {sha}",
            f"git -C {target} merge --ff-only {sha} extra",
            f"git -C {target} merge --ff-only",
            f"git -C {target} rebase {sha}",
            f"git -C {target} pull --ff-only origin slice",
            f"git -C {target} merge --ff-only -m subject {sha}",
            f"git --git-dir={target}/.git merge --ff-only {sha}",
        ):
            with self.subTest(command=command):
                self.assertFalse(self.admits(command))
                self.assertFalse(self.admits_command(command))

    def test_a_chained_write_beside_the_merge_is_refused(self) -> None:
        sha = self.slice_commit()
        command = f"git -C {shlex.quote(str(self.main))} merge --ff-only {sha}"

        self.assertTrue(self.admits_command(f"{command} && git -C {shlex.quote(str(self.main))} log --oneline -1"))
        self.assertFalse(self.admits_command(f"{command} && touch extra"))

    def test_a_read_route_finish_creates_no_integration_authority(self) -> None:
        (self.worktree / "source").write_text("reviewed change")
        self.assertFalse(self.finish("read"))
        self.git(self.worktree, "add", "-A")
        self.git(self.worktree, "commit", "-qm", "slice work")
        sha = self.git(self.worktree, "rev-parse", "HEAD").strip()
        command = f"git -C {shlex.quote(str(self.main))} merge --ff-only {sha}"

        self.assertFalse(self.admits(command))

    def test_another_session_cannot_reuse_this_finish(self) -> None:
        sha = self.slice_commit()
        command = f"git -C {shlex.quote(str(self.main))} merge --ff-only {sha}"
        tokens = shlex.split(command)

        with patch.object(gate, "finished_session_evidence", self.evidence_lookup):
            self.assertFalse(
                gate.publishes_finished_work(
                    self.main, "some-other-session", tokens, self.worktree
                )
            )

    def test_no_finished_run_anywhere_is_refused(self) -> None:
        (self.worktree / "source").write_text("unattested change")
        self.git(self.worktree, "add", "-A")
        self.git(self.worktree, "commit", "-qm", "slice work")
        sha = self.git(self.worktree, "rev-parse", "HEAD").strip()
        command = f"git -C {shlex.quote(str(self.main))} merge --ff-only {sha}"

        self.assertFalse(self.admits(command))
        # The replacement finishes its own review of the inherited clean HEAD.
        self.assertTrue(self.finish("git_write"))
        self.assertTrue(self.admits(command))
        self.git(self.main, "merge", "--ff-only", sha)
        self.assertEqual(sha, self.git(self.main, "rev-parse", "HEAD").strip())


class FinishedWorktreeIntegrationGateTests(unittest.TestCase):
    """The same act through the real PreToolUse entry, from both directories."""

    SESSION = "goal-loop-session"

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.main = (Path(self.temp.name).resolve() / "repo")
        self.main.mkdir()
        self.git(self.main, "init", "-q", "-b", "main")
        self.git(self.main, "config", "user.email", "test@example.invalid")
        self.git(self.main, "config", "user.name", "Test")
        (self.main / ".gitignore").write_text(".moru/\n")
        (self.main / "AGENTS.md").write_text("uses moru-hook\n")
        (self.main / "source").write_text("original")
        self.git(self.main, "add", ".")
        self.git(self.main, "commit", "-qm", "base")
        self.worktree = self.main / ".moru" / "worktrees" / "slice"
        self.git(self.main, "worktree", "add", "-q", "-b", "slice", str(self.worktree))
        self.worktree = self.worktree.resolve()

    def git(self, root: Path, *arguments: str) -> str:
        return subprocess.run(
            ["git", "-C", str(root), *arguments],
            check=True, capture_output=True, text=True,
        ).stdout

    def finish_the_slice(self, *, runtime="claude") -> str:
        """Run the lifecycle the way the loop does: work, finish, commit."""

        (self.worktree / "source").write_text("reviewed change")
        self.attest_slice(runtime=runtime)
        self.git(self.worktree, "add", "-A")
        self.git(self.worktree, "commit", "-qm", "slice work")
        return self.git(self.worktree, "rev-parse", "HEAD").strip()

    def attest_slice(self, *, runtime="claude", effect="git_write", finish=True):
        _write_preflight(self.worktree, self.SESSION, runtime=runtime)
        evidence = resolve_runtime_evidence(
            self.worktree, {"runtime": runtime, "session_id": self.SESSION}
        )
        assert evidence is not None
        payload = json.loads(evidence.read_text())
        payload["route"]["lifecycle_version"] = 2
        if getattr(self, "primary_rules", False):
            self.evidence = evidence
            payload["rules"] = str(self.main)
        payload["route"]["request_classification"] = {"intent_envelope": {
            "authority": "envelope", "schema_valid": True, "failures": [],
            "effective_effect": effect,
        }}
        evidence.write_text(json.dumps(payload))
        if not finish:
            return
        # The fixture replaces the route after preflight. Bind the checkpoint to
        # the final bytes so checkout retention can verify delivery settlement.
        from agent_continuation_checkpoint import write_continuation_checkpoint
        write_continuation_checkpoint(project=self.worktree, rules=self.worktree,
                                      run_id=evidence.parent.name, kind="lifecycle", phase="done", binding_path=evidence,
                                      work={"objective": "task workflow", "remaining_work": []})
        transition_run(self.worktree, evidence, "completed")
        self.assertEqual(effect == "git_write", PublicationAdmission.record_finish(self.worktree, evidence))

    def decide(self, cwd: Path, command: str) -> tuple[int, str]:
        payload = {
            "tool_name": "Bash",
            "cwd": str(cwd),
            "session_id": self.SESSION,
            "tool_input": {"command": command},
        }
        buffer = io.StringIO()
        with patch.dict(os.environ, _gate_environment(), clear=True):
            with redirect_stdout(buffer):
                code = gate.decide(payload)
        return code, buffer.getvalue()

    def reason(self, out: str) -> str:
        return json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]

    def test_an_unattested_fast_forward_still_needs_workflow_entry(self) -> None:
        """The premise: this refusal is what forced the second lifecycle."""

        (self.worktree / "source").write_text("unattested change")
        self.git(self.worktree, "add", "-A")
        self.git(self.worktree, "commit", "-qm", "slice work")
        sha = self.git(self.worktree, "rev-parse", "HEAD").strip()
        command = f"git -C {shlex.quote(str(self.main))} merge --ff-only {sha}"

        for cwd in (self.worktree, self.main):
            with self.subTest(cwd=str(cwd)):
                code, out = self.decide(cwd, command)
                self.assertEqual(0, code)
                self.assertIn("run the workflow start hook", self.reason(out))

    def test_the_finish_admits_the_fast_forward_from_either_directory(self) -> None:
        sha = self.finish_the_slice()
        command = f"git -C {shlex.quote(str(self.main))} merge --ff-only {sha}"

        for cwd in (self.worktree, self.main):
            with self.subTest(cwd=str(cwd)):
                code, out = self.decide(cwd, command)
                self.assertEqual(0, code)
                decision = json.loads(out)["hookSpecificOutput"]["permissionDecision"]
                self.assertEqual("allow", decision)
                self.assertIn("a successful finish", self.reason(out))

    def test_local_retirement_requires_exact_integrated_session_pair(self):
        self.git(self.worktree, "branch", "-m", "tester/fix/slice")
        sha = self.finish_the_slice()
        script = ROOT / "scripts/agent_retire_delivery.py"
        command = shlex.join(["python3", str(script), "tester/fix/slice", sha, "--local-only"])
        def verdict(cmd):
            return json.loads(self.decide(self.main, cmd)[1])["hookSpecificOutput"].get("permissionDecision")
        self.assertNotEqual("allow", verdict(command))
        self.git(self.main, "merge", "--ff-only", sha)
        self.assertEqual("allow", verdict(command))
        with patch.object(gate, "finished_evidence_is_fresh", return_value=False):
            self.assertNotEqual("allow", verdict(command))
        for invalid in (command.replace(sha, "0" * 40), command.replace("fix/slice", "fix/other"),
                        command.replace("--local-only", "--delete-remote"), command + " && touch side",
                        command.replace(str(script), "/tmp/agent_retire_delivery.py")):
            self.assertNotEqual("allow", verdict(invalid))
        with patch.object(self, "SESSION", "foreign"):
            self.assertNotEqual("allow", verdict(command))
        (self.worktree / "source").write_text("later")
        self.assertNotEqual("allow", verdict(command))

    def test_recovery_uses_the_source_finish_and_runs_from_the_registered_worktree(self) -> None:
        sha = self.finish_the_slice()
        (self.main / "source").write_text("reviewed change")
        script = ROOT / "scripts/agent_integrate_ff.py"
        command = shlex.join(["python3", str(script), str(self.main), sha])
        for invalid in (command.replace(sha, "HEAD"), command + " && touch extra"):
            _, out = self.decide(self.worktree, invalid)
            self.assertNotEqual("allow", json.loads(out)["hookSpecificOutput"].get("permissionDecision"), out)
        _, out = self.decide(self.worktree, command)
        self.assertEqual("allow", json.loads(out)["hookSpecificOutput"]["permissionDecision"], out)
        subprocess.run(shlex.split(command), cwd=self.worktree, check=True, capture_output=True)
        self.assertEqual(sha, self.git(self.main, "rev-parse", "HEAD").strip())
        self.assertEqual("", self.git(self.main, "status", "--porcelain"))

    def recovery_command(self, sha):
        return shlex.join(["python3", str(ROOT / "scripts/agent_integrate_ff.py"), str(self.main), sha])

    def test_staged_stash_recovers_through_the_ordinary_command(self):
        _, first, tip = reported_stash_fixture(self.git, self.main, self.worktree)
        self.attest_slice()
        command = self.recovery_command(tip)
        _, out = self.decide(self.worktree, command)
        self.assertEqual("allow", json.loads(out)["hookSpecificOutput"]["permissionDecision"], out)
        result = subprocess.run(shlex.split(command), cwd=self.worktree, check=True, capture_output=True, text=True)
        recovery = result.stdout.strip()
        self.assertIn("/staged/", recovery)
        self.assertIn(f"original index tree: {first}", result.stderr)
        self.assertEqual(first, self.git(self.main, "rev-parse", recovery).strip())
        self.assertEqual(tip, self.git(self.main, "rev-parse", "HEAD").strip())
        self.assertEqual("", self.git(self.main, "status", "--porcelain"))

    def test_recovery_command_requires_finish_even_with_git_write(self):
        _, _, tip = reported_stash_fixture(self.git, self.main, self.worktree)
        command = self.recovery_command(tip)
        for phase in ("no run", "open run"):
            with self.subTest(phase=phase):
                if phase == "open run":
                    self.attest_slice(finish=False)
                _, out = self.decide(self.worktree, command)
                self.assertEqual("deny", json.loads(out)["hookSpecificOutput"].get("permissionDecision"), out)

    def test_recovery_command_requires_git_write_even_after_finish(self):
        _, _, tip = reported_stash_fixture(self.git, self.main, self.worktree)
        self.attest_slice(effect="local_write")
        _, out = self.decide(self.worktree, self.recovery_command(tip))
        self.assertEqual("deny", json.loads(out)["hookSpecificOutput"].get("permissionDecision"), out)

    def test_recovery_command_rolls_back_both_original_index_states(self):
        from agent_integrate_ff import main

        base, first, tip = reported_stash_fixture(self.git, self.main, self.worktree)
        self.attest_slice()
        command = self.recovery_command(tip)
        for staged in (True, False):
            with self.subTest(staged=staged):
                if not staged:
                    self.git(self.main, "reset", "-q", "HEAD")
                _, out = self.decide(self.worktree, command)
                self.assertEqual("allow", json.loads(out)["hookSpecificOutput"]["permissionDecision"], out)
                status = self.git(self.main, "status", "--porcelain")
                index = (self.main / ".git/index").read_bytes()
                diagnostics = io.StringIO()
                with (
                    patch.object(Path, "cwd", return_value=self.worktree),
                    patch.object(sys, "argv", shlex.split(command)[1:]),
                    fail_ref_commit(self.main / "tracked-00.txt", "successor 2\n"),
                    redirect_stderr(diagnostics),
                    self.assertRaisesRegex(ValueError, "original checkout verified"),
                ):
                    main()
                self.assertEqual(index, (self.main / ".git/index").read_bytes())
                self.assertEqual(status, self.git(self.main, "status", "--porcelain"))
                self.assertEqual(base, self.git(self.main, "rev-parse", "HEAD").strip())
                self.assertIn(f"original index tree: {first if staged else base}", diagnostics.getvalue())

    def test_head_from_the_worktree_is_refused_with_the_exact_command(self) -> None:
        """`HEAD` there names main's own HEAD; the refusal names the commit to use."""

        sha = self.finish_the_slice()
        command = f"git -C {shlex.quote(str(self.main))} merge --ff-only HEAD"

        code, out = self.decide(self.worktree, command)

        self.assertEqual(0, code)
        reason = self.reason(out)
        self.assertIn("HEAD is", reason)
        self.assertIn(f"merge --ff-only {sha}", reason)
        code, out = self.decide(self.worktree, f"git -C {shlex.quote(str(self.main))} merge --ff-only {sha}")
        self.assertEqual("allow", json.loads(out)["hookSpecificOutput"]["permissionDecision"])

    def test_copying_out_of_every_project_is_not_a_project_write(self) -> None:
        """A user's recording copied to the session scratchpad touches no project."""

        outside = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(outside)], check=False))
        (outside / "recording.mov").write_bytes(b"movie")
        scratch = outside / "scratchpad"
        scratch.mkdir()
        cases = {
            f"cp {shlex.quote(str(outside / 'recording.mov'))} {shlex.quote(str(scratch / 'rec.mov'))}": True,
            f"cp -p {shlex.quote(str(self.main / 'source'))} {shlex.quote(str(scratch))}": True,
            f"cp {shlex.quote(str(outside / 'recording.mov'))} {shlex.quote(str(self.main / 'rec.mov'))}": False,
            f"cp -l {shlex.quote(str(self.main / 'source'))} {shlex.quote(str(scratch / 'link'))}": False,
            f"cp -t {shlex.quote(str(self.main))} {shlex.quote(str(outside / 'recording.mov'))}": False,
            f"mkdir -p {shlex.quote(str(scratch / 'frames'))}": True,
            f"mkdir {shlex.quote(str(self.main / 'frames'))}": False,
            f'mdfind -name "Screen Recording"; defaults read com.apple.screencapture location': True,
        }
        for command, admitted in cases.items():
            with self.subTest(command=command):
                code, out = self.decide(self.main, command)
                self.assertEqual(0, code)
                refused = bool(out) and "run the workflow start hook" in self.reason(out)
                self.assertEqual(not admitted, refused, out)

    def test_a_path_held_in_a_variable_is_read_like_the_literal(self) -> None:
        """`S=<scratchpad>; cp <recording> "$S/rec.mov"` is the literal copy."""

        outside = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(outside)], check=False))
        (outside / "recording.mov").write_bytes(b"movie")
        scratch = outside / "scratchpad"
        scratch.mkdir()
        # A space and the narrow no-break space macOS puts before "PM".
        spaced = scratch / "Screen Recording 9.43 PM"
        spaced.mkdir()
        (self.main / "a b").mkdir()
        movie = shlex.quote(str(outside / "recording.mov"))
        cases = {
            f'S={scratch}; cp {movie} "$S/rec.mov"': True,
            f'S={scratch} && mkdir -p $S/frames && cp {movie} "${{S}}"/rec.mov': True,
            f'S={self.main}; cp {movie} "$S/rec.mov"': False,
            f'S={scratch}; M={self.main}; cp {movie} $M/rec.mov': False,
            f"S={scratch}; cp {movie} '$S/rec.mov'": False,
            f"S={scratch}; cp {movie} \\$S/rec.mov": False,
            f"S={scratch} | cp {movie} $S/rec.mov": False,
            f"S={scratch}; cp {movie} $SX/rec.mov": False,
            f"S={scratch}; rm $S/rec.mov": False,
            f'S="{scratch}/a b"; cp {movie} $S': False,
            f'S="{spaced}"; cp {movie} "$S/rec.mov"': True,
            f'S="{spaced}" && mkdir -p "${{S}}/frames"': True,
            f'S="{spaced}"; cp {movie} $S/rec.mov': False,
            f'S="{spaced}"; cp {movie} "$S"/rec.mov $S': False,
            f'S="{self.main}/a b"; cp {movie} "$S/rec.mov"': False,
        }
        for command, admitted in cases.items():
            with self.subTest(command=command):
                code, out = self.decide(self.main, command)
                self.assertEqual(0, code)
                refused = bool(out) and "run the workflow start hook" in self.reason(out)
                self.assertEqual(not admitted, refused, out)

    def _assert_stop_checks_delivery(self, runtime):
        from native_pretool_support import environment
        branch = "tester/refactor/stop-check"
        self.git(self.worktree, "branch", "-m", branch)
        sha = self.finish_the_slice(runtime=runtime)
        self.git(self.main, "merge", "--ff-only", sha)
        env = environment(self.main.parent)
        env[STATE_HOME_ENV] = os.environ[STATE_HOME_ENV]
        env["MORU_LAUNCHER_BACKEND"] = "python"

        def stop(**flags):
            data = dict(cwd=str(self.main), session_id=self.SESSION, **flags)
            return subprocess.run([sys.executable, "-B", str(ROOT / "scripts" / f"{runtime}_stop_gate.py")],
                                  input=json.dumps(data), env=env, cwd=self.main, capture_output=True,
                                  text=True, check=True, timeout=20).stdout
        self.assertFalse(stop(approval_pending=True))
        self.assertFalse(stop(user_interrupted=True))
        notice = json.loads(stop())
        self.assertEqual("block", notice["decision"])
        self.assertIn(branch, notice["reason"])
        self.assertIn(sha, notice["reason"])
        self.assertFalse(stop())
        self.assertTrue(self.worktree.is_dir())

    def test_codex_stop_checks_linked_delivery_once(self):
        self._assert_stop_checks_delivery("codex")

    def test_claude_stop_checks_linked_delivery_once(self):
        self._assert_stop_checks_delivery("claude")

    def test_ordinary_local_integration_notifies_only_the_finishing_session_once(self):
        from agent_pending_publication import pending_session_reason
        branch = "tester/refactor/slice"
        self.git(self.worktree, "branch", "-m", branch)
        sha = self.finish_the_slice()
        identity = {"runtime": "claude", "session_id": self.SESSION}
        self.assertFalse(pending_session_reason(self.main, identity))
        self.git(self.main, "merge", "--ff-only", sha)
        self.assertFalse(pending_session_reason(self.main, dict(identity, session_id="other")))
        self.git(self.main, "worktree", "lock", str(self.worktree))
        self.assertFalse(pending_session_reason(self.main, identity))
        self.git(self.main, "worktree", "unlock", str(self.worktree))
        extra = self.worktree / "unfinished"
        extra.touch()
        self.assertFalse(pending_session_reason(self.main, identity))
        extra.unlink()
        notice = pending_session_reason(self.main, identity)
        self.assertIn(branch, notice)
        self.assertIn(sha, notice)
        self.assertIn("--local-only", notice)
        self.assertFalse(pending_session_reason(self.main, identity))
        self.assertTrue(self.worktree.exists())

    def test_self_integration_still_reports_cleanup_without_reopening_admission(self):
        from agent_pending_publication import pending_session_reason
        branch = "tester/fix/self-integration"
        self.git(self.worktree, "branch", "-m", branch)
        identity = {"runtime": "claude", "session_id": self.SESSION}
        self.primary_rules = True
        sha = self.finish_the_slice()
        self.git(self.main, "merge", "--ff-only", sha)
        evidence = self.evidence
        self.assertEqual("rules_changed", PublicationAdmission.refusal(self.worktree, evidence, "git_write"))
        self.assertEqual(PublicationAdmission._capture(self.main), PublicationAdmission._capture(self.worktree))
        (self.main / "source").write_text("unreviewed")
        self.assertFalse(pending_session_reason(self.main, identity))
        (self.main / "source").write_text("reviewed change")
        notice = pending_session_reason(self.main, identity)
        self.assertIn(f"{branch} {sha} --local-only", notice)
        self.assertFalse(PublicationAdmission.allows(self.worktree, evidence, "git_write"))
        self.assertFalse(pending_session_reason(self.main, identity))

    def test_finish_names_the_main_checkout_and_the_commit(self) -> None:
        line = agent_hook._fast_forward_line(self.worktree)
        self.assertLess(line.index("--integrate-local"), line.index("merge --ff-only"))
        self.assertIn("--local-only", line)
        self.assertIn(f"git -C {self.main} merge --ff-only <the commit sha>", line)
        sha = self.finish_the_slice()
        line = agent_hook._fast_forward_line(self.worktree)
        self.assertIn(f"git -C {self.main} merge --ff-only {sha}", line)
        self.assertIn("never `HEAD`", line)
        self.assertEqual("", agent_hook._fast_forward_line(self.main))

    def test_the_finish_does_not_admit_a_plain_merge(self) -> None:
        sha = self.finish_the_slice()
        command = f"git -C {shlex.quote(str(self.main))} merge --no-ff {sha}"

        code, out = self.decide(self.worktree, command)

        self.assertEqual(0, code)
        self.assertIn("run the workflow start hook", self.reason(out))


if __name__ == "__main__":
    unittest.main()
