"""Owner: NativeMemoryReview; allowed: stdlib/NativeProbe/typed upkeep guards and memory transport bounds.
Forbidden: date classification, sorting decisions, store IO/writes/providers.
Callers/tests: consolidation review inputs and native review parity tests.
"""
import base64
from datetime import date, timedelta
import json
import re
import unicodedata

from support.native_memory import _MEMORY_PACKET_BYTES, _oversized_ranking
from support.native_memory_upkeep import NativeMemoryUpkeep
from support.native_probe_transport import NativeProbe

_NATIVE_DATE, _NATIVE_DELTA = date, timedelta


def _pack_dates(packet):
    """Send every original position, including inactive rows with no id or date."""
    rows = packet["records"]
    if 10 * len(rows) > _MEMORY_PACKET_BYTES * 3 // 4:
        return False
    profiles, raw = {}, bytearray()
    for row in rows:
        status, review = row.get("status"), row.get("review")
        if status is not None and len(status) > 41:
            return False
        if "id" in row:
            if (not re.fullmatch("[0-9a-f]{16}", row["id"])
                    or type(review) is not str or len(review) != 10):
                return False
            raw.extend(bytes.fromhex(row["id"]))
        else:
            raw.extend(bytes(8))
        slot = profiles.setdefault((status,review), len(profiles))
        if slot > 65535:
            return False
        raw.extend(slot.to_bytes(2, "big"))
    packet["records"] = [{**({"status":s} if s is not None else {}),
                          **({"review":d} if d is not None else {})} for s,d in profiles]
    packet["id_bytes"] = base64.b64encode(raw).rstrip(b"=").decode("ascii")
    return len(json.dumps(packet)) <= _MEMORY_PACKET_BYTES


class NativeMemoryReview:
    @staticmethod
    def _request(operation, records, today, horizon, **fields):
        try:
            packet = {"unicode":unicodedata.unidata_version,"records":records,
                      "today":today.isoformat(),"horizon":horizon.isoformat(),**fields}
            if _oversized_ranking(packet) and not _pack_dates(packet):
                return None
            return NativeProbe.request("--memory-probe", operation, packet)
        except (OSError, ValueError, RuntimeError):
            return None

    @staticmethod
    def _decode(result, records, statuses=None):
        if type(result) is not dict or set(result) != {"live","expired","expiring"}:
            return None
        live = result["live"]
        if statuses is None:
            if (type(live) is not list or len(live) != len(records)
                    or any(type(index) is not int or index != slot for slot, index in enumerate(live))):
                return None
        elif (not NativeMemoryUpkeep._ordered(live, records)
              or len(live) != sum(row["status"] in statuses for row in records)
              or any(records[i]["status"] not in statuses for i in live)):
            return None
        positions = {index:slot for slot,index in enumerate(live)}
        selected = []
        for key in ("expired","expiring"):
            indices = result[key]
            if (type(indices) is not list or any(type(i) is not int or i not in positions for i in indices)
                    or any(positions[a] >= positions[b] for a,b in zip(indices,indices[1:]))):
                return None
            selected.append(indices)
        if set(selected[0]).intersection(selected[1]):
            return None
        return ([records[i] for i in live], *[[records[i] for i in indices] for indices in selected])

    @staticmethod
    def partition(records, today, horizon):
        if (not NativeMemoryUpkeep._profile(records,("id","review_on"))
                or type(today) is not date or type(horizon) is not date):
            return None
        if not records:
            return [], []
        result = NativeMemoryReview._request("review-partition",
            [{"id":row["id"],"review":row["review_on"]} for row in records],today,horizon)
        decoded = NativeMemoryReview._decode(result,records)
        return None if decoded is None else decoded[1:]

    @staticmethod
    def findings_inputs(records, today, within_days, statuses):
        rows = NativeMemoryUpkeep._selection_rows(records, statuses)
        if rows is None or type(today) is not date or type(within_days) is not int:
            return None
        # Ordinary IDs/statuses cannot fail the original preceding filter/sort.
        # Preserve horizon overflow before parsing dates, including empty stores.
        horizon = today + timedelta(days=within_days)
        if not records:
            return [], [], []
        for row, record in zip(rows, records):
            if "id" in row:
                review = record.get("review_on")
                row["review"] = review if type(review) is str else None
        result = NativeMemoryReview._request("review-findings",rows,today,horizon,statuses=sorted(statuses))
        return NativeMemoryReview._decode(result,records,statuses)


_REVIEW_BINDINGS = {name:(getattr(NativeMemoryReview,name),getattr(NativeMemoryReview,name).__code__,
    getattr(NativeMemoryReview,name).__defaults__) for name in ("findings_inputs","partition","_request","_decode")}
_UPKEEP_REVIEW_BINDINGS = {name:(getattr(NativeMemoryUpkeep,name),getattr(NativeMemoryUpkeep,name).__code__,
    getattr(NativeMemoryUpkeep,name).__defaults__) for name in ("live","_profile")}
