"""Workspace policy helpers shared by Moru Core hooks."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

from support.bounded_git import run_git


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(
            k in right and _same_json(v, right[k]) for k, v in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_workspace_policy(payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    from support.native_probe_transport import NativeProbe

    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", "capsule-workspace-doc-policy", {
        "mode": "workspace_policy", **payload,
    })
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def is_writing_workspace(project: Path) -> bool:
    """Return true for a draft-only writing workspace documented by AGENTS.md."""
    instructions = project / "AGENTS.md"
    drafts = project / "drafts"
    if not instructions.exists() or not drafts.is_dir():
        return False
    try:
        raw_text = instructions.read_text(encoding="utf-8")
    except OSError:
        return False
    text = raw_text.lower()
    expected = (
        "writing workspace instructions" in text
        or "primary workspace for blog posts" in text
        or "local_writing_workspace" in text
    )
    return _exact_workspace_policy(
        {"submode": "writing_instructions", "text": raw_text},
        {"is_writing": expected},
    )["is_writing"]


def is_non_git_workspace(project: Path) -> bool:
    """Return true when no Git repository owns this path.

    A workspace root such as `$HOME` or `~/git` holds repositories without being
    one, so `git status` there fails for a structural reason rather than a
    fixable one. Without this, the gate demands git evidence that cannot exist
    and becomes impossible to satisfy.
    """
    has_git_env = "GIT_DIR" in os.environ or "GIT_WORK_TREE" in os.environ
    has_dot_git = False
    probe_rc: int | None = None
    not_repo = False
    if not has_git_env:
        try:
            current = project.resolve()
        except OSError:
            return False
        has_dot_git = any((candidate / ".git").exists() for candidate in (current, *current.parents))
        if not has_dot_git:
            try:
                probe = run_git(["git", "rev-parse", "--git-dir"], cwd=current,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                env={**os.environ, "LC_ALL": "C"})
                probe_rc = probe.returncode
                not_repo = b"not a git repository" in probe.stderr
            except OSError:
                return False
    expected = not has_git_env and not has_dot_git and probe_rc == 128 and not_repo
    return _exact_workspace_policy(
        {
            "submode": "non_git_probe", "has_git_env": has_git_env,
            "has_dot_git": has_dot_git, "probe_returncode": probe_rc,
            "stderr_has_not_a_git_repo": not_repo, "git_status_returncode": None,
        },
        {"is_non_git": expected, "review_only": expected},
    )["is_non_git"]


def writing_diff_result(project: Path, result: dict[str, Any]) -> dict[str, Any]:
    """Accept a diff only when every Git diagnostic is a Markdown hard break."""
    rc = result["returncode"]
    stdout = str(result.get("stdout", ""))
    stderr = str(result.get("stderr") or "")
    is_writing = is_writing_workspace(project) if rc == 2 and not stderr else False
    lines = stdout.removesuffix("\n").split("\n")
    accept = (
        rc == 2 and not stderr and is_writing and len(lines) % 2 == 0
        and all(
            re.fullmatch(r".+\.md:[0-9]+: trailing whitespace\.", header)
            and re.fullmatch(r"\+.*\S  ", addition)
            for header, addition in zip(lines[::2], lines[1::2])
        )
    )
    fallback = (
        {"accept_hard_breaks": True, "returncode": 0, "git_returncode": 2,
         "review_note": "Markdown hard breaks in writing workspace"}
        if accept
        else {"accept_hard_breaks": False, "returncode": rc, "git_returncode": None, "review_note": None}
    )
    verdict = _exact_workspace_policy(
        {"submode": "writing_diff", "returncode": rc, "stdout": stdout,
         "stderr": stderr, "is_writing": is_writing},
        fallback,
    )
    if not verdict["accept_hard_breaks"]:
        return result
    return {**result, "returncode": verdict["returncode"], "git_returncode": verdict["git_returncode"],
            "review_note": verdict["review_note"]}


def is_git_status_review_only(project: Path, git_status: dict[str, Any]) -> bool:
    if git_status.get("returncode") == 0:
        return False
    # A real repo whose status command failed is still a genuine failure; only
    # the absence of a repository makes git evidence structurally unavailable.
    return is_non_git_workspace(project)


def non_git_writing_workspace_note(project: Path) -> str:
    is_writing = is_writing_workspace(project)
    expected = (
        f"{project} is a documented writing workspace without Git tracking; "
        "treat git status/diff evidence as review-only for draft editing"
        if is_writing else
        f"{project} is not inside a Git repository; treat git status/diff "
        "evidence as review-only because it cannot exist for this path"
    )
    return _exact_workspace_policy(
        {"submode": "non_git_note", "project": str(project), "is_writing": is_writing},
        {"note": expected},
    )["note"]

