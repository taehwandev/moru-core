"""Content identities for explicitly scoped, revision-independent local checks.

Owner: bounded input capture. Allowed: filesystem and read-only Git listing.
Forbidden: authority, ledger writes, subprocess execution of checked programs.
Caller: GateEvidenceReuse; tests: test_agent_gate_reuse.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path

from agent_worktree_fingerprint import git_output


_STAT_HASH_CACHE: dict[tuple[object, ...], str] = {}
_STAT_HASH_CACHE_LIMIT = 8_000


def _uninitialized_gitlink(root: Path, relative: str, path: Path) -> str:
    """Commit the index records for a submodule that was never checked out here, else ''.

    A fresh linked worktree leaves submodules as empty directories; their identity is the
    recorded commit, the same value a clean checked-out submodule reports as HEAD.
    """
    if any(path.iterdir()):
        return ""
    try:
        entry = git_output(root, "ls-files", "--stage", "--", relative).strip()
    except RuntimeError:
        return ""
    fields = entry.split("\t", 1)[0].split()
    if len(fields) == 3 and fields[0] == "160000" and "\n" not in entry:
        return fields[1]
    return ""


class EvidenceInputs:
    """Hash declared files, or every non-ignored project file, without Git writes."""

    @staticmethod
    def matches(snapshot: dict, project: Path, rules: Path) -> bool:
        try:
            if snapshot.get("project") != str(project) or snapshot.get("rules") != str(rules):
                return False
            input_paths = snapshot["input_paths"]
            proj_digest = EvidenceInputs.capture(project, input_paths)
            if not input_paths and project.resolve() == rules.resolve():
                rules_digest = proj_digest
            else:
                rules_digest = EvidenceInputs.capture(rules, [])
            return snapshot.get("states") == {"project": proj_digest, "rules": rules_digest}
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            return False

    @staticmethod
    def capture(
        root: Path, paths: list[str], *, max_files: int = 5_000,
        max_bytes: int = 256 * 1024 * 1024,
    ) -> str:
        if not isinstance(paths, list) or len(paths) > max_files or any(
            not isinstance(path, str) or not path for path in paths
        ):
            raise ValueError("input_paths must be a bounded list of relative files")
        selected = sorted(set(paths)) if paths else sorted(set(git_output(
            root, "ls-files", "--cached", "--others", "--exclude-standard", "-z",
        ).split("\0")) - {""})
        if len(selected) > max_files:
            raise ValueError("input snapshot exceeds file limit")
        digest = hashlib.sha256()
        total = 0
        verified_parents: set[Path] = set()
        for relative in selected:
            name = Path(relative)
            if name.is_absolute() or ".." in name.parts or ".git" in name.parts:
                raise ValueError("input path must stay inside the project")
            path = root / name
            parent = path.parent
            verified = parent in verified_parents
            if not verified:
                # A link records its target without following the parent for validation.
                if path.is_symlink():
                    digest.update(json.dumps([relative, "symlink", os.readlink(path)]).encode())
                    continue
                if parent.resolve() != parent or not parent.is_relative_to(root):
                    raise ValueError("input path reached through a symlinked parent cannot be reused")
                verified_parents.add(parent)
            try:
                before = path.lstat()
            except FileNotFoundError:
                if paths:
                    digest.update(json.dumps([relative, "missing"]).encode())
                continue
            # For siblings the link test and the pre-read identity use one lstat.
            if verified and stat.S_ISLNK(before.st_mode):
                digest.update(json.dumps([relative, "symlink", os.readlink(path)]).encode())
                continue
            if stat.S_ISDIR(before.st_mode) and path != root and (path / ".git").exists():
                digest.update(json.dumps([relative, "gitlink", EvidenceInputs._clean_gitlink(path)]).encode())
                continue
            if stat.S_ISDIR(before.st_mode) and path != root:
                recorded = _uninitialized_gitlink(root, relative, path)
                if recorded:
                    digest.update(json.dumps([relative, "gitlink", recorded]).encode())
                    continue
            if not stat.S_ISREG(before.st_mode):
                raise ValueError("input paths must name regular files, not directories or submodules")
            total += before.st_size
            if total > max_bytes:
                raise ValueError("input snapshot exceeds byte limit")
            stat_key = (
                str(path), before.st_dev, before.st_ino, before.st_mode,
                before.st_size, before.st_mtime_ns, before.st_ctime_ns,
            )
            cached_hex = _STAT_HASH_CACHE.get(stat_key)
            if cached_hex is None:
                contents = hashlib.sha256()
                with path.open("rb") as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        contents.update(block)
                after = path.lstat()
                stable_fields = ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")
                if any(getattr(after, field) != getattr(before, field) for field in stable_fields):
                    raise ValueError("input changed during capture")
                cached_hex = contents.hexdigest()
                if len(_STAT_HASH_CACHE) >= _STAT_HASH_CACHE_LIMIT:
                    _STAT_HASH_CACHE.clear()
                _STAT_HASH_CACHE[stat_key] = cached_hex
            digest.update(json.dumps([relative, stat.S_IMODE(before.st_mode), cached_hex]).encode())
        return digest.hexdigest()

    @staticmethod
    def _clean_gitlink(path: Path) -> str:
        try:
            dirty = git_output(path, "status", "--porcelain", "--untracked-files=normal").strip()
            head = git_output(path, "rev-parse", "HEAD").strip()
        except RuntimeError as error:
            raise ValueError("submodule input has no readable commit") from error
        if dirty:
            raise ValueError("submodule input has uncommitted changes")
        return head

    @staticmethod
    def valid_record(snapshot: dict, evidence: Path) -> bool:
        if not snapshot:
            return True
        if not isinstance(snapshot, dict):
            return False
        if snapshot.get("schema_version") == 1:
            return True  # Legacy snapshots remain revision-sensitive at reuse.
        if snapshot.get("schema_version") != 2:
            return False
        try:
            current = json.loads(evidence.read_text(encoding="utf-8"))
            return EvidenceInputs.matches(snapshot, Path(current["project"]), Path(current["rules"]))
        except (OSError, ValueError, KeyError, TypeError):
            return False
