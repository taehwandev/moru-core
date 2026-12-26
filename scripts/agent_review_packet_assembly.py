"""Owner: deterministic review section packing and source deduplication.
Allowed imports: base64, hashlib, itertools, JSON and the private native transport. Forbidden: source I/O, Git and provider execution.
Callers/tests: ReviewPacket; test_agent_review_packet_assembly.
Verification: whole sections, explicit omissions, added-source fallback.
"""
import base64
import hashlib
import json
from itertools import groupby
from support.native_probe_transport import NativeProbe


def _fits_transport(request):
    # Stop sizing once the ordinary ASCII JSON exceeds the transport budget.
    size = 0
    for part in json.JSONEncoder().iterencode(request):
        size += len(part)
        if size > 1024 * 1024:
            return False
    return True


def _encoded_json(value):
    # Bound the temporary UTF-8 buffer before encoding. The transport
    # separately checks the complete request including its wrapper.
    raw = bytearray()
    try:
        for part in json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).iterencode(value):
            raw.extend(part.encode())
            if len(raw) * 4 > 3 * 1024 * 1024:
                return None
    except UnicodeEncodeError:
        return None
    return base64.b64encode(raw).rstrip(b"=").decode("ascii")


def _compact_pool(request):
    pool = request["line_pool"]
    if not any(not line.isascii() for line in pool) or _fits_transport(request):
        return request
    encoded = _encoded_json(pool)
    if encoded is None:
        return request
    # Old assemblers require line_pool alongside bounded_groups and decline.
    request["line_pool_b64"] = encoded
    del request["line_pool"]
    return request


def _interleaved_indices(indices, *, wide=False):
    # Preserve adjacent runs. Between them, a printable byte names a slot
    # in this segment, independent of the size of the shared line pool.
    packed = []
    radix = ord("~") - ord(" ") + 1
    limit = radix * radix if wide else radix
    for plain, group in groupby(indices, key=lambda entry: type(entry) is int):
        if not plain:
            packed.extend(group)
            continue
        rows = list(group)
        slots, order = {}, bytearray()
        for slot in rows:
            code = slots.setdefault(slot, len(slots))
            if code >= limit:
                break
            if wide:
                order.append(ord(" ") + code // radix)
            order.append(ord(" ") + code % radix)
        else:
            if len(slots) == len(rows) or (wide and len(slots) <= radix):
                packed.extend(rows)
                continue
            entry = {"slots": list(slots), "pairs" if wide else "order": order.decode("ascii")}
            if len(json.dumps([entry])) < len(json.dumps(rows)):
                packed.append(entry)
                continue
        packed.extend(rows)
    return packed


def _pack_diff_runs(groups):
    expected = []
    for indices in groups:
        packed = []
        for slot, run in groupby(indices):
            count = sum(1 for _ in run)
            if count >= 3:
                packed.append([slot, count])
            else:
                packed.extend([slot] * count)
        expected.append(packed)
    if (not 1 <= len(groups) <= 512 or sum(map(len, groups)) > 65536
            or all(len(a) == len(b) for a, b in zip(groups, expected))
            or any(type(i) is not int or not 0 <= i < 2**32 for group in groups for i in group)):
        return expected
    try:
        reply = NativeProbe.request("--completion-probe", "review-packet-diff-runs", {"groups": groups})
        # JSON comparison also distinguishes booleans and floats from integer slots.
        if reply == {"groups": expected} and json.dumps(reply["groups"]) == json.dumps(expected):
            return reply["groups"]
    except Exception:  # Packing is optional, never drop a diff on transport failure.
        pass
    return expected


def _compact_diff_indices(request):
    # Repeated insertions can overflow even with a tiny line pool. Older
    # readers require scalar indices and will decline the entire request.
    if _fits_transport(request):
        return request
    diffs = [diff for diff in request["bounded_groups"]["diffs"] if isinstance(diff["lines"], list)]
    for diff, packed in zip(diffs, _pack_diff_runs([diff["lines"] for diff in diffs])):
        diff["lines"] = packed
    for wide in (False, True):
        if _fits_transport(request):
            break
        for diff in request["bounded_groups"]["diffs"]:
            if isinstance(diff["lines"], list):
                diff["lines"] = _interleaved_indices(diff["lines"], wide=wide)
    return request


def _contract_bodies(groups):
    # Keep grouping by span and choosing the first rendering in the assembler.
    # Only identical redacted bodies share storage, even on the same line.
    rows = groups.get("contract_excerpts", ())
    if len(rows) <= 512:
        return groups
    bodies = {}
    for ordinal, row in enumerate(rows):
        if "symbol" not in row or "occurrences" in row or "symbols" in row:
            return groups
        body = dict(row)
        symbol = body.pop("symbol")
        key = json.dumps(body, ensure_ascii=False, sort_keys=True)
        bodies.setdefault(key, dict(body, occurrences=[]))["occurrences"].append([ordinal, symbol])
        if len(bodies) > 512:
            return groups
    return dict(groups, contract_excerpts=list(bodies.values()))


def _shared_line_pool(request, lookup):
    if not lookup or _fits_transport(request):
        return request
    # A compact pool by itself can fit while its groups overflow. Reuse
    # the original slot order instead of parsing our own encoded bytes.
    pool = request.get("line_pool") or list(lookup)
    groups = request["bounded_groups"]

    def slots(bucket):
        for section in groups[bucket]:
            if isinstance(section["lines"], list):
                yield from section["lines"]

    # Runs and first-use dictionaries name the same literal diff slots as
    # the original order. Never interpret a repeat count as a line slot.
    diffs = set()
    for entry in slots("diffs"):
        if type(entry) is int:
            diffs.add(entry)
        elif isinstance(entry, list):
            diffs.add(entry[0])
        elif isinstance(entry, dict):
            diffs.update(entry["slots"])
        else:
            return request
    sources = set(slots("source_excerpts")) - diffs
    shared = pool.copy()
    for slot in sorted(diffs):
        line = pool[slot]
        if line.startswith(("+", " ")):
            source = lookup.get(line[1:])
            if source in sources and slot < source:
                shared[source] = slot
                sources.remove(source)
    if shared != pool:
        request.pop("line_pool", None)
        request.pop("line_pool_b64", None)
        request["shared_line_pool"] = shared
        if not _fits_transport(request):
            encoded = _encoded_json(shared)
            if encoded is not None:
                del request["shared_line_pool"]
                request["shared_line_pool_b64"] = encoded
    return request


def _assembly_request(packet, groups, fixed, render_output, added_rows):
    available = NativeProbe.available()
    if available:
        groups = _contract_bodies(groups)
    request = {"packet": packet, "groups": groups, "fixed": fixed, "render_output": render_output}
    if not available or _fits_transport(request):
        return request

    # Index only lines already admitted for this packet. An old assembler
    # requires groups or pending and cannot mistake references for source text.
    pool = {}

    def pack(section, bounded):
        if "lines" not in section:
            return section
        lines = section["lines"]
        if bounded:
            # Quotes and separators alone contribute at least three bytes per line.
            width = sum(len(line.encode("utf-8")) for line in lines)
            if width + 3 * len(lines) > packet["max_bytes"]:
                return dict(section, lines={"count": len(lines), "utf8": width})
        return dict(section, lines=[pool.setdefault(line, len(pool)) for line in lines])

    request.pop("groups")
    for key in ("packed_groups", "bounded_groups"):
        pool.clear()
        result = {}
        bounded = key == "bounded_groups"
        for name, rows in groups.items():
            if bounded and name == "source_spans":
                # A huge insertion may disappear, but its small definitions must survive.
                rows = (ReviewAssembly.materialize(row, added_rows) for row in rows)
                name = "source_excerpts"
            result[name] = rows if name == "findings" else [pack(row, bounded) for row in rows]
        request[key] = result
        request["line_pool"] = list(pool)
        if bounded:
            return _shared_line_pool(_compact_diff_indices(_compact_pool(request)), pool)
        if _fits_transport(request):
            break
        del request[key], request["line_pool"]
    return request


def _matches_packet(value, expected):
    # JSON equality must distinguish true from 1 and reject rounded numbers.
    if isinstance(expected, dict):
        return (type(value) is dict and value.keys() == expected.keys()
                and all(_matches_packet(value[key], item) for key, item in expected.items()))
    if isinstance(expected, (list, tuple)):
        return (type(value) is list and len(value) == len(expected)
                and all(_matches_packet(a, b) for a, b in zip(value, expected)))
    return type(value) is type(expected) and value == expected


class ReviewAssembly:
    @staticmethod
    def render_native(packet):
        reply = NativeProbe.request("--review-packet-probe", "render-packet", packet)
        if reply is not None:
            return reply["text"] if isinstance(reply, dict) and isinstance(reply.get("text"), str) else None
        # Oversized ASCII JSON is declined before process launch. Never
        # retry ordinary declines or each intermediate section-size probe.
        if packet.get("packet_sha256") == "0" * 64 or _fits_transport(packet):
            return None
        encoded = _encoded_json(packet)
        if encoded is None:
            return None
        reply = NativeProbe.request("--review-packet-probe", "render-packet-utf8", {"packet_b64": encoded})
        if not isinstance(reply, dict) or set(reply) != {"text"}:
            return None
        text = reply["text"]
        if not isinstance(text, str) or not text.startswith("{\n") or not text.endswith("}\n"):
            return None
        try:
            return text if _matches_packet(json.loads(text), packet) else None
        except (ValueError, RecursionError):
            return None

    @staticmethod
    def materialize(section, added_rows):
        if "lines" in section:
            return section
        rows = added_rows[section["path"]]
        rendered = dict(section, lines=rows[section["start_line"] - 1:section["end_line"]])
        rendered.pop("context_owner", None)
        return rendered

    @staticmethod
    def build_native(packet, groups, fixed, *, render_output, added_rows):
        result = NativeProbe.request("--review-packet-probe", "assemble",
                                     _assembly_request(packet, groups, fixed, render_output, added_rows))
        if result is None:
            return None
        if set(result) == {"error"} and type(result["error"]) is str:
            raise ValueError(result["error"])
        if render_output and set(result) == {"text"} and type(result["text"]) is str:
            text = result["text"]
            if text.startswith("{\n") and text.endswith("}\n") and len(text.encode("utf-8")) <= packet["max_bytes"]:
                return text
        if set(result) == {"packet"} and isinstance(result["packet"], dict):
            output = result["packet"]
            digest = output.get("packet_sha256")
            if (output.get("schema_version") == packet["schema_version"]
                    and output.get("context_only") is True and output.get("no_execution") is True
                    and type(digest) is str and len(digest) == 64
                    and all(char in "0123456789abcdef" for char in digest)):
                return output
        return None

    @staticmethod
    def prioritize(groups, fixed):
        diffs, findings = groups["diffs"], groups["findings"]
        sources = groups["contexts"] + groups["contracts"] + groups["changed"] + groups["helpers"]
        unresolved = [item for item in findings if item[1]["state"] != "resolved"]
        resolved = [item for item in findings if item[1]["state"] == "resolved"]
        pending = diffs + unresolved + sources + resolved
        keep = 128
        if keep < len(pending) <= 4096 and NativeProbe.available():
            flags = [item[1]["state"] == "resolved" for item in findings]
            reply = NativeProbe.request("--completion-probe", "review-packet-priority", {
                "diffs": len(diffs), "sources": len(sources), "resolved": flags,
            })
            # Check the entire permutation, including omitted sections, before touching fixed.
            deferred = [len(diffs) + i for i, flag in enumerate(flags) if flag]
            tail = set(deferred)
            order = [i for i in range(len(pending)) if i not in tail] + deferred
            if (type(reply) is dict and reply == {"order": order, "keep": keep}
                    and type(reply["keep"]) is int and all(type(i) is int for i in reply["order"])):
                slots = diffs + findings + sources
                pending = [slots[i] for i in reply["order"]]
                keep = reply["keep"]
        fixed.extend(dict(item[2], reason="section_count_budget") for item in pending[keep:])
        return pending[:keep]

    @staticmethod
    def build(packet, pending, fixed, render):
        kept = set()
        def size():
            packet['omissions'] = fixed + [item[2] for number, item in enumerate(pending) if number not in kept]
            return len(render(packet).encode('utf-8'))
        if size() > packet['max_bytes']:
            raise ValueError('max_bytes is too small for the packet metadata and omissions')
        added = {f['path'] for f in packet['files'] if f['status'] == 'added'}
        for number, (bucket, section, omission) in enumerate(pending):
            kept.add(number)
            covered = (bucket in ('definitions', 'contracts') and section['path'] in added
                       and any(d['path'] == section['path'] for d in packet['diffs']))
            if covered:
                fixed.append(dict(omission, reason='covered_by_diff'))
                continue
            packet[bucket].append(section)
            if size() > packet['max_bytes']:
                kept.discard(number)
                packet[bucket].pop()
        if size() > packet['max_bytes']:
            raise ValueError('review packet metadata exceeds its output budget')
        body = {key: value for key, value in packet.items() if key != 'packet_sha256'}
        packet['packet_sha256'] = hashlib.sha256(render(body).encode('utf-8')).hexdigest()
        return packet
