"""Compare the native scope with Python. Never run or print commands."""
from __future__ import annotations

import argparse
import collections
import contextlib
import fcntl
import functools
import io
import json
import os
from pathlib import Path
import random
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from native_pretool_support import environment, request
from native_session_profiles import profile

import agent_build_guard
import claude_bash_readonly as reader
import claude_pretool_cli_worker
import claude_pretool_gate as gate
import claude_pretool_publication as publication
import claude_process_guard
import moru_project_leader
import moru_visible_workers
from support.native_probe_transport import callback_scope

TEST = "pretool_process::edit::active_bash::tests::bound_scope_differential"


def interpreter_cases(i, pick):
    tag = "INPUT_" + str(i)
    quote = pick(["'", '"'])
    header = pick(["python3 -", "python3 -B -", "python3 -", "bash", "python3 -"])
    end = pick([tag, tag, tag, tag + " ", tag, " " + tag])
    body = pick(["print(3 // 2)", "pass", "print('~/repo/report')", "print('/tmp/note')",
                 "print('git push')", "print('codex exec task')", "print('$HOME')", "print(3)"])
    doc = f"{header} <<{quote}{tag}{quote}\n{body}\n{end}"
    target = f"test_module_{i}"
    runner = "python3 tools/agent_shell_run.py " + pick(["start --heavy", "run --passthrough", "start"])
    runner += f" --name job-{i} -- "
    module = "python3 -m unittest " + pick([target, f"discover -s tests -p {target}.py"])
    wrapped = runner + pick(["", "env PYTHONPATH=tests:scripts ", ""]) + module
    assigned = "PYTHONPATH=scripts:tests python3 -B " + pick([
        "work/report.py", "-W ignore work/report.py", f"-m unittest {target}", "-m unittest --out x",
        f"work/{target}.py", "work/report.py --config alt"])
    return pick([doc, doc + "\nhead -2 file", doc + "\n. worker.sh", wrapped, assigned,
                 wrapped + " && " + wrapped, assigned + " && git push",
                 doc + "\n" + doc, wrapped + " && cargo test", module])


def guard_cases(count, part):
    pick = random.Random(836128 + part).choice
    stages = ["git status", "cat skills/file", "echo skill", "rg skill .", "ls .", "head -2 notes",
              "command -v pkill", "k'ill' -9 0", "kill -9 -1", "killall app", "xargs kill",
              "eval 'pkill app'", "command -V cargo test", "python3 -m pytest", "env make",
              "command -v codex exec", "claude -p task", "echo . worker.sh", "echo source worker.sh",
              "echo $(kill 0)", "echo skill '", "bash -c 'pkill app'", "rg skills . worker.sh"]
    for i in range(count):
        if i % 4 == 0:
            yield interpreter_cases(i, pick)
            continue
        base = pick(["git diff -- skills/file", "rg skill .", "cat skills/file", "ls .", "echo skill",
                     r"rg 'skill\.name' .", "rg 'name|cargo test' .", "echo 'file|xcodebuild'",
                     r"df -h; rg 'skill\.name' .", r"which git && rg 'skill\.name' .",
                     "echo 'file|codex exec'", "echo 'word|kill -9 0'", "rg 'name'|cargo test"])
        sep = pick(["; ", " && ", " || ", "\n", " | "])
        left, right = (base, pick(stages)) if i % 2 else (pick(stages), base)
        yield f"{left}{sep}{right} | head -{i + 1}"


def guards(binary, count, part):
    from test_native_pretool_nonread import checkout, edits

    runtime = ("claude", "codex")[part % 2]
    leader = bool(part & 4)
    case = unittest.TestCase()
    with contextlib.ExitStack() as stack:
        stack.callback(case.doCleanups)
        g, flags = checkout(case, runtime, "active" if part & 2 else "none")
        if leader:
            edits.write(g.state / "hq/owner.json", dict(
                schema=1, kind="leader", state="running", sessionId=edits.SESSION))
        (g.project / "worker.sh").write_text("codex exec work\n")
        env = dict(environment(g.base), **flags)
        env.update(PWD=str(g.project), MORU_TEST_SCOPE_STREAM="1", MORU_LAUNCHER_BACKEND="python")
        if part & 2:
            env["MORU_TEST_ACTIVE"] = "1"
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        stack.enter_context(callback_scope())
        stack.callback(os.chdir, Path.cwd())
        os.chdir(g.project)
        rows = []
        for cmd in guard_cases(count, part):
            event = request(g.project, cmd)
            body = event["tool_input"]
            try:
                decisions = (claude_process_guard.unsafe_termination(cmd),
                             agent_build_guard.shell_kind(cmd),
                             claude_pretool_cli_worker.foreground_cli_worker_denial(event),
                             moru_visible_workers.denial("Bash", body, env, cwd=g.project),
                             moru_project_leader.denial("Bash", body, env, g.project))
                deny = any(decisions)
            except (OSError, ValueError, RuntimeError):
                deny = True
            rows.append(json.dumps([cmd, deny]))
        name = TEST.rsplit("::", 1)[0] + "::guard_differential"
        with binary.open("rb") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            result = subprocess.run([binary, "--exact", name, "--nocapture", "--test-threads=1"],
                                    input="\n".join(rows) + "\n", text=True, capture_output=True, check=True)
        stats = collections.Counter(line.split("guard ")[-1] for line in result.stdout.splitlines()
                                    if "guard " in line)
        print(part, count, dict(stats), flush=True)
        return int(stats["+"] + stats["-"] != count or bool(stats["+"]) == leader)


def layout(base):
    root = base / "한글 checkout"
    for path in (root, root / "nested", base / "outside", base / "home/repo"):
        (path / ".git/objects").mkdir(parents=True)
        (path / ".git/config").touch()
        (path / ".git/HEAD").write_text("ref: refs/heads/topic\n")
        (path / ".agents/shared").mkdir(parents=True)
        (path / ".agents/shared/worktree-policy.json").write_text(json.dumps({
            "schema_version": 1, "protected_branches": ["main"],
            "require_linked_worktree": False, "require_workflow_entry": True}))
    for path in (base / "home/.config", root / "work", base / "policy"):
        path.mkdir(parents=True)
        (path / "AGENTS.md").write_text("Moru\r\n")
    (root / "doc").symlink_to(base / "outside")
    (root / "cycle").symlink_to(root / "cycle")
    (root / "broken").symlink_to(base / "policy/missing")
    (root / "work/report.py").touch()
    (base / "tmp").mkdir()
    (base / "tmp/probe.py").touch()
    return root


def generated(base, count, part):
    choose = random.Random(914740 + part).choice
    paths = ["nested/f", "../outside/a", "../policy/문서", "doc/f", "broken/x", "./work/",
             "missing/../nested/", "config.json", "credentials", "secret", ".env.example",
             "한글 파일", "$OTHER/out", "$HOME/repo/log", "${HOME}/repo/log", "$UNSET/a",
             "~/repo/x", "~/.config/file", "src/.env", str(base / "tmp/f"), str(base / "outside")]
    programs = ["probe", "python3 work/report.py", "python -c 'print(1)'", "touch", "tee", "chmod",
                "node -e 'void(0)'", "cargo-watch", "python3 helper.py", "ls", "printf", "rg"]
    chains = ["", "cd work && ", "git -C work status && ", "pwd; ", "cat doc/f | ", "echo x\n"]
    tails = ["", " > output", " >> log", " 2>/dev/null", " && tee out", " | head", " || echo ok"]
    special = ["git push", "git add .", "python3 -m pytest", "python3 build-app.py",
               "python3 ../tmp/probe.py", "probe > /dev/null", "codex exec", "probe $(pwd)",
               "moru-hook finish", "rm -r .", "python3 agent_shell_run.py start -- git push",
               "probe cycle/out", "probe ${HOME%/}/x", "probe '", "pkill -f app", "probe \x60date\x60"]
    for i in range(count):
        if i % 11 == 0:
            yield choose(special)
            continue
        path = choose(paths)
        arg = choose([path, "--out=" + path, "cat '" + path + "'", "q=" + path, "arg:" + path])
        yield (choose(chains) + choose(programs) + " " + shlex.quote(arg) +
               " " + choose(["--flag", "data", "--id", "한글"]) + str(i % 47) + choose(tails))


def chains(count, part):
    pick = random.Random(914740 + part).choice
    stages = ["git rev-list --count main..HEAD", "git merge-base --is-ancestor main HEAD",
              "git ls-files --stage", "git ls-tree -r --name-only HEAD", "git ls-files --out=log",
              "git stash list --format=%gd", "git push", "sed -n '1,9p'", "sed -n 1,9p work/report.py",
              "sed -n 1,5p doc/file", "sed -n '1,2w out'", "sed -n 2,5p -i file", "echo skill",
              "command -v pkill", "rg skill .", "cat skills/file", "python3 -m pytest"]
    for i in range(count):
        path = pick(["work/file", "nested/file", "doc/file", "$HOME/repo/out", "../outside/file"])
        quote = pick(["'", '"'])
        script = f"python3 -c {quote}value = {i}\nprint(value){quote}"
        if i % 3 == 0:
            first = interpreter_cases(i, pick)
            second = pick(["head -2 file", "git push", "echo ok", "command -v pkill", "rg needle .",
                           f"cat {path}", "cargo test", "git status", "probe result"])
            yield first + ("\n" if "<<" in first else " && ") + second
            continue
        if i % 7 == 0:
            yield pick([r"rg 'skill\.name' .", "rg 'file|cargo test' .", "echo 'file|go test'",
                        "rg 'file' | cargo test", "command -v pkill"]) + f" | head -{i + 1}"
            continue
        other = pick([script, f"probe {path} {i}", f"probe {path} {i}",
                      "PYTHONPATH=scripts:tests python3 -B work/report.py"])
        stage = pick(stages)
        sep = pick(["; ", " && ", " || ", "\n", " | "])
        yield other + sep + stage if i % 2 else stage + sep + other


def sample(path, base, part, parts):
    for _, _, command, _, _ in json.loads(path.read_text())[:1774][part::parts]:
        yield re.sub(r"/Users/[^/\s]+", str(base / "home"), command)


def oracle(command, root):
    event = request(root, command)
    view = gate._call_scope(event, "Bash", root)
    ok = not (claude_process_guard.unsafe_termination(command)
              or agent_build_guard.shell_kind(command)
              or claude_pretool_cli_worker.foreground_cli_worker_denial(event)
              or moru_visible_workers.denial("Bash", event["tool_input"], os.environ, cwd=root)
              or publication.open_run_publication_hold(command, root=root, cwd=root))
    return [view.bash_kind, view.effective_cwd, view.command_cwd,
            view.syntax_is_simple, view.roots], ok


def compare(binary, cases, root):
    stats = collections.Counter()
    inputs = []
    for command in cases:
        try:
            view, ok = oracle(command, root)
        except (ValueError, OSError, RuntimeError):
            view, ok = None, False
        inputs.append(json.dumps([command, view, ok], default=str, ensure_ascii=False))
    # With two concurrent Python parts, run one Rust child at a time.
    with binary.open("rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        proc = subprocess.run([binary, "--exact", TEST, "--nocapture", "--test-threads=1"],
                              input="\n".join(inputs) + "\n", text=True, capture_output=True, check=True)
    results = [line.split("scope ", 1)[1] for line in proc.stdout.splitlines() if "scope " in line]
    if len(results) != len(inputs):
        raise ValueError("incomplete comparison")
    for index, result in enumerate(results):
        stats["total"] += 1
        if result == "-":
            stats["replay"] += 1
        elif result == "+":
            stats["equal"] += 1
        else:
            stats["different"] += 1
            stats.update(result[1:].split())
            if stats["different"] == 1:
                stats["first_index"] = index
    return stats


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("--part", type=int, default=0)
    parser.add_argument("--parts", type=int, default=3)
    parser.add_argument("--count", type=int, default=80000)
    parser.add_argument("--sample", type=Path)
    parser.add_argument("--guards", action="store_true", help="parts 0-7 select alias, run and leader")
    parser.add_argument("--chains", action="store_true")
    args = parser.parse_args()
    binary = args.binary.resolve()
    if args.guards:
        return guards(binary, args.count, args.part)
    previous = Path.cwd()
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        base = Path(tmp).resolve()
        root = layout(base)
        stream = sample(args.sample.resolve(), base, args.part, args.parts) if args.sample else \
            generated(base, args.count, args.part)
        if args.chains:
            stream = chains(args.count, args.part)
        env = environment(base)
        env.update(profile("claude-hook-app", root, "synthetic-pretool"), TMPDIR=str(base / "tmp"),
                   OTHER=str(base / "outside"), PWD=str(root), MORU_TEST_SCOPE_STREAM="1")
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        stack.enter_context(callback_scope())
        stack.callback(os.chdir, previous)
        os.chdir(root)
        if not args.sample:
            # Only stable filesystem lookups on this immutable synthetic tree.
            for owner, name in [(gate, "_owning_project"), (gate, "find_project_root"),
                                (gate, "throwaway_checkout"), (reader, "_resolve_launcher_or_executable")]:
                stack.enter_context(patch.object(owner, name, functools.lru_cache(4096)(getattr(owner, name))))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            stats = compare(binary, stream, root)
        print(args.part, dict(stats), flush=True)
        return int(bool(stats["different"] or not stats["equal"]))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        import traceback
        print(type(error).__name__, [(Path(f.filename).name, f.lineno)
                                   for f in traceback.extract_tb(error.__traceback__)])
        sys.exit(1)
