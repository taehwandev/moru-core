"""Optional native memory reads/ranking; original owner keeps write authority.

Owner: NativeMemory. Allowed: stdlib/NativeProbe, context reply decoder. Forbidden: ranking, store
reads/writes, providers. Callers/tests: project-memory recall, native oracles.
"""
import base64
from datetime import date
import json
from pathlib import Path
import re
import unicodedata

from support.native_probe_transport import NativeProbe


_MEMORY_PACKET_BYTES = 1024 * 1024


def _encode_ordered_ids(rows):
    """Encode equality and lexical order on transport copies, including dangling links."""
    values = set()
    for row in rows:
        for key in ("id", "replaces"):
            value = row.get(key)
            if value is not None:
                if type(value) is not str:
                    return False
                values.add(value)
    # Fixed-width codes preserve string comparison across decimal boundaries.
    # Keep the empty identifier distinct from both missing and null links.
    width = len(str(len(values)))
    codes = {value: str(i).zfill(width) if value else "" for i, value in enumerate(sorted(values))}
    for row in rows:
        for key in ("id", "replaces"):
            if row.get(key) is not None:
                row[key] = codes[row[key]]
    return True


def _ranking_rows(records, *, listing):
    """Keep positions and durable replacement edges, including those of retired rows."""
    rows = []
    for record in records:
        # Even a blank query evaluates the lexical inputs in Python. Leave
        # malformed rows to the full profile to preserve error ordering.
        files = record.get("source_files", [])
        if (type(record.get("body")) is not str or type(record.get("source")) is not str
                or type(record.get("applies_when", "")) is not str or type(files) is not list
                or any(type(item) is not dict or type(item.get("path")) is not str for item in files)):
            return None
        row = {k:record[k] for k in ("id", "status", "scope", "review_on", "replaces") if k in record}
        if not listing:
            row.update((k, record[k]) for k in ("body", "source", "applies_when") if k in record)
            if files:
                row["source_files"] = [{"path":item["path"]} for item in files]
        rows.append(row)
    return rows


def _oversized_ranking(packet):
    """Fast upper bound for projected rows, then exact ASCII JSON length if needed."""
    ranking = packet.get("ranking", packet)
    rows = ranking["records"]
    empty = {**ranking, "records": []}
    header = len(json.dumps(empty if ranking is packet else {**packet, "ranking": empty}))
    upper = header
    for row in rows:
        # The projected keys are ASCII. A scalar uses at most two JSON escapes.
        for key, value in row.items():
            if key == "analysis" and type(value) is dict:
                upper += 2 + sum(len(k) + 10 + 12 * len(v or "") for k, v in value.items())
            elif key == "source_files":
                upper += sum(14 + 12 * len(item["path"]) for item in value)
            elif value is not None and type(value) is not str:
                return False
            else:
                upper += 12 * len(value or "")
            upper += len(key) + 10
        upper += 2
    return _rows_over_limit(rows, header, upper)


def _rows_over_limit(rows, header, upper):
    """Count the ASCII payload up to the probe limit without expanding all rows."""
    if upper <= _MEMORY_PACKET_BYTES:
        return False
    size = header
    try:
        for i, row in enumerate(rows):
            size += len(json.dumps(row, allow_nan=False)) + (2 if i else 0)
            if size > _MEMORY_PACKET_BYTES:
                return True
    except (TypeError, ValueError):
        return False
    return False


def _fragment_table(texts):
    """Preserve every ASCII space, including the separators between empty fields."""
    parts, entries = {}, []
    remaining = _MEMORY_PACKET_BYTES
    for text in texts:
        # Each reference costs at least one digit and a separator or bracket.
        remaining -= 3 * (text.count(" ") + 1)
        if remaining < 0:
            return None
        entry = []
        for part in text.split(" "):
            if part not in parts:
                remaining -= len(part) + 4
                if remaining < 0:
                    return None
                parts[part] = len(parts)
            entry.append(parts[part])
        entries.append(entry)
    return {"parts": list(parts), "entries": entries}


def _bounded_text_table(texts, budget):
    """Prefer shared fragments. Distinct Unicode rows may fit as UTF-8 instead."""
    if budget <= 2:
        return None
    fragments = _fragment_table(texts)
    if fragments is not None and len(json.dumps(fragments)) <= budget:
        return fragments
    return _utf8_text_table(texts, budget)


def _utf8_text_table(texts, budget):
    # The outer transport is ASCII JSON. Use unpadded base64 for an inner
    # UTF-8 string array, retaining whitespace and embedded delimiters.
    limit = (budget - 2) * 3 // 4
    data = bytearray()
    try:
        for chunk in json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).iterencode(texts):
            if len(data) + len(chunk) > limit:
                return None
            data.extend(chunk.encode("utf-8"))
            if len(data) > limit:
                return None
    except UnicodeEncodeError:
        return None
    return base64.b64encode(data).rstrip(b"=").decode("ascii")


def _fit_lexical(packet, ranking):
    empty = {**ranking, "lexical": []}
    envelope = empty if packet is ranking else {**packet, "ranking": empty}
    budget = _MEMORY_PACKET_BYTES - len(json.dumps(envelope)) + 2
    if budget <= 2:
        return False
    table = _bounded_text_table([" ".join(parts) for parts in ranking["lexical"]], budget)
    if table is None:
        return False
    ranking["lexical"] = table
    return True


def _share_profiles(packed):
    """Factor identical status, scope and review dates without grouping records."""
    profiles = {}
    for cells in packed:
        profile = tuple(cells[1:4])
        cells[1:4] = [profiles.setdefault(profile, len(profiles))]
    return list(profiles)


def _identifier_pool(rows, original_size):
    """Intern canonical ids and links together. Slot zero is only for missing links."""
    slots = {None: 0}
    refs = bytearray()
    for cells in rows:
        for value in (cells[0], cells[2]):
            slot = slots.setdefault(value, len(slots))
            if slot > 65535:
                return None
            refs.extend(slot.to_bytes(2, "big"))
    if len(refs) + 8 * (len(slots) - 1) >= original_size:
        return None
    pool = b"".join(bytes.fromhex(value) for value in slots if value is not None)
    return {"pool": base64.b64encode(pool).rstrip(b"=").decode("ascii"),
            "refs": base64.b64encode(refs).rstrip(b"=").decode("ascii")}


def _row_identifiers(rows, original_size):
    """Use actual input positions when a dictionary of IDs would overflow."""
    # One eight-byte id and a three-byte target per row. The existing byte
    # budget leaves the all-ones target outside the range of row positions.
    limit = min(original_size - 1, _MEMORY_PACKET_BYTES * 3 // 4)
    if 11 * len(rows) > limit:
        return None
    positions = {cells[0]: i for i, cells in enumerate(rows, 1)}
    identifiers, targets = bytearray(), bytearray()
    for cells in rows:
        identifiers.extend(bytes.fromhex(cells[0]))
        link = cells[2]
        index = 0 if link is None else positions.get(link)
        if index is None:
            targets.extend(b"\xff\xff\xff")
            targets.extend(bytes.fromhex(link))
        else:
            targets.extend(index.to_bytes(3, "big"))
        if len(identifiers) + len(targets) > limit:
            return None
    return {"by_row": base64.b64encode(identifiers).rstrip(b"=").decode("ascii"),
            "targets": base64.b64encode(targets).rstrip(b"=").decode("ascii")}


def _sparse_identifiers(rows, original_size):
    """Keep all IDs and only the positions that actually carry a target."""
    remaining = min(original_size - 1, _MEMORY_PACKET_BYTES * 3 // 4) - 8 * len(rows)
    if remaining < 0:
        return None
    links = bytearray()
    for index, cells in enumerate(rows):
        if cells[2] is not None:
            remaining -= 11
            if remaining < 0:
                return None
            links.extend(index.to_bytes(3, "big"))
            links.extend(bytes.fromhex(cells[2]))
    identifiers = b"".join(bytes.fromhex(cells[0]) for cells in rows)
    return {"by_row":base64.b64encode(identifiers).rstrip(b"=").decode("ascii"),
            "sparse":base64.b64encode(links).rstrip(b"=").decode("ascii")}


def _pack_identifier_column(candidate, *, linked=True):
    """Encode canonical store ids losslessly, keeping zero distinct from a missing link."""
    raw = bytearray()
    rows = candidate["records"]
    for cells in rows:
        identifier, link = cells[0], cells[2] if linked else None
        if linked:
            raw.append(link is not None)
        for value in (identifier,) if link is None else (identifier, link):
            if re.fullmatch("[0-9a-f]{16}", value) is None:
                return False
            raw.extend(bytes.fromhex(value))
    if not linked:
        for cells in rows:
            del cells[0]
        candidate["id_bytes"] = {"unlinked": base64.b64encode(raw).rstrip(b"=").decode("ascii")}
        return True
    # Only allocate the dictionary if the old column and the remaining cells
    # alone would overflow. Noncanonical text still uses the chunk path.
    pooled = None
    if (4 * len(raw) + 2) // 3 + len(json.dumps([r[1:2] + r[3:] for r in rows])) > _MEMORY_PACKET_BYTES:
        pooled = _identifier_pool(rows, len(raw))
        if (len(raw) * 4 > _MEMORY_PACKET_BYTES * 3
                and (pooled is None or len(json.dumps(pooled)) > _MEMORY_PACKET_BYTES)):
            pooled = _row_identifiers(rows, len(raw)) or _sparse_identifiers(rows, len(raw)) or pooled
    for cells in rows:
        del cells[2], cells[0]
    candidate["id_bytes"] = pooled or base64.b64encode(raw).rstrip(b"=").decode("ascii")
    return True


def _pack_identifier_chunks(candidate, *, linked=True):
    """Intern four-scalar pieces in encounter order, leaving comparison to Rust."""
    chunks = {}
    remaining = _MEMORY_PACKET_BYTES
    for cells in candidate["records"]:
        for index in ((0, 2) if linked else (0,)):
            value = cells[index]
            if value is None:
                continue
            # At least a digit and a separator or bracket per reference.
            remaining -= 3 * ((len(value) + 3) // 4)
            if remaining < 0:
                return False
            refs = []
            for start in range(0, len(value), 4):
                chunk = value[start:start+4]
                if chunk not in chunks:
                    try:
                        chunk.encode("utf-8")
                    except UnicodeEncodeError:
                        return False
                    remaining -= len(chunk) + 4
                    if remaining < 0:
                        return False
                    chunks[chunk] = len(chunks)
                refs.append(chunks[chunk])
            cells[index] = refs
    table = _chunk_table(list(chunks), candidate["records"])
    if table is not None:
        candidate["id_chunks"] = table
        return True
    # Large dictionaries make decimal indices expensive even when every
    # piece is shared. Use the smallest whole byte width implied by the
    # dictionary, keeping the same reference and scalar expansion limits.
    width = max(1, ((len(chunks) - 1).bit_length() + 7) // 8)
    for cells in candidate["records"]:
        for index in ((0, 2) if linked else (0,)):
            if cells[index] is not None:
                raw = bytearray()
                for slot in cells[index]:
                    raw.extend(slot.to_bytes(width, "big"))
                cells[index] = base64.b64encode(raw).rstrip(b"=").decode("ascii")
    table = _chunk_table(list(chunks), candidate["records"])
    if table is None:
        return False
    candidate["id_chunks"] = {"binary": table}
    return True


def _chunk_table(table, records):
    # Distinct non-BMP pieces can cost twelve ASCII bytes per scalar.
    # Preserve boundaries exactly, without applying lexical fragmentation.
    budget = _MEMORY_PACKET_BYTES - len(json.dumps(records))
    if budget <= 2:
        return None
    return table if len(json.dumps(table)) <= budget else _utf8_text_table(table, budget)


def _ranked_slots(ids, positions, size):
    # Reuse byte slots while the identifier and position columns fit.
    # A short profile dictionary needs only one, two or four bits per row.
    if (2 <= size <= 16 and len(json.dumps(ids)) + (4*len(positions)+2)//3 > _MEMORY_PACKET_BYTES):
        bits = 1 if size == 2 else 2 if size <= 4 else 4
        packed = bytearray((bits*len(positions)+7)//8)
        for index, slot in enumerate(positions):
            byte, offset = divmod(bits*index,8)
            packed[byte] |= slot << (8-bits-offset)
        return {"count":len(positions),"packed":base64.b64encode(packed).rstrip(b"=").decode("ascii")}
    return base64.b64encode(positions).rstrip(b"=").decode("ascii")


def _share_ranked_runs(candidate):
    """Keep one identifier and link per row, sharing only the non-id slots."""
    if "id_bytes" not in candidate:
        return False
    records, runs = [], []
    for cells in candidate["records"]:
        if records and records[-1] == cells:
            runs[-1] += 1
        else:
            records.append(cells)
            runs.append(1)
    # Interleaving can leave every run a singleton. Reuse the exact tuple
    # at each original position when a byte per position beats the runs.
    if len(records) * 8 > len(candidate["records"]):
        table, positions = {}, bytearray()
        for cells, count in zip(records, runs):
            slot = table.setdefault(tuple(cells), len(table))
            if slot > 255:
                break
            positions.extend(bytes([slot]) * count)
        else:
            if len(table) < len(records):
                unique = list(map(list, table))
                slots = _ranked_slots(candidate["id_bytes"], positions, len(table))
                if len(json.dumps([unique, slots])) < len(json.dumps([records, runs])):
                    candidate.update(records=unique, id_bytes={"ids":candidate["id_bytes"], "slots":slots})
                    return True
    if len(records) == len(candidate["records"]):
        return False
    candidate.update(records=records, id_bytes={"ids":candidate["id_bytes"], "runs":runs})
    return True


def _pack_ranking(packet, ranking, *, coded):
    """Try positional metadata before asking Python to sort and recode ids."""
    search = "lexical" in ranking
    columns = ("id", "status", "scope", "review_on")
    packed = []
    id_chars = 0
    canonical_lengths = True
    for row in ranking["records"]:
        if (any(type(row.get(key)) is not str for key in columns)
                or (row.get("replaces") is not None and type(row["replaces"]) is not str)):
            return False
        # Only canonical identifiers can share pool entries. Long unrelated
        # strings still decline before allocating chunk references.
        canonical_lengths &= len(row["id"]) == 16 and (row.get("replaces") is None or len(row["replaces"]) == 16)
        id_chars += len(row["id"]) + len(row.get("replaces") or "")
        if not canonical_lengths and (id_chars * 2 + 2) // 3 > _MEMORY_PACKET_BYTES:
            return False
        packed.append([*(row[key] for key in columns), row.get("replaces")])
        if search:
            packed[-1].append(row["slot"])
    candidate = {**ranking, "records": packed, "packed": True}
    envelope = candidate if packet is ranking else {**packet, "ranking": candidate}

    def fits(compress_text):
        return (len(json.dumps(envelope, allow_nan=False)) <= _MEMORY_PACKET_BYTES
                or (search and compress_text and _fit_lexical(envelope, candidate)))

    raw_fits = id_chars <= _MEMORY_PACKET_BYTES
    if not (raw_fits and fits(coded)):
        candidate["profiles"] = _share_profiles(packed)
        if not (raw_fits and fits(True)):
            if coded or not (_pack_identifier_column(candidate) or _pack_identifier_chunks(candidate)):
                return False
            if not fits(True) and not (_share_ranked_runs(candidate) and fits(True)):
                return False
    ranking.update(candidate)
    return True


def _compact_recall(packet):
    """Share whole lexical tuples. Retain each row and every replacement edge."""
    if not _oversized_ranking(packet):
        return
    ranking = packet.get("ranking", packet)
    rows = ranking["records"]
    if not ranking.get("sparse"):
        table = {}
        for row in rows:
            parts = (row.pop("body"), row.pop("source"), row.pop("applies_when", ""),
                     *(item["path"] for item in row.pop("source_files", ())))
            row["slot"] = table.setdefault(parts, len(table))
        ranking["lexical"] = list(table)
        if len(json.dumps(packet, allow_nan=False)) <= _MEMORY_PACKET_BYTES:
            return
    if _pack_ranking(packet, ranking, coded=False):
        return
    _encode_ordered_ids(rows)
    if len(json.dumps(packet, allow_nan=False)) <= _MEMORY_PACKET_BYTES:
        return
    if "lexical" in ranking and _fit_lexical(packet, ranking):
        return
    _pack_ranking(packet, ranking, coded=True)


def _scan_response(result):
    """Validate a complete scan and restore optional text slots in original key order."""
    if (set(result) not in ({"records","unreadable"}, {"records","unreadable","scan_texts"})
            or type(result["records"]) is not list
            or type(result["unreadable"]) is not int or result["unreadable"] < 0):
        return None
    if "scan_texts" not in result:
        return result if all(type(row) is dict for row in result["records"]) else None
    rows = _restore_record_text(result["records"], result["scan_texts"], ordered=True)
    return None if rows is None else {"records":rows, "unreadable":result["unreadable"]}


def _restore_keys(rows, layouts):
    if type(layouts) is not list or not layouts:
        return None
    seen, sizes = set(), []
    for keys in layouts:
        if type(keys) is not list or any(type(k) is not str for k in keys):
            return None
        unique, order = set(keys), tuple(keys)
        if len(unique) != len(keys) or not {"id","body","source"} <= unique or order in seen:
            return None
        seen.add(order)
        try:
            sizes.append(sum(len(key.encode("utf-8")) for key in keys))
        except UnicodeEncodeError:
            return None
    records, used, remaining = [], 0, _MEMORY_PACKET_BYTES
    for values in rows:
        if type(values) is not list or not values:
            return None
        slot = values[0]
        if (type(slot) is not int or not 0 <= slot < len(layouts) or slot > used
                or len(values) != len(layouts[slot]) + 1):
            return None
        remaining -= sizes[slot]
        if remaining < 0:
            return None
        if slot == used:
            used += 1
        records.append(dict(zip(layouts[slot], values[1:])))
    return records if used == len(layouts) else None


def _restore_source_files(rows, files):
    """Resolve ordered source slots only on freshly reconstructed record dictionaries."""
    if type(files) is not list or not files:
        return False
    seen = set()
    for file in files:
        if type(file) is not dict or set(file) != {"path","blob"}:
            return False
        path, blob = file["path"], file["blob"]
        if (type(path) is not str or not 1 <= len(path) <= 300 or not path.isprintable()
                or "\\" in path or any(p in ("", ".", "..", ".git") for p in path.split("/"))
                or type(blob) is not str or not re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", blob)):
            return False
        seen.add(tuple(file.items()))
    if len(seen) != len(files):
        return False
    used = 0
    for row in rows:
        if "source_files" not in row:
            continue
        slots = row["source_files"]
        if type(slots) is not list or not 1 <= len(slots) <= 4:
            return False
        group = []
        for slot in slots:
            if type(slot) is not int or not 0 <= slot < len(files) or slot > used:
                return False
            used = max(used, slot + 1)
            group.append(files[slot].copy())
        if len({entry["path"] for entry in group}) != len(group):
            return False
        row["source_files"] = group
    return used == len(files)


def _restore_queries(rows, queries):
    if (type(queries) is not list or not queries
            or any(type(text) is not str or not 1 <= len(text) <= 300 or not text.isprintable()
                   or text != text.strip() for text in queries)
            or len(set(queries)) != len(queries)):
        return False
    used = 0
    for row in rows:
        if "analysis" not in row:
            continue
        analysis = row["analysis"]
        if (not row.get("source_files") or type(analysis) is not dict
                or set(analysis) != {"question","context","inputs"} or type(analysis["inputs"]) is not str
                or not re.fullmatch("[0-9a-f]{64}",analysis["inputs"])):
            return False
        restored = analysis.copy()
        for key in ("question","context"):
            slot = analysis[key]
            if type(slot) is not int or not 0 <= slot < len(queries) or slot > used:
                return False
            used = max(used, slot + 1)
            restored[key] = queries[slot]
        row["analysis"] = restored
    return used == len(queries)


def _restore_profiles(rows, profiles):
    if type(profiles) is not dict or set(profiles) != {"status", "scope", "review_on"}:
        return False
    for name, values in profiles.items():
        if (type(values) is not list or not values or any(type(v) is not str for v in values)
                or len(set(values)) != len(values)):
            return False
        if name == "status" and any(v not in ("active", "approved", "pending", "retired") for v in values):
            return False
        if name == "scope" and any(not re.fullmatch("[a-z][a-z0-9_-]{1,40}", v) for v in values):
            return False
        if name == "review_on":
            try:
                if any(v < "2000-01-01" or date.fromisoformat(v).isoformat() != v for v in values):
                    return False
            except ValueError:
                return False
        used = 0
        for row in rows:
            slot = row.get(name)
            if type(slot) is not int or not 0 <= slot < len(values) or slot > used:
                return False
            used = max(used, slot + 1)
            row[name] = values[slot]
        if used != len(values):
            return False
    return True


def _restore_record_text(rows, texts, *, ordered):
    """Scans are filename-ordered. Selected records retain the supplied relevance order."""
    if type(texts) is dict and set(texts) - {"profiles"} in (
            {"keys","values"}, {"keys","values","files"}, {"keys","values","files","queries"}):
        rows = _restore_keys(rows, texts["keys"])
        if (rows is None or "profiles" in texts and not _restore_profiles(rows, texts["profiles"])
                or "files" in texts and not _restore_source_files(rows, texts["files"])
                or "queries" in texts and not _restore_queries(rows, texts["queries"])):
            return None
        texts = texts["values"]
    if (type(texts) is not list or not texts
            or any(type(text) is not str or not 1 <= len(text) <= 500 for text in texts)
            or len(set(texts)) != len(texts)):
        return None
    records, seen, previous, used = [], set(), "", 0
    for row in rows:
        if type(row) is not dict:
            return None
        identifier = row.get("id")
        if (type(identifier) is not str or not re.fullmatch(r"[0-9a-f]{16}", identifier)
                or (identifier <= previous if ordered else identifier in seen)
                or "body" not in row or "source" not in row):
            return None
        if not ordered:
            seen.add(identifier)
        previous = identifier
        record = row.copy()
        for key, limit in (("body",500), ("source",200), ("applies_when",160), ("not_when",160)):
            if key not in row:
                continue
            slot = row[key]
            if (type(slot) is not int or not 0 <= slot < len(texts) or slot > used
                    or len(texts[slot]) > limit):
                return None
            if slot == used:
                used += 1
            record[key] = texts[slot]
        records.append(record)
    return records if used == len(texts) else None


def _restore_previous(items, previous):
    if (type(previous) is not list or not previous
            or any(type(text) is not str or not 1 <= len(text) <= 160 for text in previous)
            or len(set(previous)) != len(previous)):
        return None
    used, pairs = 0, []
    for row, override in items:
        if override:
            slot = override.get("previously")
            if (len(override) != 1 or type(slot) is not int
                    or not 0 <= slot < len(previous) or slot > used):
                return None
            used = max(used,slot+1)
            override = {"previously":previous[slot]}
        pairs.append([row,override])
    return pairs if used == len(previous) else None


def _selected_response(result, paired):
    if set(result) != {"items", "item_texts"} or type(result["items"]) is not list:
        return None
    items = result["items"]
    if paired and any(type(pair) is not list or len(pair) != 2 or type(pair[1]) is not dict for pair in items):
        return None
    texts = result["item_texts"]
    if paired and type(texts) is dict and "previous" in texts:
        texts = texts.copy()
        items = _restore_previous(items, texts.pop("previous"))
        if items is None:
            return None
    rows = (pair[0] for pair in items) if paired else items
    records = _restore_record_text(rows, texts, ordered=False)
    if records is None:
        return None
    return {"items":[[r,p[1]] for r,p in zip(records, items)] if paired else records}


def _cli_body_ends(payload, rows, records):
    # Joined lexical slots lose the separator between the original body and
    # source. Preserve that offset once per tuple, including trailing spaces.
    if (type(payload["ranking"].get("lexical")) not in (str, dict)
            or not any(row.get("replaces") for row in rows)):
        return
    ends = []
    for row, record in zip(rows, records):
        if row["slot"] == len(ends):
            ends.append(len(record["body"]))
    if len(json.dumps({**payload, "body_ends":ends})) <= _MEMORY_PACKET_BYTES:
        payload["body_ends"] = ends


def _cli_matches(ranking, rows, records, parent_rows, previous):
    """Request all selected positions, without applying the context display limits."""
    from support.native_memory_context import _candidate_context

    if (rows is None or type(parent_rows) is not list or parent_rows
            or (previous is not None and (type(previous) is not dict or previous))):
        return None
    last_id, ordered = "", True
    for row in rows:
        key = row.get("id")
        if (type(key) is not str or not key
                or (row.get("replaces") is not None and type(row["replaces"]) is not str)):
            return None
        ordered = ordered and last_id < key
        last_id = key
    payload = {"ranking":ranking, "all_matches":True}
    try:
        _compact_recall(payload)
        if previous is not None:
            _cli_body_ends(payload, rows, records)
        result = NativeProbe.request("--memory-probe", "recall-context", payload)
    except (OSError, ValueError, RuntimeError):
        return None
    projected = type(result) is dict and "previous" in result
    positions = {k:v for k,v in result.items() if k != "previous"} if projected else result
    decoded = _candidate_context(positions, records, {})
    if not decoded:
        return None if projected else decoded
    parents = decoded.get("parents")
    if projected and (ranking.get("sparse") or not parents
                      or not _checked_previous(result["previous"], parents)):
        return None
    if parents is None:
        # A large reply can omit positions and still retain native ranking.
        parent_rows.extend(records)
    else:
        if parents and not ordered and "missing_parents" not in result:
            # Unordered preloaded rows may contain an earlier duplicate.
            pending = {r["id"]: r for r in parents}
            for row in reversed(records):
                if pending.pop(row["id"], row) is not row:
                    return None
                if not pending:
                    break
        if projected and previous is not None:
            previous.update((row["id"], body) for row,body in zip(parents, result["previous"]))
        parent_rows.extend(parents)
    return decoded["selected"]


def _checked_previous(values, parents):
    if type(values) is not list or len(values) != len(parents):
        return False
    for value, row in zip(values, parents):
        body = row["body"]
        if type(value) is not str:
            return False
        if len(body) > 160:
            if len(value) != 160 or not value.endswith("…") or not body.startswith(value[:-1]):
                return False
        elif value != body:
            return False
    return True


class NativeMemory:
    @staticmethod
    def _source_profile():
        # Git originally inherits fd 0. Never consume or replace live input;
        # admit only a proven EOF-equivalent descriptor and actual UTF-8 locale.
        import os
        if os.name != "posix":
            return False
        import array
        import fcntl
        import locale
        import select
        import stat
        import termios
        try:
            if locale.getpreferredencoding(False).lower().replace("-", "").replace("_", "") != "utf8":
                return False
            actual, null = os.fstat(0), os.stat(os.devnull)
            if stat.S_ISCHR(actual.st_mode) and actual.st_rdev == null.st_rdev:
                return True
            if not stat.S_ISFIFO(actual.st_mode) or actual.st_nlink != 0:
                return False
            available = array.array("i", [0])
            fcntl.ioctl(0, termios.FIONREAD, available, True)
            poll = select.poll()
            poll.register(0, select.POLLIN | select.POLLHUP)
            return available[0] == 0 and any(flags & select.POLLHUP for _, flags in poll.poll(0))
        except (OSError, ValueError, AttributeError):
            return False

    @staticmethod
    def blob(root, path, tracked):
        if type(root) is not type(Path()) or type(path) is not str or type(tracked) is not bool:
            return None
        if not NativeMemory._source_profile():
            return None
        try:
            result = NativeProbe.request("--memory-probe", "blob",
                {"unicode":unicodedata.unidata_version,"root":str(root),"path":path,"tracked":tracked,
                 "stdin_eof":True,"encoding":"utf-8"})
        except (OSError, ValueError, RuntimeError):
            return None
        if type(result) is dict and set(result) == {"decode_error"}:
            raw = result["decode_error"]
            if type(raw) is list and all(type(b) is int and 0 <= b <= 255 for b in raw):
                bytes(raw).decode("utf-8")  # Deliberately outside the availability catch.
            return None
        if type(result) is not dict or set(result) != {"blob"} or type(result["blob"]) is not str:
            return None
        blob = result["blob"]
        if blob and (len(blob) not in (40,64) or any(c not in "0123456789abcdef" for c in blob)):
            return None
        return result

    @staticmethod
    def files(operation, path):
        if operation not in {"record", "scan"} or type(path) is not type(Path()):
            return None
        try:
            result = NativeProbe.request("--memory-probe", operation,
                {"unicode":unicodedata.unidata_version,"path":str(path)})
        except (OSError, ValueError, RuntimeError):
            return None
        if type(result) is not dict:
            return None
        if operation == "record":
            return result if set(result) == {"record"} and (result["record"] is None or type(result["record"]) is dict) else None
        return _scan_response(result)

    @staticmethod
    def recall(scope, today, records, request, summary, paths, *, parent_rows=None, previous=None):
        if (type(scope) is not str or type(today) is not date or type(records) is not list
                or type(request) is not str or type(summary) is not str
                or type(paths) not in (tuple, list)
                or any(type(path) not in (str, type(Path())) for path in paths)
                or any(type(record) is not dict for record in records)):
            return None
        # Reject customized/malformed values before serialization can execute them.
        if not NativeMemory._ordinary(records):
            return None
        context = [request, summary, *map(str, paths)]
        listing = not any(part.strip() for part in context)
        rows = _ranking_rows(records, listing=listing)
        payload = {"unicode":unicodedata.unidata_version, "scope":scope,
                   "today":today.isoformat(), "records":records if rows is None else rows,
                   "context":context}
        if listing and rows is not None:
            payload["sparse"] = True
        if parent_rows is not None:
            return _cli_matches(payload, rows, records, parent_rows, previous)
        try:
            if rows is not None:
                _compact_recall(payload)
            result = NativeProbe.request("--memory-probe", "recall", payload)
        except (OSError, ValueError, RuntimeError):
            return None
        if type(result) is not dict or set(result) != {"indices"}:
            return None
        indices = result["indices"]
        if (type(indices) is not list or any(type(i) is not int or not 0 <= i < len(records) for i in indices)
                or len(indices) != len(set(indices))):
            return None
        return [records[i] for i in indices]

    @staticmethod
    def _ordinary(value, depth=0):
        if depth > 80:
            return False
        if value is None or type(value) in (str,bool,int,float):
            return True
        if type(value) is list:
            return all(NativeMemory._ordinary(item, depth+1) for item in value)
        if type(value) is dict:
            return all(type(key) is str and NativeMemory._ordinary(item, depth+1) for key,item in value.items())
        return False


_BLOB_BINDING = (NativeMemory.blob, NativeMemory.blob.__code__, NativeMemory.blob.__defaults__, {})
_RECALL_BINDING = (NativeMemory.recall, NativeMemory.recall.__code__, NativeMemory.recall.__defaults__,
                   dict(NativeMemory.recall.__kwdefaults__))


def _tracked_batch(project, paths, content):
    if (type(paths) is not tuple or len(paths) not in (1, 2) or not all(type(p) is str for p in paths)
            or (len(paths) == 1 and content is None) or len(set(paths)) != len(paths)
            or type(project) is not type(Path()) or not project.is_absolute()
            or not NativeMemory._source_profile()):
        return None
    try:
        if project.resolve() != project:
            return None
        packet = {
            "unicode": unicodedata.unidata_version, "root": str(project), "paths": list(paths),
            "tracked": True, "stdin_eof": True, "encoding": "utf-8",
        }
        if content is not None:
            packet["content"] = content
        result = NativeProbe.request("--memory-probe", "blob", packet)
    except (OSError, ValueError, RuntimeError):
        return None
    if type(result) is not dict:
        return None
    if set(result) == {"decode_error"}:
        raw = result["decode_error"]
        if type(raw) is list and all(type(b) is int and 0 <= b <= 255 for b in raw):
            bytes(raw).decode("utf-8")
        return None
    if set(result) == {"invalid"} and result["invalid"] is True:
        return result
    rows = result.get("sources")
    hashed = content is not None and set(result) == {"sources", "digest"}
    if type(rows) is not list or not (
        ((set(result) == {"sources"} or hashed) and len(rows) == len(paths))
        or (set(result) == {"sources", "declined"} and result["declined"] is True and len(rows) < len(paths))
    ):
        return None
    files = []
    for path, row in zip(paths, rows):
        if (type(row) is not dict or set(row) != {"path", "blob"}
                or type(row["path"]) is not str or row["path"] != path
                or type(row["blob"]) is not str or len(row["blob"]) not in (40, 64)
                or any(c not in "0123456789abcdef" for c in row["blob"])):
            return None
        files.append({"path": path, "blob": row["blob"]})
    digest = result.get("digest")
    if hashed and type(digest) is str and re.fullmatch("[0-9a-f]{64}", digest):
        return {"sources": files, "digest": digest}
    return {"sources": files}


def _history_rows(rows, fields):
    if type(rows) is not list or not 1 <= len(rows) <= 20 or type(fields) not in (tuple, list):
        return False
    if any(type(key) is not str for key in fields):
        return False
    allowed = set(fields)
    return (all(type(row) is dict and type(row.get("id")) is str and row.keys() <= allowed
                for row in rows)
            and len({row["id"] for row in rows}) == len(rows))


def store_profile(operation, path, **fields):
    if type(path) is not type(Path()):
        return None
    try:
        result = NativeProbe.request("--memory-probe", "store-" + operation,
            {"unicode": unicodedata.unidata_version, "path": str(path), **fields})
    except (OSError, ValueError, RuntimeError):
        return None
    if type(result) is not dict:
        return None
    if "item_texts" in result:
        if operation not in ("recall", "analysis"):
            return None
        if (operation == "analysis" and fields.get("output") is True
                and set(result) in ({"items","item_texts","plans"}, {"items","item_texts","rows"})):
            key = "plans" if "plans" in result else "rows"
            selected = _selected_response({k:v for k,v in result.items() if k != key}, False)
            return None if selected is None else {**selected, key:result[key]}
        return _selected_response(result, operation == "recall" and fields.get("raw") is not True)
    if operation in ("recall", "history") and fields.get("render") is True and set(result) == {"text"}:
        text = result["text"]
        if type(text) is not str or "\n" in text or "\r" in text:
            return None
        try:
            rows = json.loads(text)
        except (ValueError, RecursionError):
            return None
        if operation == "history":
            return text if _history_rows(rows, fields.get("fields")) else None
        if (type(rows) is list
                and all(type(row) is dict and type(row.get("id")) is str
                        and "source_files" not in row for row in rows)):
            return text
        return None
    if operation == "history" and not _history_rows(result.get("items"), fields.get("fields")):
        return None
    return result

def store_items(operation, path, **fields):
    result = store_profile(operation, path, **fields)
    if operation == "history" and fields.get("render") is True and type(result) is str:
        return result
    if (type(result) is dict and set(result) == {"items"} and type(result["items"]) is list
            and all(type(item) is dict and type(item.get("id")) is str for item in result["items"])):
        return result["items"]
    return None
