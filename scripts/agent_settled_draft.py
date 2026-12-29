"""Archive the leftovers of a closed, integrated HQ request so its checkout can retire.

Owner: superseded draft and check-file archiving; allowed imports: stdlib, checkout readers
and the archive entry list; forbidden imports: worktree or branch removal, lifecycle writes;
callers/tests: agent_sub_run.retire_finished_checkout, test_agent_settled_draft;
verification: real linked checkouts with open, draft-only, live and private-file controls.

An implementer without commit rights leaves its draft in the checkout. A later run commits
the reviewed version from another checkout, so the draft never matches the default branch.
This module only archives and cleans. The normal retirement still makes every removal check.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from agent_checkout_archive import _RUNTIME_ENTRIES, _TOOL_CACHES, checkout_leftovers
from agent_checkout_judgment import is_ancestor

_MAX_ARCHIVE = 200 * 1024 * 1024
_MAX_CHECK_FILE = 8 * 1024 * 1024
_BUILD_NAMES = frozenset({"build", ".build", ".gradle", "target", "cargo-target", "node_modules",
                          "DerivedData", "ios-derived", "ios-build", "ReviewDerived"})
_UNKNOWN_RUNTIME = "ignored runtime metadata requires inspection"


def _git(work, *args):
    return subprocess.run(["git", "--no-replace-objects", "-C", str(work), *args],
                          capture_output=True, timeout=60, check=True).stdout


def _chain_members(project: Path, item: str, seeds: set[str]) -> set[str]:
    """Expand seed run IDs forward through same-request processed followup links."""
    members = set(seeds)
    folder = project / ".moru/hq/sub-requests"
    if not folder.is_dir():
        return members
    links: list[tuple[str, str]] = []
    for path in folder.glob("*.processed.json"):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(row, dict) and row.get("inboxId") == item:
            parent, child = row.get("previousRunId"), row.get("runId")
            if isinstance(parent, str) and isinstance(child, str) and parent and child:
                links.append((parent, child))
    changed = True
    while changed:
        changed = False
        for parent, child in links:
            if parent in members and child not in members:
                members.add(child)
                changed = True
    return members


def _integrated(project, target, item, run_ids, ref):
    """The done receipt proving this repository's part of the request is on the default branch."""
    if not isinstance(item, str) or not re.fullmatch(r"[\w-]+", item):
        return None
    seeds = {rid for rid in run_ids if isinstance(rid, str) and rid}
    if not seeds:
        return None
    ids = _chain_members(project, item, seeds)
    path = project / ".moru/hq/lead-inbox" / f"{item}.done.json"
    if path.is_symlink() or not path.is_file():
        return None
    data = path.read_bytes()
    receipt = json.loads(data)
    if receipt.get("schema") != 1 or receipt.get("id") != item or receipt.get("state") != "done":
        return None
    rows = receipt.get("deliveries") or []
    if not any(row["runId"] in ids and row["state"] in ("uncommitted", "main-integrated") for row in rows):
        return None
    if any(row["runId"] in ids and "keepReason" in row for row in receipt.get("checkouts") or []):
        return None
    landed = [row["mainSha"] for row in rows if row["state"] == "main-integrated"
              and row["targetRepo"] == str(target) and is_ancestor(target, row["mainSha"], ref)]
    return (data, landed[-1]) if landed else None


def _plain(path):
    info = path.lstat()
    if path.is_symlink() or not path.is_file() or info.st_nlink != 1:
        raise ValueError("unsafe draft entry")
    return info.st_size


def _tool_output(work, name):
    """The generated directory owning an ignored path: a tool cache or a subfolder's run state."""
    parts = Path(name).parts
    for index, part in enumerate(parts):
        if part in _TOOL_CACHES or (part == ".moru" and index):
            root = Path(*parts[:index + 1])
            if (work / root).resolve() != work / root or _git(work, "ls-files", "--", root.as_posix()):
                break
            return work / root
    raise ValueError("ignored files require inspection")


def _draft(work):
    """Every change git would lose, keyed by archive name. Private ignored files refuse the draft."""
    if _git(work, "ls-files", "--unmerged"):
        raise ValueError("conflicts require inspection")
    generated = set()
    for row in checkout_leftovers(work, lambda root, *args: _git(root, "-c", "status.renames=false", *args)):
        if row.startswith("!! "):
            generated.add(_tool_output(work, row[3:]))
        elif row != _UNKNOWN_RUNTIME and not re.match(r"[ MADRCT?]{2} ", row):
            raise ValueError("unsafe files require inspection")
    if any(row and not row.startswith(b"H ") for row in _git(work, "ls-files", "-v", "-z").split(b"\0")):
        raise ValueError("hidden index entries require inspection")
    if any(row.startswith(b"160000 ") for row in _git(work, "ls-files", "--stage", "-z").split(b"\0")):
        raise ValueError("submodules require inspection")
    loose = [os.fsdecode(row) for row in
             _git(work, "ls-files", "--others", "--exclude-standard", "-z").split(b"\0") if row]
    if sum(_plain(work / name) for name in loose) > _MAX_ARCHIVE:
        raise ValueError("draft is too large to archive")
    files = {"untracked/" + name: (work / name).read_bytes() for name in loose}
    modes = {name: (work / name).stat().st_mode & 0o777 for name in loose}
    files["modes.json"] = json.dumps(modes).encode()
    diff = ("diff", "--binary", "--full-index", "--no-renames", "--no-ext-diff", "--no-textconv")
    files["index.patch"] = _git(work, *diff, "--cached", "HEAD", "--")
    files["work.patch"] = _git(work, *diff, "--")
    return loose, files, sorted(generated)


def _check_files(work, generated):
    """Unrecognized run-state entries: readable evidence to keep, and what is only listed."""
    entries, keep, listed = [], [], []
    total = 0
    unknown = [entry for entry in sorted((work / ".moru").iterdir()) if entry.name not in _RUNTIME_ENTRIES]
    for entry in unknown + generated:
        if entry.is_symlink() or not (entry.is_dir() or entry.is_file()):
            raise ValueError("unsafe check file")
        entries.append(entry)
        pending = [entry]
        while pending:
            path = pending.pop()
            name = path.relative_to(work).as_posix()
            if path.is_symlink() or path.name in _BUILD_NAMES | _TOOL_CACHES or not (path.is_dir() or path.is_file()):
                listed.append(name)
            elif path.is_dir():
                pending.extend(path.iterdir())
            elif (size := path.stat().st_size) > _MAX_CHECK_FILE:
                listed.append(f"{name} ({size} bytes)")
            else:
                keep.append(path)
                total += size
    if total > _MAX_ARCHIVE:
        raise ValueError("check files are too large to archive")
    return entries, keep, listed


def _store(root, work, files, checks, inventory):
    parent = root / ".moru/cleanup-archives"
    if parent.resolve() != parent or parent.is_relative_to(work):
        raise ValueError("unsafe archive path")
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    archive = Path(tempfile.mkdtemp(prefix=f"draft-{work.name}-", dir=parent))
    try:
        for name, data in files.items():
            target = archive / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        for path in checks:
            target = archive / "check-files" / path.relative_to(work)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            if target.stat().st_size != path.stat().st_size:
                raise ValueError("check file changed while archiving")
        inventory["sha256"] = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
        (archive / "inventory.json").write_text(json.dumps(inventory, indent=1), encoding="utf-8")
        if any((archive / name).read_bytes() != data for name, data in files.items()):
            raise ValueError("archive readback failed")
    except (OSError, ValueError):
        shutil.rmtree(archive)
        raise
    return archive


_TERMINAL_DRAFT_STATES = frozenset({"done", "stopped", "superseded", "cancelled", "failed"})


def settle_draft(project, target, work, head, ref, status, *, chain=()):
    """Archive and clear a superseded draft; return the archive, or None when the checkout must stay."""
    from agent_aux_worktrees import _cwd_paths
    from agent_checkout_usage import checkout_busy

    run_id, item = status.get("runId"), status.get("inboxId")
    run_ids = tuple(dict.fromkeys([*(chain or ()), *([run_id] if run_id else [])]))
    if (status.get("state") not in _TERMINAL_DRAFT_STATES
            or work.parent != target / ".moru/worktrees"
            or not is_ancestor(target, head, ref)):
        return None
    try:
        proof = _integrated(project, target, item, run_ids, ref)
        if not proof:
            return None
        draft = _draft(work)
        checks = _check_files(work, draft[2])
        # A cheap early exit. The full descriptor check below runs once, right before the first change.
        if any(cwd.is_relative_to(work) for cwd in _cwd_paths()):
            return None
        archive = _store(target, work, draft[1], checks[1], {
            "request": item, "run": run_id, "checkout": work.name, "head": head,
            "main": proof[1], "listed_only": checks[2]})
        # The request can reopen or a worker can return while the copy is written.
        if (_draft(work) != draft or _check_files(work, draft[2]) != checks
                or _git(work, "rev-parse", "HEAD").decode().strip() != head
                or _integrated(project, target, item, run_ids, ref) != proof or checkout_busy(work)):
            shutil.rmtree(archive)
            return None
        _git(work, "restore", "--source=HEAD", "--staged", "--worktree", "--", ".")
        for name in draft[0]:
            (work / name).unlink()
        for entry in checks[0]:
            shutil.rmtree(entry) if entry.is_dir() else entry.unlink()
        return archive
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
        return None
