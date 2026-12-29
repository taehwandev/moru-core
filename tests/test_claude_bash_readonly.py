from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import claude_bash_readonly as bash_readonly
import claude_bash_syntax as bash_syntax
import claude_worktree_gate as worktree_gate
from support.stable_launcher import stable_launcher_path


class CompoundShellCommandTests(unittest.TestCase):
    """A compound command is judged by its parts, not by its punctuation.

    Treating every pipeline as mutating blocked plain inspection inside a
    protected checkout, so diagnosing the gate meant rewriting each command as a
    single call. It also ignored a `cd <worktree> &&` prefix once anything
    followed it, which left a session working in a linked worktree judged
    against the checkout it was launched from.
    """

    @staticmethod
    def _kind(command: str, cwd: Path | None = None) -> str:
        payload = {"tool_input": {"command": command}}
        base = cwd or Path("/tmp")
        effective_cwd, tokens, simple = worktree_gate.bash_invocation(payload, base)
        return worktree_gate.bash_command_kind(tokens, simple, effective_cwd)

    def _configured_fetch_kind(self, command: str) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            for args in (("init",), ("config", "remote.origin.url", "https://example.test/repo"),
                         ("config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")):
                subprocess.run(["git", *args], cwd=project, check=True, capture_output=True)
            return self._kind(command, project)

    def test_branch_inspection_clusters_keep_bundled_reads_read_only(self):
        for flag in ("-avv", "-rvv", "-va", "-vvv"):
            command = f"git -C /tmp/project worktree list && git -C /tmp/project branch {flag} && git -C /tmp/project status --short --branch"
            with self.subTest(flag=flag):
                self.assertEqual("read_only", self._kind(command))

    def test_branch_clusters_do_not_hide_writes(self):
        for command in (
            "git branch -avvD topic", "git branch -avvf topic",
            "git branch -vvv topic", "git branch -avv && touch extra",
            "git branch -avv > branches.txt",
        ):
            with self.subTest(command=command):
                self.assertNotEqual("read_only", self._kind(command))

    def test_bundled_git_lookup_needs_no_run_in_protected_checkout(self):
        from tests.test_claude_pretool_gate import _decide, _opt_in_project, _require_linked_worktree
        with tempfile.TemporaryDirectory() as tmp:
            root = _opt_in_project(Path(tmp))
            _require_linked_worktree(root)
            command = f'git -C "{root}" worktree list && git -C "{root}" branch -avv && git -C "{root}" status --short --branch'
            code, output = _decide({
                "tool_name": "Bash", "cwd": str(root),
                "session_id": "bundled-inspection", "tool_input": {"command": command},
            })
            self.assertEqual((0, ""), (code, output))

    def test_git_info_options_read_in_protected_checkout(self):
        """`git --version` was refused as a Git write in the protected checkout."""

        from claude_bash_git import git_command_kind
        from tests.test_claude_pretool_gate import _decide, _opt_in_project, _require_linked_worktree
        for command in ("git --version", "git -v", "git version", "git --help", "git --exec-path"):
            with self.subTest(command=command):
                self.assertEqual("read_only", git_command_kind(command.split()))
        self.assertEqual("mutating", git_command_kind("git --exec-path=/tmp/x status".split()))
        with tempfile.TemporaryDirectory() as tmp:
            root = _opt_in_project(Path(tmp))
            _require_linked_worktree(root)
            code, output = _decide({
                "tool_name": "Bash", "cwd": str(root),
                "session_id": "info", "tool_input": {"command": "git --version"},
            })
            self.assertEqual((0, ""), (code, output))

    def test_read_only_pipeline_is_read_only(self) -> None:
        self.assertEqual(self._kind("grep -rn needle . | head -20"), "read_only")
        self.assertEqual(self._kind("ls -la | wc -l"), "read_only")
        self.assertEqual(self._kind("cat notes.txt | grep todo | tail -3"), "read_only")

    def test_verify_requires_write_admission_and_rules_are_read_only_input(self) -> None:
        launcher = worktree_gate.stable_launcher_path()
        self.assertEqual(self._kind(f"{launcher} verify --project /tmp/project --rules {ROOT}"), "mutating")
        self.assertIn("verify", bash_readonly.HOOKS_READING_RULES)

    def test_moru_launcher_keeps_runtime_command_classification(self) -> None:
        launcher = stable_launcher_path()
        self.assertEqual("read_only", self._kind(f"{launcher} work-cards list"))
        self.assertEqual("mutating", self._kind(f"{launcher} verify --project /tmp/project --rules {ROOT}"))

    def test_publication_settlement_has_an_exact_runtime_control_contract(self) -> None:
        options = "--project /tmp/project --evidence /tmp/project/.moru/runs/run/preflight.json"
        launcher = stable_launcher_path()
        entry = f"{launcher} pending-publication"
        command = f"{entry} settle {options} --checkpoint publication.push"
        self.assertEqual("runtime_control", self._kind(command))
        self.assertEqual("read_only", self._kind(f"{entry} status {options}"))
        self.assertEqual("mutating", self._kind(command + " --project /tmp/other"))
        self.assertEqual("mutating", self._kind(command + " > out"))
        self.assertEqual("mutating", self._kind(command + " && touch out"))
        self.assertEqual("mutating", self._kind(f"/tmp/moru-hook pending-publication settle {options} --checkpoint publication.push"))

    def test_mailbox_intake_is_runtime_control_only_for_trusted_entrypoints(self) -> None:
        launcher = worktree_gate.stable_launcher_path()
        script = ROOT / "scripts/agent-mailbox.py"
        for entry in (f"{launcher} agent-mailbox", str(script), f"python3 -B {script}"):
            with self.subTest(entry=entry):
                self.assertEqual(self._kind(f"{entry} receive --runtime codex"), "runtime_control")
                self.assertEqual(self._kind(f"{entry} status --runtime codex"), "read_only")
                self.assertEqual(self._kind(f"{entry} send --to claude"), "runtime_control")
                self.assertEqual(self._kind(f"{entry} send --to claude < /tmp/brief.txt"), "runtime_control")
                self.assertEqual(self._kind(f"cat /tmp/brief.txt | {entry} send --to claude"), "runtime_control")
                self.assertEqual(self._kind(f"{entry} receive --runtime codex > out"), "mutating")
                self.assertEqual(self._kind(f"{entry} receive --runtime codex && touch out"), "mutating")
        for entry in ("/tmp/agent-mailbox.py", "python3 /tmp/agent-mailbox.py",
                      "/tmp/moru-hook agent-mailbox", f"env MORU_HOME=/tmp/other {launcher} agent-mailbox"):
            self.assertEqual(self._kind(f"{entry} receive --runtime codex"), "mutating")

    def test_local_context_writes_need_no_development_lifecycle(self) -> None:
        launcher = worktree_gate.stable_launcher_path()
        script = ROOT / "scripts/agent_project_memory.py"
        for entry in (f"{launcher} project-memory", f"python3 -B {script}"):
            for operation in ("capture --source note --review-on 2999-01-01",
                              "capture --source note --review-on 2999-01-01 --replaces abc",
                              "retire abc", "approve abc --digest xyz"):
                command = f"{entry} --project /repo {operation}"
                self.assertEqual("runtime_control", self._kind(command))
                self.assertEqual("runtime_control", self._kind(command + " < /tmp/note.txt"))
                self.assertEqual("mutating", self._kind(command + " > out"))
                self.assertEqual("mutating", self._kind(command + " && touch out"))
        for command in (f"{launcher} project-memory --project /repo capture --output out",
                        f"{launcher} agent-mailbox send --to claude --output out",
                        "python3 /tmp/agent_project_memory.py --project /repo retire abc"):
            self.assertEqual("mutating", self._kind(command))

    def test_mailbox_task_decisions_have_only_the_local_metadata_contract(self) -> None:
        entry = f"{worktree_gate.stable_launcher_path()} mailbox-hook"
        for command in ("authorize-task --runtime codex --evidence /repo/.moru/run.json --message-id abc",
                        "pause-tasks --runtime claude", "complete-task --runtime codex --message-id abc"):
            self.assertEqual("runtime_control", self._kind(f"{entry} {command}"))
            self.assertEqual("mutating", self._kind(f"{entry} {command} && touch changed"))
            self.assertEqual("mutating", self._kind(f"{entry} {command} --output out"))
        self.assertEqual("mutating", self._kind(f"{entry} authorize-task --allow-all"))

    def test_local_store_lookups_are_read_only_only_in_their_exact_grammar(self) -> None:
        launcher = worktree_gate.stable_launcher_path()
        for command in ("work-cards --project /repo list", "work-cards --project=/repo list --all",
                        "work-cards list --project /repo", "project-memory --project /repo recall",
                        "project-memory --project /repo recall --scope task",
                        "project-memory recall --scope=all --project=/repo"):
            with self.subTest(command=command):
                self.assertEqual(self._kind(f"{launcher} {command}"), "read_only")
        for command in ("work-cards --project /repo close " + "a" * 32,
                        "work-cards --project /repo list --state done", "work-cards --all list",
                        "project-memory --project /repo recall --all",
                        "work-cards --project /repo list > cards.json",
                        "work-cards --project /repo list && touch out"):
            with self.subTest(command=command):
                self.assertNotEqual(self._kind(f"{launcher} {command}"), "read_only")
        self.assertNotEqual(self._kind("/tmp/moru-hook work-cards --project /repo list"), "read_only")

    def test_local_evidence_query_is_not_confused_with_evidence_writers(self) -> None:
        for command in ("vibeguard evidence", "vibeguard evidence .",
                        "vibeguard evidence --json", "vibeguard evidence . --json"):
            self.assertEqual(self._kind(command), "read_only")
        for command in ("vibeguard evidence install-claude-hook .",
                        "vibeguard evidence claude-hook .", "vibeguard evidence . --fix",
                        "vibeguard evidence . > report.json"):
            self.assertEqual(self._kind(command), "mutating")

    def test_canonical_structure_preview_is_read_only_not_a_basename_allowance(self) -> None:
        script = ROOT / "scripts/agent-structure-check.py"
        self.assertEqual(self._kind(f"python3 {script} --project /tmp/project"), "read_only")
        self.assertEqual(self._kind("python3 /tmp/agent-structure-check.py"), "mutating")
        self.assertEqual(self._kind(f"python3 {script} > report.json"), "mutating")
        self.assertEqual(self._kind(f"python3 {script} && touch changed"), "mutating")

    def test_observed_file_size_inventory_and_process_inspection(self) -> None:
        self.assertEqual(self._kind(
            "rg --files src -g '*.tsx' -g '*.ts' -0 | xargs -0 wc -l | sort -nr | head -35"
        ), "read_only")

    def test_observed_process_inspection_with_shared_guidance(self) -> None:
        self.assertEqual(self._kind(
            f"ps -p 13527 -o pid=,command= && ls -d .next/dev && cat {ROOT}/AGENTS.md"
        ), "read_only")

    def test_xargs_feeding_one_reader_is_a_lookup(self) -> None:
        for command in (
            "find . -name status.json -print | xargs jq -c .state",
            "find . -name x | head -1 | xargs dirname | xargs ls -la",
            "git ls-files | xargs -n 20 grep -c needle",
            "find . -type f -print0 | xargs -0 -P4 cat",
            "find . -name stderr.log | xargs rg -c -i blocked --",
        ):
            with self.subTest(command=command):
                self.assertEqual("read_only", self._kind(command))
        for command in (
            "find . | xargs rm", "find . | xargs sh -c 'id'", "find . | xargs rg needle",
            "find . | xargs rg --pre=sh needle --", "find . | xargs sort -o out",
            "find . | xargs -I {} cat {}", "find . | xargs -a list cat", "find . | xargs awk '{print}'",
            "find . | xargs uniq", "find . | xargs",
        ):
            with self.subTest(command=command):
                self.assertNotEqual("read_only", self._kind(command))

    def test_xargs_allowance_does_not_admit_executors_or_output_writes(self) -> None:
        for command in (
            "rg --files -0 | xargs -0 rm", "xargs -0 sh -c 'touch file'",
            "xargs -I {} wc -l {}", "xargs -0 python3", "xargs -0 wc -l > counts",
            "xargs -0 wc -l && touch file", "ps -p 13527 > processes",
        ):
            with self.subTest(command=command):
                self.assertEqual(self._kind(command), "mutating")

    def test_direct_trusted_hook_is_start_but_lookalikes_and_writes_are_not(self) -> None:
        hook = ROOT / "scripts/agent-hook.py"
        command = f"{hook} start --project /tmp/product --rules {ROOT}"
        self.assertEqual(self._kind(command), "workflow_start")
        for unsafe in (
            command + " --output /tmp/evidence", command + " --out=/tmp/evidence",
            command + " && touch file", "/tmp/agent-hook.py start",
        ):
            with self.subTest(command=unsafe):
                self.assertEqual(self._kind(unsafe), "mutating")

    def test_one_mutating_part_makes_the_whole_command_mutating(self) -> None:
        self.assertEqual(self._kind("ls | rm -rf build"), "mutating")
        self.assertEqual(self._kind("grep -c x file && npm install"), "mutating")

    def test_redirection_to_a_file_is_never_read_only(self) -> None:
        self.assertEqual(self._kind("grep -rn needle . > findings.txt"), "mutating")
        self.assertEqual(self._kind("echo hi >> log.txt"), "mutating")

    def test_discarded_and_input_redirections_do_not_write(self) -> None:
        self.assertEqual(self._kind("grep -rn needle . 2>/dev/null"), "read_only")
        self.assertEqual(self._kind("ls -la 2>/dev/null | wc -l"), "read_only")
        self.assertEqual(self._kind("grep todo < notes.txt"), "read_only")

    def test_a_dangling_redirection_stays_mutating(self) -> None:
        self.assertEqual(self._kind("grep -rn needle . >"), "mutating")

    def test_an_operator_outside_the_modelled_set_is_not_a_read(self) -> None:
        """The lexer clusters metacharacters, so an unlisted operator is a word.

        `>|`, `&>`, `&>>`, `<>` and `>&` all write and all arrived as ordinary
        tokens, which both the simple path and the segment splitter read as
        arguments. Recognising the shape rather than the spelling is what keeps
        the enumeration from having to be complete.
        """

        self.assertEqual(self._kind("echo hi >| out.txt"), "mutating")
        self.assertEqual(self._kind("echo hi &> out.txt"), "mutating")
        self.assertEqual(self._kind("echo hi &>> out.txt"), "mutating")
        self.assertEqual(self._kind("echo hi <> out.txt"), "mutating")

    def test_descriptor_duplication_reads_while_a_filename_writes(self) -> None:
        """`2>&1` opens nothing; the same operator with a filename truncates it.

        Refusing `>&` on shape alone was correct about the operator and wrong
        about the operand, and it blocked `cmd 2>&1 | grep`, which is how a
        command's stderr gets read at all.
        """

        self.assertEqual(self._kind("echo hi 2>&1"), "read_only")
        self.assertEqual(self._kind("grep x notes.txt 2>&1 | head -3"), "read_only")
        self.assertEqual(self._kind("ls 1>&2"), "read_only")
        self.assertEqual(self._kind("cat notes.txt 2>&-"), "read_only")
        self.assertEqual(self._kind("ls >& out.txt"), "mutating")
        self.assertEqual(self._kind("ls 2>& out.txt"), "mutating")
        self.assertEqual(self._kind("ls >&"), "mutating")

    def test_substitution_runs_a_command_the_tokens_do_not_show(self) -> None:
        """`<(...)` executes a program that has no token of its own."""

        self.assertEqual(self._kind("cat <(rm -rf build)"), "mutating")
        self.assertEqual(self._kind("diff <(ls) <(ls)"), "mutating")
        self.assertEqual(self._kind("cat =(ls)"), "mutating")

    def test_an_abbreviated_unsafe_git_option_is_not_a_read(self) -> None:
        """Git accepts any unambiguous prefix, so exact matching missed them."""

        self.assertEqual(self._kind("git diff --ext-dif"), "mutating")
        self.assertEqual(self._kind("git log --textcon"), "mutating")
        self.assertEqual(self._kind("git log --outp=x"), "mutating")

    def test_a_transfer_program_option_is_not_bootstrap(self) -> None:
        """`fetch` is allowed as bootstrap, and these run a named binary."""

        self.assertEqual(self._kind("git fetch --upload-pack=/bin/sh"), "mutating")
        self.assertEqual(self._kind("git fetch --receive-pack=/bin/sh"), "mutating")
        self.assertEqual(self._kind("git fetch --exec=/bin/sh"), "mutating")
        self.assertEqual(self._configured_fetch_kind("git fetch origin"), "bootstrap")

    def test_a_stderr_merge_is_not_read_as_a_fetch_remote(self) -> None:
        """Observed: `git fetch -q 2>&1 | tail -1` was refused in a protected checkout.

        The descriptor duplication arrived as a word, so fetch took it for the
        remote, found no `remote.2>&1.fetch`, and called the command a write.
        It opens no file, and the same fetch without it was bootstrap already.
        """

        for command in (
            "git fetch -q 2>&1",
            "git fetch -q 2>&1 | tail -1",
            "git fetch origin 2>&1",
            "git fetch --prune origin 2>&1 | tail -3",
        ):
            with self.subTest(command=command):
                self.assertEqual(self._configured_fetch_kind(command), "bootstrap")
        # What the stripped token must never hide: a fetch that runs a program,
        # and a redirection that names a file.
        self.assertEqual(self._kind("git fetch --upload-pack=/bin/sh 2>&1"), "mutating")
        self.assertEqual(self._configured_fetch_kind("git fetch origin > out.txt"), "mutating")
        self.assertEqual(self._configured_fetch_kind("git fetch origin 2> err.txt"), "mutating")
        self.assertEqual(self._kind("git fetch origin 2>& out.txt"), "mutating")

    def test_only_a_descriptor_operand_is_dropped_from_the_tokens(self) -> None:
        strip = bash_syntax.without_fd_duplications

        self.assertEqual(["git", "fetch", "-q"], strip(["git", "fetch", "-q", "2", ">&", "1"]))
        self.assertEqual(["a"], strip(["a", "1", "<&", "-"]))
        # A filename operand is a write, so the tokens that show it stay.
        self.assertEqual(["a", "2", ">&", "out.txt"], strip(["a", "2", ">&", "out.txt"]))
        self.assertEqual(["a", "2", ">&"], strip(["a", "2", ">&"]))
        self.assertEqual(["git", "fetch", "origin"], strip(["git", "fetch", "origin"]))

    def test_git_config_injection_is_not_a_read(self) -> None:
        """`-c` can hand a read-shaped Git command a program to run.

        `diff.external`, `core.pager`, `*.textconv` and the `filter.*` hooks are
        all reachable this way, so the option was skipped as though only its
        value mattered and `git -c diff.external=... diff` classified as
        read-only while Git went on to execute the named program.
        """

        self.assertEqual(self._kind("git -c diff.external=/bin/sh diff"), "mutating")
        self.assertEqual(self._kind("git -c core.pager=/bin/sh log"), "mutating")
        self.assertEqual(
            self._kind("git --config-env=diff.external=EVIL diff"), "mutating"
        )
        self.assertEqual(self._kind("git --exec-path=/tmp/evil log"), "mutating")

    def test_git_options_that_only_choose_a_repository_still_read(self) -> None:
        self.assertEqual(self._kind("git -C /tmp/checkout status"), "read_only")
        self.assertEqual(self._kind("git --git-dir=/tmp/x/.git log"), "read_only")
        self.assertEqual(self._kind("git --no-pager diff --stat"), "read_only")

    def test_an_executor_environment_assignment_is_not_a_read(self) -> None:
        """An assignment prefix can supply the program the command runs.

        Stripping every `NAME=value` token by shape alone judged the command
        that followed and never the variable in front of it, so a library
        injected into `cat` or a Git config synthesised from the environment
        arrived as a read.
        """

        self.assertEqual(
            self._kind("LD_PRELOAD=/tmp/evil.so cat notes.txt"), "mutating"
        )
        self.assertEqual(
            self._kind("DYLD_INSERT_LIBRARIES=/tmp/evil.dylib ls"), "mutating"
        )
        self.assertEqual(self._kind("BASH_ENV=/tmp/evil.sh grep x notes.txt"), "mutating")
        self.assertEqual(self._kind("GIT_EXTERNAL_DIFF=/bin/sh git diff"), "mutating")
        self.assertEqual(self._kind("GIT_PAGER=/bin/sh git log"), "mutating")
        self.assertEqual(
            self._kind(
                "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=diff.external "
                "GIT_CONFIG_VALUE_0=/bin/sh git diff"
            ),
            "mutating",
        )

    def test_print_only_sed_reading_stdin_stays_read_only(self) -> None:
        """`... | sed -n 2p` writes nothing; the missing file operand is stdin."""

        self.assertEqual(self._kind("grep -rn needle notes.txt | sed -n 2p"), "read_only")
        self.assertEqual(self._kind("sed -i s/a/b/ notes.txt"), "mutating")

    def test_bare_cd_only_moves_the_shell_and_stays_read_only(self) -> None:
        """A lone `cd` cannot write; stranding a parked shell was the only effect."""

        self.assertEqual(self._kind("cd /tmp/anywhere"), "read_only")
        self.assertEqual(self._kind("cd .."), "read_only")

    def test_presentation_only_environment_assignments_still_read(self) -> None:
        self.assertEqual(self._kind("LC_ALL=C git log --oneline"), "read_only")
        self.assertEqual(self._kind("LANG=C grep needle notes.txt"), "read_only")
        self.assertEqual(self._kind("TZ=UTC date"), "read_only")

    def test_runtime_hook_environment_assignments_keep_the_control_kind(self) -> None:
        """The runtime's own documented env prefixes must not void its hooks.

        These names are read only by Moru's own gate and launcher. They never
        select what executes, but the executor-variable fail-close treated them
        like `LD_PRELOAD`, so the gate denied the exact start command its own
        denial message asks the caller to run.
        """

        launcher = str(worktree_gate.stable_launcher_path())
        self.assertEqual(
            self._kind(
                f"CLAUDE_CODE_SESSION_ID=abc123 {launcher} start "
                "--project /tmp/x --request hi"
            ),
            "workflow_start",
        )
        self.assertEqual(
            self._kind(f"MORU_HOOK_SOFT_FAIL=1 {launcher} finish"),
            bash_readonly.RUNTIME_CONTROL_KIND,
        )
        self.assertEqual(
            self._kind(f"MORU_ALLOW_MAIN_CHECKOUT_EDIT=1 {launcher} start --project /tmp/x"),
            "workflow_start",
        )
        self.assertEqual(
            self._kind(f"MORU_CODEX_GATE=0 {launcher} start --project /tmp/x"),
            "workflow_start",
        )
        self.assertEqual(
            self._kind("CLAUDE_CODE_SESSION_ID=abc123 grep needle notes.txt"),
            "read_only",
        )
        self.assertEqual(
            self._kind("MORU_CODEX_GATE=0 rm -rf build"), "mutating"
        )
        self.assertEqual(
            self._kind(f"LD_PRELOAD=/tmp/evil.so {launcher} start"), "mutating"
        )

    def test_an_env_wrapper_does_not_hide_the_program_it_runs(self) -> None:
        """`env` in front of an assignment left the launcher unseen.

        `strip_env_assignments` reads `VAR=value cmd`; it stops at anything
        else, so `env VAR=value <launcher> start` kept `env` as the program and
        was judged a mutation. The gate then denied a workflow `start` with a
        message telling the caller to run the workflow start hook.

        Only options that cannot change what the program does are stepped over
        here, which is a narrower reading than the publication hold's. `-i`,
        `-u`, `-C` and `-P` each decide the environment or search path the
        command gets, and `-S` carries the program inside its own value.
        """

        launcher = str(worktree_gate.stable_launcher_path())
        self.assertEqual(
            self._kind(f"env CLAUDE_CODE_SESSION_ID=abc123 {launcher} start --project /tmp/x"),
            "workflow_start",
        )
        self.assertEqual(
            self._kind(f"env MORU_HOOK_SOFT_FAIL=1 {launcher} finish"),
            bash_readonly.RUNTIME_CONTROL_KIND,
        )
        self.assertEqual(self._kind("env -- git status"), "read_only")
        self.assertEqual(self._kind("env LC_ALL=C grep needle notes.txt"), "read_only")
        self.assertEqual(self._kind("env rm -rf build"), "mutating")
        self.assertEqual(
            self._kind(f"env LD_PRELOAD=/tmp/evil.so {launcher} start"), "mutating"
        )
        for hidden in (
            f"env -S '{launcher} start' --project /tmp/x",
            f"env -i {launcher} start --project /tmp/x",
            f"env -u MORU_HOOK_SOFT_FAIL {launcher} start --project /tmp/x",
            f"env -C /tmp/x {launcher} start",
            f"env -P /usr/bin {launcher} start",
            f"env --split-string='{launcher} start'",
        ):
            with self.subTest(command=hidden):
                self.assertEqual(self._kind(hidden), "mutating")

    def test_an_env_wrapper_cannot_launder_a_root_pointer(self) -> None:
        """`MORU_HOME` selects which checkout's scripts the launcher runs.

        It is an executor variable in the same sense `LD_PRELOAD` is, so it is
        outside the inert and runtime-hook allowlists and stays outside them.
        Reading past `env` must not change that: the wrapper decides which
        program is seen, never whether the assignment in front of it is safe.
        """

        launcher = str(worktree_gate.stable_launcher_path())
        self.assertEqual(
            self._kind(f"env MORU_HOME=/tmp/other {launcher} start --project /tmp/x"),
            "mutating",
        )
        self.assertEqual(
            self._kind(f"MORU_HOME=/tmp/other {launcher} start --project /tmp/x"),
            "mutating",
        )

    def test_fingerprint_hook_is_runtime_control(self) -> None:
        """The envelope bootstrap helper must be callable before any start.

        Its own kind, not the bootstrap one it used to share with
        `git worktree add`: the read-only contract refuses that allowance, and
        refusing it here left an escalating run unable to build the envelope
        `start` demands.
        """

        launcher = str(worktree_gate.stable_launcher_path())
        self.assertEqual(
            self._kind(f'{launcher} fingerprint --request "do the thing"'),
            bash_readonly.RUNTIME_CONTROL_KIND,
        )

    def test_chained_runtime_control_hook_does_not_bootstrap(self) -> None:
        launcher = str(worktree_gate.stable_launcher_path())
        self.assertEqual(self._kind(f"{launcher} finish && rm -rf build"), "mutating")

    def test_chaining_read_only_parts_keeps_the_bootstrap_allowance(self) -> None:
        """The deny message asks for a worktree; chaining must not void it.

        `git fetch && git worktree add` is the documented way out of a
        main-checkout denial. Treating the chain itself as the smuggling risk
        made the gate refuse its own instructions, while the case it guards
        against -- a control hook next to a write -- is still caught by the
        write's own `mutating` verdict.
        """
        self.assertEqual(
            self._configured_fetch_kind("git fetch -p origin develop && git worktree add ../task develop"),
            "bootstrap",
        )
        launcher = str(worktree_gate.stable_launcher_path())
        self.assertEqual(
            self._kind(f"{launcher} finish | tail -20"),
            bash_readonly.RUNTIME_CONTROL_KIND,
        )

    def test_bootstrap_write_is_not_hidden_by_workflow_start(self) -> None:
        launcher = str(worktree_gate.stable_launcher_path())
        self.assertEqual(self._kind(f"{launcher} start --project . | tail -5"), "workflow_start")
        self.assertEqual(
            self._configured_fetch_kind(f"git fetch origin && {launcher} start --project ."),
            "bootstrap",
        )

    def test_cd_prefix_still_names_the_directory_for_a_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp).resolve()
            payload = {"tool_input": {"command": f"cd {target} && grep -rn x . | head -3"}}
            effective_cwd, tokens, simple = worktree_gate.bash_invocation(payload, Path("/"))

            self.assertEqual(effective_cwd, target)
            self.assertFalse(simple)
            self.assertEqual(worktree_gate.bash_command_kind(tokens, simple), "read_only")

    def test_cd_prefix_with_a_single_command_is_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp).resolve()
            payload = {"tool_input": {"command": f"cd {target} && ls -la"}}
            effective_cwd, tokens, simple = worktree_gate.bash_invocation(payload, Path("/"))

            self.assertEqual(effective_cwd, target)
            self.assertTrue(simple)
            self.assertEqual(worktree_gate.bash_command_kind(tokens, simple), "read_only")

    def test_unparseable_syntax_stays_mutating(self) -> None:
        self.assertEqual(self._kind("python3 - <<'PY'\nprint(1)\nPY"), "mutating")
        self.assertEqual(self._kind("echo $(rm -rf build)"), "mutating")


class ReadOnlyScriptDeclarationTests(unittest.TestCase):
    """An interpreter is judged by the script it runs, never by its name.

    Every interpreter invocation used to fall through to mutating, so a
    protected checkout could not run a read-only query tool at all. Naming
    `python3` itself read-only would have handed inline code the same
    allowance, so the entry is a script path and the script has to be the
    interpreter's first argument.
    """

    DECLARATIONS_ENV = "MORU_CLAUDE_READ_ONLY_PYTHON_SCRIPTS"

    @staticmethod
    def _kind(command: str, cwd: Path = Path("/tmp")) -> str:
        payload = {"tool_input": {"command": command}}
        _, tokens, simple = bash_readonly.bash_invocation(payload, cwd)
        return bash_readonly.bash_command_kind(tokens, simple)

    def setUp(self) -> None:
        self._state = tempfile.TemporaryDirectory()
        self.addCleanup(self._state.cleanup)
        state_dir = Path(self._state.name).resolve()
        self.script = state_dir / "query.py"
        self.script.write_text("print('ok')\n", encoding="utf-8")
        self.interpreter = Path(sys.executable).resolve()
        self.digest = hashlib.sha256(self.script.read_bytes()).hexdigest()
        self.declaration = {
            "schema_version": 1,
            "scripts": [{"path": str(self.script), "sha256": self.digest}],
        }
        patcher = patch.dict(
            os.environ,
            {self.DECLARATIONS_ENV: json.dumps(self.declaration)},
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _command(
        self,
        script: Path | str | None = None,
        interpreter: Path | str | None = None,
    ) -> str:
        selected_script = self.script if script is None else script
        selected_interpreter = self.interpreter if interpreter is None else interpreter
        return f"{shlex.quote(str(selected_interpreter))} {shlex.quote(str(selected_script))}"

    def _set_declaration(self, declaration: object) -> None:
        os.environ[self.DECLARATIONS_ENV] = json.dumps(declaration)

    def test_a_digest_bound_script_is_read_only(self) -> None:
        self.assertEqual(self._kind(self._command()), "read_only")
        self.assertEqual(
            self._kind(f"{self._command()} GET /rest/api/3/issue/X-1"),
            "read_only",
        )

    def test_an_undeclared_script_stays_mutating(self) -> None:
        other = self.script.with_name("other.py")
        other.write_text("print('no')\n", encoding="utf-8")
        self.assertEqual(self._kind(self._command(other)), "mutating")

    def test_only_an_absolute_script_can_earn_the_declaration(self) -> None:
        argv = ["local-query", str(self.script)]
        alias = self.script.with_name(argv[0])
        alias.symlink_to(self.interpreter)
        with patch.dict(os.environ, {"PATH": str(alias.parent)}):
            with patch.object(bash_readonly.shutil, "which", wraps=bash_readonly.shutil.which) as lookup:
                self.assertIsNone(bash_readonly.read_only_script_kind([argv[0], self.script.name]))
                lookup.assert_not_called()
            self.assertEqual("read_only", bash_readonly.read_only_script_kind(argv))
            self.script.write_text("print('changed')\n", encoding="utf-8")
            self.assertIsNone(bash_readonly.read_only_script_kind(argv))

    def test_absolute_paths_keep_resolution_errors_even_without_declarations(self) -> None:
        loop = self.script.with_name("loop")
        loop.symlink_to(loop)
        alias = self.script.with_name("local-query")
        alias.symlink_to(self.interpreter)
        os.environ.pop(self.DECLARATIONS_ENV)
        # Older pathlib raises RuntimeError on a loop. Newer versions
        # report OSError, which the existing guards handle locally.
        with self.assertRaises((RuntimeError, OSError)) as error:
            loop.resolve(strict=True)
        for argv in ([str(loop), "-c"], [alias.name, str(loop / "child")]):
            with self.subTest(argv=argv), patch.dict(os.environ, {"PATH": str(alias.parent)}):
                if isinstance(error.exception, RuntimeError):
                    with self.assertRaises(RuntimeError):
                        bash_readonly.read_only_script_kind(argv)
                else:
                    self.assertIsNone(bash_readonly.read_only_script_kind(argv))

    def test_interpreter_flags_never_reach_the_allowance(self) -> None:
        interpreter = shlex.quote(str(self.interpreter))
        script = shlex.quote(str(self.script))
        self.assertEqual(self._kind(f'{interpreter} -c "print(1)"'), "mutating")
        self.assertEqual(self._kind(f"{interpreter} -m pdb {script}"), "mutating")
        self.assertEqual(self._kind(f"{interpreter} -i"), "mutating")

    def test_a_redirection_still_writes(self) -> None:
        self.assertEqual(self._kind(f"{self._command()} > out.json"), "mutating")

    def test_a_writable_state_file_no_longer_authorizes_a_script(self) -> None:
        state_dir = Path(self._state.name)
        (state_dir / "read-only-scripts.json").write_text(
            json.dumps({"scripts": [str(self.script)]}), encoding="utf-8"
        )
        with patch.dict(os.environ, {"MORU_STATE_HOME": str(state_dir)}):
            os.environ.pop(self.DECLARATIONS_ENV, None)
            self.assertEqual(self._kind(self._command()), "mutating")

    def test_malformed_json_allows_nothing(self) -> None:
        os.environ[self.DECLARATIONS_ENV] = "{"
        self.assertEqual(self._kind(self._command()), "mutating")

    def test_a_nul_path_declaration_allows_nothing(self) -> None:
        self._set_declaration(
            {
                "schema_version": 1,
                "scripts": [{"path": "/tmp/query.py\u0000", "sha256": self.digest}],
            }
        )
        self.assertEqual(self._kind(self._command()), "mutating")

    def test_a_relative_path_declaration_allows_nothing(self) -> None:
        self._set_declaration(
            {
                "schema_version": 1,
                "scripts": [{"path": "query.py", "sha256": self.digest}],
            }
        )
        self.assertEqual(self._kind(self._command()), "mutating")

    def test_a_missing_script_declaration_allows_nothing(self) -> None:
        missing = self.script.with_name("missing.py")
        self._set_declaration(
            {
                "schema_version": 1,
                "scripts": [{"path": str(missing), "sha256": self.digest}],
            }
        )
        self.assertEqual(self._kind(self._command(missing)), "mutating")

    def test_a_digest_mismatch_allows_nothing(self) -> None:
        self._set_declaration(
            {
                "schema_version": 1,
                "scripts": [{"path": str(self.script), "sha256": "0" * 64}],
            }
        )
        self.assertEqual(self._kind(self._command()), "mutating")

    def test_editing_a_declared_script_revokes_the_allowance(self) -> None:
        self.script.write_text("print('changed')\n", encoding="utf-8")
        self.assertEqual(self._kind(self._command()), "mutating")

    def test_a_symlink_declaration_allows_nothing(self) -> None:
        link = self.script.with_name("query-link.py")
        link.symlink_to(self.script)
        self._set_declaration(
            {
                "schema_version": 1,
                "scripts": [{"path": str(link), "sha256": self.digest}],
            }
        )
        self.assertEqual(self._kind(self._command(link)), "mutating")

    def test_a_spoofed_interpreter_allows_nothing(self) -> None:
        spoofed = self.script.with_name("python3")
        spoofed.write_text("#!/bin/sh\n", encoding="utf-8")
        spoofed.chmod(0o755)
        self.assertEqual(self._kind(self._command(interpreter=spoofed)), "mutating")

    def test_a_relative_script_after_cd_allows_nothing(self) -> None:
        command = (
            f"cd {shlex.quote(str(self.script.parent))} && "
            f"{shlex.quote(str(self.interpreter))} {shlex.quote(self.script.name)}"
        )
        self.assertEqual(self._kind(command), "mutating")


class OptionJudgedInspectionCommandTests(unittest.TestCase):
    """A command with one narrow write path is judged by its options.

    `find` and `sort` were excluded outright because each can be made to write,
    which denied every use of them and left no way to list or order a directory
    inside a protected checkout. `sed` was admitted only as `-n <range>p`, so a
    pipeline could read output but not reshape it.
    """

    @staticmethod
    def _kind(command: str) -> str:
        payload = {"tool_input": {"command": command}}
        _, tokens, simple = worktree_gate.bash_invocation(payload, Path("/tmp"))
        return worktree_gate.bash_command_kind(tokens, simple)

    def test_find_without_an_action_only_reads(self) -> None:
        self.assertEqual(self._kind("find . -type f"), "read_only")
        self.assertEqual(self._kind("find src -name '*.kt' | sort"), "read_only")
        self.assertEqual(self._kind("find . -maxdepth 2 -type d -newer x"), "read_only")

    def test_every_find_action_that_runs_or_writes_is_mutating(self) -> None:
        self.assertEqual(self._kind("find . -delete"), "mutating")
        self.assertEqual(self._kind("find . -name '*.tmp' -delete"), "mutating")
        self.assertEqual(self._kind("find . -exec rm {} \\;"), "mutating")
        self.assertEqual(self._kind("find . -execdir rm {} \\;"), "mutating")
        self.assertEqual(self._kind("find . -ok rm {} \\;"), "mutating")
        self.assertEqual(self._kind("find . -okdir rm {} \\;"), "mutating")
        self.assertEqual(self._kind("find . -fprint out.txt"), "mutating")
        self.assertEqual(self._kind("find . -fprintf out.txt '%p'"), "mutating")
        self.assertEqual(self._kind("find . -fls out.txt"), "mutating")

    def test_sort_output_and_temporary_file_options_are_mutating(self) -> None:
        self.assertEqual(self._kind("sort notes.txt"), "read_only")
        self.assertEqual(self._kind("sort -u -r notes.txt | head -5"), "read_only")
        self.assertEqual(self._kind("sort -o sorted.txt notes.txt"), "mutating")
        self.assertEqual(self._kind("sort --output=sorted.txt notes.txt"), "mutating")
        self.assertEqual(self._kind("sort -uo sorted.txt notes.txt"), "mutating")
        self.assertEqual(self._kind("sort -T . notes.txt"), "mutating")
        self.assertEqual(
            self._kind("sort --temporary-directory=. notes.txt"), "mutating"
        )

    def test_sort_cannot_run_a_compression_program(self) -> None:
        self.assertEqual(
            self._kind("sort --compress-program=/tmp/writer notes.txt"), "mutating"
        )

    def test_an_abbreviated_sort_output_option_is_still_a_write(self) -> None:
        """Long options abbreviate, so an exact-string check reads one as a word."""

        self.assertEqual(self._kind("sort --outp=sorted.txt notes.txt"), "mutating")
        self.assertEqual(self._kind("sort --out sorted.txt notes.txt"), "mutating")
        self.assertEqual(self._kind("sort --temp=. notes.txt"), "mutating")
        self.assertEqual(self._kind("sort --comp=/tmp/writer notes.txt"), "mutating")

    def test_a_printing_or_substituting_sed_writes_nothing(self) -> None:
        self.assertEqual(self._kind("sed -n '1,5p' notes.txt"), "read_only")
        self.assertEqual(self._kind("ls | sed 's|.*/||'"), "read_only")
        self.assertEqual(self._kind("sed 's/a/b/g' notes.txt"), "read_only")
        self.assertEqual(self._kind("sed -n 's/a/b/p' notes.txt"), "read_only")
        self.assertEqual(self._kind("sed -e 's/a/b/' -e '1,2p' notes.txt"), "read_only")

    def test_a_sed_that_opens_a_file_or_a_shell_is_mutating(self) -> None:
        self.assertEqual(self._kind("sed -i 's/a/b/' notes.txt"), "mutating")
        self.assertEqual(self._kind("sed -i.bak 's/a/b/' notes.txt"), "mutating")
        self.assertEqual(self._kind("sed 's/a/b/w out.txt' notes.txt"), "mutating")
        self.assertEqual(self._kind("sed 'w out.txt' notes.txt"), "mutating")
        self.assertEqual(self._kind("sed 's/a/b/e' notes.txt"), "mutating")
        self.assertEqual(self._kind("sed"), "mutating")

    def test_a_sed_option_after_the_script_is_still_read(self) -> None:
        """GNU sed accepts options after its operands, so position decides nothing."""

        self.assertEqual(self._kind("sed 's/a/b/' -i notes.txt"), "mutating")

    def test_an_unreadable_sed_script_is_refused(self) -> None:
        """A delimiter holding the separator makes the script unparseable here."""

        self.assertEqual(self._kind("sed 's/a;b/c/' notes.txt"), "mutating")


class ShellKeywordSegmentTests(unittest.TestCase):
    """A loop or branch is judged by the commands in it, not by its keywords.

    Splitting on `;` left `for`, `do` and `done` sitting where a program name
    belongs, so every loop was mutating and the one shape that iterates over
    files could not be used to look at a protected checkout.
    """

    @staticmethod
    def _kind(command: str) -> str:
        payload = {"tool_input": {"command": command}}
        _, tokens, simple = worktree_gate.bash_invocation(payload, Path("/tmp"))
        return worktree_gate.bash_command_kind(tokens, simple)

    def test_a_loop_over_read_only_commands_is_read_only(self) -> None:
        self.assertEqual(
            self._kind('for f in a.kt b.kt; do head -3 "$f"; done'), "read_only"
        )
        self.assertEqual(
            self._kind('while true; do ls; done'), "read_only"
        )

    def test_bracket_conditions_keep_file_inspection_read_only(self) -> None:
        for command in (
            '[ -f "AGENTS.md" ]',
            '[ -d .agents ] && cat .agents/AGENTS.md',
            '[ ! -s notes.txt ] || cat notes.txt',
            'if [ -f "$p" ]; then cat "$p"; else cat fallback.md; fi',
            'for p in AGENTS.md .agents/AGENTS.md; do '
            'if [ -f "$p" ]; then echo "FILE $p"; cat "$p"; fi; done',
        ):
            with self.subTest(command=command):
                self.assertEqual(self._kind(command), "read_only")

    def test_bracket_conditions_do_not_hide_writes_or_unknown_commands(self) -> None:
        for command in (
            'if [ -f "$p" ]; then touch changed; fi',
            'if [ -f "$p" ]; then cat "$p"; else rm changed; fi',
            'for p in AGENTS.md; do if [ -f "$p" ]; then cat "$p" > out; fi; done',
            '[ -f "$(touch changed)" ] && cat AGENTS.md',
            '[ -f "`touch changed`" ] && cat AGENTS.md',
            'if [ -f AGENTS.md ]; then python3 -c "pass"; fi',
            'if [ -f AGENTS.md ]; then "$reader" AGENTS.md; fi',
            '[ -f AGENTS.md ] > out',
            './[ -f AGENTS.md ]',
        ):
            with self.subTest(command=command):
                self.assertEqual(self._kind(command), "mutating")

    def test_a_write_inside_a_loop_body_still_decides(self) -> None:
        self.assertEqual(self._kind('for f in *; do rm "$f"; done'), "mutating")
        self.assertEqual(
            self._kind('for f in *; do cat "$f" > out.txt; done'), "mutating"
        )

    def test_a_branch_is_judged_by_both_of_its_arms(self) -> None:
        self.assertEqual(self._kind('if grep -q x f; then cat f; fi'), "read_only")
        self.assertEqual(self._kind('if ls; then rm -rf build; fi'), "mutating")

    def test_an_else_arm_is_not_skipped(self) -> None:
        """A keyword that opens a block is stripped, never treated as the whole part."""

        self.assertEqual(
            self._kind('if ls; then cat f; else rm -rf build; fi'), "mutating"
        )

    def test_a_terminator_carrying_more_words_is_not_understood(self) -> None:
        self.assertEqual(self._kind('ls; done rm -rf build'), "mutating")

class ReviewOnTheCurrentBranchTests(unittest.TestCase):
    """A review reads history, and reading history is not a mutation.

    Reviewing work on the branch it is already on is something a person asks
    for directly. `blame`, `describe`, `shortlog` and `whatchanged` were absent
    from the read set rather than excluded from it, so they failed closed and
    the reviewer could not answer the question a review is for.
    """

    @staticmethod
    def _kind(command: str) -> str:
        payload = {"tool_input": {"command": command}}
        _, tokens, simple = worktree_gate.bash_invocation(payload, Path("/tmp"))
        return worktree_gate.bash_command_kind(tokens, simple)

    def test_history_reading_subcommands_are_read_only(self) -> None:
        for command in (
            "git blame README.md",
            "git describe --tags",
            "git shortlog -sn",
            "git whatchanged -3",
            "git ls-tree HEAD",
        ):
            with self.subTest(command=command):
                self.assertEqual("read_only", self._kind(command))

    def test_history_writing_subcommands_are_still_mutating(self) -> None:
        # The widening must not reach anything that changes history.
        for command in (
            "git commit -m x",
            "git rebase main",
            "git reset --hard",
            "git checkout -b x",
            "git blame --help; rm -rf .",
        ):
            with self.subTest(command=command):
                self.assertNotEqual("read_only", self._kind(command))



class InspectionIsNotMutationTests(unittest.TestCase):
    """Reading a repository should not need permission to change it.

    The read-only subcommand list covered the commands people type by hand and
    stopped there, so `git merge-base`, `git show-ref`, `git cat-file`,
    `git rev-list`, `git for-each-ref`, `git grep` and `git tag --list` -- none
    of which can write anything -- were classified as mutations. Inside a
    protected checkout that left an agent unable to read the repository it was
    asked about: tight in the one place tightness buys nothing, which is how a
    guard becomes the thing people switch off.

    The other half still has to hold. Several of these subcommands take a flag
    that writes a file or runs a program, and widening the list is exactly what
    brings those flags into reach.
    """

    def test_pure_inspection_is_read_only(self) -> None:
        from claude_bash_git import git_command_kind

        for command in (
            "git merge-base --is-ancestor a b",
            "git cat-file -p HEAD",
            "git rev-list --count HEAD",
            "git for-each-ref",
            "git show-ref",
            "git ls-remote origin",
            "git diff-tree HEAD",
            "git name-rev HEAD",
            "git cherry main",
            "git count-objects -v",
            "git verify-commit HEAD",
            "git grep needle",
            "git tag",
            "git tag --list",
            "git tag -l v1*",
            "git stash list",
            "git stash show",
            "git submodule status",
            "git symbolic-ref HEAD",
        ):
            with self.subTest(command=command):
                self.assertEqual("read_only", git_command_kind(command.split()))

    def test_the_writing_forms_of_the_same_subcommands_are_not(self) -> None:
        from claude_bash_git import git_command_kind

        for command in (
            "git tag v1",
            "git tag -d v1",
            "git tag -a v1 -m x",
            "git tag -f v1 HEAD",
            "git stash",
            "git stash drop",
            "git stash pop",
            "git submodule update",
            "git symbolic-ref HEAD refs/heads/x",
            "git symbolic-ref -d HEAD",
        ):
            with self.subTest(command=command):
                self.assertEqual("mutating", git_command_kind(command.split()))

    def test_a_pager_flag_still_counts_as_running_a_program(self) -> None:
        """`git grep -O<cmd>` opens matches in <cmd>.

        Both spellings arrive with the subcommands widened above, so both are
        named. The long form is caught by prefix, which covers abbreviations;
        the short form carries its command attached and needs its own check.
        """

        from claude_bash_git import git_command_kind

        for command in (
            "git grep --open-files-in-pager=vi needle",
            "git grep --open-files needle",
            "git grep -Oless needle",
            "git grep -O needle",
        ):
            with self.subTest(command=command):
                self.assertEqual("mutating", git_command_kind(command.split()))

    def test_a_single_key_config_read_is_read_only(self) -> None:
        """Commit procedures check identity with `git config user.name`.

        Only `--get` was recognised, so the documented bare form was refused
        before every commit and had to be retried.
        """

        from claude_bash_git import git_command_kind

        for command in (
            "git config user.name",
            "git config --global user.email",
            "git config --show-origin core.hooksPath",
            "git config get user.name",
            "git config list",
        ):
            with self.subTest(command=command):
                self.assertEqual("read_only", git_command_kind(command.split()))
        for command in (
            "git config user.name someone",
            "git config --unset user.name",
            "git config --add remote.origin.fetch x",
            "git config --file /tmp/config user.name",
            "git config --replace-all user.name x",
            "git config -e",
        ):
            with self.subTest(command=command):
                self.assertEqual("mutating", git_command_kind(command.split()))


class TheWorktreeLifecycleIsOneThingTests(unittest.TestCase):
    """Making a worktree and removing it are the same routine step.

    Only `add` was recognised as setup, so the removal that closes every task
    stopped to ask -- one more Enter on the most repeated step in the workflow
    this gate exists to encourage.

    Git already refuses to remove a worktree holding modified or untracked
    files and tells you to use `--force`, so the plain form cannot lose work,
    and `prune` only clears records for directories that are already gone.
    `--force` is what overrides that, and it stays a mutation.
    """

    def test_the_routine_cycle_is_setup(self) -> None:
        from claude_bash_git import git_command_kind

        for command in (
            "git worktree add --detach /tmp/w main",
            "git worktree remove /tmp/w",
            "git worktree prune",
            "git -C /tmp/repo worktree remove /tmp/w",
        ):
            with self.subTest(command=command):
                self.assertEqual("bootstrap", git_command_kind(command.split()))

    def test_listing_is_still_a_read(self) -> None:
        from claude_bash_git import git_command_kind

        self.assertEqual("read_only", git_command_kind("git worktree list".split()))

    def test_forcing_add_is_not_routine_either(self) -> None:
        """Git refuses to add a worktree over a path it already registers.

        `--force` overrides that, so it is the same shape as the forced
        removal and gets the same answer.
        """

        from claude_pretool_gate import shared_repository_hazard

        for command in (
            "git worktree add --force /tmp/w main",
            "git worktree add -f /tmp/w main",
        ):
            with self.subTest(command=command):
                self.assertNotEqual(
                    "", shared_repository_hazard(command.split(), frozenset({"main"}))
                )
        self.assertEqual(
            "",
            shared_repository_hazard(
                "git worktree add /tmp/w main".split(), frozenset({"main"})
            ),
        )

    def test_forcing_is_what_discards_work(self) -> None:
        from claude_bash_git import git_command_kind

        for command in (
            "git worktree remove --force /tmp/w",
            "git worktree remove -f /tmp/w",
            "git worktree add --force /tmp/w main",
        ):
            with self.subTest(command=command):
                self.assertEqual("mutating", git_command_kind(command.split()))

    def test_an_unknown_worktree_verb_is_not_assumed_safe(self) -> None:
        from claude_bash_git import git_command_kind

        for command in ("git worktree", "git worktree lock /tmp/w",
                        "git worktree move /tmp/w /tmp/x"):
            with self.subTest(command=command):
                self.assertEqual("mutating", git_command_kind(command.split()))


class AskingGitHubIsInspectionTests(unittest.TestCase):
    """`gh` was unclassified, so every use of it counted as a mutation.

    Reading a pull request or a CI run is inspection in the same sense
    `git log` is, and treating it as a write meant that from a protected
    checkout `gh pr view` was refused outright, with no prompt to answer. That
    is the shape that ends with the gate switched off.
    """

    def test_reporting_subcommands_only_report(self) -> None:
        from claude_bash_readonly import gh_command_kind

        for command in (
            "pr view 75", "pr list", "pr diff 75", "pr checks", "pr status",
            "issue view 12", "issue list", "run list", "run view 42",
            "release view v1", "repo view", "workflow list", "auth status",
            "search prs needle",
        ):
            with self.subTest(command=command):
                self.assertEqual("read_only", gh_command_kind(command.split()))

    def test_anything_that_changes_something_is_not(self) -> None:
        from claude_bash_readonly import gh_command_kind

        for command in (
            "pr create --fill", "pr merge 75 --squash", "pr close 75",
            "pr comment 75 --body x", "release create v1", "repo delete x",
            "run rerun 42", "workflow run deploy", "issue create --title x",
        ):
            with self.subTest(command=command):
                self.assertEqual("mutating", gh_command_kind(command.split()))

    def test_an_option_can_turn_a_report_into_a_write(self) -> None:
        """`gh api` defaults to GET, and `-X`/`-f` change that.

        `-D`/`--dir` writes what it fetches to disk, which is a write however
        harmless the subcommand looks.
        """

        from claude_bash_readonly import gh_command_kind

        for command in (
            "api repos/x/y -X DELETE",
            "api repos/x/y --method POST",
            "api repos/x/y -f name=value",
            "run view 42 -D /tmp/artifacts",
            "run view 42 --dir /tmp/artifacts",
        ):
            with self.subTest(command=command):
                self.assertEqual("mutating", gh_command_kind(command.split()))

    def test_an_unknown_or_bare_invocation_is_not_assumed_safe(self) -> None:
        from claude_bash_readonly import gh_command_kind

        for command in ("", "pr", "something new", "extension exec thing"):
            with self.subTest(command=command):
                self.assertEqual("mutating", gh_command_kind(command.split()))

    def test_it_is_reached_through_the_command_classifier(self) -> None:
        # An installed absolute gh keeps the same argument contract; a path
        # unavailable on another machine cannot inherit the allowance.
        self.assertEqual("read_only", bash_readonly.bash_command_kind(
            ["gh", "pr", "view", "75"], True))
        installed_gh = Path("/opt/homebrew/bin/gh")
        expected = ("read_only" if bash_readonly._trusted_installed_executable(str(installed_gh))
                    else "mutating")
        self.assertEqual(expected, bash_readonly.bash_command_kind(
            ["/opt/homebrew/bin/gh", "run", "list"], True))
        self.assertEqual("mutating", bash_readonly.bash_command_kind(
            ["gh", "pr", "merge", "75", "--squash"], True))


class AnyPythonRunsTheInstallerTests(unittest.TestCase):
    """Recognition follows the script, not the caller's spelling of python.

    Requiring an exact match with the hook's own `sys.executable` made the
    repair command depend on which build `which python3` happens to find: on
    this machine the ordinary spelling was refused while an absolute path to
    the hook's interpreter worked. A recovery path that turns on that is not a
    recovery path. The script is still proved by its position and siblings.
    """

    def test_a_python_that_is_not_this_one_still_counts(self) -> None:
        import shutil

        from claude_bash_readonly import _python_interpreter

        self.assertTrue(_python_interpreter(sys.executable))
        for spelling in ("python3", "/usr/bin/python3"):
            with self.subTest(spelling=spelling):
                if shutil.which(spelling) or Path(spelling).exists():
                    self.assertTrue(_python_interpreter(spelling), spelling)

    def test_something_that_is_not_python_does_not(self) -> None:
        from claude_bash_readonly import _python_interpreter

        for token in ("", "sh", "/bin/sh", "node", "pythonn-not-real",
                      "./relative/python3", "/does/not/exist/python3"):
            with self.subTest(token=token):
                self.assertFalse(_python_interpreter(token), token)

    def test_bare_non_python_names_skip_search_and_python_names_stay_live(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"PATH": directory}):
            with patch.object(bash_readonly.shutil, "which", wraps=bash_readonly.shutil.which) as lookup:
                for program in ("git", "node", "rg", "report", "확인"):
                    self.assertFalse(bash_readonly._python_interpreter(program))
                lookup.assert_not_called()
            name = "python-task"
            self.assertFalse(bash_readonly._python_interpreter(name))
            script = Path(directory) / name
            script.touch(mode=0o700)
            self.assertTrue(bash_readonly._python_interpreter(name))
            script.chmod(0o600)
            self.assertFalse(bash_readonly._python_interpreter(name))

    def test_the_digest_bound_path_keeps_the_exact_interpreter(self) -> None:
        """A declaration says what *this* interpreter will do with that file."""

        from claude_bash_readonly import _current_python_interpreter

        self.assertTrue(_current_python_interpreter(sys.executable))
        self.assertFalse(_current_python_interpreter("/bin/sh"))


class TestRunnersReadTheSamePipedOrNotTests(unittest.TestCase):
    """Verification should not need a worktree, and did not need one alone."""

    @staticmethod
    def _kind(command: str, cwd: Path = Path("/tmp")) -> str:
        payload = {"tool_input": {"command": command}}
        _, tokens, simple = bash_readonly.bash_invocation(payload, cwd)
        return bash_readonly.bash_command_kind(tokens, simple)

    def test_a_test_run_reads_the_same_whether_or_not_a_pipe_follows_it(self) -> None:
        """`pytest` was allowed and `pytest | tail` refused, and neither writes.

        A non-Git command in the protected checkout defers to the permission
        layer, but only a simple command reaches that deferral, so appending a
        pipe to a test run turned an allowance into a refusal. Naming the
        runners removes the asymmetry.
        """

        for command in (
            "pytest tests -q",
            "pytest tests -q | tail -4",
            "python3 -m pytest tests -q",
            "python3 -m pytest tests -q | tail -4",
            "python -m unittest discover -s tests",
            "python3.11 -m pytest tests",
        ):
            with self.subTest(command=command):
                self.assertEqual("read_only", self._kind(command))
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "agent-hook.py"
            source.write_text("pass\n", encoding="utf-8")
            self.assertEqual("read_only", self._kind(f"python3 -m py_compile {source} | tail -4"))

    def test_polling_and_inspection_have_narrow_read_only_shapes(self) -> None:
        for command in (
            "agy --help 2>&1 | head -40",
            "blender --version",
            "lsof +D /d 2>/dev/null | awk '{print $1}' | head",
            "for i in $(seq 1 30); do [ -d /x ] && break; sleep 10; done; ls -la /x",
            'f=$(ls x.jsonl); tail -n 6 "$f" | cut -c1-700',
        ):
            with self.subTest(command=command):
                self.assertEqual("read_only", self._kind(command))
        for command in (
            "agy --help -p probe",
            "blender --version --python probe.py",
            "awk '{print $1 > output}'",
            "for i in $(rm /x); do sleep 1; done",
            "python3 -c 'import sys; exec(sys.stdin.read())'",
        ):
            with self.subTest(command=command):
                self.assertEqual("mutating", self._kind(command))

    def test_naming_a_runner_does_not_open_the_interpreter(self) -> None:
        """The module bounds the allowance; the interpreter does not."""

        for command in (
            "python3 -m http.server 8000",
            "python3 build.py",
            "python3 -c 'import os; os.remove(\"x\")'",
            "python3 -i",
            "pytest-watch tests",
        ):
            with self.subTest(command=command):
                self.assertEqual("mutating", self._kind(command))

    def test_a_test_run_cannot_carry_a_write_past_the_gate(self) -> None:
        """A compound line is still its strictest part."""

        for command in (
            "python3 -m pytest tests && rm -rf build",
            "pytest tests | tee /etc/passwd",
            "python3 -m pytest tests; python3 build.py",
        ):
            with self.subTest(command=command):
                self.assertEqual("mutating", self._kind(command))


if __name__ == "__main__":
    unittest.main()
