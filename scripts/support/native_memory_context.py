"""Owner: NativeMemoryContext, profile/transport and final JSON line encoding.
Allowed: stdlib, NativeMemory profile guard, NativeProbe. Forbidden: ranking,
projection/selection algorithms, store IO/writes/providers/authority.
Caller/tests: recall_lines and test_native_memory_context; verify real probes.
"""
import base64
from collections import Counter
from datetime import date
import json
from json.encoder import encode_basestring
from pathlib import Path
import re
import unicodedata

from support.native_memory import (NativeMemory, _MEMORY_PACKET_BYTES, _compact_recall,
                                   _oversized_ranking, _ranking_rows)
from support.native_probe_transport import NativeProbe

_REQUIRED = ("id", "body", "source", "review_on")
_OPTIONAL = ("applies_when", "not_when")


def _sparse_column(values):
    default, frequency = Counter(values).most_common(1)[0]
    if frequency * 2 <= len(values):
        return values
    changes = [[i, value] for i, value in enumerate(values) if value != default]
    sparse = {"default":default, "changes":changes}
    return sparse if len(json.dumps(sparse)) < len(json.dumps(values)) else values


def _indexed_column(values):
    """Intern repeating costs in encounter order, without choosing any rows."""
    codes, slots = {}, bytearray()
    for value in values:
        slot = codes.setdefault(value, len(codes))
        if slot > 255:
            return values
        slots.append(slot)
    indexed = {"values": list(codes), "slots": base64.b64encode(slots).rstrip(b"=").decode("ascii")}
    return indexed if len(json.dumps(indexed)) < len(json.dumps(values)) else values


def _shared_widths(widths):
    if len(widths) < 2:
        return widths
    # Share only identical JSON costs, including optional field presence,
    # clipping and workspace evidence. Slots always follow original positions.
    slots, entries, seen = [], [], {}
    for entry in widths:
        key = (tuple(entry["fields"].items()), entry.get("prefix"), entry["sourced"])
        if key not in seen:
            seen[key] = len(entries)
            entries.append(entry)
        slots.append(seen[key])
    # Independently varying strings can make every complete row unique.
    # One scalar broadcasts a constant column, null preserves an absent field.
    columns = {}
    for name in (*_REQUIRED, *_OPTIONAL, "prefix", "sourced"):
        values = ([entry.get(name) for entry in widths] if name in ("prefix", "sourced")
                  else [entry["fields"].get(name) for entry in widths])
        columns[name] = values[0] if values.count(values[0]) == len(values) else values
    compact = {"columns": columns}
    # Reserve room for the row-id and target bytes when IDs have the
    # canonical quoted width. A single differing parent can otherwise
    # exhaust the envelope even after every profile has been shared.
    estimate = ((len(widths) * 11 * 4 + 2) // 3 if columns["id"] == 18
                else len(widths) * (len(json.dumps([0])) + 2) - 2)
    size = len(json.dumps(compact))
    for encode in (_sparse_column, _indexed_column):
        if estimate + size <= _MEMORY_PACKET_BYTES:
            break
        for name, values in columns.items():
            if type(values) is list:
                columns[name] = encode(values)
        size = len(json.dumps(compact))
    if len(entries) < len(widths):
        shared = {"entries": entries, "slots": slots}
        if len(json.dumps(shared)) < size:
            return shared
    return compact


def _context_packet(scope, today, records, context, limits, sourced):
    # Indexed requests only need paths for scoring. The original files stay
    # with the caller that will actually validate workspace status.
    rows = _ranking_rows(records, listing=False)
    if rows is None:
        return None
    for row, record in zip(rows, records):
        if "not_when" in record:
            row["not_when"] = record["not_when"]
    ranking = {"unicode": unicodedata.unidata_version, "scope": scope, "today": today.isoformat(),
               "records": rows, "context": context}
    packet = {**ranking, "limits": limits, "render": True}
    if sourced:
        packet.update(evidence=True, indexed=True, parents=True, prefix=True, prepared=True)
    if not _oversized_ranking(packet):
        return packet

    listing = not any(part.strip() for part in context)
    if listing:
        ranking.update(records=_ranking_rows(records, listing=True), sparse=True)
    widths = []
    for row, record in zip(rows, records):
        row.pop("not_when", None)
        fields = {key: len(encode_basestring(record[key]))
                  for key in (*_REQUIRED, *_OPTIONAL) if key in record}
        entry = {"fields": fields, "sourced": bool(record.get("source_files"))}
        if len(record["body"]) > limits["previous"]:
            entry["prefix"] = len(encode_basestring(record["body"][:limits["previous"] - 1]))
        widths.append(entry)
    # Account for the complete envelope before choosing shared text or shorter ids.
    packet = {"ranking": ranking, "widths": widths, "limits": limits}
    if _oversized_ranking(packet):
        packet["widths"] = _shared_widths(widths)
    _compact_recall(packet)
    return packet


class NativeMemoryContext:
    @staticmethod
    def store_lines(path, scope, today, request, summary, paths, limits):
        from support.native_memory import store_profile
        if (type(request) is not str or type(summary) is not str
                or type(paths) not in (tuple, list) or any(type(p) is not str for p in paths)
                or any(type(n) is not int or n < 0 for n in limits.values())
                or limits["items"] > 256 or limits["chars"] > 1_000_000
                or not 1 <= limits["previous"] <= 1_000_000):
            return None
        result = store_profile("context", path, scope=scope, today=today.isoformat(),
                               context=[request, summary, *paths], limits=limits,
                               render=True, evidence=True, prefix=True, prepared=True)
        if type(result) is dict and set(result) - {"prefix"} in ({"prepared"}, {"prepared","tails"}):
            return _prepared_store(result, limits)
        if type(result) is dict and set(result) - {"prefix"} == {"selected", "previous"}:
            rows, previous = result["selected"], result["previous"]
            if (type(rows) is not list or not rows or type(previous) is not dict
                    or len(previous) > len(rows)
                    or any(type(k) is not str or type(v) is not str or len(v) > limits["previous"]
                           for k, v in previous.items())
                    or any(type(row) is not dict
                           or any(type(row.get(k)) is not str for k in _REQUIRED)
                           or any(k in row and type(row[k]) is not str for k in (*_OPTIONAL, "replaces"))
                           for row in rows)):
                return None
            if previous and not previous.keys() <= {row.get("replaces") for row in rows}:
                return None
            return _with_prefix(result, result, limits)
        if type(result) is not dict or set(result) != {"lines"}:
            return None
        return _checked_lines(result["lines"], limits)

    @staticmethod
    def render(scope, today, records, request, summary, paths, limits, *, valid_files=None):
        if (type(scope) is not str or re.fullmatch(r"[a-z][a-z0-9_-]{1,40}", scope) is None
                or type(today) is not date or type(records) is not list
                or type(request) is not str or type(summary) is not str
                or type(paths) not in (tuple, list)
                or any(type(p) not in (str, type(Path())) for p in paths)
                or type(limits) is not dict or set(limits) != {"items", "chars", "previous"}
                or any(type(n) is not int or n < 0 for n in limits.values())
                or limits["items"] > 256 or limits["chars"] > 1_000_000
                or not 1 <= limits["previous"] <= 1_000_000):
            return None, False
        for row in records:
            if (type(row) is not dict
                    or any(type(row.get(k)) is not str for k in (*_REQUIRED, "status", "scope"))
                    or any(k in row and type(row[k]) is not str for k in _OPTIONAL)
                    or ("source_files" in row and type(row["source_files"]) is not list)):
                return None, False
        if not NativeMemory._ordinary(records):
            return None, False
        sourced = [row for row in records if row.get("source_files")]
        if sourced and (valid_files is None or any(not valid_files(row["source_files"]) for row in sourced)):
            return None, False
        if not records:
            return [], False
        try:
            if not NativeProbe.available():
                return None, False
            packet = _context_packet(scope, today, records, [request, summary, *map(str, paths)], limits, sourced)
            if packet is None:
                return None, True
            result = NativeProbe.request("--memory-probe", "recall-context", packet)
        except (OSError, ValueError, RuntimeError):
            return None, True
        if "widths" in packet:
            return _candidate_context(result, records, limits), True
        if sourced:
            return _indexed_context(result, records, limits), True
        if type(result) is dict and set(result) == {"lines"}:
            return _checked_lines(result["lines"], limits, {row["id"] for row in records}), True
        if type(result) is not dict or set(result) != {"items"} or type(result["items"]) is not list:
            return None, True
        items = result["items"]
        if len(items) > limits["items"]:
            return None, True
        ids = {row["id"] for row in records}
        lines, size = [], 0
        for item in items:
            if (type(item) is not dict or any(k not in item for k in _REQUIRED)
                    or list(item) != [k for k in (*_REQUIRED, *_OPTIONAL, "previously") if k in item]
                    or any(type(v) is not str for v in item.values()) or item["id"] not in ids
                    or ("previously" in item and len(item["previously"]) > limits["previous"])):
                return None, True
            payload = json.dumps(item, ensure_ascii=False)
            size += len(payload)
            if size > limits["chars"]:
                return None, True
            lines.append("- " + payload)
        return lines, True


def _candidate_context(result, records, limits):
    if type(result) is not dict:
        return None
    window = "window" in result
    if window and ("parent_indices" not in result or limits.get("items",0) < 2):
        return None
    if set(result) - {"window"} not in (
            {"candidates"}, {"candidates", "parent_indices"}, {"candidates", "parent_indices", "missing_parents"}):
        return None
    indices = result["candidates"]
    if type(indices) is list and not indices and "parent_indices" not in result:
        return []
    packet = {"indices": indices}
    if "parent_indices" in result:
        positions = result["parent_indices"]
        if type(positions) is not list or any(type(i) is not int or not 0 <= i < len(records)
                                             for i in positions):
            return None
        # Bind to original strings, not the compact ranking identifiers.
        # The indexed decoder checks exact coverage against selected links.
        parents = {records[i]["id"]: i for i in positions}
        if len(parents) != len(positions):
            return None
        packet["parents"] = parents
        if "missing_parents" in result:
            packet["missing_parents"] = result["missing_parents"]
    decoded = _indexed_context(packet, records, limits)
    if decoded is not None and window:
        rows = decoded["selected"]
        costs = result["window"]
        start = next((i for i,row in enumerate(rows) if row.get("source_files")), len(rows))
        if (start >= limits["items"] or type(costs) is not list or len(costs) != min(start+4,len(rows))
                or any(type(n) is not int or not 0 < n <= limits["chars"] for n in costs)
                or sum(bool(row.get("source_files")) for row in rows[start:start+4]) < 2):
            return None
        decoded["window"] = (start, costs)
    return decoded


def _plain_ids(records):
    plain = {row["id"] for row in records if not row.get("source_files")}
    plain.difference_update(row["id"] for row in records if row.get("source_files"))
    return plain


def _with_prefix(packet, result, limits, records=None):
    if "prefix" not in packet:
        return result
    rows = result["selected"]
    plain = _plain_ids(records) if records is not None else None
    prefix = _checked_lines(packet["prefix"], limits, plain, exclude={row["id"] for row in rows})
    if not prefix or len(prefix) >= limits["items"] or not any(row.get("source_files") for row in rows):
        return None
    return {**result, "prefix":prefix}


def _indexed_context(packet, records, limits):
    if type(packet) is not dict:
        return None
    if "missing_parents" in packet and (packet["missing_parents"] is not True or "parents" not in packet):
        return None
    if set(packet) - {"prefix", "missing_parents"} in (
            {"indices"}, {"indices", "parents"}, {"indices", "parents", "bases"},
            {"indices", "parents", "bases", "alternatives"}):
        indices = packet["indices"]
        if (type(indices) is list and indices
                and all(type(i) is int and 0 <= i < len(records) for i in indices)
                and len(set(indices)) == len(indices)):
            selected = [records[i] for i in indices]
            result = {"selected":selected}
            if "parents" not in packet:
                return _with_prefix(packet, result, limits, records)
            parents = packet["parents"]
            if type(parents) is not dict or any(
                    row.get("replaces") is not None and type(row["replaces"]) is not str
                    for row in selected):
                return None
            targets = {row["replaces"] for row in selected if row.get("replaces")}
            if not parents.keys() <= targets or any(
                    type(i) is not int or not 0 <= i < len(records) or records[i]["id"] != key
                    for key, i in parents.items()):
                return None
            missing = targets.difference(parents)
            if bool(missing) != ("missing_parents" in packet):
                return None
            if missing:
                # Confirm absence and the last occurrence of each supplied
                # parent without rebuilding an index of the whole store.
                for i, row in enumerate(records):
                    key = row["id"]
                    if not key or (key in targets and i > parents.get(key, -1)):
                        return None
            result["parents"] = [records[i] for i in parents.values()]
            result = _with_prefix(packet, result, limits, records)
            if result is not None and "bases" in packet:
                bases = _bound_bases(packet, result, limits)
                if bases is None:
                    return None
                result["bases"] = bases
            return result
        return None
    if set(packet) != {"lines"}:
        return None
    return _checked_lines(packet["lines"], limits, _plain_ids(records))


def _bound_bases(packet, result, limits):
    bases = packet["bases"]
    rows = result["selected"]
    slots = limits["items"] - len(result.get("prefix", ()))
    if type(bases) is not list or not bases or len(bases) != min(slots, len(rows)):
        return None
    if "alternatives" in packet:
        extra = packet["alternatives"]
        if (limits["items"] < 2 or not 1 <= slots < 4 or type(extra) is not list or not extra
                or len(extra) != min(4, len(rows)) - slots):
            return None
        bases = bases + extra
    prior = {row["id"]: row["body"] for row in result["parents"]}
    for text, row in zip(bases, rows):
        item = _checked_item(text, limits) if type(text) is str else None
        if item is None or any(item.get(k) != row.get(k) for k in (*_REQUIRED, *_OPTIONAL)):
            return None
        body = prior.get(row.get("replaces"))
        previous = item.get("previously")
        if body is not None and len(body) > limits["previous"]:
            if (previous is None or len(previous) != limits["previous"]
                    or not previous.endswith("…") or not body.startswith(previous[:-1])):
                return None
        elif previous != body:
            return None
    return bases


def _checked_lines(lines, limits, plain=None, *, exclude=()):
    if type(lines) is not list or len(lines) > limits["items"]:
        return None
    remaining = limits["chars"]
    for line in lines:
        if type(line) is not str or not line.startswith("- ") or len(line) - 2 > remaining:
            return None
        remaining -= len(line) - 2
        item = _checked_item(line[2:], limits)
        if item is None or item["id"] in exclude or (plain is not None and item["id"] not in plain):
            return None
    return lines


def _checked_item(text, limits):
    try:
        item = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if (type(item) is not dict or any(k not in item for k in _REQUIRED)
            or list(item) != [k for k in (*_REQUIRED, *_OPTIONAL, "previously") if k in item]
            or any(type(v) is not str for v in item.values())
            or len(item.get("previously", "")) > limits["previous"]
            or json.dumps(item, ensure_ascii=False) != text):
        return None
    return item


def _prepared_groups(table):
    if set(table) != {"rows","groups"}:
        return None
    pairs, groups = table["rows"], table["groups"]
    if (type(pairs) is not list or type(groups) is not list
            or not 0 < len(groups) < len(pairs)):
        return None
    seen = set()
    for group in groups:
        if (type(group) is not list or len(group) > 4 or any(
                type(f) is not dict or set(f) != {"path","blob"}
                or type(f["path"]) is not str or len(f["path"]) > 300
                or type(f["blob"]) is not str or len(f["blob"]) > 64 for f in group)):
            return None
        seen.add(tuple(tuple(f.items()) for f in group))
    if len(seen) != len(groups):
        return None
    restored, used = [], 0
    for pair in pairs:
        if type(pair) is not list or len(pair) != 2:
            return None
        text, slot = pair
        if type(slot) is not int or not 0 <= slot < len(groups) or slot > used:
            return None
        used = max(used, slot + 1)
        restored.append([text, [f.copy() for f in groups[slot]]])
    return restored if used == len(groups) else None


class _PreparedBases:
    """Keep repeated text shared until the status window reaches a row."""
    def __init__(self, parts):
        self.parts = parts

    def __len__(self):
        return len(self.parts)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return _PreparedBases(self.parts[index])
        identifier, suffix = self.parts[index]
        return '{"id": "' + identifier + '", ' + suffix


def _prepared_templates(pairs, tails, limits):
    if (type(tails) is not list or not 0 < len(tails) < len(pairs)
            or any(type(t) is not str or not t.startswith("{") for t in tails)
            or len(set(tails)) != len(tails)):
        return None
    suffixes = [text[1:] for text in tails]
    for suffix in suffixes:
        example = '{"id": "0000000000000000", ' + suffix
        if len(example) > limits["chars"] or _checked_item(example, limits) is None:
            return None
    rows, parts, seen, used = [], [], set(), 0
    for pair in pairs:
        if (type(pair) is not list or len(pair) != 2 or type(pair[1]) is not list
                or type(pair[0]) is not list or len(pair[0]) != 2):
            return None
        (identifier, slot), files = pair
        if (type(identifier) is not str or not re.fullmatch("[0-9a-f]{16}",identifier)
                or identifier in seen or type(slot) is not int or not 0 <= slot < len(tails) or slot > used):
            return None
        seen.add(identifier)
        used = max(used, slot + 1)
        rows.append({"id":identifier, **({"source_files":files} if files else {})})
        parts.append((identifier,suffixes[slot]))
    if used != len(tails) or not any("source_files" in row for row in rows):
        return None
    return {"selected":rows, "previous":{}, "bases":_PreparedBases(parts)}


def _prepared_store(packet, limits):
    pairs = packet["prepared"]
    if type(pairs) is dict:
        pairs = _prepared_groups(pairs)
    if type(pairs) is not list or not pairs:
        return None
    if "tails" in packet:
        result = _prepared_templates(pairs,packet["tails"],limits)
        return _with_prefix(packet,result,limits) if result is not None else None
    rows, bases = [], []
    for pair in pairs:
        if (type(pair) is not list or len(pair) != 2
                or type(pair[0]) is not str or type(pair[1]) is not list):
            return None
        text, files = pair
        item = _checked_item(text, limits)
        if item is None:
            return None
        # The caller validates all source files before the first workspace read.
        rows.append({"id": item["id"], **({"source_files": files} if files else {})})
        bases.append(text)
    if not any("source_files" in row for row in rows):
        return None
    return _with_prefix(packet, {"selected": rows, "previous": {}, "bases": bases}, limits)
