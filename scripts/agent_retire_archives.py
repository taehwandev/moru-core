"""Retire cleanup archives whose content is proven integrated or discarded by the owner.

Owner: archive and recovery retirement; allowed imports: stdlib, checkout readers and native transport;
forbidden imports: lifecycle writes and branch or worktree mutation; callers/tests:
HQ closeout and tick, cleanup runs, test_agent_retire_archives; verification: real
repositories with a bare origin and preservation negative controls.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from agent_checkout_archive import _RUNTIME_ENTRIES, PROVENANCE
from agent_checkout_judgment import (_read_git, _request_names_target, default_integration_ref,
                                     integration_evidence, is_ancestor)
from agent_checkout_retirement import record_removal_attempt
from support.native_probe_transport import NativeProbe

_RECEIPTS = ("moru-checkout-retirement", "checkout-replacement.json")
# Removal reasons whose writer had already proven integration or a named discard.
_PROVEN_REASONS = {"HQ landed checkout", "verified delivery retirement",
                   "verified default push closeout",
                   "HQ stopped checkout with published replacement"}
_SETTLED = {"completed", "cancelled"}
DRAFT_RETENTION = 14 * 86400


def _git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True,
                                   stderr=subprocess.PIPE, timeout=15)


def _files(item):
    """Every file below an item; links and special files make it unjudgeable."""
    pending = [item]
    while pending:
        path = pending.pop()
        if path.is_symlink():
            raise ValueError("holds a link")
        if path.is_dir():
            pending.extend(path.iterdir())
        elif path.is_file():
            yield path
        else:
            raise ValueError("holds a special file")


def _last_reason(root, source):
    common = _read_git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    reason = ""
    for line in (Path(common) / "moru-checkout-retirement.ndjson").read_text("utf-8").splitlines():
        row = json.loads(line)
        if Path(row["path"]).name == source:
            reason = row["reason"]
    return reason


def _draft_proof(root, item, base):
    """A superseded draft expires once its checkout is gone and the reviewed result is still integrated."""
    record = json.loads((item / "inventory.json").read_text("utf-8"))
    checkout, landed = record["checkout"], record["main"]
    if (not item.name.startswith(f"draft-{checkout}-") or not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", landed)
            or os.path.lexists(root / ".moru/worktrees" / checkout) or not is_ancestor(root, landed, base)):
        return ""
    return f"draft expired after {DRAFT_RETENTION // 86400} days; reviewed result on {base}"


def _runtime_proof(root, item, base):
    """Run records are disposable once their checkout is gone, settled and integrated."""
    marker = item / PROVENANCE
    provenance = json.loads(marker.read_text("utf-8")) if marker.is_file() else {}
    source = provenance.get("source") or item.name[:-9]
    listing = _read_git(root, "worktree", "list", "--porcelain")
    if listing is None or not source or any(
            line.startswith("worktree ") and Path(line[9:]).name == source
            for line in listing.splitlines()):
        return ""
    registry = item / "run-registry.json"
    if registry.exists() and any(run["state"] not in _SETTLED
                                 for run in json.loads(registry.read_text("utf-8"))["runs"]):
        return ""
    if provenance:
        found = integration_evidence(root, provenance["tip"], base)
        return f"checkout commit on {base}: {found}" if found else ""
    reason = _last_reason(root, source)
    return f"retirement log: {reason}" if reason in _PROVEN_REASONS else ""


def _preview_hashes(root, files):
    """Return the validated prefix. Literal argv keeps tabs and newlines intact."""
    if not 4 <= len(files) <= 2048:
        return []
    oids = []
    while len(oids) < len(files):
        paths = []
        remaining = 65536
        for path in files[len(oids):len(oids) + 128]:
            remaining -= len(os.fsencode(path)) + 1
            if remaining < 0:
                break
            paths.append(str(path))
        if not paths:
            break
        output = _read_git(root, "hash-object", "--no-filters", "--", *paths)
        batch = output.split("\n") if output else []
        if len(batch) != len(paths):
            break
        width = len(oids[0] if oids else batch[0])
        if width not in (40, 64) or not all(
                len(oid) == width and re.fullmatch("[0-9a-f]+", oid) for oid in batch):
            break
        oids.extend(batch)
    return oids


def _preview_matches(tree, oids):
    if len(tree) > 1024 * 1024:
        return None
    result = NativeProbe.request("--completion-probe", "checkout-retirement",
                                 {"archive_tree": tree, "oids": oids})
    if not isinstance(result, dict) or set(result) != {"oids", "matches"} or result["oids"] != oids:
        return None
    matches = result["matches"]
    if isinstance(matches, list) and len(matches) == len(oids) and all(type(v) is bool for v in matches):
        return all(matches)
    return None


def _content_proof(root, files, base, *, dry_run=False):
    tree = _read_git(root, "ls-tree", "-r", "-z", base)
    if tree is None:
        return ""
    oids = _preview_hashes(root, files) if dry_run else []
    if oids and len(oids) == len(files):
        matches = _preview_matches(tree, oids)
        if matches is not None:
            return f"every file is on {base}" if matches else ""
    blobs = {row.split("\t", 1)[0].split()[2] for row in tree.split("\0") if row}
    if not all(oid in blobs for oid in oids):
        return ""
    pending = files[len(oids):] if oids else files
    if all(_read_git(root, "hash-object", "--no-filters", "--", str(path)) in blobs for path in pending):
        return f"every file is on {base}"
    return ""


def _direct_archive_item(root, item):
    """True only for a non-symlink direct child under .moru/cleanup-archives or .moru/recovery-*."""
    state = root / ".moru"
    archives = state / "cleanup-archives"
    if item.is_symlink() or ".." in item.parts:
        return False
    try:
        resolved = item.resolve(strict=True)
    except OSError:
        return False
    if resolved != item:
        return False
    if item.parent == state:
        return item.name.startswith("recovery-")
    return item.parent == archives and archives.is_dir() and not archives.is_symlink() and archives.resolve() == archives


def _judge(root, item, base, minimum_age, discard, *, discard_all=False, owner_approved=False, dry_run=False):
    """Return (removal reason, kept reason); exactly one is non-empty."""
    if not _direct_archive_item(root, item):
        return "", "unsafe path"
    files = list(_files(item))
    if any(path.name.startswith(_RECEIPTS) for path in files):
        return "", "holds a deletion receipt"
    if discard_all:
        if owner_approved:
            return "owner approved discard-all", ""
        return "", "discard-all requires owner approval"
    if item.name in discard:
        if owner_approved or _request_names_target(root, item.name, "", None, Path.cwd().resolve(), True):
            return "owner named discard", ""
        return "", "no owner message names this item"
    if time.time() - item.lstat().st_mtime < minimum_age:
        return "", "recent"
    if item.name.startswith("draft-"):
        if time.time() - item.lstat().st_mtime < DRAFT_RETENTION:
            return "", "draft retained for 14 days"
        proof = _draft_proof(root, item, base)
        return (proof, "") if proof else ("", "draft result not proven")
    if not base or not base.startswith("refs/remotes/origin/"):
        return "", "no origin default branch"
    known = _RUNTIME_ENTRIES | {".vibeguard", PROVENANCE}
    runtime = item.is_dir() and any(item.iterdir()) and all(e.name in known for e in item.iterdir())
    proof = (_runtime_proof(root, item, base) if runtime
             else _content_proof(root, files, base, dry_run=dry_run))
    return (proof, "") if proof else ("", "integration not proven")


def retire_archives(project, *, minimum_age=86400, discard=(), discard_all=False, owner_approved=False, dry_run=False):
    root = Path(project).resolve()
    state = root / ".moru"
    if (not (root / ".git").is_dir() or (root / ".git").is_symlink()
            or state.is_symlink() or state.resolve() != state):
        raise ValueError("expected a primary checkout")
    archives = state / "cleanup-archives"
    items = list(state.glob("recovery-*"))
    if archives.is_dir() and not archives.is_symlink() and archives.resolve() == archives:
        items += archives.iterdir()
    # An idle HQ tick has nothing to prove against the integration branch.
    if not items:
        return []
    base = default_integration_ref(root)
    rows = []
    for item in sorted(items):
        try:
            reason, kept = _judge(root, item, base, minimum_age, set(discard),
                                  discard_all=discard_all, owner_approved=owner_approved, dry_run=dry_run)
            if reason and not dry_run:
                record_removal_attempt(root, item, "archive retired: " + reason, _git)
                if item.is_dir():
                    shutil.rmtree(item)
                else:
                    item.unlink()
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError,
                subprocess.SubprocessError):
            reason, kept = "", "judgment or removal failed"
        rows.append({"path": str(item), "removed": bool(reason) and not dry_run,
                     "proof": reason, "kept": kept})
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--discard", action="append", default=[], metavar="NAME")
    parser.add_argument("--minimum-age", type=int, default=86400)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        rows = retire_archives(args.project, minimum_age=max(args.minimum_age, 0),
                               discard=args.discard, dry_run=args.dry_run)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"archive retirement incomplete: {error}")
    for row in rows:
        print(json.dumps(row, ensure_ascii=False))
