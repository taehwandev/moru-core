"""Inside the Moru app, delegated agents open as visible agent terminals: what the pre-tool gate refuses and lets through."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.moru_visible_workers import NativeProbe, denial
from tests.test_claude_pretool_gate import STATE_HOME_ENV, _decide, _decision_of, _reason

MORU = {"MORU_SESSION_ID": "SESSION-1", "MORU_ADE_BIN": "/Apps/Moru.app/Contents/Helpers/moru-ade"}


def bash(command: str, background: bool = False) -> dict:
    return {"command": command, **({"run_in_background": True} if background else {})}


class VisibleWorkerRuleTests(unittest.TestCase):
    def test_hq_stdin_brief_and_process_listing_are_data(self):
        env = {**MORU, "MORU_HARNESS_MODE": "injected"}
        script = Path(__file__).resolve().parents[1] / "scripts/agent_sub_run.py"
        command = f"python3 {script} start --brief-file - <<'EOF'\nVerify the nohup claude -p 'probe' & case\nEOF"
        self.assertIsNone(denial("Bash", bash(command), env))
        self.assertIsNone(denial("Bash", bash('ps aux | grep -E "codex exec .*|agy -p|sh"'), env))
        self.assertIn("Moru launcher", denial("Bash", bash(command + "\nnohup claude -p 'probe' &"), env))
        self.assertIn("Moru launcher", denial("Bash", bash("sh <<'EOF'\nnohup claude -p 'probe' &\nEOF"), env))
        self.assertIn("tool hooks inherit it", denial(
            "Bash", bash("MORU_ALLOW_BACKGROUND_AGENTS=1 nohup claude -p 'probe' &"), MORU,
        ))

    def test_rust_direct_decision_and_compatibility_decline_both_guard_launches(self) -> None:
        env = {"MORU_HARNESS_MODE": "injected"}
        with patch.object(NativeProbe, "request", side_effect=[{"raw": True}, None]) as native:
            for _ in range(2):
                self.assertIn("Moru launcher", denial("Bash", bash("grok -p 'check'"), env))
        self.assertEqual(2, native.call_count)
        self.assertEqual(
            ("--completion-probe", "managed-worker-raw-cli", {"command": "grok -p ''"}),
            native.call_args.args,
        )

    def test_managed_workers_require_moru_at_each_nested_shell_boundary(self) -> None:
        runtimes = ("claude", "codex", "agy", "grok")
        with tempfile.TemporaryDirectory() as folder:
            cwd = Path(folder)
            script = cwd / "nested.sh"
            for parent in runtimes:
                env = {"MORU_HARNESS_MODE": "injected", "MORU_PRETOOL_RUNTIME": parent}
                for child in runtimes:
                    with self.subTest(parent=parent, child=child):
                        args = "exec 'check'" if child == "codex" else "-p 'check'"
                        raw = f"{child} {args}"
                        wrapped = f"moru {child} --harness -- {args}"
                        self.assertIn("Moru launcher", denial("Bash", bash(raw), env, cwd))
                        self.assertIn("Moru launcher", denial("Bash", bash(f"cd . && env X=1 /bin/{raw}"), env, cwd))
                        self.assertIsNone(denial("Bash", bash(wrapped), env, cwd))
                        self.assertIsNone(denial("Bash", bash(f"{child} --version"), env, cwd))
                        self.assertIsNone(denial("Bash", bash(f"echo '{child} -p check'"), env, cwd))
                        script.write_text(raw + "\n")
                        self.assertIn("Moru launcher", denial("Bash", bash("sh nested.sh"), env, cwd))
                        script.write_text(wrapped + "\n")
                        self.assertIsNone(denial("Bash", bash("sh nested.sh"), env, cwd))

    def test_hidden_agents_are_refused_inside_a_moru_session(self) -> None:
        for tool, tool_input in [
            ("Agent", {"prompt": "review"}),
            ("Task", {"prompt": "review"}),
            ("Bash", bash("nohup agy -p \"$(cat brief.md)\" --dangerously-skip-permissions > out.json 2>&1 &")),
            ("Bash", bash("(agy -p 'do it' &)")),
            ("Bash", bash("codex exec 'fix the test' > log 2>&1 &")),
            ("Bash", bash("timeout 2700 grok -m grok-4.7 --always-approve -p \"$P\" > log &")),
            ("Bash", bash("grok --prompt-file brief.md", background=True)),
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
            ("Bash", bash("grok --version &")),
            ("Bash", bash("npm test &")),
            ("Bash", bash("git log --oneline && echo done")),
            ("Bash", bash("swift test", background=True)),
            ("Bash", bash("python3 -c \"print('nohup agy -p hi > o &')\"")),
            ("Bash", bash("grep -n 'codex exec' notes.md &")),
            ("Bash", bash("echo \"run: claude -p x &\" >> log")),
            ("Bash", bash("python3 - <<'EOF'\ncase = 'nohup agy -p x &'\nEOF\n")),
            ("Bash", bash("cat > notes.md <<EOF\nnohup codex exec fix &\nEOF")),
            ("Read", {"file_path": "/tmp/a"}),
            ("wait_agent", {"targets": ["a"]}),
            ("close_agent", {"target": "a"}),
            ("list_agents", {}),
            ("browser_subagent", {"Task": "open the page"}),
        ]:
            with self.subTest(tool=tool, tool_input=tool_input):
                self.assertIsNone(denial(tool, tool_input, MORU))

    def test_a_backgrounded_script_that_runs_an_agent_cli_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "neon-write.sh").write_text("#!/bin/zsh\ncd notes || exit 1\nagy -p \"$(cat \"$1\")\" --model m > \"$2\" 2>&1\n")
            (root / "run.sh").write_text("case $1 in\n  sol) timeout 60 codex exec -m sol \"$P\" ;;\nesac\n")
            (root / "build.sh").write_text("#!/bin/sh\nnpm test\necho 'agy -p is only mentioned here'\n")
            for command, background in [
                ("zsh neon-write.sh prompt.txt out.log", True),
                (f"zsh {root / 'neon-write.sh'} prompt.txt out.log", True),
                ("./run.sh sol", True),
                ("bash run.sh sol > log 2>&1 &", False),
                ("nohup ./run.sh sol > log 2>&1 &", False),
                ("cd /tmp && timeout 60 ./run.sh sol", True),
            ]:
                with self.subTest(command=command):
                    reason = denial("Bash", bash(command, background), MORU, root)
                    self.assertIsNotNone(reason)
                    self.assertIn("script that runs an agent CLI", reason)
            for command, background in [
                ("zsh neon-write.sh prompt.txt out.log", False),
                ("./build.sh", True),
                ("zsh missing.sh", True),
                ("cat run.sh &", False),
                ("chmod +x run.sh && ls", True),
            ]:
                with self.subTest(command=command):
                    self.assertIsNone(denial("Bash", bash(command, background), MORU, root))
            self.assertIsNone(denial("Bash", bash("zsh neon-write.sh p o", True), {}, root), "outside the Moru app")

    def test_native_subagent_tools_of_every_runtime_are_refused_only_inside_moru(self) -> None:
        for tool, tool_input in [
            ("Workflow", {"script": "export const meta = {}"}),
            ("spawn_agent", {"message": "fix it", "agent_type": "worker"}),
            ("resume_agent", {"id": "a"}),
            ("followup_task", {"target": "a", "message": "next"}),
            ("send_input", {"id": "a", "message": "next"}),
            ("invoke_subagent", {"TypeName": "self", "Prompt": "fix it"}),
            ("run_subagent", {"Prompt": "fix it"}),
        ]:
            with self.subTest(tool=tool):
                reason = denial(tool, tool_input, MORU)
                self.assertIsNotNone(reason)
                self.assertIn("agent_lab_worker.py start --runtime", reason)
                self.assertIsNone(denial(tool, tool_input, {}), "a terminal outside the Moru app")
                self.assertIsNone(denial(tool, tool_input, {**MORU, "MORU_ALLOW_BACKGROUND_AGENTS": "1"}))

    def test_agy_builtin_capability_subagents_stay_allowed_inside_moru(self) -> None:
        for tool, tool_input in [
            ("invoke_subagent", {"TypeName": "browser", "Role": "Store Console", "Prompt": "open console"}),
            ("invoke_subagent", {"TypeName": "Browser", "Prompt": "open console"}),
            ("invoke_subagent", {"type_name": "browser", "Prompt": "open console"}),
            ("invoke_subagent", {"TypeName": "image-generator", "Prompt": "draw icon"}),
            ("run_subagent", {"TypeName": "browser", "Prompt": "open console"}),
        ]:
            with self.subTest(tool=tool, tool_input=tool_input):
                self.assertIsNone(denial(tool, tool_input, MORU))
        # Negative controls: coding/research subagents remain refused inside Moru.
        for bad_type in ("self", "research", "custom-coder", ""):
            with self.subTest(bad_type=bad_type):
                self.assertIsNotNone(denial("invoke_subagent", {"TypeName": bad_type, "Prompt": "fix it"}, MORU))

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
            self.assertIn("tracked background worker", _reason(out))
            self.assertIn("agent_lab_worker.py start --runtime", _reason(out))
            outside = {**base, "MORU_SESSION_ID": "", "MORU_ADE_BIN": ""}
            with patch.dict(os.environ, outside, clear=False):
                _, plain = _decide(payload)
            self.assertNotEqual("deny", _decision_of(plain), "outside the app the gate decides as before")

    def test_the_codex_gate_refuses_spawn_agent_in_a_moru_session_and_not_elsewhere(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            payload = {"tool_name": "spawn_agent", "cwd": tmp, "session_id": "vw-codex",
                       "tool_input": {"message": "x"}, "hook_event_name": "PreToolUse"}
            base = {"MORU_PRETOOL_RUNTIME": "codex", STATE_HOME_ENV: str(Path(tmp) / "state"),
                    "MORU_ALLOW_BACKGROUND_AGENTS": ""}
            with patch.dict(os.environ, {**base, **MORU}, clear=False):
                _, out = _decide(payload)
            self.assertEqual("deny", _decision_of(out))
            self.assertIn("A spawn_agent subagent", _reason(out))
            for env in ({**base, "MORU_SESSION_ID": "", "MORU_ADE_BIN": ""},
                        {**base, **MORU, "MORU_ALLOW_BACKGROUND_AGENTS": "1"}):
                with patch.dict(os.environ, env, clear=False):
                    _, plain = _decide(payload)
                self.assertNotEqual("deny", _decision_of(plain))


    def test_the_claude_hook_matcher_sends_subagent_tools_to_the_gate(self) -> None:
        from scripts.support.claude_setup import _PRETOOL_GATE_MATCHER

        tools = _PRETOOL_GATE_MATCHER.split("|")
        for tool in ("Agent", "Task", "Workflow", "Bash", "Edit"):
            self.assertIn(tool, tools)

    def test_task_and_workflow_are_refused_in_a_moru_session_and_allowed_outside(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = {"MORU_PRETOOL_RUNTIME": "claude", STATE_HOME_ENV: str(Path(tmp) / "state"),
                    "MORU_ALLOW_BACKGROUND_AGENTS": ""}
            for tool in ("Task", "Workflow"):
                payload = {"tool_name": tool, "cwd": tmp, "session_id": f"vw-{tool}", "tool_input": {"prompt": "x"}}
                with patch.dict(os.environ, {**base, **MORU}, clear=False):
                    _, out = _decide(payload)
                self.assertEqual("deny", _decision_of(out), tool)
                with patch.dict(os.environ, {**base, "MORU_SESSION_ID": "", "MORU_ADE_BIN": ""}, clear=False):
                    _, plain = _decide(payload)
                self.assertNotEqual("deny", _decision_of(plain), tool)


    def test_tracked_background_worker_commands_are_allowed_and_untracked_hidden_runs_stay_refused(self) -> None:
        for command, bg in [
            ("python3 scripts/agent_lab_worker.py start --runtime claude --prompt-file -", False),
            ("python3 scripts/agent_lab_worker.py start --runtime claude --prompt-file brief.md", True),
            ("moru-hook worker start --runtime claude --prompt-file brief.md", True),
            ("python3 scripts/agent_lab_worker.py wait --run bgw-123456789abc", True),
            ("python3 scripts/agent_sub_run.py --project /tmp/repo start --for leadreq-1 --runtime claude --brief-file -", False),
        ]:
            with self.subTest(allowed=command, bg=bg):
                self.assertIsNone(denial("Bash", bash(command, background=bg), MORU))
        # Negative controls: untracked hidden runs are still refused.
        for tool, tool_input in [
            ("Agent", {"prompt": "hidden"}),
            ("Bash", bash("nohup agy -p 'hidden' > out.log 2>&1 &")),
            ("Bash", bash("claude -p 'hidden'", background=True)),
        ]:
            with self.subTest(refused=tool, tool_input=tool_input):
                reason = denial(tool, tool_input, MORU)
                self.assertIsNotNone(reason)
                self.assertIn("tracked background worker", reason)


if __name__ == "__main__":
    unittest.main()
