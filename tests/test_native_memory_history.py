"""Native replacement chains match original history and preserve store admission."""
import base64
import copy
import io
import json
import os
from pathlib import Path
import random
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import agent_project_memory as source
from native_pretool_support import environment, prepare
from support.native_memory_history import NativeMemoryHistory
from support.native_probe_transport import NativeProbe


class HistoryProjectionContractTests(unittest.TestCase):
    def test_distinct_wide_fields_keep_exact_membership_in_one_history_walk(self):
        marker = object()
        rows = []
        for i in range(6000):
            row = dict(id=str(i), replaces=str(i-1), status="active", source=None)
            row.update({f"detail{i}-{n}":marker for n in range(40)})
            if i % 2:
                row["body"] = marker
            rows.append(row)
        random.Random(801).shuffle(rows)
        expected = source._history_reference("7", rows)
        indices = {row["id"]:i for i,row in enumerate(rows)}
        fields = source._HISTORY_FIELDS
        positions = [[i for i,key in enumerate(fields) if key in row] for row in expected]
        reply = {"indices":[indices[row["id"]] for row in expected], "fields":positions}
        with patch.object(source,"_existing"), patch.object(source,"scan_records",return_value=(rows,0)), \
             patch.object(NativeProbe,"request",return_value=reply) as probe:
            with patch.object(source,"_history_reference",side_effect=AssertionError("Python traversal")):
                actual = source._history(Path("."),"7")
            self.assertEqual(expected,actual)
            self.assertEqual(20,len(actual))
            self.assertEqual(list(expected[0]),list(actual[0]))
            self.assertIs(marker,actual[0]["body"])
            self.assertIsNone(actual[0]["source"])
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLessEqual(len(json.dumps(packet)),1024*1024)
            self.assertIs(True,packet["schemas"]["ranges"])
            width = packet["width"]
            private = set()
            for i,row in enumerate(rows):
                start = (4*i+3)*width
                slot = int(packet["columns"][start:start+width],16)
                ends = packet["schemas"]["rows"][slot]
                self.assertEqual(sorted(set(ends)),ends)
                self.assertEqual(0,len(ends)%2)
                keys = {k for a,b in zip(ends[::2], ends[1::2]) for k in range(a,b)}
                self.assertEqual(len(row),len(keys))
                self.assertEqual([k for k in fields if k in row],
                                 [k for k,code in zip(fields,packet["fields"]) if code in keys])
                private.update(keys.difference(packet["fields"]))
            self.assertEqual(40*len(rows),len(private))
            for bad in (None,dict(reply, fields=positions[::-1])):
                probe.reset_mock()
                probe.return_value = bad
                with patch.object(source,"_history_reference",wraps=source._history_reference) as fallback:
                    self.assertEqual(expected,source._history(Path("."),"7"))
                    fallback.assert_called_once()
                probe.assert_called_once()

    def test_common_keys_across_distinct_wide_schemas_preserve_hidden_fields_and_original_values(self):
        marker = object()
        common = {f"opaque{i}":marker for i in range(40)}
        rows = []
        for i in range(14000):
            row = dict(common,id=str(i),replaces=str(i-1),status="active",source=None)
            row[f"variant{i}"] = marker
            if i%2:
                row["body"] = marker
            rows.append(row)
        random.Random(811).shuffle(rows)
        expected = source._history_reference("43",rows)
        ids = {row["id"]:i for i,row in enumerate(rows)}
        indices = [ids[item["id"]] for item in expected]
        fields = source._HISTORY_FIELDS
        positions = [[i for i,key in enumerate(fields) if key in item] for item in expected]
        reply = {"indices":indices,"fields":positions}
        with patch.object(source,"_existing"), patch.object(source,"scan_records",return_value=(rows,0)), \
             patch.object(NativeProbe,"request",return_value=reply) as probe:
            with patch.object(source,"_history_reference",side_effect=AssertionError("Python walk")):
                actual = source._history(Path("."),"43")
            self.assertEqual(expected,actual)
            self.assertEqual(list(expected[0]),list(actual[0]))
            self.assertIs(actual[0]["body"],marker)
            self.assertIsNone(actual[0]["source"])
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLessEqual(len(json.dumps(packet)),1024*1024)
            table = packet["schemas"]
            self.assertEqual(44,len(table["common"]))
            width = packet["width"]
            unique = set()
            for i,row in enumerate(rows):
                start = (4*i+3)*width
                slot = int(packet["columns"][start:start+width],16)
                keys = set(table["common"]).union(table["rows"][slot])
                self.assertEqual(len(row),len(keys))
                self.assertEqual([k for k in fields if k in row],
                                 [k for k,code in zip(fields,packet["fields"]) if code in keys])
                unique.update(keys.difference(table["common"],packet["fields"]))
            self.assertEqual(len(rows),len(unique))
            probe.reset_mock()
            probe.return_value = dict(reply,fields=positions[::-1])
            with patch.object(source,"_history_reference",wraps=source._history_reference) as fallback:
                self.assertEqual(expected,source._history(Path("."),"43"))
                fallback.assert_called_once()
            probe.assert_called_once()

    def test_sparse_schema_keys_keep_history_in_one_request_without_projecting_values(self):
        marker = object()
        rows = []
        for i in range(26000):
            row = dict(id=str(i), replaces=str(i-1), status="active", source="guide")
            row[f"extra{i}"] = marker
            if i % 2:
                row["body"] = marker
            rows.append(row)
        random.Random(39).shuffle(rows)
        expected = source._history_reference("9", rows)
        positions = {row["id"]: i for i, row in enumerate(rows)}
        indices = [positions[item["id"]] for item in expected]
        fields = source._HISTORY_FIELDS
        projection = [[i for i, key in enumerate(fields) if key in item] for item in expected]
        reply = {"indices": indices, "fields": projection}
        with patch.object(source, "_existing"), patch.object(source, "scan_records", return_value=(rows, 0)), \
             patch.object(NativeProbe, "request", return_value=reply) as probe:
            with patch.object(source, "_history_reference", side_effect=AssertionError("Python walk")):
                result = source._history(Path("."), "9")
            self.assertEqual(expected, result)
            self.assertIs(marker, result[0]["body"])
            self.assertEqual(list(expected[0]), list(result[0]))
            probe.assert_called_once()
            protocol, operation, packet = probe.call_args.args
            self.assertEqual(("--memory-probe", "history"), (protocol, operation))
            self.assertLessEqual(len(json.dumps(packet)), 1024 * 1024)
            table = packet["schemas"]
            self.assertEqual(2, table["width"])
            self.assertEqual(len(rows), len(table["rows"]))
            # Check the complete mapping, including unrequested fields on
            # rows that never appear in the twenty-item result.
            keys = dict(zip(fields, packet["fields"]))
            width = packet["width"]
            for i, row in enumerate(rows):
                start = (4*i + 3) * width
                slot = int(packet["columns"][start:start+width], 16)
                raw = base64.b64decode(table["rows"][slot] + "==")
                self.assertEqual(2 * len(row), len(raw))
                for j, key in enumerate(row):
                    code = int.from_bytes(raw[2*j:2*j+2], "big")
                    self.assertEqual(keys.setdefault(key, code), code)
            self.assertEqual(len(keys), len(set(keys.values())))
            for bad in (None, dict(reply, fields=projection[::-1])):
                probe.reset_mock()
                probe.return_value = bad
                with patch.object(source, "_history_reference", wraps=source._history_reference) as fallback:
                    self.assertEqual(expected, source._history(Path("."), "9"))
                fallback.assert_called_once()
                probe.assert_called_once()

    def test_many_distinct_schemas_keep_native_walk_and_ordered_field_projection(self):
        marker = object()
        rows = []
        for i in range(24000):
            optional = {f"extra{bit}":marker for bit in range(14) if (i >> 1) & (1 << bit)}
            if i % 2:
                optional["body"] = marker
            rows.append(dict(id=str(i), replaces=str(i-1), status="active", **optional))
        random.Random(32).shuffle(rows)
        member = "9"
        expected = source._history_reference(member, rows)
        by_id = {r["id"]:i for i, r in enumerate(rows)}
        selected = [by_id[r["id"]] for r in expected]
        fields = source._HISTORY_FIELDS
        projection = [[i for i, key in enumerate(fields) if key in item] for item in expected]
        with patch.object(source, "_existing"), patch.object(source, "scan_records", return_value=(rows,0)), \
             patch.object(NativeProbe, "request", return_value={"indices":selected,"fields":projection}) as probe:
            with patch.object(source, "_history_reference", side_effect=AssertionError("Python walk")):
                result = source._history(Path("."), member)
            self.assertEqual(expected, result)
            self.assertIs(marker, result[0]["body"])
            self.assertEqual(list(expected[0]), list(result[0]))
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLess(len(json.dumps(packet)), 1024*1024)
            table = packet["schemas"]
            keys = table["keys"]
            self.assertEqual(len(rows), len(table["masks"]))
            self.assertEqual(len(keys), len(set(keys)))
            self.assertNotIn("extra", json.dumps(packet))
            # Recover each schema independently from its slot, including
            # unselected rows and fields outside the public projection.
            width = packet["width"]
            for pos, row in enumerate(rows):
                start = (4*pos + 3) * width
                slot = int(packet["columns"][start:start+width], 16)
                mask = table["masks"][slot]
                present = {key for i, key in enumerate(keys) if mask & (1 << i)}
                self.assertEqual(len(row), len(present))
                self.assertEqual([k for k in fields if k in row],
                                 [k for k, code in zip(fields, packet["fields"]) if code in present])
            probe.reset_mock()
            probe.return_value = {"indices":selected, "fields":projection[::-1]}
            self.assertEqual(expected, source._history(Path("."), member))
            probe.assert_called_once()

    def test_shuffled_one_way_history_omits_only_zero_columns_and_keeps_all_links(self):
        rows = [{"id":str(i), "replaces":str(i-1)} for i in range(70000)]
        random.Random(812).shuffle(rows)
        expected = source._history_reference("1", rows)
        positions = {row["id"]:i for i,row in enumerate(rows)}
        indices = [positions[item["id"]] for item in expected]
        with patch.object(NativeProbe, "request", return_value={"indices":indices, "fields":[[0]]*20}) as probe:
            projected = NativeMemoryHistory.select("1", rows, fields=("id",))
            self.assertEqual([{"id":item["id"]} for item in expected], projected)
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertEqual([5,5,0,0], packet["width"])
            self.assertLess(len(json.dumps(packet)), 1024*1024)
            self.assertEqual(1, len(packet["schemas"]))
            stream = packet["columns"]
            self.assertEqual(10*len(rows), len(stream))
            codes = {row["id"]:int(stream[start:start+5], 16)
                     for row,start in zip(rows, range(0, len(stream), 10))}
            self.assertEqual(packet["record_id"], codes["1"])
            for row,start in zip(rows, range(0, len(stream), 10)):
                prior = int(stream[start+5:start+10], 16)
                if row["id"] == "0":
                    self.assertNotEqual(0, prior)
                    self.assertNotIn(prior, codes.values())
                else:
                    self.assertEqual(codes[row["replaces"]], prior)
            probe.return_value = {"indices":indices}
            self.assertEqual([rows[i] for i in indices], NativeMemoryHistory.select("1", rows))
            self.assertEqual([5,5,0], probe.call_args.args[2]["width"])

    def test_large_shuffled_history_retains_explicit_dangling_and_reciprocal_links(self):
        rows = [{"id":str(i), "replaces":str(i-1)} for i in range(70000)]
        rows[23]["replaced_by"] = "missing"
        random.Random(812).shuffle(rows)
        indices = {row["id"]: i for i, row in enumerate(rows)}
        expected = source._history_reference("1", rows)
        self.assertEqual("23", expected[0]["id"])
        selected = [indices[row["id"]] for row in expected]
        with patch.object(source, "_existing"), patch.object(source, "scan_records", return_value=(rows,0)), \
             patch.object(NativeProbe, "request") as probe:
            probe.return_value = {"indices":selected, "fields":[[0,6]]*20}
            with patch.object(source, "_history_reference", side_effect=AssertionError("unexpected replay")):
                self.assertEqual(expected, source._history(Path("."), "1"))
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLessEqual(len(json.dumps(packet)), 1024*1024)
            self.assertEqual([3,3,3,1], packet["width"])
            self.assertIs(packet["binary"], True)
            stream = base64.b64decode(packet["columns"] + "==")
            self.assertEqual(len(rows)*10, len(stream))
            ids = {row["id"]:int.from_bytes(stream[j:j+3], "big")
                   for row,j in zip(rows, range(0, len(stream), 10))}
            self.assertEqual(packet["record_id"], ids["1"])
            self.assertEqual(len(rows), len(set(ids.values())))
            target = indices["23"] * 10
            dangling = int.from_bytes(stream[target+6:target+9], "big")
            self.assertNotIn(dangling, {0, *ids.values()})
            self.assertNotEqual(stream[target+9], stream[indices["1"]*10+9])
            for row in rows:
                row.setdefault("replaced_by", str(int(row["id"]) + 1))
            probe.return_value = {"indices":selected}
            self.assertEqual([rows[i] for i in selected], NativeMemoryHistory.select("1", rows))
            packet = probe.call_args.args[2]
            self.assertEqual([3,3,3], packet["width"])
            stream = base64.b64decode(packet["columns"])
            ids = {row["id"]:int.from_bytes(stream[j:j+3], "big")
                   for row,j in zip(rows, range(0, len(stream), 9))}
            for row,j in zip(rows, range(0, len(stream), 9)):
                for key, start in (("replaces", j+3), ("replaced_by", j+6)):
                    if row[key] in ids:
                        self.assertEqual(ids[row[key]], int.from_bytes(stream[start:start+3], "big"))
            probe.return_value = {"indices":selected, "fields":[]}
            self.assertEqual(expected, source._history(Path("."), "1"))

    def test_bit_rows_preserve_shuffled_history_and_interleaved_fields(self):
        rows = [dict(id=str(i), replaces=str(i-1), replaced_by=str(i+1),
                     **({"body":None} if i % 2 else {})) for i in range(90000)]
        rows[43]["replaced_by"] = "missing"
        random.Random(812).shuffle(rows)
        expected = source._history_reference("1", rows)
        self.assertEqual("43", expected[0]["id"])
        positions = {row["id"]:i for i,row in enumerate(rows)}
        selected = [positions[item["id"]] for item in expected]
        fields = [[0,2,6] if "body" in item else [0,6] for item in expected]
        with patch.object(source, "_existing"), patch.object(source, "scan_records", return_value=(rows,0)), \
             patch.object(NativeProbe, "request", return_value={"indices":selected,"fields":fields}) as probe:
            with patch.object(source, "_history_reference", side_effect=AssertionError("Python walk")):
                self.assertEqual(expected, source._history(Path("."), "1"))
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertIs(packet["bits"], True)
            self.assertEqual([17,17,17,1], packet["width"])
            self.assertLess(len(json.dumps(packet)), 1024*1024)
            raw = base64.b64decode(packet["columns"], validate=True)
            self.assertEqual(7*len(rows), len(raw))
            packed = [int.from_bytes(raw[i:i+7], "big") for i in range(0,len(raw),7)]
            ids = {row["id"]:n >> 35 for row,n in zip(rows,packed)}
            self.assertEqual(len(rows), len(set(ids.values())))
            self.assertEqual(ids["1"], packet["record_id"])
            mask = (1 << 17) - 1
            known = {0, *ids.values()}
            for row, n in zip(rows, packed):
                self.assertEqual("body" in row, packet["fields"][2] in packet["schemas"][n & 1])
                for key, shift in (("replaces",18), ("replaced_by",1)):
                    symbol = (n >> shift) & mask
                    if row[key] in ids:
                        self.assertEqual(ids[row[key]], symbol)
                    else:
                        self.assertNotIn(symbol, known)
            probe.return_value = {"indices":selected}
            self.assertEqual([rows[i] for i in selected], NativeMemoryHistory.select("1", rows))
            self.assertEqual([17,17,17], probe.call_args.args[2]["width"])
            probe.return_value = {"indices":selected,"fields":[]}
            self.assertEqual(expected, source._history(Path("."), "1"))

    def test_positional_history_preserves_every_link_and_schema_in_shuffled_order(self):
        rows = [dict(id=str(i), replaces=str(i-1), replaced_by=str(i+1),
                     **({"body":None} if i % 2 else {})) for i in range(120000)]
        rows[43]["replaced_by"] = "missing"
        random.Random(812).shuffle(rows)
        expected = source._history_reference("1", rows)
        self.assertEqual("43", expected[0]["id"])
        ids = {row["id"]:i for i,row in enumerate(rows, 1)}
        selected = [ids[item["id"]]-1 for item in expected]
        fields = [[i for i,key in enumerate(source._HISTORY_FIELDS) if key in item] for item in expected]
        with patch.object(source, "_existing"), patch.object(source, "scan_records", return_value=(rows,0)), \
             patch.object(NativeProbe, "request", return_value={"indices":selected,"fields":fields}) as probe:
            with patch.object(source, "_history_reference", side_effect=AssertionError("Python walk")):
                self.assertEqual(expected, source._history(Path("."), "1"))
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLess(len(json.dumps(packet)), 1024*1024)
            self.assertIs(packet["positional"], True)
            self.assertEqual([0,17,17,1], packet["width"])
            self.assertEqual(ids["1"], packet["record_id"])
            raw = base64.b64decode(packet["columns"], validate=True)
            self.assertEqual(5*len(rows), len(raw))
            dangling = {}
            for row,j in zip(rows, range(0,len(raw),5)):
                n = int.from_bytes(raw[j:j+5], "big")
                self.assertEqual("body" in row, packet["fields"][2] in packet["schemas"][n & 1])
                for key, code in (("replaces",n >> 18), ("replaced_by",(n >> 1) & 131071)):
                    target = row[key]
                    if target in ids:
                        self.assertEqual(ids[target], code)
                    else:
                        self.assertGreater(code, len(rows))
                        self.assertEqual(dangling.setdefault(target, code), code)
            self.assertEqual(3, len(set(dangling.values())))
            probe.return_value = {"indices":selected}
            self.assertEqual([rows[i] for i in selected], NativeMemoryHistory.select("1", rows))
            self.assertEqual([0,17,17], probe.call_args.args[2]["width"])
            probe.reset_mock()
            for invalid in ("", rows[0]["id"]):
                rows[1]["id"] = invalid
                self.assertIsNone(NativeMemoryHistory.select("1", rows))
            probe.assert_not_called()

    def test_reciprocal_links_restore_shuffled_forks_and_dangling_targets_within_budget(self):
        marker = object()
        rows = [dict(id=str(i), replaces=str(i-1), replaced_by=str(i+1),
                     **({"body":marker} if i % 2 else {})) for i in range(160000)]
        rows[19]["replaced_by"] = None
        rows[47]["replaced_by"] = "lost"
        rows[70]["replaced_by"] = "22"
        rows[88]["replaces"] = "20"
        random.Random(812).shuffle(rows)
        expected = source._history_reference("1", rows)
        self.assertEqual("47", expected[0]["id"])
        positions = {row["id"]: i for i, row in enumerate(rows, 1)}
        indices = [positions[row["id"]] - 1 for row in expected]
        fields = [[i for i, key in enumerate(source._HISTORY_FIELDS) if key in row] for row in expected]
        with patch.object(source, "_existing"), patch.object(source, "scan_records", return_value=(rows, 0)), \
             patch.object(NativeProbe, "request", return_value={"indices":indices, "fields":fields}) as probe:
            with patch.object(source, "_history_reference", side_effect=AssertionError("Python traversal")):
                result = source._history(Path("."), "1")
            self.assertEqual(expected, result)
            self.assertIs(marker, result[0]["body"])
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLessEqual(len(json.dumps(packet)), 1024*1024)
            self.assertEqual([0, 18, 1, 1], packet["width"])
            self.assertEqual(positions["1"], packet["record_id"])
            data = base64.b64decode(packet["columns"], validate=True)
            self.assertEqual(3 * len(rows), len(data))
            forward = dict(packet["forward"])
            dangling = {}
            for index, row in enumerate(rows, 1):
                cell = int.from_bytes(data[3*index-3:3*index], "big")
                prior = cell >> 2
                if cell & 2:
                    self.assertNotIn(prior, forward)
                    forward[prior] = index
                self.assertEqual("body" in row, packet["fields"][2] in packet["schemas"][cell & 1])
                self.assertEqual(positions.get(row["replaces"], len(rows) + 1) > len(rows), prior > len(rows))
                if prior <= len(rows):
                    self.assertEqual(positions[row["replaces"]], prior)
            for index, row in enumerate(rows, 1):
                target = row["replaced_by"]
                actual = forward.get(index)
                if target and target not in positions:
                    self.assertGreater(actual, len(rows))
                    dangling[target] = actual
                else:
                    self.assertEqual(positions.get(target), actual)
            self.assertEqual(2, len(set(dangling.values())))
            probe.return_value = {"indices":indices}
            self.assertEqual([rows[i] for i in indices], NativeMemoryHistory.select("1", rows))
            self.assertEqual([0, 18, 1], probe.call_args.args[2]["width"])
            probe.return_value = {"indices":[True], "fields":[[0]]}
            self.assertEqual(expected, source._history(Path("."), "1"))

    def test_nonreciprocal_history_above_budget_declines_before_probe(self):
        # Every forward link conflicts with the reverse direction.
        count = (1024 * 1024 * 3 // 4) // 5 + 1
        rows = [{"id":str(i), "replaces":str(i-1), "replaced_by":str(i+2)} for i in range(count)]
        random.Random(812).shuffle(rows)
        with patch.object(NativeProbe, "request", side_effect=AssertionError("above budget")):
            self.assertIsNone(NativeMemoryHistory.select("1", rows, fields=("id",)))
            self.assertIsNone(NativeMemoryHistory.select("1", rows))

    def test_shuffled_links_and_interleaved_schemas_keep_one_bounded_request(self):
        count = 60000
        marker = object()
        rows = [dict(id=str(i), replaces=str(i-1) if i else None,
                     replaced_by=str(i+1) if i+1 < count else False,
                     **({"body":marker} if i % 2 else {})) for i in range(count)]
        random.Random(812).shuffle(rows)
        member = str(count // 2)
        expected = source._history_reference(member, rows)
        positions = {r["id"]:i for i,r in enumerate(rows)}
        indices = [positions[r["id"]] for r in expected]

        def request(protocol, operation, packet):
            self.assertEqual(("--memory-probe", "history"), (protocol, operation))
            self.assertLess(len(json.dumps(packet)), 1024 * 1024)
            width, stream = packet["width"], packet["columns"]
            stride = width * (4 if "fields" in packet else 3)
            self.assertEqual(count * stride, len(stream))
            ids = {row["id"]:int(stream[i:i+width], 16)
                   for row,i in zip(rows, range(0, len(stream), stride))}
            self.assertEqual(count, len(set(ids.values())))
            self.assertEqual(ids[member], packet["record_id"])
            for row, start in zip(rows, range(0, len(stream), stride)):
                values = [int(stream[i:i+width], 16) for i in range(start, start+stride, width)]
                self.assertEqual([ids.get(row[k], 0) for k in ("id", "replaces", "replaced_by")], values[:3])
                if "fields" in packet:
                    keys = packet["schemas"][values[3]]
                    self.assertEqual("body" in row, packet["fields"][2] in keys)
            if "fields" in packet:
                return {"indices":indices, "fields":[[0,2,6] if "body" in r else [0,6] for r in expected]}
            return {"indices":indices}

        with patch.object(source, "_existing"), patch.object(source, "scan_records", return_value=(rows,0)), \
             patch.object(NativeProbe, "request", side_effect=request) as probe, \
             patch.object(source, "_history_reference", side_effect=AssertionError("unexpected replay")):
            self.assertEqual(expected, source._history(Path("."), member))
            probe.assert_called_once()
            probe.reset_mock()
            actual = NativeMemoryHistory.select(member, rows)
            self.assertEqual(indices, [positions[r["id"]] for r in actual])
            probe.assert_called_once()
        with patch.object(source, "_existing"), patch.object(source, "scan_records", return_value=(rows,0)), \
             patch.object(NativeProbe, "request", return_value={"indices":indices,"fields":[]}) as probe:
            self.assertEqual(expected, source._history(Path("."), member))
            probe.assert_called_once()

    def test_long_bidirectional_chain_keeps_one_native_walk_after_packed_overflow(self):
        count = 60000
        marker = object()
        rows = [dict(id=str(i), replaces=str(i-1) if i else None,
                     replaced_by=str(i+1) if i+1 < count else False, body=marker)
                for i in range(count)]
        member = rows[count//2]["id"]
        expected = source._history_reference(member, rows)
        indices = list(range(count-1, count-21, -1))
        self.assertEqual([rows[i]["id"] for i in indices], [r["id"] for r in expected])

        def request(protocol, operation, packet):
            self.assertEqual(("--memory-probe", "history"), (protocol, operation))
            self.assertLess(len(json.dumps(packet)), 1024 * 1024)
            self.assertIs(packet["deltas"], True)
            self.assertEqual(count//2 + 1, packet["record_id"])
            values = [0, 0, 0]
            self.assertEqual(count, len(packet["records"]))
            for i, link in enumerate(packet["records"]):
                values = [x+y for x,y in zip(values, link)]
                self.assertEqual([i+1, i, i+2 if i+1 < count else 0], values)
            if "fields" in packet:
                self.assertEqual(0, packet["records"][-1][3])
                return {"indices":indices, "fields":[[0,2,6]]*20}
            return {"indices":indices}

        with patch.object(source, "_existing"), patch.object(source, "scan_records", return_value=(rows, 0)), \
             patch.object(NativeProbe, "request", side_effect=request) as probe, \
             patch.object(source, "_history_reference", side_effect=AssertionError("traversal replay")):
            self.assertEqual(expected, source._history(Path("."), member))
            probe.assert_called_once()
            probe.reset_mock()
            actual = NativeMemoryHistory.select(member, rows)
            self.assertEqual(20, len(actual))
            self.assertTrue(all(item is rows[i] for item, i in zip(actual, indices)))
            probe.assert_called_once()
        with patch.object(source, "_existing"), patch.object(source, "scan_records", return_value=(rows, 0)), \
             patch.object(NativeProbe, "request", return_value={"indices":indices,"fields":[]}) as probe:
            self.assertEqual(expected, source._history(Path("."), member))
            probe.assert_called_once()

    def test_small_chain_with_oversized_names_or_identifiers_still_uses_one_projection(self):
        marker = object()
        wide = "한😀"*60000
        for first, extra in (("a", wide), (wide, "unused")):
            records = [{"id":"x", "body":marker, "replaces":None, extra:object()},
                       {"id":first, "status":"active", "replaced_by":False},
                       {"id":"b", "body":marker, "replaces":first, extra:object()}]
            expected = source._history_reference(first, records)
            self.assertGreater(len(json.dumps([first, extra])), 1024*1024)
            answer = {"indices":[2,1], "fields":[[0,2,6],[0,1]]}
            with patch.object(source, "_existing"), patch.object(source, "scan_records", return_value=(records, 0)), \
                    patch.object(NativeProbe, "request", return_value=answer) as probe, \
                    patch.object(source, "_history_reference", side_effect=AssertionError("Python traversal")):
                actual = source._history(Path("."), first)
                probe.assert_called_once()
                packet = probe.call_args.args[2]
                self.assertLess(len(json.dumps(packet)), 1024 * 1024)
                self.assertIs(packet["key_codes"], True)
                self.assertIs(packet["packed"], True)
                self.assertIs(packet["key_refs"], True)
                links = packet["records"]
                self.assertEqual(0, links[2][3])
                self.assertEqual(links[2][1], packet["record_id"])
                self.assertEqual(0, links[1][2])
                for keys, positions in zip((links[0][3], links[1][3]), answer["fields"]):
                    self.assertEqual(positions, [i for i, code in enumerate(packet["fields"]) if code in keys])
                self.assertEqual(expected, actual)
                self.assertIs(marker, actual[0]["body"])
            for bad in (None, dict(answer, fields=[[0,6],[0,1]])):
                with patch.object(source, "_existing"), patch.object(source, "scan_records", return_value=(records, 0)), \
                     patch.object(NativeProbe, "request", return_value=bad) as probe, \
                     patch.object(source, "_history_reference", wraps=source._history_reference) as fallback:
                    self.assertEqual(expected, source._history(Path("."), first))
                    probe.assert_called_once()
                    fallback.assert_called_once()

    def test_long_links_without_projection_and_already_packed_wide_schemas(self):
        wide = "😀"*90000
        with patch.object(NativeProbe, "request", return_value={"indices":[1,0]}) as probe:
            records = [{"id":wide}, {"id":"b","replaces":wide}]
            result = NativeMemoryHistory.select(wide, records)
            self.assertIs(records[0], result[1])
            packet = probe.call_args.args[2]
            self.assertNotIn("key_codes", packet)
            self.assertEqual(packet["record_id"], packet["records"][1][1])
            self.assertLess(len(json.dumps(packet)), 1024*1024)
            records = [{"id":"a", wide:None}] * 12000
            probe.return_value = {"indices":[11999], "fields":[[0,1]]}
            projected = NativeMemoryHistory.select("a", records, fields=(wide, "id"))
            packet = probe.call_args.args[2]
            self.assertIs(packet["key_codes"], True)
            self.assertEqual(0, packet["records"][-1][3])
            self.assertLess(len(json.dumps(packet)), 1024*1024)
            self.assertEqual([wide, "id"], list(projected[0]))
            self.assertIsNone(projected[0][wide])

    def test_oversize_bidirectional_history_keeps_original_values_and_fits_one_request(self):
        marker = object()
        count = 30000
        records = [{"id": f"{i:016x}", "replaces": f"{i-1:016x}" if i else None,
                    "replaced_by": f"{i+1:016x}" if i+1 < count else False, "body": marker}
                   for i in range(count)]
        start = records[0]["id"]
        expected = source._history_reference(start, records)

        def request(protocol, operation, packet):
            self.assertEqual(("--memory-probe", "history"), (protocol, operation))
            self.assertIs(packet["packed"], True)
            self.assertIs(packet["key_refs"], True)
            rows = packet["records"]
            self.assertEqual([packet["record_id"], 0, rows[1][0], list(records[0])], rows[0])
            self.assertEqual([count, count-1, 0, 0], rows[-1])
            self.assertTrue(all(row[:3] == [i+1, i, i+2] for i, row in enumerate(rows[:-1])))
            encoded = json.dumps(packet, ensure_ascii=True, allow_nan=False)
            self.assertLess(len(encoded), 1024*1024)
            self.assertNotIn(start, encoded)
            self.assertGreater(sum(len(json.dumps({k: v for k, v in r.items() if k != "body"}))
                                   for r in records), 1024*1024)
            return {"indices": list(range(count-1, count-21, -1)), "fields": [[0, 2, 6]]*20}

        with patch.object(source, "_existing"), patch.object(source, "scan_records", return_value=(records, 0)), \
             patch.object(NativeProbe, "request", side_effect=request) as probe, \
             patch.object(source, "_history_reference", side_effect=AssertionError("unexpected traversal")):
            actual = source._history(Path("."), start)
        probe.assert_called_once()
        self.assertEqual(expected, actual)
        self.assertIs(actual[0]["body"], marker)

    def test_packed_duplicates_dangling_targets_and_bad_projection_retain_fallback(self):
        records = [{"id": "a", "replaced_by": "missing"}, {"id": "b", "replaces": "a"},
                   {"id": "a", "replaced_by": False}] + [{"id": "c"}]*12000
        with patch.object(source, "_existing"), patch.object(source, "scan_records", return_value=(records, 0)), \
             patch.object(NativeProbe, "request", return_value={"indices": [2, 0], "fields": [[0], [0]]}) as probe, \
             patch.object(source, "_history_reference", wraps=source._history_reference) as fallback:
            self.assertEqual(["b", "a"], [r["id"] for r in source._history(Path("."), "a")])
            fallback.assert_called_once()
            probe.assert_called_once()
            first, second, last = probe.call_args.args[2]["records"][:3]
            self.assertEqual(first[0], last[0])
            self.assertEqual(first[0], second[1])
            self.assertNotEqual(first[2], last[2])
        with patch.object(NativeProbe, "request", return_value=None) as old:
            self.assertIsNone(NativeMemoryHistory.select("absent", records))
            packet = old.call_args.args[2]
            self.assertNotIn(packet["record_id"], [r[0] for r in packet["records"]])
            self.assertTrue(all(len(r) == 3 for r in packet["records"]))

    def test_checked_member_beyond_history_window_needs_only_one_store_read(self):
        records = [{"id":f"{i:016x}", "body":str(i), "status":"retired", "source":"fixture",
                    **({"replaces":f"{i-1:016x}"} if i else {})} for i in range(30)]
        for position in (0, 9):
            record_id = records[position]["id"]
            expected = source._history_reference(record_id, records)
            self.assertNotIn(record_id, [row["id"] for row in expected])
            packet = {"items":expected, "member":{"id":record_id, "offset":29-position}}
            with patch.object(source, "store_dir", return_value=Path("/synthetic")), \
                    patch.object(NativeProbe, "request", side_effect=[packet]) as probe:
                self.assertEqual(expected, source._history(Path("."), record_id))
                probe.assert_called_once()
                self.assertTrue(probe.call_args.args[2]["require_record"])

    def test_disconnected_or_malformed_capped_member_keeps_explicit_missing_record_error(self):
        record_id = "0"*16
        rows = [{"id":f"{i:016x}", "replaces":f"{i-1:016x}"} for i in range(20, 0, -1)]
        good = {"items":rows, "member":{"id":record_id, "offset":20}}
        for packet in ({"items":rows}, dict(good, extra=True), dict(good, member=None),
                       dict(good, member={"id":"f"*16, "offset":20}),
                       *(dict(good, member={"id":record_id, "offset":v}) for v in (True, 19, 21, 20.0)),
                       dict(good, items=rows[:-1]), dict(good, items=rows[::-1]),
                       dict(good, items=[dict(rows[0], replaces="f"*16), *rows[1:]]),
                       dict(good, items=[*rows[:-1], dict(rows[-1], replaces=rows[0]["id"])])):
            with self.subTest(packet=packet), patch.object(source, "store_dir", return_value=Path("/synthetic")), \
                    patch.object(NativeProbe, "request", side_effect=[packet, {"record":None}]) as probe:
                with self.assertRaisesRegex(ValueError, "missing or invalid"):
                    source._history(Path("."), record_id)
                self.assertEqual(["store-history", "record"], [c.args[1] for c in probe.call_args_list])

    def test_shared_schemas_keep_large_histories_inside_the_existing_wire_limit(self):
        marker = object()
        records = [{"id": f"{i:016x}", "body": marker, "status": "active",
                    "source": "private fixture text", "replaces": f"{i-1:016x}" if i else None,
                    "created_at": "today", "scope": "task", "review_on": "2099-12-31",
                    "schema_version": 1, "digest": "digest", "applies_when": None}
                   for i in range(6000)]
        start = records[0]["id"]
        expected = source._history_reference(start, records)

        def request(protocol, operation, packet):
            self.assertEqual(("--memory-probe", "history"), (protocol, operation))
            self.assertIs(packet["key_refs"], True)
            rows = packet["records"]
            self.assertEqual(list(records[0]), rows[0]["keys"])
            self.assertTrue(all(type(row["keys"]) is int and row["keys"] == 0 for row in rows[1:]))
            compact = json.dumps(packet, ensure_ascii=True, allow_nan=False)
            self.assertNotIn("private fixture text", compact)
            self.assertLess(len(compact), 1024*1024)
            expanded = {**packet, "records": [dict(row, keys=rows[0]["keys"]) for row in rows]}
            del expanded["key_refs"]
            self.assertGreater(len(json.dumps(expanded)), 1024*1024)
            positions = [i for i, name in enumerate(packet["fields"]) if name in rows[0]["keys"]]
            return {"indices": list(range(5999, 5979, -1)), "fields": [positions] * 20}

        with patch.object(source, "_existing"), patch.object(source, "scan_records", return_value=(records, 0)), \
                patch.object(NativeProbe, "request", side_effect=request) as probe, \
                patch.object(source, "_history_reference", side_effect=AssertionError("traversal replay")):
            actual = source._history(Path("."), start)
        probe.assert_called_once()
        self.assertEqual(expected, actual)
        self.assertIs(actual[0]["body"], marker)
        self.assertIsNone(actual[0]["applies_when"])

    def test_mixed_schema_decline_and_wrong_projection_fall_back_once(self):
        rows = [{"id": "outside", "body": "other", "replaces": None}, {"id": "a", "status": "active"},
                {"id": "b", "body": "later", "replaces": "a"}, {"id": "c", "status": "retired"}]
        expected = source._history_reference("a", rows)
        for reply in (None, {"indices": [2, 1], "fields": [[0, 1], [0, 1]]}):
            with patch.object(source, "_existing"), patch.object(source, "scan_records", return_value=(rows, 0)), \
                    patch.object(NativeProbe, "request", return_value=reply) as probe, \
                    patch.object(source, "_history_reference", wraps=source._history_reference) as fallback:
                self.assertEqual(expected, source._history(Path("."), "a"))
            probe.assert_called_once()
            fallback.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertEqual([list(rows[0]), list(rows[1]), 0, 1], [r["keys"] for r in packet["records"]])

    def test_library_reads_the_member_and_chain_in_one_checked_request(self):
        record_id = "a" * 16
        rows = [{"id":"b"*16, "replaces":record_id}, {"id":record_id, "body":"previous"}]
        with patch.object(source, "store_dir", return_value=Path("/synthetic")), \
             patch.object(NativeProbe, "request", return_value={"items":rows}) as request:
            self.assertEqual(rows, source._history(Path("."), record_id))
            request.assert_called_once()
            _, operation, payload = request.call_args.args
            self.assertEqual("store-history", operation)
            self.assertIs(payload["require_record"], True)
            self.assertEqual(record_id, payload["record_id"])
            self.assertEqual("/synthetic", payload["path"])

    def test_declined_member_scan_and_custom_readers_preserve_missing_record_errors(self):
        record_id = "a" * 16
        calls = []

        def request(protocol, operation, payload):
            calls.append(operation)
            if operation == "record":
                return {"record":None}
            self.assertEqual("store-history", operation)
            return packet

        with patch.object(source, "store_dir", return_value=Path("/synthetic")), \
             patch.object(NativeProbe, "request", side_effect=request):
            with self.assertRaisesRegex(ValueError, "invalid memory id"):
                source._history(Path("."), "../invalid")
            self.assertFalse(calls)
            for packet in (None, {"items":[{"id":record_id, "private":True}]}, {"items":[{"id":"b"*16}]}):
                with self.subTest(packet=packet), self.assertRaisesRegex(ValueError, "missing or invalid"):
                    source._history(Path("."), record_id)
                self.assertEqual(["store-history", "record"], calls)
                calls.clear()
            with patch.object(source, "read_record", return_value=None) as read:
                with self.assertRaisesRegex(ValueError, "missing or invalid"):
                    source._history(Path("."), record_id)
                read.assert_called_once()
            self.assertFalse(calls)

    def test_false_forward_link_uses_reverse_lookup(self):
        records = [{"id":"a","replaced_by":False}, {"id":"b","replaces":"a"}]
        with patch.object(NativeProbe, "request", return_value={"indices":[1,0]}) as probe:
            selected = NativeMemoryHistory.select("a", records)
            self.assertEqual(records, probe.call_args.args[2]["records"])
            self.assertEqual(source._history_reference("a", records),
                             [source._history_fields(row) for row in selected])
            for value in (True, 0, []):
                records[0]["replaced_by"] = value
                self.assertIsNone(NativeMemoryHistory.select("a", records))
            probe.assert_called_once()

    def test_sparse_links_match_reference_and_preserve_explicit_null(self):
        records = [{"id":"a","body":"private"}, {"id":"b","replaces":"a","replaced_by":None}]
        with patch.object(NativeProbe, "request", return_value={"indices":[1,0]}) as probe:
            selected = NativeMemoryHistory.select("a", records)
        packet = probe.call_args.args[2]
        self.assertIs(packet["sparse"], True)
        self.assertEqual([{"id":"a"}, records[1]], packet["records"])
        self.assertEqual(source._history_reference("a", records),
                         [source._history_fields(row) for row in selected])


    def test_partial_field_plan_declines_without_losing_explicit_null_or_opaque_values(self):
        marker = object()
        records = [{"id":"a", "not_when":None, "body":marker}]
        fields = ("id", "source", "body", "not_when")
        with patch.object(NativeProbe, "request") as probe:
            for positions in ([], [0, 2], [0, 1, 2], [0, 2, 2], [0, 3, 2], [False, 2, 3]):
                probe.return_value = {"indices":[0], "fields":[positions]}
                self.assertIsNone(NativeMemoryHistory.select("a", records, fields=fields))
            probe.return_value = {"indices":[0], "fields":[[0, 2, 3]]}
            result = NativeMemoryHistory.select("a", records, fields=fields)
            self.assertEqual(list(result[0]), ["id", "body", "not_when"])
            self.assertIs(result[0]["body"], marker)
            self.assertIsNone(result[0]["not_when"])

    def test_caller_requests_field_plan_without_transporting_metadata_values(self):
        marker = object()
        records = [{"id":"a","body":marker,"unused":object(),"status":"active"}]
        def request(flag, operation, packet):
            self.assertEqual("history", operation)
            self.assertEqual(["id","status","body","source","created_at","retired_at",
                              "replaces","applies_when","not_when"], packet["fields"])
            self.assertEqual(["id","body","unused","status"],packet["records"][0]["keys"])
            self.assertNotIn("body",packet["records"][0])
            return {"indices":[0],"fields":[[0,1,2]]}
        with patch.object(source,"_existing"), patch.object(source,"scan_records",return_value=(records,0)), \
             patch("support.native_memory_history.NativeProbe.request",side_effect=request) as probe:
            actual = source._history(Path("."),"a")
        self.assertEqual(["id","status","body"],list(actual[0]))
        self.assertIs(marker,actual[0]["body"])
        self.assertEqual(1,probe.call_count)

    def test_declined_or_malformed_plan_uses_one_attempt_then_original_projection(self):
        marker = object()
        records = [{"id":"a","status":"active","body":marker}]
        bad = (None, {}, {"indices":[0]}, {"indices":[0],"fields":[]},
               {"indices":[0],"fields":[[]]}, {"indices":[0],"fields":[[0,1]]},
               {"indices":[0],"fields":[[True]]}, {"indices":[0],"fields":[[-1]]},
               {"indices":[0],"fields":[[9]]}, {"indices":[0],"fields":[[2,0]]},
               {"indices":[0],"fields":[[0,0]]}, {"indices":[0],"fields":[[3]]},
               {"indices":[0],"fields":[[0]],"extra":True})
        for reply in bad:
            with self.subTest(reply=reply), patch.object(source,"_existing"), \
                 patch.object(source,"scan_records",return_value=(records,0)), \
                 patch.object(source,"_history_reference",wraps=source._history_reference) as reference, \
                 patch("support.native_memory_history.NativeProbe.request",return_value=reply) as probe:
                result = source._history(Path("."),"a")
                self.assertEqual(["id","status","body"],list(result[0]))
                self.assertIs(marker,result[0]["body"])
                self.assertEqual(1,probe.call_count)
                self.assertEqual(1,reference.call_count)

    def test_custom_projection_fields_and_old_select_signature_keep_legacy_path(self):
        records = [{"id":"a","status":"active","custom":object()}]
        def request(flag, operation, packet):
            self.assertNotIn("fields",packet)
            self.assertNotIn("keys",packet["records"][0])
            return {"indices":[0]}
        with patch.object(source,"_existing"), patch.object(source,"scan_records",return_value=(records,0)), \
             patch("support.native_memory_history.NativeProbe.request",side_effect=request):
            with patch.object(source,"_history_fields",side_effect=lambda row:{"custom":row["custom"]}):
                self.assertIs(records[0]["custom"],source._history(Path("."),"a")[0]["custom"])
            with patch.object(source,"APPLICABILITY_FIELDS",("custom",)):
                self.assertIs(records[0]["custom"],source._history(Path("."),"a")[0]["custom"])
            with patch.object(NativeMemoryHistory,"select",lambda record_id, rows:rows):
                self.assertEqual([{"id":"a","status":"active"}],source._history(Path("."),"a"))

    def test_invalid_field_profiles_decline_before_transport(self):
        with patch("support.native_memory_history.NativeProbe.request",side_effect=AssertionError("bad profile RPC")):
            for fields in (["id"],("id",True),("id","id")):
                self.assertIsNone(NativeMemoryHistory.select("a",[{"id":"a"}],fields=fields))


class NativeMemoryHistoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="native-memory-history-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.entry, self.project = prepare(self.base)
        empty = self.base / "empty"
        empty.mkdir()
        self.env = {**environment(self.base), "PATH": str(empty)}

    def record(self, id, **fields):
        return {"id":id,"body":"body " + id,"source":"checked source","status":"active",**fields}

    def caller(self, id, records, backend="auto", native_required=False):
        with patch.dict(os.environ, {**self.env,"MORU_LAUNCHER_BACKEND":backend}, clear=True), \
             patch.object(source, "_existing"), patch.object(source, "scan_records", return_value=(records, 0)):
            if native_required:
                with patch.object(source, "_history_reference", side_effect=AssertionError("Python traversal replay")):
                    projection_calls = []
                    def observe(frame,event,arg):
                        if event == "call" and frame.f_code is source._history_fields.__code__:
                            projection_calls.append(True)
                    previous = sys.getprofile()
                    sys.setprofile(observe)
                    try:
                        result = source._history(self.project, id)
                    finally:
                        sys.setprofile(previous)
                    self.assertEqual([],projection_calls,"Python field projection replay")
                    return result
            return source._history(self.project, id)

    def parity(self, records, id):
        before = copy.deepcopy(records)
        expected = self.caller(id, records, "python")
        actual = self.caller(id, records, native_required=True)
        self.assertEqual(expected, actual)
        self.assertEqual(records, before)
        return actual

    def test_whole_chain_from_any_member_and_missing_predecessor(self):
        records = [self.record("a"), self.record("b", replaces="a"), self.record("c", replaces="b")]
        for id in ("a", "b", "c"):
            self.assertEqual(["c", "b", "a"], [r["id"] for r in self.parity(records, id)])
        self.assertEqual(["c", "b"], [r["id"] for r in self.parity(records[1:], "b")])

    def test_explicit_next_wins_even_when_dangling_and_forks_keep_input_order(self):
        records = [self.record("a", replaced_by="missing"), self.record("b", replaces="a")]
        self.assertEqual(["a"], [r["id"] for r in self.parity(records, "a")])
        records[0]["replaced_by"] = ""
        records.append(self.record("c", replaces="a"))
        self.assertEqual(["c", "a"], [r["id"] for r in self.parity(records, "a")])

    def test_duplicate_ids_use_last_row_but_first_dictionary_position(self):
        records = [self.record("a"), self.record("b", replaces="missing"),
                   self.record("c", replaces="a"), self.record("b", replaces="a")]
        self.assertEqual(["c", "a"], [r["id"] for r in self.parity(records, "a")])
        self.assertEqual("body b", self.parity(records, "b")[0]["body"])

    def test_cycles_terminate_and_chain_is_capped_at_twenty(self):
        self.parity([self.record("a", replaces="b", replaced_by="b"),
                     self.record("b", replaces="a", replaced_by="a")], "a")
        records = [self.record(str(i), replaces=str(i-1) if i else None) for i in range(30)]
        self.assertEqual([str(i) for i in range(29, 9, -1)], [r["id"] for r in self.parity(records, "0")])

    def test_seeded_link_graphs_match_the_original_walk(self):
        rng = random.Random(920611)
        for _ in range(40):
            records = [self.record(str(i), replaces=rng.choice([None, "", "missing", *map(str, range(8))]),
                                   replaced_by=rng.choice([None, "", "missing", *map(str, range(8))]))
                       for i in range(8)]
            if rng.randrange(2):
                records.append({**rng.choice(records), "body":"final duplicate"})
            self.parity(records, str(rng.randrange(8)))

    def test_indices_preserve_record_objects_and_unserialized_projection_metadata(self):
        marker = object()
        body = ["legacy field", 2**100]
        records = [self.record("a", created_at=marker, body=body, retired_at=float("inf"),
                               unused="\ud800"), self.record("b", replaces="a")]
        with patch.dict(os.environ, self.env, clear=True):
            selected = NativeMemoryHistory.select("a", records)
        self.assertIs(selected[0], records[1])
        self.assertIs(selected[1], records[0])
        result = self.caller("a", records, native_required=True)
        self.assertIs(result[1]["created_at"], marker)
        self.assertIs(result[1]["body"], body)
        self.assertNotIn("unused", result[1])

    def test_real_projection_uses_one_request_and_detects_disabled_field_planning(self):
        marker = object()
        records = [self.record("a",created_at=marker),self.record("b",replaces="a")]
        with patch.object(NativeProbe,"request",wraps=NativeProbe.request) as probe:
            result = self.caller("a",records,native_required=True)
        self.assertIs(marker,result[1]["created_at"])
        self.assertEqual(1,probe.call_count)
        self.assertEqual("history",probe.call_args.args[1])
        self.assertIn("fields",probe.call_args.args[2])
        select = NativeMemoryHistory.select
        with patch.object(NativeMemoryHistory,"select",lambda id, rows:select(id,rows)):
            with self.assertRaisesRegex(AssertionError,"Python field projection replay"):
                self.caller("a",records,native_required=True)

    def test_projection_matches_the_original_baseline_field_values_and_order(self):
        # Captured from the original _history before extracting its projection.
        records = [self.record("A", status="retired", body="old", source="source-A",
                               created_at="old-time", retired_at=None, replaces=None,
                               applies_when="old condition", not_when="old exception", scope="task", unused=True),
                   self.record("B", body="new", source="source-B", created_at="new-time", replaces="A",
                               applies_when="new condition", not_when="")]
        expected = [{"id":"B","status":"active","body":"new","source":"source-B",
                     "created_at":"new-time","replaces":"A","applies_when":"new condition","not_when":""},
                    {"id":"A","status":"retired","body":"old","source":"source-A","created_at":"old-time",
                     "retired_at":None,"replaces":None,"applies_when":"old condition","not_when":"old exception"}]
        for backend in ("python", "auto"):
            result = self.caller("A", records, backend, native_required=backend == "auto")
            self.assertEqual(expected, result)
            self.assertEqual([list(row) for row in expected], [list(row) for row in result])

    def test_actual_caller_wiring_has_a_negative_control(self):
        records = [self.record("a")]
        self.assertEqual([{"id":"a","status":"active","body":"body a","source":"checked source"}],
                         self.caller("a", records, native_required=True))
        with patch.object(NativeMemoryHistory, "select", return_value=None):
            with self.assertRaisesRegex(AssertionError, "Python traversal replay"):
                self.caller("a", records, native_required=True)

    def test_existing_record_failure_and_scan_race_keep_original_errors(self):
        with patch.object(source, "_existing", side_effect=ValueError("memory record is missing or invalid")), \
             patch.object(source, "scan_records", side_effect=AssertionError("scan")):
            with self.assertRaisesRegex(ValueError, "missing or invalid"):
                source._history(self.project, "a")
        for records in ([], [self.record("other")]):
            with self.assertRaises(KeyError) as expected:
                self.caller("a", records, "python")
            with self.assertRaises(KeyError) as actual:
                self.caller("a", records)
            self.assertEqual(expected.exception.args, actual.exception.args)

    def test_empty_scan_preserves_key_error_without_native_transport(self):
        with patch("support.native_memory_history.NativeProbe.request", side_effect=AssertionError("empty scan RPC")):
            with self.assertRaises(KeyError) as error:
                self.caller("a", [])
        self.assertEqual(("a",), error.exception.args)

    def test_custom_link_types_defer_and_keep_source_exceptions(self):
        for fields in ({"replaces":[]}, {"replaces":False}, {"replaced_by":{}},
                       {"replaces":["a"]}, {"replaced_by":["a"]}):
            records = [self.record("a", **fields)]
            with patch.dict(os.environ, self.env, clear=True):
                self.assertIsNone(NativeMemoryHistory.select("a", records))
            try:
                expected = self.caller("a", records, "python")
            except Exception as error:
                with self.assertRaises(type(error)):
                    self.caller("a", records)
            else:
                self.assertEqual(expected, self.caller("a", records))

    def test_malformed_packets_and_unavailable_transport_defer(self):
        records = [self.record("a")]
        for value in (None, {}, {"indices":[]}, {"indices":[True]}, {"indices":[-1]},
                      {"indices":[1]}, {"indices":[0,0]}, {"indices":[0],"extra":1}):
            with patch("support.native_memory_history.NativeProbe.request", return_value=value):
                self.assertIsNone(NativeMemoryHistory.select("a", records))
        for error in (OSError("transport"), ValueError("transport"), RuntimeError("transport")):
            with patch("support.native_memory_history.NativeProbe.request", side_effect=error):
                self.assertIsNone(NativeMemoryHistory.select("a", records))
        with patch("support.native_memory_history.NativeProbe.request", return_value={"indices":[0,1]}):
            self.assertIsNone(NativeMemoryHistory.select("a", [self.record("a"), self.record("a")]))

    def test_real_store_cli_history_is_read_only_and_uses_native_traversal(self):
        directory = self.base / "records"
        directory.mkdir()
        records = [self.record(char*16, schema_version=1, scope="task", review_on="2099-01-01",
                               replaces=previous*16 if previous else None)
                   for char, previous in (("a", ""), ("b", "a"), ("c", "b"))]
        for record in records:
            record["digest"] = source._digest(record)
            (directory/(record["id"]+".json")).write_text(json.dumps(record), encoding="utf-8")
        before = {p.name:p.read_bytes() for p in directory.iterdir()}
        with patch.dict(os.environ, self.env, clear=True), patch.object(source, "store_dir", return_value=directory), \
             patch.object(source, "_history_reference", side_effect=AssertionError("Python traversal replay")):
            for record in records:
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(0, source._main(["--project", str(self.project), "history", record["id"]]))
                self.assertEqual(["c"*16,"b"*16,"a"*16], [r["id"] for r in json.loads(output.getvalue())])
        self.assertEqual(before, {p.name:p.read_bytes() for p in directory.iterdir()})
