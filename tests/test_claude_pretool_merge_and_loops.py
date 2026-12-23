"""Two false denials seen in one real session, each through the real `decide()`.

`gh pr merge` had no effect contract, so right after a finish that admitted
external_write -- and had just let `git push` and `gh pr create` through -- the
merge was answered "effect unknown" and the session opened a whole second run
for it. And while a run was open, every `for`/`while` loop was held as a
wrapper hiding its program, although each body was a plain read.

Split from `test_claude_pretool_gate.py`, which is over its size budget.
"""

from __future__ import annotations

import json
import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

import test_claude_pretool_gate as base  # noqa: E402
from test_claude_pretool_gate import (  # noqa: E402
    gate,
    _attest_finished_publication,
    _decide,
    _opt_in_project,
    _reason,
    _require_linked_worktree,
    _write_preflight,
)
from agent_run_registry import transition_run  # noqa: E402
from agent_runtime_session import resolve_runtime_evidence  # noqa: E402


def setUpModule() -> None:
    base.setUpModule()


def tearDownModule() -> None:
    base.tearDownModule()


SESSION = "merge-and-loops-session"


def _project(base_dir: Path, *, finished: str = "") -> Path:
    """An opted-in linked worktree whose session run is open, or finished."""

    project = _opt_in_project(base_dir)
    _write_preflight(project, SESSION)
    _require_linked_worktree(project, linked=True)
    policy = project / gate.WORKTREE_POLICY_PATH
    declared = json.loads(policy.read_text(encoding="utf-8"))
    declared["require_workflow_entry"] = True
    policy.write_text(json.dumps(declared), encoding="utf-8")
    if finished:
        evidence = resolve_runtime_evidence(
            project, {"runtime": "claude", "session_id": SESSION}
        )
        assert evidence is not None
        transition_run(project, evidence, "completed")
        _attest_finished_publication(project, evidence, finished)
    return project


def _run(project: Path, command: str) -> tuple[int, str]:
    return _decide(
        {
            "tool_name": "Bash",
            "cwd": str(project),
            "session_id": SESSION,
            "tool_input": {"command": command},
        }
    )


class PullRequestMergeTests(unittest.TestCase):
    def test_external_write_finish_admits_the_merge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(Path(tmp), finished="external_write")
            for command in (
                "gh pr merge 450 --merge",
                "gh pr merge 448 --squash --delete-branch",
                'gh pr merge 448 --merge --subject "Merge pull request #448"',
                "gh pr merge work --rebase -R owner/repo --auto",
                "gh pr merge 448 --merge && gh pr view 448 --json state -q .state",
            ):
                with self.subTest(command=command):
                    code, out = _run(project, command)
                    self.assertEqual(0, code)
                    self.assertIn("a successful finish", _reason(out), command)

    def test_git_write_finish_names_the_effect_the_merge_needs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(Path(tmp), finished="git_write")
            code, out = _run(project, "gh pr merge 450 --merge")

        reason = _reason(out)
        self.assertEqual(0, code)
        self.assertNotIn("a successful finish", reason)
        self.assertNotIn("effect: unknown", reason)
        self.assertIn("--approved-effect external_write", reason)

    def test_merge_is_held_while_the_run_is_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(Path(tmp))
            for command in ("gh pr merge 450 --merge", "gh pr merge 450 --admin"):
                with self.subTest(command=command):
                    code, out = _run(project, command)
                    self.assertEqual(0, code)
                    self.assertIn("still open", _reason(out), command)

    def test_an_unlisted_merge_option_is_not_admitted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(Path(tmp), finished="external_write")
            for command in (
                "gh pr merge 450 --admin",
                "gh pr merge 450 --merge --body-file notes.md",
                "gh pr merge 450 451 --merge",
            ):
                with self.subTest(command=command):
                    code, out = _run(project, command)
                    reason = _reason(out)
                    self.assertEqual(0, code)
                    self.assertNotIn("a successful finish", reason, command)
                    self.assertIn("admitted merge contract", reason, command)

    def test_without_any_run_the_merge_names_its_effect(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _opt_in_project(Path(tmp))
            _require_linked_worktree(project, linked=True)
            policy = project / gate.WORKTREE_POLICY_PATH
            declared = json.loads(policy.read_text(encoding="utf-8"))
            declared["require_workflow_entry"] = True
            policy.write_text(json.dumps(declared), encoding="utf-8")
            code, out = _run(project, "gh pr merge 450 --merge")

        reason = _reason(out)
        self.assertEqual(0, code)
        self.assertNotIn("effect: unknown", reason)
        self.assertIn("--approved-effect external_write", reason)


class LoopBodiesAreReadTests(unittest.TestCase):
    OBSERVED_READS = (
        'for u in https://www.keyflow.me/ https://www.keyflow.me/ko; do curl -q -s '
        '-o /dev/null -w "$u code=%{http_code}\\n" --compressed "$u"; done',
        "cd /tmp/scratch && grep -o '/_next/static/chunks/[^\"?]*\\.js' home.html "
        "| sort -u > chunks.txt; wc -l < chunks.txt; total=0; while read c; do "
        's=$(curl -q -s --compressed -o /dev/null -w "%{size_download}" '
        '"https://www.keyflow.me$c"); echo "$s $c"; done < chunks.txt | sort -rn '
        "> sizes.txt; head -12 sizes.txt",
        "for c in $(grep -o '/_next/[^\"?]*\\.css' home.html | sort -u); do "
        'curl -q -s "https://x$c" -o "css_$(basename $c)"; done',
        "if git status --short; then echo dirty; else echo clean; fi",
        'until s=$(gh api "repos/o/r/commits/abc/statuses" -q ".[0].state"); '
        "do sleep 20; done",
    )

    def test_observed_read_loops_are_not_held_while_the_run_is_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(Path(tmp))
            for command in self.OBSERVED_READS:
                with self.subTest(command=command):
                    _code, out = _run(project, command)
                    self.assertNotIn("still open", out, command)

    def test_conditional_instruction_lookup_needs_no_run_or_operator_question(self) -> None:
        for runtime in ("claude", "codex"):
            with self.subTest(runtime=runtime), tempfile.TemporaryDirectory() as tmp:
                project = _opt_in_project(Path(tmp))
                _require_linked_worktree(project)
                command = (
                    f'pwd\nfor p in {project}/runtime-instruction.md '
                    f'{project}/skills/branch-cleanup/SKILL.md '
                    'common/skills/agent-operating-skill/SKILL.md '
                    'common/skills/agent-interaction/references/current-guidance.md; '
                    'do if [ -f "$p" ]; then echo "FILE $p"; cat "$p"; fi; done\n'
                    'if [ -f .agents/AGENTS.md ]; then cat .agents/AGENTS.md; fi'
                )
                with patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": runtime}):
                    result = _run(project, command)
                self.assertEqual((0, ""), result)

    def test_bracket_guard_keeps_conditional_writes_on_the_permission_path(self) -> None:
        for runtime in ("claude", "codex"):
            with self.subTest(runtime=runtime), tempfile.TemporaryDirectory() as tmp:
                project = _opt_in_project(Path(tmp))
                _require_linked_worktree(project)
                for command in (
                    'if [ -f AGENTS.md ]; then touch changed; fi',
                    'if [ -f AGENTS.md ]; then cat AGENTS.md; else rm changed; fi',
                ):
                    with self.subTest(command=command), patch.dict(
                        os.environ, {"MORU_PRETOOL_RUNTIME": runtime}
                    ):
                        code, out = _run(project, command)
                    self.assertEqual(0, code)
                    decision = json.loads(out)["hookSpecificOutput"].get("permissionDecision", "defer")
                    self.assertEqual("deny" if runtime == "codex" else "defer", decision)
                    self.assertIn("Moru worktree gate", _reason(out))

    def test_a_loop_body_that_publishes_is_held(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(Path(tmp))
            for command in (
                "for b in a c; do git push origin $b; done",
                "while read b; do gh pr merge $b --merge; done < prs.txt",
                "for u in a; do echo $(git push); done",
                "if true; then git push; fi",
            ):
                with self.subTest(command=command):
                    code, out = _run(project, command)
                    self.assertEqual(0, code)
                    self.assertIn("still open", _reason(out), command)

    def test_a_hidden_program_is_still_unreadable(self) -> None:
        from claude_pretool_gate import publication_hold

        for command in (
            'eval "$cmd"',
            'bash -c "$cmd"',
            'sh -c "$cmd"',
            "$(echo git) push",
            "for u in a; do $cmd push; done",
            "for u in a; do `echo git` push; done",
            "git $action origin",
        ):
            with self.subTest(command=command):
                self.assertEqual("unreadable", publication_hold(command), command)

        with tempfile.TemporaryDirectory() as tmp:
            project = _project(Path(tmp))
            code, out = _run(project, 'eval "$cmd"')
        self.assertEqual(0, code)
        self.assertIn("hides the program", _reason(out))

    def test_balanced_double_bracket_conditionals_are_read_and_unsafe_forms_stay_held(self) -> None:
        from claude_bash_raw_lines import raw_command_segments
        from claude_pretool_gate import publication_hold

        with tempfile.TemporaryDirectory() as tmp:
            project = _project(Path(tmp))
            allowed = (
                'if [[ "$A" == "1" && "$B" == "2" ]]; then echo ok; fi',
                'if ! [[ -f /tmp/missing ]]; then echo missing; '
                'elif [[ "$A" == "1" || "$B" == "2" ]]; then echo ok; else echo other; fi',
                'while [[ "$i" -lt 3 ]]; do echo "$i"; done',
                'until [[ -f /tmp/ready ]]; do sleep 1; done',
                '[[ "$A" == "1" && "$B" == "2" ]] && echo ok',
            )
            for command in allowed:
                with self.subTest(allowed=command):
                    self.assertEqual("", publication_hold(command), command)
                    _code, out = _run(project, command)
                    self.assertNotIn("still open", out, command)

            raw_none = (
                'if [[ "$(git push)" == "ok" ]]; then echo ok; fi',
                'if [[ "`git push`" == "ok" ]]; then echo ok; fi',
                'if [[ -f <(git push) ]]; then echo ok; fi',
                'if [[ -f >(git push) ]]; then echo ok; fi',
                'if [[ -f =(git push) ]]; then echo ok; fi',
                'if [[ -f x; git push ]]; then echo ok; fi',
                '[[ -f x && git push',
                # Arithmetic operands run a quoted substitution in a subscript.
                "[[ 'a[$(git push)]' -eq 0 ]]",
                "[[ 'a[`git push`]' -gt 0 ]]",
                "[[ -v 'a[$(git push)]' ]]",
                '[[ "a[\\$(git push)]" -eq 0 ]]',
                "x='a[$(git push)]'; [[ $x -eq 0 ]]",
            )
            for command in raw_none:
                with self.subTest(raw_none=command):
                    self.assertIsNone(raw_command_segments(command), command)
                    self.assertNotEqual("", publication_hold(command), command)

            blocked = (
                ('if [[ "$A" == "1" && "$B" == "2" ]]; then git push; fi', "publishes"),
                ('if [[ "$(git push)" == "ok" ]]', "publishes"),
                ('if [[ "$A" == "1" ]]; then "$cmd"; fi', "unreadable"),
                ('[[ -f x && git push', "unreadable"),
                ('echo [[ foo && git push', "publishes"),
                ('echo [[ foo && git push ]]', "publishes"),
                ('eval "$cmd"', "unreadable"),
                ("env -S 'git push'", "unreadable"),
            )
            for command, expected_hold in blocked:
                with self.subTest(blocked=command):
                    self.assertEqual(expected_hold, publication_hold(command), command)
                    code, out = _run(project, command)
                    self.assertEqual(0, code, command)
                    self.assertIn("still open", _reason(out), command)

    @patch.dict(os.environ, MORU_PRETOOL_RUNTIME="claude", MORU_SHELL_RUN_DIR="")
    def test_local_build_retry_in_open_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(Path(tmp))
            evidence = next(project.glob(".moru/runs/*/preflight.json"))
            record = json.loads(evidence.read_text())
            record["route"]["request_classification"] = {"intent_envelope": {
                "authority": "envelope", "effective_effect": "local_write",
                "schema_valid": True, "failures": [],
            }}
            evidence.write_text(json.dumps(record))
            for command in (
                "swift build", "./gradlew assembleDebug", "next build",
                "Unity -batchmode -buildTarget Android -executeMethod Build.Android",
                "xcodebuild -scheme App CODE_SIGN_IDENTITY='Apple Development' build",
                "python3 macos/scripts/package-release.py --build-system native "
                "--version $(cat VERSION) --output-dir out --identity 'Developer ID: Example (TEST)'",
            ):
                with self.subTest(command=command):
                    _, out = _run(project, command)
                    self.assertEqual("deny", base._decision_of(out))
                    retry = _reason(out).split("\n", 1)[1]
                    self.assertEqual(command, shlex.split(retry)[-1])
                    self.assertEqual("", _run(project, retry)[1])
            for command in ("swift build; git push", "python3 macos/scripts/package-release.py --notarize p"):
                _, out = _run(project, command)
                retry = _reason(out).split("\n", 1)[1] if "agent_shell_run.py" in out else command
                _, refused = _run(project, retry)
                self.assertEqual("deny", base._decision_of(refused))
                self.assertIn("still open", _reason(refused))

    def test_wrapper_publication_parity(self):
        from claude_pretool_publication import open_run_publication_hold as hold
        for action in ("start", "run"):
            prefix = f"python3 scripts/agent_shell_run.py {action} --heavy --name check -- "
            for cmd, expected in (
                ("swift build", ""), ("git push", "publishes"), ("git tag build", "publishes"),
                ("gh release upload v1 app.zip", "publishes"),
                ("python3 macos/scripts/package-release.py --notarize=profile", "publishes"),
                ("python3 -u macos/scripts/package-release.py --not profile", "publishes"),
                ("xcrun notarytool submit app.zip", "publishes"),
                ("xcrun altool --upload-app -f app.ipa", "publishes"),
                ("git $action", "unreadable"), ("env -S opaque", "unreadable"),
            ):
                with self.subTest(action=action, cmd=cmd):
                    self.assertEqual(expected, hold(prefix + cmd))
                    if expected != "unreadable":
                        self.assertEqual(expected, hold(cmd))
                    wrapped = prefix + "/bin/zsh -c " + shlex.quote(cmd)
                    self.assertEqual(expected, hold(wrapped))
                    self.assertEqual(expected, hold(prefix + wrapped))
            for body in ("echo 'git push'", "printf '%s' 'a; git push'"):
                self.assertEqual("", hold(prefix + "sh -c " + shlex.quote(body)))
            for body in ("echo $(git push)", "echo ok; git 'pu'sh", "echo 'x'; git tag v1"):
                self.assertEqual("publishes", hold(prefix + "sh -c " + shlex.quote(body)))
            nested = prefix + "sh -c " + shlex.quote('bash -c "echo $body"')
            self.assertEqual("unreadable", hold(nested))
            self.assertEqual("unreadable", hold(prefix * 6 + "git push"))
            for payload in ('"echo $body"', '"echo $(cat file)"', "-- 'git push'", "'$cmd'"):
                self.assertTrue(hold(prefix + "bash -c " + payload), payload)

    def test_shell_run_wrapper_recursively_judges_wrapped_command(self) -> None:
        from claude_pretool_gate import publication_hold

        runner = ROOT / "scripts" / "agent_shell_run.py"
        with tempfile.TemporaryDirectory() as tmp:
            project = _project(Path(tmp))
            for command in (
                f"python3 {runner} start --project {project} --name probe -- echo ok",
                f"python3 {runner} run --project {project} --name probe -- echo ok",
                f"python3 {runner} stop --project {project} --id {'a' * 32}",
            ):
                with self.subTest(allowed=command):
                    self.assertEqual("", publication_hold(command), command)
                    _code, out = _run(project, command)
                    self.assertNotIn("still open", out, command)

            for command, expected in (
                (f"python3 {runner} start --project {project} --name pub -- git push", "publishes"),
                (f"python3 {runner} run --project {project} --name pub -- git push", "publishes"),
                (f"python3 {runner} start --project {project} --name pub -- eval \"$cmd\"", "unreadable"),
                (f"python3 {runner} start --project {project} --name pub -- env -S 'git push'", "unreadable"),
            ):
                with self.subTest(blocked=command):
                    self.assertEqual(expected, publication_hold(command), command)
                    code, out = _run(project, command)
                    self.assertEqual(0, code, command)
                    self.assertIn("still open", _reason(out), command)

            for unreadable in (
                f"python3 {runner} start --project {project} --name pub --unknown x -- echo ok",
                f"python3 {runner} start --project {project} --name pub --",
                f"python3 {runner} start --project {project} --name pub",
            ):
                with self.subTest(unreadable=unreadable):
                    self.assertEqual("unreadable", publication_hold(unreadable), unreadable)


if __name__ == "__main__":
    unittest.main()
