"""Shared admission through real hook envelopes, without executing build commands."""
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import claude_pretool_gate as gate
import agy_hook_adapter as agy

INCIDENT = ('(cd .moru/nature/before && node --test --test-concurrency=2 '
            '--experimental-strip-types $F > log 2>&1); for f in a b; do node --test "$f"; done')


class BuildGuardTests(unittest.TestCase):
    def answer(self, command, runtime="claude", decision=None):
        payload = {"tool_name": "Bash", "tool_input": {"command": command, "timeout": 9000}}
        with patch.dict(os.environ, MORU_PRETOOL_RUNTIME=runtime, MORU_SHELL_RUN_DIR=""), \
                patch.object(gate, "_decide", side_effect=lambda p: gate._emit(decision)) as original, \
                patch.object(gate, "_learn_block"), redirect_stdout(io.StringIO()) as out:
            gate.decide(payload)
            if original.called:
                self.assertEqual(command, original.call_args.args[0]["tool_input"]["command"])
            return json.loads(out.getvalue() or "{}").get("hookSpecificOutput", {})

    def retry(self, command, runtime="claude"):
        answer = self.answer(command, runtime)
        self.assertEqual("deny", answer.get("permissionDecision"))
        self.assertNotIn("updatedInput", answer)
        return answer["permissionDecisionReason"].split("\n", 1)[1]

    def test_heredoc_bodies_are_data_unless_a_shell_reads_them(self):
        from agent_build_guard import shell_kind

        for command, kind in (
            ("python3 - <<'E'\n# it's data\nE\necho ok", None),
            ("cat > note <<'E'\nnpm test\nE", None),
            ("cat > note <<E\nit's npm test\nE", None),
            ("cat <<'E'\nit's\nE\nnpm test", "suite"),
            ("bash <<'E'\nnpm test\nE", "suite"),
            ("cat <<'E' | sh -s\nnpm test\nE", "suite"),
            ("cat <<E\n$(npm test)\nE", "suite"),
            ("cat <<'E'\nnpm test", "suite"),
            ("# <<'E'\nnpm test\nE", "suite"),
        ):
            with self.subTest(command=command):
                self.assertEqual(kind, shell_kind(command))

    def test_runtime(self):
        command = "node --test a.ts; echo requires-approval"
        for runtime in ("codex", "claude"):
            with self.subTest(runtime=runtime):
                retry = self.retry(command, runtime)
                self.assertEqual(command, shlex.split(retry)[-1])
                self.assertFalse(self.answer(retry, runtime))

    def test_agy_no_overwrite(self):
        with patch.object(agy, "record_process_session"), patch.dict(os.environ, MORU_SHELL_RUN_DIR=""):
            result = agy.pre_tool({"toolCall": {"name": "run_command", "args": {"CommandLine": INCIDENT}},
                                   "workspacePaths": [tempfile.gettempdir()]})
        self.assertEqual("deny", result["decision"])
        self.assertNotIn("overwrite", result)

    def test_queue_outlives_tool_timeout(self):
        answer = self.answer(INCIDENT, "grok")
        reason = answer["permissionDecisionReason"]
        self.assertIn("status.json", reason)
        self.assertIn("output.log", reason)
        self.assertEqual("start", shlex.split(self.retry(INCIDENT))[2])
        self.assertEqual("run", shlex.split(self.retry("node --test a.ts"))[2])

    def test_unity(self):
        from agent_build_guard import shell_kind
        from agent_build_queue import lane
        for cmd in ("'/Unity Hub/Unity.app/Contents/MacOS/Unity' -batchmode -quit -projectPath .",
                    "Unity -batchMode -buildTarget Android -executeMethod Build.Android",
                    "il2cpp --convert-to-cpp --platform=Android"):
            with self.subTest(cmd=cmd):
                self.assertEqual("build", lane(shlex.split(cmd), False))
                self.assertEqual("build", shell_kind(cmd))
        self.assertIsNone(shell_kind("Unity -projectPath ."))

    def test_limits(self):
        from agent_build_guard import shell_kind
        for command in (INCIDENT, "node --test $F", "node --test *.ts", "node --test a.ts b.ts",
                        "node --test a.ts; node --test b.ts", "for f in a b; do node --test a.ts; done",
                        "env X=y bash -lc 'cd dir && node --test a.ts b.ts | tee log'",
                        "python3 -m unittest $F", "swift test", "./gradlew testDebug"):
            self.assertEqual("suite", shell_kind(command), command)
        for command in ("node --test a.ts >log 2>&1", "python3 -m unittest tests.one",
                        "cd src && node --test a.js | cat", "pytest test_one.py"):
            self.assertEqual("single", shell_kind(command), command)
        for command in ('echo "$(swift build)"', "swift build", "env A=b next build", "2>out ./gradlew assemble", "make"):
            self.assertEqual("build", shell_kind(command), command)
        for command in ("git diff", "diff a b", "node --version", "node --check a.js",
                        'bash -nc "swift build"', "bash -n test.sh", "python3 -m py_compile x.py", "next dev", "npm run dev",
                        "echo 'swift build'", "test -d foo", "node server.js --test"):
            self.assertFalse(self.answer(command), command)

    def test_publication_policy_sees_through_fallback(self):
        from claude_pretool_publication import publication_hold
        for command, expected in (("swift build", ""), ("swift build; git push", "publishes")):
            wrapped = self.answer(command, "grok")["permissionDecisionReason"].splitlines()[1]
            self.assertEqual(expected, publication_hold(wrapped))

    @patch.object(sys, "path", [str(Path(__file__).resolve().parent), *sys.path])
    def test_checkout_verdicts_with_destructive_approval(self):
        from test_claude_pretool_gate import (
            STATE_HOME_ENV, _decide, _opt_in_project, _require_linked_worktree, _write_preflight,
        )

        for linked in (True, False):
            with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                STATE_HOME_ENV: tmp, "MORU_PRETOOL_RUNTIME": "claude", "MORU_SHELL_RUN_DIR": "",
            }):
                project = _opt_in_project(Path(tmp))
                (project / ".gitignore").write_text(".moru/\n")
                _write_preflight(project, "fixture")
                _require_linked_worktree(project, linked=linked)
                evidence = next(project.glob(".moru/runs/*/preflight.json"))
                record = json.loads(evidence.read_text())
                record["route"]["request_classification"] = {"intent_envelope": {
                    "authority": "envelope", "effective_effect": "destructive",
                    "schema_valid": True, "failures": [],
                }}
                evidence.write_text(json.dumps(record))

                def verdict(command):
                    _, out = _decide({"tool_name": "Bash", "cwd": str(project),
                                      "session_id": "fixture", "tool_input": {"command": command}})
                    return json.loads(out or "{}").get("hookSpecificOutput", {})

                commands = [INCIDENT]
                if linked:
                    commands.append("git push --force origin main; swift build")
                for command in commands:
                    with self.subTest(linked=linked, command=command):
                        result = verdict(command)
                        self.assertEqual("deny", result.get("permissionDecision"))
                        self.assertIn("agent_shell_run.py", result["permissionDecisionReason"])
                routine = "git branch topic"
                self.assertEqual("allow", verdict(routine)["permissionDecision"])
                # Force only the classifier overlap, keeping the real Git approval path.
                with patch("agent_build_guard.shell_kind", return_value="build"), self.subTest(linked=linked):
                    self.assertEqual("deny", verdict(routine)["permissionDecision"])

    def test_permissions(self):
        denial = {"permissionDecision": "deny", "permissionDecisionReason": "original"}
        self.assertEqual("original", self.answer("swift build", decision=denial)["permissionDecisionReason"])
        for decision in ("allow", "ask"):
            actual = self.answer("swift build", decision={"permissionDecision": decision})
            self.assertEqual("deny", actual["permissionDecision"])
            self.assertNotIn("updatedInput", actual)
        for command in ("node --version", self.retry("swift build")):
            actual = self.answer(command, decision={"permissionDecision": "allow"})
            self.assertEqual("allow", actual["permissionDecision"])
        fallback = self.answer("swift build", "grok")
        self.assertEqual("deny", fallback["permissionDecision"])
        self.assertEqual("swift build", shlex.split(fallback["permissionDecisionReason"].splitlines()[1])[-1])
        self.assertEqual("deny", self.answer("swift build; kill -9 0")["permissionDecision"])
        with patch("agent_build_guard.replacement", side_effect=ValueError):
            self.assertEqual("deny", self.answer("swift build", decision={"permissionDecision": "deny"})
                             ["permissionDecision"])

    def test_incident_waits_before_launch(self):
        import agent_shell_run as runner
        from argparse import Namespace
        command = shlex.split(self.retry(INCIDENT))
        with tempfile.TemporaryDirectory() as home, patch.object(runner, "admission") as queue, \
                patch.object(runner, "_launch") as launch, patch.object(runner.memory, "limit_bytes") as limit:
            args = Namespace(command=command[command.index("--") + 1:], project=Path(home))
            queue.return_value.__enter__.return_value = None
            runner.execute(args, Path(home, "status.json"), None)
            limit.assert_called_once_with(test=True)
            self.assertFalse(queue.call_args.kwargs["check"])
            launch.assert_not_called()

    def test_memory_without_signalling(self):
        import agent_shell_run as runner
        from argparse import Namespace

        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, MORU_BUILD_MEMORY_MIB="1"), \
                patch.object(runner.memory.sys, "platform", "darwin"), patch.object(runner, "admission") as queue, \
                patch.object(runner.subprocess, "Popen") as launch, patch.object(runner.os, "getpgid", return_value=42), \
                patch.object(runner.memory, "SAMPLE_SECONDS", 0), patch.object(runner, "_terminate_group") as stop, \
                patch.object(runner.memory, "sample_group", return_value={
                    "footprintBytes": 2 << 20, "largestPid": 42, "largestBytes": 2 << 20}):
            child = launch.return_value
            child.pid = 42
            child.wait.side_effect = subprocess.TimeoutExpired("fixture", 1)
            child.poll.return_value = None
            args = Namespace(command=["sh", "-c", "node --test a.ts"], project=Path(home),
                             name="fixture", timeout=5, heavy=True, quota_exit_code=None)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(137, runner.run(args))
            queue.assert_not_called()
            stop.assert_called_once_with(child, 42)

    def test_nested_and_siblings(self):
        from agent_build_guard import replacement
        with patch.dict(os.environ, MORU_SHELL_RUN_DIR="owned"):
            self.assertIsNone(replacement({}, INCIDENT, "claude"))
        text = "python3 scripts/agent_shell_run.py run --name check -- swift build"
        self.assertFalse(self.answer(text))
        self.retry(text + "; next build")

    def test_single_foreground(self):
        with tempfile.TemporaryDirectory() as home:
            Path(home, "src").mkdir()
            Path(home, "src/a.js").write_text("console.log('passed-fixture')")
            command = "cd src && node --test a.js > log 2>&1 && echo ok; echo err >&2; exit 7"
            wrapped = self.retry(command)
            result = subprocess.run(shlex.split(wrapped), cwd=home, env=dict(os.environ, HOME=home),
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual((7, "ok\n", "err\n"), (result.returncode, result.stdout, result.stderr))
            self.assertIn("passed-fixture", Path(home, "src/log").read_text())
            self.assertFalse(Path(home, ".moru/build-queue").exists())
