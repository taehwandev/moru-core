"""An HQ project leader delegates: what the pre-tool gate refuses and lets through for its session."""

from __future__ import annotations

import io
import json
import os
import signal
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import agent_leader_process as process  # noqa: E402
import agent_sub_run as sub  # noqa: E402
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
            ("Monitor", bash(f"{cli} unstick --req-id subreq-1")),
            ("Bash", bash(f"{cli} unstick --req-id subreq-1 && git push origin main")),
            ("Bash", bash("moru claude --harness -- -p")),
            ("Bash", bash("moru-control hq-unstick --project . --req-id subreq-1")),
            ("Monitor", bash(f"{cli} kill --pid 1234")),
            ("Bash", bash(f"MORU_SESSION_ID=other {cli} kill --pid 1234")),
            ("Bash", bash(f"git status && rm src/a.kt")),
            ("Bash", bash(f"{cli} inbox-done leadreq-1 > out.txt")),
            ("Bash", bash("sh <<'EOF'\nrm -rf src\nEOF")),
            ("Bash", bash("$CLI start --for leadreq-1 --runtime claude --brief-file -")),
        ]:
            with self.subTest(tool=tool, tool_input=tool_input):
                self.assertIn(LEADER_REFUSAL, self.verdict(tool, tool_input))

    def test_host_reads_and_loop_body_limits(self):
        for command in ("uptime", "sysctl vm.loadavg hw.ncpu vm.swapusage",
                        "ps -o pid,ppid,%cpu -p $(pgrep -x worker)",
                        'for d in a b; do ls "$d"; git -C "$d" status --short; done'):
            self.assertIsNone(self.verdict("Bash", bash(command)), command)
        for command in ("sysctl -w hw.ncpu=2", "sysctl vm.loadavg > out",
                        "ps -o pid -p $(pgrep -x worker; rm file)",
                        "ps -o pid -p $(curl example.org)", "uptime; python -c 'pass'",
                        "for d in a b; do rm file; done", "uptime; python3 <<EOF\npass\nEOF"):
            self.assertIn(LEADER_REFUSAL, self.verdict("Bash", bash(command)), command)
        self.assertIn("sysctl", self.verdict("Bash", bash("sysctl -w hw.ncpu=2")))

    def test_the_refusal_names_the_delegation_path(self) -> None:
        self.assertIn("--task-kind ops", LEADER_REFUSAL)
        for part in ("따로 묻지 말고", "intake --request-file -", "start --for <id>", "followup --run <id>"):
            self.assertIn(part, LEADER_REFUSAL)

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
            f"{cli} unstick --req-id subreq-1",
            f"{cli} stop --run hqrun-1 --shell-run {'a' * 32}",
            f"{cli} kill --pid 1234 1235 --signal KILL",
            f"{cli} inbox-done leadreq-1 --summary-file - < /dev/null",
            f'{cli} inbox-done --id leadreq-1 --keep-checkout "hqrun-1: review posted"',
            f"{HOOK} finish --project {self.project}",
            '"$MORU_ADE_BIN" session list --project p-1',
        ]:
            with self.subTest(command=command):
                self.assertIsNone(self.verdict("Bash", bash(command)))
        self.assertIsNone(self.verdict("Read", {"file_path": str(self.project / "README.md")}))
        self.assertIsNone(self.verdict("Monitor", bash("while true; do ls /x; sleep 10; done")))

    def test_a_leader_feeds_requests_and_summaries_by_quoted_heredoc_only(self) -> None:
        cli = SUB_RUN.format(project=self.project)
        bases = (
            f"{cli} intake --request-file -",
            f"{cli} inbox-done --id leadreq-1 --record-only --summary done --proof-file -",
            f"{cli} inbox-done leadreq-1 --summary-file -",
            f"{cli} inbox-done leadreq-1 --summary-file=-",
            f"{cli} report --for leadreq-1 --session s1 --summary-file -",
        )
        for base in bases:
            command = f"{base} <<'EOF'\nDone; `literal` $(literal) > text\nEOF"
            with self.subTest(command=command):
                self.assertIsNone(self.verdict("Bash", bash(command)))
        rejected = []
        for base in bases:
            rejected += (
                f"{base} <<EOF\n$(rm -rf src)\nEOF",
                f"{base} <<EOF\n`rm -rf src`\nEOF",
                f"{base} <<EOF\n$HOME\nEOF",
                f"{base} <<EOF\nE\\\nOF\nrm -rf src\nEOF",
                f"{base} <<'EOF'\nbody\nEOF\nrm -rf src",
                f"{base} <<'EOF'\nbody\nEOF\nrm -rf src\nEOF",
                f"{base} <<'EOF' && rm -rf src\nbody\nEOF",
                f"{base} <<'EOF' | sh\nrm -rf src\nEOF",
                f"{base} # <<'EOF'\nrm -rf src\nEOF",
                f"{base} $(rm -rf src) <<'EOF'\nbody\nEOF",
            )
        fake = self.project / "agent_sub_run.py"
        fake.write_text("pass\n", encoding="utf-8")
        for base in (
            "sh -s -- --summary-file -",
            "python3 - --summary-file -",
            "rm -rf src --summary-file -",
            f"python3 {fake} inbox-done leadreq-1 --summary-file -",
        ):
            rejected.append(f"{base} <<'EOF'\nrm -rf src\nEOF")
        for command in rejected:
            with self.subTest(command=command):
                self.assertIn(LEADER_REFUSAL, self.verdict("Bash", bash(command)))

    def test_kill_cli_checks_ownership_for_targets_group_members_and_children(self) -> None:
        worker = self.project / ".moru/hq/runs/run-1"
        worker.mkdir(parents=True)
        (worker / "status.json").write_text(json.dumps({
            "parentSessionId": LEADER, "sessionId": "child",
        }))
        other_worker = worker.with_name("run-2")
        other_worker.mkdir()
        (other_worker / "status.json").write_text(json.dumps({
            "parentSessionId": "another-lead", "sessionId": "other",
        }))
        own = process._Process(1, 410, os.geteuid(), os.getuid(), "start", "sleep")
        table = {
            400: replace(own, parent=401, group=400),
            401: replace(own, group=401, name="claude"),
            410: own,  # detached leader job
            411: replace(own, parent=410, group=411),  # child in another group
            412: own,  # group peer
            413: own,  # untagged group peer
            414: own,  # another session in the same group
            415: own,  # dispatcher with the leader tag
            416: replace(own, uid=os.geteuid() + 1),
            417: replace(own, group=417),  # detached sub-run job
            418: replace(own, group=418, name="claude"),  # protected outside the CLI ancestry
        }
        leader_tag = [b"MORU_SESSION_ID=" + LEADER.encode()]
        arguments = {
            410: ([b"/bin/sleep"], leader_tag),
            411: ([b"/bin/sleep"], [b"MORU_SESSION_ID=child"]),
            412: ([b"/bin/sleep"], leader_tag),
            413: ([b"/bin/sleep", leader_tag[0]], []),  # argv is not the environment
            414: ([b"/bin/sleep"], [b"MORU_SESSION_ID=other"]),
            415: ([b"node", b"/moru-control/bin/moru-control.mjs", b"hq-dispatch"], leader_tag),
            417: ([b"/bin/sleep"], [b"MORU_SESSION_ID=child"]),
            418: ([b"/path/to/claude"], leader_tag),
        }
        cli = ["--project", str(self.project), "kill"]
        with patch.dict(os.environ, {"MORU_SESSION_ID": LEADER}), \
                patch.object(process.os, "getpid", return_value=400), \
                patch.object(process, "_processes", side_effect=lambda pid=None: table) as lookup, \
                patch.object(process, "_process_arguments", side_effect=arguments.__getitem__) as read_env, \
                patch.object(process.os, "kill") as send:
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(0, sub.main([*cli, "--pid", "410", "417", "--signal", "KILL"]))
            self.assertEqual({"signaledPids": [411, 412, 410, 417], "skippedPids": []}, json.loads(output.getvalue()))
            self.assertEqual([(pid, signal.SIGKILL) for pid in (411, 412, 410, 417)],
                             [call.args for call in send.call_args_list])
            send.reset_mock()
            for pid in (1, 401, 413, 414, 415, 416, 418):
                with self.subTest(pid=pid), redirect_stderr(io.StringIO()):
                    self.assertEqual(1, sub.main([*cli, "--pid", "410", str(pid)]))
            send.assert_not_called()
            self.assertNotIn(416, [call.args[0] for call in read_env.call_args_list])
            with redirect_stdout(io.StringIO()):
                self.assertEqual(0, sub.main([*cli, "--pid", "417"]))
            send.assert_called_once_with(417, signal.SIGTERM)
            send.reset_mock()

            lookup.side_effect = lambda pid=None: table if pid is None else {417: replace(own, started="reused")}
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(0, sub.main([*cli, "--pid", "417"]))
            self.assertEqual([417], json.loads(output.getvalue())["skippedPids"])
            send.assert_not_called()

        with patch.dict(os.environ, {"MORU_SESSION_ID": "child"}), \
                patch.object(process, "_processes") as lookup, redirect_stderr(io.StringIO()):
            self.assertEqual(1, sub.main([*cli, "--pid", "417"]))
            lookup.assert_not_called()

    def test_darwin_process_arguments_keep_argv_separate_from_environment(self) -> None:
        raw = ((3).to_bytes(4, sys.byteorder) + b"/bin/sleep\0\0sleep\0\0MORU_SESSION_ID=fake\0"
               b"TERM=vt100\0MORU_SESSION_ID=leader-session-1\0\0")
        self.assertEqual(([b"/bin/sleep", b"sleep", b"", b"MORU_SESSION_ID=fake"],
                          [b"TERM=vt100", b"MORU_SESSION_ID=leader-session-1", b"", b""]),
                         process._parse_darwin_args(raw))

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
            command = SUB_RUN.format(project=self.project) + " kill --pid 1234"
            _code, out = _decide({**payload, "tool_input": {"command": command}})
            self.assertNotEqual("deny", _decision_of(out), _reason(out))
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
