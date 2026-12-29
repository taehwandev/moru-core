"""Synthetic Bash traffic through both temporary stable launcher aliases."""
from __future__ import annotations

import contextlib
import io
import json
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
FREQUENT = (
    "cat notes | head -17 | cut -c1-23", "tail -11 notes | head -7",
    "nl -ba notes | sed -n '2,9p'", "grep -n -A4 -B 2 'seed|fern' notes | head -12",
    "rg -in 'fern|leaf' notes | tail -14", "ls -lt src | head -c 317",
    "head -23 notes", "cat notes | tail -c 231", "cat notes | nl -ba | tail -8",
    "cut -c-19 notes", "cut -c3- notes", "cut -b1,4-7 notes", "cat notes | cut -f2,4",
    "ls -lat src", "ls -ld src", "ls -t .", "ls -A src", "ls -1 src",
    "grep -oE 'acorn|bark' notes", "grep -rn --include='*.seed' acorn src",
    "grep -C 3 -m2 twig notes 2>/dev/null | head -41 || true",
    "rg -n -i -g '*.seed' 'acorn|fern' src", "rg 'twig|bark' notes",
    "rg -l twig src", "rg -o 'acorn|fern' notes | sort -u",
    "rg -i --context=3 acorn notes", "cat notes | rg -iv twig",
    "sleep 3; ls -lat . | head -37", "ps -p 431 -o pid,ppid,etime",
    "ps -o stat=,comm= -p 472", "ps -axo pid,%cpu,rss | head -11",
    "jq -c '.[] | {sprout, count}' notes", "jq -rc '.items[] | select(.ripe == true)' notes",
    """jq -r '.[] | select(.type == "berry") | .fruit // empty' notes""",
)
ABSENT_READS = (
    "cat grove/fruit", "ls -lt grove/baskets | head -7", "cat grove/fruit notes",
    "sed -n '1,4p' grove/fruit", "rg -in acorn grove/baskets 2>/dev/null || true",
    "cat notes 'grove/red plum' | wc -l", "cd src && cat grove/fruit",
    "nl -ba grove/baskets/fruit", "find grove/trees -type f -name '*.seed'",
    "grep -En 'twig|leaf' grove/fruit || cat grove/bark",
    "jq -r '.items[]' grove/catalog", "du -sh grove/baskets", "tail -8 grove/fruit",
)
PATTERN_READS = (
    "grep -rn 'acorn|fern' src --include=*.seed", "grep -r --include=*.seed acorn src",
    "grep -rnE 'red|blue' src --include='*.seed' --include=*.txt | head -7",
    "grep -rn berry src --exclude=*.txt --exclude-dir=old", "grep -n fern src/*.seed",
    "rg -n 'red|green' src/*.seed src/*/items.txt | head -3", "rg -n 'sprout' ./n*",
    "cat src/*/notes | wc -l", "jq -r '.items[] | .name' src/*.json",
    "ls -lt src/*.txt | head -7", "sed -n '1,3p' src/*.seed", "du -sh src/*",
    "wc -l src/leaf*.seed", "tail -9 src/*.seed", "head -n 9 ./n*",
    "nl -ba src/*.seed | head -2", "file src/*.seed", "cd src && cat ./*.txt",
)
PROJECTIONS = (
    "jq -c 'select(.kind == \"leaf\" and .ready == true)' notes",
    "jq -r 'map(select(.a == 1 or .b == 2)) | last' notes",
    "cat notes | jq -r '.items[] | select((.a or .b) and .kind == \"seed\") | .name'",
    "jq -r '.[] | select(.a != null and (.b // false)) | .name' src/*.json",
    "jq 'select(.name == \"새싹 and 잎\" or .ok == true)' notes",
    "jq 'select(.name == \"or\" and .a and .b) | [.name, .id] | @tsv' notes",
    "jq -s 'map(select(.type == \"fruit\" and .ripe)) | last' notes | head -1",
    "jq -c 'select(.a or .b and .c)' notes 2>/dev/null",
    "jq -rc 'select(.a and .b) | {name,fruit}' notes",
    "jq 'select(.a or .b)' notes && LC_ALL=C git status --short",
    "jq 'select(.a and .b)' notes;pwd;ls",
    "jq -r '.items[:3][] | [.kind, .count] | @tsv' notes",
    "jq -sc 'map(select(.ripe == true)) | last' notes",
    "jq -c '{items: .fruit[1:5], n: (.fruit | length)}' notes",
    """cat notes | jq -r '.[] | .leaf // "missing"'""",
    """jq '.[] | select(.kind == "green apple") | {x: .fruit, seed}' notes""",
    "jq -sr 'sort_by(.name) | reverse | .[-1].key // null' notes",
    "jq -c '.items[]? | select(.kind != null) | [.kind, .tags[0]] | @csv' notes",
    """jq -s 'map(select(.fruit | test("apple|pear"))) | length' src/*.json""",
)
HISTORY = (
    "git status --short --untracked-files=all", "git status -uno --porcelain=v1",
    "git status --porcelain=v2 --branch -- src", "git status -sb -- notes",
    "git rev-list --left-right --count main...HEAD", "git rev-list --count HEAD",
    "git merge-base --is-ancestor HEAD main", "git merge-base main feature/leaf",
    "git rev-parse --verify feature/leaf", "git diff --stat origin/main...feature/leaf",
    "git log --oneline main..feature/leaf", "git log --first-parent --date=short --format='%h %ad %s' -4",
    "git branch --format='%(refname:short)'",
    "git for-each-ref --sort=-committerdate --format='%(refname:short) %(objectname:short)' refs/heads",
    "git -C src branch -a --contains HEAD", "git remote get-url origin", "git status -uall --short",
    "git status --untracked-files=no", "git status --untracked-files=normal",
    "git rev-list --count --left-right feature/leaf...main", "git ls-tree -r --name-only HEAD",
    "git ls-tree --name-only feature/leaf", "git log --merges --reverse --abbrev-commit --date=relative",
    "git log --date=iso-strict --pretty=oneline", "git show --date=local HEAD", "git show --date=iso HEAD",
    "git -C . branch --no-merged main --format='%(refname:short) %(subject)'",
    "git for-each-ref --format='%(refname) %(objectname)' refs/tags",
    "git for-each-ref --format='%(upstream:short) %(committerdate:short)' refs/remotes",
    "git branch --format='%(committerdate:relative) %(worktreepath)'",
    "git log --oneline -7 main", "git log --format='%h %s' main..HEAD",
    "git -C src log --stat HEAD~2...origin/main", "git log master -- notes",
    "git rev-parse --verify refs/heads/main", "git rev-parse origin/master",
    "git show abcdef1:src/fruit", "git show 'main:seed names'",
    "git diff --name-only origin/main...HEAD", "git diff main HEAD --stat",
    "git -C . diff --check HEAD~1..abcdef1 -- notes",
)
HOME_READS = (
    "ls -la ~/", "ls -lt ~/.moru | head -9", "cat ~/.moru/moru-root 2>&1",
    "rg -n fruit ~/.moru/bin | head -7", "grep -n seed ~/.moru/moru-root",
    "jq -s 'map(.item)' ~/data/*.json", "wc -l ~/garden/fruit", "ls ~/garden/*.txt",
)
WORKER_NAMES = (
    "rg -n agent_sub_run.py notes", "grep -F agent_sub_run.py notes | head -3",
    "git log -1 -- src/agent_sub_run.py", "cat grove/agent_sub_run.py 2>/dev/null",
)
FILE_LISTS = (
    "cat grove/{twig,seed}", "rg -n fruit ./{src,notes}", "ls -lt ./{notes,src}",
    "wc -l grove/notes.{md,txt}", "jq -r '.fruit' grove/{leaf,root}/*.json | head -2",
    "grep -n fruit grove/{a,b}/notes 2>&1 || true", "cat grove/{leaf,root}.txt | sort",
)
READS = (
    "grep -n fruit -A4 notes", "grep -E 'apple|pear' notes -B 3 -A2",
    "grep -n seed -r src --include=*.seed", "grep leaf src -R -n",
    "grep berry -m 2 src/*.seed -C3 2>/dev/null || true", "cat notes | grep fruit -A 1",
    "grep -F fruit notes -i src -B2", r"grep -E '\bseed\b|root' -r -n src",
    "ps -p 214,221 -o pid,ppid,lstart,comm=", "ps -o etime=,state= -p 205,271,288",
    "ps -ww -p 214,228 -o pid,command", "ps -axo pid,lstart,etime,command | head -3",
    "ps -axo pid,uid,tty,start,rss -m", "ps -ww -axo pid,etime,comm",
    "ps -axo pid,lstart,pcpu,comm -r | head -6",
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
) + FREQUENT + ABSENT_READS + PATTERN_READS + PROJECTIONS + HISTORY + HOME_READS + WORKER_NAMES + FILE_LISTS
UNSAFE = (
    "jq -c 'select(.kind == \"leaf\" and input)' notes",
    "jq -r 'map(select(.a == 1 or inputs)) | last' notes",
    "cat notes | jq -r '.items[] | select((.a or .b) and env) | .name'",
    "jq -r 'select(.a or $ENV)' notes",
    "jq 'select(.a and \"bad\\(input)\")' notes",
    "jq 'select(.a or .b) | include \"tool\"; .' notes",
    "jq 'select(.a or .b) | tool::run' notes",
    "jq 'select(.a and .b)' --from-file=tool notes",
    "jq -f tool 'select(.a and .b)' notes",
    "jq -s 'map(select(.a and .b))' --arg name value notes",
    "jq -rc 'select(.a and .b) | {fruit: input}' notes",
    "jq 'select(.a and .b)'word notes",
    "jq 'select(.a and .b)' notes >written",
    "jq 'select(.a or .b)' notes | sh",
    "jq 'select(.a and .b)' notes; touch written",
    "jq 'select(.a and .b)' missing --output=written",
    "jq 'select(.a and .b)' .env",
    "jq 'select(.a and )' notes",
    "jq 'select(.a or \"broken)' notes",
    "jq 'select(.a or .b = true)' notes",
    "jq 'select(.a and .b) | input_filename' notes",
    "jq 'select(.a or .b) | debug' notes",
    "jq 'select(.a and .b)' notes || git push",
    "jq 'select(.a or .b)' notes && touch written",
    "jq 'select(.a and .b)' notes | python3 -m example",
    "jq 'select(.a or .b)' notes; COLUMNS=90 touch written",
    "git status --untracked-files=all --out=written", "git status --untracked-files=maybe",
    "git status -uall -uno", "git status --porcelain=v2 -- --output=x", "git status --short -- ../outside",
    "git status --porcelain=v2 --branch >written", "git status -uno && touch written",
    "git rev-list --count --objects HEAD", "git rev-list --count --left-right HEAD...--output=written",
    "git rev-list --left-right --count HEAD...-Otool", "git rev-list --count main...HEAD --out=x",
    "git merge-base --is-ancestor HEAD --exec=tool", "git merge-base --is-ancestor HEAD main || git push",
    "git merge-base --fork-point main", "git merge-base main -Otool",
    "git ls-tree -r --name-only HEAD --output=x", "git ls-tree --name-only --exec=tool",
    "git rev-parse --verify --exec=bad", "git log --date=local --out=written",
    "git show --date=short --ext-diff", "git log --first-parent --exec=bad",
    "git log --reverse --textconv", "git log --date=format:exec HEAD",
    "git log --merges --abbrev-commit -Otool", "git diff --stat main...feature/../leaf",
    "git diff main..feature/-e --ext-diff", "git diff --stat feature/leaf --out=written",
    "git log feature//leaf", "git log feature/leaf.lock", "git log --oneline feature/leaf..--ext-diff",
    "git branch feature/leaf", "git branch --format='%(refname:short)' feature/leaf",
    "git branch --format='%(refname)' -D feature/leaf", "git branch --format='%(refname)' --delete main",
    "git branch -a --contains HEAD main", "git branch --no-merged main -f new",
    "git branch --format='%(refname)$(touch written)'",
    "git for-each-ref --format='%(unknown)' refs/heads",
    "git for-each-ref --shell --format='%(refname)' refs/heads",
    "git for-each-ref --format='%(refname)' refs/heads | sh",
    "git for-each-ref --format='%(refname)' --output=x", "git remote get-url origin && git push",
    "git remote set-url origin elsewhere", "git -C missing rev-list --count HEAD",
    "grep fruit notes -A", "grep fruit notes -B -n", "grep seed -A1000001 notes",
    "grep -n fruit notes -A -f tool", "grep fruit notes -A$(touch written)",
    "grep fruit notes -r -f tool", "grep fruit -r src --output=written",
    "grep seed -r src --include=*.txt | tee written", "grep fruit notes -r >written",
    "grep -F fruit notes '-A2'", "grep fruit -C2 missing --output=written", "grep fruit -R src --pre=tool",
    "grep fruit -r src -C2; git push", "grep fruit notes -R --exclude-from=tool",
    "grep fruit -A2 *", "grep fruit -r src -m2 -iL", "grep fruit -r src --",
    "ps -p 15,,17 -o pid", "ps -p 15, -o pid", "ps -p 15,-1 -o pid",
    "ps -p 15,1000001 -o pid", "ps -p 15,17 -o pid,command=bad", "ps -p 15,17 -o pid,env",
    "ps -p 15,$PID -o pid", "ps -p 15,$(touch written) -o pid", "ps -p 15,17 -o pid >written",
    "ps -ww -p 15,17 -o pid | xargs kill", "ps -axo pid,lstart -e", "ps -axo pid,lstart -r; rm notes",
    "cat 'grove/{a,b}'", "cat grove/{a,b}{c,d}", "cat grove/{a,{b,c}}", "cat grove/{a,}",
    "cat grove/{a,b", "cat grove/{1..4}", "cat grove/{a,b}/../notes", "cat grove/{..,src}",
    "cat ./{notes,missing}", "cat grove/{a,b} >written", "ls grove/{a,b}; touch written",
    "cat grove/.{env,seed}", "cat grove/{a,$b}", "cat grove/{a,$(touch written)}",
    "cat grove/{a,b}/**", "ls ~/grove/{a,b}", "git diff -- grove/{a,b}",
    "rg {--pre=tool,seed} notes", "rg -n fruit {--pre=tool,notes}", "rg -g grove/{a,b} fruit src",
    "rg -n grove/{a,b} notes", "uniq grove/{a,b}", "jq grove/{a,b} notes",
    "ls src/{1,2,3,4,5,6,7,8,9,10,11,12,13}", "sed -n grove/{a,b} notes",
    "echo python3 agent_sub_run.py", "ls; echo /usr/bin/python3 agent_sub_run.py retire-worktree",
    "echo 'py'thon3 agent_sub_run.py", r"echo py\thon3 agent_sub_run.py",
    "rg -n agent_sub_run.py notes | python3 agent_sub_run.py", "echo agent_sub_run.py retire-archives",
    "echo worker; python3 agent_sub_run.py list", "rg -n agent_sub_run.py notes --pre=tool",
    "cat grove/agent_sub_run.py >written", "rg -n agent_sub_run.py notes || git push",
    "cat grove/agent_sub_run.py; echo worktree remove", "echo agent_sub_run.py $(touch written)",
    "cat '~/.moru/moru-root'", 'ls "~/"', "ls ~root/", "ls ~+/", "ls ~//tmp",
    "ls ~/../notes", "ls ~/$NAME", "ls ~/{notes,other}", "ls ~/$(touch written)",
    "cat ~/.env", "cat ~/missing", "cat ~/garden/fruit >written", "ls ~/; git push",
    "git -C ~/ status", "cd ~/ && ls", "echo ~/", "rg -n ~/fruit notes",
    "rg --pre=tool twig ~/", "grep -n ~/ notes", "sed -n ~/ notes", "jq ~/ notes",
    "uniq notes ~/output", "ls ~/foo**", "ls ~/foo/../*.txt", "ls ~/foo*(e:touch:)",
    "git branch main", "git tag origin/main", "git show --stat main",
    "git log main...-Otool", "git log main..--output=written", "git log HEAD....main",
    "git log 'main'..HEAD", "git log main..HEAD --out=written", "git show main:../notes",
    "git show main:--output", "git show main:$(touch written)", "git show main:src/*",
    "git diff main..HEAD --ext-diff", "git diff origin/main HEAD --textconv",
    "git diff main..HEAD abcdef1", "git log '--oneline' main",
    "git log --oneline main || git push", "git rev-parse --verify -Otool",
    "git log main -- --output=written", "git show 'main:src/fruit' >written",
    "jq -sc 'map(input) | last' notes", "jq -s 'include \"tool\"; .a' notes",
    "jq -L src 'map(.leaf)' notes", "jq -sf tool notes", "jq --run-tests notes",
    "jq -s 'map(.x)' --arg name value notes", "jq -s 'map(.x)' -f tool",
    "jq -s 'map(.x)' '--from-file=tool'", "jq -s 'map(.x)' *.json",
    "jq -s 'map(.x)' ../src/*.json", "jq -s 'map(.x)' 'src/*.json'",
    "jq 'map(.x)' notes | sh", "jq -r '.[] | .name // env' notes",
    "jq '.[:2] | {field: (inputs)}' notes", "jq '.[] | select(.x = true)' notes",
    "jq -s 'map(.x)'word notes", "jq 'map(.name) | tool::run' notes",
    "jq 'map(.x) | last' notes --output=written", "jq -c 'map(.x)' .env",
    "jq 'map(.x)' notes; git push", "jq 'map(.x)' notes 2>&1 >written",
    "jq 'map(.x)' notes || rm notes", "jq 'map(.foo' notes",
    "jq -s '" + "map(" * 15 + ".fruit" + ")" * 15 + "' notes",
    "echo worktree remove", "ls -d branch", "rg -n worktree remove src/*.seed",
    "grep -rn worktree remove --include=*.txt", "cat src/*.seed; echo worktree remove",
    "grep -rn berry src --include=*.seed >written", "grep -n src/* notes",
    "grep -rn berry src --include=*.seed -f tool", "grep -n berry src --include=*.seed; git push",
    "grep -rn berry src --include=$(touch written)", "grep -rn berry src --include=*; rm notes",
    "rg -n berry *.txt", "rg -n berry -dir/*.txt", "rg src/*.txt notes",
    "rg -n berry src/* --pre=tool", "rg -g src/* berry notes", "rg -n berry src/**/leaf",
    "rg -n berry ../src/*", "rg -n berry src/*/../notes", "cat src/*(e:touch:)",
    "cat 'src/*.seed'", "cat src/*$WORD", "cat src/*$(touch written)", "cat src/* >written",
    "ls */*.txt", "ls src/* | uniq notes written", "uniq src/*.txt", "uniq notes src/*",
    "jq -f src/*", "jq src/* notes", "git diff -- src/*", "cd src/* && ls",
    "sed -n '1w written' src/*", "cat src/* | sort --compress-program=tool",
    "cat grove/fruit | tee written", "cat grove/fruit && touch written",
    "cat grove/fruit || cat .env", "ls grove/.env.local", "cat grove/../notes",
    "cat notes/child/fruit", "cat grove/fruit missing --output=written", "ls grove/baskets >written",
    "git -C grove/baskets status --out=written", "cd grove/baskets && pwd", "uniq notes grove/fruit",
    "rg --pre=tool twig grove/fruit", "find grove/baskets -exec touch written +",
    "head -1000001 notes", "tail -1f notes", "cat notes | tail -c -1",
    "cat notes | head -c 5 notes", "nl -ba missing --output=written", "nl -ba notes | sed -i x",
    "ls -lt src | cut -c1-3 >written", "cut -c5-2 notes", "cut -f1,,2 notes",
    "cut -c0 notes", "ls -d *", "ls -t . && touch written",
    "rg -i --pre=tool acorn notes", "rg -ni --pr tool acorn notes",
    "rg -in -g --pre=tool acorn notes", "rg --pre=tool", "rg -i -z acorn notes",
    "cat notes | rg -i acorn --pre tool", "rg -in acorn missing --output=written",
    "grep -n -A --output=written x notes", "grep -m2 -f tool notes",
    "grep -rn --include=\"$(touch written)\" x src", "grep -o '&&' touch written",
    "nl -ba notes # brief\ntouch written", "tail -7 .env", "rg -i acorn .env",
    "ps -p 437 -o command=bad", "ps -axo pid | xargs kill", "ps -p $PID -o rss",
    "sleep 1; touch written", "sleep 2 & ls", "sleep $SECONDS",
    "jq -rc 'import \"tool\" as tool; tool::apply' notes", "jq -f tool notes",
    "jq '.[] | select(.a == input)' notes", "jq '{a, env.X}' notes",
    "jq '.[] // (input)' notes", "jq -r '.[] | select(.a == \"x\")' notes >written",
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


class BashFixture(unittest.TestCase):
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

    def gate_state(self):
        return {p: p.read_bytes() for root in (self.project / ".moru", self.base / "state")
                for p in root.rglob("*") if p.is_file()}


class NativeBashTests(BashFixture):
    def test_inspection_profiles_and_replay(self):
        from native_pretool_compounds import FORM_TRAPS, INSPECTIONS, INSPECTION_TRAPS, READ_FORMS
        from native_session_profiles import PROFILES, profile

        (self.project / "src/notes").write_text("other")
        (self.project / "linked").symlink_to(self.project / "src")
        os.mkfifo(self.project / "fifo")
        for alias in ALIASES:
            names = [name for name in PROFILES if name.startswith(alias.split("-")[0] + "-")]
            for i, command in enumerate(INSPECTIONS + READ_FORMS):
                with self.subTest(alias=alias, command=command):
                    raw = encode(request(self.project, command))
                    env = profile(names[i % len(names)], self.project, "synthetic-pretool")
                    before = self.gate_state()
                    self.assertEqual(SILENT, self.call(alias, raw, backend="python", **env))
                    self.assertEqual(before, self.gate_state())
                    self.assertEqual(SILENT, self.call(alias, raw, PATH=self.path, **env))
                    self.assertEqual(before, self.gate_state())
            for command in INSPECTION_TRAPS + FORM_TRAPS:
                with self.subTest(alias=alias, command=command):
                    self.assertFalse(self.native(alias, encode(request(self.project, command))))
            for command, key in (("lsof -d cwd", "LSOFDEVCACHE"),
                                 ("git diff --no-index notes src/notes", "GIT_EXTERNAL_DIFF"),
                                 ("git diff --no-index notes src/notes", "GIT_CONFIG_GLOBAL"),
                                 ("git diff --shortstat HEAD", "GIT_CONFIG_SYSTEM"),
                                 ("git log --raw main", "GIT_CONFIG_PARAMETERS"),
                                 ("rg seed notes -i", "RIPGREP_CONFIG_PATH"),
                                 ("grep 'seed$' notes", "GREP_OPTIONS"),
                                 ("rg --no-heading leaf notes", "RIPGREP_CONFIG_PATH"),
                                 ("grep -e seed notes", "GREP_OPTIONS")):
                raw = encode(request(self.project, command))
                self.assertEqual((73, raw, b""), self.call(alias, raw, PATH=self.path, **{key: "notes"}))
        self.assertFalse((self.project / "out").exists())

    def test_literal_reader_inputs(self):
        os.mkfifo(self.project / "fifo")
        (self.project / "link").symlink_to(".env")
        (self.project / "outside").symlink_to(self.base)
        (self.project / "café").touch()
        reads = (
            "cat missing", "cat grove/fruit missing", "grep fruit -C2 missing",
            "nl -ba missing", "rg -in acorn missing", "ls missing", "ls; cat missing",
            "head -c 10 notes", "tail -c 7 missing", "cat café", "cat a+b",
            "jq 'select(.a and .b)' missing", "jq -s 'map(.x)' missing",
            "grep -n fruit src/*.seed missing", "cat ../orchard/fruit ../orchard/missing",
            "cat ../missing/fruit", "git -C ../missing status", "git -C ../missing log -1",
            "ls src/", "cat 'two words' .hidden", "sed -n '1,5p' missing",
        )
        refused = (
            "cat fifo", "cat /dev/null", "cat link", "ls outside", "git -C outside status",
            "cat notes/", "cat notes/.", "cat notes/../missing", "cat .ENV", "cat .Env.local",
            "cat cafe\u0301", "cat 'a*'", "cat '{a,b}'", "cat '+a'", "cat '-o'",
            "sort missing -o out", "uniq missing out", "git -C ../missing diff --output=out",
            "git -C notes status", "rg seed missing --pre=tool", "cat state.json",
            "ls\ncat missing", "cd src && cat missing", 'cat "$FILE"', "cat missing >out",
        )
        for alias in ALIASES:
            before = self.gate_state()
            for cmd in reads:
                raw = encode(request(self.project, cmd))
                self.assertEqual(SILENT, self.call(alias, raw, backend="python"), cmd)
                self.assertTrue(self.native(alias, raw), cmd)
            for cmd in refused:
                self.assertFalse(self.native(alias, encode(request(self.project, cmd))), cmd)
            self.assertEqual(before, self.gate_state())
            self.assertFalse((self.project / "out").exists())

    def test_reader_table_and_qualified_inputs(self):
        reads = (
            "du -hd2 -t 1G src", "df -hi -- .", "lsof -nPp42",
            "sort -gnr notes | head -3", "find . src -maxdepth 1 -size +2M",
            "git --no-optional-locks status --short", "git rev-parse HEAD main",
            "git -C grove/baskets status", "git grep -nIw seed -- notes",
            "rg -N -m3 seed ../absent/notes", "sed -n 1p ../absent/notes",
        )
        (self.project / "alias").symlink_to("absent")
        doubtful = (
            "du -d -h src", "df --out notes", "lsof -D ucache",
            "sort -nrofile notes", "sort --comp tool notes", "sort -- -o notes",
            "find . src -exec tool", "git -C gone/tree diff --out=notes",
            "git grep -nOtool seed", "rg -N --pre tool notes",
            "git -C alias/dir status", "ls; X=notes; cat $X",
        )
        for alias in ALIASES:
            before = self.gate_state()
            for cmd in reads:
                raw = encode(request(self.project, cmd))
                self.assertEqual(SILENT, self.call(alias, raw, backend="python"), cmd)
                self.assertTrue(self.native(alias, raw), cmd)
                self.assertEqual(before, self.gate_state(), cmd)
            for cmd in doubtful:
                self.assertFalse(self.native(alias, encode(request(self.project, cmd))), cmd)

    def test_compound_read_parity_without_python(self):
        from test_claude_pretool_gate import _write_preflight

        (self.project / ".gitignore").write_text(".moru/\n")
        (self.project / "src/notes").touch()
        (self.base / "home/trees").mkdir()
        (self.base / "home/trees/notes").touch()
        (self.base / "home/trees/target-only").touch()
        empty = self.base / "empty"
        empty.mkdir()
        commands = (
            "cd src; cat notes 2>/dev/null | tail -n +2 | sort | wc -l",
            f"cat '{self.project}/absent' 2>&1 | head -3; pwd",
            "cd src && ps -Ao pid,command | head -3 && git show --format= HEAD | wc",
            "cd ~/trees; cat notes | head -3",
            "cd ~/trees && pwd; cat target-only",
            "sed -n '1p' src/absent; ls src/absent; du -d 1 -h .",
            "git grep -n seed -- notes | head -3",
            f"git -C {self.base}/absent status | wc",
            "cd ~/gone/tree; echo ---; du -d 1 . | sort",
            f"git -C {self.base}/gone/tree status --short | wc",
            f"cd {self.base}/gone/tree && ls || pwd",
        )
        for alias in ALIASES:
            with patch.dict(os.environ, environment(self.base), clear=True):
                _write_preflight(self.project, alias, command="analysis", read_only=True,
                                 runtime=alias.split("-")[0])
            before = self.gate_state()
            self.assertTrue(before)
            for cmd in commands:
                raw = encode(request(self.project, cmd, session_id=alias))
                expected = self.call(alias, raw, backend="python")
                self.assertEqual(SILENT, expected)
                self.assertEqual(before, self.gate_state())
                self.assertEqual(expected, self.call(alias, raw, PATH=str(empty)))
                self.assertEqual(before, self.gate_state())

    def test_compound_doubts_replay_original_bytes(self):
        src = self.project / "src"
        (src / "only").touch()
        (src / "nested").mkdir()
        (src / "nested/.git").touch()
        (src / "external").symlink_to(self.base)
        (src / "other").mkdir()
        (src / "other/AGENTS.md").touch()
        (src / "tail").symlink_to(self.launcher)
        for directory in (src / "nested", src / "other", self.base):
            (directory / "pwd").symlink_to(self.launcher)
        cases = {
            "checkout shadow": "cd src/nested && pwd", "project shadow": "cd src/other && pwd",
            "outside shadow": f"cd {self.base} && pwd", "link": "cd src/external && pwd",
            "relative": "cd src && cat notes", "failed cd": "cd src; cat only",
            "skipped": "cd src && ls || touch only", "shadow": "cd src; ls | tail -n +2",
            "pager": "git grep -Otool seed | head",
            "quote": "ls; echo '|' touch out", "escape": r"ls; echo x\; touch out",
            "comment": "ls # ok\ntouch out", "newline": "ls\ntouch out",
            "substitution": "ls; echo $(touch out)", "variable": "ls; cat $x",
            "glob": "ls; cat *.txt", "heredoc": "ls; cat <<EOF\nx\nEOF",
            "background": "ls & pwd", "file": "ls | tail -n +2 >out",
            "append": "ls 2>>out | wc", "duplicate": "ls 2>&1out | head",
            "near null": "ls 2>/dev/nullx | head", "late write": "cd src; ls | wc; touch out",
            "sort output": "ls | sort -o out", "git output": "git show --format= --output=out | wc",
            "secret": f"cat '{self.project}/.env' | wc",
            "missing fallback": "cd ~/gone/tree && ls || touch out",
            "missing secret": f"cd {self.base}/gone/tree && cat .env | head -756",
            "missing newline": "cd ~/gone/tree && ls\ntouch out",
            "missing sequence": "cd ~/gone/tree; ls; touch out",
            "git write": f"git -C {self.base}/gone/tree add notes",
            "home substitution": "cd ~/$(touch out); pwd",
            "home traversal": "cd ~/../outside; pwd",
            "depth redirect": "du -d 1 . > out",
        }
        for alias in ALIASES:
            for name, command in cases.items():
                with self.subTest(alias=alias, case=name):
                    raw = b" " + encode(request(self.project, command)) + b"\n"
                    self.assertFalse(self.native(alias, raw))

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

    def test_unsupported_program_replays_before_transcript_io(self):
        # Opening the FIFO would wait for a writer. The launcher must hand
        # these commands straight to the Python spy without any such read.
        transcript = self.base / "unread"
        os.mkfifo(transcript)
        for cmd in ("python3 -m unittest suite", "node inspect.js", "cargo test",
                    "  sh -c 'ls'", "for i in 1 2; do echo item; done", "touch written"):
            payload = request(self.project, cmd, transcript_path=str(transcript))
            raw = b" \t" + encode(payload) + b" \n"
            for alias in ALIASES:
                with self.subTest(alias=alias, command=cmd):
                    self.assertFalse(self.native(alias, raw))

    def test_early_replay_preserves_large_requests_and_soft_failure(self):
        for alias in ALIASES:
            for size, soft in ((1, "1"), (1024 * 1024, "0")):
                raw = b" " + encode(request(self.project, "node inspect.js", extra="a" * size)) + b"\n"
                before = self.calls.stat().st_size
                actual = self.call(alias, raw, PATH=self.path, MORU_HOOK_SOFT_FAIL=soft)
                self.assertEqual((0 if soft == "1" else 73, raw, b""), actual)
                self.assertEqual(self.calls.stat().st_size, before + 1)

    def test_reader_options_keep_operand_and_pipeline_shadow_checks(self):
        (self.project / "link").symlink_to("link")
        (self.project / "src/cut").symlink_to(self.launcher)
        (self.project / "src/ps").symlink_to(self.launcher)
        (self.project / "src/grep").symlink_to(self.launcher)
        (self.project / "nl").write_text("fixture")
        for alias in ALIASES:
            for cmd in ("head -13 link", "rg -i sprout link", "cat notes | nl -ba",
                        "cat link/agent_sub_run.py", "rg -n agent_sub_run.py notes | nl -ba",
                        "cd src && ps -p 214,221 -o pid,lstart",
                        "grep fruit link -A2", "cd src && grep fruit -r .",
                        "cd src && ls -lt | cut -c1-18"):
                with self.subTest(alias=alias, command=cmd):
                    raw = b"\t" + encode(request(self.project, cmd)) + b" \n"
                    self.assertFalse(self.native(alias, raw))

    def test_projection_paths_and_shadowed_pipeline_keep_the_original_request(self):
        (self.project / "circle").symlink_to("circle")
        (self.project / "linked").symlink_to("src")
        (self.project / "src/jq").symlink_to(self.launcher)
        for alias in ALIASES:
            for cmd in ("jq -s 'map(.x)' circle/notes", "cat notes | jq 'map(.x)' notes",
                        "jq 'select(.a and .b)' circle/notes", "cd src && jq 'select(.a or .b)' ./a*",
                        "cd linked && jq -s 'map(.x)' ./*.json", "jq -s 'map(.x)' missing --output=written"):
                self.assertFalse(self.native(alias, b" " + encode(request(self.project, cmd)) + b"\n"))

    def test_history_keeps_directory_and_program_checks(self):
        (self.project / "circle").symlink_to("circle")
        (self.project / "linked").symlink_to("src")
        (self.project / "src/git").symlink_to(self.launcher)
        for alias in ALIASES:
            for cmd in ("git -C circle log main", "cd linked && git log main..HEAD",
                        "cd src && git diff origin/main...HEAD", "git -C missing show main:notes"):
                self.assertFalse(self.native(alias, b" " + encode(request(self.project, cmd)) + b"\n"))

    def test_worker_retirement_mentioned_as_arguments_still_denies(self):
        script = Path(__file__).resolve().parents[1] / "scripts/agent_sub_run.py"
        for alias in ALIASES:
            for action in ("retire-worktree", "retire-archives"):
                cmd = f"echo python3 '{script}' {action}"
                raw = b" " + encode(request(self.project, cmd)) + b"\n"
                expected = self.call(alias, raw, backend="python")
                self.assertEqual("deny", json.loads(expected[1])["hookSpecificOutput"]["permissionDecision"])
                self.assertFalse(self.native(alias, raw))
                self.assertEqual(expected, self.call(alias, raw))

    def test_home_names_are_operands_only_and_links_replay(self):
        home = self.base / "home"
        (home / "--pre").touch()
        (home / "linked").symlink_to(self.project)
        (home / "circle").symlink_to("circle")
        (self.project / "src/ls").symlink_to(self.launcher)
        for alias in ALIASES:
            for cmd in ("rg -n fruit ~/--pre", "ls ~/--*"):
                raw = encode(request(self.project, cmd))
                self.assertEqual(SILENT, self.call(alias, raw, backend="python"))
                self.assertTrue(self.native(alias, raw))
            for cmd in ("ls ~/linked", "cat ~/linked/notes", "ls ~/circle/*.txt",
                        "cd src && ls ~/", "ls ~/linked/*", "rg -n seed ~/--pre --pre=tool"):
                self.assertFalse(self.native(alias, b" " + encode(request(self.project, cmd)) + b"\n"))

    def test_pattern_readers_require_safe_prefix_arguments_and_environment(self):
        (self.project / "cycle").symlink_to("cycle")
        (self.project / "src/--pre=tool").touch()
        (self.project / "src/--pre").touch()
        (self.project / "src/seed").touch()
        for alias in ALIASES:
            raw = encode(request(self.project, "grep seed -r src/--*"))
            self.assertEqual(SILENT, self.call(alias, raw, backend="python"))
            self.assertTrue(self.native(alias, raw))
            raw = encode(request(self.project, "rg -n fruit src/{--pre,seed}"))
            self.assertEqual(SILENT, self.call(alias, raw, backend="python"))
            self.assertTrue(self.native(alias, raw))
            for command in ("cat ./{notes,cycle}", "rg -n fruit ./{src,cycle}/*.txt",
                            "cat grove/{a,b} | head -2; touch written"):
                self.assertFalse(self.native(alias, encode(request(self.project, command))))
        (self.project / "src/fruit.seed").touch()
        (self.project / "src/rg").symlink_to(self.launcher)
        for alias in ALIASES:
            for cmd, key in (("rg -n fruit src/*", "RIPGREP_CONFIG_PATH"),
                             ("grep -rn fruit src --include=*.seed", "GREP_OPTIONS")):
                raw = encode(request(self.project, cmd))
                self.assertTrue(self.native(alias, raw))
                self.assertEqual(SILENT, self.call(alias, raw, backend="python"))
                before = self.calls.stat().st_size
                self.assertEqual((73, raw, b""), self.call(alias, raw, PATH=self.path, **{key: "fixture"}))
                self.assertEqual(before + 1, self.calls.stat().st_size)
            for cmd in ("cat cycle/*", "rg -n seed notes/*", "cd src && rg -n seed ./*",
                        "grep -n fruit src/*.seed missing --output=written"):
                self.assertFalse(self.native(alias, encode(request(self.project, cmd))))

    def test_absent_subtree_requires_a_resolvable_directory_and_every_stage(self):
        (self.project / "loop").symlink_to("loop")
        (self.project / "dangling").symlink_to("grove")
        (self.project / "cut").symlink_to(self.launcher)
        (self.project / "linked").symlink_to("src")
        for alias in ALIASES:
            for cmd in ("cat loop/dir/fruit", "ls dangling/dir/fruit", "cat grove/fruit loop",
                        "cat grove/fruit | cut -c1-3", "cat linked/fruit", "cat grove/./",
                        "cat grove/" + "w" * 256, "cat " + "w" * 256 + "/fruit"):
                with self.subTest(alias=alias, command=cmd):
                    raw = b" " + encode(request(self.project, cmd)) + b"\n"
                    self.assertFalse(self.native(alias, raw))
            query = encode(request(self.project, "cat linked/grove/fruit"))
            self.assertFalse(self.native(alias, query))
            self.assertEqual(SILENT, self.call(alias, query, backend="python"))
        # A link still requires replay after its target directory appears.
        (self.project / "src/grove").mkdir()
        for alias in ALIASES:
            self.assertFalse(self.native(alias, query))

    def test_absent_subtree_does_not_change_active_read_only_run(self):
        from test_claude_pretool_gate import _write_preflight

        (self.project / ".gitignore").write_text(".moru/\n")
        for alias in ALIASES:
            with patch.dict(os.environ, environment(self.base), clear=True):
                _write_preflight(self.project, alias, command="analysis", read_only=True,
                                 runtime=alias.split("-")[0])
            before = self.gate_state()
            self.assertTrue(before)
            raw = encode(request(self.project, "cat grove/fruit", session_id=alias))
            self.assertEqual(SILENT, self.call(alias, raw, backend="python"))
            self.assertEqual(before, self.gate_state())
            self.assertTrue(self.native(alias, raw))
            self.assertEqual(before, self.gate_state())
            write = encode(request(self.project, "cat grove/fruit || touch written", session_id=alias))
            self.assertFalse(self.native(alias, write))
            self.assertEqual(before, self.gate_state())
            for session in (alias, "another-session"):
                for command in ("grep -rn fruit src --include=*.seed", "rg -n seed src/*.seed",
                                "jq -s 'map(.fruit) | last' notes", "git log --oneline main..HEAD",
                                "ls -lt ~/.moru", "rg -n agent_sub_run.py notes",
                                "cat grove/{twig,seed}", "ps -p 214,221 -o pid,lstart",
                                "grep fruit notes -A2"):
                    raw = encode(request(self.project, command, session_id=session))
                    self.assertEqual(SILENT, self.call(alias, raw, backend="python"))
                    self.assertTrue(self.native(alias, raw))
                    self.assertEqual(before, self.gate_state())
                    for suffix in (" >written", " && git push", "; rm notes"):
                        raw = encode(request(self.project, command + suffix, session_id=session))
                        self.assertFalse(self.native(alias, raw))
                        self.assertEqual(before, self.gate_state())

    def test_absolute_byte_counts_and_both_possible_cd_directories(self):
        other = self.base / "orchard"
        other.mkdir()
        sample = other / "fruit"
        sample.write_text("berry\n")
        (other / "tail").symlink_to(self.launcher)
        (self.project / "cut").symlink_to(self.launcher)
        for cmd, native in (
            (f"head -c 139 '{sample}'", True), (f"tail -c 273 '{sample}'", True),
            (f"head -c 217 '{other}/bin/fruit'", True), (f"tail -c 91 '{other}/bin/fruit'", True),
            (f"cd {other}; ls -lt | head -23", True),
            (f"cd {other}; nl -ba '{sample}' | head -3", True),
            (f"cd {other}; head -7 fruit", False), (f"cd {other}; head -3 notes", False),
            (f"cd {other}; ls | tail -4", False), (f"cd {other}; ls | cut -c1-4", False),
            (f"cd {other}; ls || touch written", False), ("cd src; ls -lt", True),
            (f"head -c 42 '{sample}' >written", False), (f"tail -c 41 '{other}/missing'", True),
            (f"head -c 1000001 '{sample}'", False),
        ):
            for alias in ALIASES:
                with self.subTest(alias=alias, command=cmd):
                    raw = b" " + encode(request(self.project, cmd)) + b"\n"
                    self.assertEqual(native, self.native(alias, raw))
                    if native:
                        self.assertEqual(SILENT, self.call(alias, raw, backend="python"))

    def test_escaped_codex_command_can_only_shortcut_without_workdir(self):
        transcript = self.base / "batch.jsonl"
        alias = ALIASES[1]
        for cmd, workdir, native in (
            ('grep -o "bud" notes | head -17', None, True),
            ("ls -lt\nnl -ba notes", None, True),
            ("ls -lt\ntouch written", None, False),
            ('grep -o "bud" notes', str(self.project / "src"), False),
            ("ls -lt\ncat notes", str(self.project), False),
        ):
            args = {"cmd": cmd}
            if workdir:
                args["workdir"] = workdir
            code = "tools.exec_command(" + json.dumps(args) + ")"
            record = {"type": "custom_tool_call", "input": code}
            transcript.write_text(json.dumps({"payload": record}) + "\n")
            raw = b" " + encode(request(self.project, cmd, transcript_path=str(transcript))) + b"\n"
            self.assertEqual(native, self.native(alias, raw))
            self.assertEqual(self.call(alias, raw, backend="python"), self.call(alias, raw))

    def test_generated_commands_never_hide_python_output(self):
        # Reuse imports for the full Python gate. Separate launcher tests check
        # fresh processes, state and malformed input with the forced backend.
        env = environment(self.base)
        env.update(MORU_LAUNCHER_BACKEND="python", MORU_SCOPE_FIREWALL="1")
        sample = self.project / "notes"
        commands = sorted(set(corpus()) | {
            prefix + command
            for prefix in (f"cd {self.base}; ", f"head -c 163 '{sample}' | ",
                           f"tail -c 149 '{sample}' && ", f"head -c 153 '{self.base}/grove/fruit' || ")
            for command in FREQUENT + UNSAFE + ABSENT_READS
        })
        transcript = self.base / "synthetic-batch.jsonl"
        self.assertGreaterEqual(len(commands), 2000)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.project)
        answered = visible = 0
        with patch.dict(os.environ, env, clear=True):
            import claude_pretool_gate
            for index, cmd in enumerate(commands):
                alias = ALIASES[index % 2]
                os.environ["MORU_PRETOOL_RUNTIME"] = alias.split("-")[0]
                payload = request(self.project, cmd)
                if alias == ALIASES[1]:
                    code = "tools.exec_command(" + json.dumps({"cmd": cmd}) + ")"
                    record = {"type": "custom_tool_call", "input": code}
                    transcript.write_text(json.dumps({"payload": record}) + "\n")
                    payload["transcript_path"] = str(transcript)
                raw = encode(payload)
                out, err = io.StringIO(), io.StringIO()
                before = self.gate_state()
                with patch.object(sys, "stdin", io.StringIO(raw.decode())), \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = claude_pretool_gate.main()
                quiet = (code, out.getvalue(), err.getvalue()) == (0, "", "")
                visible += not quiet
                if self.native(alias, raw):
                    answered += 1
                    self.assertTrue(quiet, (alias, cmd))
                    self.assertEqual(before, self.gate_state(), (alias, cmd))
                elif cmd in READS:
                    self.fail((alias, cmd))
        self.assertGreater(visible, 500)
        self.assertGreater(answered, 100)
        print(f"commands={len(commands)} visible={visible} native={answered}", flush=True)


class NativeReaderScopeTests(BashFixture):
    def test_existing_sibling_reads_keep_every_path_and_stage_checked(self):
        other = self.base / "orchard"
        other.mkdir()
        (other / "fruit").write_text("seed\n")
        (other / ".env").touch()
        (other / "link").symlink_to("fruit")
        (self.base / "alias").symlink_to(other)
        (self.base / "circle").symlink_to("circle")
        reads = (
            "git -C ../orchard status -sb", "git -C '../orchard' log -1 --oneline",
            "git -C ../orchard worktree list --porcelain | head -20",
            "ls -la ../orchard; cat ../orchard/fruit | head -1",
            "rg -n seed ../orchard/fruit", "grep seed ../orchard/fruit",
            "head -2 ../orchard/fruit && tail -2 ../orchard/fruit",
            "sed -n '1p' ../orchard/fruit", "nl -ba ../orchard/fruit | wc -l",
            "jq -r '.seed' ../orchard/fruit", "cd src && wc -l ../../orchard/fruit",
        )
        refused = (
            "git -C ../orchard add .", "git -C ../orchard log --output=written",
            "git -C ../orchard branch new", "git -C ../orchard -c a=b status",
            "git -C ../orchard/fruit status", "git -C ../alias status", "git -C ../circle status",
            "git -C ../missing status --output=out", "git -C ../orchard/../orchard status",
            "git diff -- ../orchard/fruit", "git show main:../orchard/fruit",
            "cat ../orchard/fruit >written", "cat ../orchard/fruit ../orchard/missing >out",
            "cat ../missing/fruit >out", "cat ../alias/fruit", "cat ../orchard/link",
            "ls ../orchard/.env", "cat ../orchard/*", "rg -n seed ../orchard/*",
            "rg -n seed ../orchard/fruit --pre=tool", "jq -f ../orchard/fruit",
            "cat ../orchard/../orchard/fruit", "cat ../orchard/fruit | tee written",
        )
        for alias in ALIASES:
            before = self.gate_state()
            for cmd in reads:
                raw = encode(request(self.project, cmd))
                self.assertEqual(SILENT, self.call(alias, raw, backend="python"), cmd)
                self.assertTrue(self.native(alias, raw), cmd)
                self.assertEqual(before, self.gate_state(), cmd)
                for suffix in ("; touch written", " >written", " || git push"):
                    self.assertFalse(self.native(alias, encode(request(self.project, cmd + suffix))), cmd)
            for cmd in refused:
                raw = b" " + encode(request(self.project, cmd)) + b"\n"
                self.assertFalse(self.native(alias, raw), cmd)
            # An ungoverned neighbour can ask or defer depending on provider.
            raw = encode(request(self.project, "git -C ../orchard log --output=written"))
            self.assertEqual(self.call(alias, raw, backend="python"), self.call(alias, raw))

        (other / "git").symlink_to(self.launcher)
        cmd = "git -C ../orchard status -sb"
        transcript = self.base / "call.jsonl"
        arguments = json.dumps({"cmd": cmd, "workdir": str(other)})
        record = {"type": "function_call", "arguments": arguments}
        transcript.write_text(json.dumps({"payload": record}) + "\n")
        raw = encode(request(self.project, cmd, transcript_path=str(transcript)))
        self.assertFalse(self.native(ALIASES[1], raw))

    def test_terminal_reader_loop_checks_each_iteration_and_replays_the_whole_sequence(self):
        (self.project / "src/leaf").write_text("seed\n")
        (self.project / "src/twig").write_text("seed\n")
        (self.project / "cycle").symlink_to("cycle")
        reads = (
            'cd src && for f in leaf twig; do echo "$f"; cat "$f" | head -2; done',
            'pwd; for file in notes src/leaf; do grep seed "$file"; wc -l "$file"; done',
            'ls && for p in notes src/leaf; do rg --hidden seed "$p"; done',
            'echo "---"; for d in src .; do ls -la "$d"; done',
            'pwd; for i in 1 2; do date -u; ls -la; sleep 2; done',
        )
        refused = (
            'ls; for f in notes missing; do cat "$f"; done',
            'ls; for f in notes cycle; do cat "$f"; done',
            'ls; for f in notes .env; do cat "$f"; done',
            'ls; for f in notes -n; do cat "$f"; done',
            'ls; for f in notes *; do cat "$f"; done',
            'ls; for f in $(touch written); do cat "$f"; done',
            'ls; for PATH in src; do ls; done', 'ls; for f in notes; do "$f"; done',
            'ls; for f in notes; do cat "$other"; done', 'ls; for f in notes; do cat $f; done',
            'ls; for f in notes; do cat "$f" >written; done',
            'ls; for f in notes; do echo "$f"; touch written; done',
            'ls; for f in notes; do cat "$f" | tee written; done',
            'ls; for f in notes; do rg --pre=tool seed "$f"; done',
            'ls; for f in notes; do cat "$f"; done; touch written',
            'ls; for f in notes; do cat "$f"', 'ls | for f in notes; do cat "$f"; done',
            'ls; for i in 1 2 3 4 5 6 7 8 9; do date; done',
            'ls; for f in notes; do for i in 1 2; do pwd; done; done',
            'ls; for f in notes; do cat "$f"; pwd; date; ls; ls; ls; done',
        )
        for alias in ALIASES:
            before = self.gate_state()
            for cmd in reads:
                raw = encode(request(self.project, cmd))
                self.assertEqual(SILENT, self.call(alias, raw, backend="python"), cmd)
                self.assertTrue(self.native(alias, raw), cmd)
                self.assertEqual(before, self.gate_state(), cmd)
            for cmd in refused:
                raw = b" \t" + encode(request(self.project, cmd)) + b"\n"
                self.assertFalse(self.native(alias, raw), cmd)
        (self.project / "src/head").symlink_to(self.launcher)
        (self.project / "$file").symlink_to("$file")
        for alias in ALIASES:
            for cmd in reads[:2]:
                self.assertFalse(self.native(alias, encode(request(self.project, cmd))), cmd)


class NativeReaderArgumentTests(BashFixture):
    def test_literal_search_and_display_stages_keep_closed_argv(self):
        reads = (
            "rg --hidden --no-ignore -n seed src | head -10",
            "rg --no-filename --no-messages --fixed-strings seed notes",
            "rg --line-number -t py --max-columns 120 seed src",
            "rg --count --type rust --max-count 10 seed src",
            "rg -aq -m 2 seed notes", "cat notes | rg --no-filename -q seed",
            "grep -aIsq seed notes", "grep -rn seed src -s",
            "ls -laT src", "ls -lad src", "ls -ltr src", "ls -lht src",
            "ls -lth src", "ls -latr src", "ls -1t src",
            "echo '--- seed ---'; date -u; sleep 1; ls",
            'ls; echo "=== notes ===" && cat notes', r"printf '%s\n' '---'; pwd",
            "LC_MESSAGES=C LC_TIME=C LC_COLLATE=C ls",
            "COLUMNS=90 LINES=20 TERM=dumb grep -n seed notes",
            "LANGUAGE=en CLICOLOR_FORCE=1 CLICOLOR=1 ls -la",
            "ls > /dev/null 2>&1", "ls 1>/dev/null",
            "ls >>/dev/null", "grep seed notes 2> /dev/null | wc -l",
            "ls 2>>/dev/null", "ls 1>> /dev/null",
        )
        refused = (
            "rg --hidden --pre=tool seed src", "rg --no-ignore --pr tool seed src",
            "rg -t --pre=tool seed", "rg --type seed --pre tool", "rg -m -1 seed",
            "rg --max-count 1000001 seed", "rg --max-columns --pre=tool seed",
            "rg --line-number --pre tool", "rg --count --pre=tool seed",
            "rg --hidden --hostname-bin=tool seed", "grep -aq -f notes",
            "grep -s seed --output=written", "ls -laT --output=written",
            "echo '---'word", 'echo "---$(touch written)"', "echo '--' && touch written",
            r"printf '%s\n' '---' >written", "printf -v x '---'", "echo '---'; date -s now",
            "echo '---'; sleep 2 & ls", "TERM=$(touch written) ls",
            "LC_MESSAGES=C GIT_DIR=src git status", "COLUMNS=90; touch written",
            "LINES=20 PATH=src ls", "CLICOLOR=1 BASH_ENV=src ls",
            "cat /dev/null", "ls 1>> written", "ls 2> /dev/nullx", "ls &>/dev/null", "ls 2> /dev/null >written",
            "ls 3>/dev/null", "uniq notes 1>/dev/null", "git branch 2> /dev/null",
            "ls | awk '{print $1}' 2>>/dev/null", "ls 2>>/dev/null | tee written",
        )
        for alias in ALIASES:
            for cmd in reads:
                raw = encode(request(self.project, cmd))
                self.assertEqual(SILENT, self.call(alias, raw, backend="python"), cmd)
                self.assertTrue(self.native(alias, raw), cmd)
                for tail in ("; git push", " >written", " && touch written"):
                    self.assertFalse(self.native(alias, encode(request(self.project, cmd + tail))), cmd)
            for cmd in refused:
                self.assertFalse(self.native(alias, encode(request(self.project, cmd))), cmd)
            raw = encode(request(self.project, "rg --hidden seed src"))
            self.assertEqual((73, raw, b""), self.call(alias, raw, PATH=self.path,
                                                       RIPGREP_CONFIG_PATH="fixture"))

    def test_absolute_readers_require_exact_executable_paths(self):
        for alias in ALIASES:
            for path, args in (("/usr/bin/grep", "seed notes"), ("/usr/bin/sed", "-n '1p' notes"),
                               ("/usr/bin/head", "-1 notes"), ("/usr/bin/tail", "-1 notes"),
                               ("/bin/ls", "-la src")):
                cmd = f"{path} {args}"
                raw = encode(request(self.project, cmd))
                installed = (Path(path).is_file() and Path(path).resolve() == Path(path)
                             and os.access(path, os.X_OK))
                self.assertEqual(installed, self.native(alias, raw), cmd)
                if installed:
                    self.assertEqual(SILENT, self.call(alias, raw, backend="python"), cmd)
                for bad in (f"./{Path(path).name} {args}", f"/tmp/{Path(path).name} {args}",
                            cmd + " >written", cmd + " && touch written", cmd + " | tee written"):
                    self.assertFalse(self.native(alias, encode(request(self.project, bad))), bad)
            for bad in ("/usr/bin/sed -i x notes", "/usr/bin/grep -f tool notes",
                        "/bin/../bin/ls", "/usr/bin/../bin/head notes"):
                self.assertFalse(self.native(alias, encode(request(self.project, bad))), bad)
        (self.project / "grep").symlink_to(self.launcher)
        for alias in ALIASES:
            raw = encode(request(self.project, "/usr/bin/grep seed notes"))
            self.assertFalse(self.native(alias, raw))


def benchmark():
    for alias in ALIASES:
        case = NativeBashTests()
        try:
            case.setUp()
            samples = {"auto": [], "python": []}
            commands = FREQUENT[:6] + (f"head -c 183 '{case.project / 'notes'}'",
                                       f"cd {case.base}; ls -lat | head -23")
            if sys.argv[1:] == ["--benchmark-absent"]:
                sample = case.base / "grove/fruit"
                commands = (f"head -c 173 '{sample}'", f"cat '{sample}'",
                            f"tail -c 253 '{sample}'", f"ls -lt '{sample}'") + ABSENT_READS[:5]
            inputs = [encode(request(case.project, cmd)) for cmd in commands]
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
    if sys.argv[1:] in (["--benchmark"], ["--benchmark-absent"]):
        benchmark()
    else:
        unittest.main()
