"""Preview, before review, what the structure review will ask of the working tree.

Owner: the pre-review structure notice that gate-batch prints while the review
hook is still outstanding. Allowed imports: structure review, its command
runner, bounded Git reads and the local native probe. Forbidden: gate records,
review state and any write.
Callers/tests: agent_hook_gate_records.gate_batch_hook,
tests/test_agent_review_structure_preview.py.

Review rejects a call that lacks --structure-review-evidence for a large changed
file, or that grows a block past the line limit, and the agent learns it only
from that rejection. Most source files here are already over the review-pressure
size, so nearly every review paid one rejected call. This runs the same check
review runs, on the same working tree, and reports it while the agent is still
assembling the review call. It never blocks and never records anything.
"""

from __future__ import annotations

import locale
import os
from pathlib import Path
import re
import select
import subprocess
import sys
from typing import Any

from agent_command_runtime import clean_output, run_command
from agent_review_structure import (
    EMPTY_TREE_IDS,
    REVIEW_FUNCTION_LINE_LIMIT,
    REVIEW_SOURCE_FILE_LINE_LIMIT,
    structure_review,
)
from support.bounded_git import GIT_READ_TIMEOUT_SECONDS, GitStreamStalled, run_git, stream_stall_guard
from support.git_read_scope import git_read_scope
from support.native_probe_transport import NativeProbe

PREVIEW_ITEM_LIMIT = 3
DEFAULT_CHANGED_PATH_LIMIT = 25
_BATCH_LIMIT = 1024 * 1024


def _preview_baselines(
    project: Path, paths: list[Path], metadata: dict[str, dict[str, Any]],
) -> dict[Path, str]:
    """Share one HEAD read across owner, action and block checks in this preview only."""
    existing = [path for path in paths if metadata.get(str(path), {}).get("status") == "M"]
    if not 2 <= len(existing) <= DEFAULT_CHANGED_PATH_LIMIT or sys.getfilesystemencoding() != "utf-8":
        return {}
    if any(key.startswith("GIT_TRACE") for key in os.environ):
        return {}
    queries = []
    for path in existing:
        name = path.as_posix()
        query = f"HEAD:{name}"
        # git show also parses pathspecs. Keep it for ambiguous revisions,
        # unusual names and anything that cannot be sent as one line.
        if (metadata[str(path)].get("previous_path") or path.is_absolute() or ".." in path.parts
                or not name.isprintable() or os.path.lexists(project / query)):
            return {}
        queries.append(os.fsencode(query) + b"\n")
    request = b"".join(queries)
    # Send the whole request before reading the first blob. Stay within
    # one atomic pipe write, even on systems with a small pipe buffer.
    if len(request) > min(getattr(select, "PIPE_BUF", 512), 4096):
        return {}
    try:
        raw = _read_head_batch(project, request)
        return _decode_head_batch(existing, raw)
    except (OSError, ValueError, GitStreamStalled):
        # An absent entry leaves every consumer on its original git show path.
        return {}


def _read_head_batch(project: Path, request: bytes) -> bytes:
    args = ("cat-file", "--batch")
    with subprocess.Popen(
        ["git", *args], cwd=project, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""},
    ) as child, stream_stall_guard(child, args, timeout=GIT_READ_TIMEOUT_SECONDS):
        assert child.stdin and child.stdout and child.stderr
        try:
            child.stdin.write(request)
            child.stdin.close()
            raw = child.stdout.read(_BATCH_LIMIT + 1)
            if len(raw) > _BATCH_LIMIT or child.stderr.read(1) or child.wait():
                return b""
            return raw
        finally:
            if child.poll() is None:
                child.kill()


def _decode_head_batch(paths: list[Path], raw: bytes) -> dict[Path, str]:
    """Require one complete blob per request, in order, or defer the entire batch."""
    offset = 0
    texts = {}
    encoding = locale.getpreferredencoding(False)
    for path in paths:
        end = raw.find(b"\n", offset, offset + 96)
        if end < 0:
            return {}
        match = re.fullmatch(rb"(?:[0-9a-f]{40}|[0-9a-f]{64}) blob ([0-9]+)", raw[offset:end])
        if not match:
            return {}
        start = end + 1
        end = start + int(match[1])
        if raw[end:end + 1] != b"\n":
            return {}
        text = raw[start:end].decode(encoding).replace("\r\n", "\n").replace("\r", "\n")
        texts[path] = clean_output(text)
        offset = end + 1
    return texts if offset == len(raw) else {}


def _preview_discovery(project: Path) -> dict[str, dict[str, Any]] | None:
    """Read HEAD and its tree, the worktree diff and the index once each."""
    if (not (project / ".git").exists() or "GIT_DIR" in os.environ or "GIT_WORK_TREE" in os.environ
            or any(key.startswith("GIT_TRACE") for key in os.environ)):
        return None

    def read(*args):
        result = run_git(["git", *args], cwd=project, capture_output=True, text=True)
        if result.returncode or result.stderr or clean_output(result.stdout) != result.stdout:
            raise ValueError("uncertain preview observation")
        return result.stdout

    try:
        head, tree = read("rev-parse", "--revs-only", "HEAD", "HEAD^{tree}", "--").splitlines()
        if (len(head) not in (40, 64) or len(head) != len(tree)
                or not re.fullmatch("[0-9a-f]+", head + tree) or tree in EMPTY_TREE_IDS):
            return None
        raw = read("diff", "--raw", "--numstat", "-z", "--diff-filter=ACDMRTUXB", "--relative", "HEAD", "--")
        status, counts, deleted = _split_preview_diff(raw)
        listing = read("ls-files", "-t", "-z", "--cached", "--others", "--exclude-standard", "--")
        groups = {"H ": [], "? ": []}
        for entry in listing.split("\0")[:-1]:
            if entry[:2] not in groups or len(entry) <= 2:
                return None
            groups[entry[:2]].append(entry[2:] + "\0")
        if listing and not listing.endswith("\0"):
            return None
    except (OSError, ValueError):
        return None
    return {key: {"returncode": 0, "stdout": value, "stderr": ""} for key, value in (
        ("rev_parse_head", head + "\n"), ("diff_name_status", status), ("diff_numstat", counts),
        ("diff_deleted_paths", deleted), ("ls_files_untracked", "".join(groups["? "])),
        ("ls_files_copy_candidates", "".join(groups["H "])),
    )}


def _split_preview_diff(raw: str) -> tuple[str, str, str]:
    """Require matching raw and numstat paths. Renames and conflicts use the full reader."""
    if not raw:
        return "", "", ""
    parts = raw.split("\0")
    if parts.pop() or len(parts) % 3:
        raise ValueError("incomplete preview diff")
    size = len(parts) // 3
    statuses, deleted = [], []
    for index in range(size):
        header, path = parts[index * 2:index * 2 + 2]
        match = re.fullmatch(r":[0-7]{6} [0-7]{6} [0-9a-f]+ [0-9a-f]+ ([ADM])", header)
        adds, drops, counted = parts[size * 2 + index].split("\t", 2)
        if (not match or not path or path != counted
                or not ((adds == drops == "-") or (adds.isdecimal() and drops.isdecimal()))):
            raise ValueError("ambiguous preview diff")
        statuses.extend((match[1], path))
        if match[1] == "D":
            deleted.append(path + "\0")
    return "\0".join(statuses) + "\0", "\0".join(parts[size * 2:]) + "\0", "".join(deleted)


def structure_review_preview(project: Path) -> list[str]:
    """Lines naming what review will reject in the current working tree, or none."""

    try:
        # Use the same absent-ref batch as review. The preview must not
        # consume a prior observation or populate the next checkpoint.
        with git_read_scope():
            structure = structure_review(
                project, REVIEW_SOURCE_FILE_LINE_LIMIT, REVIEW_FUNCTION_LINE_LIMIT, run_command,
                preview_baselines=_preview_baselines if NativeProbe.suppressed() else None,
                preview_discovery=_preview_discovery if NativeProbe.suppressed() else None,
            )
    except (OSError, RuntimeError, ValueError):
        return []
    changed_count = len((structure.get("discovery") or {}).get("path_metadata") or {})
    failures = structure.get("failures") or []
    warnings = structure.get("warnings") or []
    review_files = structure.get("structure_review_files") or []
    if not failures and not warnings and not review_files and changed_count <= DEFAULT_CHANGED_PATH_LIMIT:
        return []
    reply = NativeProbe.request("--completion-probe", "review-structure-preview-advisory", {
        "changed_count": changed_count,
        "path_limit": DEFAULT_CHANGED_PATH_LIMIT,
        "item_limit": PREVIEW_ITEM_LIMIT,
        "failures": failures,
        "warnings": warnings,
        "review_files": [
            {
                "path": str(item["path"]),
                "line_count": int(item["line_count"]),
                "limit": int(item["limit"]),
            }
            for item in review_files
        ],
    })
    lines = reply.get("lines") if reply else None
    if isinstance(lines, list) and all(isinstance(line, str) for line in lines):
        return lines
    return _advisory_lines(changed_count, failures, warnings, review_files)


def _advisory_lines(
    changed_count: int,
    failures: list[str],
    warnings: list[str],
    review_files: list[dict[str, object]] = (),
) -> list[str]:
    lines: list[str] = []
    if changed_count > DEFAULT_CHANGED_PATH_LIMIT:
        lines.append(
            f"Review preview: working tree has {changed_count} changed paths "
            f"(default limit {DEFAULT_CHANGED_PATH_LIMIT}); pass --max-changed-paths {changed_count} "
            "(or narrow scope with --review-scope pathspec --review-path <owned-path>) on review."
        )
    if failures:
        lines.append(f"Review preview: structure review will fail on {_summary(failures)}; fix before review.")
    if warnings or review_files:
        files_note = (
            " Structure-review files: "
            + ", ".join(
                f"{item['path']} ({item['line_count']} lines, >{item['limit']})"
                for item in review_files
            )
            + "."
            if review_files
            else ""
        )
        reason = f" because {_summary(warnings)}" if warnings else ""
        lines.append(
            "Review preview: review will require --structure-review-evidence"
            f"{reason}.{files_note} In it, state per file whether the change expands its public "
            "owner surface and why the code stays there."
        )
    return lines


def _summary(items: list[str]) -> str:
    shown = "; ".join(items[:PREVIEW_ITEM_LIMIT])
    if len(items) > PREVIEW_ITEM_LIMIT:
        shown += f"; and {len(items) - PREVIEW_ITEM_LIMIT} more"
    return shown
