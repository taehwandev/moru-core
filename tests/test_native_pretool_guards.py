"""The original Bash text can change the verdict before a read completes."""
import json
import unittest

from test_native_pretool_nonread import bash, checkout, edits


class PreReadGuards(unittest.TestCase):
    def test_multiline_script_needs_a_binding_and_an_unambiguous_operand(self):
        for runtime in edits.RUNTIMES:
            g, flags = checkout(self, runtime, "linked")
            script = "python3 -c 'value = 1\nprint(value)'"
            g.effects(bash(g, script), **flags)
            g.effects(bash(g, 'python3 -c "value = 1\nprint(value)" | head'), **flags)
            for command in (script + " && git push", 'python3 -c "value = 1\n$(kill 0)"',
                            "python3 -c 'pass\n", "python3 - <<'PY'\npass\nPY", "probe 'first\nsecond'"):
                g.check_path(bash(g, command), **flags)
            missing, flags = checkout(self, runtime, "none")
            missing.check_path(bash(missing, script), **flags)

    def test_signal_substring_and_dot_before_a_separator(self):
        for runtime in edits.RUNTIMES:
            for run in ("none", "active"):
                g, flags = checkout(self, runtime, run)
                (g.project / "worker.sh").write_text("codex exec work\n")
                for leader in (False, True):
                    if leader:
                        edits.write(g.state / "hq/owner.json", dict(
                            schema=1, kind="leader", state="running", sessionId=edits.SESSION))
                    for command in ("git diff -- skills/file", "rg skill .",
                                    "ls . | head", "ls . && pwd", "cat skills/file; git status"):
                        with self.subTest(runtime=runtime, run=run, leader=leader, command=command):
                            g.parity(bash(g, command), native=not leader, **flags)
                    for command in ("rg skill . worker.sh", "rg skill .\nworker.sh",
                                    "cat skills/file | command -v git", "echo ski'll'",
                                    "echo skill | command -v pkill", "echo skill; kill -9 0",
                                    "echo skill; command -v cargo test", "echo skill; codex exec work",
                                    "echo skill; k'ill' -9 0", "echo skill; eval 'killall app'",
                                    "echo skill; sudo pkill app", "echo skill '", "echo skill $(kill 0)"):
                        g.check_path(bash(g, command), **flags)

    def compare_guard(self, guarded, safe, *, claude_only=False):
        for runtime in edits.RUNTIMES:
            for run in ("none", "active", "linked"):
                g, flags = checkout(self, runtime, run)
                for leader in (False, True):
                    if leader:
                        edits.write(g.state / "hq/owner.json", dict(
                            schema=1, kind="leader", state="running", sessionId=edits.SESSION))
                    with self.subTest(runtime=runtime, run=run, leader=leader):
                        g.check_path(bash(g, safe), native=not leader, **flags)
                        g.parity(bash(g, guarded), deny=not claude_only or runtime == "claude", **flags)

    def test_process_after_lookup_in_a_pipeline(self):
        self.compare_guard("ps -axo pid | head -1; command -v pkill",
                           "ps -axo pid | head -1; command -v pgrep")

    def test_build_in_a_later_stage(self):
        self.compare_guard("ls && command -V cargo test | head -1",
                           "ls && command -V git status | head -1")

    def test_worker_keeps_the_runtime_specific_verdict(self):
        self.compare_guard("ls && command -v codex exec", "ls && command -v git log",
                           claude_only=True)

    def test_leader_uses_the_original_loop_and_owner_ancestors(self):
        for runtime in edits.RUNTIMES:
            for run in ("none", "active", "linked"):
                g, flags = checkout(self, runtime, run)
                (g.project / "notes").touch()
                for leader in (False, True):
                    if leader:
                        edits.write(g.base / ".moru/hq/owner.json", dict(
                            schema=1, kind="leader", state="running", sessionId=edits.SESSION))
                    for name in ("p", "file"):
                        cmd = f'for {name} in notes; do cat "${name}"; done'
                        with self.subTest(runtime=runtime, run=run, leader=leader, name=name):
                            g.parity(bash(g, cmd), native=not leader, deny=leader, **flags)
                    for cmd in ("ls", "git status", "cat notes | head", "cd src && pwd"):
                        g.check_path(bash(g, cmd), native=not leader, **flags)

    def test_leader_follows_codex_workdir(self):
        g, flags = checkout(self, "codex")
        other = g.base / "other"
        edits.write(other / ".moru/hq/owner.json", dict(
            schema=1, kind="leader", state="running", sessionId=edits.SESSION))
        cmd = 'for p in notes; do echo "$p"; done'
        call = {"cmd": cmd, "workdir": str(other)}
        edits.write(g.transcript, {"payload": {"type": "function_call", "arguments": json.dumps(call)}})
        g.parity(bash(g, cmd, transcript_path=str(g.transcript)), deny=True, **flags)
