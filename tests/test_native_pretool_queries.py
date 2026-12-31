"""Actual callback parity for literal search and Git read-query ingress."""
import hashlib
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from native_pretool_support import invoke, prepare_bash, request, result


class NativeQueryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="native-query-forms-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.launcher, self.project = prepare_bash(self.base)
        (self.project / "notes.txt").write_text("synthetic\n")
        (self.project / "src").mkdir()
        self.empty = self.base / "empty"
        self.empty.mkdir()

    def check_native(self, command, **fields):
        for alias in ("claude-pretool-gate", "codex-pretool-gate"):
            payload = request(self.project, command, **fields)
            expected = invoke(self.launcher, self.base, self.project, alias, payload, backend="python")
            self.assertEqual((0, b"", b""), result(expected), command)
            actual = invoke(self.launcher, self.base, self.project, alias, payload, PATH=str(self.empty))
            self.assertEqual(result(expected), result(actual), command)

    def check_fallback(self, command, **fields):
        for alias in ("claude-pretool-gate", "codex-pretool-gate"):
            payload = request(self.project, command, **fields)
            expected = invoke(self.launcher, self.base, self.project, alias, payload, backend="python")
            actual = invoke(self.launcher, self.base, self.project, alias, payload)
            self.assertEqual(result(expected), result(actual), command)
            self.assertEqual(127, invoke(self.launcher, self.base, self.project, alias,
                payload, PATH=str(self.empty)).returncode, command)

    def test_rg_regex_and_glob_forms_need_no_python(self):
        for command in ("rg -n 'foo|bar' notes.txt", "rg -n '^def [a-z_]+' notes.txt",
                        "rg --files -g '*.py' src", "rg --files --glob='*.rs' src",
                        "rg -n -g '*.py' 'def |class ' src", "rg -n 'foo|bar' src --glob '*.rs'",
                        "rg -n 'foo|bar' -- src"):
            with self.subTest(command=command):
                self.check_native(command)

    def test_rg_unsafe_neighbors_keep_canonical_python(self):
        for command in ("rg -n foo|touch written", "rg -n 'foo'bar notes.txt",
                        "rg -n \"$PATTERN\" notes.txt", "rg -n foo notes.txt --pre=evil",
                        "rg --files -g --pre=evil", "rg --files --glob='--pre=evil'",
                        "rg -n '`touch written`' notes.txt", "rg -n foo notes.txt > written",
                        "rg --files -g '*.py' && touch written", "rg --files --hidden",
                        "rg -n foo ../notes.txt"):
            with self.subTest(command=command):
                self.check_fallback(command)
        self.assertFalse((self.project / "written").exists())

    def test_git_literal_paths_formats_and_revisions_need_no_python(self):
        quoted = self.project / "한글 폴더"
        quoted.mkdir()
        for command in (f"git -C '{quoted}' status --short",
                        'git log -3 --format=\'%h %s\'',
                        'git log --pretty="format:%h %s" -3',
                        "git diff HEAD~1 HEAD --stat", "git diff HEAD^2 abcdef0 --numstat",
                        "git diff 123abcd abcdef0 --name-only", "git log --oneline -1000"):
            with self.subTest(command=command):
                self.check_native(command)

    def test_git_unsafe_neighbors_keep_canonical_python(self):
        for command in ("git log --format='%h' --output=written",
                        "git log --pretty=oneline --exec=evil", "git log -0 --oneline",
                        "git log -1001 --oneline", "git log -3 -4 --oneline",
                        "git log --format='%h' --pretty=oneline",
                        "git log --format=\"$(touch written)\"",
                        "git log --format='%h'word", "git diff HEAD~1001 HEAD --stat",
                        "git diff HEAD~0 HEAD --stat", "git diff branch HEAD --stat",
                        "git diff HEAD~1 HEAD --ext-diff", "git -C '$HOME' status --short",
                        "git -c core.pager=evil log --oneline", "git status '--short'",
                        "git diff HEAD~1 HEAD --stat > written"):
            with self.subTest(command=command):
                self.check_fallback(command)
        self.assertFalse((self.project / "written").exists())

    def test_absolute_cd_queries_resolve_files_at_the_named_directory(self):
        target = self.project / "target && 한글"
        target.mkdir()
        (target / "only-there.txt").write_text("synthetic\n")
        for query in ("cat only-there.txt", "rg -n 'one|two' only-there.txt", "pwd",
                      "git status --short", "ls -la"):
            with self.subTest(query=query):
                self.check_native(f"cd '{target}' && {query}")
        self.check_native(f"cd\t'{target}'&&cat only-there.txt")

    def test_read_output_pipes_and_combined_scope_need_no_python(self):
        for query in ("rg -n 'one|two' notes.txt", "git log -3 --format='%h %s'",
                      "git diff HEAD~1 HEAD --stat", "cat notes.txt"):
            for suffix in ("head -n 20", "tail -n 0", "wc -l"):
                with self.subTest(query=query, suffix=suffix):
                    self.check_native(f"{query} | {suffix}")
        self.check_native(f"cd '{self.project}' && rg -n 'one && two|three' notes.txt | head -n 1000000")
        self.check_native("cat notes.txt|wc")
        self.check_native("cat notes.txt | head -n 20 | wc -l")
        self.check_native("git ls-files | rg -n foo | wc -l")

    def test_sequences_and_filters_need_no_python(self):
        (self.project / "src/other.txt").write_text("sample\n")
        for query in (
            "ls || pwd", "cat notes.txt || head -n 20 notes.txt",
            "cat notes.txt;sed -n '1,3p' notes.txt && grep -n sample notes.txt\nls -la",
            "git status && git log -3 --oneline;git diff --stat\ngit show --stat HEAD",
            "echo 'a; b && c|d' | grep -Ei 'a|b' | sed -n '1p' | wc -l",
            "cd src && cat other.txt | grep sample && head other.txt | tail -n 1",
            f"cd '{self.project}' && ls | head -n 2 && git diff | grep -v test | wc",
            "git status -sb; git log | head; git show HEAD | tail",
            "echo ready\n\npwd; cat notes.txt|rg 'a|b'|grep -F notes|wc -w",
        ):
            with self.subTest(query=query):
                self.check_native(query)

    def test_one_uncertain_step_replays_everything(self):
        for query in (
            "ls; cat notes.txt > written", "echo ready && ls 2>>written | wc",
            "ls; echo $(pwd)", "ls; echo `pwd`", "ls; echo \"$HOME\"", "ls; cat <(pwd)",
            "ls; cat <<EOF\nsample\nEOF", "ls & pwd", "ls && unknown | wc",
            "ls; grep --help notes.txt", "ls; git diff --out=written", "ls; cat missing >out",
            "ls || touch written", "ls;;pwd", "ls &&\npwd", "ls | | wc", "ls; ", "ls; echo 'open",
            "ls; echo '|' touch written", "ls; echo '>' written", "ls | grep '&&' | wc",
            "ls; rg -n '|' notes.txt", "ls; sed -n '1w written' notes.txt", "ls; cd src && pwd",
            "ls | grep ok | head -n 2 &", "ls | grep ok | wc --files0-from=notes.txt",
        ):
            with self.subTest(query=query):
                self.check_fallback(query)
        self.check_fallback("ls; pwd", tool_input={"command": "ls; pwd", "run_in_background": True})
        self.assertFalse((self.project / "written").exists())

    def test_sequence_checks_later_executables_and_codex_workdir(self):
        target = self.project / "src"
        (target / "grep").write_text("shadow")
        self.check_fallback("cd src && ls | grep sample | wc")
        command = "pwd; echo ready | grep sample | wc"
        transcript = self.base / "synthetic.jsonl"
        record = {"type": "function_call", "arguments": json.dumps({"cmd": command, "workdir": str(target)})}
        transcript.write_text(json.dumps({"payload": record}) + "\n")
        payload = request(self.project, command, transcript_path=str(transcript))
        args = self.launcher, self.base, self.project
        self.assertEqual(127, invoke(*args, "codex-pretool-gate", payload, PATH=str(self.empty)).returncode)
        self.assertEqual(0, invoke(*args, "claude-pretool-gate", payload, PATH=str(self.empty)).returncode)
        (self.project / "git").write_text("shadow")
        self.check_fallback("ls; git status")

    def test_worker_and_launcher_alias_decisions_are_not_bypassed(self):
        (self.project / "input.sh").write_text("codex exec synthetic\n")
        shadow = self.base / "shadow"
        shadow.mkdir()
        (shadow / "echo").symlink_to(self.launcher)
        for alias in ("claude-pretool-gate", "codex-pretool-gate"):
            for query, env in (
                ("ls; echo sh input.sh", {"MORU_HARNESS_MODE": "injected"}),
                ("ls; echo verify", {"PATH": os.pathsep.join((str(shadow), os.environ["PATH"]))}),
            ):
                with self.subTest(alias=alias, query=query):
                    args = self.launcher, self.base, self.project, alias, request(self.project, query)
                    expected = invoke(*args, backend="python", **env)
                    self.check_policy_output(expected.stdout, alias == "claude-pretool-gate" and "PATH" in env)
                    self.assertEqual(result(expected), result(invoke(*args, **env)))

    def check_policy_output(self, stdout, advisory):
        output = json.loads(stdout)["hookSpecificOutput"]
        if advisory:
            self.assertNotIn("permissionDecision", output)
            self.assertTrue(output["additionalContext"].startswith("Moru policy note:"))
        else:
            self.assertEqual("deny", output["permissionDecision"])

    def test_sequence_verdict_streams_and_state_match_on_fresh_inputs(self):
        (self.project / ".env").touch()
        (self.base / "orchard").mkdir()
        (self.base / "orchard/fruit").write_text("seed\n")
        for alias in ("claude-pretool-gate", "codex-pretool-gate"):
            for command, outcome in (
                ("git -C ../orchard status -sb && rg -n seed ../orchard/fruit", "silent"),
                ("ls ../orchard && cat ../orchard/fruit >written", "deny"),
                (f"git -C '../{self.project.name}' log --output=written", "unknown"),
                (f"git -C '../{self.project.name}' diff --output=written", "deny"),
                ("echo '---'; date -u; sleep 1; COLUMNS=80 ls -laT src 2> /dev/null", "silent"),
                ("rg --hidden -t py seed src | grep -aq seed", "silent"),
                ('ls; for f in notes.txt; do cat "$f"; done', "silent"),
                ('ls; for f in notes.txt; do cat "$f" >written; done', "deny"),
                ('for f in notes.txt; do cat "$f"; done', "silent"),
                ('for f in notes.txt; do cat "$f" >written; done', "deny"),
                ("git diff --no-index --numstat notes.txt ../orchard/fruit", "silent"),
                ("git log --raw --no-abbrev --format= HEAD -- notes.txt", "silent"),
                ("git diff --no-index --output=written notes.txt ../orchard/fruit", "deny"),
                ("LC_NUMERIC='C' df -g src | grep 'seed$'", "silent"),
                ("rg --hidden --pre=tool seed src", "unknown"),
                ("LC_MESSAGES=C ls 2> /dev/null >written", "deny"),
                ("printf '%s\\n' '---' && touch written", "deny"),
                ("cat notes.txt; git status && ls | grep notes | wc -l", "silent"),
                ("git -C . worktree list --porcelain 2>&1 | sort -u || true", "silent"),
                ("find . -name '*.rs' 2>/dev/null | awk '{print $1}'", "silent"),
                ("nl -ba notes.txt | head -19 | cut -c3-15 | tail -8", "silent"),
                ("rg -in acorn notes.txt | grep -A2 -o twig | head -c 337", "silent"),
                ("ls -lt src | tail -c 103", "silent"),
                (f"head -c 117 '{self.base}/grove/fruit'", "silent"),
                ("sed -n '1,3p' grove/fruit | wc -l", "silent"),
                ("cat grove/fruit || cat .env", "deny"),
                ("cat grove/fruit || touch written", "deny"),
                ("touch written", "deny"),
                ("python3 -m unittest suite", "deny"),
                ("type git", "silent"),
                ("grep -rn fruit src --include=*.seed | head -7", "silent"),
                ("rg -n fruit src/*.seed", "silent"),
                ("jq -sc 'map(select(.ripe == true)) | last' notes.txt", "silent"),
                ("jq -r '.items[:3][] | [.kind, .count] | @tsv' notes.txt", "silent"),
                ("jq -s 'map(.fruit)' notes.txt >written", "deny"),
                ("jq -r 'select(.a and .b) | .fruit' notes.txt", "silent"),
                ("cat notes.txt | jq 'map(select(.a or .b)) | last'", "silent"),
                ("jq 'select(.a and .b)' notes.txt >written", "deny"),
                ("jq 'select(.a or .b)' notes.txt | tee written", "deny"),
                ("git log --oneline main..HEAD", "silent"),
                ("git status --short -uall -- src && git rev-list --count main..feature/leaf", "silent"),
                ("git merge-base --is-ancestor HEAD main || git log --first-parent --date=short", "silent"),
                ("git branch --no-merged main --format='%(refname:short)'", "silent"),
                ("git for-each-ref --format='%(refname)' refs/heads | head -2", "silent"),
                ("git ls-tree -r --name-only HEAD && git remote get-url origin", "silent"),
                ("git diff feature/leaf...HEAD --output=written", "deny"),
                ("git branch --format='%(refname)' >written", "deny"),
                ("git log --date=iso --out=written", "unknown"),
                ("git diff --stat origin/main...HEAD", "silent"),
                ("git show abcdef1:notes.txt", "silent"),
                ("git log main..HEAD --out=written", "unknown"),
                ("git log main..HEAD >written", "deny"),
                ("ls -la ~/.moru | head -8", "silent"),
                ("cat ~/.moru/moru-root", "silent"),
                ("ls ~/.env", "deny"),
                ("rg -n agent_sub_run.py notes.txt", "silent"),
                ("git log -1 -- src/agent_sub_run.py", "silent"),
                ("cat grove/agent_sub_run.py >written", "deny"),
                ("rg -n fruit ./{src,notes.txt}", "silent"),
                ("cat grove/{twig,seed} >written", "deny"),
                ("ps -p 214,221 -o pid,ppid,lstart,comm=", "silent"),
                ("ps -p 214,221 -o pid,command >written", "deny"),
                ("grep fruit notes.txt -A2", "silent"),
                ("grep -n seed -r src --include=*.seed", "silent"),
                ("grep fruit notes.txt -A 2 >written", "deny"),
                ("echo worktree remove", "locks"),
                ("grep -r worktree remove --include=*.txt", "locks"),
                ("cat src/*.seed && touch written", "deny"),
                ("rg -n fruit src/*.seed --pre=tool", "unknown"),
                ("rg -i --pre=tool acorn notes.txt", "unknown"),
                ("head -17 .env | cut -c3-9", "deny"),
                ("ls || sort -uo written", "unknown"),
                ("ls | awk '{print $1}' 2>/dev/null", "unknown"),
                ("cat .env 2>/dev/null || true", "deny"),
                ("ls; cat .env | wc -l", "deny"),
                ("ls; git diff --output=written | wc", "deny"),
                ("ls; echo '|' touch written", "deny"),
                ("ls &&\npwd", "unknown"),
                (b'{"tool_name":"Bash",', "malformed"),
            ):
                with self.subTest(alias=alias, command=command):
                    payload = request(self.project, command) if isinstance(command, str) else command
                    expected = self.observe(alias, payload, "python")
                    actual = self.observe(alias, payload, "auto")
                    self.assertEqual(expected, actual)
                    streams, files = actual
                    if outcome == "silent":
                        self.assertEqual(((0, b"", b""), {}), actual)
                    elif outcome == "locks":
                        self.assertEqual((0, b"", b""), streams)
                        self.assertEqual({"project/.state.lock.lock": b"",
                                          "project/.run-registry.json.lock": b""}, files)
                    elif outcome in ("deny", "unknown"):
                        self.check_policy_output(streams[1], alias == "claude-pretool-gate" and outcome == "unknown")
                    else:
                        self.assertTrue(streams[1] or streams[2])
                        self.assertIn("state/index.json", files)

    def observe(self, alias, payload, backend):
        # Keep the same absolute project and pristine state for each backend.
        saved = Path(tempfile.mkdtemp(dir=self.base))
        state = saved / "state"
        output = invoke(self.launcher, self.base, self.project, alias, payload, backend=backend,
                        MORU_STATE_HOME=str(state), MORU_SCOPE_FIREWALL="1")
        (self.project / ".moru").rename(saved / "project")
        (self.project / ".moru").mkdir()
        files = {}
        for path in saved.rglob("*"):
            if path.is_file():
                content = path.read_bytes()
                if path.suffix == ".json":
                    content = json.loads(content)
                    # Independent invocations timestamp lesson writes separately.
                    if content.get("failure_type") == "prefinish_block":
                        self.check_lesson_clock(content, payload)
                    for field in ("created_at", "updated_at", "first_seen_at", "last_seen_at"):
                        if field in content:
                            datetime.fromisoformat(content[field])
                            content[field] = "<timestamp>"
                files[str(path.relative_to(saved))] = content
        return result(output), files

    def check_lesson_clock(self, lesson, payload):
        # A pair can straddle a rate-limit bucket or midnight. Verify each
        # clock-derived value against its own record before comparing the rest.
        from agent_block_lessons import RATE_LIMIT_SECONDS

        created = datetime.fromisoformat(lesson["created_at"])
        session = payload["session_id"] if isinstance(payload, dict) else "no_session"
        bucket = int(created.timestamp() // RATE_LIMIT_SECONDS)
        key = f"pretool_gate:{lesson['root_cause']}:{session}:{bucket}"
        self.assertEqual(lesson.pop("occurrence_keys"), [hashlib.sha256(key.encode()).hexdigest()[:16]])
        self.assertEqual(lesson.pop("recent_occurrences"), {created.date().isoformat(): 1})
        self.assertEqual(lesson["first_seen_at"], lesson["created_at"])
        self.assertEqual(lesson["last_seen_at"], lesson["created_at"])

    def test_scope_and_pipe_unsafe_neighbors_keep_canonical_python(self):
        prefix = f"cd '{self.project}'"
        for command in ("cd src && cat notes.txt", "cd - && pwd", f"{prefix}; pwd",
                        f"{prefix} && {prefix} && pwd", f"{prefix} && touch written",
                        f"{prefix} && cat notes.txt > written", "cd /moru-missing-directory-8231 && pwd",
                        f"CDPATH=/tmp {prefix} && pwd", f"cd -- '{self.project}' && pwd",
                        "cat notes.txt || head -n 20", "cat notes.txt |& head -n 20",
                        "cat notes.txt | head -n -1", "cat notes.txt | head -n 1000001",
                        "cat notes.txt | tail -f", "cat notes.txt | wc --files0-from=notes.txt",
                        "cat notes.txt | head -n 20 notes.txt", "cat notes.txt | head -n 20 > written",
                        "cat notes.txt | head -n 20 | wc -l > written", "touch written | head -n 1",
                        "cat notes.txt | head -n 20 && touch written", "cat notes.txt | awk '{print}'"):
            with self.subTest(command=command):
                self.check_fallback(command)
        self.assertFalse((self.project / "written").exists())

    def test_scoped_producer_and_pipe_consumer_shadows_keep_python(self):
        target = self.project / "target"
        target.mkdir()
        (target / "note.txt").write_text("synthetic\n")
        for directory, executable, command in (
                (target, "cat", f"cd '{target}' && cat note.txt"),
                (target, "head", f"cd '{target}' && cat note.txt | head -n 1"),
                (self.project, "head", f"cd '{target}' && cat note.txt | head -n 1"),
                (target, "git", f"cd '{target}' && git status --short")):
            shadow = directory / executable
            shadow.write_text("synthetic shadow\n")
            try:
                self.check_fallback(command)
            finally:
                shadow.unlink()

    def test_absolute_scope_preserves_codex_transcript_failure_boundary(self):
        target = self.project / "scope"
        target.mkdir()
        (target / "only-there.txt").write_text("synthetic\n")
        command = f"cd '{target}' && cat only-there.txt | head -n 2"
        transcript = self.base / "synthetic.jsonl"
        record = {"type": "function_call", "arguments": json.dumps({"cmd": command, "workdir": str(self.project)})}
        transcript.write_text(json.dumps({"payload": record}) + "\n")
        self.check_native(command, transcript_path=str(transcript))
        record["arguments"] = "not-json"
        transcript.write_text(json.dumps({"payload": record}) + "\n")
        payload = request(self.project, command, transcript_path=str(transcript))
        alias = "codex-pretool-gate"
        self.assertEqual(result(invoke(self.launcher, self.base, self.project, alias, payload, backend="python")),
                         result(invoke(self.launcher, self.base, self.project, alias, payload)))
        self.assertEqual(127, invoke(self.launcher, self.base, self.project, alias, payload,
                                   PATH=str(self.empty)).returncode)

    def test_codex_pipe_consumers_use_transcript_workdir_for_shadow_checks(self):
        target = self.project / "transcript-target"
        target.mkdir()
        (target / "notes.txt").write_text("synthetic\n")
        transcript = self.base / "synthetic.jsonl"
        for command in ("cat notes.txt | head -n 2", "git status --short | head -n 2"):
            record = {"type": "function_call", "arguments": json.dumps({"cmd": command, "workdir": str(target)})}
            transcript.write_text(json.dumps({"payload": record}) + "\n")
            self.check_native(command, transcript_path=str(transcript))
            shadow = target / "head"
            shadow.write_text("synthetic shadow\n")
            try:
                alias = "codex-pretool-gate"
                payload = request(self.project, command, transcript_path=str(transcript))
                self.assertEqual(result(invoke(self.launcher, self.base, self.project, alias, payload, backend="python")),
                                 result(invoke(self.launcher, self.base, self.project, alias, payload)))
                self.assertEqual(127, invoke(self.launcher, self.base, self.project, alias, payload,
                                           PATH=str(self.empty)).returncode)
            finally:
                shadow.unlink()

    def test_codex_workdir_only_operands_and_all_shadow_contexts(self):
        target=self.project/"selected workdir";target.mkdir()
        (target/"only.txt").write_text("data")
        transcript=self.base/"selected.jsonl"
        for directory,program,command in (
            (target,"cat","cat only.txt"),
            (target,"head","cat only.txt | head -n 1"),
            (target,"rg","cat only.txt | rg data"),
            (self.project,"head","cat only.txt | head -n 1"),
            (self.project,"git","git status --short")):
            record={"type":"function_call","arguments":json.dumps({"cmd":command,"workdir":str(target)})}
            transcript.write_text(json.dumps({"payload":record})+"\n")
            payload=request(self.project,command,transcript_path=str(transcript));alias="codex-pretool-gate"
            self.assertEqual((0,b"",b""),result(invoke(self.launcher,self.base,self.project,alias,payload,PATH=str(self.empty))))
            shadow=directory/program;shadow.write_text("shadow")
            try:
                expected=invoke(self.launcher,self.base,self.project,alias,payload,backend="python")
                self.assertEqual(result(expected),result(invoke(self.launcher,self.base,self.project,alias,payload)))
                self.assertEqual(127,invoke(self.launcher,self.base,self.project,alias,payload,PATH=str(self.empty)).returncode)
            finally:shadow.unlink()

    def test_codex_explicit_cd_overrides_selected_workdir_without_using_its_shadows(self):
        work=self.project/"metadata workdir";work.mkdir();(work/"head").write_text("irrelevant shadow")
        target=self.project/"explicit target";target.mkdir();(target/"only.txt").write_text("data")
        command=f"cd '{target}' && cat only.txt | head -n 1"
        transcript=self.base/"explicit-cd.jsonl"
        transcript.write_text(json.dumps({"payload":{"type":"function_call",
            "arguments":json.dumps({"cmd":command,"workdir":str(work)})}})+"\n")
        payload=request(self.project,command,transcript_path=str(transcript));alias="codex-pretool-gate"
        expected=invoke(self.launcher,self.base,self.project,alias,payload,backend="python")
        self.assertEqual((0,b"",b""),result(expected))
        self.assertEqual(result(expected),result(invoke(self.launcher,self.base,self.project,alias,payload,PATH=str(self.empty))))

    def test_rg_context_options_are_native_before_and_after_the_pattern(self):
        for command in ("rg -n -A 3 -B 1 'foo|bar' notes.txt", "rg -n -A0 foo notes.txt",
                        "rg -n foo notes.txt -C2", "rg -n --after-context=4 --before-context 1 foo src",
                        "rg -n --context 1000000 --glob='*.py' '^class ' src",
                        f"cd '{self.project}' && rg -n -C3 foo notes.txt | head -n 20"):
            with self.subTest(command=command):
                self.check_native(command)

    def test_rg_context_unsafe_and_unsupported_neighbors_keep_python(self):
        for command in ("rg -n -A foo notes.txt", "rg -n -A -1 foo notes.txt",
                        "rg -n -B+1 foo notes.txt", "rg -n -C1000001 foo notes.txt",
                        "rg -n --context=4294967296 foo notes.txt",
                        "rg -n --after-context= foo notes.txt", "rg --files -A3 src",
                        "rg -n foo -- notes.txt -A2", "rg -n -A 3 foo --pre=evil notes.txt",
                        "rg -n -C3 foo notes.txt > written"):
            with self.subTest(command=command):
                self.check_fallback(command)
        self.assertFalse((self.project / "written").exists())

    def test_rg_stdin_filters_are_native_without_filesystem_operands(self):
        for command in ("git ls-files | rg 'py|rs'", "rg --files | rg -n 'src|notes'",
                        "cat notes.txt | rg -C 2 foo",
                        f"cd '{self.project}' && git ls-files | rg --context=2 'notes|src'"):
            with self.subTest(command=command):
                self.check_native(command)
        for command in ("git ls-files | rg", "git ls-files | rg --files",
                        "git ls-files | rg -n foo notes.txt", "git ls-files | rg --pre=evil foo",
                        "git ls-files | rg -n foo --pre=evil", "git ls-files | rg -n --files",
                        "git ls-files | rg -n foo > written", "git ls-files | rg -n foo | tee written"):
            with self.subTest(command=command):
                self.check_fallback(command)
        self.assertFalse((self.project / "written").exists())

    def test_rg_filter_shadows_and_pattern_paths_keep_python(self):
        shadow = self.project / "rg"
        shadow.write_text("synthetic shadow\n")
        try:
            self.check_fallback("git ls-files | rg notes")
        finally:
            shadow.unlink()
        loop = self.project / "filter-loop"
        loop.symlink_to("filter-loop")
        self.check_fallback("git ls-files | rg 'filter-loop/child'")

    def test_rg_filters_validate_codex_normalized_workdir_metadata(self):
        target = self.project / "filter-workdir"
        target.mkdir()
        loop = target / "filter-loop"
        loop.symlink_to("filter-loop")
        command = "git ls-files | rg 'filter-loop/child'"
        transcript = self.base / "filter-transcript.jsonl"
        records = [
            {"type": "function_call", "arguments": json.dumps({"cmd": command, "workdir": str(target)})},
            {"type": "custom_tool_call", "input": 'tools.exec_command({cmd:"' + command + '",workdir:"' + str(target) + '"})'},
        ]
        for record in records:
            transcript.write_text(json.dumps({"payload": record}) + "\n")
            payload = request(self.project, command, transcript_path=str(transcript))
            alias = "codex-pretool-gate"
            self.assertEqual(result(invoke(self.launcher, self.base, self.project, alias, payload, backend="python")),
                             result(invoke(self.launcher, self.base, self.project, alias, payload)))
            self.assertEqual(127, invoke(self.launcher, self.base, self.project, alias, payload,
                                       PATH=str(self.empty)).returncode)


if __name__ == "__main__":
    unittest.main()
