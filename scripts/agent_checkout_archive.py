"""Archive ignored runtime evidence before a verified checkout is removed.

Owner: checkout evidence archive; allowed imports: stdlib; forbidden imports:
lifecycle and Git mutation; callers/tests: HQ retirement and delivery cleanup;
verification: real linked checkout removal and archive failure controls.
"""

import hashlib
import json
import os
import tempfile
from pathlib import Path

_RUNTIME_ENTRIES = frozenset({
    ".gitignore", "runs", "hq", "shell-runs", "cache", "claude-pretool-gate",
    "run-registry.json", "context-snapshot.json", "events.json", "finish.json",
    "review-checks-latest.json", "review-workflow-validation.json",
    "vibeguard-cache.json", "vibeguard-capability-cache.json",
    ".run-registry.json.lock", ".context-snapshot.json.lock", ".events.json.lock",
    ".state.lock.lock", ".scheduler.json.lock",
})
_TOOL_CACHES = {".pytest_cache", "__pycache__", ".vibeguard", ".ruff_cache", ".mypy_cache"}
_BUILD_DIRS = {"macos/.build", "macos/Generated"}
_BUILD_MARKERS = {
    ".utmp": ("ProjectSettings/ProjectVersion.txt",),
    ".build": ("Package.swift",),
    "build": ("build.gradle", "build.gradle.kts"),
    ".gradle": ("settings.gradle", "settings.gradle.kts", "build.gradle", "build.gradle.kts"),
}
# Which commit the archived records belong to; read by agent_retire_archives.
PROVENANCE = "retired-checkout.json"


def checkout_leftovers(work, git):
    """Identify changes and ignored paths outside known runtime and build output."""
    records = git(work, "status", "--porcelain", "-z", "--untracked-files=all",
                  "--ignored=matching")
    leftovers = []
    for record in records.split(b"\0"):
        if not record:
            continue
        path = Path(os.fsdecode(record[3:]))
        if record.startswith(b"!! "):
            if path.parts[0] == ".moru":
                continue
            if record.endswith(b"/") and _regenerable_directory(work, path, git):
                continue
        leftovers.append(os.fsdecode(record))
    try:
        _runtime_entries(work, git)
    except ValueError as error:
        leftovers.append(str(error))
    return leftovers


def _regenerable_directory(work, path, git):
    if path.name in _TOOL_CACHES or path.as_posix() in _BUILD_DIRS:
        return True
    markers = _BUILD_MARKERS.get(path.name)
    if not markers:
        return False
    paths = [os.fsencode(path.parent / marker) for marker in markers]
    entries = git(work, "--literal-pathspecs", "ls-files", "--stage", "-z", "--",
                  *map(os.fsdecode, paths))
    for entry in entries.split(b"\0"):
        metadata, _, name = entry.partition(b"\t")
        if name in paths and metadata.startswith((b"100644 ", b"100755 ")) and metadata.endswith(b" 0"):
            return True
    return False


def _repair_receipts(directory):
    """Recognize only intact default receipts from agent_repair_verification."""
    fields = {
        "schema_version", "checkpoint", "failure_signature", "preflight_evidence_sha256",
        "route_fingerprint", "target_scope", "target_relative", "target_sha256",
        "verification_kind", "test_selector", "returncode", "status",
    }
    if directory.is_symlink() or not directory.is_dir():
        return False
    try:
        for path in directory.iterdir():
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
                return False
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.keys() != fields | {"receipt_id", "created_at"}:
                return False
            if data["schema_version"] != 1 or not isinstance(data.pop("created_at"), str):
                return False
            receipt_id = data.pop("receipt_id")
            encoded = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
            expected = hashlib.sha256(encoded).hexdigest()[:24]
            if receipt_id != expected or path.name != f"{expected}.json":
                return False
    except (OSError, ValueError, RecursionError):
        return False
    return True


def _runtime_entries(work, git):
    metadata = work / ".moru"
    if metadata.is_symlink() or (metadata.exists() and not metadata.is_dir()):
        raise ValueError("unsafe runtime metadata path")
    if not metadata.exists():
        return []
    tracked = set(git(work, "ls-files", "-z", "--", ".moru").split(b"\0")) - {b""}
    if tracked - {b".moru/.gitignore"} or git(work, "status", "--porcelain", "-z", "--", ".moru"):
        raise ValueError("tracked or unignored runtime metadata requires inspection")
    entries = [entry for entry in metadata.iterdir()
               if not (entry.name == ".gitignore" and tracked)]
    for entry in entries:
        if entry.name == "repair-verification" and _repair_receipts(entry):
            continue
        if entry.name not in _RUNTIME_ENTRIES or entry.is_symlink():
            raise ValueError("ignored runtime metadata requires inspection")
    return entries


def archive_checkout_evidence(root, work, git, *, keep_audit=False):
    """Move known runtime records into the primary checkout's private archive."""
    entries = _runtime_entries(work, git)
    audit = work / ".vibeguard"
    if keep_audit and os.path.lexists(audit):
        if audit.is_symlink() or not audit.is_dir() or git(work, "ls-files", "--", ".vibeguard"):
            raise ValueError("unsafe audit metadata path")
        entries.append(audit)
    if not entries:
        return None
    parent = root / ".moru" / "cleanup-archives"
    if parent.resolve() != parent or parent.is_relative_to(work):
        raise ValueError("unsafe archive path")
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    archive = Path(tempfile.mkdtemp(prefix=f"{work.name}-", dir=parent))
    moved = []
    try:
        tip = os.fsdecode(git(work, "rev-parse", "HEAD")).strip()
        (archive / PROVENANCE).write_text(json.dumps({"source": work.name, "tip": tip}),
                                          encoding="utf-8")
        for entry in entries:
            entry.rename(archive / entry.name)
            moved.append(entry)
    except OSError:
        for entry in reversed(moved):
            if not os.path.lexists(entry):
                (archive / entry.name).rename(entry)
        raise
    return archive


def discard_snapshot(work, git):
    """Binary patches in application order, plus non-ignored loose files only."""
    def names(*args):
        return [os.fsdecode(p) for p in git(work, *args, "-z").split(b"\0") if p]

    loose = names("ls-files", "--others", "--exclude-standard")
    ignored = names("ls-files", "--others", "--ignored", "--exclude-standard")
    # An ignored file is outside the reviewed patch. Never delete private
    # inputs (or copy them into a recovery archive) just because Git ignores them.
    if any(not name.startswith(".moru/") for name in ignored):
        raise ValueError("ignored files outside runtime metadata require preservation")
    _runtime_entries(work, git)
    files = {}
    modes = {}
    for i, name in enumerate(loose):
        path = work / name
        if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError("unsafe untracked entry")
        files[f"file-{i}"] = path.read_bytes()
        modes[name] = path.stat().st_mode & 0o777
    for key, flags in (("index", ("--cached", "HEAD")), ("work", ())):
        files[key + ".patch"] = git(work, "diff", "--binary", "--full-index", "--no-renames",
                                    "--no-ext-diff", "--no-textconv", *flags, "--")
    files["inventory.json"] = json.dumps(dict(head=git(work, "rev-parse", "HEAD").decode().strip(),
                                              untracked=loose, modes=modes, ignored=ignored)).encode()
    return files


def archive_discard(root, work, files):
    parent = root / ".moru/cleanup-archives"
    if parent.resolve() != parent or parent.is_relative_to(work):
        raise ValueError("unsafe archive path")
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    archive = Path(tempfile.mkdtemp(prefix="discard-", dir=parent))
    hashes = {}
    for name, data in files.items():
        with (archive / name).open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        hashes[name] = hashlib.sha256(data).hexdigest()
    verify_discard(archive, hashes)
    return dict(directory=archive.name, hashes=hashes)


def verify_discard(archive, hashes):
    if (archive.resolve(strict=True) != archive or not archive.name.startswith("discard-")
            or not {"inventory.json", "index.patch", "work.patch"} <= hashes.keys()):
        raise ValueError("invalid archive")
    for name, digest in hashes.items():
        path = archive / name
        if (path.parent != archive or path.is_symlink() or not path.is_file()
                or hashlib.sha256(path.read_bytes()).hexdigest() != digest):
            raise ValueError("archive readback failed")
