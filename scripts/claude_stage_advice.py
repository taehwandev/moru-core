"""Nonblocking Git staging hint. Owner: stage advice; allowed imports: stdlib and shell syntax;
forbidden imports: policy decisions or Git writers; callers/tests: claude_pretool_gate and
test_claude_stage_advice; verification: temporary Git repositories.
"""
from __future__ import annotations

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


def _selection(root, cwd, tokens):
    """Keep all literal pathspecs when at least one directory is being staged."""
    for segment in command_segments(tokens) or ():
        if segment[0] == "cd":
            return None
        if segment[0] != "git":
            continue
        args = segment[1:]
        here = cwd
        while args[:1] == ["-C"] and len(args) > 1:
            here = (here / args[1]).resolve()
            args = args[2:]
        if not here.is_relative_to(root) or not args:
            continue
        if args[0] == "commit" and any(
                opt == "--all" or re.fullmatch("-[qv]*a[qvm]*", opt)
                for opt in args[1:2]):
            return "commit", [Path(".")]
        if args[0] != "add":
            continue
        paths, all_tracked = [], False
        for opt in args[1:]:
            if opt in ("-A", "-u", "--all", "--update"):
                all_tracked = True
            elif opt in ("--", "-f", "-v"):
                continue
            elif opt.startswith("-"):
                return None
            else:
                paths.append(here / opt)
        if not paths and all_tracked:
            return "add", [Path(".")]
        if any(not p.is_relative_to(root) or ".." in p.parts for p in paths):
            return None
        if any(p.is_dir() and not p.is_symlink() for p in paths):
            return "add", [p.relative_to(root) for p in paths]
        return None
    return None


def stage_advice(root: Path, cwd: Path, tokens: list[str]):
    scope = _selection(root, cwd, tokens)
    if not scope or not (root / ".git").exists():
        return None
    action, paths = scope
    # One read, no index refresh, no untracked scan, no configurable fsmonitor.
    result = subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "status", "--porcelain=v1", "-z",
         "--no-renames", "--untracked-files=no", "--ignore-submodules=all"], cwd=root,
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        capture_output=True, timeout=0.6)
    if result.returncode:
        return None
    labels, affected = set(), []
    for row in result.stdout.split(b"\0"):
        if not row:
            continue
        name = os.fsdecode(row[3:])
        selected = any(Path(name).is_relative_to(path) for path in paths)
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
