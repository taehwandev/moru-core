"""Synthetic Bash traffic through both temporary stable launcher aliases."""
from __future__ import annotations

import contextlib
import io
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from native_pretool_support import encode, environment, invoke, prepare_bash, request, result

ALIASES = ("claude-pretool-gate", "codex-pretool-gate")
SILENT = (0, b"", b"")
READS = (
    r"LC_ALL=C grep -En '\bfoo\b|bar' notes 2>&1 | sort -u || true",
    "find . -maxdepth 2 -type f -name '*.rs' 2>/dev/null | sort | uniq -c",
    "git -C . worktree list --porcelain | awk '{print $1}'",
    "git -C src log -n 5 --oneline --decorate | head -n 3",
    "git diff --stat HEAD~1 HEAD -- src >/dev/null || git status -sb",
    "cat notes | sed -n '1,3p; 7,8p' | cut -d ':' -f 1 | tr 'a-z' 'A-Z'",
    "ls || pwd", "git branch -avv", "git branch --merged HEAD", "git branch --list 'topic/*'",
    "git rev-parse --short HEAD", "git rev-parse --abbrev-ref HEAD", "git rev-parse --git-dir",
    "git ls-files -z -- src", "git -C . diff --cached --name-only -- notes",
    "git show --stat --oneline HEAD", "git show HEAD:notes", "git log -1 --format='%h %s' -- notes",
    "git --no-pager diff -U3 HEAD -- notes", "git worktree list", "git branch",
    "NO_COLOR=1 git -C . status --short", "git diff -- notes # note",
    r'grep -E "foo\.rs|bar\b" notes', "rg -n 'foo|bar' notes 2>/dev/null || true",
    "printf '%s\\n' 'foo|bar' | sort -rn | uniq", "cat notes | jq -r '.items[] | .name'",
    "basename src/notes; dirname src/notes", "stat -f '%z' notes; file notes",
    "du -sh src && df -h .", "date -u +%Y-%m-%d; which git", "test -f notes && cat notes",
    "cat 'notes' # comment", "# first read\nls # next read\npwd",
    "find src -type f -not -path '*/target/*' -print", "sed -n '1p;3p' notes",
    "git ls-files --others --exclude-standard | sort | uniq -c | sort -nr",
    "git -C . show -s --format='%h %s' HEAD", "git log --oneline --max-count=5",
    "git ls-files | grep -E 'rs|py' || git status", "git diff --check 2>&1 || true",
)
UNSAFE = (
    "git -C . branch new", "git branch -D main", "git -C . worktree remove src",
    "git log --out=written", "git show --ext-dif", "git diff -Otool", "git ls-files --exec=tool",
    "git branch 2>/dev/null", "uniq notes 2>/dev/null", "ls | awk '{print $1}' 2>/dev/null",
    "ls | awk '{system(\"date\")}'", "ls | awk \"{print $1}\"", "ls | uniq notes written",
    "ls | sort -uo written", "ls | sort --compress-program=tool", "ls | sort --out=written",
    "find . -fls written", "find . -delete", "find . -execdir touch written +",
    "find . -ok tool +", "find . -fprintf written x", "find . -fprint0 written",
    "sed -n '1p;2w written' notes", "ls || touch written", "ls || true >written",
    "ls 2>&1written", "ls >/dev/nullx", "ls 2>/dev/null >written",
    "ls # ok\ntouch written", "ls && # skip\ntouch written", "git status # --output=written",
    "git branch # new", "ls | uniq # extra words", "printf -v output foo", "printf '%n' name",
    "date -s now", "file -C notes", "jq -f notes", "PATH=src ls", "X=notes; cat $X",
    "LC_ALL=$(touch written) ls", "ls | grep '||' touch written", "ls | grep 'x'word",
    r'grep "x\"; touch written" notes', "find . -name '-exec'", "git -C missing status",
    "git -C . -c alias.show=tool show", "ls || cat .env", "git branch -v new",
)


def corpus():
    suffixes = (
        "", " || true", " || ls", " 2>&1", " 2>/dev/null", " >/dev/null 2>&1",
        " # note", " | sort -u", "\npwd", " && git branch -vv",
        " || touch written", " && touch written", " | tee written", "\ntouch written",
        " # a\ntouch written", " # '", " >written", " 2>>written", " 2>&written",
        " >/dev/null;touch written", " | sort -Toops", " | uniq notes written",
        " $(touch written)", " `touch written`", " <(touch written)", " =(touch written)",
        " '||' touch written", ' ";" touch written', " 'unterminated", " '>' written",
        " --output=written", " --pre=touch", " | awk '{print $1 > \"written\"}'",
    )
    commands = {base + tail for base in READS for tail in suffixes}
    for bad in UNSAFE:
        commands.update(prefix + bad for prefix in (
            "", "ls || ", "pwd && ", "cat notes | ", "git status\n", "ls; ", "# note\n",
            "LC_ALL=C ", "git status 2>&1 || ", "test -e notes && ", "ls # ok\n", "ls | sort; ",
            "printf '%s' ok 2>/dev/null || ", "git -C . diff --stat && ", "pwd\n# next\n",
        ))
    return sorted(commands)


class NativeBashTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="bash-read-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.launcher, self.project = prepare_bash(self.base)
        if not self.launcher.with_name("moru-hook-native").is_file():
            self.skipTest("build pretool_bash with the queued Cargo runner")
        (self.project / "src").mkdir()
        (self.project / "notes").write_text("synthetic\n")
        (self.project / ".env").touch()
        spy = self.base / "python3"
        spy.write_text('#!/bin/sh\nprintf x >> "$HOME/calls"\n/bin/cat\nexit 73\n')
        spy.chmod(0o700)
        self.calls = self.base / "home/calls"
        self.calls.touch()
        self.path = os.pathsep.join((str(self.base), os.environ["PATH"]))

    def call(self, alias, raw, **kwargs):
        return result(invoke(self.launcher, self.base, self.project, alias, raw,
                             MORU_SCOPE_FIREWALL="1", **kwargs))

    def native(self, alias, raw):
        before = self.calls.stat().st_size
        outcome = self.call(alias, raw, PATH=self.path)
        count = self.calls.stat().st_size - before
        if count:
            self.assertEqual(1, count)
            self.assertEqual((73, raw, b""), outcome)
            return False
        self.assertEqual(SILENT, outcome)
        return True

    def test_common_readers_finish_without_python(self):
        for alias in ALIASES:
            for cmd in READS:
                with self.subTest(alias=alias, command=cmd):
                    self.assertTrue(self.native(alias, encode(request(self.project, cmd))))

    def test_uncertainty_replays_once_before_any_output(self):
        for alias in ALIASES:
            for cmd in UNSAFE:
                with self.subTest(alias=alias, command=cmd):
                    raw = b" " + encode(request(self.project, cmd)) + b"\n"
                    self.assertFalse(self.native(alias, raw))

    def test_generated_commands_never_hide_python_output(self):
        # Reuse imports for the full Python gate. Separate launcher tests check
        # fresh processes, state and malformed input with the forced backend.
        env = environment(self.base)
        env.update(MORU_LAUNCHER_BACKEND="python", MORU_SCOPE_FIREWALL="1")
        commands = corpus()
        self.assertGreaterEqual(len(commands), 2000)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.project)
        answered = visible = 0
        with patch.dict(os.environ, env, clear=True):
            import claude_pretool_gate
            for index, cmd in enumerate(commands):
                alias = ALIASES[index % 2]
                os.environ["MORU_PRETOOL_RUNTIME"] = alias.split("-")[0]
                raw = encode(request(self.project, cmd))
                out, err = io.StringIO(), io.StringIO()
                with patch.object(sys, "stdin", io.StringIO(raw.decode())), \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = claude_pretool_gate.main()
                quiet = (code, out.getvalue(), err.getvalue()) == (0, "", "")
                visible += not quiet
                if self.native(alias, raw):
                    answered += 1
                    self.assertTrue(quiet, (alias, cmd))
                elif cmd in READS:
                    self.fail((alias, cmd))
        self.assertGreater(visible, 500)
        self.assertGreater(answered, 100)
        print(f"commands={len(commands)} visible={visible} native={answered}", flush=True)


def benchmark():
    for alias in ALIASES:
        case = NativeBashTests()
        try:
            case.setUp()
            samples = {"auto": [], "python": []}
            inputs = [encode(request(case.project, cmd)) for cmd in READS[:6]]
            for raw in inputs:
                case.assertTrue(case.native(alias, raw))
            for round_number in range(10):
                for index, raw in enumerate(inputs):
                    order = ("auto", "python") if (round_number + index) % 2 else ("python", "auto")
                    for backend in order:
                        start = time.perf_counter_ns()
                        output = case.call(alias, raw, backend=backend)
                        samples[backend].append((time.perf_counter_ns() - start) / 1e6)
                        case.assertEqual(SILENT, output)
            medians = {key: round(statistics.median(values), 3) for key, values in samples.items()}
            print(alias, "pairs", len(samples["auto"]), "median ms", medians, flush=True)
            for index in range(len(inputs)):
                timings = {key: round(statistics.median(values[index::len(inputs)]), 3)
                           for key, values in samples.items()}
                print(alias, "input", index + 1, timings, flush=True)
        finally:
            case.doCleanups()


if __name__ == "__main__":
    if sys.argv[1:] == ["--benchmark"]:
        benchmark()
    else:
        unittest.main()
