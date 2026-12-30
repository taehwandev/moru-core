"""The original Bash text can change the verdict before a read completes."""
import json
import os
import subprocess
import threading
import unittest

from test_native_pretool_nonread import bash, checkout, edits
from native_pretool_support import environment  # after edits adds scripts/ to the path


class PreReadGuards(unittest.TestCase):
    def test_multiline_script_needs_a_binding_and_an_unambiguous_operand(self):
        for runtime in edits.RUNTIMES:
            g, flags = checkout(self, runtime, "linked")
            script = "python3 -c 'value = 1\nprint(value)'"
            g.effects(bash(g, script), **flags)
            g.effects(bash(g, 'python3 -c "value = 1\nprint(value)" | head'), **flags)
            for command in (script + " && git push", 'python3 -c "value = 1\n$(kill 0)"',
                            "python3 -c 'pass\n", "python3 - <<PY\npass\nPY", "probe 'first\nsecond'"):
                g.check_path(bash(g, command), **flags)
            missing, flags = checkout(self, runtime, "none")
            missing.check_path(bash(missing, script), **flags)

    def test_supervised_module_arguments(self):
        supervisor = "python3 tools/agent_shell_run.py start --name local -- "
        run = supervisor + "python3 -m unittest "
        for runtime in edits.RUNTIMES:
            g, flags = checkout(self, runtime, "active")
            for command in (
                run + "test_gate test_app", run + "discover -s tests",
                run.replace("start", "run --passthrough") + "discover -s tests -p test_gate.py",
                supervisor.replace("start", "start --heavy")
                + "env PYTHONPATH=tests:scripts python3 -B -m unittest test_gate",
                run + "test_a && " + run + "test_b",
            ):
                with self.subTest(runtime=runtime, command=command):
                    g.effects(bash(g, command), **flags)
            for command in (
                run + "discover -s tests --output file", run + "test_gate && cargo test",
                run + "test_gate && git push", run + "test_gate ; kill -9 0",
                run.replace("--name", "--unknown") + "test_gate",
                run.replace("unittest", "pytest") + "test_gate",
                run.replace(" -- ", " ") + "test_gate", run + ".env",
                supervisor + "env PATH=local python3 -m unittest test_gate",
                run + "test_a && python3 -m unittest test_b",
            ):
                with self.subTest(runtime=runtime, command=command):
                    g.check_path(bash(g, command), **flags)

    def test_quoted_operands_and_actual_stage_boundaries(self):
        pattern = r"rg 'skill\.name' ."
        build = "rg 'file|cargo test' ."
        for runtime in edits.RUNTIMES:
            g, flags = checkout(self, runtime, "linked")
            for command in (pattern, build, "df -h; " + pattern, "which git && " + pattern,
                            'echo "file|cargo test" | head'):
                with self.subTest(runtime=runtime, command=command):
                    g.parity(bash(g, command), native=True, **flags)
            for command in ("rg 'file'|cargo test", pattern + " | command -v pkill",
                            pattern + " | command -v cargo test", pattern + " && k'ill' 0",
                            pattern + " && codex exec work", pattern + " .env",
                            pattern + " | bash", pattern + " && git push", pattern + " && rm file",
                            pattern + " worker.sh", r"rg 'skill\.name .", r"rg 'kill\.name' ."):
                with self.subTest(runtime=runtime, command=command):
                    g.check_path(bash(g, command), **flags)
            other = g.base / "foreign"
            edits.write(other / ".agents/shared/worktree-policy.json", g.policy_data)
            (g.project / "alias").symlink_to(other)
            g.check_path(bash(g, pattern + " alias/file"), **flags)
            missing, missing_flags = checkout(self, runtime, "none")
            missing.check_path(bash(missing, pattern), **missing_flags)
            g.data["execution_mode"]["read_only"] = True
            edits.write(g.evidence, g.data)
            g.check_path(bash(g, pattern), **flags)
            g.data["execution_mode"]["read_only"] = False
            edits.write(g.evidence, g.data)
            edits.write(g.state / "hq/owner.json", dict(
                schema=1, kind="leader", state="running", sessionId=edits.SESSION))
            g.check_path(bash(g, pattern), **flags)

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
                            g.parity(bash(g, command), native=True, **flags)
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
                        g.check_path(bash(g, cmd), native=True, **flags)

    def test_leader_follows_codex_workdir(self):
        g, flags = checkout(self, "codex")
        other = g.base / "other"
        edits.write(other / ".moru/hq/owner.json", dict(
            schema=1, kind="leader", state="running", sessionId=edits.SESSION))
        cmd = 'for p in notes; do echo "$p"; done'
        call = {"cmd": cmd, "workdir": str(other)}
        edits.write(g.transcript, {"payload": {"type": "function_call", "arguments": json.dumps(call)}})
        g.parity(bash(g, cmd, transcript_path=str(g.transcript)), deny=True, **flags)

        edits.write(other / ".moru/hq/owner.json", dict(
            schema=1, kind="leader", state="running", sessionId="other"))
        edits.write(g.state / "hq/owner.json", dict(
            schema=1, kind="leader", state="running", sessionId=edits.SESSION))
        g.parity(bash(g, cmd, transcript_path=str(g.transcript)), native=True, **flags)

    def test_leader_walk_includes_exactly_eleven_parents(self):
        g, flags = checkout(self, "claude")
        edits.write(g.state / "hq/owner.json", dict(
            schema=1, kind="leader", state="running", sessionId=edits.SESSION))
        child = g.project.joinpath(*(["sub"] * 11))
        (child / "last").mkdir(parents=True)
        for cwd, native in ((child, False), (child / "last", True)):
            g.parity(dict(bash(g, "LC_ALL=C ls"), cwd=str(cwd)), native=native, **flags)

    def test_uncertain_leader_paths_and_hq_commands_replay(self):
        g, flags = checkout(self, "claude")
        edits.write(g.state / "hq/owner.json", dict(
            schema=1, kind="leader", state="running", sessionId="other"))
        alias = g.base / "alias"
        alias.symlink_to(g.project)
        for cwd in (alias, g.project / "src/..", "~/project"):
            g.check_path(dict(bash(g, "ls"), cwd=str(cwd)), **flags)
        script = edits.PROJECT / "scripts/agent_sub_run.py"
        for action in ("start", "retire-worktree", "retire-archives", "inbox-done"):
            g.check_path(bash(g, f"python3 {script} {action}"), **flags)


LEADER = dict(schema=1, kind="leader", state="running", sessionId=edits.SESSION)
LEADER_READS = (
    "ls", "ls -la src", "pwd", "cat notes", "cat notes | head -5", "grep -n a notes",
    "grep -E 'alpha|beta' notes", "rg a notes", "find src -maxdepth 2 -type f",
    "sort -u notes | wc -l", "sed -n 1,20p notes", "printf '%s\\n' ok", "cd src && pwd",
    "ls . && pwd", "cat notes; git status", "ls 2>/dev/null", "git status --short 2>&1 | wc -l",
    "git log --oneline -5", "git diff --stat", "git branch --show-current",
    "git worktree list", "git remote -v", "git stash list", "git -C src status",
)
# One token away from a read above. Python refuses each.
LEADER_REFUSED = (
    "ls > out", "ls >> out", "ls 2> out", "ls &> out", "ls >| out", "ls; rm notes",
    "ls && touch out", "ls || mkdir out", "ls | tee out", "ls & rm notes", "cat notes > out",
    "cat notes >> notes", "cat notes | sh", "cat notes | tee out",
    "cat notes $(rm x)", "cat `rm x`", "ls $(touch out)", "ls >(cat)", "cat =(ls)",
    "pwd > out", "rm notes", "rmdir src", "mv notes out", "cp notes out", "touch out",
    "mkdir out", "ln -s notes out", "chmod 700 notes", "truncate -s 0 notes", "dd of=out",
    "sed -i s/a/b/ notes", "sed -n 1w notes", "sed -n 1,20p notes -i", "sed s/a/b/w notes",
    "find src -delete", "find src -exec rm x", "find src -execdir rm x", "find src -fprint out",
    "rg --pre sh a notes", "sort -o out notes", "sort -uo out notes", "sort --output=out notes",
    "uniq notes out", "git add notes", "git commit -m x", "git push", "git pull",
    "git checkout main", "git reset --hard", "git clean -fd", "git stash", "git stash pop",
    "git branch extra", "git branch -D main", "git branch 2>/dev/null", "git tag local",
    "git remote add a b", "git worktree add ../x", "git worktree remove ../x",
    "git diff --output=out", "git -c core.pager=sh log", "git config core.hooksPath hooks",
    "git grep -Osh a", "git reflog expire --all", "pytest", "python3 -m unittest",
    "cargo test", "npm test", "for x in notes; do cat notes; done", "echo $HOME > out",
    "LD_PRELOAD=x cat notes", "env rm notes", "xargs rm",
)
# The closed native grammar does not prove these, whatever Python decides.
LEADER_UNPROVEN = (
    "ls *", "ls ~", "ls # note", "LC_ALL=C ls", "/bin/ls", "[ -f notes ]", "ls < notes",
    'for p in notes; do cat "$p"; done', "date +$x", "'ls'", "cat <<X\nX",
)


class LeaderReads(unittest.TestCase):
    def leader(self, runtime, state):
        g, flags = checkout(self, runtime, state)
        (g.project / "notes").write_text("alpha\n")
        (g.project / "src").mkdir(exist_ok=True)
        edits.write(g.state / "hq/owner.json", LEADER)
        return g, flags

    def test_listed_reads_are_native_in_every_layout(self):
        for runtime in edits.RUNTIMES:
            for state in ("none", "active", "linked"):
                g, flags = self.leader(runtime, state)
                for command in LEADER_READS:
                    with self.subTest(runtime=runtime, state=state, command=command):
                        g.parity(bash(g, command), native=True, **flags)
                for command in ("ls", "pwd", "cat ../notes"):
                    event = dict(bash(g, command), cwd=str(g.project / "src"))
                    with self.subTest(runtime=runtime, state=state, subfolder=command):
                        g.parity(event, native=command != "cat ../notes", **flags)

    def test_refused_and_unproven_neighbours_replay(self):
        self.assertGreaterEqual(len(LEADER_REFUSED), 60)
        for runtime in edits.RUNTIMES:
            for state in ("none", "active"):
                g, flags = self.leader(runtime, state)
                for command in LEADER_REFUSED:
                    with self.subTest(runtime=runtime, state=state, command=command):
                        g.parity(bash(g, command), deny=True, **flags)
                for command in LEADER_UNPROVEN:
                    with self.subTest(runtime=runtime, state=state, command=command):
                        g.check_path(bash(g, command), **flags)

    def test_identity_is_exactly_the_python_rule(self):
        g, flags = self.leader("claude", "active")
        for stored, session, native in (
            (edits.SESSION, f" {edits.SESSION} ", True),
            (f" {edits.SESSION}", edits.SESSION, False),
            ("-unsafe", "-unsafe", False),
            ("a b", "a b", False),
            ("other", edits.SESSION, True),
        ):
            edits.write(g.state / "hq/owner.json", dict(LEADER, sessionId=stored))
            with self.subTest(stored=stored, session=session):
                g.check_path(bash(g, "ls"), native=native, **dict(flags, MORU_SESSION_ID=session))

    def test_record_change_during_the_call_replays(self):
        g, flags = self.leader("claude", "active")
        pointer = g.launcher.parent.parent / "moru-root"
        text = pointer.read_bytes()
        pointer.unlink()
        os.mkfifo(pointer)
        binary = g.launcher.with_name("moru-hook-native")
        event = json.dumps(bash(g, "ls")).encode()
        env = environment(g.base)
        env.update(flags, PATH=str(g.base))
        for change in (False, True):
            def feed():
                # Opening blocks until the source guard reads, which is after
                # the first identity check.
                with pointer.open("wb") as handle:
                    if change:
                        edits.write(g.state / "hq/owner.json", dict(LEADER, sessionId="other"))
                    handle.write(text)

            writer = threading.Thread(target=feed, daemon=True)
            writer.start()
            done = subprocess.run([str(binary), str(g.launcher), g.alias], input=event,
                                  capture_output=True, env=env, cwd=g.project, timeout=30)
            writer.join(5)
            with self.subTest(change=change):
                self.assertEqual((73, event) if change else (0, b""), (done.returncode, done.stdout))
