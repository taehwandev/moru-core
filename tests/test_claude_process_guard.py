"""Exercise the gate with inert payloads only. No commands are executed."""

import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import claude_pretool_gate as gate


class ProcessGuardTests(unittest.TestCase):
    def test_reserved_kill_targets_are_not_signal_options(self):
        from claude_process_guard import unsafe_termination

        for command in (
            "kill -9 -1", "kill -TERM -- -1", "kill 0", "kill -9 0",
            "kill -- -1", "kill -s TERM 4321 0", "kill -n 9 -- -1",
            "/bin/kill -1 -1", "sh -c 'kill -TERM 0'", "kill -9 -1>out",
            "kill +0", "kill -TERM -01", "kill -TERM 00",
        ):
            with self.subTest(command=command):
                self.assertTrue(unsafe_termination(command))
        for command in (
            "kill -TERM -4321", "kill -1 4321", "kill -l", "kill -l 0",
            "kill -0 4321", "kill -s 0 4321", "kill -- -4321",
        ):
            with self.subTest(command=command):
                self.assertFalse(unsafe_termination(command))

    def test_block_before_workflow_admission(self):
        for command in (
            'pkill -f "next build" -U $(id -u) -n 2>/dev/null; true',
            'env X=y /usr/bin/killall node',
            """/bin/zsh -lc 'cd src && /usr/bin/pkill -f node'""",
            'echo "$(pkill node)"',
            'echo "$(killall $(echo node))"',
            'pgrep node | xargs -n 1 /bin/kill -TERM',
            'lsof -ti tcp:3042 | xargs -I{} sh -c "kill {}"',
            "ps aux | awk '{print $2}' | xargs kill -9",
            '/bin/kill "$(/usr/sbin/lsof -ti tcp:3042)"',
            'kill `pgrep node`',
            'p=$(pgrep node); kill "$p"',
            'ps -A | while read pid; do kill "$pid"; done',
            'true\nkillall node',
            '2>/dev/null command pkill node',
            'killall>/dev/null node',
            'echo $(date); bash -c \'echo "$(pkill node)"\'',
            'kill -9 $(ps -eo pid | head -2)',
            'pgrep node | /usr/bin/xargs /usr/bin/pkill -P',
        ):
            payload = {"tool_name": "Bash", "tool_input": {"command": command}}
            with self.subTest(command=command), patch.object(gate, "_decide", return_value=0) as admitted, \
                    patch.object(gate, "_learn_block"), redirect_stdout(io.StringIO()) as out:
                gate.decide(payload)
                admitted.assert_not_called()
                result = json.loads(out.getvalue())["hookSpecificOutput"]
                self.assertEqual("deny", result["permissionDecision"])
                self.assertIn("agent_shell_run.py", result["permissionDecisionReason"])

    def test_preserve_normal_admission(self):
        from claude_process_guard import unsafe_termination
        for command in (
            'pgrep -f "next build" -U $(id -u) -n',
            'lsof -ti tcp:3042',
            'lsof -a -p 4321 -d cwd && ps -o pid,ppid,comm -p 4321',
            'kill -TERM 4321', '/bin/kill 4321', 'kill "$!"',
            'ps -o ppid -p 4321 && /bin/kill -s TERM 4321',
            'server & pid=$!; kill "$pid"',
            'python3 scripts/agent_shell_run.py stop job',
            'rg "pkill|killall" scripts', "echo 'kill $(pgrep node)'",
        ):
            with self.subTest(command=command):
                self.assertFalse(unsafe_termination(command))

    def test_single_pid_still_requires_existing_permissions(self):
        payload = {"tool_name": "Bash", "tool_input": {"command": "kill 4321"}}
        with patch.object(gate, "_decide", return_value=7) as admission:
            self.assertEqual(7, gate.decide(payload))
            admission.assert_called_once()

    def test_guard_error_does_not_skip_other_rules(self):
        payload = {"tool_name": "Bash", "tool_input": {"command": "kill 4321"}}
        with patch("claude_process_guard.unsafe_termination", side_effect=ValueError), \
                patch.object(gate, "_gate_internal_error") as warning, \
                patch.object(gate, "_decide", return_value=7):
            self.assertEqual(7, gate.decide(payload))
            warning.assert_called_once()
