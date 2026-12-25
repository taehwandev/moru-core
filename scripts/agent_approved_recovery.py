"""Admit exact recoveries an owner-approved sub run could not perform.

Owner: moving or removing a dead, empty primary `.git/index.lock`;
discarding uncommitted copies in a sibling worktree when an integration
branch already holds every one of them; and discarding the sibling worktrees
the owner named with `--approved-discard`, whatever they hold uncommitted.
Allowed imports: stdlib, checkout readers and agent_cleanup_path's Git reader.
Forbidden imports: claude_pretool_gate, mutation and lifecycle writers.
Callers/tests: claude_pretool_gate (_cleanup_verdict, _removal_verdict),
agent_sub_run and agent_sub_run_preflight (approved_worktrees), agent_lead_worktree;
tests/test_agent_approved_recovery.py.
Verification: that test module.

The gate answers are only "admit" or "no opinion". Every unreadable, ambiguous or
unproven state is "no opinion", so the command keeps its ordinary refusal.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import stat
import subprocess
import time
from pathlib import Path

from agent_checkout_judgment import default_integration_ref, integration_evidence, protected_branch
from agent_cleanup_path import _git, validate_path

LOCK_GRACE_SECONDS = 600
GRANT_KEY = "approvedDiscardWorktrees"
_INTEGRATION = ("main", "develop")
_GIT_REDIRECTS = {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"}
_LITERAL = re.compile(r"""[\w./@+: '"-]+""")
_ARCHIVE_LITERAL = re.compile(r"""[\w./@+:= '"-]+""")
_ARCHIVE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
_BUSY = ("index.lock", "MERGE_HEAD", "REBASE_HEAD", "rebase-merge", "rebase-apply",
         "CHERRY_PICK_HEAD", "REVERT_HEAD", "sequencer")
_ERRORS = (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError, IndexError,
           subprocess.SubprocessError)


def approved_archive_retirement(cwd, session, command, tokens, lookup, fresh) -> str:
    """Admit a literal `agent_retire_archives.py` call for this session's own repo under destructive approval."""
    try:
        if (not session or len(tokens) < 3 or not _ARCHIVE_LITERAL.fullmatch(command)
                or shlex.split(command) != tokens or _GIT_REDIRECTS & os.environ.keys()):
            return ""
        from claude_bash_readonly import _is_cleanup_script_invocation
        if not _is_cleanup_script_invocation(tokens, cwd) or Path(tokens[1]).name != "agent_retire_archives.py":
            return ""
        positional: list[str] = []
        min_age_seen = False
        index = 2
        while index < len(tokens):
            token = tokens[index]
            option, equals, value = token.partition("=")
            if token == "--dry-run":
                index += 1
            elif option in {"--minimum-age", "--discard"}:
                if not equals:
                    index += 1
                    if index >= len(tokens):
                        return ""
                    value = tokens[index]
                if option == "--minimum-age":
                    if min_age_seen or re.fullmatch(r"\d+", value) is None:
                        return ""
                    min_age_seen = True
                elif _ARCHIVE_NAME.fullmatch(value) is None or value in (".", ".."):
                    return ""
                index += 1
            elif token.startswith("-"):
                return ""
            else:
                positional.append(token)
                index += 1
        if len(positional) != 1:
            return ""
        actor = _granted(cwd, session, lookup, fresh, ("destructive",))
        if not actor:
            return ""
        primary = _primary(actor)
        target = Path(positional[0])
        if (not target.is_absolute() or ".." in target.parts
                or target.resolve(strict=True) != target or target != primary):
            return ""
        return "Verified archive retirement in the session's approved repository."
    except _ERRORS:
        return ""


def approved_recovery(cwd, session, command, tokens, lookup, fresh) -> str:
    """The approval sentence for one exact recovery command, or ""."""
    try:
        if not session or not _LITERAL.fullmatch(command) or shlex.split(command) != tokens:
            return ""
        if tokens[0] in ("mv", "rm"):
            if _lock_command(cwd, tokens) and _granted(cwd, session, lookup, fresh, ("git_write", "destructive")):
                return "Verified recovery of an empty index.lock that no Git process holds."
        elif tokens[:2] == ["git", "-C"] and _discard_command(tokens[3:]):
            actor = _granted(cwd, session, lookup, fresh, ("destructive",), route="cleanup")
            work = Path(tokens[2])
            if actor and work.parent == _primary(actor) / ".moru/worktrees" and _idle_sibling(actor, work):
                if _granted_worktree(actor, session, lookup, tokens[2]):
                    return "Verified discard in the exact worktree the owner approved."
                if _held_by_integration(_primary(actor), work):
                    return "Verified discard of sibling worktree changes the integration branch already holds."
    except _ERRORS:
        pass
    return ""


def approved_worktrees(values, target, effect, command, isolation, actor=None) -> dict:
    """Canonical path -> its branch and tip, for each worktree named by --approved-discard."""
    if effect != "destructive" or (command or "cleanup") != "cleanup" or isolation != "worktree":
        raise ValueError("--approved-discard requires --requested-effect destructive --approved-effect destructive "
                         "and a worktree cleanup")
    root, found = Path(target), {}
    try:
        if root.resolve(strict=True) != root or _primary(root) != root:
            raise ValueError("target")
        default = default_integration_ref(root)
        for value in values:
            text = value if "/" in value else str(root / ".moru/worktrees" / value)
            validate_path(text, "destructive", "cleanup", "worktree")
            work = Path(text)
            block = _sibling(root, work)
            branch = next((row[18:] for row in block if row.startswith("branch refs/heads/")), "")
            if (not block or work == actor or not branch or branch in _INTEGRATION
                    or branch.startswith("release/") or protected_branch(root, branch, default)):
                raise ValueError("worktree")
            found[str(work)] = {"branch": branch, "head": _git(work, "rev-parse", "HEAD")}
    except _ERRORS as error:
        raise ValueError("--approved-discard accepts only an exact registered task worktree directly under "
                         f"{root}/.moru/worktrees, on its own branch, that is not locked, symlinked "
                         "or the current checkout") from error
    return found


def approved_discard(cwd, session, command, tokens, lookup, fresh) -> str:
    """The approval sentence for removing a bound worktree, or then its branch, or ""."""
    try:
        if (not session or not _LITERAL.fullmatch(command) or shlex.split(command) != tokens
                or tokens[0] != "git" or _GIT_REDIRECTS & os.environ.keys()):
            return ""
        actor = _granted(cwd, session, lookup, fresh, ("destructive",), route="cleanup")
        if not actor:
            return ""
        root, arguments = _primary(actor), tokens[1:]
        if arguments[0] == "-C":
            if arguments[1] not in (str(root), str(actor)):
                return ""
            arguments = arguments[2:]
        path = arguments[-1]
        if arguments[:-1] in (["worktree", "remove"], ["worktree", "remove", "--force"], ["worktree", "remove", "-f"]):
            if _idle_sibling(actor, Path(path)) and _granted_worktree(actor, session, lookup, path):
                return "Verified removal of the exact worktree the owner approved."
        elif arguments[:-1] in (["branch", "-d"], ["branch", "-D"]) and _granted_branch(
                actor, root, session, lookup, path):
            return "Verified removal of the approved worktree's integrated branch."
    except _ERRORS:
        pass
    return ""


def _grant(actor, session, lookup) -> dict:
    """The worktrees bound to this exact run at preflight."""
    evidence = lookup(actor, session)
    marker = evidence.with_name("sub-run-binding.json")
    if marker.is_symlink() or not marker.is_file():
        return {}
    binding = json.loads(marker.read_text(encoding="utf-8"))
    if binding.get("coreRunId") != evidence.parent.name or binding.get("workDir") != str(actor):
        return {}
    return binding.get(GRANT_KEY) or {}


def _granted_worktree(actor, session, lookup, path) -> bool:
    """The checkout is still the one approved: same branch, no commit since."""
    bound = _grant(actor, session, lookup).get(path)
    return bool(bound) and approved_worktrees(
        [path], _primary(actor), "destructive", "cleanup", "worktree", actor) == {path: bound}


def _granted_branch(actor, root, session, lookup, branch) -> bool:
    """Only after its worktree is gone, and only when an integration branch keeps every commit."""
    for path, bound in _grant(actor, session, lookup).items():
        if bound["branch"] != branch:
            continue
        listing = _git(root, "worktree", "list", "--porcelain", "-z").split("\0")
        return (not os.path.lexists(path) and f"worktree {path}" not in listing
                and f"branch refs/heads/{branch}" not in listing
                and branch not in _INTEGRATION and not branch.startswith("release/")
                and not protected_branch(root, branch, default_integration_ref(root))
                and _git(root, "show-ref", "--verify", "--hash", f"refs/heads/{branch}") == bound["head"]
                and any(integration_evidence(root, bound["head"], ref) for ref in _integration_refs(root)))
    return False


def _granted(cwd, session, lookup, fresh, effects, route=""):
    """The session's own checkout when its bound run carries one of these approved effects."""
    actor = Path(_git(cwd, "rev-parse", "--show-toplevel"))
    evidence = lookup(actor, session)
    if not evidence or not fresh(evidence):
        return None
    record = json.loads(evidence.read_text(encoding="utf-8"))
    envelope = record["route"]["request_classification"]["intent_envelope"]
    ok = (record["agent_run_id"] == evidence.parent.name and record["project"] == str(actor)
          and record["runtime_session"]["session_id"] == session
          and not record.get("execution_mode", {}).get("read_only")
          and envelope["authority"] == "envelope" and envelope["schema_valid"] is True
          and envelope["failures"] == [] and envelope["effective_effect"] in effects
          and (not route or record["route"]["command"] == route))
    return actor if ok else None


def _primary(checkout) -> Path:
    """The primary checkout, only for the ordinary `<primary>/.git` layout."""
    common = Path(_git(checkout, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    if common.name != ".git" or common.is_symlink() or common.resolve() != common:
        raise ValueError("unusual Git directory")
    return common.parent


def _lock_command(cwd, tokens) -> bool:
    lock = _primary(cwd) / ".git/index.lock"
    if tokens[0] == "mv":
        if len(tokens) != 4 or tokens[1] != "-n":
            return False
        named, saved = (cwd / token for token in tokens[2:])
        if (saved.parent != lock.parent or not re.fullmatch(r"index\.lock\.stale-[\w.-]+", saved.name)
                or os.path.lexists(saved)):
            return False
    elif len(tokens) == 2 or (len(tokens) == 3 and tokens[1] in ("-f", "--")):
        named = cwd / tokens[-1]
    else:
        return False
    return named == lock and _dead_lock(lock)


def _dead_lock(lock) -> bool:
    fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_size or info.st_nlink != 1
                or time.time() - info.st_mtime < LOCK_GRACE_SECONDS):
            return False
        if _git_may_hold(lock) or _git_older_than(info.st_mtime):
            return False
        now = os.lstat(lock)
        return (now.st_ino, now.st_dev, now.st_size, now.st_mtime) == (
            info.st_ino, info.st_dev, 0, info.st_mtime)
    finally:
        os.close(fd)


def _git_may_hold(lock) -> bool:
    """Read-only file watchers do not own a lock; Git, or any writer, does."""
    result = subprocess.run(["lsof", "-nP", "-Fpcfa", str(lock)], capture_output=True, text=True, timeout=10)
    if result.returncode not in (0, 1) or result.stderr.strip():
        return True
    pid, name, seen_self = 0, "", False
    for line in result.stdout.splitlines():
        kind, value = line[:1], line[1:]
        if kind == "p":
            pid, name = int(value), ""
        elif kind == "c":
            name = value
        elif kind == "a":
            seen_self = seen_self or pid == os.getpid()
            if pid != os.getpid() and (name.startswith("git") or value.strip() != "r"):
                return True
    # Our own descriptor must be listed, or lsof did not really look.
    return not seen_self


def _git_older_than(created) -> bool:
    """Git can hold a lock whose descriptor it closed; its maker started before the lock did."""
    result = subprocess.run(["ps", "-axww", "-o", "etime=,command="], capture_output=True, text=True,
                            errors="replace", timeout=10, check=True)
    rows = [line.split(None, 1) for line in result.stdout.splitlines() if line.strip()]
    if not rows:
        return True
    now = time.time()
    for elapsed, *rest in rows:
        words = rest[0].split() if rest else []
        name = Path(words[0]).name if words else ""
        # The file watcher daemon lives for hours and never writes an index.
        if (name != "git" and not name.startswith("git-")) or "fsmonitor--daemon" in words:
            continue
        days, _, clock = elapsed.rpartition("-")
        seconds = 0
        for part in clock.split(":"):
            seconds = seconds * 60 + int(part)
        if now - (seconds + int(days or 0) * 86400) <= created + 2:
            return True
    return False


def _discard_command(arguments) -> bool:
    """Forms that only put this checkout's files back to HEAD or its index."""
    if arguments in (["reset", "--hard"], ["reset", "--hard", "HEAD"]):
        return True
    if "--" not in arguments:
        return False
    split = arguments.index("--")
    head, paths = arguments[:split], arguments[split + 1:]
    if not paths or any(path.startswith(":") for path in paths):
        return False
    if head[:1] == ["restore"]:
        return len(head) == len(set(head)) and set(head[1:]) <= {"--staged", "--worktree"}
    return head in (["checkout"], ["clean", "-f"], ["clean", "-fd"], ["clean", "-f", "-d"])


def _sibling(root, work) -> list[str]:
    """Git's own record of an unlocked task worktree at exactly this path, or []."""
    if (work.parent != root / ".moru/worktrees" or work.resolve(strict=True) != work
            or not (work / ".git").is_file() or (work / ".git").is_symlink() or _primary(work) != root
            or Path(_git(work, "rev-parse", "--show-toplevel")) != work):
        return []
    blocks = [block.split("\0") for block in
              _git(root, "worktree", "list", "--porcelain", "-z").split("\0\0")]
    fields = next((block for block in blocks if block[0] == f"worktree {work}"), [])
    return [] if any(field.startswith(("locked", "prunable")) for field in fields) else fields


def _idle_sibling(actor, work) -> bool:
    from agent_linked_checkout import registered_task
    try:
        registered_task(_primary(actor), work)
    except _ERRORS:
        return False
    if work == actor:
        return False
    gitdir = Path(_git(work, "rev-parse", "--absolute-git-dir"))
    if any(os.path.lexists(gitdir / name) for name in _BUSY):
        return False
    return not _in_use(work)


def _in_use(work) -> bool:
    from agent_aux_worktrees import _cwd_paths
    from agent_repository_checkouts import STALE_RUN_STATES, hq_checkout_removal_hazard, unsettled_run_states
    from agent_run_owner import owner_is_gone
    from agent_state_read import registry_path

    if hq_checkout_removal_hazard(work) or not set(unsettled_run_states(work)) <= STALE_RUN_STATES:
        return True
    registry = registry_path(work)
    if registry.exists():
        for row in json.loads(registry.read_text(encoding="utf-8"))["runs"]:
            if row["state"] in STALE_RUN_STATES and not all(
                    owner_is_gone(row.get(key)) for key in ("owner", "claim_owner")):
                return True
    return any(path.is_relative_to(work) for path in _cwd_paths()) or _open_files(work)


def _open_files(work) -> bool:
    """Whether another process holds any file open here; an unreadable listing counts as held."""
    result = subprocess.run(["lsof", "-nP", "-Fpn"], capture_output=True, text=True, errors="replace", timeout=20)
    if result.returncode or result.stderr.strip() or not result.stdout:
        return True
    pid = 0
    for line in result.stdout.splitlines():
        if line[:1] == "p":
            pid = int(line[1:])
        elif pid != os.getpid() and (line == f"n{work}" or line.startswith(f"n{work}/")):
            return True
    return False


def _integration_refs(root) -> list[str]:
    """The default branch plus main and develop, local and published, that exist here."""
    base = default_integration_ref(root) or ""
    name = base.removeprefix("refs/remotes/origin/").removeprefix("refs/heads/")
    names = dict.fromkeys(([name] if name and protected_branch(root, name, base) else []) + list(_INTEGRATION))
    refs = [ref for item in names for ref in (f"refs/heads/{item}", f"refs/remotes/origin/{item}")]
    return [ref for ref in refs if _git(root, "for-each-ref", "--format=%(refname)", ref) == ref]


def _held_by_integration(root, work) -> bool:
    """Every staged and on-disk version must already exist, at its path, in the integration history."""
    # Work landed locally counts before it is published.
    refs = _integration_refs(root)
    if not refs:
        return False
    # Flags that hide edits from Git would hide them from this check too.
    if any(not row.startswith("H ") for row in _names(work, "ls-files", "-v")):
        return False
    staged = _raw(_git(work, "diff-index", "--cached", "--raw", "-z", "--no-abbrev", "--no-renames", "HEAD", "--"))
    paths = {path for path, _, _ in staged}
    paths.update(_names(work, "ls-files", "--modified"),
                 _names(work, "ls-files", "--others", "--exclude-standard"))
    if not paths:
        return False
    wanted = {row for row in staged if row[1] != "000000"}
    for path in paths:
        file = work / path
        if not os.path.lexists(file):
            continue
        info = file.lstat()
        if not stat.S_ISREG(info.st_mode):
            return False
        mode = "100755" if info.st_mode & stat.S_IXUSR else "100644"
        wanted.add((path, mode, _git(work, "hash-object", "--no-filters", "--", path)))
    if not wanted:
        return True
    history = _git(root, "--literal-pathspecs", "log", "--raw", "-z", "--no-abbrev", "--no-renames", "-m",
                   "--no-ext-diff", "--format=", *refs, "--", *sorted({row[0] for row in wanted}))
    return wanted <= set(_raw(history))


def _names(work, command, *options) -> list[str]:
    output = _git(work, "-c", "core.fsmonitor=false", command, "-z", *options)
    return [name for name in output.split("\0") if name]


def _raw(output) -> list[tuple[str, str, str]]:
    """(path, new mode, new object) for each `--raw -z` record."""
    fields = [field for field in output.split("\0") if field]
    if len(fields) % 2:
        raise ValueError("unreadable raw diff")
    rows = []
    for meta, path in zip(fields[::2], fields[1::2]):
        _, mode, _, oid, _ = meta.removeprefix(":").split(" ")
        rows.append((path, mode, oid))
    return rows
