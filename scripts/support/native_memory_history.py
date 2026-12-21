"""Typed history-index transport; preserve original record objects and values.

Owner: NativeMemoryHistory. Allowed: stdlib/NativeProbe. Forbidden: traversal/field decisions,
store reads/writes/providers. Caller: project-memory history. Tests: native history.
"""
import unicodedata

from support.native_probe_transport import NativeProbe


class NativeMemoryHistory:
    @staticmethod
    def select(record_id, records, *, fields=None):
        if type(record_id) is not str or type(records) is not list or not records:
            return None
        if fields is not None and (type(fields) is not tuple
                or any(type(key) is not str for key in fields) or len(set(fields)) != len(fields)):
            return None
        links, schemas = [], {}
        for index, record in enumerate(records):
            if (type(record) is not dict or any(type(key) is not str for key in record)
                    or type(record.get("id")) is not str
                    or any(record.get(key) is not None and type(record[key]) is not str
                           and not (key == "replaced_by" and record[key] is False)
                           for key in ("replaces", "replaced_by"))):
                return None
            links.append({key: record[key] for key in ("id", "replaces", "replaced_by") if key in record})
            if fields is not None:
                # Reference only an earlier inline schema, never another reference.
                names = tuple(record)
                first = schemas.setdefault(names, index)
                links[-1]["keys"] = list(names) if first == index else first
        packet = {"unicode":unicodedata.unidata_version,"record_id":record_id,"records":links,"sparse":True}
        if fields is not None:
            packet["fields"] = list(fields)
            if len(schemas) != len(links):
                packet["key_refs"] = True
        try:
            result = NativeProbe.request("--memory-probe", "history", packet)
        except (OSError, ValueError, RuntimeError):
            return None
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
