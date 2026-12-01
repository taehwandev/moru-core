"""Inside the Moru app, delegated agents open as visible Labs: what the pre-tool gate refuses and lets through."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.moru_visible_workers import denial
from tests.test_claude_pretool_gate import STATE_HOME_ENV, _decide, _decision_of, _reason

MORU = {"MORU_SESSION_ID": "SESSION-1", "MORU_ADE_BIN": "/Apps/Moru.app/Contents/Helpers/moru-ade"}


def bash(command: str, background: bool = False) -> dict:
    return {"command": command, **({"run_in_background": True} if background else {})}


class VisibleWorkerRuleTests(unittest.TestCase):
    def test_hidden_agents_are_refused_inside_a_moru_session(self) -> None:
        for tool, tool_input in [
            ("Agent", {"prompt": "review"}),
            ("Task", {"prompt": "review"}),
            ("Bash", bash("nohup agy -p \"$(cat brief.md)\" --dangerously-skip-permissions > out.json 2>&1 &")),
            ("Bash", bash("(agy -p 'do it' &)")),
            ("Bash", bash("codex exec 'fix the test' > log 2>&1 &")),
            ("Bash", bash("setsid claude -p 'summarize' > /tmp/x")),
            ("Bash", bash("claude --print 'summarize'", background=True)),
            ("Bash", bash("bash -c \"nohup agy -p 'x' > o &\"")),
            ("Bash", bash("sh <<EOF\nnohup agy -p x > o &\nEOF")),
            ("Bash", bash("nohup agy -p \"$(cat brief.md)\" > out.json 2> err.log < /dev/null & echo $! > pid")),
        ]:
            with self.subTest(tool=tool, tool_input=tool_input):
                reason = denial(tool, tool_input, MORU)
                self.assertIsNotNone(reason)
                self.assertIn("agent_lab_worker.py start --runtime", reason)

    def test_foreground_and_unrelated_commands_run_as_asked(self) -> None:
        for tool, tool_input in [
            ("Bash", bash("agy -p 'one quick answer' --output-format json")),
            ("Bash", bash("codex exec 'check'")),
            ("Bash", bash("npm test &")),
            ("Bash", bash("git log --oneline && echo done")),
            ("Bash", bash("swift test", background=True)),
            ("Bash", bash("python3 -c \"print('nohup agy -p hi > o &')\"")),
            ("Bash", bash("grep -n 'codex exec' notes.md &")),
            ("Bash", bash("echo \"run: claude -p x &\" >> log")),
            ("Bash", bash("python3 - <<'EOF'\ncase = 'nohup agy -p x &'\nEOF\n")),
            ("Bash", bash("cat > notes.md <<EOF\nnohup codex exec fix &\nEOF")),
            ("Read", {"file_path": "/tmp/a"}),
        ]:
            with self.subTest(tool=tool, tool_input=tool_input):
                self.assertIsNone(denial(tool, tool_input, MORU))

    def test_negative_controls_outside_moru_or_when_the_user_lifts_the_rule(self) -> None:
        hidden = ("Agent", {"prompt": "review"})
        self.assertIsNone(denial(*hidden, {}), "a terminal outside the Moru app")
        self.assertIsNone(denial(*hidden, {"MORU_SESSION_ID": "S"}), "no moru-ade: no Lab to open")
        self.assertIsNone(denial(*hidden, {**MORU, "MORU_ALLOW_BACKGROUND_AGENTS": "1"}), "user asked for hidden")
        self.assertIsNotNone(denial(*hidden, {**MORU, "MORU_ALLOW_BACKGROUND_AGENTS": "0"}))


class VisibleWorkerGateTests(unittest.TestCase):
    def test_the_gate_refuses_a_subagent_in_a_moru_session_and_not_elsewhere(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            payload = {"tool_name": "Agent", "cwd": tmp, "session_id": "vw", "tool_input": {"prompt": "x"}}
            base = {"MORU_PRETOOL_RUNTIME": "claude", STATE_HOME_ENV: str(Path(tmp) / "state"),
                    "MORU_ALLOW_BACKGROUND_AGENTS": ""}
            with patch.dict(os.environ, {**base, **MORU}, clear=False):
                code, out = _decide(payload)
            self.assertEqual(0, code)
            self.assertEqual("deny", _decision_of(out))
            self.assertIn("visible Lab", _reason(out))
            outside = {**base, "MORU_SESSION_ID": "", "MORU_ADE_BIN": ""}
            with patch.dict(os.environ, outside, clear=False):
                _, plain = _decide(payload)
            self.assertNotEqual("deny", _decision_of(plain), "outside the app the gate decides as before")


if __name__ == "__main__":
    unittest.main()
