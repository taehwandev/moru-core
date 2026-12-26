"""What the worktree gate does with the workflow start hook itself.

Three shapes of `start` were refused in one afternoon, and each refusal sent
the reader somewhere the fix was not. A start whose `--request` merely quoted
a command was called unreadable syntax; a start bound to the protected
checkout was refused with no cause at all and advice to move the shell, which
changes nothing about where a run is bound; and a start chained behind another
command was told to go to a worktree rather than to unchain itself. The
`--rules` root a start must name to find its guidance was read as somewhere it
would write, so naming the shared library put that checkout in the verdict.
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import claude_bash_readonly as bash_readonly
import claude_pretool_gate as pretool
import claude_worktree_gate as gate
from claude_bash_syntax import bash_invocation
from support.global_state import STATE_HOME_ENV


class WorkflowStartDenialTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        environment = patch.dict(os.environ, {
            "HOME": str(self.base / "home"),
            "MORU_PRETOOL_RUNTIME": "codex", STATE_HOME_ENV: str(self.base / "state")
        }, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.launcher = str(gate.stable_launcher_path())
        self.main = self._project("main", linked_worktree=False)
        self.worktree = self._project("task", linked_worktree=True)
        self.other = self._project("other", linked_worktree=True)

    def _project(self, name: str, *, linked_worktree: bool) -> Path:
        root = self.base / name
        root.mkdir(parents=True)
        if linked_worktree:
            (root / ".git").write_text("gitdir: /unused/test-metadata\n")
        else:
            (root / ".git").mkdir()
        (root / "AGENTS.md").write_text("Uses moru-hook.\n")
        policy = root / ".agents" / "shared"
        policy.mkdir(parents=True)
        (policy / "worktree-policy.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "require_linked_worktree": True,
                    "protected_branches": ["main"],
                }
            )
        )
        return root

    def _verdict(self, command: str, cwd: Path | None = None) -> str:
        """The refusal text for this command, or an empty string when allowed."""

        output = io.StringIO()
        with redirect_stdout(output):
            pretool.decide(
                {
                    "tool_name": "Bash",
                    "cwd": str(cwd or self.main),
                    "session_id": "start-denial",
                    "tool_input": {"command": command},
                }
            )
        printed = output.getvalue().strip()
        if not printed:
            return ""
        return json.loads(printed)["hookSpecificOutput"]["permissionDecisionReason"]

    def _start(self, project: Path, request: str = "REQUEST") -> str:
        return (
            f"{self.launcher} start --project {project} --rules {self.main} "
            f"--command docs --request '{request}' --intent documentation "
            "--target-summary 'TARGET'"
        )

    def test_a_backquote_inside_a_quoted_argument_is_not_unsafe_syntax(self) -> None:
        """Observed as `Cause: use one literal command; chains, pipes, and
        multiline input are not accepted` on a start that was one command."""

        command = self._start(self.worktree, "run `git status` first")

        _, tokens, simple = bash_invocation({"tool_input": {"command": command}}, self.base)

        self.assertTrue(simple)
        self.assertEqual("workflow_start", bash_readonly.bash_command_kind(tokens, simple))
        self.assertEqual("", self._verdict(command))

    def test_a_substitution_outside_single_quotes_is_still_unreadable(self) -> None:
        for request in ('run "$(git status)" first', "run $(git status) first"):
            with self.subTest(request=request):
                command = (
                    f'{self.launcher} start --project {self.worktree} '
                    f'--rules {self.main} --request "{request}"'
                )
                _, tokens, simple = bash_invocation(
                    {"tool_input": {"command": command}}, self.base
                )
                self.assertEqual([], tokens)
                self.assertFalse(simple)

    def test_an_apostrophe_in_a_double_quoted_argument_hides_nothing(self) -> None:
        """A literal `'` must not open a masked region and swallow the
        substitution that follows it."""

        command = f'{self.launcher} start --request "it\'s $(touch result)"'

        _, tokens, simple = bash_invocation({"tool_input": {"command": command}}, self.base)

        self.assertEqual([], tokens)
        self.assertFalse(simple)

    def test_a_start_bound_to_the_protected_checkout_says_which_flag_binds_it(self) -> None:
        """Observed with no `Cause:` clause at all, and a remedy that told the
        reader to move the shell."""

        reason = self._verdict(self._start(self.main))

        self.assertIn("would bind its run to the protected checkout", reason)
        self.assertIn("`--project <worktree>`", reason)
        self.assertNotIn('git -C "<worktree>"', reason)

    def test_a_start_bound_to_a_linked_worktree_is_allowed(self) -> None:
        self.assertEqual("", self._verdict(self._start(self.worktree)))

    def test_asking_start_for_help_is_allowed_in_the_protected_checkout(self) -> None:
        """argparse exits before start binds anything; the help call was refused."""

        for flag in ("--help", "-h"):
            with self.subTest(flag=flag):
                self.assertEqual("", self._verdict(f"{self.launcher} start {flag}"))
                self.assertEqual(
                    "", self._verdict(f"{self.launcher} start --project {self.main} {flag}")
                )

    def test_help_on_one_start_does_not_admit_a_second_chained_start(self) -> None:
        command = f"{self.launcher} start --help && {self._start(self.main)}"
        self.assertNotEqual("", self._verdict(command))

    def _main_start(self, route: str, *extra: str) -> str:
        return (
            f"{self.launcher} start --project {self.main} --rules {self.main} "
            f"--command {route} --request 'REQUEST' --intent review_only "
            f"--target-summary 'TARGET' {' '.join(extra)}"
        ).strip()

    def test_a_read_only_review_lifecycle_runs_in_the_protected_checkout(self) -> None:
        """A read-only review writes only its own run evidence, so sending it
        to a throwaway worktree was procedure without a boundary."""

        for command in (
            self._main_start("review"),
            self._main_start("analysis"),
            self._main_start("review", "--read-only"),
            self._main_start("docs", "--read-only"),
            self._main_start("review", "--requested-effect", "read"),
            f"{self.launcher} review --project {self.main} --rules {self.main} "
            "--review-outcome findings",
            f"{self.launcher} finish --project {self.main} --rules {self.main}",
        ):
            with self.subTest(command=command):
                self.assertEqual("", self._verdict(command))

    def test_a_writable_start_in_the_protected_checkout_stays_refused(self) -> None:
        for command in (
            self._main_start("bugfix"),
            self._main_start("review", "--approved-effect", "git_write"),
            self._main_start("review", "--requested-effect", "local_write"),
            self._main_start("review", "--command", "bugfix"),
        ):
            with self.subTest(command=command):
                self.assertIn(
                    "would bind its run to the protected checkout", self._verdict(command)
                )

    def test_verification_start_can_bind_to_the_checkout_being_verified(self) -> None:
        policy = self.main / gate.WORKTREE_POLICY_PATH
        declared_policy = policy.read_text()
        for runtime in ("codex", "claude"):
            for declared in (True, False):
                with self.subTest(runtime=runtime, declared=declared):
                    os.environ["MORU_PRETOOL_RUNTIME"] = runtime
                    if declared:
                        policy.write_text(declared_policy)
                    elif policy.exists():
                        policy.unlink()
                    command = self._start(self.main).replace("--command docs", "--command test")
                    self.assertEqual("", self._verdict(command))

    def test_a_chained_start_is_told_to_unchain_it(self) -> None:
        """Observed as the worktree remedy, which is advice about a different
        problem than the semicolon that caused the refusal."""

        reason = self._verdict(f"touch {self.main}/note ; {self._start(self.other)}")

        self.assertIn("use one literal command", reason)
        self.assertIn("alone, as the only command on the line", reason)
        self.assertNotIn("use the task worktree", reason)

    def test_heredoc_denial_explains_input_recovery_without_new_authority(self) -> None:
        checkpoint = f"{self.launcher} checkpoint --project {self.worktree} --work-stdin"
        self.assertEqual("", self._verdict(f"{checkpoint} <<'EOF'\n{{}}\nEOF"))
        # A literal checkpoint is data. An expansion in an unquoted body runs code.
        reason = self._verdict(f"{checkpoint} <<EOF\n$(touch {self.main}/note)\nEOF")
        self.assertIn('heredoc input is unsupported', reason)
        self.assertIn('< input-file', reason)
        self.assertIn('clears the syntax only', reason)
        self.assertIn('Keep the existing run', reason)
        self.assertNotIn('write blocked in main checkout', reason)

    def test_a_chained_command_without_a_start_keeps_the_worktree_remedy(self) -> None:
        reason = self._verdict(f"touch {self.main}/one ; touch {self.main}/two")

        self.assertIn("use one literal command", reason)
        self.assertNotIn("alone, as the only command on the line", reason)

    def test_operator_request_is_written_only_to_the_temporary_state_home(self) -> None:
        # Codex now denies worktree isolation outright; a ticketless product
        # branch is still an operator decision, so it is the request to record.
        policy_path = self.worktree / ".agents/shared/worktree-policy.json"
        policy = json.loads(policy_path.read_text())
        policy.update({
            "require_workflow_entry": True,
            "require_ticketed_product_branch": True,
            "ticket_key_pattern": "TICKET-[0-9]+",
            "product_path_prefixes": ["app"],
            "product_file_names": ["build.gradle"],
            "product_suffixes": [".kt"],
        })
        policy_path.write_text(json.dumps(policy))
        output = io.StringIO()
        with patch.object(gate, "current_branch", return_value="task/no-ticket"), \
                redirect_stdout(output):
            pretool.decide({
                "tool_name": "Write",
                "cwd": str(self.worktree),
                "session_id": "start-denial",
                "tool_input": {"file_path": str(self.worktree / "app/Screen.kt"),
                               "content": "x"},
            })
        decision = json.loads(output.getvalue())["hookSpecificOutput"]
        self.assertEqual("deny", decision["permissionDecision"])
        self.assertIn("ticketless branch", decision["permissionDecisionReason"])
        records = list((self.base / "state/codex-operator-review").glob("*.json"))
        self.assertEqual(1, len(records))
        self.assertEqual("start-denial", json.loads(records[0].read_text())["session_id"])

    def test_the_rules_root_is_a_place_a_hook_reads(self) -> None:
        """The Notmid refusal named the Moru checkout, which `--rules` is the
        only reason the command mentioned."""

        _, tokens, _ = bash_invocation(
            {"tool_input": {"command": self._start(self.other)}}, self.base
        )

        roots = pretool.bash_target_project_roots(tokens, self.base)

        self.assertIn(self.other, roots)
        self.assertNotIn(self.main, roots)

    def test_read_segment_does_not_make_shared_guidance_a_write_target(self) -> None:
        command = f"cat {self.main}/AGENTS.md ; touch {self.other}/note"
        _, tokens, _ = bash_invocation({"tool_input": {"command": command}}, self.other)
        roots = pretool.bash_target_project_roots(tokens, self.other)
        self.assertNotIn(self.main, roots)
        self.assertIn(self.other, roots)

    def test_read_operand_exemption_does_not_hide_later_write_or_redirection(self) -> None:
        for command in (
            f"cat {self.main}/AGENTS.md ; touch {self.main}/note",
            f"cat {self.other}/AGENTS.md > {self.main}/note",
        ):
            with self.subTest(command=command):
                _, tokens, _ = bash_invocation({"tool_input": {"command": command}}, self.other)
                self.assertIn(self.main, pretool.bash_target_project_roots(tokens, self.other))

    def test_the_project_root_remains_a_place_a_hook_writes(self) -> None:
        _, tokens, _ = bash_invocation(
            {"tool_input": {"command": self._start(self.main)}}, self.base
        )

        self.assertIn(self.main, pretool.bash_target_project_roots(tokens, self.base))

    def test_direct_hook_from_shared_checkout_can_start_an_ungoverned_demo(self) -> None:
        """An agent in a demo reads the shared hook; it does not edit its checkout."""
        scripts = self.main / "scripts"
        scripts.mkdir()
        hook = scripts / "agent-hook.py"
        demo = self.base / "demo"
        demo.mkdir()
        with patch.object(bash_readonly, "__file__", str(scripts / "claude_bash_readonly.py")):
            for runner in (str(hook), f"python3 {hook}"):
                with self.subTest(runner=runner):
                    command = (
                        f"{runner} start --project {demo} --rules {self.main} "
                        "--command small-change --request 'Add a badge'"
                    )
                    self.assertEqual("", self._verdict(command, demo))

    def test_direct_hook_still_protects_real_write_targets(self) -> None:
        scripts = self.main / "scripts"
        scripts.mkdir()
        hook = scripts / "agent-hook.py"
        with patch.object(bash_readonly, "__file__", str(scripts / "claude_bash_readonly.py")):
            for runner in (str(hook), f"python3 {hook}"):
                for suffix in ("", f" --output {self.main}/result", f" > {self.main}/result"):
                    with self.subTest(runner=runner, suffix=suffix):
                        target = self.main if not suffix else self.other
                        command = f"{runner} start --project {target} --rules {self.main}{suffix}"
                        self.assertNotEqual("", self._verdict(command, self.other))

    def test_untrusted_hook_path_keeps_its_checkout_governed(self) -> None:
        impostor = self.main / "agent-hook.py"
        for runner in (str(impostor), f"python3 {impostor}"):
            with self.subTest(runner=runner):
                command = f"{runner} start --project {self.other} --rules {self.main}"
                self.assertNotEqual("", self._verdict(command, self.other))

    def test_only_a_recognised_launcher_and_hook_earns_the_rules_exemption(self) -> None:
        for command in (
            f"/usr/bin/other-tool start --project {self.other} --rules {self.main}",
            f"{self.launcher} publish --project {self.other} --rules {self.main}",
        ):
            with self.subTest(command=command):
                _, tokens, _ = bash_invocation(
                    {"tool_input": {"command": command}}, self.base
                )
                self.assertIn(
                    self.main, pretool.bash_target_project_roots(tokens, self.base)
                )


if __name__ == "__main__":
    unittest.main()
