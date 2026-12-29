"""Seeded one-way differential for pretool_scope::seeded_compound_implication."""
import contextlib
import io
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import time

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "scripts"), str(Path(__file__).resolve().parent)]
from native_pretool_support import environment, prepare, request


def generate(root):
    rng = random.Random(836128)
    pick = rng.choice
    reads = ("pwd", "ls", "git status", "ps -Ao pid,command", "git show --format= HEAD",
             f"cat '{root}/absent'", "cat notes", "ls 2>/dev/null", "ls 2>&1",
             "git grep -n seed -- notes", "du -d 1 -h .", "ls src/absent", "sed -n 1p src/absent")
    hazards = ("touch out", "sort -o out", "git diff --output=out", "tee out", "cat >out",
               "ls 2>&1 >out", "echo $(touch out)", "echo $x", "cat *.txt", "ls & pwd",
               "ls # comment\ntouch out", "cd ..", "echo '|' touch out",
               r"echo x\; touch out", "ls <<EOF\nx\nEOF", "ls |& wc", "sed -i x notes",
               "ls >&out", "ls 2>/dev/nullx", "cat .env", "ls &&", "ls || touch out")
    targets = [root.parent / "outside", root.parent / "sibling", "nested", "linked",
               "missing", "~/gone/tree", root.parent / "missing/tree"]
    for i in range(100_000):
        if i < 800:
            target = targets[i % len(targets)]
            join = ("; ", " || ", "\n", " && ")[i // len(targets) % 4]
            body = pick(reads + hazards)
            yield f"cd {target}{join}{body} | head -{i + 1}"
            continue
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


def options():
    """Distinct commands, including clusters, option terminators and value traps."""
    programs = ("du", "df", "lsof", "sort")
    good = ("-hd2 -t 1G", "-hi", "-nP -p42", "-nr")
    traps = ("--out", "--compress-prog", "--pre", "--unk", "-o", "-T", "-D",
             "-uo", "-d-1", "-p--", "-d", "-t", "--output=x", "-Z", "-p", "-xZ")
    for i in range(200_000):
        row = i % len(programs)
        flag = good[row]
        bad = traps[i // 4 % len(traps)]
        variants = (f"{flag} {flag}", f"{flag} --", "-nPp2", "-d 2 -h",
                    "-t3M", "-p 3", "-h -h", "--")
        args = variants[i // 4 % len(variants)]
        if i // 32 % 32:
            args = (f"{bad} {args}", f"{args} {bad}", f"{flag} {bad} -2",
                    f"{flag} -- {bad}")[i // 128 % 4]
        yield f"{programs[row]} {args} notes | head -{i + 1}"


def inputs(root):
    rng = random.Random(836128)
    pick = rng.choice
    os.mkfifo(root / "fifo")
    (root / "secret-link").symlink_to(".env")
    (root / "notes").write_text("fixture")
    (root / "café").touch()
    names = ("notes", "missing", "a+b", "src/absent", ".hidden", "'two words'",
             "../sibling/notes", "../missing/item", f"'{root}/absent'", "src", "café",
             "cafe\u0301", "NOTES", "notes/", "fifo", "/dev/null", "linked/notes",
             "secret-link", ".ENV", ".env", "src/../notes", "'*.txt'", "'{a,b}'",
             "--output=out", "'-o'", "notes missing", "missing src/notes")
    readers = ("cat", "head -c 7", "tail -c 4", "grep -n seed", "rg -n seed",
               "ls -la", "wc -l", "sed -n 1p", "sort", "uniq", "nl -ba")
    hazards = (" >out", " | tee out", " --output=out", " -o out", " --pre=tool",
               " && touch out", " ; git push", " | sort -o out", " --exec=tool")
    for i in range(200_000):
        if i % 3:
            command = f"{pick(readers)} {pick(names)}"
        else:
            target = pick(("../sibling", "../missing", "linked", "../outside", "src",
                           "notes", "fifo", "secret-link", "../sibling/../outside"))
            command = f"git -C {target} {pick(('status -sb', 'log -1', 'diff --stat', 'worktree list'))}"
        if rng.randrange(40):
            command += pick(hazards)
        yield f"{command} | head -{i + 1}"


INSPECTIONS = (
    "jq -r '.. | strings' notes", "jq '.label, .count' notes",
    "jq 'to_entries | map(.key | split(\".\"))' notes",
    "jq 'objects | select(.label | startswith(\"x\"))' notes",
    r'grep -n "\"fruit\"\|seed" notes', r'rg --no-heading "\"pear\"" notes',
    "grep -n -e seed -e leaf notes", "rg --smart-case --files-with-matches leaf notes",
    "pgrep -fl 'seed|leaf'", "pgrep -x fruit", "uname -sm", "md5 -q notes",
    "cmp -s notes src/notes", "lsof -a -p 45 -d cwd", "lsof -nP -iTCP:8080 -sTCP:LISTEN",
    "git check-ignore -v -- notes", "git rev-parse main HEAD origin/main",
    "git diff --binary --unified=2 HEAD --", "git log -i --grep=seed --since=yesterday",
    "git grep -n -e seed -- notes",
)
INSPECTION_TRAPS = (
    "jq '.. | input' notes", "jq '.ok, env' notes", "jq '.ok, include \"file\"' notes",
    "jq -r -f notes", "jq 'strings, debug' notes", "jq 'split(input)' notes",
    r'grep "\"x\""; touch out', r'rg "\"x\"$(touch out)" notes',
    r'grep "a\\"; touch out; echo "b" notes', r'grep "x\" notes',
    "grep -e leaf -f notes", "grep -e -f notes", "grep seed -e leaf notes",
    "rg --no-heading --pre=tool notes", "rg --smart-case --hostname-bin=tool notes",
    "pgrep -F notes", "pgrep -fl -F notes", "pgrep -x seed extra", "uname -o",
    "md5 -s notes", "md5 -q linked/notes", "md5 fifo", "cmp notes .env",
    "cmp -s notes fifo", "cmp notes src/notes out", "lsof -d -Dout", "lsof -iTCP:1 -Dout",
    "lsof -iTCP:65536", "git check-ignore --stdin", "git check-ignore -v -- linked/notes",
    "git check-ignore -- fifo", "git check-ignore -- .env", "git rev-parse main HEAD --parseopt",
    "git diff --binary --ext-diff", "git diff --unified=3 --output=out",
    "git log --grep=seed --exec=tool", "git grep -e seed --open-files-in-pager=tool",
)


def inspections():
    rng = random.Random(836128)
    hazards = (" >out", " | tee out", " --output=out", " --pre=tool", " && touch out",
               " ; git push", " | sort -o out", " --exec=tool", " | sh", "\nrm notes")
    for i in range(200_000):
        prefix = rng.choice(("", "pwd && ", "ls; ", "LC_ALL=C ", "true || "))
        if i % 3 == 0:
            command = rng.choice(INSPECTION_TRAPS)
        else:
            command = rng.choice(INSPECTIONS)
            stem = f"seed{rng.randrange(10000)}"
            command = command.replace("seed", stem).replace("fruit", stem)
            command = command.replace("8080", str(rng.randrange(1, 65536)))
            command = command.replace("=2 ", f"={rng.randrange(1000)} ")
            command = command.replace("notes", rng.choice(("notes", "src/notes", "nested/notes")))
            if rng.randrange(32):
                hazard = rng.choice(hazards)
                at = rng.choice([j for j, ch in enumerate(command) if ch == " "] + [len(command)])
                command = command[:at] + hazard + command[at:]
        yield f"{prefix}{command} | head -{i + 1}"


READ_FORMS = (
    "git diff --no-index --numstat notes src/notes",
    "git diff --no-index --full-index absent/tree/notes notes",
    "git diff --no-index --stat -- notes src/notes",
    "git diff --no-index --name-only src/notes notes",
    "git log --format= --raw --no-abbrev --no-renames main -- src/notes",
    "git diff --cached --raw", "git diff --shortstat HEAD -- notes",
    "git rev-parse HEAD^ HEAD~ main", "df -g src", "ls -R src",
    "head -n12 notes", "tail -c13 notes", "cat notes | cut -d: -f1,3-5",
    "rg leaf notes -ni", "rg 'seed$|leaf$' notes -l", "grep -E '(seed$|leaf)' notes",
    "echo '-- section #2 --'", r"printf '%s\n' '== src/notes =='",
    "date -Iseconds", "date -R", "pwd -L", "pwd -P", "LC_NUMERIC='C' df -g src",
    'LC_ALL="C" grep seed notes', "GREP_COLOR=31 grep seed notes",
    'for f in notes src/notes; do echo "$f"; cat "$f" | head -2; done',
    'for d in src; do ls -la "$d"; done', "command -v git rg", "type grep",
    "seq 2 3 17", "diff -u notes src/notes", "diff -q src/notes notes",
)
FORM_TRAPS = (
    "git diff --no-index --out=out notes", "git diff --no-index --ext-diff notes src/notes",
    "git diff --no-index notes --output=out", "git diff --no-index --stat notes src",
    "git diff --no-index --numstat notes fifo", "git diff --no-index linked/notes notes",
    "git diff --no-index --full-index notes .env", "git diff --no-index -- /dev/null notes",
    "git diff --no-index notes src/notes out", "git -C src diff --no-index notes other",
    "git diff --shortstat --output=out", "git diff --raw -- linked/notes",
    "git log --format= --raw --textconv", "git log --no-abbrev --exec=tool",
    "git log --raw --format=%G?", "git log --raw -- linked/notes", "git rev-parse HEAD^ --parseopt",
    "df -gZ notes", "df -g fifo", "ls -R linked", "head -c1000001 notes",
    "tail -n3f notes", "head -c30 linked/notes", "cut -d, -f0 notes",
    "rg leaf notes -nz", "rg leaf -i --pre=tool", "rg leaf notes --hostname-bin tool",
    'rg "seed$HOME" notes', "grep 'x$' fifo", "grep 'x$' linked/notes", "grep 'x$' -f notes",
    "echo '--'word", "echo '-- $(touch out)'", "printf -v out '== label =='",
    "date -s tomorrow", "date -I 01010101", "pwd -P >out", "pwd -P extra",
    "PATH='src' ls", "GREP_OPTIONS='-f' grep seed notes", "LC_NUMERIC=$(touch out) df -g",
    'X=notes; cat "$X"', 'for f in notes linked/notes; do cat "$f"; done',
    'for f in notes fifo; do cat "$f"; done', 'for f in notes absent; do cat "$f"; done',
    'for f in notes .env; do cat "$f"; done', 'for f in notes; do cat "$f"; done; touch out',
    'for f in *; do cat "$f"; done', 'for f in notes; do cat "$f" >out; done',
    "command git push", "command -v -p git", "type -p grep", "seq -f seed 42",
    "diff -u notes linked/notes", "diff --output=out notes src/notes", "diff -q src notes",
)


def read_forms(part):
    """Split a single seeded stream by parity, with distinct numeric filters."""
    rng = random.Random(836128)
    hazards = (" --output=out", " --pre=tool", " >out", " | sh", " -Otool", " && touch out",
               " ; git push", " | sort -o out", " -f tool", " $(touch out)", "\nrm notes")
    for i in range(200_000):
        if i % 5 == 0:
            command = rng.choice(FORM_TRAPS)
        else:
            command = rng.choice(READ_FORMS).replace("seed", f"seed{rng.randrange(10000)}")
            command = command.replace("12 ", f"{rng.randrange(1_000_001)} ")
            command = command.replace("src/notes", rng.choice(("src/notes", "nested/notes")))
            if rng.randrange(12):
                at = rng.choice([j for j, ch in enumerate(command) if ch == " "] + [len(command)])
                command = command[:at] + rng.choice(hazards) + command[at:]
        if i % 2 == part:
            if command.startswith("for "):
                yield f"head -{i + 1} notes; {command}"
            else:
                yield f"{command} | head -{i + 1}"


def compare(base):
    env = environment(base)
    env.update(MORU_SCOPE_FIREWALL="1", MORU_LAUNCHER_BACKEND="python")
    os.environ.clear()
    os.environ.update(env)
    _, root = prepare(base)
    os.chdir(root)
    import claude_pretool_gate as gate

    for directory in (root, root / "src", root / "nested", base / "outside", base / "sibling"):
        directory.mkdir(exist_ok=True)
        (directory / "notes").touch()
    (root / "linked").symlink_to(base / "outside")
    for checkout in (base / "sibling", root / "nested"):
        subprocess.run(["git", "init", "-q", str(checkout)], check=True, capture_output=True)
        (checkout / "AGENTS.md").write_text("uses moru-hook\n")
    sweep = "--options" in sys.argv
    if "--forms" in sys.argv:
        os.mkfifo(root / "fifo")
        commands = list(read_forms(int(sys.argv[-1])))
    elif "--inspections" in sys.argv:
        os.mkfifo(root / "fifo")
        commands = list(inspections())
    else:
        commands = list(options() if sweep else inputs(root) if "--inputs" in sys.argv else generate(root))
    print(root)
    for command in commands:
        print(json.dumps(command))
    sys.stdout.flush()
    admitted = json.loads(input())
    if "--forms" in sys.argv:
        part = int(sys.argv[-1])
        assert not any((i * 2 + part) % 5 == 0 for i in admitted)
        for reader in {s.split()[0] for s in READ_FORMS}:
            assert any(commands[i].startswith(reader + " ") or
                       (reader == "for" and "; for " in commands[i]) for i in admitted), reader
    if "--inspections" in sys.argv:
        assert not any(i % 3 == 0 for i in admitted)
        for reader in {s.split()[0] for s in INSPECTIONS}:
            assert any(commands[i].startswith(reader + " ") for i in admitted), reader
    if sweep:
        assert {commands[i].split()[0] for i in admitted} == {"du", "df", "lsof", "sort"}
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
