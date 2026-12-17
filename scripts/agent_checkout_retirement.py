"""Owner: local checkout readback. Allowed imports: pathlib, os, native transport.
Forbidden imports: Git mutation. Callers/tests: agent_sub_run, agent_pending_publication.
Verification: real Git retirement and partial deletion tests.
"""
import os
from pathlib import Path

from support.native_probe_transport import NativeProbe


def inspect_checkout(root: Path, work: Path, branch: str, git) -> str:
    listing = git(root, "worktree", "list", "--porcelain", "-z")
    refs = git(root, "for-each-ref", "--format=%(refname)", "refs/heads/" + branch)
    if listing is None or refs is None:
        return "blocked"
    if isinstance(listing, bytes):
        listing, refs = listing.decode(), refs.decode()
    exists = os.path.lexists(work)
    result = NativeProbe.request("--completion-probe", "checkout-retirement", {
        "project": str(root), "path": str(work), "branch": branch, "listing": listing,
        "refs": refs, "exists": exists,
    })
    if result and result.get("value") in ("absent", "remaining", "attached", "blocked"):
        return result["value"]
    # Older launchers decline the operation.
    if not listing.startswith("worktree ") or not listing.endswith("\0\0"):
        return "blocked"
    ref = "refs/heads/" + branch
    state = "remaining" if exists or ref in refs.splitlines() else "absent"
    for block in listing.split("\0\0"):
        location, *fields = block.split("\0")
        here = location == "worktree " + str(work)
        attached = "branch " + ref in fields
        if here or attached:
            if (not here or not attached or not exists or state == "attached"
                    or any(f.startswith(("locked", "prunable")) for f in fields)):
                return "blocked"
            state = "attached"
    return state
