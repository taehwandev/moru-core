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
from pathlib import Path

from agent_checkout_retirement import inspect_checkout
from agent_checkout_archive import archive_checkout_evidence, checkout_leftovers
from agent_checkout_judgment import integration_evidence, retirement_allowed
from agent_repository_checkouts import checkout_removal_hazard
from support.native_probe_transport import NativeProbe

# Local delivery follows the branch-strategy work units. Keep the narrower
# remote deletion policy independent of additions to the local vocabulary.
_REMOTE_UNITS = {"fix", "feat", "chore", "refactor", "test", "docs"}
_LOCAL_UNITS = _REMOTE_UNITS | {"build", "ci", "perf", "security", "release", "spike"}
_INTEGRATION_BASES = ("refs/heads/main", "refs/heads/master", "refs/heads/trunk")
_GITHUB_URL_RE = re.compile(r"(?:https://github\.com/|git@github\.com:)([\w.-]+/[\w.-]+?)(?:\.git)?")


def _same_json(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_delivery_policy(operation, payload, fallback):
    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def validate_delivery_cli_args(argv):
    """Fail-closed CLI argument classification mirroring argparse(allow_abbrev=False)."""
    def _res(status, *, worktree=None, branch=None, tip=None, delete_remote=False,
             local_only=False, integrate_local=False, exit_code=0, error_kind=None, error_detail=None):
        return {
            "status": status, "worktree": worktree, "branch": branch, "tip": tip,
            "delete_remote": delete_remote, "local_only": local_only, "integrate_local": integrate_local,
            "exit_code": exit_code, "error_kind": error_kind, "error_detail": error_detail,
        }

    def _ref():
        delete_remote = local_only = integrate_local = False
        positionals, extras, after_dd = [], [], False
        for tok in argv:
            if not after_dd and tok == "--":
                after_dd = True
                continue
            if not after_dd:
                if tok == "-h":
                    return _res("help")
                if tok.startswith("-h"):
                    return _res("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
                name, sep, _ = tok.partition("=")
                if name == "--help":
                    return (_res("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
                            if sep else _res("help"))
                if name in ("--delete-remote", "--local-only", "--integrate-local"):
                    if sep:
                        return _res("error", exit_code=2, error_kind="ignored_argument", error_detail=name)
                    already = delete_remote or local_only or integrate_local
                    if name == "--delete-remote":
                        if already and not delete_remote:
                            return _res("error", exit_code=2, error_kind="mutually_exclusive_modes", error_detail=name)
                        delete_remote = True
                    elif name == "--local-only":
                        if already and not local_only:
                            return _res("error", exit_code=2, error_kind="mutually_exclusive_modes", error_detail=name)
                        local_only = True
                    else:
                        if already and not integrate_local:
                            return _res("error", exit_code=2, error_kind="mutually_exclusive_modes", error_detail=name)
                        integrate_local = True
                    continue
                if tok.startswith("-") and tok != "-":
                    extras.append(tok)
                    continue
            positionals.append(tok)
        if extras:
            return _res("error", exit_code=2, error_kind="unrecognized_arguments", error_detail=" ".join(extras))
        if len(positionals) == 0:
            return _res("error", exit_code=2, error_kind="missing_required", error_detail="branch, tip")
        if len(positionals) == 1:
            return _res("error", exit_code=2, error_kind="missing_required", error_detail="tip")
        if len(positionals) > 3:
            return _res("error", exit_code=2, error_kind="unrecognized_arguments", error_detail=" ".join(positionals[3:]))
        worktree, branch, tip = (None, positionals[0], positionals[1]) if len(positionals) == 2 else tuple(positionals)
        return _res("ok", worktree=worktree, branch=branch, tip=tip, delete_remote=delete_remote,
                    local_only=local_only, integrate_local=integrate_local)

    fallback = _ref()
    if not isinstance(argv, list) or not all(type(item) is str for item in argv):
        return fallback
    return _exact_delivery_policy("retire-delivery-cli-validate", {"argv": list(argv)}, fallback)


def validate_delivery_target(
    branch, tip, *, delete_remote=False, local_only=False, integrate=False,
    base=None, primary_and_distinct_ok=None, cwd_inside_work=None,
    primary_dirty=None, origin_url=None,
):
    """Fail-closed branch, tip, mode, base, dirty-checkout, and origin URL validation."""
    error = None
    match = re.fullmatch(r"[A-Za-z0-9-]+/([a-z]+)/[\w./-]+", branch) if type(branch) is str else None
    if type(branch) is not str or branch.startswith("release/") or (delete_remote and (local_only or integrate)):
        error = "protected branch or conflicting mode"
    elif not match or match[1] not in (_REMOTE_UNITS if delete_remote else _LOCAL_UNITS):
        error = "expected owner/type/task branch"
    elif type(tip) is not str or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", tip):
        error = "full reviewed tip required"
    elif base is not None and base not in _INTEGRATION_BASES:
        error = "expected integration checkout"
    elif primary_and_distinct_ok is False:
        error = "expected primary checkout and distinct task path"
    elif cwd_inside_work is True:
        error = "run outside the task checkout"
    elif primary_dirty is True and (not local_only or integrate or delete_remote):
        error = "dirty integration checkout"
    elif origin_url is not None and (not origin_url or "\n" in origin_url or origin_url.startswith("-")):
        error = "ambiguous origin"
    return _exact_delivery_policy("retire-delivery-validate-target", {
        "branch": branch, "tip": tip, "delete_remote": bool(delete_remote),
        "local_only": bool(local_only), "integrate": bool(integrate), "base": base,
        "primary_and_distinct_ok": primary_and_distinct_ok, "cwd_inside_work": cwd_inside_work,
        "primary_dirty": primary_dirty, "origin_url": origin_url,
    }, {"allowed": error is None, "error": error})


def classify_merge_failure(cmd0, cmd1, stderr_text, *, merging=False):
    """Fail-closed diagnostic classification without leaking raw stderr."""
    if merging:
        lower = stderr_text.lower()
        if re.search(r"unable to create '(?:[^\n]*/)?\.git/index\.lock'", lower):
            msg = ("git merge could not acquire .git/index.lock. Check active Git operations "
                   "and the integration branch tip before retrying. Leave the lock in place.")
        elif "not possible to fast-forward" in lower:
            msg = ("git merge cannot fast-forward. Check for concurrent changes on the "
                   "integration branch and review the task against the new base.")
        else:
            msg = f"{cmd0} {cmd1} failed, inspect current state before retry"
    else:
        msg = f"{cmd0} {cmd1} failed, inspect current state before retry"
    return _exact_delivery_policy("retire-delivery-forge-remote-policy", {
        "mode": "merge_error", "cmd0": cmd0, "cmd1": cmd1, "merging": bool(merging), "stderr": stderr_text,
    }, {"message": msg})["message"]


def verify_forge_policy(url, branch, target, tip, *, gh_user=None, pulls=None):
    """Fail-closed GitHub origin URL, owner login, and merged PR verification."""
    match = _GITHUB_URL_RE.fullmatch(url) if type(url) is str else None
    repo = match[1] if match else None
    error = None
    if not repo:
        error = "cannot verify origin owner and pull requests"
    elif gh_user is not None and gh_user != branch.split("/")[0]:
        error = "branch owner mismatch"
    elif pulls is not None:
        if (type(pulls) is not list or len(pulls) >= 100 or any(
                type(row) is not dict or type(row.get("merged_at")) is not str or not row["merged_at"]
                or type(row.get("base")) is not dict or row["base"].get("ref") != target
                or type(row.get("head")) is not dict or row["head"].get("sha") != tip
                for row in pulls)):
            error = "pull request does not prove integration"
    return _exact_delivery_policy("retire-delivery-forge-remote-policy", {
        "mode": "forge_verify", "url": url, "branch": branch, "target": target,
        "tip": tip, "gh_user": gh_user, "pulls": pulls,
    }, {"valid": error is None, "repo": repo, "error": error})


def verify_remote_symref(lines, ref_name, base, *, tip=None):
    """Fail-closed ls-remote --symref default-branch and moved-ref verification."""
    if f"ref: {base}\tHEAD" not in lines:
        fb = {"valid": False, "base_sha": None, "remote_ref_sha": None,
              "error": "target is not the verified default branch"}
    else:
        parsed = {name: sha for sha, name in (line.split("\t") for line in lines)}
        base_sha, remote_ref_sha = parsed.get(base), parsed.get(ref_name)
        if tip is not None and remote_ref_sha is not None and remote_ref_sha != tip:
            fb = {"valid": False, "base_sha": base_sha, "remote_ref_sha": remote_ref_sha,
                  "error": "remote branch moved"}
        else:
            fb = {"valid": True, "base_sha": base_sha, "remote_ref_sha": remote_ref_sha, "error": None}
    return _exact_delivery_policy("retire-delivery-forge-remote-policy", {
        "mode": "remote_verify", "lines": list(lines), "ref_name": ref_name, "base": base, "tip": tip,
    }, fb)


def select_registered_checkout(blocks, root_str, branch, tip):
    """Fail-closed unique registered linked-checkout selection from porcelain blocks."""
    branch_entry, head_entry = f"branch refs/heads/{branch}", f"HEAD {tip}"
    matches = [block for block in blocks if branch_entry in block]
    if len(matches) != 1 or head_entry not in matches[0]:
        fb = {"valid": False, "worktree": None,
              "error": "expected one registered checkout at the reviewed branch tip"}
    else:
        first = matches[0][0] if matches[0] else ""
        path = first.removeprefix("worktree ") if first.startswith("worktree ") else ""
        if (not path.startswith("/") or "\0" in path or path == root_str
                or ".." in path.split("/")):
            fb = {"valid": False, "worktree": None, "error": "unsafe checkout registration"}
        else:
            fb = {"valid": True, "worktree": path, "error": None}
    return _exact_delivery_policy("retire-delivery-registered-checkout", {
        "blocks": blocks, "root": root_str, "branch": branch, "tip": tip,
    }, fb)


def _run(root, *cmd):
    merging = cmd[:3] == ("git", "merge", "--ff-only")
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"}
    if merging:
        env["LC_ALL"] = "C"
    result = subprocess.run(cmd, cwd=root, capture_output=True, timeout=60,
                            env=env)
    if result.returncode:
        stderr_text = result.stderr.decode("utf-8", errors="replace")
        raise ValueError(classify_merge_failure(cmd[0], cmd[1], stderr_text, merging=merging))
    return result.stdout


def _git(root, *args):
    return _run(root, "git", *args)


def _forge(root, url, branch, target, tip):
    pre = verify_forge_policy(url, branch, target, tip)
    if not pre["valid"]:
        raise ValueError(pre["error"])
    repo = pre["repo"]
    user = _run(root, "gh", "api", "--hostname", "github.com", "user", "--jq", ".login").decode().strip()
    user_check = verify_forge_policy(url, branch, target, tip, gh_user=user)
    if not user_check["valid"]:
        raise ValueError(user_check["error"])
    rows = json.loads(_run(root, "gh", "api", "--hostname", "github.com",
                           f"repos/{repo}/pulls?state=all&head={repo.split('/')[0]}:{branch}&per_page=100"))
    pr_check = verify_forge_policy(url, branch, target, tip, gh_user=user, pulls=rows)
    if not pr_check["valid"]:
        raise ValueError(pr_check["error"])


def _remote(root, url, ref, base):
    lines = _git(root, "ls-remote", "--symref", url, "HEAD", ref, base).decode().splitlines()
    verdict = verify_remote_symref(lines, ref, base)
    if not verdict["valid"]:
        raise ValueError(verdict["error"])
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
    if inspect_checkout(root, work, branch, _git) != "attached":
        raise ValueError("checkout locked or mismatched")
    if _git(work, "rev-parse", "HEAD").decode().strip() != tip:
        raise ValueError("checkout moved")
    if reason := checkout_removal_hazard(work):
        raise ValueError(reason)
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


def _retirement_plan(state, delete_remote, local_only, integrate):
    """Project validated modes and checkout state without granting mutation authority."""
    attached = state == "attached"
    fallback = {
        "allowed": attached or (state == "absent" and bool(delete_remote)),
        "attached": attached,
        "explicit_local": bool(local_only or integrate),
        "summary": "verified local removal" + (" and remote removal" if delete_remote else ""),
    }
    try:
        return _exact_delivery_policy("retire-delivery-plan", {
            "state": state, "delete_remote": delete_remote, "local_only": local_only, "integrate": integrate,
        }, fallback)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return fallback


def retire(root, work, branch, tip, delete_remote=False, local_only=False, integrate=False):
    pre = validate_delivery_target(branch, tip, delete_remote=delete_remote,
                                   local_only=local_only, integrate=integrate)
    if not pre["allowed"]:
        raise ValueError(pre["error"])
    ref = "refs/heads/" + branch
    _git(root, "check-ref-format", ref)
    base = _git(root, "symbolic-ref", "HEAD").decode().strip()
    primary_ok = (root / ".git").is_dir() and root != work and work not in root.parents
    cwd_inside = Path.cwd().resolve().is_relative_to(work)
    dirty = bool(_git(root, "status", "--porcelain"))
    check = validate_delivery_target(
        branch, tip, delete_remote=delete_remote, local_only=local_only, integrate=integrate,
        base=base, primary_and_distinct_ok=primary_ok, cwd_inside_work=cwd_inside, primary_dirty=dirty,
    )
    if not check["allowed"]:
        raise ValueError(check["error"])
    anchor = None
    if dirty:
        anchor = _git(root, "rev-parse", "--verify", base).decode().strip()
        _check_local_base(root, work, base, tip, anchor)
    url = _git(root, "remote", "get-url", "--all", "origin").decode().strip()
    url_check = validate_delivery_target(
        branch, tip, delete_remote=delete_remote, local_only=local_only, integrate=integrate,
        base=base, origin_url=url,
    )
    if not url_check["allowed"]:
        raise ValueError(url_check["error"])
    _forge(root, url, branch, base.split("/")[-1], tip)
    state = inspect_checkout(root, work, branch, _git)
    plan = _retirement_plan(state, delete_remote, local_only, integrate)
    if not plan["allowed"]:
        raise ValueError("checkout locked, mismatched or partially removed")
    if plan["attached"]:
        _clean(root, work, branch, tip)
    if integrate:
        _git(root, "merge", "--ff-only", tip)
        if _git(root, "rev-parse", "HEAD").decode().strip() != tip or _git(root, "status", "--porcelain"):
            raise ValueError("integration did not finish cleanly at the reviewed tip")
    explicit_local = plan["explicit_local"]
    if explicit_local and not retirement_allowed(root, tip, base, branch=branch):
        raise ValueError("branch is not integrated or explicitly approved for discard")
    if not explicit_local:
        remote = _remote(root, url, ref, base)
        if not integration_evidence(root, tip, remote[base]):
            raise ValueError("branch is not integrated into the published base")
        if ref in remote and remote[ref] != tip:
            raise ValueError("remote branch moved")
    print(f"integrated\t{branch}\t{tip}\t{base}", flush=True)
    if plan["attached"]:
        if anchor:
            _check_local_base(root, work, base, tip, anchor)
        _archive(root, work)
        _clean(root, work, branch, tip)
    if delete_remote:
        _delete_remote(root, url, remote, ref, base, tip)
    if plan["attached"]:
        _clean(root, work, branch, tip)
        if anchor:
            _check_local_base(root, work, base, tip, anchor)
        from agent_checkout_retirement import record_removal_attempt
        record_removal_attempt(root, work, "verified delivery retirement", _git)
        _git(root, "worktree", "remove", str(work))
        if _git(root, "rev-parse", "--verify", ref).decode().strip() != tip:
            raise ValueError("branch moved")
        if explicit_local:
            merged = retirement_allowed(root, tip, base, branch=branch)
        else:
            merged = integration_evidence(root, tip, _remote(root, url, ref, base)[base])
        if not merged:
            raise ValueError("retirement judgment changed")
        if anchor:
            _check_local_base(root, work, base, tip, anchor)
        _git(root, "update-ref", "-d", ref, tip)
    if inspect_checkout(root, work, branch, _git) != "absent":
        raise ValueError("local checkout or reference remains")
    print(plan["summary"])


def _byte_registration(raw_blocks, branch, tip):
    branch_field = os.fsencode("branch refs/heads/" + branch)
    tip_field = os.fsencode("HEAD " + tip)
    flags = []
    matches = []
    for index, block in enumerate(raw_blocks):
        fields = block.split(b"\0")
        on_branch = branch_field in fields
        if on_branch:
            matches.append(index)
        flags.append([on_branch, tip_field in fields])
    selected = matches[0] if len(matches) == 1 and flags[matches[0]][1] else None
    if 1 <= len(flags) <= 4096:
        try:
            selected = _exact_delivery_policy(
                "retire-delivery-byte-registration", {"matches": flags}, {"index": selected},
            )["index"]
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            pass
    if selected is None:
        raise ValueError("expected one registered checkout at the reviewed branch tip")
    return raw_blocks[selected].partition(b"\0")[0].removeprefix(b"worktree ")


def registered_checkout(root, branch, tip):
    """Resolve the unique linked checkout from Git, never a guessed directory."""
    raw_blocks = _git(root, "worktree", "list", "--porcelain", "-z").split(b"\0\0")
    try:
        text_blocks = [[field.decode() for field in block.split(b"\0")] for block in raw_blocks if block]
    except UnicodeDecodeError:
        text_blocks = None
    if text_blocks is not None:
        selected = select_registered_checkout(text_blocks, str(root), branch, tip)
        if not selected["valid"]:
            raise ValueError(selected["error"])
        path = Path(selected["worktree"])
    else:
        path = Path(os.fsdecode(_byte_registration(raw_blocks, branch, tip)))
    if not path.is_absolute() or path.resolve() != path or path == root:
        raise ValueError("unsafe checkout registration")
    return path


def main(argv=None):
    raw = sys.argv[1:] if argv is None else argv
    if isinstance(raw, list) and all(type(arg) is str for arg in raw):
        validate_delivery_cli_args(raw)
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    parser.add_argument("worktree", type=Path, nargs="?", help="former path for remote-only follow-up")
    parser.add_argument("branch")
    parser.add_argument("tip")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--delete-remote", action="store_true", help="requires explicit remote deletion approval")
    mode.add_argument("--local-only", action="store_true", help="explicit immediate cleanup after local integration")
    mode.add_argument("--integrate-local", action="store_true",
                      help="authorized fast-forward and immediate local cleanup of this finished task")
    args = parser.parse_args(argv)
    try:
        root = Path.cwd().resolve()
        work = args.worktree.resolve() if args.worktree else registered_checkout(root, args.branch, args.tip)
        retire(root, work, args.branch, args.tip,
               args.delete_remote, args.local_only, args.integrate_local)
    except (ValueError, OSError, KeyError, subprocess.TimeoutExpired) as error:
        sys.exit(f"cleanup incomplete: {error}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
