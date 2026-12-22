"""Typed analysis transport; preserve original records and caller authority.

Owner: NativeMemoryAnalysis. Allowed: stdlib/NativeMemory profile/NativeProbe. Forbidden: matching,
normalization, freshness checks, store writes/providers. Tests: native analysis.
"""
import base64
import json
import unicodedata
from json.encoder import encode_basestring
from datetime import date
from types import FunctionType

from support.native_memory import (NativeMemory, _MEMORY_PACKET_BYTES, _encode_ordered_ids, _oversized_ranking,
                                   _pack_identifier_chunks, _pack_identifier_column, _ranking_rows,
                                   _rows_over_limit, _share_profiles, _share_ranked_runs,
                                   store_items as _store_items)
from support.native_probe_transport import NativeProbe


class NativeMemoryAnalysis:
    @staticmethod
    def shortlist(scope, today, records, binding, *, output_rows=None):
        """Keep original candidates for freshness checks and optionally collect projected rows."""
        if (type(scope) is not str or type(today) is not date or type(records) is not list
                or type(binding) is not dict or set(binding) != {"question", "context"}
                or any(type(k) is not str for k in binding)
                or any(type(v) is not str for v in binding.values())
                or any(func is not original or getattr(func, "__code__", None) is not code
                       for func, (original, code) in (
                           (NativeMemory.recall, _SHORTLIST_RECALL),
                           (NativeMemoryAnalysis.candidates, _SHORTLIST_CANDIDATES)))
                or type(NativeMemory.recall) is not FunctionType
                or NativeMemory.recall.__module__ != "support.native_memory"):
            return None, False
        if not records:
            return [], False
        try:
            if not NativeProbe.available():
                return None, False
        except (OSError, ValueError, RuntimeError):
            return None, False
        for record in records:
            if type(record) is not dict:
                return None, False
            if "analysis" in record:
                value = record["analysis"]
                if (type(value) is not dict
                        or any(value.get(k) is not None and type(value[k]) is not str
                               for k in ("question", "context"))):
                    return None, False
        if not NativeMemory._ordinary(records):
            return None, False
        try:
            packet = _shortlist_packet(scope, today, binding, records, output_rows is not None)
            result = NativeMemoryAnalysis._request("analysis-recall", packet)
        except (OSError, ValueError, RuntimeError):
            return None, True
        shapes = ({"indices"}, {"indices", "rows"}, {"indices", "plans"}) if output_rows is not None else ({"indices"},)
        if type(result) is not dict or set(result) not in shapes:
            return None, True
        indices = result["indices"]
        if (type(indices) is not list
                or any(type(i) is not int or not 0 <= i < len(records) for i in indices)
                or len(indices) != len(set(indices))):
            return None, True
        selected = [records[i] for i in indices]
        if any(not _bound_candidate(item, scope, binding) for item in selected):
            return None, True
        if output_rows is not None:
            rows = _matching_rows(result, selected)
            if rows:
                output_rows.extend(rows)
        return selected, True

    @staticmethod
    def binding(question, context):
        if type(question) is not str or type(context) is not str:
            return None
        if not question and not context:
            return {"binding": None}
        result = NativeMemoryAnalysis._request("analysis-binding", {"question":question,"context":context})
        if type(result) is not dict:
            return None
        valid = all(0 < len(value) <= 300 and value.isprintable() and value.strip()
                    for value in (question, context))
        if set(result) == {"invalid"} and result["invalid"] is True:
            return None if valid else result
        if set(result) != {"binding"}:
            return None
        binding = result["binding"]
        if (not valid or type(binding) is not dict or set(binding) != {"question","context"}
                or any(type(v) is not str for v in binding.values())
                or binding["question"] != question.strip() or binding["context"] != context.strip()):
            return None
        return {"binding": {key:binding[key] for key in ("question","context")}}

    @staticmethod
    def candidates(scope, binding, records):
        if (type(scope) is not str or type(binding) is not dict
                or any(type(key) is not str for key in binding)
                or not set(binding) <= {"question","context"} or type(records) is not list
                or any(v is not None and type(v) is not str for v in binding.values())):
            return None
        if not records:
            return []
        rows = []
        for record in records:
            if (type(record) is not dict or any(type(key) is not str for key in record)
                    or "scope" not in record
                    or (record["scope"] is not None and type(record["scope"]) is not str)):
                return None
            row = {"scope": record["scope"]}
            if "analysis" in record:
                row["analysis"] = _candidate_fields(record["analysis"]) if binding else True
            rows.append(row)
        packet = _candidate_packet(scope, binding, rows)
        result = NativeMemoryAnalysis._request("analysis-candidates", packet)
        if type(result) is not dict or set(result) != {"indices"}:
            return None
        indices = result["indices"]
        if (type(indices) is not list or any(type(i) is not int or not 0 <= i < len(records) for i in indices)
                or any(left >= right for left, right in zip(indices, indices[1:]))):
            return None
        if any(rows[i].get("analysis") is None for i in indices):
            return None
        selected = [records[i] for i in indices]
        return selected if all(_bound_candidate(item, scope, binding) for item in selected) else None

    @staticmethod
    def _request(operation, payload):
        try:
            return NativeProbe.request("--memory-probe", operation, {"unicode":unicodedata.unidata_version, **payload})
        except (OSError, ValueError, RuntimeError):
            return None


def _shortlist_packet(scope, today, binding, records, output):
    rows = _listing_rows(records, output)
    packet = {"scope": scope, "today": today.isoformat(), "binding": binding,
              "records": records if rows is None else rows}
    if rows is not None:
        packet["sparse"] = True
    if output:
        packet["output"] = True
    if rows is not None:
        _compact_projection(packet)
    return packet


def _listing_rows(records, output):
    """Keep positions and replacement links even for rows without analysis."""
    rows = _ranking_rows(records, listing=True)
    if rows is None:
        return None
    for record, row in zip(records, rows):
        if "analysis" in record:
            row["analysis"] = _candidate_fields(record["analysis"])
            if output:
                row.update((k, record[k]) for k in ("digest", "body", "source", "applies_when", "not_when")
                           if k in record)
    return rows


def project_output(records):
    try:
        if not NativeProbe.available() or not NativeMemory._ordinary(records):
            return None
    except (OSError, ValueError, RuntimeError):
        return None
    if type(records) is not list or any(type(row) is not dict for row in records):
        return None
    request = {"records": [{k: row[k] for k in _OUTPUT_FIELDS if k in row} for row in records]}
    _compact_projection(request)
    return _matching_rows(NativeMemoryAnalysis._request("analysis-output", request), records)


def _candidate_fields(value):
    keys = ("question", "context")
    if (type(value) is not dict or any(type(key) is not str for key in value)
            or any(value.get(key) is not None and type(value[key]) is not str for key in keys)):
        return None
    return {key:value[key] for key in keys if key in value}


def _bound_candidate(item, scope, binding):
    if not binding:
        return item.get("scope") == scope and "analysis" in item
    analysis = item.get("analysis")
    return (item.get("scope") == scope and type(analysis) is dict
            and all(analysis.get(k) == v for k, v in binding.items()))


def _input_groups(groups, records):
    # Strict order within a fingerprint and exact membership make the
    # groups disjoint. Check total coverage before allowing any selection.
    if type(groups) is not dict or len(groups) < 2:
        return False
    count = 0
    for digest, positions in groups.items():
        if type(digest) is not str or type(positions) is not list or not positions:
            return False
        previous = -1
        for index in positions:
            if (type(index) is not int or not previous < index < len(records)
                    or records[index]["analysis"]["inputs"] != digest):
                return False
            previous = index
        count += len(positions)
    return count == len(records)


def store_output(path, scope, today, binding, *, query=False, recall_only=False):
    from support.native_memory import store_profile

    if recall_only and not query:
        return None, None
    packet = store_profile("analysis", path, scope=scope, today=today.isoformat(), output=True,
                           **({"recall_only":True} if recall_only else {}),
                           **({"query": binding} if query else {"binding": binding}))
    if type(packet) is not dict or set(packet) not in ({"items"}, {"items", "rows"}, {"items", "plans"}):
        return None, None
    records = packet["items"]
    expected = {key: value.strip() for key, value in binding.items()} if query else binding
    if type(records) is not list or any(
            type(item) is not dict or type(item.get("id")) is not str
            or not _bound_candidate(item, scope, expected) or type(item["analysis"].get("inputs")) is not str
            for item in records):
        return None, None
    key = "plans" if "plans" in packet else "rows"
    rows = packet.get(key)
    if query and type(rows) is dict and set(rows) == {"values","groups"}:
        values = rows["values"]
        if ((key == "plans" or type(values) is list and len(values) == len(records))
                and _input_groups(rows["groups"], records)):
            return records, {key:values,"groups":rows["groups"]}
        packet = {key:values}
    return records, _matching_rows(packet, records)


_OUTPUT_FIELDS = ("id", "digest", "body", "source", "applies_when", "not_when")


def _candidate_packet(scope, binding, rows):
    """Scope equality is independent of criteria. Never transmit opaque metadata."""
    packet = {"sparse":True, **({} if binding else {"presence":True}),
              "scope":scope, "binding":binding, "records":rows}
    if binding:
        if not _oversized_ranking({"unicode":unicodedata.unidata_version, **packet}):
            return packet
        _compact_bindings(packet)
    header = len(json.dumps({"unicode": unicodedata.unidata_version, **packet, "records":[]}))
    # At most two symbols per binding or row. Null needs four bytes.
    largest = max(1000, 2 * (len(rows) + 1))
    full = len(json.dumps({"scope":None, "analysis":{"question":largest, "context":largest}})) + 2
    upper = header + full * len(rows) + sum(12 * len(row["scope"] or "") for row in rows)
    if not _rows_over_limit(rows, header, upper):
        return packet
    scopes = {packet["scope"]: 0}
    columns = []
    for row in rows:
        value = row["scope"]
        cells = [scopes.setdefault(value, len(scopes)) if value is not None else None]
        if "analysis" in row:
            analysis = row["analysis"]
            if type(analysis) is dict:
                # Missing and null criteria both use dict.get semantics.
                cells.extend((analysis.get("question"), analysis.get("context")))
            else:
                cells.append(analysis)  # True for presence, None for opaque values.
        columns.append(cells)
    packet.update(scope=0, candidate_columns=True, records=columns)
    if len(json.dumps({"unicode":unicodedata.unidata_version, **packet})) > _MEMORY_PACKET_BYTES:
        _share_columns(packet)
    return packet


def _share_columns(packet):
    """Keep one position per input, including absent and opaque criteria."""
    table = {}
    order = [table.setdefault(tuple(row), len(table)) for row in packet["records"]]
    if len(table) == len(order):
        return
    candidate = {"records":list(map(list, table)), "column_order":order}
    if len(json.dumps({"unicode":unicodedata.unidata_version, **packet, **candidate})) <= _MEMORY_PACKET_BYTES:
        packet.update(candidate)


def _compact_bindings(packet):
    """Intern exact strings on transport copies, preserving absent and null criteria."""
    symbols = {}

    def encode(fields):
        return {key: symbols.setdefault(value, len(symbols)) if value is not None else None
                for key, value in fields.items()}

    packet["binding"] = encode(packet["binding"])
    for row in packet["records"]:
        if type(row.get("analysis")) is dict:
            row["analysis"] = encode(row["analysis"])
    packet["binding_codes"] = True


def _output_columns(packet, rows):
    columns = [[len(encode_basestring(row[key])) if key in row else None for key in _OUTPUT_FIELDS]
               for row in rows]
    packet.update(widths=True, columns=True, records=columns)
    header = {"unicode": unicodedata.unidata_version, **packet}
    if len(json.dumps(header)) <= _MEMORY_PACKET_BYTES:
        return
    # Zero denotes absence. Even an empty string costs two quotes. Size each
    # field separately so one long identifier cannot widen all six columns.
    widths = [max(1, (max(row[i] or 0 for row in columns).bit_length() + 7) // 8)
              for i in range(len(_OUTPUT_FIELDS))]
    size = (4 * len(columns) * sum(widths) + 2) // 3
    if size + len(json.dumps({**header, "column_bytes": widths, "records": ""})) > _MEMORY_PACKET_BYTES:
        _share_columns(packet)
        return
    raw = bytearray()
    for row in columns:
        for value, width in zip(row, widths):
            raw.extend((value or 0).to_bytes(width, "big"))
    packet.update(column_bytes=widths, records=base64.b64encode(raw).rstrip(b"=").decode("ascii"))


def _compact_projection(packet):
    # Compact only copies prepared for sparse ranking or output projection.
    rows = packet["records"]
    header = {"unicode": unicodedata.unidata_version, **packet}
    if not rows or not _oversized_ranking(header):
        return
    if not packet.get("sparse"):
        # Already selected. Positions identify these rows, including duplicates.
        # Only ranking needs identifiers and replacement order.
        if all(type(value) is str for row in rows for value in row.values()):
            _output_columns(packet, rows)
        return
    if packet.get("output"):
        fields = _OUTPUT_FIELDS[1:]
        if any(type(row[k]) is not str for row in rows for k in fields if k in row):
            return
        for row in rows:
            for key in fields:
                if key in row:
                    row[key] = len(encode_basestring(row[key]))
        packet["widths"] = True
        if len(json.dumps({**header, "widths": True})) <= _MEMORY_PACKET_BYTES:
            return
    _compact_bindings(packet)
    if _pack_analysis_rows(packet, coded=False):
        return
    # Only the last resort needs order-preserving codes and explicit id costs.
    ids = [row.get("id") for row in rows] if packet.get("widths") else ()
    if _encode_ordered_ids(rows):
        for row, value in zip(rows, ids):
            if value is not None:
                row["id_width"] = len(encode_basestring(value))
        _pack_analysis_rows(packet, coded=True)


def _pack_analysis_rows(packet, *, coded):
    """Retain every position and replacement, even for rows without analysis."""
    if len(json.dumps({"unicode": unicodedata.unidata_version, **packet})) <= _MEMORY_PACKET_BYTES:
        return True
    packed = []
    for row in packet["records"]:
        if (any(type(row.get(key)) is not str for key in ("id", "status", "scope", "review_on"))
                or (row.get("replaces") is not None and type(row["replaces"]) is not str)):
            return False
        cells = [row["id"], row["status"], row["scope"], row["review_on"], row.get("replaces")]
        binding = row.get("analysis")
        if "analysis" in row and type(binding) is not dict:
            return False
        cells.append(None if binding is None else [binding.get("question"), binding.get("context")])
        if packet.get("widths"):
            cells.append(row.get("id_width"))
            cells.extend(row.get(key) for key in _OUTPUT_FIELDS[1:])
        packed.append(cells)
    candidate = {"unicode": unicodedata.unidata_version, **packet, "packed": True, "records": packed}
    if not coded or len(json.dumps(candidate)) > _MEMORY_PACKET_BYTES:
        candidate["profiles"] = _share_profiles(packed)
        if len(json.dumps(candidate)) > _MEMORY_PACKET_BYTES:
            if coded or not _pack_analysis_details(candidate):
                return False
    packet.update(candidate)
    return True


def _pack_analysis_details(candidate):
    """Keep the binding and cost of each position independent of its identifier."""
    details = {}
    for cells in candidate["records"]:
        # Keep the same id/profile/link prefix until both private encodings
        # can reuse a single table of bindings and non-id costs.
        binding = tuple(cells[3]) if cells[3] is not None else None
        key = (binding, *cells[4:])
        cells[3:] = [details.setdefault(key, len(details))]
    if not (_pack_identifier_column(candidate) or _pack_identifier_chunks(candidate)):
        return False
    candidate["details"] = list(details)
    return (len(json.dumps(candidate)) <= _MEMORY_PACKET_BYTES
            or (_share_ranked_runs(candidate) and len(json.dumps(candidate)) <= _MEMORY_PACKET_BYTES))


def _ordered_costs(rows, order, count):
    if (type(order) is not list or len(order) != count or type(rows) is not list
            or not 0 < len(rows) < count):
        return None
    seen = set()
    for pair in rows:
        if (type(pair) is not list or len(pair) != 2 or any(type(v) is not int for v in pair)
                or tuple(pair) in seen):
            return None
        seen.add(tuple(pair))
    used = 0
    expanded = []
    for slot in order:
        if type(slot) is not int or not 0 <= slot < len(rows) or slot > used:
            return None
        if slot == used:
            used += 1
        expanded.append(rows[slot])
    return expanded if used == len(rows) else None


def _restore_plans(plans, records, *, positions=None):
    layouts = None
    if type(plans) is dict:
        if (set(plans) not in ({"layouts", "rows"}, {"layouts", "rows", "order"})
                or type(plans["layouts"]) is not list):
            return None
        layouts = plans["layouts"]
        plans = (_ordered_costs(plans["rows"], plans["order"], len(records))
                 if "order" in plans else plans["rows"])
        if not 0 < len(layouts) <= min(len(records), 1 << len(_OUTPUT_FIELDS)):
            return None
        seen = set()
        for keys in layouts:
            if (type(keys) is not list or len(keys) > len(_OUTPUT_FIELDS)
                    or keys != [key for key in _OUTPUT_FIELDS if key in keys]
                    or tuple(keys) in seen):
                return None
            seen.add(tuple(keys))
    if type(plans) is not list or len(plans) != len(records):
        return None
    rows = []
    # Layout and order refer to the entire ranked selection. Materialize
    # output dictionaries only for validated current evidence positions.
    for index in (range(len(records)) if positions is None else positions):
        plan, record = plans[index], records[index]
        if (type(plan) is not list or len(plan) != 2 or type(plan[0]) is not int
                or type(record) is not dict):
            return None
        keys = plan[1]
        if layouts is not None:
            if type(keys) is not int or not 0 <= keys < len(layouts):
                return None
            keys = layouts[keys]
        if type(keys) is not list or keys != [key for key in _OUTPUT_FIELDS if key in record]:
            return None
        item = {key: record[key] for key in keys}
        item["analysis_status"] = "candidate_only"
        rows.append({"item": item, "size": plan[0]})
    return rows


def _matching_rows(packet, records):
    if type(packet) is dict and "plans" in packet:
        if set(packet) not in ({"plans"}, {"items", "plans"}, {"indices", "plans"}):
            return None
        packet = {"rows": _restore_plans(packet["plans"], records)}
    rows = _output_rows(packet, records)
    if rows is not None:
        for row, record in zip(rows, records):
            if type(record) is not dict:
                return None
            keys = tuple(key for key in _OUTPUT_FIELDS if key in record)
            item = row["item"]
            if (tuple(item) != (*keys, "analysis_status")
                    or any(item[key] != record[key] for key in keys)):
                return None
            # Quoted values include their own delimiters. Count key quotes,
            # colon-space and separator (braces replace the last separator).
            if row["size"] != sum(len(key) + 6 + len(encode_basestring(value))
                                  for key, value in item.items()):
                return None
    return rows


def _output_rows(packet, records):
    rows = packet.get("rows") if type(packet) is dict else None
    if type(rows) is not list or len(rows) != len(records):
        return None
    for row in rows:
        if (type(row) is not dict or set(row) != {"item", "size"}
                or type(row["item"]) is not dict or type(row["size"]) is not int
                or row["size"] < 0
                or row["item"].get("analysis_status") != "candidate_only"
                or not set(row["item"]) <= {*_OUTPUT_FIELDS, "analysis_status"}
                or any(type(value) is not str for value in row["item"].values())):
            return None
    return rows

_OUTPUT_BINDING = (project_output, project_output.__code__, project_output.__defaults__, {})
_STORE_OUTPUT_BINDING = (store_output, store_output.__code__, store_output.__defaults__,
                         dict(store_output.__kwdefaults__))
_STORE_ITEMS_BINDING = ((_store_items, _store_items.__code__, _store_items.__defaults__, {})
                        if type(_store_items) is FunctionType and _store_items.__module__ == "support.native_memory"
                        else (None, None, None, {}))
_SHORTLIST_RECALL = NativeMemory.recall, getattr(NativeMemory.recall, "__code__", None)
_SHORTLIST_CANDIDATES = NativeMemoryAnalysis.candidates, NativeMemoryAnalysis.candidates.__code__
_CAPTURE_BINDINGS = {name:(func,func.__code__,func.__defaults__,dict(func.__kwdefaults__ or {}))
    for name in ("binding","_request") for func in (getattr(NativeMemoryAnalysis,name),)}
_CAPTURE_GLOBALS = {name:NativeMemoryAnalysis.binding.__globals__[name]
    for name in ("NativeMemoryAnalysis","NativeProbe","unicodedata")}
