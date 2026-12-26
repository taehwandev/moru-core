"""Bounded, path-opaque state for continuation mutation checkpoints."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

from agent_continuation_fields import failure
from agent_directory_fingerprint import DIRECTORY_STATE_HEAD
from agent_continuation_packet import ContinuationPacketError
from agent_continuation_store import IgnoreSnapshot, continuation_path, read_continuation_packet
from agent_execution_capsule_state import is_sha256
from agent_worktree_fingerprint import MAX_UNTRACKED_BYTES, MAX_UNTRACKED_FILES
from agent_worktree_scan import WorktreeFingerprintLimitExceeded
from agent_workspace_policy import is_non_git_workspace
from support.bounded_git import run_git
from support.path_inventory import ordered_paths


class _MutationPathState:
    """Own the sidecar path and its project-local containment check."""

    FILENAME = ".mutation-baseline.json"
    MAX_BYTES = 2 * 1024 * 1024

    @classmethod
    def path(cls, project: Path, run_id: str) -> Path:
        return continuation_path(project, run_id).parent / cls.FILENAME

    @classmethod
    def is_local(cls, project: Path, path: Path, *, ignored: IgnoreSnapshot | None = None) -> bool:
        if any(
            candidate.is_symlink()
            for candidate in (path, path.parent, path.parent.parent, path.parent.parent.parent)
        ):
            return False
        if ignored is not None:
            return ignored.includes(project, path)
        if is_non_git_workspace(project):
            return True
        return run_git(
            ["git", "check-ignore", "-q", str(path)],
            cwd=project,
            check=False,
            stdout=subprocess.PIPE,  # Wake on EOF as for the packet's quiet ignore check.
            stderr=subprocess.DEVNULL,
        ).returncode == 0


class _MutationCaptureState:
    """Capture path-opaque worktree state for one mutation boundary."""

    @classmethod
    def capture(cls, project: Path) -> dict[str, str]:
        """Capture a bounded baseline without storing project-relative paths."""

        states, _ = cls._capture_with_paths(project)
        return states

    @classmethod
    def capture_baseline(
        cls,
        project: Path,
        declared_paths: list[str],
        *,
        porcelain: bytes | None = None,
    ) -> dict[str, Any]:
        """Capture states plus path-opaque ownership for declared boundaries."""

        states, paths = cls._capture_with_paths(project, porcelain=porcelain)
        path_boundaries: dict[str, str] = {}
        for key, path in paths.items():
            matching = [
                boundary
                for boundary in declared_paths
                if _within_boundary(path, boundary)
            ]
            if matching:
                owner = max(
                    matching,
                    key=lambda boundary: len(PurePosixPath(boundary).parts),
                )
                path_boundaries[key] = cls._path_key(owner)
        return {"states": states, "path_boundaries": path_boundaries}

    @classmethod
    def _capture_with_paths(
        cls,
        project: Path,
        *,
        porcelain: bytes | None = None,
    ) -> tuple[dict[str, str], dict[str, str]]:
        """Capture hashed states while retaining paths only for this call."""

        records = (
            cls._git_changed_records(project, porcelain)
            if not is_non_git_workspace(project)
            else {path: b"" for path in cls._local_paths(project)}
        )
        if len(records) > MAX_UNTRACKED_FILES:
            raise WorktreeFingerprintLimitExceeded("mutation baseline path count exceeds limit")
        total = 0
        states: dict[str, str] = {}
        paths: dict[str, str] = {}
        for relative, record in records.items():
            candidate = project / relative
            try:
                metadata = candidate.lstat()
            except FileNotFoundError:
                payload = record + b"\0missing"
            else:
                total += metadata.st_size
                if total > MAX_UNTRACKED_BYTES:
                    raise WorktreeFingerprintLimitExceeded(
                        "mutation baseline bytes exceed limit"
                    )
                mode = str(stat.S_IMODE(metadata.st_mode)).encode("ascii")
                if stat.S_ISLNK(metadata.st_mode):
                    payload = (
                        record
                        + b"\0link\0"
                        + mode
                        + b"\0"
                        + os.fsencode(os.readlink(candidate))
                    )
                elif stat.S_ISREG(metadata.st_mode):
                    payload = record + b"\0file\0" + mode + b"\0" + candidate.read_bytes()
                else:
                    payload = record + b"\0mode:" + mode
            relative_path = relative.as_posix()
            key = cls._path_key(relative_path)
            states[key] = hashlib.sha256(payload).hexdigest()
            paths[key] = relative_path
        return states, paths


def _boundary_changed(
    boundary_key: str,
    boundary: str,
    changed: set[str],
    current_paths: dict[str, str],
    path_boundaries: dict[str, str],
) -> bool:
    """Return whether changed bytes belong to one declared boundary."""

    return any(
        key == boundary_key
        or path_boundaries.get(key) == boundary_key
        or _within_boundary(current_paths.get(key, ""), boundary)
        for key in changed
    )


def _within_boundary(path: str, boundary: str) -> bool:
    """Compare normalized POSIX paths without sibling-prefix confusion."""

    if not path or not boundary:
        return False
    path_parts = PurePosixPath(path).parts
    boundary_parts = PurePosixPath(boundary).parts
    return path_parts[: len(boundary_parts)] == boundary_parts


class _MutationScopeState:
    """Reconcile declared mutation scope with the captured byte state."""

    @classmethod
    def merge_changed_scope(
        cls,
        project: Path,
        baseline: dict[str, Any],
        base: dict[str, Any],
        update: dict[str, Any],
        *,
        porcelain: bytes | None = None,
    ) -> dict[str, Any]:
        """Add only declared paths whose bytes really changed after the tool."""

        pending = (base.get("checkpoint") or {}).get("mutation_pending")
        if not isinstance(pending, dict):
            return update
        before = baseline.get("states")
        if not isinstance(before, dict):
            return update
        current, current_paths = cls._capture_with_paths(project, porcelain=porcelain)
        changed = {
            key
            for key in set(before) | set(current)
            if before.get(key) != current.get(key)
        }
        path_boundaries = baseline.get("path_boundaries") or {}
        changed_paths = [
            str(path)
            for path in pending.get("paths") or []
            if _boundary_changed(
                cls._path_key(str(path)),
                str(path),
                changed,
                current_paths,
                path_boundaries,
            )
        ]
        existing = list((base.get("work") or {}).get("changed_scope") or [])
        supplied = update.get("changed_scope")
        if supplied is not None:
            existing = list(supplied)
        known = set(cls._scope_paths(existing))
        role = {
            "create": "created",
            "delete": "deleted",
        }.get(str(pending.get("kind") or ""), "modified")
        for path in changed_paths:
            if path not in known:
                existing.append({"path": path, "role": role})
        return {**update, "changed_scope": existing}

    @classmethod
    def reject_undeclared_paths(
        cls,
        project: Path,
        run_id: str,
        base: dict[str, Any],
        packet: dict[str, Any],
    ) -> None:
        """Fail when a mutation changes bytes outside its declared path set."""

        declared = set(
            (base.get("checkpoint") or {}).get("mutation_pending", {}).get("paths") or []
        )
        known = cls._scope_paths((base.get("work") or {}).get("changed_scope") or [])
        changed_scope = cls._scope_paths((packet.get("work") or {}).get("changed_scope") or [])
        for index, path in enumerate(changed_scope):
            if path not in known and not any(
                _within_boundary(path, boundary) for boundary in declared
            ):
                raise ContinuationPacketError(
                    [failure("undeclared_changed_path", f"/work/changed_scope/{index}")]
                )
        baseline = cls._read(project, run_id)
        if (
            baseline.get("packet_generation") != base.get("generation")
            or not isinstance(baseline.get("states"), dict)
        ):
            raise ContinuationPacketError(
                [failure("missing_mutation_baseline", "/checkpoint/mutation_pending")]
            )
        current, current_paths = cls._capture_with_paths(project)
        changed = {
            key
            for key in set(baseline["states"]) | set(current)
            if baseline["states"].get(key) != current.get(key)
        }
        declared_keys = {cls._path_key(path) for path in declared}
        allowed = {
            key
            for key, boundary_key in (baseline.get("path_boundaries") or {}).items()
            if boundary_key in declared_keys
        }
        allowed.update(declared_keys)
        allowed.update(
            key
            for key, path in current_paths.items()
            if any(_within_boundary(path, boundary) for boundary in declared)
        )
        if changed - allowed:
            raise ContinuationPacketError(
                [failure("undeclared_changed_path", "/checkpoint/mutation_pending/paths")]
            )

class _MutationStorageState:
    """Read and validate the owner-only baseline sidecar."""

    @classmethod
    def _read(cls, project: Path, run_id: str, *, ignored: IgnoreSnapshot | None = None) -> dict[str, Any]:
        """Read the closed, owner-only sidecar without following its symlink.

        Link count is not a rule here for the same reason it is not one in the
        packet store: the sidecar is rewritten by rename, so an extra link only
        holds an orphaned older copy, and backup or sync daemons legitimately
        keep such a link. Treating that as a violation discarded a valid
        baseline silently, which turned a foreign daemon into missing
        mutation state rather than a visible refusal.
        """

        path = cls.path(project, run_id)
        if not cls.is_local(project, path, ignored=ignored):
            return {}
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(path, flags)
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) & 0o077
                or info.st_size > cls.MAX_BYTES
            ):
                os.close(descriptor)
                return {}
            with os.fdopen(descriptor, "rb") as stream:
                encoded = stream.read(cls.MAX_BYTES + 1)
            payload = json.loads(encoded.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return {}
        if not isinstance(payload, dict) or set(payload) not in (
            {"packet_generation", "states"},
            {"packet_generation", "states", "path_boundaries"},
        ):
            return {}
        generation = payload.get("packet_generation")
        states = payload.get("states")
        path_boundaries = payload.get("path_boundaries") or {}
        if (
            not isinstance(generation, int)
            or isinstance(generation, bool)
            or generation < 0
            or not isinstance(states, dict)
            or len(states) > MAX_UNTRACKED_FILES
            or any(not is_sha256(key) or not is_sha256(value) for key, value in states.items())
            or not isinstance(path_boundaries, dict)
            or len(path_boundaries) > MAX_UNTRACKED_FILES
            or not set(path_boundaries).issubset(states)
            or any(
                not is_sha256(key) or not is_sha256(value)
                for key, value in path_boundaries.items()
            )
        ):
            return {}
        return {
            "packet_generation": generation,
            "states": states,
            "path_boundaries": path_boundaries,
        }

    @staticmethod
    def _scope_paths(records: Any) -> list[str]:
        paths: list[str] = []
        for record in records or []:
            if not isinstance(record, dict):
                continue
            paths.extend(
                str(record[key]) for key in ("path", "from", "to") if record.get(key)
            )
        return paths


class _MutationScanState:
    """Provide bounded Git and non-Git file discovery for capture."""

    @staticmethod
    def _git_changed_records(project: Path, porcelain: bytes | None = None) -> dict[Path, bytes]:
        if porcelain is None:
            completed = run_git(
                ["git", "status", "--porcelain=v2", "-z", "--untracked-files=all"],
                cwd=project,
                check=False,
                stdout=subprocess.PIPE,
            )
            if completed.returncode != 0:
                raise RuntimeError("cannot capture mutation baseline: git status failed")
            porcelain = completed.stdout
        records: dict[Path, bytes] = {}
        items = [item for item in porcelain.split(b"\0") if item]
        index = 0
        while index < len(items):
            record = items[index]
            kind = record[:1]
            limit = {b"1": 8, b"2": 9, b"u": 10}.get(kind)
            relative = (
                record[2:]
                if kind == b"?"
                else record.split(b" ", limit)[limit]
                if limit is not None
                else b""
            )
            if relative:
                records[Path(os.fsdecode(relative))] = record
            if kind == b"2" and index + 1 < len(items):
                index += 1
                records[Path(os.fsdecode(items[index]))] = b"rename-source\0" + record
            index += 1
        return records

    @staticmethod
    def _local_paths(project: Path) -> set[Path]:
        return {
            path.relative_to(project)
            for path in ordered_paths(project, "*", recursive=True, exclude=frozenset({".moru", ".git"}))
            if path.is_file() or path.is_symlink()
        }

    @staticmethod
    def _path_key(path: str) -> str:
        return hashlib.sha256(path.encode("utf-8", errors="surrogateescape")).hexdigest()


class MutationCheckpointState(
    _MutationPathState,
    _MutationCaptureState,
    _MutationScopeState,
    _MutationStorageState,
    _MutationScanState,
):
    """Own mutation baselines and the scope they prove actually changed."""


def no_mutation_evidence(project: Path, run_id: str) -> bool | None:
    """True only for an untouched run; legacy packets may have no proof.

    Foreign working-tree bytes are irrelevant to this run's ledger. HEAD is
    deliberately conservative: without commit attribution, any movement needs
    ordinary closeout. A lifecycle checkpoint cannot reset the initial HEAD.
    """
    result = read_continuation_packet(project, continuation_path(project, run_id))
    if result["status"] != "ok":
        return None
    packet = result["packet"]
    checkpoint = packet.get("checkpoint") or {}
    if (checkpoint.get("mutation_pending") is not None
            or checkpoint.get("mutation_count", 0)
            or (packet.get("work") or {}).get("changed_scope")):
        return False
    if "mutation_count" not in checkpoint and packet.get("generation") != 0:
        return None
    head = checkpoint.get("initial_head") or (packet.get("drift") or {}).get("project", {}).get("head")
    if not head:
        return None
    if is_non_git_workspace(project):
        return head == DIRECTORY_STATE_HEAD
    current = run_git(["git", "rev-parse", "HEAD"], cwd=project, check=False,
                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return current.returncode == 0 and current.stdout.decode().strip() == head
