"""Owner: NativeMemoryStartup; allowed: stdlib, NativeProbe, memory wire helpers, upkeep profile guards.
Forbidden: normalization/count algorithms, store IO, writes, providers/authority.
Callers/tests: canonical startup_summary_line and native startup-text parity tests.
"""
from datetime import date
import json
import unicodedata

from support.native_memory_upkeep import NativeMemoryUpkeep, _COUNTS, _STARTUP_RENDER_BINDINGS
from support.native_probe_transport import NativeProbe


def _summary_columns(rows):
    from support.native_memory import _pack_identifier_column, _share_ranked_runs

    profiles, packed = {}, []
    for row in rows:
        if (len(row["status"]) > 41 or len(row.get("scope", "")) > 41
                or "id" in row and len(row["review"]) != 10):
            return None
        profile = tuple((k, v) for k, v in row.items() if k not in ("id", "replaces"))
        slot = profiles.setdefault(profile, len(profiles))
        # Inactive rows carry no user fields. Their status distinguishes
        # the placeholder from a live identifier whose value is zero.
        packed.append([row.get("id", "0"*16), slot, row.get("replaces")])
    column = {"records":packed, "profiles":list(map(dict, profiles))}
    if not _pack_identifier_column(column):
        return None
    _share_ranked_runs(column)
    return column


def _summary_request(rows, **fields):
    # Custom adapters must still receive exactly their original arguments.
    original, code, defaults, keywords = _STARTUP_RENDER_BINDINGS["_request"]
    request = NativeMemoryUpkeep._request
    if (request is original and request.__code__ is code and request.__defaults__ is defaults
            and (request.__kwdefaults__ or {}) == keywords):
        from support.native_memory import _MEMORY_PACKET_BYTES, _oversized_ranking, _utf8_text_table

        packet = {"unicode":unicodedata.unidata_version, "records":rows, **fields}
        if _oversized_ranking(packet):
            texts = {}
            budget = _MEMORY_PACKET_BYTES - len(json.dumps(dict(packet, records=[], texts=""))) + 2
            for index, row in enumerate(rows):
                if "id" in row:
                    for key in ("body", "source"):
                        text = row[key]
                        if len(text) > 500:
                            return None
                        row[key] = texts.setdefault(text, len(texts))
                if budget > 2:
                    budget -= len(json.dumps(row)) + (2 if index else 0)
            encoded = _utf8_text_table(list(texts), budget) if budget > 2 else None
            if encoded is None:
                rows = _summary_columns(rows)
                if rows is None:
                    return None
                budget = _MEMORY_PACKET_BYTES - len(json.dumps(dict(packet, records=rows, texts=""))) + 2
                encoded = _utf8_text_table(list(texts), budget) if budget > 2 else None
            if encoded is None:
                return None
            fields["texts"] = encoded
    return request("upkeep-startup-text", rows, **fields)


class NativeMemoryStartup:
    @staticmethod
    def hints(records, today, statuses, *, render=False):
        if (type(render) is not bool or not NativeMemoryUpkeep._profile(records, ("status",))
                or type(statuses) is not frozenset or any(type(s) is not str for s in statuses)):
            return None
        live_count = 0
        for row in records:
            if row["status"] in statuses:
                if not NativeMemoryUpkeep._profile([row], ("id", "body", "scope", "source", "review_on"), links=True):
                    return None
                live_count += 1
        if type(today) is not date:
            return None
        if not live_count:
            counts = dict.fromkeys(_COUNTS, 0)
            return (counts, "") if render else counts
        try:
            if not NativeProbe.available():
                return None
        except (OSError, ValueError, RuntimeError):
            return None
        rows = []
        for record in records:
            row = {"status":record["status"]}
            if record["status"] in statuses:
                row.update({key:record[key] for key in ("id", "body", "scope", "source")},
                           review=record["review_on"],replaces=record.get("replaces"))
            rows.append(row)
        result = _summary_request(rows, today=today.isoformat(), statuses=sorted(statuses),
                                  **({"render":True} if render else {}))
        keys = ({"counts"},{"counts","text"}) if render else ({"counts"},)
        counts = result.get("counts") if type(result) is dict and set(result) in keys else None
        if (type(counts) is dict and set(counts) == set(_COUNTS)
                and all(type(n) is int and 0 <= n <= live_count for n in counts.values())):
            counts = {key:counts[key] for key in _COUNTS}
            if not render:return counts
            text = result.get("text")
            if "text" in result and (type(text) is not str or len(text) > 200
                    or bool(text) != any(counts.values())
                    or text and text.split(" ") != [
                        "Project", "memory", "upkeep:",
                        *(f"{key}={value}" for key, value in counts.items())
                    ]):
                return None
            return counts, text
        return None


_HINTS_BINDING = (NativeMemoryStartup.hints,NativeMemoryStartup.hints.__code__,
    NativeMemoryStartup.hints.__defaults__,dict(NativeMemoryStartup.hints.__kwdefaults__ or {}))
