"""Bound Bash non-reads through the generated hooks. Commands are inert."""
from __future__ import annotations

import json
import os
import shlex
import unittest

import test_native_pretool_edits as edits
from test_native_pretool_active_bash import COMMAND, bash
from test_native_pretool_nonread import checkout, evidence_binding_key

SUPERVISOR = "python3 tools/agent_shell_run.py start --name local -- "


class BoundScope(unittest.TestCase):
    def test_hq_worker_below_main_owner(self):
        prepare = edits.prepare

        def worker(base):
            launcher, project = prepare(base)
            root = base / "main"
            edits.write(root / ".moru/hq/owner.json", dict(
                schema=1, kind="leader", state="running", sessionId="main-leader"))
            target = root / ".moru/worktrees/topic"
            target.parent.mkdir()
            return launcher, project.rename(target)

        with edits.patch.object(edits, "prepare", worker):
            for runtime in edits.RUNTIMES:
                g, flags = checkout(self, runtime, "linked")
                g.parity(bash(g, "ls"), native=True, **flags)
                g.effects(bash(g), **flags)
                if runtime == "codex":
                    g.effects(g.event(), **flags)

    def test_python_input_is_one_body_with_a_proven_terminator(self):
        script = "python3 - <<'PY'\nprint(2)\nPY"
        for runtime in edits.RUNTIMES:
            g, flags = checkout(self, runtime, "linked")
            for command in (script, 'python3 -B - <<"PY"\nprint(4 // 2)\nPY\nhead -2 file',
                            script + "\nrg needle . | head"):
                with self.subTest(runtime=runtime, command=command):
                    g.effects(bash(g, command), **flags)
            for command in (
                script.replace("'PY'", "PY"), script.replace("'PY'", "'PY\""),
                script.replace("<<", "<<-"), script.replace("python3", "sh"),
                script.replace("python3", "python3 -x"), script.replace("2", "'//host'"),
                script.replace("2", "'$HOME'"), script.replace("2", "'git push'"),
                script.replace("2", "'.env'"), script.replace("2", "'a/escaped\\ name'"),
                script.replace("2", "'codex exec work'"), script.replace("2", "'rm file'"),
                script[:-1], script + " ", script + "\n" + script, script + "\nprobe out",
                script + "\ngit push", script + "\nhead file > out", script + "\n. worker.sh",
                script + "\ncat file\ncat file", script.replace("\nPY", "\n PY\nPY"),
                script.replace("\nPY", "\\\nPY"), script.replace("\n", "\r\n"),
            ):
                with self.subTest(runtime=runtime, command=command):
                    g.check_path(bash(g, command), **flags)
            outside = g.base / "other"
            edits.write(outside / ".agents/shared/worktree-policy.json", g.policy_data)
            (g.project / "alias").symlink_to(outside)
            for path in (outside, g.project / "alias"):
                call = script.replace("print(2)", f"print('{path}/out')")
                g.check_path(bash(g, call), **flags)
            (g.project / "python3").symlink_to(g.launcher)
            g.check_path(bash(g, script), **flags)

    def test_pythonpath_is_an_unknown_effect_even_for_a_local_module(self):
        prefix = "PYTHONPATH=scripts:tests python3 -B "
        for runtime in edits.RUNTIMES:
            g, flags = checkout(self, runtime, "active")
            for suffix in ("scripts/report.py", "-W ignore scripts/report.py", "-m unittest test_gate"):
                g.effects(bash(g, prefix + suffix), **flags)
            for command in (
                prefix + "scripts/report.py --output x", prefix + "-W error scripts/report.py",
                prefix + "scripts/package-release.py", prefix + "scripts/report.py && git push",
                prefix + "-m pytest test_gate", prefix + "-m unittest --unknown",
                prefix.replace(" -B", "") + "-m unittest test_gate",
                prefix.replace("scripts:tests", "external") + "scripts/report.py",
            ):
                with self.subTest(runtime=runtime, command=command):
                    g.check_path(bash(g, command), **flags)
            (g.project / "tests").symlink_to(g.base)
            g.check_path(bash(g, prefix + "scripts/report.py"), **flags)
            g.check_path(bash(g, SUPERVISOR + "env PYTHONPATH=tests:scripts python3 -m unittest test_x"),
                         **flags)

    def test_interpreter_forms_require_a_writable_nonleader_binding(self):
        for runtime in edits.RUNTIMES:
            for state in ("none", "read-only", "leader"):
                g, flags = checkout(self, runtime, "none" if state == "none" else "active")
                if state == "read-only":
                    g.data["execution_mode"]["read_only"] = True
                    edits.write(g.evidence, g.data)
                if state == "leader":
                    edits.write(g.state / "hq/owner.json", dict(
                        schema=1, kind="leader", state="running", sessionId=edits.SESSION))
                for command in ("python3 - <<'PY'\npass\nPY", SUPERVISOR + "python3 -m unittest test_x",
                                "PYTHONPATH=scripts:tests python3 -B scripts/report.py"):
                    g.check_path(bash(g, command), **flags)

    def test_stash_display_stays_a_listing(self):
        for runtime in edits.RUNTIMES:
            g, flags = checkout(self, runtime)
            g.parity(bash(g, "git stash list --format='%gd %gs' | head"), native=True, **flags)
            for tail in ("drop --format=%gd", "list --format=", "list --format=%gd --out=bad",
                         "list --format=" + "x" * 257, "list --format=%gd+%gs",
                         "list --format=%gd && git stash clear", "list --format=$(pwd)"):
                g.check_path(bash(g, "git stash " + tail), **flags)

    def test_reader_stages_keep_the_activity_contract(self):
        for runtime in edits.RUNTIMES:
            g, flags = checkout(self, runtime, "linked")
            for command in (
                "git rev-list --count main..HEAD && probe result",
                "git merge-base --is-ancestor main HEAD || probe result",
                "git ls-tree -r --name-only HEAD | probe result",
                "git ls-files --stage | probe result",
                "probe result | sed -n '1,12p'",
                "sed -n 1,20p src/model.rs && probe result",
            ):
                with self.subTest(runtime=runtime, command=command):
                    g.effects(bash(g, command), **flags)
            (g.project / "alias").symlink_to(g.source)
            for command in (
                "git rev-list --count --out=out HEAD && probe result",
                "git merge-base --is-ancestor --exec=tool HEAD || probe result",
                "git ls-tree -r --name-only HEAD --textconv | probe result",
                "git ls-files --stage -Otool | probe result",
                "probe result | sed -n '1,12w out'", "probe result | sed -n '1,12p;w out'",
                "sed -n 1,20p src/model.rs -i && probe result",
                "sed -n 1,20p alias && probe result", "sed -n 10,1p src/model.rs && probe result",
            ):
                with self.subTest(runtime=runtime, command=command):
                    g.check_path(bash(g, command), **flags)

    def test_both_runtimes_and_checkout_types(self):
        for runtime in edits.RUNTIMES:
            for layout in ("linked", "active"):
                g, flags = checkout(self, runtime, layout)
                for command in (
                    COMMAND + " --메모 '비밀 설정' --out=$HOME/settings.json",
                    "probe --out=~/.config/auth/credentials",
                    "cd src && printf data | tee model.rs",
                    "git -C src status && probe --flag",
                    "cat src/model.rs | python3 -c 'print(1)' | head",
                    "echo hello\nprobe 'a;b' > log",
                    SUPERVISOR + "env CARGO_BUILD_JOBS=2 cargo test",
                    "probe --auth ~/.ssh/config && echo ok",
                    "node -e 'void(0)'",
                    "probe > " + str(g.base / "log"),
                ):
                    with self.subTest(runtime=runtime, layout=layout, command=command):
                        g.effects(bash(g, command), **flags)
                        self.assertEqual(b"", g.edited.read_bytes())
                        self.assertEqual(str(g.project) + "\n", g.index.read_text())
                        self.assertFalse(g.budget.exists())

    def test_one_named_project_changes_the_answer(self):
        g, flags = checkout(self, "codex", "linked")
        home = g.base / "home"
        other = home / "other project"
        (other / ".git/objects").mkdir(parents=True)
        (other / ".git/HEAD").write_text("ref: refs/heads/main\n")
        path = other / "없는 폴더/result"
        (g.project / "link").symlink_to(other)
        (g.project / "dangling").symlink_to(path)
        env = dict(flags, OTHER=str(other))
        commands = [
            "probe " + shlex.quote(str(path)), 'probe "$OTHER/out"', 'probe "${OTHER}/out"',
            'probe "out=~/other project/a"', 'probe "out=$HOME/other project/a"',
            "probe link/a", "probe dangling", "probe missing/../link/a",
            "probe " + shlex.quote('echo "' + str(path) + '"'),
            "probe " + shlex.quote("prefix:" + str(home) + "/missing/../other\\ project/a"),
            "probe > link/a", "cat link/a | probe link/a", "cd link && probe a",
        ]
        for command in commands:
            if "\\" not in command and not command.startswith("cd "):
                g.effects(bash(g, command), **env)
        (other / "CODEX.md").write_text("Moru")
        for command in commands:
            with self.subTest(command=command):
                g.check_path(bash(g, command), **env)
        # Only the reader mentions the second checkout.
        g.effects(bash(g, "cat link/a | probe data"), **env)
        g.parity(bash(g, "probe link/a"), deny=True, **env)

    def test_markers_links_and_unreadable_names(self):
        g, flags = checkout(self, "claude")
        for name in ("CLAUDE.md", "AGENTS.md", "CODEX.md"):
            folder = g.base / ("candidate-" + name)
            folder.mkdir()
            command = "probe ../" + folder.name + "/f"
            (folder / name).write_text("x" * 8192 + "Moru")
            g.effects(bash(g, command), **flags)
            (folder / name).write_text("x" * 8188 + "MoRu")
            g.check_path(bash(g, command), **flags)
        for marker in (".moru", ".agents/shared/worktree-policy.json"):
            child = g.project / marker.split("/")[0][1:]
            (child / ".git").mkdir(parents=True)
            event = bash(g, "probe " + child.name + "/out")
            g.effects(event, **flags)
            if marker == ".moru":
                (child / marker).mkdir()
            else:
                edits.write(child / marker, g.policy_data)
            g.check_path(event, **flags)
        hidden = g.base / "home/.config"
        hidden.mkdir()
        (hidden / "AGENTS.md").write_text("Moru")
        event = bash(g, "probe ~/.config/out")
        g.effects(event, **flags)
        (hidden / ".git").mkdir()
        g.check_path(event, **flags)
        loop = g.project / "loop"
        loop.symlink_to(loop)
        for target in ("loop", "loop/f", "x" * 300, "a\0b"):
            g.check_path(bash(g, "probe " + target), **flags)

    def test_host_and_executable_aliases(self):
        g, flags = checkout(self, "codex")
        other = g.base / "other"
        (other / ".moru").mkdir(parents=True)
        (other / ".moru/moru-root").touch()
        event = bash(g, "probe ../other/f")
        g.effects(event, **flags)
        (other / ".moru/moru-root").rename(other / "pointer")
        g.check_path(event, **flags)
        program = g.base / "probe"
        program.symlink_to(g.launcher)
        g.check_path(bash(g, "probe finish"), **flags)
        script = g.project / "scripts/agent-hook.py"
        script.touch()
        (g.project / "alias").symlink_to(script)
        g.check_path(bash(g, "python3 alias start"), **flags)
        scratch = g.base / "probe.py"
        event = bash(g, "python3 ../probe.py")
        g.effects(event, **flags)
        scratch.touch()
        g.check_path(event, **flags)


class BoundGuards(unittest.TestCase):
    def test_nonordinary_programs_and_compound_siblings(self):
        g, flags = checkout(self, "claude", "linked")
        g.effects(bash(g, "probe --dry-run"), **flags)
        for command in (
            "probe '", "probe $(date)", "probe <(echo ok)", "probe \x60pwd\x60",
            "probe ${HOME%/}/a", "probe &&", "probe && git push", "probe && gh pr create",
            "probe && vercel deploy", "probe && rm -rf .", "probe && git worktree remove task",
            "probe && git add .", "probe && git commit -m demo", "probe && git branch -D task",
            "probe && git config key value", "probe | bash", "probe | codex exec task",
            "probe && killall java", "probe && make", "probe && cargo test", "python3 build-app.py",
            "python3 -m unittest test_demo", "python3 -m pytest", "python3 package-release.py --n",
            "probe agent-hook.py review", "probe moru-hook finish", "probe retire-archives",
            "MORU_ALLOW_MAIN_CHECKOUT_EDIT=1 probe", "python3 helper.py <<EOF\npass\nEOF",
            "probe && git -c alias.status=push status", "git status && probe --outp=doc",
            "probe && node --test check.js", "probe && cd src", "probe && /usr/bin/true",
            "probe && moru-hook start", "probe && moru-hook review", "probe && moru-hook gate-batch",
            "node bin/moru-control.mjs new-project demo", "probe && env -S data",
            SUPERVISOR + "git push", SUPERVISOR + "env A=b git tag t", SUPERVISOR + "gh release create",
            SUPERVISOR + "sh -c 'git push'", SUPERVISOR + "$CMD test", SUPERVISOR + "xcrun notarytool submit",
            "python3 agent_shell_run.py start --unknown -- cargo build",
            "python3 agent_shell_run.py start -- python3 package-release.py --upload",
        ):
            with self.subTest(command=command):
                g.check_path(bash(g, command), **flags)

    def test_command_position_and_policy_siblings(self):
        g, flags = checkout(self, "codex")
        event = bash(g, "probe report")
        g.effects(event, **flags)
        for command in ("true 'quoted text'", "probe worktree remove task", "probe branch -D topic",
                        "probe agent_retire_archives.py target", "probe nohup", "probe source x",
                        "probe --run killall", "probe worker codex exec", "probe && rm old",
                        "probe | cargo test", "probe 'x' && cd src", "probe > other | git push",
                        "python3 -m unittest demo", "python3 /proc/no.py && killall java"):
            with self.subTest(command=command):
                g.check_path(bash(g, command), **flags)
        g.check_path(event, **dict(flags, MORU_CODEX_GATE="0"))
        g.check_path(event, **dict(flags, MORU_HQ_PROJECT_ID="example"))
        g.check_path(event, **dict(flags, MORU_CLAUDE_READ_ONLY_PYTHON_SCRIPTS="{}"))
        g.required(require_linked_worktree=True)
        g.check_path(event, **flags)
        g.required()
        g.head.write_text("ref: refs/heads/stable\n")
        g.check_path(event, **flags)
        g.head.write_text("ref: refs/heads/topic/fixed\n")
        g.effects(event, **flags)
        edits.write(g.policy, g.policy_data)
        g.check_path(event, **flags)

    def test_sensitive_words_follow_the_firewall(self):
        for runtime in edits.RUNTIMES:
            g, flags = checkout(self, runtime)
            env = dict(flags, MORU_SCOPE_FIREWALL="1")
            event = bash(g, "probe .env")
            g.effects(event, **flags)
            g.check_path(event, **env)
            for target in (".env.example", "settings.json", "credentials", ".ssh", "token"):
                g.effects(bash(g, "probe " + target), **env)

    def test_only_the_live_session_can_record(self):
        for runtime in edits.RUNTIMES:
            g, flags = checkout(self, runtime, "linked")
            event = bash(g, "probe --메모")
            peer = g.evidence.parent.parent / ("b" * 32) / "preflight.json"
            binding = dict(g.data, agent_run_id=peer.parent.name)
            edits.write(peer, binding)
            rows = json.loads(g.registry.read_bytes())
            rows["runs"].append(dict(rows["runs"][0], run_id=peer.parent.name,
                                     evidence_key=evidence_binding_key(g.project, peer)))
            edits.write(g.registry, rows)
            g.check_path(event, **flags)
            binding["runtime_session"] = dict(runtime=runtime, session_id="other")
            edits.write(peer, binding)
            g.effects(event, **flags)
            rows["runs"][-1]["state"] = "cancelled"
            edits.write(g.registry, rows)
            g.effects(event, **flags)
            claim = g.state / "claims/preparing"
            edits.write(claim, {})
            g.check_path(event, **flags)
            claim.rename(g.base / "saved")
            for field in ("request_fingerprint", "route_fingerprint"):
                edits.write(g.registry, dict(rows, runs=[dict(rows["runs"][0], **{field: "0" * 64})]))
                g.check_path(event, **flags)
            edits.write(g.registry, rows)
            os.utime(g.evidence, (1, 1))
            g.check_path(event, **flags)
