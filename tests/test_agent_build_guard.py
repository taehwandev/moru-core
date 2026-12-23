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

    def test_runtime(self):
        for runtime in ("claude", "codex"):
            answer = self.answer(INCIDENT, runtime)
            self.assertEqual("allow" if runtime == "codex" else None, answer.get("permissionDecision"))
            updated = answer["updatedInput"]
            if runtime == "claude":
                self.assertEqual(9000, updated["timeout"])
            self.assertEqual(INCIDENT, shlex.split(updated["command"])[-1])
            self.assertFalse(self.answer(updated["command"], runtime))
        with patch.object(agy, "record_process_session"), patch.dict(os.environ, MORU_SHELL_RUN_DIR=""):
            result = agy.pre_tool({"toolCall": {"name": "run_command", "args": {"CommandLine": INCIDENT}},
                                   "workspacePaths": [tempfile.gettempdir()]})
        self.assertEqual("allow", result["decision"])
        self.assertEqual(INCIDENT, shlex.split(result["overwrite"]["CommandLine"])[-1])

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

    def test_permissions(self):
        for decision in ("deny", "ask"):
            actual = self.answer("swift build", decision={"permissionDecision": decision})
            self.assertEqual(decision, actual["permissionDecision"])
            self.assertEqual(decision == "ask", "updatedInput" in actual)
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
        command = shlex.split(self.answer(INCIDENT)["updatedInput"]["command"])
        args = Namespace(command=command[command.index("--") + 1:])
        with tempfile.TemporaryDirectory() as home, patch.object(runner, "admission") as queue, \
                patch.object(runner, "_launch") as launch, patch.object(runner.memory, "limit_bytes") as limit:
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
        self.assertIn("updatedInput", self.answer(text + "; next build"))

    def test_single_foreground(self):
        with tempfile.TemporaryDirectory() as home:
            Path(home, "src").mkdir()
            Path(home, "src/a.js").write_text("console.log('passed-fixture')")
            command = "cd src && node --test a.js > log 2>&1 && echo ok; echo err >&2; exit 7"
            wrapped = self.answer(command)["updatedInput"]["command"]
            result = subprocess.run(shlex.split(wrapped), cwd=home, env=dict(os.environ, HOME=home),
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual((7, "ok\n", "err\n"), (result.returncode, result.stdout, result.stderr))
            self.assertIn("passed-fixture", Path(home, "src/log").read_text())
            self.assertFalse(Path(home, ".moru/build-queue").exists())
