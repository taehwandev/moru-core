"""Owner: local checkout readback and retirement log. Allowed imports: stdlib, checkout usage, native transport.
Forbidden imports: Git mutation. Callers/tests: agent_sub_run, agent_pending_publication.
Verification: real Git retirement and partial deletion tests.
"""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from support.native_probe_transport import NativeProbe


def record_removal_attempt(root: Path, work: Path, reason: str, git) -> None:
    """Write the caller's verified reason outside the checkout before removal."""
    from agent_checkout_usage import checkout_busy
    if not work.is_file() and checkout_busy(work):
        raise ValueError("checkout in use or process inspection unavailable")
    common = git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common:
        raise ValueError("cannot locate checkout retirement log")
    path = Path(os.fsdecode(common).strip()) / "moru-checkout-retirement.ndjson"
    row = {
        "at": datetime.now(timezone.utc).isoformat(),
        "pid": os.getpid(),
        "parentPid": os.getppid(),
        "path": str(work),
        "reason": reason,
    }
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as log:
        log.write(json.dumps(row) + "\n")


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
