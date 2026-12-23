"""Owner: explicit linked checkout discard. Allowed imports: Git readers, archive,
binding and manifest helpers. Forbidden imports: Git mutations and prompt inference.
Callers/tests: sub-run preflight, pretool, finish. Verification: test_checkout_discard.
"""
import json
import os
import re
import shlex
import subprocess
from pathlib import Path

from agent_checkout_archive import archive_discard, discard_snapshot, verify_discard
from agent_checkout_judgment import default_integration_ref, protected_branch
from agent_cleanup_path import _git, _idle, validate_path
from agent_repository_checkouts import hq_checkout_removal_hazard
from agent_worktree_fingerprint import worktree_fingerprint

ERRORS = (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError, subprocess.SubprocessError)


def require(ok):
    if not ok:
        raise ValueError("discard evidence missing or inconsistent")


def read(path):
    require(path.resolve(strict=True) == path and path.is_file())
    return json.loads(path.read_text())


def targets(pairs, effect, command, isolation):
    result = {}
    for path, owner in pairs:
        validate_path(path, effect, command, isolation)
        require(path == str(Path(path)) and path not in result and owner not in result.values()
                and re.fullmatch(r"[\w-]+", owner))
        result[path] = owner
    return result


def repository(actor):
    root = Path(_git(actor, "rev-parse", "--path-format=absolute", "--git-common-dir")).parent
    require(actor.parent == root / ".moru/worktrees" and root.resolve() == root)
    return root


def bind(info, paths):
    from agent_exhaustive_scope import create_manifest, enumerate_worktrees
    evidence = Path(info["evidencePath"])
    actor = Path(info["workDir"])
    listing = enumerate_worktrees(actor)
    require(paths.keys() <= set(listing) - {str(actor)})
    marker = evidence.with_name("sub-run-binding.json")
    grant = read(marker)
    grant.update(coreRunId=info["coreRunId"], approvedDiscard=paths)
    create_manifest(evidence, kind="worktrees", items=listing)
    marker.write_text(json.dumps(grant))
    info["approvedDiscard"] = paths


def git_bytes(work, *args):
    return subprocess.run(["git", "--no-replace-objects", "-C", str(work), *args],
                          capture_output=True, timeout=30, check=True).stdout


def ownership(work, owner, head):
    runs = read(work / ".moru/run-registry.json")["runs"]
    require(isinstance(runs, list) and runs)
    sessions = set()
    for row in runs:
        rid = row["run_id"]
        require(re.fullmatch(r"[\w-]+", rid) and (row["state"] in {"completed", "cancelled"}
                or (rid == owner and row["state"] == "failed")))
        start = read(work / ".moru/runs" / rid / "preflight.json")
        require(start["agent_run_id"] == rid and start["project"] == str(work))
        sessions.add(start["runtime_session"]["session_id"])
        if row is runs[0]:
            require(start["git_status"]["returncode"] == 0 and start["git_status"]["stdout"] == "")
    require(len(sessions) == 1 and all(sessions) and runs[-1]["run_id"] == owner)
    require(runs[-1]["state"] in {"cancelled", "failed"})
    att = read(work / ".moru/runs" / owner / "review-attestation.json")
    require(att["agent_run_id"] == owner and att["project_git"]["head"] == head)
    paths = att["review_paths"]
    changed = set(_git(work, "ls-files", "--others", "--exclude-standard", "-z").split("\0"))
    for flags in (("--cached", "HEAD"), ()):
        changed.update(_git(work, "diff", "--name-only", "--no-renames", "-z", *flags).split("\0"))
    changed.discard("")
    require(changed and changed <= set(paths))
    require(worktree_fingerprint(work, paths=paths) == att["project_git"]["worktree_fingerprint"])


def inspect_target(actor, work, owner):
    root = repository(actor)
    require(work != actor and work.parent == actor.parent and work.resolve(strict=True) == work)
    require((work / ".git").is_file() and not (work / ".git").is_symlink() and repository(work) == root)
    branch = _git(work, "symbolic-ref", "HEAD")
    head = _git(work, "rev-parse", "HEAD")
    base = default_integration_ref(root)
    require(base and branch.startswith("refs/heads/") and not branch.startswith("refs/heads/release/")
            and not protected_branch(root, branch[11:], base))
    require(_git(root, "show-ref", "--verify", "--hash", branch) == head)
    block = f"worktree {work}\0HEAD {head}\0branch {branch}"
    require(block in _git(root, "worktree", "list", "--porcelain", "-z").split("\0\0"))
    require(not hq_checkout_removal_hazard(work) and _idle(work))
    gitdir = Path(_git(work, "rev-parse", "--absolute-git-dir"))
    require(not any((gitdir / name).exists() for name in (
        "index.lock", "MERGE_HEAD", "REBASE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD", "sequencer")))
    require(not _git(work, "ls-files", "-u") and not (work / ".gitmodules").exists())
    require(all(line.startswith("H ") for line in _git(work, "ls-files", "-v", "-z").split("\0") if line))
    ownership(work, owner, head)
    return root, branch, head


def discard_denial(original, cwd, session, command, tokens, simple, lookup, fresh):
    try:
        evidence = lookup(cwd, session)
        if not evidence:
            return original
        marker = evidence.with_name("sub-run-binding.json")
        if not marker.exists():
            return original
        grant = read(marker)
        if "approvedDiscard" not in grant:
            return original
        record = read(evidence)
        route = record["route"]
        env = route["request_classification"]["intent_envelope"]
        require(session and fresh(evidence) and record["runtime_session"]["session_id"] == session
                and grant["workDir"] == record["project"] == str(cwd)
                and grant["coreRunId"] == record["agent_run_id"] == evidence.parent.name
                and not record.get("execution_mode", {}).get("read_only")
                and env["authority"] == "envelope" and env["schema_valid"] is True and env["failures"] == [])
        paths = targets(grant["approvedDiscard"].items(), env["effective_effect"], route["command"], "worktree")
        require(simple and len(tokens) == 5 and tokens[:4] == ["git", "worktree", "remove", "--force"]
                and re.fullmatch(r"""[\w./@+ '"-]+""", command) and shlex.split(command) == tokens
                and not {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"}.intersection(os.environ))
        path = tokens[-1]
        work = Path(path)
        root, branch, head = inspect_target(cwd, work, paths[path])
        files = discard_snapshot(work, git_bytes)
        receipt = archive_discard(root, work, files)
        require(files == discard_snapshot(work, git_bytes) and read(marker) == grant)
        require(inspect_target(cwd, work, paths[path]) == (root, branch, head))
        receipt.update(path=path, run=evidence.parent.name, branch=branch, head=head)
        destination = evidence.with_name("discard-" + paths[path] + ".json")
        require(not destination.is_symlink() and (not destination.exists() or destination.stat().st_nlink == 1))
        destination.write_text(json.dumps(receipt))
        return ""
    except ERRORS:
        return "Discard requires exact approval, idle owned work and verified recovery."


def reconcile(project, evidence, items):
    from agent_exhaustive_scope import record_item_status
    marker = evidence.with_name("sub-run-binding.json")
    try:
        if not marker.exists() or "approvedDiscard" not in (grant := read(marker)):
            return []
        require(grant["coreRunId"] == evidence.parent.name and grant["workDir"] == str(project))
        root = repository(project)
        paths = targets(grant["approvedDiscard"].items(), "destructive", "cleanup", "worktree")
        require(paths and paths.keys() <= items.keys())
        listing = _git(root, "worktree", "list", "--porcelain", "-z").split("\0")
        failures = []
        for path, entry in items.items():
            registered = "worktree " + path in listing
            if path not in paths:
                if registered and entry["status"] == "unexamined":
                    record_item_status(evidence, path, "preserved", "outside approved discard paths")
                continue
            receipt = evidence.with_name("discard-" + paths[path] + ".json")
            if registered or os.path.lexists(path) or not receipt.exists():
                record_item_status(evidence, path, "blocked", "removal not confirmed")
                failures.append("discard not verified: " + path)
                continue
            proof = read(receipt)
            require(proof["path"] == path and proof["run"] == evidence.parent.name)
            require(_git(root, "show-ref", "--verify", "--hash", proof["branch"]) == proof["head"])
            archive = root / ".moru/cleanup-archives" / proof["directory"]
            require(archive.parent == root / ".moru/cleanup-archives")
            verify_discard(archive, proof["hashes"])
            record_item_status(evidence, path, "verified_done", str(archive))
        return failures
    except ERRORS:
        return ["discard receipt or archive verification failed"]
