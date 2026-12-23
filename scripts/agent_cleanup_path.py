"""Owner: exact sibling directory cleanup admission; allowed imports: stdlib;
forbidden imports: mutation and lifecycle writers; callers/tests: sub-run entry,
Claude pretool gate and test_agent_cleanup_path; verification: unittest.
"""
import json
import os
import re
import shlex
import stat
import subprocess
import unicodedata
from pathlib import Path


def validate_path(path, effect, command, isolation):
    if path is None:
        return
    if (effect != "destructive" or command != "cleanup" or isolation != "worktree"
            or not re.fullmatch(r"/[\w./@+ -]+", path) or path.startswith("//")
            or path not in (str(Path(path)), str(Path(path)) + "/")
            or ".." in Path(path).parts or Path(path) == Path("/")):
        raise ValueError("--approved-path requires one literal absolute directory and destructive worktree cleanup")


def _git(root, *args):
    result = subprocess.run(["git", "--no-replace-objects", "-C", str(root), *args],
                            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
                            capture_output=True, check=True, timeout=5)
    return result.stdout.decode().removesuffix("\n")


def _idle(target):
    # Require a positive observation of our own directory descriptor. Empty
    # output could mean lsof failed to inspect the tree.
    fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        result = subprocess.run(["lsof", "-nP", "-Fpf", "+D", str(target), str(target)],
                                capture_output=True, text=True, timeout=8)
        # Darwin reports 1 for unmatched search terms even with a matched fd.
        return (result.returncode in (0, 1) and not result.stderr
                and result.stdout.splitlines() == [f"p{os.getpid()}", f"f{fd}"])
    finally:
        os.close(fd)


def _plain_tree(directory, device):
    with os.scandir(directory) as entries:
        for entry in entries:
            info = entry.stat(follow_symlinks=False)
            if entry.name.casefold() in (".git", ".moru") or info.st_dev != device:
                return False
            if stat.S_ISDIR(info.st_mode):
                if not _plain_tree(entry.path, device):
                    return False
            elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return False
    return True


def _key(path):
    return unicodedata.normalize("NFD", path).casefold()


def _safe_target(actor, target):
    common = _git(actor, "rev-parse", "--path-format=absolute", "--git-common-dir")
    main = Path(common).parent
    base = main / ".moru/worktrees"
    name, *parts = target.relative_to(base).parts
    sibling = base / name
    if (not parts or actor.parent != base or sibling.samefile(actor)
            or target.resolve(strict=True) != target or not target.is_dir()
            or any(p.is_symlink() for p in (target, *target.parents))
            or not (sibling / ".git").is_file()
            or _git(sibling, "rev-parse", "--path-format=absolute", "--git-common-dir") != common
            or f"worktree {sibling}" not in _git(main, "worktree", "list", "--porcelain", "-z").split("\0")):
        return False
    # Reserve all runtime state except the known disposable download tree.
    if parts[:2] == [".moru", "unity-installers"]:
        parts = parts[1:]
    if any(p.casefold() in (".git", ".moru") for p in parts):
        return False
    for parent in target.parents:
        if parent == sibling:
            break
        if os.path.lexists(parent / ".git"):
            return False
    relative = _key(str(target.relative_to(sibling)))
    # Uncommitted source may not be in the index yet. In a checkout with
    # run history, require an ignored directory as well.
    if os.path.lexists(sibling / ".moru/runs"):
        _git(sibling, "check-ignore", "-q", "--", str(target))
    for args in (("ls-files", "-z"), ("ls-tree", "-rz", "--name-only", "HEAD")):
        for tracked in _git(sibling, *args).split("\0"):
            path = _key(tracked)
            if path == relative or path.startswith(relative + "/") or relative.startswith(path + "/"):
                return False
    device = sibling.stat().st_dev
    return target.stat().st_dev == device and _plain_tree(target, device) and _idle(target)


def approved_removal(cwd, session, command, tokens, lookup, fresh):
    try:
        if (not session or len(tokens) != 4 or tokens[:3] != ["rm", "-r", "--"]
                or not re.fullmatch(r"""[\w./@+ '"-]+""", command) or shlex.split(command) != tokens):
            return False
        actor = Path(_git(cwd, "rev-parse", "--show-toplevel"))
        evidence = lookup(actor, session)
        if not evidence or not fresh(evidence):
            return False
        record = json.loads(evidence.read_text())
        marker = evidence.with_name("sub-run-binding.json")
        if marker.is_symlink():
            return False
        grant = json.loads(marker.read_text())
        route = record["route"]
        envelope = route["request_classification"]["intent_envelope"]
        path = grant["approvedPath"]
        validate_path(path, envelope["effective_effect"], route["command"], "worktree")
        validate_path(tokens[3], "destructive", "cleanup", "worktree")
        return (grant["coreRunId"] == record["agent_run_id"] == evidence.parent.name
                and grant["workDir"] == record["project"] == str(actor)
                and record["runtime_session"]["session_id"] == session
                and not record.get("execution_mode", {}).get("read_only")
                and envelope["authority"] == "envelope" and envelope["schema_valid"] is True
                and envelope["failures"] == [] and Path(path) == Path(tokens[3])
                and _safe_target(actor, Path(path)))
    except (KeyError, TypeError, AttributeError, ValueError, RuntimeError, OSError, subprocess.SubprocessError):
        return False
