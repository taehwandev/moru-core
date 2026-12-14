"""An HQ project leader delegates: what the pre-tool gate refuses and lets through for its session."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import agy_hook_adapter  # noqa: E402
from moru_project_leader import LEADER_REFUSAL, denial  # noqa: E402
from tests.test_claude_pretool_gate import _decide, _decision_of, _reason  # noqa: E402

LEADER = "leader-session-1"
SUB_RUN = f"python3 {ROOT}/scripts/agent_sub_run.py --project {{project}}"
HOOK = f"python3 {ROOT}/scripts/agent-hook.py"


def bash(command: str) -> dict:
    return {"command": command}


class ProjectLeaderRuleTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.project = Path(self._tmp.name).resolve() / "proj"
        (self.project / "src").mkdir(parents=True)
        self.owner({"schema": 1, "kind": "leader", "state": "running", "runtime": "claude", "sessionId": LEADER})

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def owner(self, data: dict) -> None:
        hq = self.project / ".moru" / "hq"
        hq.mkdir(parents=True, exist_ok=True)
        (hq / "owner.json").write_text(json.dumps(data), encoding="utf-8")

    def verdict(self, tool: str, tool_input: dict, session: str = LEADER, cwd: Path | None = None) -> str | None:
        return denial(tool, tool_input, {"MORU_SESSION_ID": session}, cwd or self.project)

    def test_a_leader_cannot_edit_commit_build_or_delete(self) -> None:
        cli = SUB_RUN.format(project=self.project)
        for tool, tool_input in [
            ("Edit", {"file_path": str(self.project / "src" / "a.kt"), "old_string": "a", "new_string": "b"}),
            ("Write", {"file_path": str(self.project / "notes.md"), "content": "x"}),
            ("MultiEdit", {"file_path": str(self.project / "src" / "a.kt"), "edits": []}),
            ("NotebookEdit", {"notebook_path": str(self.project / "n.ipynb")}),
            ("apply_patch", {"command": "*** Begin Patch"}),
            ("Bash", bash("git commit -m 'fix'")),
            ("Bash", bash("git push origin main")),
            ("Bash", bash("git checkout -b fix/x")),
            ("Bash", bash("./gradlew assembleDebug")),
            ("Bash", bash("swift build")),
            ("Bash", bash("npm test")),
            ("Bash", bash("python3 -m pytest tests")),
            ("Bash", bash("rm -rf build")),
            ("Bash", bash("mv a.kt b.kt")),
            ("Bash", bash("echo done > notes.md")),
            ("Bash", bash("npm install left-pad")),
            ("Bash", bash("kill 1234")),
            ("Bash", bash("for i in $(seq 1 30); do rm /x; sleep 10; done")),
            ("Bash", bash("for i in $(rm /x); do sleep 10; done")),
            ("Bash", bash("for PATH in /x; do ls; done")),
            ("Bash", bash('f=$(ls x.jsonl); tail "$f" > /tmp/leader-write')),
            ("Bash", bash("awk '{system($1)}'")),
            ("Bash", bash("python3 -c 'import sys;exec(sys.stdin.read())'")),
            ("Bash", bash("blender --version --python render.py")),
            ("Monitor", bash("while true; do echo x > out; sleep 1; done")),
            ("Monitor", bash(f"{cli} stop --run hqrun-1")),
            ("Bash", bash(f"git status && rm src/a.kt")),
            ("Bash", bash(f"{cli} inbox-done leadreq-1 > out.txt")),
            ("Bash", bash("sh <<'EOF'\nrm -rf src\nEOF")),
            ("Bash", bash("$CLI start --for leadreq-1 --runtime claude --brief-file -")),
        ]:
            with self.subTest(tool=tool, tool_input=tool_input):
                self.assertEqual(LEADER_REFUSAL, self.verdict(tool, tool_input))

    def test_a_leader_reads_and_delegates(self) -> None:
        cli = SUB_RUN.format(project=self.project)
        for command in [
            "git status",
            "git log --oneline -5",
            "git diff HEAD~1",
            "cat README.md | head -20",
            "rg TODO src",
            "agy --help 2>&1 | head -40",
            "blender --version",
            f"python3 {ROOT}/scripts/agent_sub_run.py start --help",
            "ls -la /d; lsof +D /d 2>/dev/null | awk '{print $1}' | head",
            'f=$(ls x.jsonl); tail -n 6 "$f" | cut -c1-700',
            'ps aux | grep -E "codex exec .*|agy -p"',
            "for i in $(seq 1 30); do [ -d /x ] && break; sleep 10; done; ls -la /x",
            f"{cli} inbox",
            f"{cli} start --for leadreq-1 --runtime claude --brief-file - <<'EOF'\nFix the crash; report how you checked.\nEOF",
            f"{cli} followup --run hqrun-1 --brief-file - <<'EOF'\nNow verify it on the emulator.\nEOF",
            f"echo 'verify it' | {cli} followup --run hqrun-1 --brief-file -",
            f"{cli} wait --for leadreq-1",
            f"{cli} wait --run hqrun-1",
            f"{cli} stop --run hqrun-1 --shell-run {'a' * 32}",
            f"{cli} inbox-done leadreq-1 --summary-file - < /dev/null",
            f"{HOOK} finish --project {self.project}",
            '"$MORU_ADE_BIN" session list --project p-1',
        ]:
            with self.subTest(command=command):
                self.assertIsNone(self.verdict("Bash", bash(command)))
        self.assertIsNone(self.verdict("Read", {"file_path": str(self.project / "README.md")}))
        self.assertIsNone(self.verdict("Monitor", bash("while true; do ls /x; sleep 10; done")))

    def test_only_the_running_leader_session_is_restricted(self) -> None:
        edit = {"file_path": str(self.project / "src" / "a.kt"), "old_string": "a", "new_string": "b"}
        self.assertIsNone(self.verdict("Edit", edit, session="sub-run-session"), "a sub run edits")
        self.assertIsNone(denial("Edit", edit, {}, self.project), "a session outside the Moru app")
        self.assertIsNotNone(self.verdict("Bash", bash("git commit -m x"), cwd=self.project / "src"), "a subfolder")
        for owner in [
            {"schema": 1, "kind": "leader", "state": "stopped", "sessionId": LEADER},
            {"schema": 1, "kind": "owner", "state": "running", "sessionId": LEADER},
            {"schema": 2, "kind": "leader", "state": "running", "sessionId": LEADER},
        ]:
            with self.subTest(owner=owner):
                self.owner(owner)
                self.assertIsNone(self.verdict("Edit", edit))
        (self.project / ".moru" / "hq" / "owner.json").unlink()
        self.assertIsNone(self.verdict("Edit", edit), "no owner.json: no leader")

    def test_a_symlinked_owner_file_names_no_leader(self) -> None:
        real = Path(self._tmp.name) / "owner.json"
        real.write_text(json.dumps({"schema": 1, "kind": "leader", "state": "running", "sessionId": LEADER}), "utf-8")
        target = self.project / ".moru" / "hq" / "owner.json"
        target.unlink()
        target.symlink_to(real)
        self.assertIsNone(self.verdict("Edit", {"file_path": str(self.project / "a")}))

    def test_the_pre_tool_gate_and_the_agy_adapter_enforce_it(self) -> None:
        payload = {"tool_name": "Bash", "cwd": str(self.project), "session_id": "s",
                   "tool_input": {"command": "git commit -m x"}, "hook_event_name": "PreToolUse"}
        with patch.dict(os.environ, {"MORU_SESSION_ID": LEADER}):
            _code, out = _decide(payload)
            self.assertEqual("deny", _decision_of(out))
            self.assertIn(LEADER_REFUSAL, _reason(out))
            _code, out = _decide({**payload, "tool_name": "apply_patch", "tool_input": {"command": "*** Begin Patch"}})
            self.assertEqual("deny", _decision_of(out))
            call = {"conversationId": "c1", "workspacePaths": [str(self.project)],
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf src"}}}
            with patch.object(agy_hook_adapter, "run_script", side_effect=AssertionError("refused before the gate")):
                self.assertEqual({"decision": "deny", "reason": LEADER_REFUSAL}, agy_hook_adapter.pre_tool(call))

    def test_the_grok_adapter_enforces_it_without_strict_mode(self) -> None:
        import grok_hook_adapter

        payload = {"hook_event_name": "PreToolUse", "session_id": "grok-1", "cwd": str(self.project),
                   "workspaceRoot": str(self.project), "toolName": "write", "toolInput": {"file_path": "a.txt", "content": "x"}}
        with patch.dict(os.environ, {"MORU_SESSION_ID": LEADER, "MORU_GROK_GATE": ""}), \
                patch.object(grok_hook_adapter, "record_process_session"), patch.object(grok_hook_adapter, "clear_rate_limit"), \
                patch.object(grok_hook_adapter, "run_script", side_effect=AssertionError("refused before the gate")):
            self.assertEqual({"decision": "deny", "reason": LEADER_REFUSAL}, grok_hook_adapter.pre_tool(payload))


if __name__ == "__main__":
    unittest.main()
