"""Native source-status transport; preserve caller-owned cache and exceptions.

Owner: NativeMemoryStatus. Allowed: stdlib/NativeMemory/NativeProbe.
Forbidden: hashing/ranking/store writes/providers. Caller: project-memory status.
Verification: test_native_memory_status, test_native_memory_status_batch and transported probes.
"""
from itertools import islice
import json
import re
from pathlib import Path
import unicodedata

from support.native_memory import NativeMemory
from support.native_probe_transport import NativeProbe


def _source_groups(pairs, blobs, *, budgeted=False, cli=False):
    groups, pending, probes = [], set(), 0
    first_uncached = False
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
            if not groups:
                first_uncached = True
            probes += 1
        pending.update(fresh)
        groups.append(files)
    # The first lookup can also compare other expectations for the same
    # files. Identical CLI groups keep the ordinary single-record request.
    if cli and first_uncached and any(group != groups[0] for group in groups[1:]):
        return groups
    # A single uncached lookup already requires a status request. Reuse
    # that trip for the budget, even if all later rows share the same file.
    return groups if probes >= 2 or (budgeted and first_uncached) else []


def _cli_groups(pairs, start, blobs):
    # Only the first four groups may introduce paths. Use the remaining
    # file budget for independent expectations on those same resolutions.
    positions, paths, seen = [], set(), set()
    remaining = 16
    for index in range(start, len(pairs)):
        files = pairs[index][0].get("source_files", [])
        if type(files) is list and not files:
            if index == start:
                break
            continue
        if not NativeMemoryStatus._files(files) or len(files) > remaining:
            break
        remaining -= len(files)  # Bound lookahead even for cache-only repeats.
        key = _expectation(files)
        if len(positions) < 4:
            paths.update(f["path"] for f in files)
        elif any(f["path"] not in paths for f in files):
            break
        elif key in seen:
            continue
        seen.add(key)
        positions.append(index)
        if not remaining:
            break
    groups = _source_groups((pairs[i] for i in positions), blobs, cli=True) if len(positions) > 1 else []
    return positions[:len(groups)], groups


def _expectation(files):
    return tuple((file["path"], file["blob"]) for file in files)


def _verified_status(verified, files):
    if not verified or not NativeMemoryStatus._files(files):
        return None
    prior = verified.get(_expectation(files))
    if prior is not None and "unverified_sources" in prior:
        return dict(prior, unverified_sources=prior["unverified_sources"].copy())
    return prior


_SNAPSHOT = re.compile(r"[0-9a-f]{64}")


def filter_analysis_snapshots(candidates, projected, inputs):
    """Trim ungrouped candidates and matching output rows before source checks."""
    original = candidates, projected
    if (type(inputs) is not str or not _SNAPSHOT.fullmatch(inputs) or type(candidates) is not list
            or not 1 < len(candidates) <= 512
            or (projected is not None and (type(projected) is not list or len(projected) != len(candidates)))
            or not NativeMemory._ordinary(candidates)):
        return original
    snapshots = []
    for row in candidates:
        binding = row.get("analysis") if type(row) is dict else None
        digest = binding.get("inputs") if type(binding) is dict else None
        if type(digest) is not str or not _SNAPSHOT.fullmatch(digest):
            return original
        snapshots.append(digest)
    if all(digest == inputs for digest in snapshots):
        return original
    reply = NativeProbe.request("--completion-probe", "memory-analysis-freshness", {
        "current": inputs, "snapshots": snapshots,
    })
    if type(reply) is not dict or reply.keys() != {"positions"}:
        return original
    positions = reply["positions"]
    if (type(positions) is not list or any(type(i) is not int for i in positions)
            or positions != [i for i, digest in enumerate(snapshots) if digest == inputs]):
        return original
    rows = None if projected is None else [projected[i] for i in positions]
    return [candidates[i] for i in positions], rows


def analysis_charge(size, used, limit):
    charge = size + (2 if used > 2 else 0)
    return None if used + charge > limit else charge


def fresh_analysis(project, candidates, inputs, status, budget, projected, *, resume=None):
    """Never hash past the earliest possible result cutoff, even for oversized rows."""
    blobs = {}
    if (not budget or type(inputs) is not str or type(candidates) is not list
            or not NativeMemory._ordinary(candidates)
            or any(type(row) is not dict or type(row.get("analysis")) is not dict
                   or type(row["analysis"].get("inputs")) is not str for row in candidates)):
        for index, record in enumerate(candidates):
            if record["analysis"]["inputs"] != inputs or status(project, record, blobs).get("source_status") != "unchanged":
                continue
            yield record, index, None
        return
    current = ((row, i) for i, row in enumerate(candidates) if row["analysis"]["inputs"] == inputs)
    while True:
        slots, used, limit = budget() if budget else (1, 2, None)
        bounded = type(limit) is int and 2 <= used <= limit and slots > 0
        width = 4 if bounded else max(1, min(4, slots))
        rows = list(islice(current, width))
        if not rows:
            return
        groups = _source_groups(rows, blobs, budgeted=bounded) if bounded or len(rows) > 1 else []
        flags = plan = None
        if groups and all(groups):
            if bounded:
                plan = {"slots": slots, "used": used, "limit": limit,
                        "lengths": [projected[i]["size"] for _, i in rows[:len(groups)]]}
            flags = NativeMemoryStatus._request(project, groups, blobs, unchanged_only=True, budget=plan)
            if flags is None:
                budget = None
        for offset, (record, index) in enumerate(rows):
            if flags is not None and plan and offset < len(flags):
                if flags[offset]:
                    yield record, index, flags[offset]
                continue
            if flags is None and plan and resume is not None and offset < len(groups):
                unchanged = resume(project, groups[offset], blobs).get("source_status") == "unchanged"
            else:
                unchanged = (flags[offset] if flags is not None and offset < len(flags)
                             else status(project, record, blobs).get("source_status") == "unchanged")
            if unchanged:
                yield record, index, None


def _prepared_window(project, rows, bases, slots, remaining, blobs):
    # A warning can displace a line. Look ahead within one four-path
    # request, but never launch a probe for an entirely cached window.
    groups = _source_groups(zip(rows, bases), blobs, budgeted=True)
    if not groups or not any(f["path"] not in blobs for group in groups[:slots] for f in group):
        return None
    plan = (bases[:len(groups)], remaining, slots)
    return NativeMemoryStatus._request(project, groups, blobs, context=plan)


class NativeMemoryStatus:
    @staticmethod
    def context(project, rows, bases, slots, remaining, blobs):
        start, lines = 0, []
        while start < len(bases) and slots > 0 and remaining > 0:
            if len(bases[start]) > remaining:
                start += 1
                continue
            batch = _prepared_window(project, rows[start:start+4], bases[start:start+4], slots, remaining, blobs)
            if batch is None:
                break
            consumed, rendered = batch
            start += consumed
            slots -= len(rendered)
            remaining -= sum(len(line)-2 for line in rendered)
            lines.extend(rendered)
        return start, lines

    @staticmethod
    def attach_sources(project, pairs, status, trusted):
        """Bind source evidence to original CLI positions, including repeated paths."""
        output, blobs, pending, verified = [], {}, {}, {}
        for index, (record, previous) in enumerate(pairs):
            evidence = _verified_status(verified, record.get("source_files")) if trusted and index not in pending else None
            if trusted and not pending and evidence is None:
                positions, groups = _cli_groups(pairs, index, blobs)
                if groups:
                    batch = NativeMemoryStatus._request(project, groups, blobs)
                    if batch is None:
                        trusted = False
                    else:
                        pending = dict(zip(positions, batch))
                        # Only reuse the last validated window within this recall.
                        # Its resolved blobs cannot change in the per-call cache.
                        verified = {_expectation(g):s for g,s in zip(groups,batch)}
            # A gap inside a verified window is an ordinary unsourced row.
            if evidence is None:
                evidence = pending.pop(index, {}) if pending else status(project, record, blobs)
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
    def _request(project, groups, blobs, *, unchanged_only=False, budget=None, context=None):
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
            if context is not None:
                bases, remaining, slots = context
                payload["context"] = {"lengths": list(map(len, bases)), "remaining": remaining}
                if slots < len(groups):
                    payload["context"]["slots"] = slots
            if unchanged_only:
                payload["unchanged_only"] = True
            if budget is not None:
                payload["budget"] = budget
            result = NativeProbe.request("--memory-probe", "source-status", payload)
        except (OSError, ValueError, RuntimeError):
            return None
        if context is not None:
            return _context_reply(result, groups, cached, blobs, *context)
        return _decode(result, files, groups, cached, blobs, unchanged_only, budget)

    @staticmethod
    def _valid(status, group, cached, added, unchanged_only):
        if type(status) is not (bool if unchanged_only else dict):
            return False
        unverified = []
        changed = False
        for file in group:
            path = file["path"]
            actual = cached.get(path, added.get(path))
            if not actual or actual != file["blob"]:
                unverified.append(path)
                changed = changed or bool(actual)
        if unchanged_only:
            return status == (not unverified)
        if not unverified:
            return status == {"source_status": "unchanged"}
        state = "changed" if changed else "unavailable"
        return status == {"source_status": state, "unverified_sources": unverified,
                          "warning": f"Source evidence {state} — verify before use"}


def _context_reply(reply, groups, cached, blobs, bases, remaining, slots):
    if (type(reply) is not dict or set(reply) not in ({"blobs", "result"}, {"blobs", "result", "decode_error"})
            or type(reply["result"]) is not list or len(reply["result"]) > len(groups)):
        return None
    statuses = reply["result"]
    lines, pending = [], {}
    for index, (base, group) in enumerate(zip(bases, groups)):
        if len(lines) == slots:
            if len(statuses) != index:
                return None
            break
        if len(base) > remaining:
            if index >= len(statuses) or statuses[index] is not None:
                return None
            continue
        completed = len(pending)
        pending.update((f["path"], None) for f in group if f["path"] not in cached)
        if index == len(statuses):
            # Only an interrupted read may report a partial prefix of hashes.
            if (not _valid_added(reply["blobs"], list(pending))
                    or not completed <= len(reply["blobs"]) < len(pending)):
                return None
            if "decode_error" in reply:
                return _decode_error(reply["decode_error"], blobs, reply["blobs"])
            blobs.update(reply["blobs"])
            return None
        status = statuses[index]
        if group:
            if (type(reply["blobs"]) is not dict
                    or not NativeMemoryStatus._valid(status, group, cached, reply["blobs"], False)
                    or list(status) != [k for k in ("source_status", "unverified_sources", "warning") if k in status]):
                return None
            base = base[:-1] + ", " + json.dumps(status, ensure_ascii=False)[1:]
        elif status != {}:
            return None
        if len(base) <= remaining:
            lines.append("- " + base)
            remaining -= len(base)
    if ("decode_error" in reply or not _valid_added(reply["blobs"], list(pending))
            or len(reply["blobs"]) != len(pending)):
        return None
    blobs.update(reply["blobs"])
    return len(statuses), lines


def _valid_added(added, pending):
    return (type(added) is dict and list(added) == pending[:len(added)]
            and all(type(v) is str and (not v or (len(v) in (40, 64)
                    and all(c in "0123456789abcdef" for c in v))) for v in added.values()))


def _decode_error(raw, blobs, added):
    if type(raw) is not list or not all(type(b) is int and 0 <= b <= 255 for b in raw):
        return None
    try:
        bytes(raw).decode("utf-8")
    except UnicodeDecodeError as error:
        blobs.update(added)
        raise error
    return None


def _decode(result, files, groups, cached, blobs, unchanged_only, budget):
    if type(result) is not dict or set(result) not in ({"blobs", "result"}, {"blobs", "decode_error"}):
        return None
    added = result["blobs"]
    pending = list(dict.fromkeys(f["path"] for f in files if f["path"] not in cached))
    if not _valid_added(added, pending):
        return None
    if budget and result.get("result") is None and not _valid_charges(None, groups, cached, added, budget):
        return None
    if "decode_error" in result:
        if len(added) == len(pending):
            return None
        return _decode_error(result["decode_error"], blobs, added)
    status = result["result"]
    if len(groups) > 1 and status is None and len(added) == len(pending):
        return None  # A partial result must leave at least one pending read.
    if status is not None and budget is not None:
        if not _valid_charges(status, groups, cached, added, budget):
            return None
    elif status is not None:
        rows = [status] if len(groups) == 1 else status
        if (len(added) != len(pending) or type(rows) is not list or len(rows) != len(groups)
                or any(not NativeMemoryStatus._valid(row, group, cached, added, unchanged_only)
                       for row, group in zip(rows, groups))):
            return None
    blobs.update(added)
    return status


def _valid_charges(charges, groups, cached, added, budget):
    """Bind the cutoff to the exact prefix of hashes before changing the cache."""
    interrupted = charges is None
    if interrupted:
        charges = [None] * len(groups)
    if type(charges) is not list or len(charges) > len(groups):
        return False
    slots, used = budget["slots"], budget["used"]
    seen = set()
    for charge, group, size in zip(charges, groups, budget["lengths"]):
        if not slots or (not interrupted and type(charge) is not int):
            return False
        seen.update(f["path"] for f in group if f["path"] not in cached)
        if not seen <= added.keys():
            return interrupted
        fresh = NativeMemoryStatus._valid(True, group, cached, added, True)
        expected = analysis_charge(size, used, budget["limit"]) if fresh else None
        if not interrupted and charge != (expected or 0):
            return False
        if expected:
            slots -= 1
            used += expected
    return not interrupted and seen == added.keys() and (not slots or len(charges) == len(groups))
