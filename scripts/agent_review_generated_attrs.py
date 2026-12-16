"""Recognize paths a project marks as generated with the standard `linguist-generated` attribute.

Archived model output and other generated files are kept byte-for-byte, so the
human-authored size gates cannot apply to them. Only an explicit attribute in a
committed `.gitattributes` exempts a path; nothing is inferred from names.
"""
from __future__ import annotations

import fnmatch
import subprocess
from functools import lru_cache
from pathlib import Path

from support.native_probe_transport import NativeProbe


def _native_eval_generated(project: Path, paths: list[str]) -> tuple[bool, list[bool]] | None:
    if not NativeProbe.available() or len(paths) > 512:
        return None
    reply = NativeProbe.request("--completion-probe", "review-generated-attrs-eval", {
        "project": str(project),
        "paths": paths,
    })
    if (
        type(reply) is dict
        and set(reply) == {"declares_generated", "matches"}
        and type(reply["declares_generated"]) is bool
        and type(reply["matches"]) is list
        and len(reply["matches"]) == len(paths)
        and all(type(item) is bool for item in reply["matches"])
    ):
        return reply["declares_generated"], reply["matches"]
    return None


@lru_cache(maxsize=64)
def _declares_generated(project: Path) -> bool:
    attributes = project / ".gitattributes"
    try:
        return "linguist-generated" in attributes.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False


def linguist_generated_paths(project: Path, paths: list[Path]) -> list[bool]:
    if not paths:
        return []
    native = _native_eval_generated(project, [path.as_posix() for path in paths])
    if native is not None and not native[0]:
        return [False] * len(paths)
    return [linguist_generated_path(project, path) for path in paths]


@lru_cache(maxsize=4096)
def linguist_generated_path(project: Path, path: Path) -> bool:
    native = _native_eval_generated(project, [path.as_posix()])
    if native is not None:
        if not native[0]:
            return False
    elif not _declares_generated(project):
        return False
    try:
        result = subprocess.run(
            ["git", "-C", str(project), "check-attr", "linguist-generated", "--", str(path)],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        result = None
    if result is not None and result.returncode == 0:
        return result.stdout.rsplit(":", 1)[-1].strip() in {"set", "true"}
    if native is not None:
        return native[1][0]
    # Commit-range reviews may read an exported snapshot without .git.
    return _matches_attributes_file(project, path)


def _matches_attributes_file(project: Path, path: Path) -> bool:
    try:
        lines = (project / ".gitattributes").read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return False
    target = path.as_posix()
    marked = False
    for line in lines:
        fields = line.split()
        if not fields or fields[0].startswith("#"):
            continue
        pattern, attrs = fields[0], fields[1:]
        if "linguist-generated" in attrs or "linguist-generated=true" in attrs:
            setting = True
        elif "-linguist-generated" in attrs or "linguist-generated=false" in attrs:
            setting = False
        else:
            continue
        candidate = target if "/" in pattern.rstrip("/") else path.name
        if fnmatch.fnmatchcase(candidate, pattern.lstrip("/")):
            marked = setting  # later lines win, as in git
    return marked
