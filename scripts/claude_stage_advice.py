"""Nonblocking Git staging hint. Owner: stage advice; allowed imports: stdlib and shell syntax;
forbidden imports: policy decisions or Git writers; callers/tests: claude_pretool_gate and
test_claude_stage_advice; verification: temporary Git repositories.
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import re
import subprocess
from pathlib import Path

from claude_bash_syntax import command_segments

# Never interpolate filenames or command text from a repository into model instructions.
_SHARED = {
    "Assets/UniversalRenderPipelineGlobalSettings.asset": "Unity render settings",
    "ProjectSettings/ProjectSettings.asset": "Unity project settings",
    "ProjectSettings/GraphicsSettings.asset": "Unity graphics settings",
    "AGENTS.md": "agent instructions",
    ".gitignore": "Git ignore rules",
}


def _commit_all(options):
    args = iter(options)
    for opt in args:
        if opt == "--":
            break
        if opt in ("-m", "--message", "-F", "--file", "-C", "-c", "--author", "--date", "-t"):
            next(args, None)
        elif opt == "--all" or re.match(r"^-[qvsen]*a", opt):
            return True
    return False


def _bulk(root, cwd, args):
    here = cwd
    while args:
        flag, args = args[0], args[1:]
        if flag == "-c" and args:
            args = args[1:]  # Never forward caller-supplied Git configuration.
        elif flag.startswith("-C") and (len(flag) > 2 or args):
            here = (here / (flag[2:] or args[0])).resolve()
            if flag == "-C":
                args = args[1:]
        else:
            break
    if not here.is_relative_to(root):
        return None
    if flag == "commit" and _commit_all(args):
        return "commit", [Path(".")]
    if flag != "add":
        return None
    paths, flags, literal = [], "", False
    for opt in args:
        if not literal and opt == "--":
            literal = True
        elif not literal and opt.startswith("-"):
            if not re.fullmatch(r"-[Aufvq]+|--(?:all|update|force|verbose)", opt):
                return None
            flags += {"--all": "A", "--update": "u", "--force": "f"}.get(opt, opt)
        else:
            paths.append(here / opt)
    action = "update" if "u" in flags else "force" if "f" in flags else "add"
    if not paths and ("A" in flags or "u" in flags):
        return action, [Path(".")]
    if any(not p.is_relative_to(root) or ".." in p.parts for p in paths):
        return None
    if any("*" in str(p) or "?" in str(p) or (p.is_dir() and not p.is_symlink()) for p in paths):
        return action, [p.relative_to(root) for p in paths]
    return None


def _selection(root, cwd, tokens):
    for segment in command_segments(tokens) or ():
        if segment[0] == "cd":
            break
        if segment[0] == "git" and len(segment) > 1:
            scope = _bulk(root, cwd, segment[1:])
            if scope:
                return scope
    return None


def _covers(name, paths):
    return any(Path(name).is_relative_to(path) or fnmatch.fnmatchcase(name, str(path)) for path in paths)


def stage_advice(root: Path, cwd: Path, tokens: list[str]):
    scope = _selection(root, cwd, tokens)
    if not scope or not (root / ".git").exists():
        return None
    action, paths = scope
    # No index refresh or untracked tree walk. Probe only existing, named settings.
    result = subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "status", "--porcelain=v1", "-z",
         "--no-renames", "--untracked-files=no", "--ignore-submodules=all"], cwd=root,
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        capture_output=True, timeout=0.6)
    if result.returncode:
        return None
    labels, affected = set(), []
    rows = result.stdout
    if action in ("add", "force"):
        candidates = [name for name in _SHARED if Path(name) not in paths and _covers(name, paths)
                      and (root / name).is_file()]
        if candidates:
            exclude = [] if action == "force" else ["--exclude-standard"]
            fresh = subprocess.run(
                ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "ls-files", "-z",
                 "--others", *exclude, "--", *candidates], cwd=root,
                env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
                capture_output=True, timeout=0.3)
            if not fresh.returncode:
                rows += b"".join(b" ? " + item + b"\0" for item in fresh.stdout.split(b"\0") if item)
    for row in rows.split(b"\0"):
        if not row:
            continue
        name = os.fsdecode(row[3:])
        selected = _covers(name, paths)
        staged, dirty = row[:1] != b" ", row[1:2] != b" "
        if staged and (not selected or dirty):
            labels.add("existing staged changes outside the selection" if not selected else "partially staged files")
        elif name in _SHARED and Path(name) not in paths and ((selected and dirty) or (action == "commit" and staged)):
            labels.add(_SHARED[name])
        else:
            continue
        affected.append(row)
    if not labels:
        return None
    key = hashlib.sha256(os.fsencode(root) + b"\0" + b"\0".join(affected)).hexdigest()
    message = ("Bulk Git selection overlaps " + ", ".join(sorted(labels)) +
               ". Check git diff --cached --name-only (git show --name-only HEAD if already committed). "
               "Keep unrelated work intact. Use explicit paths next time. No extra approval needed for this check.")
    return key, message
