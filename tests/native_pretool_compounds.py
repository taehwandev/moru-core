"""Seeded one-way differential for pretool_scope::seeded_compound_implication."""
import contextlib
import io
import json
import os
from pathlib import Path
import random
import sys
import tempfile
import time

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "scripts"), str(Path(__file__).resolve().parent)]
from native_pretool_support import environment, prepare, request


def generate(root):
    rng = random.Random(836128)
    pick = rng.choice
    reads = ("pwd", "ls", "git status", "ps -Ao pid,command", "git show --format= HEAD",
             f"cat '{root}/absent'", "cat notes", "ls 2>/dev/null", "ls 2>&1")
    hazards = ("touch out", "sort -o out", "git diff --output=out", "tee out", "cat >out",
               "ls 2>&1 >out", "echo $(touch out)", "echo $x", "cat *.txt", "ls & pwd",
               "ls # comment\ntouch out", "cd ..", "echo '|' touch out",
               r"echo x\; touch out", "ls <<EOF\nx\nEOF", "ls |& wc", "sed -i x notes",
               "ls >&out", "ls 2>/dev/nullx", "cat .env", "ls &&", "ls || touch out")
    for i in range(100_000):
        start = pick(("", "cd src; ", "cd src && ", "pwd && ", "ls; "))
        pipe = pick((" | head -", " | tail -n +", " | head -n ", " | tail -"))
        separator = pick(("; ", " && ", " || ", "\n", " | "))
        end = pick(reads if rng.randrange(60) == 0 else hazards)
        # Exercise doubtful syntax before, inside and after a valid pipeline.
        read = pick(reads)
        position = rng.randrange(10)
        if position < 6:
            yield f"{end}{separator}{start}{read}{pipe}{i + 1}"
        elif position < 9:
            yield f"{read}{separator}{end}{pipe}{i + 1}"
        else:
            yield f"{start}{read}{pipe}{i + 1}{separator}{end}"


def compare(base):
    env = environment(base)
    env.update(MORU_SCOPE_FIREWALL="1", MORU_LAUNCHER_BACKEND="python")
    os.environ.clear()
    os.environ.update(env)
    _, root = prepare(base)
    os.chdir(root)
    import claude_pretool_gate as gate

    for directory in (root, root / "src"):
        directory.mkdir(exist_ok=True)
        (directory / "notes").touch()
    commands = list(generate(root))
    print(root)
    for command in commands:
        print(json.dumps(command))
    sys.stdout.flush()
    admitted = json.loads(input())
    for i in admitted:
        payload = request(root, commands[i])
        cwd, tokens, simple = gate.bash_invocation(payload, root)
        assert gate.bash_command_kind(tokens, simple, cwd) == "read_only", i
        sys.stdin = io.StringIO(json.dumps(payload))
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = gate.main()
        assert (code, out.getvalue(), err.getvalue()) == (0, "", ""), i
    print(f"generated={len(commands)} admitted={len(admitted)} violations=0", file=sys.stderr)


if __name__ == "__main__":
    start = time.monotonic()
    with tempfile.TemporaryDirectory() as temp:
        compare(Path(temp).resolve())
    print(f"elapsed={time.monotonic() - start:.2f}s", file=sys.stderr)
