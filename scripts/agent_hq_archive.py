"""Owner: HQ history archive; allowed imports: standard library and isolated native probe.
Forbidden imports: dispatcher, runtime execution; callers/tests: archive CLI, test_agent_hq_archive.
Verification: preview, round trip and protected continuation tests.
"""

import argparse
import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path


class HQArchive:
    """Move only records with explicit evidence of settlement, preserving their relative paths."""

    def __init__(self, hq, days=7, now=None):
        if days < 1:
            raise ValueError("retention days must be positive")
        self.hq = Path(hq).resolve()
        self.now = now or datetime.now(timezone.utc)
        self.cutoff = self.now - timedelta(days=days)
        self.index = self.hq / "archive/index.json"

    @staticmethod
    def _read(path):
        try:
            if path.is_symlink():
                return {}
            value = json.loads(path.read_text())
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _date(value):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except (AttributeError, ValueError):
            return datetime.max.replace(tzinfo=timezone.utc)

    def _old(self, value):
        date = self._date(value)
        return date.tzinfo is not None and date < self.cutoff

    def _run_closed(self, row):
        return (row.get("state") in {"done", "failed", "stopped"}
                and self._old(row.get("finishedAt"))
                and (row.get("sessionClosed") is True or not row.get("sessionId")))

    def preview(self):
        return _preview(self)

    def _index(self):
        index = self._path("archive/index.json")
        if not index.exists():
            return []
        data = self._read(index)
        if data.get("schema") != 1 or not isinstance(data.get("entries"), list):
            raise ValueError("invalid HQ archive index")
        return data["entries"]

    def _write_index(self, entries):
        self.index.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(mode="w", dir=self.index.parent, delete=False) as stream:
            json.dump({"schema": 1, "entries": entries}, stream)
            name = stream.name
        os.replace(name, self.index)

    def _path(self, relative):
        path = self.hq / relative
        if not path.resolve().is_relative_to(self.hq) or any(
            parent.is_symlink() for parent in (path, *path.parents) if parent.is_relative_to(self.hq)
        ):
            raise ValueError("unsafe archive path")
        return path

    def resolve(self, relative):
        live = self._path(relative)
        if live.exists():
            return live
        for entry in self._index():
            source = entry["source"]
            if relative == source or relative.startswith(source + "/"):
                return self._path(entry["path"] + relative[len(source):])
        return live

    def apply(self, preview):
        with _mutation(self):
            self._apply(preview)

    def _apply(self, preview):
        if preview != self.preview():
            raise ValueError("HQ archive candidates changed; preview again")
        entries = self._index()
        if any(self._path(row["path"]).exists() for row in preview):
            raise FileExistsError("archive destination already exists")
        by_source = {row["source"]: row for row in entries}
        for row in preview:
            previous = by_source.get(row["source"])
            if previous and previous["path"] != row["path"]:
                raise ValueError("archive destination changed; restore before retrying")
            by_source[row["source"]] = row
        self._write_index(list(by_source.values()))
        for row in preview:
            source, destination = self._path(row["source"]), self._path(row["path"])
            if destination.exists():
                raise FileExistsError(destination)
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            source.rename(destination)

    def restore(self):
        if not self._path("archive").exists():
            return
        with _mutation(self):
            self._restore()

    def _restore(self):
        for row in self._index():
            source, destination = self._path(row["path"]), self._path(row["source"])
            if not source.exists() and destination.exists():
                continue
            if destination.exists():
                raise FileExistsError(destination)
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            source.rename(destination)
        self._write_index([])


@contextmanager
def _mutation(archive):
    directory = archive._path("archive")
    directory.mkdir(exist_ok=True, mode=0o700)
    lock = directory / ".lock"
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield

def _records(archive):
    for directory in ("runs", "lead-inbox", "sub-requests"):
        archive._path(directory)
    runs = {p.parent.name: archive._read(p) for p in archive.hq.glob("runs/*/status.json")
            if not p.parent.is_symlink()}
    requests = {p.stem: archive._read(p) for p in archive.hq.glob("lead-inbox/leadreq-*.json")
                if "." not in p.stem}
    receipts = {key: archive._read(archive.hq / "lead-inbox" / f"{key}.done.json") for key in requests}
    subs = {p: archive._read(p) for p in archive.hq.glob("sub-requests/subreq-*.json")}
    return runs, requests, receipts, subs

def _verified_closure(eligible, links):
    """Replay only justified removals and reject incomplete traversal."""
    if not 128 <= len(links) <= 32768 or not eligible:
        return None
    # Only candidates on non-self links can be removed. Keep every edge in
    # its original position so the witness cannot refer to a filtered index.
    ids = {}
    mixed = False
    for a, b in links:
        if a == b:
            continue
        left, right = a in eligible, b in eligible
        if left:
            ids.setdefault(a, len(ids))
        if right:
            ids.setdefault(b, len(ids))
        if len(ids) > 16384:
            return None
        mixed |= left != right
    if not mixed:
        return eligible
    count = len(ids)
    pairs = [[ids.get(a, count), ids.get(b, count)] for a, b in links]
    try:
        from support.native_probe_transport import NativeProbe
        reply = NativeProbe.request("--completion-probe", "hq-archive-closure",
                                    {"count": count, "links": pairs})
    except (ImportError, OSError, ValueError, RuntimeError):
        return None
    if type(reply) is not dict or set(reply) != {"edges"}:
        return None
    edges = reply["edges"]
    if type(edges) is not list or len(edges) > count:
        return None
    remaining = set(range(count))
    for index in edges:
        if type(index) is not int or not 0 <= index < len(pairs):
            return None
        a, b = pairs[index]
        if (a in remaining) == (b in remaining):
            return None
        remaining.difference_update((a, b))
    if any((a in remaining) != (b in remaining) for a, b in pairs):
        return None
    return eligible.difference(key for key, index in ids.items() if index not in remaining)


def _closed_groups(archive):
    runs, requests, receipts, subs = _records(archive)
    eligible = {key for key, row in runs.items() if row.get("runId") == key and archive._run_closed(row)}
    eligible.update(key for key, row in receipts.items()
                    if row.get("id") == key and row.get("state") in {"done", "failed"}
                    and archive._old(row.get("doneAt"))
                    and (requests[key].get("source") == "direct" or
                         (archive.hq / "lead-inbox" / f".{key}.reported").is_file()))
    links = []
    for key, row in {**runs, **requests}.items():
        links.extend((key, row[field]) for field in ("inboxId", "continuedBy", "previousRunId", "previousLeadRequestId", "parentHqRunId", "parentRunId")
                     if isinstance(row.get(field), str) and row[field])
    for path, row in subs.items():
        key = path.name.split(".")[0]
        if (path.name.endswith(".processed.json") and row.get("runId") in runs
                and not (path.parent / f"{key}.json").exists()
                and not (path.parent / f"{key}.waiting.json").exists()):
            eligible.add(key)
        links.extend((key, row[field]) for field in ("runId", "inboxId", "previousRunId", "parentRunId", "parentHqRunId")
                     if isinstance(row.get(field), str) and row[field])
    # Settlement propagates across every request/run continuation. Missing
    # or nonterminal evidence protects the entire connected component.
    # Most graphs settle quickly. Pay transport costs only for deeper chains.
    passes = 0
    while True:
        before = len(eligible)
        for left, right in links:
            if (left in eligible) != (right in eligible):
                eligible.discard(left)
                eligible.discard(right)
        if len(eligible) == before:
            break
        passes += 1
        if passes == 2:
            closed = _verified_closure(eligible, links)
            if closed is not None:
                eligible = closed
                break
    return eligible, runs, requests, receipts, subs

def _entry(archive, path, key, title, state, timestamp):
    relative = path.relative_to(archive.hq).as_posix()
    destination = f"archive/{archive._date(timestamp):%Y-%m}/{relative}"
    files = list(path.rglob("*")) if path.is_dir() else [path]
    if path.is_symlink() or any(file.is_symlink() for file in files):
        raise ValueError(f"symlink in archive candidate {relative}")
    return {"id": key, "title": title or key, "state": state, "timestamp": timestamp,
            "source": relative, "path": destination,
            "bytes": sum(file.stat().st_size for file in files if file.is_file()),
            "files": sum(file.is_file() for file in files)}

def _lead_inventory(archive, keys):
    """Batch literal request names, checking the entire selection before using it."""
    if not 64 <= len(keys) <= 16384 or any(
            not key.startswith("leadreq-") or any(char in key for char in ".*?[]") for key in keys):
        return None
    folder = archive._path("lead-inbox")
    prefixes = ("leadreq-", ".leadreq-")
    try:
        from support.native_probe_transport import NativeProbe
        reply = NativeProbe.request("--workflow-query-probe", "path-inventory", {
            "root": str(folder), "recursive": False, "exclude": [],
            "patterns": [prefix + "*" for prefix in prefixes],
        })
    except (ImportError, OSError, ValueError, RuntimeError):
        return None
    if (type(reply) is not dict or set(reply) != {"count", "paths"}
            or type(reply["count"]) is not int or type(reply["paths"]) is not list
            or reply["count"] != len(reply["paths"]) or not 0 < reply["count"] <= 32768):
        return None
    # A prefix alone is not an assignment. Each attachment starts with the
    # exact key followed by a dot, optionally preceded by one hidden-file dot.
    pending = {}
    previous = ""
    for name in reply["paths"]:
        if (type(name) is not str or name <= previous or not name.startswith(prefixes)
                or "/" in name or "\0" in name):
            return None
        previous = name
        key, dot, _ = name.removeprefix(".").partition(".")
        pending[name] = key if dot and key in keys else None

    # The archive can move files. Independently check for omitted or stale
    # names and keep the original two glob passes' order for symlink checks.
    groups = {key: ([], []) for key in keys}
    archive._path("lead-inbox")
    try:
        with os.scandir(folder) as entries:
            for index, entry in enumerate(entries):
                if index >= 32768:
                    return None
                name = entry.name
                if not name.startswith(prefixes):
                    continue
                if name not in pending:
                    return None
                key = pending.pop(name)
                if key is not None:
                    groups[key][name.startswith(".")].append(folder / name)
    except OSError:
        return None
    if pending:
        return None
    return {key: visible + hidden for key, (visible, hidden) in groups.items()}


def _preview(archive):
    eligible, runs, requests, receipts, subs = _closed_groups(archive)
    leads = _lead_inventory(archive, eligible.intersection(requests).difference(runs))
    sub_paths = {}
    for path in subs:
        key = path.name.partition(".")[0]
        if key in eligible and key not in runs and key not in requests:
            sub_paths.setdefault(key, []).append(path)
    result = []
    for key in sorted(eligible):
        if key in runs:
            row = runs[key]
            result.append(_entry(archive, archive.hq / "runs" / key, key, row.get("title"), row["state"], row["finishedAt"]))
        elif key in requests:
            row = receipts[key]
            paths = (leads[key] if leads is not None else
                     list(archive.hq.glob(f"lead-inbox/{key}.*")) + list(archive.hq.glob(f"lead-inbox/.{key}.*")))
            result.extend(_entry(archive, path, key, requests[key].get("title"), row["state"], row["doneAt"])
                          for path in paths)
        else:
            for path in sub_paths.get(key, ()):
                sub = subs[path]
                if sub.get("runId") in runs:
                    row = runs[sub["runId"]]
                    result.append(_entry(archive, path, key, row.get("title"), row["state"], row["finishedAt"]))
    return sorted(result, key=lambda row: row["source"])

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=HQArchive.__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("action", choices=("preview", "apply", "restore"))
    args = parser.parse_args()
    archive = HQArchive(args.project / ".moru/hq", args.days)
    if args.action == "restore":
        archive.restore()
    else:
        plan = archive.preview()
        print(json.dumps({"entries": plan, "files": sum(row["files"] for row in plan),
                          "bytes": sum(row["bytes"] for row in plan)}, ensure_ascii=False), flush=True)
        if args.action == "apply":
            archive.apply(plan)
