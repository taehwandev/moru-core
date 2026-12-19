"""Native source-status transport; preserve caller-owned cache and exceptions.

Owner: NativeMemoryStatus. Allowed: stdlib/NativeMemory/NativeProbe.
Forbidden: hashing/ranking/store writes/providers. Caller: project-memory status.
Verification: test_native_memory_status, test_native_memory_status_batch and transported probes.
"""
from pathlib import Path
import unicodedata

from support.native_memory import NativeMemory
from support.native_probe_transport import NativeProbe


def _source_groups(pairs, blobs):
    groups, pending, probes = [], set(), 0
    for record, _ in pairs:
        files = record.get("source_files", [])
        if type(files) is list and not files:
            groups.append(files)
            continue
        if not NativeMemoryStatus._files(files):
            break
        fresh = {f["path"] for f in files if f["path"] not in blobs} - pending
        # Four 2-second Git reads fit the existing 10-second transport.
        if len(pending) + len(fresh) > 4:
            break
        # Repeated paths still need independent comparisons.
        if fresh:
            probes += 1
        pending.update(fresh)
        groups.append(files)
    return groups if probes >= 2 else []


class NativeMemoryStatus:
    @staticmethod
    def attach_sources(project, pairs, status, trusted):
        """Batch up to four CLI rows, retaining the positions of plain records."""
        output, blobs = [], {}
        while len(output) < len(pairs):
            start = len(output)
            groups = _source_groups(pairs[start:start + 4], blobs) if trusted else []
            batch = None
            if len(groups) > 1:
                batch = NativeMemoryStatus._request(project, [files for files in groups if files], blobs)
                # A legacy probe can still handle individual rows.
                if batch is None:
                    trusted = False
            evidence_rows = iter(batch) if batch is not None else None
            for offset in range(len(groups) or 1):
                record, previous = pairs[start + offset]
                if evidence_rows is None:
                    evidence = status(project, record, blobs)
                else:
                    evidence = next(evidence_rows) if groups[offset] else {}
                output.append({**record, **previous, **evidence})
        return output

    @staticmethod
    def _files(files):
        return (type(files) is list and 1 <= len(files) <= 4
                and all(type(f) is dict and set(f) == {"path", "blob"}
                        and type(f["path"]) is str and type(f["blob"]) is str for f in files))

    @staticmethod
    def evaluate(project, files, blobs):
        if (type(blobs) is not dict or any(type(key) is not str for key in blobs)
                or not NativeMemoryStatus._files(files)):
            return None
        return NativeMemoryStatus._request(project, [files], blobs)

    @staticmethod
    def _request(project, groups, blobs):
        if type(project) is not type(Path()):
            return None
        files = [f for group in groups for f in group]
        paths = {f["path"] for f in files}
        cached = {path: blobs[path] for path in paths if path in blobs}
        # A cache-only record needs no process or filesystem admission. Keep
        # the existing in-process loop instead of adding a native round trip.
        if len(cached) == len(paths):
            return None
        if any(type(value) is not str for value in cached.values()):
            return None
        try:
            if not NativeMemory._source_profile():
                return None
            root = project.resolve()
            # A symlinked/relative project can resolve differently between
            # source-loop iterations. Preserve that admission in the caller.
            if root != project:
                return None
            payload = {"unicode":unicodedata.unidata_version,"root":str(root),
                       "files":files,"blobs":cached,"stdin_eof":True,"encoding":"utf-8"}
            if len(groups) > 1:
                payload["sizes"] = list(map(len, groups))
            result = NativeProbe.request("--memory-probe", "source-status", payload)
        except (OSError, ValueError, RuntimeError):
            return None
        if type(result) is not dict or set(result) not in ({"blobs", "result"}, {"blobs", "decode_error"}):
            return None
        added = result["blobs"]
        pending = list(dict.fromkeys(f["path"] for f in files if f["path"] not in cached))
        if (type(added) is not dict or not set(added) <= paths - set(cached)
                or list(added) != pending[:len(added)]
                or any(type(v) is not str or (v and (len(v) not in (40,64)
                       or any(c not in "0123456789abcdef" for c in v))) for v in added.values())):
            return None
        if "decode_error" in result:
            raw = result["decode_error"]
            if (len(added) == len(pending) or type(raw) is not list
                    or not all(type(b) is int and 0 <= b <= 255 for b in raw)):
                return None
            try:
                bytes(raw).decode("utf-8")
            except UnicodeDecodeError as error:
                blobs.update(added)
                raise error
            return None
        status = result["result"]
        if len(groups) > 1 and status is None and len(added) == len(pending):
            return None  # A partial result must leave at least one pending read.
        if status is not None:
            rows = [status] if len(groups) == 1 else status
            if (len(added) != len(pending) or type(rows) is not list or len(rows) != len(groups)
                    or any(not NativeMemoryStatus._valid(row, group, cached, added)
                           for row, group in zip(rows, groups))):
                return None
        blobs.update(added)
        return status

    @staticmethod
    def _valid(status, group, cached, added):
        if type(status) is not dict:
            return False
        unverified = []
        changed = False
        for file in group:
            path = file["path"]
            actual = cached.get(path, added.get(path))
            if not actual or actual != file["blob"]:
                unverified.append(path)
                changed = changed or bool(actual)
        if not unverified:
            return status == {"source_status": "unchanged"}
        state = "changed" if changed else "unavailable"
        return status == {"source_status": state, "unverified_sources": unverified,
                          "warning": f"Source evidence {state} — verify before use"}
