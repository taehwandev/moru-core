"""Retire one verified task from the primary checkout after integration.

Owner: delivery cleanup; allowed imports: stdlib, checkout readers, native transport; forbidden imports:
shell execution, lifecycle writes; callers/tests: finish guidance, test_agent_retire_delivery;
verification: linked Git checkout and bare origin with a moved-ref negative control.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from urllib.parse import quote
from pathlib import Path

from agent_checkout_retirement import inspect_checkout
from agent_checkout_archive import archive_checkout_evidence, checkout_leftovers
from agent_checkout_judgment import default_integration_ref, integration_evidence, protected_branch
from agent_linked_checkout import registered_task, require_quiet
from agent_repository_checkouts import checkout_removal_hazard
from support.native_probe_transport import NativeProbe

# Remote deletion remains a separate, explicitly approved operation.
_REMOTE_UNITS = {"fix", "feat", "chore", "refactor", "test", "docs"}


def _run(root, *cmd):
    merging = cmd[:3] == ("git", "merge", "--ff-only")
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"}
    if merging:
        env["LC_ALL"] = "C"
    result = subprocess.run(cmd, cwd=root, capture_output=True, timeout=60,
                            env=env)
    if result.returncode:
        if merging:
            error = result.stderr.lower()
            if re.search(rb"unable to create '(?:[^\n]*/)?\.git/index\.lock'", error):
                raise ValueError("git merge could not acquire .git/index.lock. Check active Git operations "
                                 "and the integration branch tip before retrying. Leave the lock in place.")
            if b"not possible to fast-forward" in error:
                raise ValueError("git merge cannot fast-forward. Check for concurrent changes on the "
                                 "integration branch and review the task against the new base.")
        raise ValueError(f"{cmd[0]} {cmd[1]} failed, inspect current state before retry")
    return result.stdout


def _git(root, *args):
    return _run(root, "git", *args)


def _forge(root, url, branch, target, tip):
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)([\w.-]+/[\w.-]+?)(?:\.git)?", url)
    if not match:
        raise ValueError("cannot verify origin owner and pull requests")
    repo = match[1]
    branch_query = quote(branch, safe="/")
    owner = branch.split("/")[0]
    user = _run(root, "gh", "api", "--hostname", "github.com", "user", "--jq", ".login").decode().strip()
    if user != owner:
        raise ValueError("branch owner mismatch")
    rows = json.loads(_run(root, "gh", "api", "--hostname", "github.com",
                           f"repos/{repo}/pulls?state=all&head={repo.split('/')[0]}:{branch_query}&per_page=100"))
    if not isinstance(rows, list) or len(rows) >= 100 or any(
            not row["merged_at"] or row["base"]["ref"] != target or row["head"]["sha"] != tip
            for row in rows):
        raise ValueError("pull request does not prove integration")


def _remote(root, url, ref, base):
    lines = _git(root, "ls-remote", "--symref", url, "HEAD", ref, base).decode().splitlines()
    if f"ref: {base}\tHEAD" not in lines:
        raise ValueError("target is not the verified default branch")
    return {name: sha for sha, name in (line.split("\t") for line in lines)}


def _marker_offsets(entries, groups):
    try:
        payload = {"build_index": entries.decode(),
                   "markers": [[name.decode() for name in paths] for paths in groups]}
    except UnicodeDecodeError:
        return None
    result = NativeProbe.request("--completion-probe", "checkout-retirement", payload)
    if type(result) is dict and set(result) == {"offsets"}:
        return result["offsets"]
    return None


def _clean(root, work, branch, tip):
    from agent_approved_recovery import _idle_sibling
    if registered_task(root, work) != (branch, tip) or inspect_checkout(root, work, branch, _git) != "attached":
        raise ValueError("checkout locked or mismatched")
    if _git(work, "rev-parse", "HEAD").decode().strip() != tip:
        raise ValueError("checkout moved")
    if reason := checkout_removal_hazard(work):
        raise ValueError(reason)
    require_quiet(work)
    if not _idle_sibling(root, work):
        raise ValueError("checkout in use")
    if _git(work, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"):
        raise ValueError("dirty checkout")
    if checkout_leftovers(work, _git, marker_probe=_marker_offsets):
        raise ValueError("ignored files require inspection")


def _archive(root, work):
    if archive := archive_checkout_evidence(root, work, _git, keep_audit=True):
        print(f"archived checkout evidence\t{archive}", flush=True)


def _delete_remote(root, url, remote, ref, base, tip):
    tracking = ref.replace("refs/heads/", "refs/remotes/origin/", 1)
    if _git(root, "remote", "get-url", "--push", "--all", "origin").decode().strip() != url:
        raise ValueError("push destination differs")
    if ref in remote:
        _git(root, "push", "--no-follow-tags", f"--force-with-lease={ref}:{tip}", url, ":" + ref)
    if ref in _remote(root, url, ref, base):
        raise ValueError("remote branch still present")
    if tracking in _git(root, "for-each-ref", "--format=%(refname)", tracking).decode().splitlines():
        _git(root, "update-ref", "--no-deref", "-d", tracking, tip)
    if tracking in _git(root, "for-each-ref", "--format=%(refname)", tracking).decode().splitlines():
        raise ValueError("tracking branch remains")


def _check_local_base(root, work, base, tip, expected):
    """A dirty primary is a read-only anchor, never a source of discard authority."""
    if (_git(root, "symbolic-ref", "HEAD").decode().strip() != base
            or _git(root, "rev-parse", "--verify", base).decode().strip() != expected):
        raise ValueError("integration branch moved during local retirement")
    if _git(root, "merge-base", tip, expected).decode().strip() != tip:
        raise ValueError("dirty integration checkout requires exact local ancestry")
    if _git(root, "ls-files", "--unmerged", "-z"):
        raise ValueError("unresolved integration checkout")
    if work.is_relative_to(root) and _git(
            root, "--literal-pathspecs", "ls-files", "-z", "--", str(work.relative_to(root))):
        raise ValueError("primary checkout tracks files inside task checkout")


def retire(root, work, branch, tip, delete_remote=False, local_only=False, integrate=False):
    if branch.startswith("release/") or (delete_remote and (local_only or integrate)):
        raise ValueError("protected branch or conflicting mode")
    match = re.fullmatch(r"[A-Za-z0-9-]+/([a-z]+)/[\w./-]+", branch)
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[^/].*", branch)
            or (delete_remote and (not match or match[1] not in _REMOTE_UNITS))):
        raise ValueError("expected owner/type/task branch")
    if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", tip):
        raise ValueError("full reviewed tip required")
    ref = "refs/heads/" + branch
    _git(root, "check-ref-format", ref)
    base = _git(root, "symbolic-ref", "HEAD").decode().strip()
    default = default_integration_ref(root)
    expected = default.replace("refs/remotes/origin/", "refs/heads/", 1) if default else None
    if (protected_branch(root, branch, default)
            or (base != expected if expected else base not in {"refs/heads/main", "refs/heads/master", "refs/heads/trunk", "refs/heads/develop"})):
        raise ValueError("expected integration checkout")
    if (not (root / ".git").is_dir() or root == work or work in root.parents
            or not work.is_absolute() or work.resolve() != work or (root / ".git").is_symlink()):
        raise ValueError("expected primary checkout and distinct task path")
    if Path.cwd().resolve().is_relative_to(work):
        raise ValueError("run outside the task checkout")
    anchor = None
    if _git(root, "status", "--porcelain"):
        if not local_only or integrate or delete_remote:
            raise ValueError("dirty integration checkout")
        anchor = _git(root, "rev-parse", "--verify", base).decode().strip()
        _check_local_base(root, work, base, tip, anchor)
    url = _git(root, "remote", "get-url", "--all", "origin").decode().strip()
    if not url or "\n" in url or url.startswith("-"):
        raise ValueError("ambiguous origin")
    state = inspect_checkout(root, work, branch, _git)
    if state == "attached":
        _clean(root, work, branch, tip)
    elif state != "absent" or not delete_remote:
        raise ValueError("checkout locked, mismatched or partially removed")
    _forge(root, url, branch, base.removeprefix("refs/heads/"), tip)
    if integrate:
        _git(root, "merge", "--ff-only", tip)
        if _git(root, "rev-parse", "HEAD").decode().strip() != tip or _git(root, "status", "--porcelain"):
            raise ValueError("integration did not finish cleanly at the reviewed tip")
    explicit_local = local_only or integrate
    if explicit_local and not integration_evidence(root, tip, base):
        raise ValueError("branch is not integrated")
    if not explicit_local:
        remote = _remote(root, url, ref, base)
        if not integration_evidence(root, tip, remote[base]):
            raise ValueError("branch is not integrated into the published base")
        if ref in remote and remote[ref] != tip:
            raise ValueError("remote branch moved")
    print(f"integrated\t{branch}\t{tip}\t{base}", flush=True)
    if state == "attached":
        if anchor:
            _check_local_base(root, work, base, tip, anchor)
        _archive(root, work)
        _clean(root, work, branch, tip)
    if delete_remote:
        _delete_remote(root, url, remote, ref, base, tip)
    if state == "attached":
        _clean(root, work, branch, tip)
        if anchor:
            _check_local_base(root, work, base, tip, anchor)
        if explicit_local and not integration_evidence(root, tip, base):
            raise ValueError("integration changed before removal")
        from agent_checkout_retirement import record_removal_attempt
        record_removal_attempt(root, work, "verified delivery retirement", _git)
        _git(root, "worktree", "remove", str(work))
        if _git(root, "rev-parse", "--verify", ref).decode().strip() != tip:
            raise ValueError("branch moved")
        if explicit_local:
            merged = integration_evidence(root, tip, base)
        else:
            merged = integration_evidence(root, tip, _remote(root, url, ref, base)[base])
        if not merged:
            raise ValueError("retirement judgment changed")
        if anchor:
            _check_local_base(root, work, base, tip, anchor)
        _git(root, "update-ref", "--no-deref", "-d", ref, tip)
    if inspect_checkout(root, work, branch, _git) != "absent":
        raise ValueError("local checkout or reference remains")
    print("verified local removal" + (" and remote removal" if delete_remote else ""))


def registered_checkout(root, branch, tip):
    """Resolve the unique linked checkout from Git, never a guessed directory."""
    blocks = _git(root, "worktree", "list", "--porcelain", "-z").split(b"\0\0")
    matches = [block.split(b"\0") for block in blocks
               if os.fsencode("branch refs/heads/" + branch) in block.split(b"\0")]
    if len(matches) != 1 or os.fsencode("HEAD " + tip) not in matches[0]:
        raise ValueError("expected one registered checkout at the reviewed branch tip")
    path = Path(os.fsdecode(matches[0][0].removeprefix(b"worktree ")))
    if not path.is_absolute() or path.resolve() != path or path == root:
        raise ValueError("unsafe checkout registration")
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    parser.add_argument("worktree", type=Path, nargs="?", help="former path for remote-only follow-up")
    parser.add_argument("branch")
    parser.add_argument("tip")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--delete-remote", action="store_true", help="requires explicit remote deletion approval")
    mode.add_argument("--local-only", action="store_true", help="explicit immediate cleanup after local integration")
    mode.add_argument("--integrate-local", action="store_true",
                      help="authorized fast-forward and immediate local cleanup of this finished task")
    args = parser.parse_args()
    try:
        root = Path.cwd().resolve()
        work = args.worktree if args.worktree else registered_checkout(root, args.branch, args.tip)
        retire(root, work, args.branch, args.tip,
               args.delete_remote, args.local_only, args.integrate_local)
    except (ValueError, OSError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f"cleanup incomplete: {error}")
