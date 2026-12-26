"""Project-specific isolation scenarios at policy and PreToolUse boundaries."""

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
import claude_pretool_gate as pretool
import claude_worktree_gate as gate
from support.global_state import STATE_HOME_ENV


class ProjectWorktreePolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        environment = patch.dict(os.environ, {
            "HOME": str(self.base / "home"), STATE_HOME_ENV: str(self.base / "state"),
        }, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def project(self, name: str) -> Path:
        root = self.base / name
        (root / ".git").mkdir(parents=True)
        (root / "AGENTS.md").write_text(
            "Uses moru-hook.\n<!-- BEGIN MANAGED MORU CORE ROUTING -->\n"
            "<!-- END MANAGED MORU CORE ROUTING -->\n"
        )
        return root

    def test_codex_refusal_explains_lost_workdir_without_restarting_a_bound_task(self):
        os.environ["MORU_PRETOOL_RUNTIME"] = "codex"
        reason = gate.worktree_deny_reason(self.base, "main")
        self.assertIn("workdir", reason)
        self.assertIn('git -C "<worktree>"', reason)
        self.assertIn('cd "<worktree>" && <command>', reason)
        self.assertNotIn("restart the workflow", reason)
        self.assertIn("sandbox", reason)

    def test_unparsed_commands_are_not_reported_as_proven_writes(self):
        for cause in (gate.UNREADABLE_SYNTAX, gate.COMPUTED_TEXT, gate.UNREAD_STEP):
            with self.subTest(cause=cause):
                reason = gate.worktree_deny_reason(self.base, "main", cause, "python3")
                self.assertIn("effect unresolved", reason)
                self.assertNotIn("write blocked", reason)
                self.assertNotIn("restart the workflow", reason)
                self.assertIn("run that step alone and keep going", reason)
        for cause in (gate.NAMED_TARGET, gate.AUTHORING_GIT, gate.WORKFLOW_START_TARGET):
            with self.subTest(cause=cause):
                self.assertIn("write blocked", gate.worktree_deny_reason(self.base, "main", cause))

    def test_explicit_codex_worktree_command_targets_preserve_main_protection(self):
        os.environ["MORU_PRETOOL_RUNTIME"] = "codex"
        main = self.project("main")
        worktree = self.project("task with spaces")
        (worktree / ".git").rmdir()
        (worktree / ".git").write_text("gitdir: /unused/test-metadata\n")
        self.policy(main)
        self.policy(worktree)
        for command, allowed in (
            ("git add code.py", False),
            (f'git -C "{worktree}" add code.py', True),
            (f'cd "{worktree}" && python3 build.py', True),
            (f'git -C "{main}" add code.py', False),
            (f'cd "{worktree}" && python3 "{main}/mutate.py"', False),
        ):
            with self.subTest(command=command):
                output = io.StringIO()
                with redirect_stdout(output):
                    pretool.decide({
                        "tool_name": "Bash", "cwd": str(main),
                        "session_id": "codex-worktree",
                        # Codex 0.155.1 sends command only; exec workdir is lost.
                        "tool_input": {"command": command},
                    })
                if allowed:
                    self.assertEqual("", output.getvalue())
                else:
                    decision = json.loads(output.getvalue())["hookSpecificOutput"]
                    self.assertEqual("deny", decision["permissionDecision"])
                    self.assertIn("worktree gate", decision["permissionDecisionReason"])

    def policy(self, root: Path, *, linked=True, branches=None) -> dict:
        policy = {
            "schema_version": 1,
            "require_linked_worktree": linked,
            "protected_branches": ["main"] if branches is None else branches,
        }
        destination = root / gate.WORKTREE_POLICY_PATH
        destination.parent.mkdir(parents=True)
        destination.write_text(json.dumps(policy))
        return policy

    def test_launcher_alias_start_reads_shared_rules_without_allowing_main_writes(self):
        main = self.project("main")
        worktree = self.project("feature")
        (worktree / ".git").rmdir()
        (worktree / ".git").write_text("gitdir: /unused/test-metadata\n")
        self.policy(main)
        self.policy(worktree)
        launcher = gate.stable_launcher_path()
        for spelling in ("start", "agent-hook start"):
            base = f"{launcher} {spelling} --rules {main} --project"
            for command, allowed in (
                (f"{base} {worktree}", True),
                (f"cd {worktree} && {base} {worktree}", True),
                (f"{base} {main}", False),
                (f"{base} {worktree} --output {main}/evidence.json", False),
                (f"{base} {worktree} && touch {main}/code.py", False),
                (f"{base} {worktree} > {main}/output", False),
            ):
                with self.subTest(command=command):
                    output = io.StringIO()
                    with redirect_stdout(output):
                        pretool.decide({
                            "tool_name": "Bash", "cwd": str(main),
                            "session_id": "alias-start",
                            "tool_input": {"command": command},
                        })
                    if allowed:
                        self.assertEqual("", output.getvalue())
                    else:
                        decision = json.loads(output.getvalue())["hookSpecificOutput"]
                        # A start line the gate cannot read as one command defers.
                        unreadable = " && touch " in command or " > " in command
                        self.assertEqual(
                            "defer" if unreadable else "deny",
                            decision.get("permissionDecision", "defer"),
                        )

    def edit(self, source: Path, target: Path) -> str:
        output = io.StringIO()
        with redirect_stdout(output):
            pretool.decide({
                "tool_name": "Edit", "cwd": str(source), "session_id": "policy-test",
                "tool_input": {"file_path": str(target / "code.py")},
            })
        return output.getvalue()

    def plain(self, name: str) -> Path:
        # A Git repository with no Moru opt-in signal: only the environment
        # fallback could ever impose isolation on it.
        root = self.base / name
        (root / ".git").mkdir(parents=True)
        return root

    def test_governed_main_checkout_without_policy_file_is_isolated_by_default(self):
        root = self.project("governed")
        self.assertEqual(gate.default_worktree_policy(), gate.worktree_policy(root))
        self.assertIsNone(gate.declared_worktree_policy(root))
        self.assertIn("worktree gate", self.edit(root, root))

    def test_default_isolation_keeps_the_run_requirement_for_bash_writes(self):
        # Before the default, these met "run the workflow start hook". The
        # protected-checkout landing would defer them to native permission.
        root = self.project("governed")
        for command in ("grep -n x AGENTS.md > out.txt", "cp AGENTS.md copy.md"):
            with self.subTest(command=command):
                output = io.StringIO()
                with redirect_stdout(output):
                    pretool.decide({
                        "tool_name": "Bash", "cwd": str(root), "session_id": "policy-test",
                        "tool_input": {"command": command},
                    })
                decision = json.loads(output.getvalue())["hookSpecificOutput"]
                self.assertEqual("deny", decision.get("permissionDecision"))

    def test_runtime_state_or_moru_prose_alone_does_not_impose_isolation(self):
        # A writing vault a run once touched holds a `.moru` directory and a
        # Moru doc-enforcement note, but never adopted the code routing block.
        root = self.plain("vault")
        (root / ".moru").mkdir()
        (root / ".moru" / "context-snapshot.json").write_text("{}")
        (root / "AGENTS.md").write_text(
            "<!-- BEGIN MANAGED MORU CORE DOC ENFORCEMENT --> moru-hook <!-- END -->\n"
        )
        self.assertTrue(gate.marks_moru_project(root))
        self.assertIsNone(gate.worktree_policy(root))
        self.assertIsNone(gate.worktree_denial(root))
        self.assertNotIn("worktree gate", self.edit(root, root))

    def bash_decision(self, cwd: Path, command: str) -> dict:
        output = io.StringIO()
        with redirect_stdout(output):
            pretool.decide({
                "tool_name": "Bash", "cwd": str(cwd), "session_id": "policy-test",
                "tool_input": {"command": command},
            })
        text = output.getvalue()
        return json.loads(text)["hookSpecificOutput"] if text.strip() else {}

    def test_user_approved_override_reaches_the_permission_prompt(self):
        # The user allowed saving a draft in the main checkout; the agent had
        # no run there, and the gate still refused it as a missing run.
        root = self.project("governed")
        elsewhere = self.plain("elsewhere")
        dest = root / "draft.md"
        for cwd, command in (
            (root, f"MORU_ALLOW_MAIN_CHECKOUT_EDIT=1 cp AGENTS.md {dest}"),
            (elsewhere, f"MORU_ALLOW_MAIN_CHECKOUT_EDIT=1 cp {root / 'AGENTS.md'} {dest}"),
            (elsewhere, f"cd {root} && MORU_ALLOW_MAIN_CHECKOUT_EDIT=1 cp AGENTS.md {dest}"),
        ):
            with self.subTest(cwd=cwd.name, command=command):
                self.assertEqual("ask", self.bash_decision(cwd, command).get("permissionDecision"))
        for command in (
            f"cp AGENTS.md {dest}",
            "MORU_ALLOW_MAIN_CHECKOUT_EDIT=1 git push origin main",
            "MORU_ALLOW_MAIN_CHECKOUT_EDIT=1 cp $(ls) draft.md",
            "MORU_ALLOW_MAIN_CHECKOUT_EDIT=0 cp AGENTS.md draft.md",
        ):
            with self.subTest(command=command):
                self.assertNotEqual("ask", self.bash_decision(root, command).get("permissionDecision"))

    def test_main_checkout_refusal_names_the_approved_route(self):
        root = self.project("governed")
        reason = self.bash_decision(root, "cp AGENTS.md draft.md").get("permissionDecisionReason", "")
        self.assertIn("MORU_ALLOW_MAIN_CHECKOUT_EDIT=1", gate.worktree_denial(root) or "")
        self.assertIn("explicitly approved", gate.worktree_denial(root) or "")
        self.assertTrue(reason)

    def test_ungoverned_repository_without_policy_file_stays_unenforced(self):
        root = self.plain("ungoverned")
        self.assertIsNone(gate.worktree_policy(root))
        self.assertIsNone(gate.worktree_denial(root))
        self.assertEqual("", self.edit(root, root))

    def test_default_checkout_defers_local_runners_to_native_permissions(self):
        root = self.project("governed")
        for runtime in ("codex", "claude"):
            for command in ("npm install", "npm install --package-lock=false",
                            "npm run dev", "npm run build", "python3 tools/check.py"):
                with self.subTest(runtime=runtime, command=command):
                    os.environ["MORU_PRETOOL_RUNTIME"] = runtime
                    payload = {"tool_name": "Bash", "cwd": str(root),
                               "session_id": "local-runner", "tool_input": {"command": command}}
                    with redirect_stdout(io.StringIO()) as output:
                        code = pretool.decide(payload)
                    self.assertEqual(0, code)
                    if command == "npm run build":
                        decision = json.loads(output.getvalue())["hookSpecificOutput"]
                        self.assertEqual("deny", decision["permissionDecision"])
                        self.assertIn("agent_shell_run.py start", decision["permissionDecisionReason"])
                        self.assertIn(command, decision["permissionDecisionReason"])
                        with patch.dict(os.environ, MORU_SHELL_RUN_DIR=str(self.base / "runner")), \
                                redirect_stdout(io.StringIO()) as output:
                            self.assertEqual(0, pretool.decide(payload))
                    self.assertEqual("", output.getvalue())

    def test_default_runner_deferral_keeps_explicit_source_writes_blocked(self):
        root = self.project("governed")
        os.environ["MORU_PRETOOL_RUNTIME"] = "codex"
        for command in ("touch code.py", "cp AGENTS.md copy.md",
                        "npm install > code.py", "git add code.py", "sed -i s/a/b/ code.py",
                        "npm install && touch code.py"):
            with self.subTest(command=command):
                output = io.StringIO()
                with redirect_stdout(output):
                    pretool.decide({
                        "tool_name": "Bash", "cwd": str(root),
                        "session_id": "source-write",
                        "tool_input": {"command": command},
                    })
                decision = json.loads(output.getvalue())["hookSpecificOutput"]
                self.assertEqual("deny", decision["permissionDecision"])
        self.assertIn("worktree gate", self.edit(root, root))

    def test_default_local_runner_does_not_admit_a_second_project(self):
        root = self.project("governed")
        other = self.project("other")
        os.environ["MORU_PRETOOL_RUNTIME"] = "codex"
        output = io.StringIO()
        with redirect_stdout(output):
            pretool.decide({
                "tool_name": "Bash", "cwd": str(root), "session_id": "cross-project",
                "tool_input": {"command": f"npm --prefix {other} install"},
            })
        decision = json.loads(output.getvalue())["hookSpecificOutput"]
        self.assertEqual("deny", decision["permissionDecision"])

    def test_governed_tracked_false_policy_is_not_replaced_by_the_default(self):
        root = self.project("governed")
        declared = self.policy(root, linked=False)
        with patch.object(gate, "current_branch", return_value="feature/change"):
            self.assertEqual(declared, gate.worktree_policy(root))
            self.assertEqual("", self.edit(root, root))

    def test_governed_linked_worktree_without_policy_file_is_not_refused(self):
        root = self.project("governed")
        (root / ".git").rmdir()
        (root / ".git").write_text("gitdir: ../common/worktrees/task\n")
        with patch.object(gate, "current_branch", return_value="feature/change"):
            self.assertIsNone(gate.worktree_denial(root))
            self.assertNotIn("worktree gate", self.edit(root, root))
            # The default is not a declaration, so it earns no preflight waiver.
            self.assertFalse(pretool.worktree_policy_satisfied(root))

    def test_unbound_environment_does_not_impose_source_policy_on_external_project(self):
        target = self.plain("external")
        os.environ[gate.REQUIRE_LINKED_WORKTREE_ENV] = "1"
        self.assertIsNone(gate.worktree_policy(target))
        self.assertIsNone(gate.worktree_denial(target))

    def test_bound_environment_still_protects_origin_but_not_another_project(self):
        source, target = self.plain("source"), self.plain("external")
        os.environ.update({gate.REQUIRE_LINKED_WORKTREE_ENV: "1", "CLAUDE_PROJECT_DIR": str(source)})
        self.assertIsNotNone(gate.worktree_denial(source))
        self.assertIsNone(gate.worktree_denial(target))

    def test_local_false_policy_overrides_environment_and_allows_feature_branch_edit(self):
        target = self.project("external")
        declared = self.policy(target, linked=False)
        os.environ.update({gate.REQUIRE_LINKED_WORKTREE_ENV: "1", "CLAUDE_PROJECT_DIR": str(target)})
        with patch.object(gate, "current_branch", return_value="feature/change"):
            self.assertEqual(declared, gate.worktree_policy(target))
            self.assertEqual("", self.edit(target, target))

    def test_false_isolation_keeps_target_protected_branch_restriction(self):
        target = self.project("external")
        self.policy(target, linked=False, branches=["release"])
        with patch.object(gate, "current_branch", return_value="release"):
            refusal = self.edit(target, target)
        self.assertIn("protected branch `release`", refusal)
        with patch.object(gate, "current_branch", return_value="main"):
            self.assertEqual("", self.edit(target, target))

    def test_project_can_explicitly_choose_no_worktree_or_branch_restrictions(self):
        target = self.project("external")
        declared = self.policy(target, linked=False, branches=[])
        with patch.object(gate, "current_branch", return_value="main"):
            self.assertEqual(declared, gate.worktree_policy(target))
            self.assertEqual("", self.edit(target, target))

    def test_explicit_edit_target_uses_its_policy_while_source_stays_protected(self):
        source, target = self.project("source"), self.project("external")
        self.policy(source)
        self.policy(target, linked=False)
        os.environ.update({gate.REQUIRE_LINKED_WORKTREE_ENV: "1", "CLAUDE_PROJECT_DIR": str(source)})
        with patch.object(gate, "current_branch", return_value="feature/change"):
            self.assertEqual("", self.edit(source, target))
            self.assertIn("worktree gate", self.edit(target, source))

    def test_malformed_false_values_still_fail_closed(self):
        for number, value in enumerate(("false", 0, None)):
            with self.subTest(value=value):
                target = self.project(f"invalid-{number}")
                self.policy(target, linked=value)
                self.assertEqual(gate.default_worktree_policy(), gate.worktree_policy(target))
                self.assertIn("worktree gate", self.edit(target, target))

    def test_project_publication_kind_uses_the_longest_declared_argv_prefix(self):
        target = self.project("external")
        declared = self.policy(target, linked=False)
        declared["publication_commands"] = [
            {
                "argv_prefix": ["python3", "tools/bitbucket_pr/create_pr.py"],
                "publishes": True,
            },
            {
                "argv_prefix": ["python3", "tools/bitbucket_pr/create_pr.py", "--check"],
                "publishes": False,
            },
        ]
        (target / gate.WORKTREE_POLICY_PATH).write_text(json.dumps(declared))

        self.assertEqual(
            "not_publication",
            gate.project_publication_kind(
                target,
                ["python3", "tools/bitbucket_pr/create_pr.py", "--check", "--source", "work"],
                target,
            ),
        )
        self.assertEqual(
            "publishes",
            gate.project_publication_kind(
                target,
                ["python3", "tools/bitbucket_pr/create_pr.py", "--source", "work"],
                target,
            ),
        )

    def test_project_publication_kind_does_not_trust_another_working_directory(self):
        target = self.project("external")
        declared = self.policy(target, linked=False)
        declared["publication_commands"] = [{
            "argv_prefix": ["python3", "tools/bitbucket_pr/create_pr.py"],
            "publishes": True,
        }]
        (target / gate.WORKTREE_POLICY_PATH).write_text(json.dumps(declared))

        self.assertEqual(
            "",
            gate.project_publication_kind(
                target,
                ["python3", "tools/bitbucket_pr/create_pr.py"],
                self.base,
            ),
        )

    def test_malformed_project_publication_contract_fails_closed_with_the_policy(self):
        target = self.project("external")
        declared = self.policy(target, linked=False)
        declared["publication_commands"] = [{
            "argv_prefix": ["python3", "tools/bitbucket_pr/create_pr.py"],
            "publishes": "yes",
        }]
        (target / gate.WORKTREE_POLICY_PATH).write_text(json.dumps(declared))

        self.assertEqual(gate.default_worktree_policy(), gate.worktree_policy(target))

    def test_false_isolation_does_not_waive_explicit_workflow_entry(self):
        target = self.project("external")
        declared = self.policy(target, linked=False)
        declared["require_workflow_entry"] = True
        (target / gate.WORKTREE_POLICY_PATH).write_text(json.dumps(declared))
        with patch.object(gate, "current_branch", return_value="feature/change"):
            refusal = self.edit(target, target)
        decision = json.loads(refusal)["hookSpecificOutput"]
        self.assertEqual("deny", decision["permissionDecision"])
        self.assertNotIn("worktree gate", decision["permissionDecisionReason"])

    def test_workflow_start_from_protected_source_respects_explicit_target_policy(self):
        source, target = self.project("source"), self.project("external")
        self.policy(source)
        self.policy(target, linked=False)
        output = io.StringIO()
        with patch.object(gate, "current_branch", return_value="feature/change"), redirect_stdout(output):
            pretool.decide({
                "tool_name": "Bash", "cwd": str(source), "session_id": "policy-test",
                "tool_input": {
                    "command": f"{gate.stable_launcher_path()} start --project {target}",
                },
            })
        self.assertEqual("", output.getvalue())

    def test_explicit_ungoverned_target_is_not_forced_into_source_workflow(self):
        source = self.project("source")
        self.policy(source)
        target = self.base / "plain-project"
        (target / ".git").mkdir(parents=True)
        os.environ[gate.REQUIRE_LINKED_WORKTREE_ENV] = "1"
        self.assertEqual("", self.edit(source, target))

    def test_required_isolation_still_blocks_linked_checkout_on_protected_branch(self):
        target = self.project("source")
        self.policy(target)
        (target / ".git").rmdir()
        (target / ".git").write_text("gitdir: ../common/worktrees/task\n")
        with patch.object(gate, "current_branch", return_value="main"):
            self.assertIn("protected branch `main`", self.edit(target, target))
        with patch.object(gate, "current_branch", return_value="feature/change"):
            self.assertEqual("", self.edit(target, target))


if __name__ == "__main__":
    unittest.main()
