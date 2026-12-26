"""Owner: HQ history archive; allowed imports: standard library and isolated native probe.
Forbidden imports: dispatcher, runtime execution; callers/tests: archive CLI, test_agent_hq_archive.
Verification: preview, round trip and protected continuation tests.
"""

import argparse
import fcntl
import json
import os
import re
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MAX_UTC = datetime.max.replace(tzinfo=timezone.utc)
_ARCHIVE_CLI_FLAGS = ("--help", "--project", "--days")
_NEG_NUM_RE = re.compile(r"^-\d+$|^-\d*\.\d+$")


def _same_json(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_archive_policy(operation, payload, fallback):
    try:
        from support.native_probe_transport import NativeProbe
        if not NativeProbe.available():
            return fallback
        reply = NativeProbe.request("--completion-probe", operation, payload)
    except (ImportError, OSError, ValueError, RuntimeError):
        return fallback
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _datetime_to_epoch_us(dt):
    delta = dt.astimezone(timezone.utc) - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def _is_safe_rel_path(path):
    return (type(path) is str and bool(path) and not path.startswith("/")
            and "\0" not in path and "\\" not in path
            and all(seg and seg not in (".", "..") for seg in path.split("/")))


def validate_hq_archive_cli_args(argv):
    """Fail-closed CLI argument classification mirroring argparse for agent_hq_archive."""
    def _res(status, *, action=None, project=None, days=7, exit_code=0, error_kind=None, error_detail=None):
        return {
            "status": status, "action": action, "project": project, "days": days,
            "exit_code": exit_code, "error_kind": error_kind, "error_detail": error_detail,
        }

    def _ref():
        project = action = None
        days = 7
        extras = []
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
                opt_name, sep, inline = tok.partition("=")
                matched = next((f for f in _ARCHIVE_CLI_FLAGS if len(opt_name) >= 3 and f.startswith(opt_name)), None)
                if matched == "--help":
                    return (_res("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
                            if sep else _res("help"))
                if matched is not None:
                    if sep:
                        val = inline
                    elif idx < len(argv) and (not argv[idx].startswith("-") or argv[idx] == "-" or bool(_NEG_NUM_RE.match(argv[idx]))):
                        val = argv[idx]
                        idx += 1
                    else:
                        return _res("error", exit_code=2, error_kind="expected_argument", error_detail=matched)
                    if matched == "--project":
                        project = val
                    else:
                        try:
                            days = int(val.strip())
                        except ValueError:
                            return _res("error", exit_code=2, error_kind="invalid_int", error_detail=val)
                    continue
                if tok.startswith("-") and tok != "-":
                    extras.append(tok)
                    continue
            if action is None:
                action = tok
            else:
                extras.append(tok)
        if project is None and action is None:
            return _res("error", exit_code=2, error_kind="missing_required", error_detail="--project, action")
        if project is None:
            return _res("error", exit_code=2, error_kind="missing_required", error_detail="--project")
        if action is None:
            return _res("error", exit_code=2, error_kind="missing_required", error_detail="action")
        if action not in ("preview", "apply", "restore"):
            return _res("error", exit_code=2, error_kind="invalid_action", error_detail=action)
        if extras:
            return _res("error", exit_code=2, error_kind="unrecognized_arguments", error_detail=" ".join(extras))
        if days < 1:
            return _res("error", exit_code=2, error_kind="invalid_days", error_detail="retention days must be positive")
        return _res("ok", action=action, project=project, days=days)

    fallback = _ref()
    if not isinstance(argv, list) or not all(type(item) is str for item in argv):
        return fallback
    return _exact_archive_policy("hq-archive-cli-validate", {"argv": list(argv)}, fallback)


def classify_hq_archive_eligibility(
    kind, key, row, *, cutoff=None, request_source=None, reported_marker_present=False,
    filename="", run_present=False, live_request_exists=False, waiting_request_exists=False,
):
    """Fail-closed record settlement and retention classification matching HQArchive."""
    cutoff_us = _datetime_to_epoch_us(cutoff) if isinstance(cutoff, datetime) else None
    month = None
    if kind == "run":
        dt = HQArchive._date(row.get("finishedAt"))
        valid_ts = dt.tzinfo is not None and dt != _MAX_UTC
        month = f"{dt:%Y-%m}" if valid_ts else None
        if row.get("runId") != key:
            reason = "run_id_mismatch"
        elif row.get("state") not in {"done", "failed", "stopped"}:
            reason = "active_or_unknown_state"
        elif not valid_ts or cutoff is None or dt >= cutoff:
            reason = "missing_or_unexpired_timestamp"
        elif row.get("sessionClosed") is not True and row.get("sessionId"):
            reason = "open_session"
        else:
            reason = None
        payload = {"kind": kind, "key": key, "row": row, "cutoff_epoch_us": cutoff_us}
    elif kind == "lead_receipt":
        dt = HQArchive._date(row.get("doneAt"))
        valid_ts = dt.tzinfo is not None and dt != _MAX_UTC
        month = f"{dt:%Y-%m}" if valid_ts else None
        if row.get("id") != key:
            reason = "receipt_id_mismatch"
        elif row.get("state") not in {"done", "failed"}:
            reason = "active_or_unknown_state"
        elif not valid_ts or cutoff is None or dt >= cutoff:
            reason = "missing_or_unexpired_timestamp"
        elif request_source != "direct" and not reported_marker_present:
            reason = "unreported_leader_result"
        else:
            reason = None
        payload = {
            "kind": kind, "key": key, "row": row, "cutoff_epoch_us": cutoff_us,
            "request_source": request_source, "reported_marker_present": bool(reported_marker_present),
        }
    else:
        if not str(filename).endswith(".processed.json"):
            reason = "not_processed"
        elif not run_present:
            reason = "missing_run"
        elif live_request_exists or waiting_request_exists:
            reason = "active_sub_request_file"
        else:
            reason = None
        payload = {
            "kind": kind, "key": key, "row": row, "filename": filename, "run_present": bool(run_present),
            "live_request_exists": bool(live_request_exists), "waiting_request_exists": bool(waiting_request_exists),
        }
    fallback = {"eligible": reason is None, "reason": reason, "archive_month": month}
    return _exact_archive_policy("hq-archive-classify-eligibility", payload, fallback)


def plan_hq_archive_index_apply(entries, preview, *, preview_matches=True, any_destination_exists=False):
    """Fail-closed archive index merge and conflict policy."""
    if not preview_matches:
        fallback = {"allow_apply": False, "reason": "candidates_changed", "merged_entries": []}
    elif any_destination_exists:
        fallback = {"allow_apply": False, "reason": "destination_exists", "merged_entries": []}
    else:
        by_source = {}
        reason = None
        for row in entries:
            if not isinstance(row, dict) or not _is_safe_rel_path(row.get("source")) or not _is_safe_rel_path(row.get("path")):
                reason = "unsafe_entry_path"
                break
            by_source[row["source"]] = row
        if reason is None:
            for row in preview:
                if not isinstance(row, dict) or not _is_safe_rel_path(row.get("source")) or not _is_safe_rel_path(row.get("path")):
                    reason = "unsafe_entry_path"
                    break
                previous = by_source.get(row["source"])
                if previous and previous["path"] != row["path"]:
                    reason = "destination_changed"
                    break
                by_source[row["source"]] = row
        fallback = ({"allow_apply": True, "reason": None, "merged_entries": list(by_source.values())}
                    if reason is None else {"allow_apply": False, "reason": reason, "merged_entries": []})
    return _exact_archive_policy("hq-archive-index-plan", {
        "mode": "merge_apply", "entries": entries, "preview": preview,
        "preview_matches": bool(preview_matches), "any_destination_exists": bool(any_destination_exists),
    }, fallback)


def resolve_hq_archive_path(relative, entries, *, live_exists=False):
    """Fail-closed archive path resolution and traversal guard."""
    if not _is_safe_rel_path(relative):
        fallback = {"valid": False, "resolved": None, "from_archive": False, "reason": "unsafe_archive_path"}
    elif live_exists:
        fallback = {"valid": True, "resolved": relative, "from_archive": False, "reason": None}
    else:
        fallback = {"valid": True, "resolved": relative, "from_archive": False, "reason": None}
        for entry in entries:
            if not isinstance(entry, dict) or not _is_safe_rel_path(entry.get("source")) or not _is_safe_rel_path(entry.get("path")):
                fallback = {"valid": False, "resolved": None, "from_archive": False, "reason": "invalid_index_entry"}
                break
            source = entry["source"]
            if relative == source or relative.startswith(source + "/"):
                mapped = entry["path"] + relative[len(source):]
                fallback = ({"valid": True, "resolved": mapped, "from_archive": True, "reason": None}
                            if _is_safe_rel_path(mapped)
                            else {"valid": False, "resolved": None, "from_archive": False, "reason": "unsafe_archive_path"})
                break
    return _exact_archive_policy("hq-archive-index-plan", {
        "mode": "resolve_path", "relative": relative, "live_exists": bool(live_exists), "entries": entries,
    }, fallback)


def project_hq_archive_report(plan):
    """Fail-closed sorted preview/apply JSON summary projection."""
    ordered = sorted(plan, key=lambda row: row["source"])
    fallback = {"entries": ordered, "files": sum(row["files"] for row in ordered),
                "bytes": sum(row["bytes"] for row in ordered)}
    return _exact_archive_policy("hq-archive-project-report", {"entries": list(plan)}, fallback)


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
        decision = resolve_hq_archive_path(relative, self._index(), live_exists=False)
        if not decision["valid"]:
            raise ValueError("unsafe archive path")
        return self._path(decision["resolved"]) if decision["from_archive"] else live

    def apply(self, preview):
        with _mutation(self):
            self._apply(preview)

    def _apply(self, preview):
        if preview != self.preview():
            plan_hq_archive_index_apply([], [], preview_matches=False, any_destination_exists=False)
            raise ValueError("HQ archive candidates changed; preview again")
        entries = self._index()
        dest_exists = any(self._path(row["path"]).exists() for row in preview)
        decision = plan_hq_archive_index_apply(
            entries, preview, preview_matches=True, any_destination_exists=dest_exists,
        )
        if decision["reason"] == "destination_exists":
            raise FileExistsError("archive destination already exists")
        if decision["reason"] == "destination_changed":
            raise ValueError("archive destination changed; restore before retrying")
        if not decision["allow_apply"]:
            raise ValueError("invalid HQ archive index")
        self._write_index(decision["merged_entries"])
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


_SUBREQUEST_LINKS = ("runId", "inboxId", "previousRunId", "parentRunId", "parentHqRunId")


def _subrequest_links(subs):
    if not 2 <= len(subs) <= 4096:
        for path, row in subs.items():
            key = path.name.partition(".")[0]
            for field in _SUBREQUEST_LINKS:
                if isinstance(row.get(field), str) and row[field]:
                    yield key, row[field]
        return
    # Keep identifiers local. Every edge, including repeated targets, must
    # retain its original position for the later exclusion witness.
    records = [(path.name.partition(".")[0], row) for path, row in subs.items()]
    flags = [{field: isinstance(row.get(field), str) and bool(row[field])
              for field in _SUBREQUEST_LINKS} for _, row in records]
    expected = [[i, field] for i, fields in enumerate(flags) for field, present in fields.items() if present]
    plan = _exact_archive_policy("hq-archive-subrequest-links", {"rows": flags}, {"edges": expected})
    for index, field in plan["edges"]:
        key, row = records[index]
        yield key, row[field]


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
    links.extend(_subrequest_links(subs))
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


def _subrequest_groups(subs, eligible, runs, requests):
    if not subs:
        return {}
    paths = list(subs)
    groups = {}
    visible, shadowed = set(), set()
    for index, path in enumerate(paths):
        key = path.name.partition(".")[0]
        if key not in eligible:
            continue
        visible.add(key)
        if key in runs or key in requests:
            shadowed.add(key)
        else:
            groups.setdefault(key, []).append(index)
    if len(paths) <= 4096:
        groups = _exact_archive_policy("hq-archive-subrequest-groups", {
            "names": [path.name for path in paths],
            "eligible": sorted(visible), "shadowed": sorted(shadowed),
        }, {"groups": groups})["groups"]
    return {key: [paths[i] for i in indices] for key, indices in groups.items()}


def _preview(archive):
    eligible, runs, requests, receipts, subs = _closed_groups(archive)
    leads = _lead_inventory(archive, eligible.intersection(requests).difference(runs))
    sub_paths = _subrequest_groups(subs, eligible, runs, requests)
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

def main(argv=None):
    raw = sys.argv[1:] if argv is None else argv
    if isinstance(raw, list) and all(type(arg) is str for arg in raw):
        validate_hq_archive_cli_args(raw)
    parser = argparse.ArgumentParser(description=HQArchive.__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("action", choices=("preview", "apply", "restore"))
    args = parser.parse_args(argv)
    archive = HQArchive(args.project / ".moru/hq", args.days)
    if args.action == "restore":
        archive.restore()
    else:
        plan = archive.preview()
        print(json.dumps(project_hq_archive_report(plan), ensure_ascii=False), flush=True)
        if args.action == "apply":
            archive.apply(plan)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
