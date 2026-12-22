"""Owner: NativeMemoryUpkeep; allowed: stdlib/NativeProbe, memory wire helpers and supplied callbacks.
Forbidden: aggregation, sorting decisions, store IO/writes/providers.
Callers/tests: consolidation helpers and native upkeep parity tests.
"""
import base64
from datetime import date
import json
import re
import unicodedata

from support.native_memory import _MEMORY_PACKET_BYTES, _oversized_ranking, _pack_identifier_column
from support.native_probe_transport import NativeProbe

_COUNTS = ("expired", "exact_duplicates", "shared_source", "unfinished")


def _live_columns(packet):
    """Send every status in order. Only selected rows have an identifier."""
    profiles, slots, ids = {}, bytearray(), bytearray()
    for row in packet["records"]:
        slot = profiles.setdefault(row["status"], len(profiles))
        if slot > 255:
            return False
        slots.append(slot)
        if "id" in row:
            if not re.fullmatch("[0-9a-f]{16}", row["id"]):
                return False
            ids.extend(bytes.fromhex(row["id"]))
        if len(slots) + len(ids) > _MEMORY_PACKET_BYTES * 3 // 4:
            return False
    packet["records"] = {"profiles":list(profiles),
                         "slots":base64.b64encode(slots).rstrip(b"=").decode("ascii"),
                         "ids":base64.b64encode(ids).rstrip(b"=").decode("ascii")}
    return len(json.dumps(packet)) <= _MEMORY_PACKET_BYTES


def _replacement_column(packet):
    # Use the same id/profile/link layout as ranking, with no profile to send.
    rows = packet["records"]
    column = {"records":[[row["id"], None, row["replaces"]] for row in rows]}
    if not _pack_identifier_column(column):
        return None
    packet["records"] = {"id_bytes":column["id_bytes"]}
    if len(json.dumps(packet)) > _MEMORY_PACKET_BYTES:
        return None
    result = NativeProbe.request("--memory-probe", "upkeep-replacements", packet)
    if (type(result) is not dict or set(result) != {"members","count"}
            or type(result["count"]) is not int or type(result["members"]) is not list
            or len(result["members"]) != len(rows)):
        return None
    findings = []
    for i, members in enumerate(result["members"]):
        if type(members) is not list:
            return None
        if members:
            findings.append({"index":i,"replacements":members})
    return {"findings":findings} if len(findings) == result["count"] else None


class NativeMemoryUpkeep:
    @staticmethod
    def _profile(records, fields, links=False):
        return (type(records) is list and all(type(row) is dict
            and all(type(key) is str for key in row)
            and all(type(row.get(key)) is str for key in fields)
            and (not links or row.get("replaces") is None or type(row["replaces"]) is str) for row in records))

    @staticmethod
    def _request(operation, rows, **fields):
        try:
            packet = {"unicode":unicodedata.unidata_version, "records":rows, **fields}
            if operation == "upkeep-live" and _oversized_ranking(packet) and not _live_columns(packet):
                return None
            if operation == "upkeep-replacements" and _oversized_ranking(packet):
                return _replacement_column(packet)
            return NativeProbe.request("--memory-probe", operation, packet)
        except (OSError, ValueError, RuntimeError):
            return None

    @staticmethod
    def _selection_rows(records, statuses):
        if (type(statuses) is not frozenset or any(type(s) is not str for s in statuses)
                or not NativeMemoryUpkeep._profile(records, ("status",))):
            return None
        rows = []
        for record in records:
            row = {"status":record["status"]}
            if record["status"] in statuses:
                if type(record.get("id")) is not str:
                    return None
                row["id"] = record["id"]
            rows.append(row)
        return rows

    @staticmethod
    def _ordered(indices, records):
        return (type(indices) is list and all(type(i) is int and 0 <= i < len(records)
            and type(records[i].get("id")) is str for i in indices)
            and all((records[a]["id"], a) < (records[b]["id"], b) for a,b in zip(indices, indices[1:])))

    @staticmethod
    def live(records, statuses):
        rows = NativeMemoryUpkeep._selection_rows(records, statuses)
        if not rows:
            return rows
        result = NativeMemoryUpkeep._request("upkeep-live", rows, statuses=sorted(statuses))
        if (type(result) is not dict or set(result) != {"indices"}
                or not NativeMemoryUpkeep._ordered(result["indices"], records)
                or len(result["indices"]) != sum(row["status"] in statuses for row in records)
                or any(records[i]["status"] not in statuses for i in result["indices"])):
            return None
        return [records[i] for i in result["indices"]]

    @staticmethod
    def replacements(records):
        if not NativeMemoryUpkeep._profile(records, ("id",), links=True):
            return None
        if not records:
            return []
        result = NativeMemoryUpkeep._request("upkeep-replacements",
            [{"id":row["id"], "replaces":row.get("replaces")} for row in records])
        return NativeMemoryUpkeep._replacement_result(records,result)

    @staticmethod
    def _replacement_result(records, result):
        if type(result) is not dict or set(result) != {"findings"} or type(result["findings"]) is not list:
            return None
        findings = []
        previous = -1
        for item in result["findings"]:
            if type(item) is not dict or set(item) != {"index", "replacements"}:
                return None
            index, members = item["index"], item["replacements"]
            if (type(index) is not int or not previous < index < len(records)
                    or not NativeMemoryUpkeep._ordered(members, records) or not members
                    or not records[index]["id"]
                    or any(records[i].get("replaces") != records[index]["id"] for i in members)):
                return None
            previous = index
            findings.append((records[index], [records[i]["id"] for i in members]))
        return findings

    @staticmethod
    def startup(records, normalizer, parse_date, today, statuses, *, strict_dates=False):
        if (not NativeMemoryUpkeep._profile(records, ("status",))
                or type(statuses) is not frozenset or any(type(s) is not str for s in statuses)):
            return None
        records = [row for row in records if row["status"] in statuses]
        if (not NativeMemoryUpkeep._profile(records, ("id","body","scope","source","review_on"), links=True)
                or type(today) is not date):
            return None
        if not records:
            return dict.fromkeys(_COUNTS, 0), []
        try:
            available = NativeProbe.available()
        except (OSError, ValueError, RuntimeError):
            return None
        if not available:
            return None
        rows = [{"id":row["id"],"body":normalizer(row["body"]),"scope":row["scope"],
                 "source":normalizer(row["source"]),"replaces":row.get("replaces")} for row in records]
        strict_dates = (strict_dates is True and type(parse_date) is type(date.fromisoformat)
                        and parse_date == date.fromisoformat)
        for row, original in zip(rows, records):
            row["review"] = (original["review_on"] if strict_dates
                             else parse_date(original["review_on"]).toordinal())
        result = NativeMemoryUpkeep._request("upkeep-startup-dates" if strict_dates else "upkeep-startup",
            rows, today=today.isoformat() if strict_dates else today.toordinal())
        counts = result.get("counts") if type(result) is dict and set(result) == {"counts"} else None
        if (type(counts) is dict and set(counts) == set(_COUNTS)
                and all(type(n) is int and 0 <= n <= len(records) for n in counts.values())):
            return {key:counts[key] for key in _COUNTS}, rows
        if strict_dates:
            for row in rows:
                row["review"] = parse_date(row["review"]).toordinal()
        return None, rows


_REPLACEMENT_BINDINGS = {name:(getattr(NativeMemoryUpkeep,name),
    getattr(NativeMemoryUpkeep,name).__code__,getattr(NativeMemoryUpkeep,name).__defaults__)
    for name in ("replacements","_profile","_replacement_result")}
_STARTUP_RENDER_BINDINGS = {name:(func,func.__code__,func.__defaults__,dict(func.__kwdefaults__ or {}))
    for name in ("_request","_profile") for func in (getattr(NativeMemoryUpkeep,name),)}
_STARTUP_COUNTS = _COUNTS
