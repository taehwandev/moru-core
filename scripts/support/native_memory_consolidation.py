"""Typed grouping transport; custom normalization and report values stay local.

Owner: NativeMemoryConsolidation. Allowed: stdlib/NativeProbe/memory row encoding/typed upkeep and
review decoders, supplied normalizer. Forbidden: grouping algorithms, store IO/writes.
Callers/tests: consolidation group helpers and native consolidation tests.
"""
import json
import unicodedata

from support.native_probe_transport import NativeProbe
from support.native_memory import (_MEMORY_PACKET_BYTES, _bounded_text_table, _encode_ordered_ids,
                                   _oversized_ranking, _pack_identifier_chunks, _pack_identifier_column,
                                   _share_profiles, _share_ranked_runs)
from support import native_memory_upkeep as upkeep
from support import native_memory_review as review


def _bindings_match(owner, bindings):
    return all(getattr(owner,name,None) is original and original.__code__ is code
               and original.__defaults__ is defaults
               for name,(original,code,defaults) in bindings.items())


def _report_packet(records, threshold, *, relations=False):
    if (type(records) is not list or type(threshold) is not float or threshold != 0.8
            or any(current is not binding[0] or current.__code__ is not binding[1]
                   or current.__defaults__ is not binding[2] for current,binding in
                   ((NativeMemoryConsolidation.groups,_GROUPS_BINDING),
                    (NativeMemoryConsolidation.raw_groups,_RAW_GROUPS_BINDING)))):
        return None, False
    if not records:
        return {"duplicates":[],"shared_sources":[],**({"findings":[]} if relations else {})}, False
    try:
        if not NativeProbe.available():
            return None, False
    except (OSError, ValueError, RuntimeError):
        return None, False
    required = ("id", "scope", "body", "source")
    if any(type(record) is not dict or any(type(key) is not str for key in record)
           or any(type(record.get(key)) is not str for key in required)
           or (relations and record.get("replaces") is not None and type(record["replaces"]) is not str)
           for record in records):
        return None, False
    rows = [{key:record[key] for key in required} for record in records]
    if relations:
        for row,record in zip(rows,records): row["replaces"] = record.get("replaces")
    try:
        packet = {"unicode":unicodedata.unidata_version,"records":rows,**({"relations":True} if relations else {})}
        _share_group_text(packet)
        result = NativeProbe.request("--memory-probe", "report-text-groups", packet)
        if relations and "texts" in packet and type(result) is dict and set(result) == {"positions"}:
            result = _expand_positions(result["positions"], len(records), relations_only=True)
    except (OSError, ValueError, RuntimeError):
        return None, True
    return result, True


def _relation_profile():
    return (_bindings_match(NativeMemoryConsolidation,_REPORT_BINDINGS)
            and _bindings_match(upkeep.NativeMemoryUpkeep,upkeep._REPLACEMENT_BINDINGS))


def _relation_result(records, result):
    if type(result) is not dict or set(result) != {"duplicates","shared_sources","findings"}:
        return None
    groups = NativeMemoryConsolidation._report_result(records,
        {key:result[key] for key in ("duplicates","shared_sources")})
    replacements = upkeep.NativeMemoryUpkeep._replacement_result(records,{"findings":result["findings"]})
    return None if groups is None or replacements is None else (groups,replacements)


_CONDITIONS = ("applies_when", "not_when")
_BASE_FIELDS = ("id", "scope", "body", "source", "review_on")
_DECISION_FIELDS = _BASE_FIELDS + _CONDITIONS


def _portable_conditions(records):
    for row in records:
        for key in _CONDITIONS:
            if key in row:
                if type(row[key]) is not str:
                    return False
                try:
                    row[key].encode("utf-8")
                except UnicodeEncodeError:
                    return False
    return True


def _fit_group_text(packet):
    budget = _MEMORY_PACKET_BYTES - len(json.dumps({**packet, "texts": []})) + 2
    if budget < 2:
        return False
    if len(json.dumps(packet["texts"])) <= budget:
        return True
    compact = _bounded_text_table(packet["texts"], budget)
    if compact is None:
        return False
    packet["texts"] = compact
    return True


def _fit_group_rows(packet):
    if _fit_group_text(packet):
        return True
    # Preserve identifiers even when repeated field names crowd out the text
    # table. A status alone keeps inactive rows in the date index space.
    keys = ("id", "scope", "body", "source", "replaces", "status", "review")
    packed = [[row[k] for k in keys if k in row] if "id" in row else row["status"]
              for row in packet["records"]]
    candidate = {**packet, "packed": True, "records": packed}
    if not _fit_group_text(candidate) and not _fit_group_identifiers(candidate):
        return False
    packet.update(candidate)
    return True


def _fit_group_identifiers(candidate):
    packed = candidate["records"]
    if "review" in candidate:
        # Use the same id/profile/link prefix as recall. Inactive positions
        # still contain just their status and have no text or profile slots.
        packed = [cells for cells in packed if type(cells) is list]
        for cells in packed:
            identifier, scope, body, source, link, status, review_on = cells
            cells[:] = [identifier, status, scope, review_on, link, body, source]
        candidate["profiles"] = _share_profiles(packed)
        if _fit_group_text(candidate):
            return True
    elif candidate.get("relations"):
        for cells in packed:
            cells.insert(2, cells.pop())
    linked = "review" in candidate or bool(candidate.get("relations"))
    column = {"records": packed}
    if not (_pack_identifier_column(column, linked=linked) or _pack_identifier_chunks(column, linked=linked)):
        return False
    column.pop("records")
    candidate.update(column)
    if _fit_group_text(candidate):
        return True
    if "id_bytes" not in column:
        return False
    if "review" not in candidate:
        # Direct grouping has no status/date profile. Use an exact scope
        # table so only bounded numeric slots are repeated by the decoder.
        scopes = {}
        for cells in packed:
            if len(cells) > 1:
                if len(cells[0]) > 41:
                    return False
                cells[0] = scopes.setdefault(cells[0], len(scopes))
        if not _share_ranked_runs(candidate):
            return False
        candidate["id_bytes"] = {"group_rows":candidate["id_bytes"], "scopes":list(scopes)}
        return _fit_group_text(candidate)
    # Only the live profile and two text slots repeat. Keep every original
    # identifier and link, and retain inactive positions for the date buckets.
    active = {"records": packed, "id_bytes": column["id_bytes"]}
    if not _share_ranked_runs(active):
        return False
    inactive = [[i, row] for i, row in enumerate(candidate["records"]) if type(row) is str]
    candidate.update(records=active["records"], id_bytes={"active": active["id_bytes"], "inactive": inactive})
    return _fit_group_text(candidate)


def _share_group_text(packet):
    if not _oversized_ranking(packet):
        return
    # Original conditions stay with the renderer. Keep the lexical table
    # before any fragment/UTF-8 compression for binding projected entries.
    table = {}
    for row in packet["records"]:
        for key in ("body", "source"):
            if key in row:
                row[key] = table.setdefault(row[key], len(table))
        for key in _CONDITIONS:
            row.pop(key, None)
    texts = packet["texts"] = list(table)
    packet.pop("assemble", None)
    days = packet.get("review", {}).pop("render_days", None)
    if not _fit_group_rows(packet):
        # Ordered codes can select rows but cannot render original IDs.
        if _encode_ordered_ids(packet["records"]):
            _fit_group_rows(packet)
    elif days is not None and len(json.dumps({**packet, "entry_days": days})) <= _MEMORY_PACKET_BYTES:
        packet["entry_days"] = days
        return texts
    return None


def _restore_entry_text(result, texts):
    """Resolve private text slots before the existing per-record field checks."""
    if type(result) is not dict:
        return None
    if set(result) == {"review", "relations"}:
        return result
    if texts is None or set(result) != {"review", "relations", "date_entries",
                                        "group_entries", "replacement_entries"}:
        return None

    def entries(rows):
        if type(rows) is not list:
            raise ValueError
        restored = []
        for row in rows:
            if type(row) is not dict or any(type(row.get(k)) is not int or not 0 <= row[k] < len(texts)
                                             for k in ("body", "source")):
                raise ValueError
            restored.append(dict(row, body=texts[row["body"]], source=texts[row["source"]]))
        return restored

    dates, groups = result["date_entries"], result["group_entries"]
    if (type(dates) is not dict or set(dates) != {"expired", "expiring"}
            or type(groups) is not dict or set(groups) != {"duplicate_groups", "shared_source_groups"}
            or any(type(bucket) is not list or any(type(g) is not dict or "records" not in g for g in bucket)
                   for bucket in groups.values())):
        return None
    return dict(result, date_entries={k:entries(v) for k, v in dates.items()},
                replacement_entries=entries(result["replacement_entries"]),
                group_entries={k:[dict(g, records=entries(g["records"])) for g in bucket]
                               for k, bucket in groups.items()})


def _expand_positions(columns, count, *, relations_only=False):
    """Expand bounded spans before the usual review and relation checks."""
    if type(columns) is not list or len(columns) != (3 if relations_only else 6):
        return None
    duplicates, sources, links = columns[-3:]

    def positions(value, remaining):
        if type(value) is list and len(value) <= remaining:
            return value
        if type(value) is not dict or set(value) != {"first", "last"}:
            raise ValueError
        start, end = value["first"], value["last"]
        if (any(type(i) is not int or not 0 <= i < count for i in (start, end))
                or not 8 <= abs(end-start) + 1 <= remaining):
            raise ValueError
        step = 1 if start < end else -1
        return list(range(start, end + step, step))

    def groups(bucket):
        if type(bucket) is not list:
            raise ValueError
        remaining = count
        result = []
        for group in bucket:
            members = positions(group, remaining)
            remaining -= len(members)
            result.append(members)
        return result

    review = None if relations_only else {
        key:positions(value, count) for key,value in zip(("live","expired","expiring"), columns[:3])}
    live_count = count if relations_only else len(review["live"])
    if type(links) is dict:
        if (set(links) != {"targets","count"} or type(links["targets"]) is not list
                or len(links["targets"]) != live_count or type(links["count"]) is not int
                or not 0 < links["count"] <= live_count):
            return None
        pairs = []
        for index, members in enumerate(links["targets"]):
            if members is None:
                continue
            if type(members) is int:
                members = [members]
            elif type(members) is not list or len(members) < 2:
                return None
            pairs.append([index, members])
        if len(pairs) != links["count"]:
            return None
        links = pairs
    # Tied target ids may share replacements. Keep those lists explicit so
    # repeated spans cannot multiply the number of decoded links.
    if (type(links) is not list or len(links) > count
            or any(type(pair) is not list or len(pair) != 2 or type(pair[1]) is not list for pair in links)):
        return None
    relations = {"duplicates":groups(duplicates), "shared_sources":groups(sources),
                 "findings":[{"index":i, "replacements":r} for i,r in links]}
    return relations if relations_only else {"review":review,"relations":relations}


def _plan_packet(records, today, within_days, statuses, threshold, *, render_dates=False):
    if (not _relation_profile() or not _bindings_match(NativeMemoryConsolidation,_PLAN_BINDINGS)
            or not _bindings_match(review.NativeMemoryReview,review._REVIEW_BINDINGS)
            or not _bindings_match(review.NativeMemoryUpkeep,review._UPKEEP_REVIEW_BINDINGS)
            or review.date is not review._NATIVE_DATE or review.timedelta is not review._NATIVE_DELTA
            or type(today) is not review._NATIVE_DATE or type(within_days) is not int
            or type(statuses) is not frozenset or any(type(status) is not str for status in statuses)
            or type(threshold) is not float or threshold != 0.8):
        return None, False
    rows = upkeep.NativeMemoryUpkeep._selection_rows(records, statuses)
    if rows is None:
        return None, False
    horizon = today + review.timedelta(days=within_days)
    live = [record for row,record in zip(rows, records) if "id" in row]
    if not upkeep.NativeMemoryUpkeep._profile(live,("scope","body","source","review_on"),links=True):
        return None, False
    if not records:
        return {"review":{"live":[],"expired":[],"expiring":[]},
                "relations":{"duplicates":[],"shared_sources":[],"findings":[]}}, False
    try:
        if not NativeProbe.available():
            return None, False
    except (OSError, ValueError, RuntimeError):
        return None, False
    try:
        review_fields = {"today":today.isoformat(), "horizon":horizon.isoformat(),
                         "statuses":sorted(statuses)}
        if render_dates:
            review_fields["render_days"] = within_days
        assemble = render_dates and _portable_conditions(live)
        for row, record in zip(rows, records):
            if "id" not in row:
                continue
            row.update(scope=record["scope"], body=record["body"], source=record["source"],
                       review=record["review_on"], replaces=record.get("replaces"))
            if assemble:
                row.update((key, record[key]) for key in _CONDITIONS if key in record)
        packet = {"unicode":unicodedata.unidata_version,"records":rows,
                  **({"assemble":True} if assemble else {}), "review":review_fields}
        texts = _share_group_text(packet)
        result = NativeProbe.request("--memory-probe", "report-text-groups", packet)
        if "texts" in packet:
            if type(result) is dict and set(result) == {"positions"}:
                result = _expand_positions(result["positions"], len(records))
            else:
                result = _restore_entry_text(result, texts)
    except (OSError, ValueError, RuntimeError):
        return None, True
    return result, True


class NativeMemoryConsolidation:
    @staticmethod
    def report_groups(records, threshold=0.8):
        result, attempted = _report_packet(records,threshold)
        return NativeMemoryConsolidation._report_result(records,result), attempted

    @staticmethod
    def report_relations(records, threshold=0.8):
        if not _relation_profile():
            return None, False
        result, attempted = _report_packet(records,threshold,relations=True)
        return _relation_result(records,result), attempted

    @staticmethod
    def report_plan(records, today, within_days, statuses, threshold=0.8, *, render_dates=False):
        result, attempted = _plan_packet(records,today,within_days,statuses,threshold,render_dates=render_dates)
        return _decode_plan(result, records, today, within_days, statuses, render_dates), attempted

    @staticmethod
    def _report_result(records, result):
        if type(result) is not dict or set(result) != {"duplicates","shared_sources"}:
            return None
        groups = [NativeMemoryConsolidation._result(records,{"groups":result[key]})
                  for key in ("duplicates","shared_sources")]
        return None if any(group is None for group in groups) else tuple(groups)

    @staticmethod
    def raw_groups(operation, records, threshold=0.8):
        if (operation not in ("duplicate-groups", "shared-source-groups")
                or type(records) is not list or type(threshold) is not float or threshold != 0.8
                or NativeMemoryConsolidation.groups is not _GROUPS_BINDING[0]
                or NativeMemoryConsolidation.groups.__code__ is not _GROUPS_BINDING[1]
                or NativeMemoryConsolidation.groups.__defaults__ is not _GROUPS_BINDING[2]):
            return None, False
        if not records:
            return [], False
        try:
            if not NativeProbe.available():
                return None, False
        except (OSError, ValueError, RuntimeError):
            return None, False
        duplicate = operation == "duplicate-groups"
        required = ("id", "scope", "body") if duplicate else ("id", "source")
        if any(type(record) is not dict or any(type(key) is not str for key in record)
               or any(type(record.get(key)) is not str for key in required) for record in records):
            return None, False
        rows = [{key:record[key] for key in required} for record in records]
        try:
            packet = {"unicode":unicodedata.unidata_version,"records":rows}
            _share_group_text(packet)
            result = NativeProbe.request("--memory-probe",
                "duplicate-text-groups" if duplicate else "shared-source-text-groups", packet)
        except (OSError, ValueError, RuntimeError):
            return None, True
        return NativeMemoryConsolidation._result(records, result), True

    @staticmethod
    def groups(operation, records, normalizer, threshold=0.8):
        if (operation not in ("duplicate-groups", "shared-source-groups")
                or type(records) is not list or type(threshold) is not float or threshold != 0.8):
            return None
        required = ("id", "scope", "body") if operation == "duplicate-groups" else ("id", "source")
        if any(type(record) is not dict or any(type(key) is not str for key in record)
               or any(type(record.get(key)) is not str for key in required) for record in records):
            return None
        if not records:
            return []
        rows = []
        for record in records:
            row = {"id": record["id"]}
            if operation == "duplicate-groups":
                row.update(scope=record["scope"], tokens=sorted(normalizer(record["body"])))
            else:
                row["source"] = normalizer(record["source"])
            rows.append(row)
        try:
            result = NativeProbe.request("--memory-probe", operation,
                {"unicode": unicodedata.unidata_version, "records": rows})
        except (OSError, ValueError, RuntimeError):
            return None
        return NativeMemoryConsolidation._result(records, result)

    @staticmethod
    def _result(records, result):
        if type(result) is not dict or set(result) != {"groups"} or type(result["groups"]) is not list:
            return None
        seen = set()
        previous = None
        for group in result["groups"]:
            if (type(group) is not list or len(group) < 2
                    or any(type(i) is not int or not 0 <= i < len(records) for i in group)
                    or len(group) != len(set(group)) or seen.intersection(group)):
                return None
            seen.update(group)
            if any((records[a]["id"], a) > (records[b]["id"], b) for a, b in zip(group, group[1:])):
                return None
            key = (tuple(records[i]["id"] for i in group), min(group))
            if previous is not None and key < previous:
                return None
            previous = key
        return [[records[i] for i in group] for group in result["groups"]]


_GROUPS_BINDING = (NativeMemoryConsolidation.groups, NativeMemoryConsolidation.groups.__code__,
                   NativeMemoryConsolidation.groups.__defaults__)
_RAW_GROUPS_BINDING = (NativeMemoryConsolidation.raw_groups, NativeMemoryConsolidation.raw_groups.__code__,
                       NativeMemoryConsolidation.raw_groups.__defaults__)
_REPORT_BINDINGS = {name:(getattr(NativeMemoryConsolidation,name),
    getattr(NativeMemoryConsolidation,name).__code__,getattr(NativeMemoryConsolidation,name).__defaults__)
    for name in ("report_groups","_report_result","_result")}
_PLAN_BINDINGS = {"report_relations":(NativeMemoryConsolidation.report_relations,
    NativeMemoryConsolidation.report_relations.__code__,NativeMemoryConsolidation.report_relations.__defaults__)}
_REPORT_PLAN_BINDING = (NativeMemoryConsolidation.report_plan, NativeMemoryConsolidation.report_plan.__code__,
    NativeMemoryConsolidation.report_plan.__defaults__, dict(NativeMemoryConsolidation.report_plan.__kwdefaults__))


def _store_entry(row, *, reason=True, replacement=False):
    if type(row) is not dict:
        return False
    fields = set(_BASE_FIELDS)
    fields.update(k for k in _CONDITIONS if k in row)
    if reason:
        fields.add("reason")
        if not row.get("reason"):
            return False
    if any(type(row.get(key)) is not str for key in fields):
        return False
    if replacement:
        links = row.get("replaced_by")
        if type(links) is not list or not links or any(type(link) is not str for link in links):
            return False
        fields.add("replaced_by")
    return fields == row.keys()


def _expand_groups(report):
    """Expand only backward links to decision fields, without sharing mutable rows."""
    known = {}
    for key in ("expired", "expiring", "unfinished_replacements"):
        for row in report[key]:
            if not _store_entry(row, replacement=key == "unfinished_replacements"):
                return None
            fields = {k:row[k] for k in _DECISION_FIELDS if k in row}
            if known.setdefault(row["id"], fields) != fields:
                return None
    expanded = dict(report)
    for key in ("duplicate_groups", "shared_source_groups"):
        seen = set()
        expanded[key] = []
        for group in report[key]:
            if type(group) is not dict or type(group.get("records")) is not list:
                return None
            members = []
            for item in group["records"]:
                if type(item) is str and item in known:
                    row = dict(known[item])
                elif _store_entry(item, reason=False) and item["id"] not in known:
                    row = known[item["id"]] = item
                else:
                    return None
                if row["id"] in seen:
                    return None
                seen.add(row["id"])
                members.append(row)
            expanded[key].append(dict(group, records=members))
    return expanded


def _decode_plan(result, records, today, within_days, statuses, render_dates):
    fields = {"review", "relations"}
    assembled = None
    if (render_dates and type(result) is dict
            and set(result) in (fields | {"report"}, fields | {"linked_report"})):
        linked = "linked_report" in result
        assembled = result["linked_report" if linked else "report"]
        if (type(assembled) is not dict or tuple(assembled) != (
                "today", "within_days", "expired", "expiring", "duplicate_groups",
                "shared_source_groups", "unfinished_replacements")
                or assembled["today"] != today.isoformat()
                or type(assembled["within_days"]) is not int or assembled["within_days"] != within_days
                or not _portable_conditions(records)):
            return None
        if linked:
            if any(type(rows) is not list for key, rows in assembled.items()
                   if key not in ("today", "within_days")):
                return None
            assembled = _expand_groups(assembled)
            if assembled is None:
                return None
        result = {"review":result["review"], "relations":result["relations"],
                  "date_entries":{key:assembled[key] for key in ("expired","expiring")},
                  "group_entries":{key:assembled[key] for key in ("duplicate_groups","shared_source_groups")},
                  "replacement_entries":assembled["unfinished_replacements"]}
    optional = {"date_entries", "replacement_entries", "group_entries"} if render_dates else set()
    if type(result) is not dict or not fields <= set(result) <= fields | optional:
        return None
    selected = review.NativeMemoryReview._decode(result["review"],records,statuses)
    if selected is None:
        return None
    relations = _relation_result(selected[0],result["relations"])
    if relations is None:
        return None
    plan = (selected, relations)
    if render_dates:
        entries = _rendered_entries(selected, relations, result, assembled is not None)
        if assembled is not None and set(entries) == {"expired","expiring","groups","unfinished_replacements"}:
            entries["assembled"] = assembled
        plan += (entries,)
    return plan

def _rendered_entries(selected, relations, result, conditions):
    entries = dict(_date_entries(selected, result.get("date_entries"), conditions) or {})
    replacements = result.get("replacement_entries")
    if _valid_entries([record for record, _ in relations[1]], replacements,
                      [links for _, links in relations[1]], conditions=conditions):
        entries["unfinished_replacements"] = replacements
    groups = _group_entries(relations[0], result.get("group_entries"), conditions)
    if groups is not None:
        entries["groups"] = groups
    return entries


def _date_entries(selected, value, conditions):
    if type(value) is not dict or set(value) != {"expired", "expiring"}:
        return None
    for rows, bucket in zip(selected[1:], ("expired", "expiring")):
        if not _valid_entries(rows, value[bucket], conditions=conditions):
            return None
    return value


def _group_entries(groups, value, conditions):
    if type(value) is not dict or set(value) != {"duplicate_groups", "shared_source_groups"}:
        return None
    buckets = (value["duplicate_groups"], value["shared_source_groups"])
    for members, rendered in zip(groups, buckets):
        if type(rendered) is not list or len(members) != len(rendered):
            return None
        for records, group in zip(members, rendered):
            if (type(group) is not dict or tuple(group) != ("ids", "reason", "records")
                    or type(group["ids"]) is not list
                    or any(type(value) is not str for value in group["ids"])
                    or group["ids"] != [record["id"] for record in records]
                    or type(group["reason"]) is not str or not group["reason"]
                    or not _valid_entries(records, group["records"], with_reason=False, conditions=conditions)):
                return None
    return buckets


def _valid_entries(rows, entries, replacements=None, *, with_reason=True, conditions=False):
    if type(entries) is not list or len(entries) != len(rows):
        return False
    for index, (row, entry) in enumerate(zip(rows, entries)):
        keys = _BASE_FIELDS + tuple(k for k in _CONDITIONS if conditions and k in row)
        order = (*keys, "reason") if with_reason else keys
        if replacements is not None:
            order = (*order, "replaced_by")
        if (type(entry) is not dict or tuple(entry) != order
                or any(type(entry[key]) is not str or type(row.get(key)) is not str
                       or entry[key] != row[key] for key in keys)
                or with_reason and (type(entry["reason"]) is not str or not entry["reason"])):
            return False
        if replacements is not None:
            links = entry["replaced_by"]
            if (type(links) is not list or any(type(link) is not str for link in links)
                    or links != replacements[index]):
                return False
    return True
