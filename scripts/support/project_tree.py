"""One rule for which directories a repository-wide walk must not enter.

Owner: the repository-walk boundary.
Allowed imports: standard-library path and filesystem utilities, the bounded
native transport, and the bounded Git reader.
Forbidden imports: workflow routing, agent lifecycle, gate policy, or any
project-specific rule -- this module decides where a walk goes, never what a
caller does with what it finds.
Callers/tests: the document-graph build, the markdown validator, and the skill
catalogue; coverage lives in ``tests/test_support_project_tree.py``.
Verification: run that module's pruning and caller-result tests, which compare
each converted caller against the result it produced before.

Every walk here filtered its unwanted results *after* finding them, so the
walker still descended into the project state directory -- which holds one
directory per run and, in an integrated checkout, a whole second copy of the
repository. The document graph walked 885 markdown files to keep 495; the
skill catalogue walked 320 skill documents to keep 159. The cost is paid by
whoever is waiting: the document graph is built inside workflow validation,
which the review hook runs before it can report.

Pruning at the directory is the same answer computed once. It is only the same
answer while the pruned set stays a subset of what each caller already
discarded, which is why what to prune is the caller's to name: `.moru` is not
uniformly disposable -- `.moru/skills/` is tracked content its own `.gitignore`
deliberately keeps -- so a caller that wants those documents prunes
`.moru/runs` and a caller that wants none of `.moru` prunes all of it.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Iterable
from typing import Iterator

from support.bounded_git import run_git
from support.native_probe_transport import NativeProbe


# Generated/dependency/worktree directories that never contain authored
# Moru Core rules, skills, or documentation.
PRUNED_GENERATED = frozenset({
    ".build",
    ".next",
    ".venv",
    ".worktrees",
    "__pycache__",
    "node_modules",
    "target",
})
# What every caller here already discards: project state and the repository's
# own storage. A caller that wants part of `.moru` names a narrower set. `.moru`
# is the same project state under its Moru name.
PRUNED_DIRECTORIES = frozenset({".moru", ".git"}) | PRUNED_GENERATED
# For callers that want `.moru/skills` but not runtime state, backups, or linked worktrees.
PRUNED_RUN_STATE = frozenset({
    ".git",
    ".moru/cleanup-archives",
    ".moru/cleanup-backups",
    ".moru/claude-pretool-gate",
    ".moru/hq",
    ".moru/pycache",
    ".moru/runs",
    ".moru/workers",
    ".moru/worktrees",
}) | PRUNED_GENERATED
# The file-name prefix macOS gives the metadata sidecar of a copied file.
APPLE_DOUBLE_PREFIX = "._"


def iter_project_files(
    root: Path,
    name: str = "",
    *,
    pruned: frozenset[str] = PRUNED_DIRECTORIES,
) -> Iterator[Path]:
    """Yield files under ``root``, never descending into a pruned directory.

    An entry in ``pruned`` is a bare directory name, pruned wherever it
    appears, or a root-relative POSIX path, pruned only at that exact place --
    `.moru` excludes project state everywhere, `.moru/runs` excludes only the
    run directories while leaving the tracked skills beside them.

    ``name`` selects by exact file name when given, and by suffix when it
    starts with ``*``; an empty name yields every file. Symlinked directories
    are not followed, matching ``Path.rglob``, so a link cannot walk a caller
    out of the tree it asked about.

    A macOS sidecar (``._<name>``) is skipped. Copying a tree from a Mac with
    ``tar`` or an archive tool adds one beside every file, holding binary
    metadata under the real file's suffix, so it matched ``*.md`` and reached
    callers that read documents as text.

    Only files are yielded, which is the one way this differs from ``rglob``:
    that also returns a *directory* whose name matches, so a directory called
    ``notes.md`` used to enter the document graph as a node whose contents
    could never be read. Every caller here wants documents, so the difference
    is deliberate -- and stated, because a silent one is how a rewrite that
    promised the same answer stops giving it.
    """

    root = Path(root)
    native = _native_paths(root, name, pruned)
    if native is not None:
        yield from (root / relative for relative in native)
        return
    yield from _walk_python(root, name, pruned)


def _native_paths(root: Path, name: str, pruned: frozenset[str]) -> list[str] | None:
    if not NativeProbe.available() or not root.is_absolute():
        return None
    try:
        result = NativeProbe.request("--workflow-query-probe", "project-walk-paths", {
            "root": str(root), "name": name, "pruned": sorted(pruned),
        })
    except UnicodeError:
        return None
    paths = result.get("paths") if result is not None and set(result) == {"paths"} else None
    if type(paths) is list and all(_relative_walk_path(path) for path in paths):
        return paths
    return None


def _relative_walk_path(path: object) -> bool:
    if type(path) is not str or not path or "\0" in path:
        return False
    return all(part not in ("", ".", "..") for part in path.split("/"))


def _walk_python(root: Path, name: str, pruned: frozenset[str]) -> Iterator[Path]:
    suffix = name[1:] if name.startswith("*") else ""
    for base, directories, files in os.walk(root, followlinks=False):
        here = Path(base)
        directories[:] = [
            item
            for item in directories
            if item not in pruned
            and (here / item).relative_to(root).as_posix() not in pruned
        ]
        for file_name in files:
            if file_name.startswith(APPLE_DOUBLE_PREFIX):
                continue
            if name and not (
                file_name.endswith(suffix) if suffix else file_name == name
            ):
                continue
            yield here / file_name


def git_ignored(root: Path, relative_paths: Iterable[str]) -> set[str]:
    """Return which of these repository-relative paths Git ignores.

    Generated output is ignored by construction, which makes Git the list
    nobody has to maintain. One batched `check-ignore` answers for a whole
    walk; asking per file would cost a process each.

    Fails open. A checkout without Git, a Git that refuses, or a call that
    exceeds its bound reports nothing ignored, so a walk keeps everything
    rather than losing documents to a tool that is not there.
    """

    paths = [path for path in relative_paths if path]
    if not paths:
        return set()
    completed = run_git(
        ["git", "check-ignore", "-z", "--stdin"],
        cwd=root,
        input="\0".join(paths).encode("utf-8", "surrogateescape"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    # `check-ignore` exits 1 when nothing matched. Both 0 and 1 carry a usable
    # answer on stdout; anything else -- no repository, a bad path, the
    # timeout -- carries none. Because the failure answer is also "nothing
    # ignored", the two are indistinguishable from outside today: this is
    # Git's contract written down, not a branch a test can observe.
    if completed.returncode not in (0, 1):
        return set()
    return {
        chunk.decode("utf-8", "surrogateescape")
        for chunk in completed.stdout.split(b"\0")
        if chunk
    }
