"""Opt-in before/after regression check using isolated auxiliary worktrees.

owner: AgentRegressionCheck;
allowed imports: stdlib, agent_aux_worktrees.record_owner, agent_verification_hook.execute_unittest;
forbidden imports: arbitrary shell runners, network access, mutation of the primary working tree;
callers/tests: agent_verification_hook, tests/test_agent_regression_check.py;
verification: python3 -m unittest tests/test_agent_regression_check.py.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import uuid
from pathlib import Path
from typing import Any

from agent_aux_worktrees import record_owner

SCHEMA_VERSION = 1
DEFAULT_REGRESSION_TIMEOUT = 60
_OWNER_MARKER_NAME = "moru-regression-owner.json"
_REF_RE = re.compile(r"^[A-Za-z0-9._/@~^][A-Za-z0-9._/@~^:-]{0,199}$")
_ENV_ERROR_RE = re.compile(
    r"(?:^\s*(?:ModuleNotFoundError|ImportError|SyntaxError|IndentationError|TabError|"
    r"NameError|PermissionError|FileNotFoundError|IsADirectoryError|NotADirectoryError):|"
    r"unittest\.loader\._FailedTest|"
    r"^\s*AttributeError:\s+(?:module|type object)\s+'[^']+'\s+has no attribute\b)",
    re.MULTILINE,
)
_SKIPPED_SUMMARY_RE = re.compile(r"^(?:OK|FAILED)\s*\([^)]*\bskipped=[1-9]\d*\b", re.MULTILINE)
_TEST_ERROR_RE = re.compile(r"(?:^ERROR:\s+|^FAILED\s*\([^)]*\berrors=[1-9]\d*\b)", re.MULTILINE)
_FAIL_HEADER_RE = re.compile(r"^FAIL:\s+", re.MULTILINE)
_ASSERTION_ERROR_RE = re.compile(r"^\s*AssertionError(?::|\s*$)", re.MULTILINE)
_FAILED_FAILURES_RE = re.compile(r"^FAILED\s*\([^)]*\bfailures=[1-9]\d*\b[^)]*\)\s*$", re.MULTILINE)
_DISALLOWED_SUMMARY_RE = re.compile(
    r"^FAILED\s*\([^)]*\b(?:errors|skipped|unexpected successes)=[1-9]\d*\b", re.MULTILINE,
)
_EXCERPT_RE = re.compile(
    r"^(?:FAIL:|ERROR:|AssertionError\b|[A-Za-z_][A-Za-z0-9_]*Error:|Ran \d+ test|OK\b|FAILED\b)"
)


def _git(cwd: Path, *args: str, timeout: int = 15) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=timeout, check=False,
    )


def _extract_excerpt(tail: str, *, max_lines: int = 3, max_chars: int = 240) -> str:
    lines = [line.strip() for line in (tail or "").splitlines() if line.strip()]
    if not lines:
        return ""
    picked = [line for line in lines if _EXCERPT_RE.match(line)]
    text = " | ".join((picked or lines)[-max_lines:])
    return text if len(text) <= max_chars else text[: max_chars - 3] + "..."


def _classify_before_failure(
    code: int,
    count: int,
    passed: bool,
    tail: str,
    *,
    after_count: int,
    before_observed: dict[str, Any] | None = None,
    after_observed: dict[str, Any] | None = None,
) -> tuple[str, str]:
    text = tail or ""
    before_obs = before_observed or {}
    after_obs = after_observed or {}
    if code == 124:
        return "timeout", "before_timeout"
    if code == 0 and passed and count > 0:
        return "passed_without_fix", "before_passed_without_fix"
    if count == 0:
        return "environment_error", "before_no_tests_executed"
    if _ENV_ERROR_RE.search(text):
        return "environment_error", "before_environment_error"
    if (before_obs.get("skip_events") or 0) > 0 or _SKIPPED_SUMMARY_RE.search(text):
        return "skipped", "before_skipped"
    if _TEST_ERROR_RE.search(text):
        return "test_error", "before_test_error"
    if count != after_count:
        return "target_mismatch", "before_target_mismatch"
    if after_obs:
        if not (before_obs.get("ids_complete") is True and after_obs.get("ids_complete") is True):
            return "target_mismatch", "before_target_mismatch"
        after_passed_ids = set(after_obs.get("passed_ids") or [])
        after_all_ids = after_passed_ids | set(after_obs.get("failed_ids") or [])
        before_failed_ids = set(before_obs.get("failed_ids") or [])
        before_all_ids = set(before_obs.get("passed_ids") or []) | before_failed_ids
        if (
            not after_all_ids
            or before_all_ids != after_all_ids
            or not before_failed_ids
            or not before_failed_ids.issubset(after_passed_ids)
        ):
            return "target_mismatch", "before_target_mismatch"
    elif before_obs and not (before_obs.get("failed_ids") or []):
        return "unclear_failure", "before_unclear_failure"
    if code == 0 or passed:
        return "unclear_failure", "before_unclear_failure"
    if not (
        _FAIL_HEADER_RE.search(text)
        and _ASSERTION_ERROR_RE.search(text)
        and _FAILED_FAILURES_RE.search(text)
        and not _DISALLOWED_SUMMARY_RE.search(text)
    ):
        return "unclear_failure", "before_unclear_failure"
    return "test_failure", ""


def _validate_base_ref(project: Path, base_ref: str) -> tuple[str | None, str]:
    ref = (base_ref or "").strip()
    if not ref or ref.startswith("-") or not _REF_RE.fullmatch(ref):
        return None, "invalid_target"
    inside = _git(project, "rev-parse", "--is-inside-work-tree")
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return None, "non_git_workspace"
    resolved = _git(project, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
    if resolved.returncode != 0 or not resolved.stdout.strip():
        return None, "invalid_target"
    return resolved.stdout.strip(), ""


def _resolve_single_test_path(project: Path, test_dir: Path, raw: str) -> Path | None:
    text = (raw or "").strip()
    if not text:
        return None
    candidate = Path(text)
    if not candidate.is_absolute() and ".." in candidate.parts:
        return None
    path = candidate if candidate.is_absolute() else project / candidate
    try:
        if path.is_symlink():
            return None
        resolved = path.resolve(strict=True)
    except OSError:
        return None
    if not resolved.is_file() or resolved.suffix != ".py":
        return None
    if not resolved.is_relative_to(project) or not resolved.is_relative_to(test_dir):
        return None
    return resolved


def _resolve_selector_files(test_dir: Path, selectors: list[str]) -> list[Path] | None:
    found: list[Path] = []
    seen: set[Path] = set()
    for selector in selectors:
        parts = [part for part in str(selector).split(".") if part]
        if not parts:
            return None
        matched_any = False
        for end in range(1, len(parts) + 1):
            prefix = test_dir.joinpath(*parts[:end])
            for candidate in (prefix.with_suffix(".py"), prefix / "__init__.py"):
                if candidate.exists() and not candidate.is_symlink() and candidate.is_file():
                    resolved = candidate.resolve()
                    if not resolved.is_relative_to(test_dir):
                        return None
                    if resolved not in seen:
                        seen.add(resolved)
                        found.append(resolved)
                    matched_any = True
        if not matched_any:
            return None
    return found or None


def resolve_regression_test_paths(
    project: Path, test_directory: str, test_pattern: str,
    test_selectors: list[str], explicit_paths: list[str],
) -> list[Path] | None:
    project_root = project.resolve()
    try:
        test_dir = (project_root / test_directory).resolve(strict=True)
    except OSError:
        return None
    if not test_dir.is_dir() or not test_dir.is_relative_to(project_root):
        return None
    if explicit_paths:
        resolved: list[Path] = []
        for raw in explicit_paths:
            item = _resolve_single_test_path(project_root, test_dir, raw)
            if item is None:
                return None
            if item not in resolved:
                resolved.append(item)
        return resolved
    if test_selectors:
        return _resolve_selector_files(test_dir, list(test_selectors))
    matched = [
        p.resolve() for p in sorted(test_dir.glob(test_pattern))
        if p.is_file() and not p.is_symlink() and p.suffix == ".py" and p.resolve().is_relative_to(test_dir)
    ]
    return matched or None


def _copy_test_files(project: Path, worktree: Path, files: list[Path]) -> None:
    project_root, work_root = project.resolve(), worktree.resolve()
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    for src in files:
        rel = src.relative_to(project_root)
        if rel.is_absolute() or ".." in rel.parts:
            raise ValueError("unsafe relative test path")
        current = work_root
        for part in rel.parent.parts:
            current = current / part
            if os.path.lexists(current):
                if current.is_symlink() or not current.is_dir():
                    raise ValueError("baseline destination traverses symlink or non-directory")
            else:
                current.mkdir()
        if not current.resolve(strict=True).is_relative_to(work_root):
            raise ValueError("baseline destination escapes worktree")
        dst = current / rel.name
        if os.path.lexists(dst):
            if dst.is_symlink() or not dst.is_file():
                raise ValueError("baseline destination is a symlink or non-regular file")
        src_fd = os.open(src, os.O_RDONLY | no_follow)
        try:
            if not stat.S_ISREG(os.fstat(src_fd).st_mode):
                raise ValueError("source test path is not a regular file")
            dst_fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | no_follow, 0o644)
            try:
                if not stat.S_ISREG(os.fstat(dst_fd).st_mode):
                    raise ValueError("destination test path is not a regular file")
                with os.fdopen(src_fd, "rb") as reader, os.fdopen(dst_fd, "wb") as writer:
                    src_fd = dst_fd = -1
                    shutil.copyfileobj(reader, writer)
            finally:
                if dst_fd >= 0:
                    os.close(dst_fd)
        finally:
            if src_fd >= 0:
                os.close(src_fd)


def _record_regression_owner(worktree: Path, project_root: Path, run_id: str, token: str) -> None:
    git_dir_proc = _git(worktree, "rev-parse", "--absolute-git-dir")
    if git_dir_proc.returncode != 0 or not git_dir_proc.stdout.strip():
        raise RuntimeError("unable to resolve worktree git dir")
    marker = Path(git_dir_proc.stdout.strip()) / _OWNER_MARKER_NAME
    payload = {
        "project": str(project_root),
        "worktree": str(worktree),
        "run_id": run_id,
        "token": token,
    }
    marker.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def _is_owned_regression_worktree(
    project: Path, worktree: Path, *, expected_token: str, expected_run_id: str = "",
) -> bool:
    if not expected_token:
        return False
    project_root = project.resolve()
    expected_root = project_root / ".moru" / "worktrees"
    if (
        not expected_root.is_dir()
        or expected_root.is_symlink()
        or expected_root.resolve() != expected_root
        or worktree.parent != expected_root
        or not worktree.name.startswith("regression-")
        or not os.path.lexists(worktree)
        or worktree.is_symlink()
        or not worktree.is_dir()
    ):
        return False
    try:
        if worktree.resolve(strict=True) != worktree:
            return False
    except OSError:
        return False
    git_pointer = worktree / ".git"
    if git_pointer.is_symlink() or not git_pointer.is_file():
        return False
    listing = _git(project_root, "worktree", "list", "--porcelain", "-z")
    if listing.returncode != 0:
        return False
    matched_block = None
    for block in listing.stdout.split("\0\0"):
        fields = block.split("\0")
        if fields and fields[0] == f"worktree {worktree}":
            matched_block = fields
            break
    if (
        matched_block is None
        or "detached" not in matched_block
        or any(field.startswith("locked") for field in matched_block)
    ):
        return False
    git_dir_proc = _git(worktree, "rev-parse", "--absolute-git-dir")
    if git_dir_proc.returncode != 0 or not git_dir_proc.stdout.strip():
        return False
    marker = Path(git_dir_proc.stdout.strip()) / _OWNER_MARKER_NAME
    if not os.path.lexists(marker) or marker.is_symlink() or not marker.is_file():
        return False
    try:
        owner = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        isinstance(owner, dict)
        and owner.get("project") == str(project_root)
        and owner.get("worktree") == str(worktree)
        and owner.get("token") == expected_token
        and owner.get("run_id") == expected_run_id
    )


def _cleanup_worktree(
    project: Path, worktree: Path, *, expected_token: str, expected_run_id: str = "",
) -> bool:
    if not _is_owned_regression_worktree(
        project, worktree, expected_token=expected_token, expected_run_id=expected_run_id,
    ):
        return False
    _git(worktree, "reset", "--hard", "-q")
    _git(worktree, "clean", "-fdxq")
    removed = _git(project, "worktree", "remove", str(worktree))
    if removed.returncode != 0 and worktree.exists() and not worktree.is_symlink():
        for root, dirs, _files in os.walk(worktree, topdown=False, followlinks=False):
            for name in dirs:
                if name == "__pycache__":
                    candidate = Path(root) / name
                    if not candidate.is_symlink():
                        shutil.rmtree(candidate, ignore_errors=True)
        removed = _git(project, "worktree", "remove", str(worktree))
    return removed.returncode == 0 and not os.path.lexists(worktree)


def _before_command_for_worktree(command: list[str], project: Path, worktree: Path) -> list[str]:
    project_root, work_root = project.resolve(), worktree.resolve()
    rel_test_dir = Path(command[4]).resolve().relative_to(project_root)
    return [command[0], command[1], command[2], str(work_root), str(work_root / rel_test_dir), command[5]]


def format_regression_summary(report: dict[str, Any]) -> str:
    status, base_ref = report.get("status", "unverified"), report.get("base_ref", "")
    before, after = report.get("before") or {}, report.get("after") or {}
    if status == "verified":
        tests = ", ".join(report.get("test_paths") or [])
        return f"Regression check: VERIFIED (before=FAIL [{before.get('failure_class', 'test_failure')}] -> after=PASS; base={base_ref}; tests={tests})"
    if status == "failed":
        return f"Regression check: FAILED (after check failed with exit={after.get('exit_code')}; base={base_ref})"
    return f"Regression check: UNVERIFIED (reason={report.get('unverified_reason') or 'unspecified'}; before={before.get('failure_class', 'not_run')}; base={base_ref})"


def _build_report(
    *, status: str, command: list[str], base_ref: str, test_paths: list[str],
    before: dict[str, Any], after: dict[str, Any],
    unverified_reason: str = "", worktree_cleaned: bool = True,
) -> dict[str, Any]:
    scope_target = ", ".join(test_paths) if test_paths else command[-1]
    report = {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "kind": "test",
        "command": " ".join(command),
        "base_ref": base_ref,
        "test_paths": test_paths,
        "before": before,
        "after": after,
        "scope_note": f"Covers only selected unittest target ({scope_target}) against base {base_ref}; does not prove absence of unrelated regressions.",
        "unverified_reason": unverified_reason,
        "worktree_cleaned": worktree_cleaned,
    }
    report["summary"] = format_regression_summary(report)
    return report


def run_regression_check(
    *, project: Path, command: list[str], test_directory: str, test_pattern: str,
    test_selectors: list[str], base_ref: str, test_paths: list[str], timeout: int,
    run_id: str, after_code: int, after_count: int, after_passed: bool,
    after_stable: bool, after_tail: str, after_observed: dict[str, Any] | None = None,
    runner=None,
) -> dict[str, Any]:
    from agent_verification_hook import execute_unittest

    project_root = project.resolve()
    after_info = {"exit_code": after_code, "tests_run": after_count, "successful": bool(after_passed),
                  "excerpt": _extract_excerpt(after_tail)}
    idle = {"exit_code": None, "tests_run": 0, "successful": False, "failure_class": "not_run", "excerpt": ""}
    if after_code == 124:
        return _build_report(status="unverified", command=command, base_ref=base_ref, test_paths=[],
                             before=idle, after=after_info, unverified_reason="after_timeout")
    if not (after_code == 0 and after_passed and after_count > 0):
        return _build_report(status="failed", command=command, base_ref=base_ref, test_paths=[],
                             before=idle, after=after_info)
    if not after_stable:
        return _build_report(status="unverified", command=command, base_ref=base_ref, test_paths=[],
                             before=idle, after=after_info, unverified_reason="inputs_changed")
    if type(timeout) is not int or timeout <= 0:
        return _build_report(status="unverified", command=command, base_ref=base_ref, test_paths=[],
                             before=idle, after=after_info, unverified_reason="invalid_target")

    base_commit, ref_error = _validate_base_ref(project_root, base_ref)
    if ref_error or not base_commit:
        return _build_report(status="unverified", command=command, base_ref=base_ref, test_paths=[],
                             before=idle, after=after_info, unverified_reason=ref_error or "invalid_target")
    resolved_files = resolve_regression_test_paths(project_root, test_directory, test_pattern, test_selectors, test_paths)
    if not resolved_files:
        return _build_report(status="unverified", command=command, base_ref=base_ref, test_paths=[],
                             before=idle, after=after_info, unverified_reason="invalid_target")

    rel_paths = [item.relative_to(project_root).as_posix() for item in resolved_files]
    work_root = project_root / ".moru" / "worktrees"
    worktree = work_root / f"regression-{uuid.uuid4().hex[:12]}"
    owner_token = uuid.uuid4().hex
    created_worktree = False
    worktree_cleaned = True
    before_info = idle
    failure_class = "not_run"
    unverified_reason = ""
    try:
        if os.path.lexists(work_root) and (work_root.is_symlink() or not work_root.is_dir() or work_root.resolve() != work_root):
            raise ValueError("unsafe worktree root")
        work_root.mkdir(parents=True, exist_ok=True)
        added = _git(project_root, "worktree", "add", "--detach", str(worktree), base_commit)
        if added.returncode != 0 or not worktree.is_dir() or worktree.is_symlink():
            unverified_reason = "worktree_isolation_failed"
            worktree_cleaned = not os.path.lexists(worktree)
        else:
            created_worktree = True
            _record_regression_owner(worktree, project_root, run_id, owner_token)
            if run_id:
                record_owner(worktree, project_root, run_id)
            _copy_test_files(project_root, worktree, resolved_files)
            before_cmd = _before_command_for_worktree(command, project_root, worktree)
            before_observed: dict[str, Any] = {}
            before_capture: dict[str, str] = {}
            b_code, b_count, b_passed = (runner or execute_unittest)(
                before_cmd, worktree, timeout, observed=before_observed, capture=before_capture,
            )
            b_tail = before_capture.get("tail", "")
            failure_class, unverified_reason = _classify_before_failure(
                b_code, b_count, b_passed, b_tail,
                after_count=after_count, before_observed=before_observed, after_observed=after_observed,
            )
            before_info = {"exit_code": b_code, "tests_run": b_count, "successful": bool(b_passed),
                           "failure_class": failure_class, "excerpt": _extract_excerpt(b_tail)}
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        before_info = idle
        failure_class = "not_run"
        unverified_reason = "worktree_isolation_failed"
    finally:
        if created_worktree:
            worktree_cleaned = _cleanup_worktree(
                project_root, worktree, expected_token=owner_token, expected_run_id=run_id,
            )

    status = "verified" if failure_class == "test_failure" and not unverified_reason else "unverified"
    return _build_report(
        status=status, command=command, base_ref=base_ref, test_paths=rel_paths,
        before=before_info, after=after_info, unverified_reason=unverified_reason,
        worktree_cleaned=worktree_cleaned,
    )
