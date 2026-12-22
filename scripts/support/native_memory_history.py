"""Typed history-index transport; preserve original record objects and values.

Owner: NativeMemoryHistory. Allowed: stdlib/NativeProbe/memory wire sizing. Forbidden: traversal/field decisions,
store reads/writes/providers. Caller: project-memory history. Tests: native history.
"""
import base64
import json
import unicodedata

from support.native_memory import _MEMORY_PACKET_BYTES, _rows_over_limit
from support.native_probe_transport import NativeProbe


# Switch before allocating a large sparse packet. Estimate one fully
# linked row with ordinary store IDs, leaving the actual cap to NativeProbe.
_FULL_LINK_BYTES = len(json.dumps({"id": "0"*16, "replaces": "0"*16, "replaced_by": "0"*16, "keys": 0})) + 2


def _oversized_history(packet, schemas):
    # Row count alone misses long IDs and wide, distinct schemas. Bound
    # scalar escaping first so ordinary requests do not need a second encode.
    rows = packet["records"]
    header = len(json.dumps({**packet, "records": []}))
    if packet.get("packed"):
        # Three link symbols and an optional schema reference per row.
        upper = header + len(rows) * (len(json.dumps([3 * len(rows)] * 4)) + 2)
    else:
        upper = header + len(rows) * (_FULL_LINK_BYTES + len(str(len(rows))))
        for row in rows:
            upper += sum(12 * len(row.get(k) or "") for k in ("id", "replaces", "replaced_by"))
    upper += sum(4 + 12 * len(name) for names in schemas for name in names)
    return _rows_over_limit(rows, header, upper)


def _encode_link_deltas(packet):
    # Adjacent links often share a run of consecutive symbols.
    # Keep one row per input and leave schema references absolute.
    packet["deltas"] = True
    previous = [0, 0, 0]
    for link in packet["records"]:
        for column in range(3):
            value = link[column]
            link[column] = value - previous[column]
            previous[column] = value


def _schema_masks(schemas):
    """Store membership for every key, without filtering by requested fields."""
    keys, masks = {}, []
    for names in schemas:
        mask = 0
        for name in names:
            bit = keys.setdefault(name, len(keys))
            if bit >= 64:  # One Rust u64 cannot describe this key space.
                return None
            mask |= 1 << bit
        masks.append(mask)
    return {"keys":list(keys), "masks":masks}


def _schema_rows(schemas, symbol_count):
    """Keep every key code when a wide vocabulary makes bit masks impractical."""
    width = max(1, ((symbol_count - 1).bit_length() + 7) // 8)
    remaining = _MEMORY_PACKET_BYTES
    rows = []
    for names in schemas:
        remaining -= (4 * width * len(names) + 2) // 3 + 4
        if remaining < 0:
            return None
        raw = b"".join(code.to_bytes(width, "big") for code in names)
        rows.append(base64.b64encode(raw).rstrip(b"=").decode("ascii"))
    return {"width": width, "rows": rows}


def _common_schemas(entries):
    """Share field membership independently of the requested output keys."""
    if len(entries) < 2:
        return None
    shared = set(entries[0])
    for names in entries[1:]:
        shared.intersection_update(names)
        if not shared:
            return None
    common = [key for key in entries[0] if key in shared]
    rows = []
    remaining = _MEMORY_PACKET_BYTES - len(json.dumps(common))
    for names in entries:
        extra = [key for key in names if key not in shared]
        remaining -= len(json.dumps(extra)) + 2
        if remaining < 0:
            return None
        rows.append(extra)
    return {"common":common,"rows":rows}


def _schema_ranges(entries):
    """Keep all field codes, including consecutive runs of per-record keys."""
    rows = []
    remaining = _MEMORY_PACKET_BYTES
    for names in entries:
        ends = []
        for code in sorted(names):
            if ends and code == ends[-1]:
                ends[-1] += 1
            else:
                ends.extend((code, code + 1))
        remaining -= len(json.dumps(ends)) + 2
        if remaining < 0:
            return None
        rows.append(ends)
    return {"ranges": True, "rows": rows}


def _history_positions(records, packed_link):
    """Only unique, nonempty ids can be inferred from one-based row positions."""
    positions = {0: 0}
    for index, record in enumerate(records, 1):
        identifier = packed_link(record)[0]
        if identifier in positions:
            return None
        positions[identifier] = index
    return positions


def _reciprocal_history(dense, budget, records, positions, packed_link):
    """Encode both directions of an exact link once, keeping all other forward targets."""
    widths = dense["width"]
    if not widths[1] or not widths[2]:
        return None
    widths[2] = 1
    stride = (sum(widths) + 7) // 8
    dense["forward"] = []
    remaining = budget - len(json.dumps(dense)) - (4 * stride * len(records) + 2) // 3
    if stride > 8 or remaining < 0:
        return None
    for index, record in enumerate(records, 1):
        target = packed_link(record)[2]
        if not target:
            continue
        slot = positions.setdefault(target, len(positions))
        if slot <= len(records) and records[slot - 1].get("replaces") == record["id"]:
            continue
        entry = [index, slot]
        remaining -= len(json.dumps(entry)) + (2 if dense["forward"] else 0)
        if remaining < 0:
            return None
        dense["forward"].append(entry)
    return stride


def _dense_history(packet, schemas, records, packed_link, symbol_count):
    # Shuffled chains can have large deltas in every column. Preserve the
    # input order and encode each schema only once, even for interleaved rows.
    width = len(format(max(len(schemas), symbol_count - 1), "x"))
    widths = [width] * (4 if schemas else 3)
    stride = 0
    positions = None
    dense = {"unicode": packet["unicode"], "record_id": packet["record_id"], "width": width,
             "columns": ""}
    table = {first: slot for slot, first in enumerate(schemas.values())}
    # Keep the schema table out of repeated header estimates as link widths change.
    schema_bytes = 0
    if schemas:
        dense["fields"] = packet["fields"]
        dense["schemas"] = []
        entries = [packet["records"][first][3] for first in table]
        schema_bytes = len(json.dumps(entries)) - 2
        if sum(widths) * len(records) + len(json.dumps(dense)) + schema_bytes > _MEMORY_PACKET_BYTES:
            original = entries
            compact = _schema_masks(entries) or _schema_rows(entries, symbol_count)
            if compact is not None and (size := len(json.dumps(compact)) - 2) < schema_bytes:
                entries, schema_bytes = compact, size
            # Even the smallest dense row requires one byte before base64.
            for encode_table in (_common_schemas, _schema_ranges):
                if schema_bytes + (4 * len(records) + 2) // 3 <= _MEMORY_PACKET_BYTES:
                    break
                compact = encode_table(original)
                if compact is not None and (size := len(json.dumps(compact)) - 2) < schema_bytes:
                    entries, schema_bytes = compact, size
    budget = _MEMORY_PACKET_BYTES - schema_bytes
    if sum(widths) * len(records) + len(json.dumps(dense)) > budget:
        # A missing link is symbol zero. Keep any nonempty target, even
        # when dangling, and let Rust decide which direction to follow.
        for index, key in enumerate(("replaces", "replaced_by"), 1):
            if not any(row.get(key) for row in records):
                widths[index] = 0
        if schemas:
            widths[3] = len(format(len(schemas) - 1, "x")) if len(schemas) > 1 else 0
        dense["width"] = widths
        if sum(widths) * len(records) + len(json.dumps(dense)) > budget:
            # A single dangling forward link can require the entire column.
            # Keep every cell and use whole bytes instead of hex digits.
            widths = [(n + 1) // 2 for n in widths]
            dense.update(binary=True, width=widths)
            size = (4 * sum(widths) * len(records) + 2) // 3
            if size + len(json.dumps(dense)) > budget:
                # Round once per row. Three 17-bit links need seven bytes,
                # leaving five spare bits for an interleaved schema index.
                bits = max(1, (symbol_count - 1).bit_length())
                widths = [bits if n else 0 for n in widths[:3]]
                if schemas:
                    widths.append((len(schemas) - 1).bit_length())
                stride = (sum(widths) + 7) // 8
                dense.update(bits=True, width=widths)
                size = (4 * stride * len(records) + 2) // 3
                if stride > 8 or size + len(json.dumps(dense)) > budget:
                    # If the id column is redundant, remap the member and
                    # both links to the same namespace. Reserve zero for
                    # absent links and keep dangling targets beyond the rows.
                    widths[0] = 0
                    dense["positional"] = True
                    stride = (sum(widths) + 7) // 8
                    size = (4 * stride * len(records) + 2) // 3
                    if not any(widths[1:3]) or 4 * len(records) > 3 * budget:
                        return None
                    positions = _history_positions(records, packed_link)
                    if positions is None:
                        return None
                    dense["record_id"] = positions.setdefault(packet["record_id"], len(positions))
                    if stride > 8 or size + len(json.dumps(dense)) > budget:
                        stride = _reciprocal_history(dense, budget, records, positions, packed_link)
                        if stride is None:
                            return None
    if schemas:
        dense["schemas"] = entries
    encode = "".join(f"{{{i}:0{n}x}}" for i, n in enumerate(widths) if n).format
    stream = []
    raw = bytearray()
    for index, record in enumerate(records):
        row = packed_link(record)
        if positions is not None:
            row = [0, *(positions.setdefault(link, len(positions)) for link in row[1:])]
            if "forward" in dense:
                prior = row[1]
                row[2] = int(0 < prior <= len(records) and
                             records[prior - 1].get("replaced_by") == record["id"])
        if schemas:
            reference = packet["records"][index][3]
            row.append(table[reference if type(reference) is int else index])
        if stride:
            value = 0
            for cell, size in zip(row, widths):
                value = (value << size) | cell
            raw.extend(value.to_bytes(stride, "big"))
        elif "binary" in dense:
            for cell, size in zip(row, widths):
                raw.extend(cell.to_bytes(size, "big"))
        else:
            stream.append(encode(*row))
    dense["columns"] = base64.b64encode(raw).rstrip(b"=").decode("ascii") if raw else "".join(stream)
    return dense


class NativeMemoryHistory:
    @staticmethod
    def select(record_id, records, *, fields=None):
        if type(record_id) is not str or type(records) is not list or not records:
            return None
        if fields is not None and (type(fields) is not tuple
                or any(type(key) is not str for key in fields) or len(set(fields)) != len(fields)):
            return None
        packet = NativeMemoryHistory._packet(record_id, records, fields)
        if packet is None:
            return None
        try:
            result = NativeProbe.request("--memory-probe", "history", packet)
        except (OSError, ValueError, RuntimeError):
            return None
        return NativeMemoryHistory._selected(result, records, fields)

    @staticmethod
    def _packet(record_id, records, fields):
        links, schemas = [], {}
        packed = len(records) * _FULL_LINK_BYTES > _MEMORY_PACKET_BYTES
        # Intern identifiers by equality, including missing targets. Only
        # Rust decides which repeated id wins and which links are reachable.
        symbols = {"": 0}

        def symbol(value):
            return symbols.setdefault(value or "", len(symbols))

        def packed_link(row):
            return [symbol(row["id"]), symbol(row.get("replaces")), symbol(row.get("replaced_by"))]

        for index, record in enumerate(records):
            if (type(record) is not dict or any(type(key) is not str for key in record)
                    or type(record.get("id")) is not str
                    or any(record.get(key) is not None and type(record[key]) is not str
                           and not (key == "replaced_by" and record[key] is False)
                           for key in ("replaces", "replaced_by"))):
                return None
            if packed:
                link = packed_link(record)
            else:
                link = {key: record[key] for key in ("id", "replaces", "replaced_by") if key in record}
            if fields is not None:
                # Reference only an earlier inline schema, never another reference.
                names = tuple(record)
                first = schemas.setdefault(names, index)
                keys = list(names) if first == index else first
                if packed:
                    link.append(keys)
                else:
                    link["keys"] = keys
            links.append(link)
        packet = {"unicode": unicodedata.unidata_version, "records": links, "sparse": True,
                  "record_id": symbol(record_id) if packed else record_id}
        if packed:
            packet["packed"] = True
        if fields is not None:
            packet["fields"] = list(fields)
            if len(schemas) != len(links):
                packet["key_refs"] = True
        if _oversized_history(packet, schemas):
            if not packed:
                for index, row in enumerate(links):
                    links[index] = packed_link(row)
                    if fields is not None:
                        links[index].append(row["keys"])
                packet.update(packed=True, record_id=symbol(record_id))
            # Encode equality only. Rust still chooses the chain and decides
            # which fields occur in each selected schema, in caller order.
            if fields is not None:
                packet["key_codes"] = True
                packet["fields"] = list(map(symbol, fields))
                for index in schemas.values():
                    links[index][3] = list(map(symbol, links[index][3]))
            if (packed and fields is None) or _oversized_history(packet, schemas):
                _encode_link_deltas(packet)
                if _oversized_history(packet, schemas):
                    return _dense_history(packet, schemas, records, packed_link, len(symbols))
        return packet

    @staticmethod
    def _selected(result, records, fields):
        if type(result) is not dict or set(result) != ({"indices"} if fields is None else {"indices","fields"}):
            return None
        indices = result["indices"]
        if (type(indices) is not list or not 1 <= len(indices) <= 20
                or any(type(i) is not int or not 0 <= i < len(records) for i in indices)
                or len(indices) != len(set(indices))):
            return None
        selected = [records[i] for i in indices]
        if len({record["id"] for record in selected}) != len(selected):
            return None
        if fields is not None:
            return NativeMemoryHistory._project(result["fields"], selected, fields)
        return selected

    @staticmethod
    def _project(projection, records, fields):
        if type(projection) is not list or len(projection) != len(records):
            return None
        result = []
        for row, positions in zip(records, projection):
            if type(positions) is not list or len(positions) != sum(key in row for key in fields):
                return None
            entry = {}
            previous = -1
            for index in positions:
                if type(index) is not int or not previous < index < len(fields):
                    return None
                key = fields[index]
                if key not in row:
                    return None
                entry[key] = row[key]
                previous = index
            result.append(entry)
        return result


_SELECT_BINDING = (NativeMemoryHistory.select, NativeMemoryHistory.select.__code__,
    NativeMemoryHistory.select.__defaults__, dict(NativeMemoryHistory.select.__kwdefaults__ or {}))
