"""Owner: same-run local and default push retirement. Allowed imports: checkout safety,
archive and read-only Git helpers. Forbidden: remote writes and named discard.
Callers/tests: agent_pending_publication, test_agent_pending_publication.
Verification: linked checkout and bare remote, including foreign target refusals.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from agent_checkout_judgment import _read_git, default_integration_ref, is_ancestor, local_release_is_integrated, protected_branch
from agent_checkout_retirement import inspect_checkout
from claude_worktree_gate import worktree_policy

_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_COMMON = ("rev-parse", "--path-format=absolute", "--git-common-dir")


def destination(project, url, ref):
    """Read the server's default and destination tip in one observation."""
    output = _read_git(project, "ls-remote", "--symref", "--", url, "HEAD", ref)
    if output is None:
        raise ValueError("cannot verify the remote default and destination")
    lines = output.splitlines()
    for line in lines:
        sha, _, name = line.partition("\t")
        if name == ref and _OID.fullmatch(sha):
            return f"ref: {ref}\tHEAD" in lines, sha
    if f"ref: {ref}\tHEAD" in lines:
        raise ValueError("remote default has no readable commit")
    return False, ""


def publication_proof(project, source, published, previous):
    if not all(isinstance(sha, str) and _OID.fullmatch(sha) for sha in (source, published, previous)):
        return ""
    if not is_ancestor(project, previous, published):
        return ""
    if is_ancestor(project, source, published):
        return "ancestry"
    source_tree = _read_git(project, "rev-parse", f"{source}^{{tree}}")
    if source_tree and source_tree == _read_git(project, "rev-parse", f"{published}^{{tree}}"):
        return "identical trees"
    fork = _read_git(project, "merge-base", "--all", source, previous)
    if not fork or not _OID.fullmatch(fork):
        return ""
    # Compare exact changed paths, modes and blob IDs, including binary files.
    # No whitespace normalization, custom driver, or diff heuristic is needed.
    args = ("diff-tree", "-r", "--no-renames", "--no-abbrev", "--raw")
    original = _read_git(project, *args, fork, source)
    landed = _read_git(project, *args, previous, published)
    if original and original == landed:
        return "identical tree delta"
    return ""


def primary_checkout(project):
    common = _read_git(project, *_COMMON)
    if common and (project / ".git").is_file() and not (project / ".git").is_symlink():
        path = Path(common)
        if path.name == ".git" and path.is_dir() and not path.is_symlink():
            return path.parent
    return None


def local_checkout_notice(project, evidence):
    """Notice a normal finish → commit → integration without creating delivery debt."""
    marker = evidence.with_name("retirement-notified.json")
    if marker.exists():
        return ""
    try:
        receipt = json.loads(evidence.with_name("publication.json").read_text(encoding="utf-8"))
        source = receipt["local_checkout"]
        branch, base = source["branch"], source["base"]
        if (receipt["effect"] != "git_write" or not isinstance(branch, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[^/].*", branch)
                or not isinstance(base, str) or not _OID.fullmatch(base)):
            return ""
        root = primary_checkout(project)
        if not root:
            return ""
        tip = _read_git(project, "rev-parse", "--verify", "HEAD")
        # No new commit can be integrated. Avoid probing every default ref
        # for every matching receipt on an unchanged or unborn checkout.
        if not tip or tip == base:
            return ""
        from agent_repository_checkouts import checkout_removal_hazard

        default = default_integration_ref(root)
        if (not default or protected_branch(root, branch, default)
                or _read_git(project, "rev-list", "--parents", "-1", "HEAD") != f"{tip} {base}"
                or _read_git(root, "symbolic-ref", "--quiet", "HEAD") != default.replace(
                    "refs/remotes/origin/", "refs/heads/", 1)
                or not is_ancestor(root, tip, "HEAD")
                or inspect_checkout(root, project, branch, _read_git) != "attached"
                or checkout_removal_hazard(project)):
            return ""
        from agent_execution_capsule_state import atomic_write_json
        from agent_publication_admission import PublicationAdmission

        refusal = PublicationAdmission.refusal(project, evidence, "git_write")
        # When Core is its own rules checkout, the fast-forward itself changes
        # the rules digest. Only notify for the exact verified tree at this tip.
        # This does not authorize publication or remove a checkout.
        if refusal and not (
            refusal == "rules_changed" and receipt.get("rules") == str(root)
            and _read_git(root, "rev-parse", "--verify", "HEAD") == tip
            and receipt["project_content"] == PublicationAdmission._capture(root)
        ):
            return ""
        if evidence.with_name("checkout-closeout.json").is_file():
            from agent_checkout_closeout import preservation
            if preservation(project, evidence, branch):
                return ""
        else:
            atomic_write_json(marker, {"branch": branch, "tip": tip})
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    return (f"Integrated checkout {project} ({branch}, {tip}) remains. From the primary checkout "
            "apply Branch Cleanup with python3 <MORU_ROOT>/scripts/agent_retire_delivery.py "
            f"{branch} {tip} --local-only. Verify both entries are gone or report the preservation reason. "
            "Honor keep requests. Never force removal or push for cleanup.")


def retirement_debt(project, record):
    proof = record.get("default_push_retirement")
    if not proof:
        return ""
    branch = record["source_branch"]
    root = Path(proof["root"])
    if proof.get("keep_reason") or inspect_checkout(root, project, branch, _read_git) == "absent":
        return ""
    return (f"Published checkout {project} ({branch}) remains. Complete pending-publication closeout "
            "from outside that checkout, or record and report its preservation reason.")


def retire_published_checkout(root, project, branch, proof, tracking, refresh):
    from agent_retire_delivery import _clean, _git
    from agent_checkout_archive import archive_checkout_evidence
    from agent_checkout_retirement import record_removal_attempt

    if (root != primary_checkout(project) or str(root) != proof.get("root")
            or Path.cwd().resolve().is_relative_to(project)):
        raise ValueError("use the bound repository from outside the published checkout")
    ref = f"refs/heads/{branch}"
    protected = set((worktree_policy(project) or {}).get("protected_branches", []))
    if ref == proof["ref"] or branch in protected or protected_branch(root, branch, default_integration_ref(root)):
        raise ValueError("protected source branch")
    tip, pushed = proof["source_tip"], proof["published_tip"]
    release = branch.startswith("release/")
    if release and not local_release_is_integrated(root, branch, tip):
        raise ValueError("release branch is remote-backed or lacks verified integration")
    mode = publication_proof(root, tip, pushed, proof["previous_tip"])
    current = refresh()
    if (not mode or mode != proof["method"] or (release and mode != "ancestry")
            or not is_ancestor(root, pushed, current)):
        raise ValueError("published equivalence could not be reverified")
    _clean(root, project, branch, tip)
    if mode == "ancestry":
        tracked = _read_git(root, "rev-parse", "--verify", tracking)
        if not tracked or not is_ancestor(root, tip, tracked) or not is_ancestor(root, tracked, current):
            raise ValueError("refresh the verified remote tracking branch before cleanup")
    # Archive the SHA correspondence and all other run evidence before Git removal.
    archive = archive_checkout_evidence(root, project, _git, keep_audit=True)
    try:
        _clean(root, project, branch, tip)
        record_removal_attempt(root, project, "verified default push closeout", _git)
        _git(root, "worktree", "remove", str(project))
    except (OSError, ValueError):
        if archive and project.is_dir():
            for entry in archive.iterdir():
                if entry.name == "retired-checkout.json":
                    continue
                restored = project / (".vibeguard" if entry.name == ".vibeguard" else f".moru/{entry.name}")
                if not restored.exists() and not restored.is_symlink():
                    entry.rename(restored)
        raise
    if _read_git(root, "rev-parse", "--verify", ref) != tip:
        raise ValueError("source branch moved during cleanup")
    if release and not local_release_is_integrated(root, branch, tip):
        raise ValueError("release branch retirement judgment changed")
    if mode == "ancestry":
        _git(root, "-c", f"branch.{branch}.remote=.", "-c", f"branch.{branch}.merge={tracking}",
             "branch", "-d", "--", branch)
    else:
        # Git branch -d cannot express a tree-equivalence proof. Delete exactly the
        # proven tip via compare-and-delete and never touch another checkout's ref.
        _git(root, "update-ref", "--no-deref", "-d", ref, tip)
    if inspect_checkout(root, project, branch, _read_git) != "absent":
        raise ValueError("published checkout or branch remains")
