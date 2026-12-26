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
                                     integration_evidence)
from agent_checkout_retirement import record_removal_attempt
from support.native_probe_transport import NativeProbe

_RECEIPTS = ("moru-checkout-retirement", "checkout-replacement.json")
# Removal reasons whose writer had already proven integration or a named discard.
_PROVEN_REASONS = {"HQ landed checkout", "verified delivery retirement",
                   "verified default push closeout",
                   "HQ stopped checkout with published replacement"}
_SETTLED = {"completed", "cancelled"}
_NEG_NUM_RE = re.compile(r"^-\d+$|^-\d*\.\d+$")


def _same_json(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_retire_policy(operation, payload, fallback):
    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def validate_retire_archives_cli_args(argv):
    """Fail-closed CLI argument classification mirroring argparse(allow_abbrev=False)."""
    def _res(status, *, project=None, discard=None, minimum_age=86400, dry_run=False,
             exit_code=0, error_kind=None, error_detail=None):
        return {
            "status": status, "project": project, "discard": [] if discard is None else discard,
            "minimum_age": minimum_age, "effective_minimum_age": max(minimum_age, 0),
            "dry_run": dry_run, "exit_code": exit_code,
            "error_kind": error_kind, "error_detail": error_detail,
        }

    def _ref():
        project = None
        minimum_age, dry_run = 86400, False
        discard, extras = [], []
        after_dd, idx = False, 0
        while idx < len(argv):
            tok = argv[idx]
            idx += 1
            if not after_dd and tok == "--":
                after_dd = True
                continue
            if not after_dd:
                if tok == "-h":
                    return _res("help")
                if tok.startswith("-h"):
                    return _res("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
                name, sep, inline = tok.partition("=")
                if name == "--help":
                    return (_res("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
                            if sep else _res("help"))
                if name == "--dry-run":
                    if sep:
                        return _res("error", exit_code=2, error_kind="ignored_argument", error_detail="--dry-run")
                    dry_run = True
                    continue
                if name in ("--discard", "--minimum-age"):
                    if sep:
                        val = inline
                    elif idx < len(argv) and (not argv[idx].startswith("-") or argv[idx] == "-" or bool(_NEG_NUM_RE.match(argv[idx]))):
                        val = argv[idx]
                        idx += 1
                    else:
                        return _res("error", exit_code=2, error_kind="expected_argument", error_detail=name)
                    if name == "--discard":
                        discard.append(val)
                    else:
                        try:
                            minimum_age = int(val.strip())
                        except ValueError:
                            return _res("error", exit_code=2, error_kind="invalid_int", error_detail=val)
                    continue
                if tok.startswith("-") and tok != "-":
                    extras.append(tok)
                    continue
            if project is None:
                project = tok
            else:
                extras.append(tok)
        if project is None:
            return _res("error", exit_code=2, error_kind="missing_required", error_detail="project")
        if extras:
            return _res("error", exit_code=2, error_kind="unrecognized_arguments", error_detail=" ".join(extras))
        return _res("ok", project=project, discard=discard, minimum_age=minimum_age, dry_run=dry_run)

    fallback = _ref()
    if not isinstance(argv, list) or not all(type(item) is str for item in argv):
        return fallback
    return _exact_retire_policy("retire-archives-cli-validate", {"argv": list(argv)}, fallback)


def classify_archive_item_policy(
    *, path_resolved_matches=True, has_link_or_special=False, file_names=(), in_discard=False,
    owner_named_discard=False, age_seconds=0, minimum_age=86400, base=None,
    is_dir=False, top_entry_names=(), proof=None,
):
    """Fail-closed archive item judgment mirroring _judge safety precedence."""
    known = _RUNTIME_ENTRIES | {".vibeguard", PROVENANCE}
    files, top = list(file_names), list(top_entry_names)
    if not path_resolved_matches:
        fb = {"eligible": False, "proof": "", "kept": "unsafe path", "mode": "blocked", "runtime_only": False}
    elif has_link_or_special:
        fb = {"eligible": False, "proof": "", "kept": "judgment or removal failed", "mode": "blocked", "runtime_only": False}
    elif any(name.startswith(_RECEIPTS) for name in files):
        fb = {"eligible": False, "proof": "", "kept": "holds a deletion receipt", "mode": "blocked", "runtime_only": False}
    elif in_discard:
        fb = ({"eligible": True, "proof": "owner named discard", "kept": "", "mode": "discard", "runtime_only": False}
              if owner_named_discard
              else {"eligible": False, "proof": "", "kept": "no owner message names this item", "mode": "blocked", "runtime_only": False})
    elif age_seconds < minimum_age:
        fb = {"eligible": False, "proof": "", "kept": "recent", "mode": "blocked", "runtime_only": False}
    elif not base or not str(base).startswith("refs/remotes/origin/"):
        fb = {"eligible": False, "proof": "", "kept": "no origin default branch", "mode": "blocked", "runtime_only": False}
    else:
        runtime_only = bool(is_dir and top and all(name in known for name in top))
        mode = "runtime" if runtime_only else "content"
        fb = ({"eligible": True, "proof": proof, "kept": "", "mode": mode, "runtime_only": runtime_only}
              if type(proof) is str and proof
              else {"eligible": False, "proof": "", "kept": "integration not proven", "mode": mode, "runtime_only": runtime_only})
    return _exact_retire_policy("retire-archives-classify-item", {
        "path_resolved_matches": bool(path_resolved_matches), "has_link_or_special": bool(has_link_or_special),
        "file_names": files, "in_discard": bool(in_discard), "owner_named_discard": bool(owner_named_discard),
        "age_seconds": age_seconds, "minimum_age": minimum_age, "base": base,
        "is_dir": bool(is_dir), "top_entry_names": top, "proof": proof,
    }, fb)


def evaluate_runtime_archive_proof(
    item_name, base, *, provenance=None, worktree_listing=None, run_states=None,
    integration_found=None, retirement_log_lines=None,
):
    """Fail-closed runtime-record provenance and retirement-log verification."""
    prov = provenance if isinstance(provenance, dict) else {}
    source = prov.get("source") or item_name[:-9]
    if worktree_listing is None or not source:
        fb = {"eligible": False, "proof": "", "reason": "worktree_listing_or_source_missing"}
    elif any(line.startswith("worktree ") and Path(line[9:]).name == source for line in worktree_listing.splitlines()):
        fb = {"eligible": False, "proof": "", "reason": "worktree_still_active"}
    elif run_states is not None and any(state not in _SETTLED for state in run_states):
        fb = {"eligible": False, "proof": "", "reason": "unsettled_runs"}
    elif prov:
        if prov.get("tip") and integration_found:
            fb = {"eligible": True, "proof": f"checkout commit on {base}: {integration_found}", "reason": None}
        else:
            fb = {"eligible": False, "proof": "", "reason": "integration_not_found"}
    else:
        last_reason = ""
        for line in (retirement_log_lines or ()):
            row = json.loads(line)
            if Path(row["path"]).name == source:
                last_reason = row["reason"]
        fb = ({"eligible": True, "proof": f"retirement log: {last_reason}", "reason": None}
              if last_reason in _PROVEN_REASONS
              else {"eligible": False, "proof": "", "reason": "unproven_retirement_reason"})
    return _exact_retire_policy("retire-archives-runtime-proof", {
        "item_name": item_name, "base": base, "provenance": provenance,
        "worktree_listing": worktree_listing, "run_states": list(run_states) if run_states is not None else None,
        "integration_found": integration_found,
        "retirement_log_lines": list(retirement_log_lines) if retirement_log_lines is not None else None,
    }, fb)


def project_retire_archives_report(rows):
    """Fail-closed report invariant validation and rollup counts."""
    valid = True
    eligible_count = removed_count = kept_count = 0
    for row in rows:
        if (type(row) is not dict or type(row.get("path")) is not str or type(row.get("removed")) is not bool
                or type(row.get("proof")) is not str or type(row.get("kept")) is not str
                or (bool(row["proof"]) == bool(row["kept"])) or (row["removed"] and not row["proof"])):
            valid = False
            break
        eligible_count += bool(row["proof"])
        removed_count += row["removed"]
        kept_count += bool(row["kept"])
    fb = ({"valid": True, "rows": list(rows), "total": len(rows), "eligible_count": eligible_count,
           "removed_count": removed_count, "kept_count": kept_count}
          if valid else {"valid": False, "rows": [], "total": len(rows),
                         "eligible_count": 0, "removed_count": 0, "kept_count": 0})
    return _exact_retire_policy("retire-archives-project-report", {"rows": list(rows)}, fb)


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


def _preview_batch_ends(files):
    """Exclusive ends of the hashable prefix, counting each argv terminator."""
    sizes = [len(os.fsencode(path)) for path in files]
    ends = []
    start = 0
    while start < len(sizes):
        remaining = 65536
        end = start
        for size in sizes[start:start + 128]:
            remaining -= size + 1
            if remaining < 0:
                break
            end += 1
        if end == start:
            break
        ends.append(end)
        start = end
    return _exact_retire_policy("retire-archives-preview-batches", {"sizes": sizes}, {"ends": ends})["ends"]


def _preview_hashes(root, files):
    """Return the validated prefix. Literal argv keeps tabs and newlines intact."""
    if not 4 <= len(files) <= 2048:
        return []
    oids = []
    for end in _preview_batch_ends(files):
        paths = [str(path) for path in files[len(oids):end]]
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


def _discard_disposition(discard_all, owner_approved, named):
    """Classify an explicit discard request after the receipt veto."""
    if discard_all:
        proof, kept = (("owner approved discard-all", "") if owner_approved
                       else ("", "discard-all requires owner approval"))
    elif owner_approved or named:
        proof, kept = "owner named discard", ""
    else:
        proof, kept = "", "no owner message names this item"
    try:
        plan = _exact_retire_policy("retire-archives-discard", {
            "all": bool(discard_all), "approved": bool(owner_approved), "named": bool(named),
        }, {"proof": proof, "kept": kept})
    except (OSError, ValueError, RuntimeError):
        return proof, kept
    return plan["proof"], plan["kept"]


def _judge(root, item, base, minimum_age, discard, *, discard_all=False, owner_approved=False, dry_run=False):
    """Return (removal reason, kept reason); exactly one is non-empty."""
    if not _direct_archive_item(root, item):
        return "", "unsafe path"
    files = list(_files(item))
    if any(path.name.startswith(_RECEIPTS) for path in files):
        return "", "holds a deletion receipt"
    if discard_all or item.name in discard:
        named = not discard_all and not owner_approved and _request_names_target(
            root, item.name, "", None, Path.cwd().resolve(), True
        )
        return _discard_disposition(discard_all, owner_approved, named)
    if time.time() - item.lstat().st_mtime < minimum_age:
        return "", "recent"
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


def main(argv=None):
    raw = sys.argv[1:] if argv is None else argv
    if isinstance(raw, list) and all(type(arg) is str for arg in raw):
        validate_retire_archives_cli_args(raw)
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--discard", action="append", default=[], metavar="NAME")
    parser.add_argument("--minimum-age", type=int, default=86400)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        rows = retire_archives(args.project, minimum_age=max(args.minimum_age, 0),
                               discard=args.discard, dry_run=args.dry_run)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"archive retirement incomplete: {error}")
    report = project_retire_archives_report(rows)
    for row in (report["rows"] if report["valid"] else rows):
        print(json.dumps(row, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
