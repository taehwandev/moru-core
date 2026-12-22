"""Source oracles for memory lexical analysis, ranking and negative authority."""
from datetime import date
import copy
import json
import os
from pathlib import Path
import random
import subprocess
import tempfile
import unicodedata
import unittest
from unittest.mock import patch
import agent_project_memory as source
from native_pretool_support import environment, prepare, result
from support.native_memory import NativeMemory


class RecallPartsTests(unittest.TestCase):
    def test_mixed_statuses_beyond_the_pool_keep_all_ranked_positions(self):
        import base64
        from support.native_memory import _ranked_slots
        from support import native_memory_analysis as analysis
        from support import native_memory_consolidation as groups
        from support.native_probe_transport import NativeProbe

        count = 68001
        today = date(2026,12,22)
        binding = {"question":"Q","context":"C"}
        rows = [dict(id=f"{i:016x}",replaces=f"{i-1:016x}" if i else None,scope="task",
                     status="active" if i%2 == 0 else "pending",body="retry",source="guide",
                     review_on="2099-01-01",analysis=binding) for i in range(count)]
        expected = source._recall_reference("task",today,rows,"retry")
        self.assertEqual([rows[-1]],expected)
        lines = source._recall_lines_reference(Path("."),"task",records=rows,_selected=expected)
        item, size = source._analysis_output_reference(rows[-1])
        span = {"first":0,"last":count-1}
        links = {"count":count-1,"targets":[*range(1,count),None]}
        with patch.object(NativeProbe,"available",return_value=True), \
             patch("support.native_memory._encode_ordered_ids",side_effect=AssertionError("ranking sort")), \
             patch.object(analysis,"_encode_ordered_ids",side_effect=AssertionError("analysis sort")), \
             patch.object(groups,"_encode_ordered_ids",side_effect=AssertionError("report sort")), \
             patch.object(NativeProbe,"request") as probe:
            probe.return_value = {"indices":[count-1]}
            for query in ("","retry"):
                self.assertEqual(expected,NativeMemory.recall("task",today,rows,query,"",()))
            probe.return_value = {"candidates":[count-1],"parent_indices":[count-2]}
            self.assertEqual(lines,source.recall_lines(Path("."),"task",request="retry",records=rows))
            probe.return_value = {"indices":[count-1],"plans":[[size,list(item)[:-1]]]}
            output = []
            self.assertEqual((expected,True),analysis.NativeMemoryAnalysis.shortlist(
                "task",today,rows,binding,output_rows=output))
            self.assertEqual(item,output[0]["item"])
            probe.return_value = {"positions":[span,[],[],[span],[span],links]}
            plan, attempted = groups.NativeMemoryConsolidation.report_plan(
                rows,today,14,source.RECALLABLE_STATUSES,render_dates=True)
            self.assertTrue(attempted)
            self.assertEqual(rows,plan[0][0])
            self.assertEqual(count-1,len(plan[1][1]))
            self.assertEqual(["recall","recall","recall-context","analysis-recall","report-text-groups"],
                             [call.args[1] for call in probe.call_args_list])
            for call in probe.call_args_list:
                packet = call.args[2]
                self.assertLessEqual(len(json.dumps(packet)),1024*1024)
                ranking = packet.get("ranking",packet)
                column = ranking["id_bytes"]
                column = column.get("active",column)
                self.assertGreater(len(json.dumps(column["ids"])) + (count*4+2)//3,1024*1024)
                self.assertEqual(count,column["slots"]["count"])
                bits = base64.b64decode(column["slots"]["packed"]+"==")
                self.assertEqual(b"\x55"*(count//8)+b"\x00",bits)
                self.assertEqual([0,1],[row[0] for row in ranking["records"]])
            for size,width in ((3,2),(4,2),(5,4),(16,4),(17,8)):
                positions = bytes(i%size for i in range(count))
                slots = _ranked_slots(column["ids"],positions,size)
                if width == 8:
                    self.assertEqual(positions,base64.b64decode(slots+"=="))
                    continue
                self.assertEqual(count,slots["count"])
                bits = base64.b64decode(slots["packed"]+"==")
                decoded = bytes((byte >> shift) & ((1<<width)-1)
                                for byte in bits for shift in range(8-width,-1,-width))
                self.assertEqual(positions,decoded[:count])
                self.assertFalse(any(decoded[count:]))
            probe.return_value = {"indices":[False]}
            self.assertEqual(expected,source._recall(Path("."),"task",records=rows,today=today))

    def test_shuffled_chain_keeps_actual_ids_and_parent_beyond_the_pool(self):
        import base64
        import struct
        from support import native_memory_analysis as analysis
        from support.native_probe_transport import NativeProbe

        count = 68000
        binding = {"question":"Q", "context":"C"}
        today = date(2026, 12, 22)
        rows = [dict(id=f"{i:016x}", replaces=f"{i-1:016x}" if i else "f"*16, status="active",
                     scope="task", body="retry", source="guide", review_on="2099-01-01",
                     analysis=binding) for i in range(count)]
        last = rows[-1]
        parent = dict(rows[-2], status="retired", body="different", replaces=None)
        random.Random(123).shuffle(rows)
        rows.append(parent)
        index = rows.index(last)
        selected = source._recall_reference("task", today, rows, "retry")
        self.assertEqual([last], selected)
        expected = source._recall_lines_reference(Path("."), "task", records=rows, _selected=selected)
        self.assertEqual("different", json.loads(expected[1][2:])["previously"])
        item, size = source._analysis_output_reference(last)
        with patch.object(NativeProbe, "available", return_value=True), \
             patch("support.native_memory._encode_ordered_ids", side_effect=AssertionError("Python sort")), \
             patch.object(analysis, "_encode_ordered_ids", side_effect=AssertionError("analysis sort")), \
             patch.object(NativeProbe, "request") as probe:
            probe.return_value = {"indices":[index]}
            for query in ("", "retry"):
                self.assertEqual(selected, NativeMemory.recall("task", today, rows, query, "", ()))
            probe.return_value = {"candidates":[index], "parent_indices":[count]}
            with patch.object(source, "_recall_reference", side_effect=AssertionError("replay")):
                self.assertEqual(expected, source.recall_lines(Path("."), "task", request="retry", records=rows))
            probe.return_value = {"indices":[index], "plans":[[size, list(item)[:-1]]]}
            output = []
            self.assertEqual((selected, True), analysis.NativeMemoryAnalysis.shortlist(
                "task", today, rows, binding, output_rows=output))
            self.assertEqual((item, size), (output[0]["item"], output[0]["size"]))
            self.assertEqual(["recall", "recall", "recall-context", "analysis-recall"],
                             [c.args[1] for c in probe.call_args_list])
            for call in probe.call_args_list:
                packet = call.args[2]
                self.assertLessEqual(len(json.dumps(packet)), 1024*1024)
                ranking = packet.get("ranking", packet)
                table = ranking["id_bytes"]["ids"]
                raw = base64.b64decode(table["by_row"]+"==")
                ids = [None]+[f"{i:016x}" for i, in struct.iter_unpack(">Q", raw)]
                self.assertEqual([row["id"] for row in rows], ids[1:])
                targets = base64.b64decode(table["targets"]+"==")
                offset = 0
                for row in rows:
                    slot = int.from_bytes(targets[offset:offset+3], "big")
                    offset += 3
                    if slot == 0xffffff:
                        actual = targets[offset:offset+8].hex()
                        offset += 8
                    else:
                        actual = ids[slot]
                    self.assertEqual(row["replaces"], actual)
                self.assertEqual(offset, len(targets))
            probe.return_value = {"indices":[True]}
            self.assertEqual(selected, source._recall(Path("."), "task", records=rows, today=today))

    def test_row_references_decline_expansion_and_oversized_columns(self):
        from support import native_memory as owner

        rows = [["0"*16, 0, "f"*16], ["f"*16, 0, "e"*16]]
        before = copy.deepcopy(rows)
        self.assertIsNone(owner._row_identifiers(rows, 30))
        self.assertIsNone(owner._row_identifiers(rows * 36000, 72000 * 17))
        self.assertEqual(before, rows)

    def test_slot_dictionary_never_wraps_or_drops_positions(self):
        import base64
        from support import native_memory as owner

        for size in (256, 257):
            cells = [[i, 0] for i in range(size)] * 2
            packet = {"records":cells, "id_bytes":"original"}
            if size == 257:
                self.assertFalse(owner._share_ranked_runs(packet))
                self.assertEqual({"records":cells, "id_bytes":"original"}, packet)
                continue
            self.assertTrue(owner._share_ranked_runs(packet))
            self.assertEqual("original", packet["id_bytes"]["ids"])
            slots = base64.b64decode(packet["id_bytes"]["slots"]+"==")
            self.assertEqual(cells, [packet["records"][i] for i in slots])

    def test_interleaved_profiles_keep_every_identifier_and_preserve_all_callers(self):
        import base64
        import struct
        from support import native_memory_analysis as analysis
        from support import native_memory_consolidation as groups
        from support.native_probe_transport import NativeProbe

        count = 51000
        today = date(2026, 12, 22)
        binding = {"question":"Q", "context":"C"}
        rows = [dict(id=f"{i:016x}", replaces=f"{i-1:016x}" if i else None, scope="task",
                     status="active" if i%2 else "pending", body="retry", source="guide",
                     review_on="2099-01-01", analysis=binding if i%2 else None) for i in range(count)]
        for row in rows[::2]:
            del row["analysis"]
        selected = source._recall_reference("task", today, rows, "retry")
        self.assertEqual([rows[-1]], selected)
        lines = source._recall_lines_reference(Path("."), "task", records=rows, _selected=selected)
        item, size = source._analysis_output_reference(rows[-1])
        span = {"first":0, "last":count-1}
        report = {"positions":[span, [], [], [span], [span], [[i,[i+1]] for i in range(count-1)]]}
        self.assertLess(len(json.dumps(report, separators=(",",":"))), 1024*1024-64)
        with patch.object(NativeProbe, "available", return_value=True), \
             patch("support.native_memory._encode_ordered_ids", side_effect=AssertionError("ID sort")), \
             patch.object(analysis, "_encode_ordered_ids", side_effect=AssertionError("analysis sort")), \
             patch.object(groups, "_encode_ordered_ids", side_effect=AssertionError("report sort")), \
             patch.object(NativeProbe, "request") as probe:
            probe.return_value = {"indices":[count-1]}
            for query in ("", "retry"):
                self.assertEqual(selected, NativeMemory.recall("task", today, rows, query, "", ()))
            probe.return_value = {"candidates":[count-1], "parent_indices":[count-2]}
            self.assertEqual(lines, source.recall_lines(Path("."), "task", request="retry", records=rows))
            probe.return_value = {"indices":[count-1], "plans":[[size, list(item)[:-1]]]}
            output = []
            self.assertEqual((selected, True), analysis.NativeMemoryAnalysis.shortlist(
                "task", today, rows, binding, output_rows=output))
            self.assertEqual((item, size), (output[0]["item"], output[0]["size"]))
            probe.return_value = report
            plan, attempted = groups.NativeMemoryConsolidation.report_plan(
                rows, today, 14, source.RECALLABLE_STATUSES, render_dates=True)
            self.assertTrue(attempted)
            self.assertEqual(rows, plan[0][0])
            self.assertEqual(count-1, len(plan[1][1]))
            self.assertEqual(["recall", "recall", "recall-context", "analysis-recall", "report-text-groups"],
                             [c.args[1] for c in probe.call_args_list])
            for call in probe.call_args_list:
                packet = call.args[2]
                self.assertLessEqual(len(json.dumps(packet)), 1024*1024)
                request = packet.get("ranking", packet)
                self.assertEqual([0,1], [row[0] for row in request["records"]])
                column = request["id_bytes"]
                column = column.get("active", column)
                self.assertEqual(bytes([0,1]) * (count//2), base64.b64decode(column["slots"]+"=="))
                refs = base64.b64decode(column["ids"]["refs"]+"==")
                self.assertEqual([(i+1,i) for i in range(count)], list(struct.iter_unpack(">HH", refs)))

    def test_long_chain_shares_metadata_without_skipping_an_id_or_sorting_in_python(self):
        import base64
        import struct
        from support.native_probe_transport import NativeProbe

        today = date(2026, 12, 22)
        count = 51000
        rows = [dict(id=f"{i:016x}", replaces=f"{i-1:016x}", status="active", scope="task",
                     body="retry", source="guide", review_on="2099-01-01") for i in range(count)]
        rows[0]["replaces"] = None
        rows.append(dict(rows[-2], status="retired", body="other"))
        selected = source._recall_reference("task", today, rows, "retry")
        self.assertEqual([rows[count-1]], selected)
        expected = source._recall_lines_reference(Path("."), "task", records=rows, _selected=selected)
        self.assertEqual("other", json.loads(expected[1][2:])["previously"])
        with patch.object(NativeProbe, "available", return_value=True), \
             patch("support.native_memory._encode_ordered_ids", side_effect=AssertionError("Python ID sort")), \
             patch.object(NativeProbe, "request", return_value={"indices":[count-1]}) as probe:
            for query in ("", "retry"):
                self.assertIs(selected[0], NativeMemory.recall("task", today, rows, query, "", ())[0])
            probe.return_value = {"candidates":[count-1], "parent_indices":[count]}
            with patch.object(source, "_recall_reference", side_effect=AssertionError("ranking replay")):
                self.assertEqual(expected, source.recall_lines(Path("."), "task", request="retry", records=rows))
            self.assertEqual(3, probe.call_count)
            for index, call in enumerate(probe.call_args_list):
                packet = call.args[2]
                self.assertLessEqual(len(json.dumps(packet)), 1024*1024)
                ranking = packet.get("ranking", packet)
                self.assertEqual([[0], [1]] if index == 0 else [[0,0], [1,1]], ranking["records"])
                self.assertEqual([count,1], ranking["id_bytes"]["runs"])
                table = ranking["id_bytes"]["ids"]
                refs = base64.b64decode(table["refs"] + "==")
                self.assertEqual([(1,0)] + [(i+1,i) for i in range(1,count)] + [(count-1,count-2)],
                                 list(struct.iter_unpack(">HH", refs)))
            probe.return_value = {"indices":[True]}
            self.assertEqual(selected, source._recall(Path("."), "task", records=rows, today=today))

    def test_many_chunk_references_preserve_original_order_costs_and_parent(self):
        import base64
        from support import native_memory_analysis as analysis
        from support import native_memory_consolidation as groups
        from support.native_probe_transport import NativeProbe

        # Decimal indices overflow even with every four-character chunk shared.
        prefix = "".join(f"{i:03x}한" for i in range(512)) * 115
        binding = {"question": "Q", "context": "C"}
        base = dict(scope="task", status="active", review_on="2099-01-01",
                    body="retry", source="guide", analysis=binding)
        rows = [dict(base, id=prefix + suffix) for suffix in ('😀"', "b", "a", "")]
        rows.append(dict(base, id="0", replaces=rows[0]["id"]))
        today = date(2026, 12, 22)
        expected = source._recall_reference("task", today, rows, "retry")
        indices = [rows.index(row) for row in expected]
        outputs = [source._analysis_output_reference(row) for row in expected]
        plans = [[size, list(item)[:-1]] for item, size in outputs]
        lines = source._recall_lines_reference(Path("."), "task", records=rows, _selected=expected)
        with patch.object(NativeProbe, "available", return_value=True), \
             patch("support.native_memory._encode_ordered_ids", side_effect=AssertionError("ID sort")), \
             patch.object(analysis, "_encode_ordered_ids", side_effect=AssertionError("analysis sort")), \
             patch.object(groups, "_encode_ordered_ids", side_effect=AssertionError("group sort")), \
             patch.object(NativeProbe, "request") as probe:
            probe.return_value = {"indices": indices}
            self.assertEqual(expected, NativeMemory.recall("task", today, rows, "retry", "", ()))
            probe.return_value = {"indices": indices, "plans": plans}
            projected = []
            self.assertEqual((expected, True), analysis.NativeMemoryAnalysis.shortlist(
                "task", today, rows, binding, output_rows=projected))
            self.assertEqual(outputs, [(row["item"], row["size"]) for row in projected])
            probe.return_value = {"candidates": [4], "parent_indices": [0]}
            self.assertEqual(lines, source.recall_lines(Path("."), "task", records=rows, request="retry"))
            order = sorted(range(len(rows)), key=lambda i: rows[i]["id"])
            probe.return_value = {"groups": [order]}
            self.assertEqual(([[rows[i] for i in order]], True),
                             groups.NativeMemoryConsolidation.raw_groups("shared-source-groups", rows))
            self.assertEqual(["recall", "analysis-recall", "recall-context", "shared-source-text-groups"],
                             [call.args[1] for call in probe.call_args_list])
            for call in probe.call_args_list:
                packet = call.args[2]
                self.assertLessEqual(len(json.dumps(packet)), 1024 * 1024)
                request = packet.get("ranking", packet)
                table = request["id_chunks"]["binary"]
                for row, cells in zip(rows, request["records"]):
                    raw = base64.b64decode(cells[0] + "==")
                    self.assertEqual(row["id"], "".join(table[int.from_bytes(raw[i:i+2], "big")]
                                                        for i in range(0, len(raw), 2)))
                if call.args[1] != "shared-source-text-groups":
                    self.assertEqual(request["records"][0][0], request["records"][4][2])
                    self.assertIsNone(request["records"][1][2])
            probe.return_value = {"indices": [True]}
            self.assertEqual(expected, source._recall(
                Path("."), "task", today=today, records=rows, request="retry"))

    def test_distinct_unicode_pieces_preserve_ids_links_and_lazy_parent_without_sorting(self):
        import base64
        from support import native_memory_analysis as analysis
        from support import native_memory_consolidation as groups
        from support.native_probe_transport import NativeProbe

        pieces = [chr(0x10000+i) + "한😀😀" for i in range(26000)]
        self.assertGreater(len(json.dumps("".join(pieces))), 1024*1024)
        binding = {"question":"q", "context":"C"}
        base = dict(scope="task", status="active", review_on="2099-01-01",
                    source="guide", body="retry", analysis=binding)
        rows = [dict(base, id="".join(pieces[i:i+1000])) for i in reversed(range(0,len(pieces),1000))]
        rows.append(dict(base, id="a", replaces=rows[0]["id"]))
        rows[0]["body"] = "prior"
        today = date(2026,12,22)
        expected = source._recall_reference("task", today, rows, "retry")
        positions = [rows.index(row) for row in expected]
        lines = source._recall_lines_reference(Path("."), "task", records=rows, _selected=expected)
        self.assertEqual("prior", json.loads(lines[1][2:])["previously"])
        with patch.object(NativeProbe, "available", return_value=True), \
             patch("support.native_memory._encode_ordered_ids", side_effect=AssertionError("ID sort")), \
             patch.object(analysis, "_encode_ordered_ids", side_effect=AssertionError("analysis sort")), \
             patch.object(groups, "_encode_ordered_ids", side_effect=AssertionError("group sort")), \
             patch.object(NativeProbe, "request") as probe:
            probe.return_value = {"indices":positions}
            self.assertEqual(expected, NativeMemory.recall("task", today, rows, "retry", "", ()))
            self.assertEqual((expected,True), analysis.NativeMemoryAnalysis.shortlist("task", today, rows, binding))
            probe.return_value = {"candidates":[len(rows)-1], "parent_indices":[0]}
            with patch.object(source, "_recall_reference", side_effect=AssertionError("ranking replay")):
                self.assertEqual(lines, source.recall_lines(Path("."), "task", records=rows, request="retry"))
            order = list(reversed(range(len(rows))))
            probe.return_value = {"groups":[order]}
            actual, attempted = groups.NativeMemoryConsolidation.raw_groups("shared-source-groups", rows)
            self.assertTrue(attempted)
            self.assertEqual([rows[::-1]], actual)
            self.assertEqual(["recall","analysis-recall","recall-context","shared-source-text-groups"],
                             [call.args[1] for call in probe.call_args_list])
            for call in probe.call_args_list:
                packet = call.args[2]
                self.assertLess(len(json.dumps(packet)), 1024*1024)
                request = packet.get("ranking", packet)
                table = json.loads(base64.b64decode(request["id_chunks"] + "=="))
                self.assertEqual(len(pieces)+1, len(table))
                def unpack(slots):
                    return "".join(table[i] for i in slots)
                self.assertEqual([r["id"] for r in rows], [unpack(c[0]) for c in request["records"]])
                if call.args[1] != "shared-source-text-groups":
                    self.assertEqual(rows[0]["id"], unpack(request["records"][-1][2]))

    def test_distinct_unicode_table_overflow_keeps_ordered_fallback_and_original_rows(self):
        from support.native_probe_transport import NativeProbe

        identifier = "".join(chr(0x10000+i) + "한😀😀" for i in range(40000))
        row = dict(id=identifier, scope="task", status="active", review_on="2099-01-01",
                   body="retry", source="guide")
        rows = [row, dict(row, id="a", replaces=identifier)]
        with patch.object(NativeProbe, "request", return_value={"indices":[1]}) as probe:
            self.assertEqual(rows[1:], NativeMemory.recall("task", date.today(), rows, "", "", ()))
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertNotIn("id_chunks", packet)
            self.assertLess(len(json.dumps(packet)), 1024*1024)
            self.assertEqual(packet["records"][0]["id"], packet["records"][1]["replaces"])
            self.assertEqual(identifier, rows[0]["id"])
            self.assertEqual(identifier, rows[1]["replaces"])

    def test_pooled_chain_preserves_every_link_for_search_listing_and_lazy_selection(self):
        import base64
        import struct
        from support.native_probe_transport import NativeProbe

        today = date(2026,12,22)
        rows = [dict(id=f"{i:016x}", body="retry", source="guide", scope="task",
                     status="active", review_on="2099-01-01", replaces=f"{i-1:016x}")
                for i in range(38000)]
        rows[0]["replaces"] = None
        rows.append(dict(rows[-2], body="older", status="retired"))
        selected = source._recall_reference("task", today, rows, "retry")
        self.assertEqual([rows[-2]], selected)
        expected = source._recall_lines_reference(Path("."), "task", records=rows, _selected=selected)
        self.assertEqual("older", json.loads(expected[1][2:])["previously"])
        with patch.object(NativeProbe, "available", return_value=True), \
             patch("support.native_memory._encode_ordered_ids", side_effect=AssertionError("ID sort")), \
             patch.object(NativeProbe, "request") as probe:
            for query in ("", "retry"):
                probe.return_value = {"indices":[37999]}
                self.assertIs(rows[-2], NativeMemory.recall("task", today, rows, query, "", ())[0])
                probe.return_value = {"candidates":[37999], "parent_indices":[38000]}
                with patch.object(source, "_recall_reference", side_effect=AssertionError("replay")):
                    self.assertEqual(expected, source.recall_lines(Path("."), "task", records=rows, request=query))
                self.assertEqual(["recall", "recall-context"], [c.args[1] for c in probe.call_args_list])
                for call in probe.call_args_list:
                    packet = call.args[2]
                    self.assertLessEqual(len(json.dumps(packet)), 1024*1024)
                    table = packet.get("ranking", packet)["id_bytes"]
                    ids = [None] + [f"{n:016x}" for n, in struct.iter_unpack(">Q", base64.b64decode(table["pool"]+"=="))]
                    pairs = list(struct.iter_unpack(">HH", base64.b64decode(table["refs"]+"==")))
                    self.assertEqual(len(rows), len(pairs))
                    self.assertEqual(len(rows), len(ids))
                    self.assertEqual([(r["id"], r["replaces"]) for r in rows],
                                     [(ids[a], ids[b]) for a,b in pairs])
                probe.reset_mock()

    def test_repeated_links_exceeding_raw_byte_lower_bound_still_use_one_pool(self):
        from support import native_memory as owner

        row = dict(id="0"*16, replaces="f"*16, body="retry", source="guide",
                   scope="task", status="active", review_on="2099-01-01")
        records = [row] * 50000
        with patch.object(owner, "_encode_ordered_ids", side_effect=AssertionError("ID sort")), \
             patch.object(owner.NativeProbe, "request", return_value={"indices":[False]}) as probe:
            self.assertIsNone(NativeMemory.recall("task", date.today(), records, "", "", ()))
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLess(len(json.dumps(packet)), 1024*1024)
            self.assertEqual("AAAAAAAAAAD//////////w", packet["id_bytes"]["pool"])
        distinct = [[f"{i:016x}", 0, f"{i+32768:016x}"] for i in range(32768)]
        self.assertIsNone(owner._identifier_pool(distinct, 32768*17))

    def test_binary_links_keep_dense_recall_and_lazy_parent_lookup_in_one_request(self):
        import base64
        from support.native_probe_transport import NativeProbe

        today = date(2026, 12, 22)
        rows = [dict(id=f"{i:016x}", body="retry", source="guide", scope="other",
                     status="active", review_on="2099-01-01", replaces=f"{i-1:016x}")
                for i in range(1, 29001)]
        rows[0].update(id="0"*16, status="retired", body="older", replaces=None)
        rows[1].update(scope="task", id="f"*16, replaces="0"*16)
        rows[2].update(scope="task", id="f"*16, replaces=None)
        rows[-1].update(id="0"*16, status="retired", body="prior")
        expected = source._recall_lines_reference(Path("."), "task", records=rows, _selected=rows[1:3])
        self.assertEqual("prior", json.loads(expected[1][2:])["previously"])
        with patch.object(NativeProbe, "available", return_value=True), \
             patch("support.native_memory._encode_ordered_ids", side_effect=AssertionError("Python ID sort")), \
             patch.object(NativeProbe, "request") as probe:
            for query in ("", "retry"):
                selected = source._recall_reference("task", today, rows, query)
                self.assertEqual(rows[1:3], selected)
                probe.return_value = {"indices":[1,2]}
                actual = NativeMemory.recall("task", today, rows, query, "", ())
                self.assertEqual(list(map(id, selected)), list(map(id, actual)))
                probe.return_value = {"candidates":[1,2], "parent_indices":[len(rows)-1]}
                with patch.object(source, "_recall_reference", side_effect=AssertionError("replay")):
                    self.assertEqual(expected, source.recall_lines(Path("."), "task", records=rows, request=query))
                self.assertEqual(["recall", "recall-context"], [c.args[1] for c in probe.call_args_list])
                for call in probe.call_args_list:
                    packet = call.args[2]
                    self.assertLess(len(json.dumps(packet)), 1024*1024)
                    ranking = packet.get("ranking", packet)
                    encoded = ranking["id_bytes"]
                    wire = base64.b64decode(encoded + "=" * (-len(encoded) % 4), validate=True)
                    self.assertEqual(len(rows), len(ranking["records"]))
                    self.assertEqual(b"\0"*9 + b"\1" + b"\xff"*8 + b"\0"*8 + b"\0" + b"\xff"*8,
                                     wire[:35])
                    self.assertEqual(b"\1" + b"\0"*8 + bytes.fromhex(rows[-1]["replaces"]), wire[-17:])
                    self.assertEqual([1,1] if query else [1], ranking["records"][1])
                probe.reset_mock()
            probe.return_value = {"candidates":[1,2], "parent_indices":[True]}
            self.assertEqual(expected, source.recall_lines(Path("."), "task", records=rows, request="retry"))
            probe.assert_called_once()
        # Uppercase text must not turn into a link to the lowercase id.
        rows[-1]["replaces"] = "F"*16
        with patch.object(NativeProbe, "request", return_value={"indices":[1,2]}) as probe:
            self.assertEqual(rows[1:3], NativeMemory.recall("task", today, rows, "", "", ()))
            packet = probe.call_args.args[2]
            self.assertNotIn("id_bytes", packet)
            self.assertLess(len(json.dumps(packet)), 1024*1024)
            self.assertNotEqual(packet["records"][1][0], packet["records"][-1][2])

    def test_repeated_metadata_keeps_original_ids_for_listing_search_and_lazy_parent_lookup(self):
        from support.native_probe_transport import NativeProbe

        rows = [dict(id=f"{i:016x}", body="retry", source="guide",
                     review_on="2099-01-01", status="active", scope="other")
                for i in reversed(range(24000))]
        rows[0].update(status="retired", body="old text", scope="task")
        rows[1].update(scope="task", replaces=rows[0]["id"])
        rows[2].update(scope="task", id=rows[1]["id"], status="pending")
        rows[3].update(scope="task")
        rows[4].update(status="retired", replaces=rows[3]["id"])
        rows[-1].update(source_files=[{"path":"skip", "blob":"a"*40}])
        today = date(2026,12,22)
        expected = source._recall_lines_reference(Path("."), "task", records=rows, _selected=rows[1:3])
        self.assertEqual("old text", json.loads(expected[1][2:])["previously"])
        with patch.object(NativeProbe, "available", return_value=True), \
             patch("support.native_memory._encode_ordered_ids", side_effect=AssertionError("id sort")), \
             patch.object(source, "_source_blob", side_effect=AssertionError("unused source")), \
             patch.object(NativeProbe, "request") as probe:
            for query in ("", "retry"):
                selected = source._recall_reference("task", today, rows, query)
                self.assertEqual(rows[1:3], selected)
                probe.return_value = {"indices":[1,2]}
                actual = NativeMemory.recall("task", today, rows, query, "", ())
                self.assertEqual(list(map(id,selected)), list(map(id,actual)))
                probe.return_value = {"candidates":[1,2], "parent_indices":[0]}
                with patch.object(source, "_recall_reference", side_effect=AssertionError("ranking replay")):
                    self.assertEqual(expected, source.recall_lines(Path("."), "task", records=rows, request=query))
                self.assertEqual(["recall","recall-context"], [c.args[1] for c in probe.call_args_list])
                for call in probe.call_args_list:
                    packet = call.args[2]
                    self.assertLess(len(json.dumps(packet)), 1024*1024)
                    ranking = packet.get("ranking", packet)
                    self.assertEqual(len(rows), len(ranking["records"]))
                    self.assertLess(len(ranking["profiles"]), 10)
                    for row, cells in zip(rows, ranking["records"]):
                        self.assertEqual([row["id"], row.get("replaces")], [cells[0], cells[2]])
                        self.assertEqual([row[k] for k in ("status","scope","review_on")],
                                         list(ranking["profiles"][cells[1]]))
                probe.reset_mock()

    def test_dense_listing_and_search_skip_python_id_sort_when_original_ids_fit(self):
        from support.native_probe_transport import NativeProbe

        today = date(2026, 12, 22)
        rows = [dict(id=f"{i:05}", body="retry", source="s", review_on="2099-01-01",
                     status="active", scope="other") for i in reversed(range(16000))]
        for i in range(4):
            rows[i]["scope"] = "task"
        rows[2]["replaces"] = rows[0]["id"]
        rows[3].update(id=rows[2]["id"], status="approved")
        for request in ("", "retry"):
            expected = source._recall_reference("task", today, rows, request)
            self.assertEqual([rows[2],rows[3],rows[1]], expected)
            with patch.object(NativeProbe, "request", return_value={"indices":[2,3,1]}) as probe, \
                 patch("support.native_memory._encode_ordered_ids", side_effect=AssertionError("id sort")):
                result = NativeMemory.recall("task", today, rows, request, "", ())
            self.assertEqual(list(map(id, expected)), list(map(id, result)))
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLess(len(json.dumps(packet)), 1024*1024)
            self.assertTrue(packet["packed"])
            self.assertEqual([rows[2]["id"],"active","task","2099-01-01",rows[0]["id"]]
                             + ([0] if request else []), packet["records"][2])
            self.assertEqual([row["id"] for row in rows], [entry[0] for entry in packet["records"]])

    def test_dense_long_ids_preserve_clipped_context_and_malformed_reply_fallback(self):
        from support.native_probe_transport import NativeProbe

        rows = [dict(id=str(i)+"한"*24, body="retry", source="s", review_on="2099-01-01",
                     status="active", scope="other") for i in range(16000)]
        rows[0].update(status="retired", body="old😀text")
        rows[7].update(scope="task", replaces=rows[0]["id"])
        with patch.object(NativeProbe, "available", return_value=True), patch.object(source, "MAX_PREVIOUS_CHARS", 4):
            expected = source._recall_lines_reference(Path("."), "task", records=rows, _selected=[rows[7]])
            self.assertEqual("old…", json.loads(expected[1][2:])["previously"])
            with patch.object(NativeProbe, "request", return_value={"candidates":[7],"parent_indices":[0]}) as probe, \
                 patch("support.native_memory._encode_ordered_ids", side_effect=AssertionError("Python ID sort")):
                with patch.object(source, "_recall_reference", side_effect=AssertionError("ranking replay")):
                    self.assertEqual(expected, source.recall_lines(Path("."), "task", records=rows, request="retry"))
                probe.assert_called_once()
                packet = probe.call_args.args[2]
                self.assertLess(len(json.dumps(packet)), 1024*1024)
                packed = packet["ranking"]["records"]
                self.assertEqual(packed[0][0], packed[7][2])
                chunks = packet["ranking"]["id_chunks"]
                self.assertEqual([r["id"] for r in rows], ["".join(chunks[i] for i in r[0]) for r in packed])
                self.assertEqual(["retry","s",""], list(packet["ranking"]["lexical"][packed[7][3]]))
                probe.reset_mock()
                probe.return_value = {"candidates":[7],"parent_indices":[True]}
                self.assertEqual(expected, source.recall_lines(Path("."), "task", records=rows, request="retry"))
                probe.assert_called_once()

    def test_distinct_unicode_search_and_lazy_selection_keep_exact_lexical_text(self):
        import base64
        from support.native_probe_transport import NativeProbe

        today = date(2026, 12, 22)
        rows = [dict(id=f"{i:016x}", body=chr(0xac00+i)*470 + '😀"\n' + str(i),
                     source=f"source {i}", scope="task", review_on="2099-01-01", status="active")
                for i in range(400)]
        rows[4]["replaces"] = rows[1]["id"]
        rows[1]["applies_when"] = rows[4]["applies_when"] = "recovery"
        rows[6]["source_files"] = [{"path":"one/path.md", "blob":"a"*40}]
        query = "recovery"
        selected = source._recall_reference("task", today, rows, query)
        self.assertEqual([rows[4]], selected)
        self.assertGreater(len(json.dumps([r["body"] for r in rows])), 1024*1024)
        lines = source._recall_lines_reference(Path("."), "task", records=rows, _selected=selected)
        for context in (False, True):
            def invoke():
                if context:
                    return source.recall_lines(Path("."), "task", records=rows, request=query)
                return source._recall(Path("."), "task", today=today, records=rows, request=query)
            key = "candidates" if context else "indices"
            expected = lines if context else selected
            with patch.object(NativeProbe, "available", return_value=True), \
                 patch.object(NativeProbe, "request", return_value={key:[4]}) as probe:
                with patch.object(source, "_recall_reference", side_effect=AssertionError("replayed")):
                    self.assertEqual(expected, invoke())
                probe.assert_called_once()
                packet = probe.call_args.args[2]
                self.assertLess(len(json.dumps(packet)), 1024*1024)
                ranking = packet.get("ranking", packet)
                encoded = ranking["lexical"]
                texts = json.loads(base64.b64decode(encoded + "="*(-len(encoded)%4), validate=True))
                for row, sent in zip(rows, ranking["records"]):
                    parts = [row["body"], row["source"], row.get("applies_when", ""),
                             *(f["path"] for f in row.get("source_files", []))]
                    self.assertEqual(row["id"], sent[0])
                    self.assertEqual(" ".join(parts), texts[sent[3]])
                probe.reset_mock()
                probe.return_value = {key:[False]}
                self.assertEqual(expected, invoke())
                probe.assert_called_once()

    def test_text_table_refuses_unencodable_or_unbounded_transport(self):
        from support.native_memory import _bounded_text_table
        self.assertIsNone(_bounded_text_table(["\ud800"], 30))
        self.assertIsNone(_bounded_text_table(["😀"*80], 300))
        table = _bounded_text_table(["한글"], 30)
        self.assertEqual(table, _bounded_text_table(["한글"], len(json.dumps(table))))
        self.assertIsNone(_bounded_text_table(["한글"], len(json.dumps(table))-1))

    def test_unique_large_rows_share_fragments_in_search_and_context(self):
        from support.native_probe_transport import NativeProbe

        today = date(2026, 12, 22)
        common = "한글에서  Σίσυφος fooBar " + "근거자료 " * 88
        rows = [dict(id=f"{i:016x}", body=f"{common}item_{i}", source="docs/base.md",
                     scope="task", review_on="9999-12-31", status="active") for i in range(550)]
        rows[2]["body"] = "retry target"
        rows[4]["body"] = "retry target"
        rows[4]["replaces"] = rows[2]["id"]
        rows[6]["body"] = "other"
        rows[6]["source_files"] = [{"path":"src/fooBar.py", "blob":"c"*40}]
        rows[8]["applies_when"] = "retry target"
        self.assertGreater(len(json.dumps([r["body"] for r in rows])), 1024 * 1024)
        query = "retry target"
        expected = source._recall_reference("task", today, rows, query)
        self.assertEqual([rows[4], rows[8]], expected)
        lines = source._recall_lines_reference(Path("."), "task", records=rows, _selected=expected)
        for context in (False, True):
            def invoke():
                if context:
                    return source.recall_lines(Path("."), "task", records=rows, request=query)
                return source._recall(Path("."), "task", today=today, records=rows, request=query)
            key = "candidates" if context else "indices"
            with patch.object(NativeProbe, "available", return_value=True), \
                 patch.object(NativeProbe, "request", return_value={key:[4,8]}) as probe:
                with patch.object(source, "_recall_reference", side_effect=AssertionError("ranking replay")):
                    self.assertEqual(lines if context else expected, invoke())
                probe.assert_called_once()
                wire = json.dumps(probe.call_args.args[2])
                self.assertLess(len(wire), 1024 * 1024)
                packet = json.loads(wire)
                ranking = packet["ranking"] if context else packet
                table = ranking["lexical"]
                self.assertEqual(1, table["parts"].count("근거자료"))
                for row, sent in zip(rows, ranking["records"]):
                    self.assertEqual(row["id"], sent[0])
                    fragments = table["entries"][sent[3]]
                    original = [row["body"], row["source"], row.get("applies_when", ""),
                                *(f["path"] for f in row.get("source_files", []))]
                    self.assertEqual(" ".join(original), " ".join(table["parts"][i] for i in fragments))
                self.assertEqual(ranking["records"][2][0], ranking["records"][4][2])
                probe.reset_mock()
                probe.return_value = {key:[4,4]}
                self.assertEqual(lines if context else expected, invoke())
                probe.assert_called_once()

    def test_oversized_search_shares_only_exact_lexical_inputs(self):
        today = date(2026, 12, 22)
        row = dict(id="z", body="한"*500, source="guide", status="active", scope="task",
                   review_on="2099-01-01", applies_when="재시도", not_when="never",
                   source_files=[{"path":"docs/retry.md", "blob":"b"*40}])
        records = [dict(row, id=str(i), scope="other") for i in range(350)]
        records.extend([dict(row, source_files=[]), row, dict(row, id="a"), dict(row, id="old"),
                        dict(row, status="retired", replaces="old"), dict(row, review_on=today.isoformat(),
                        source_files=[]), dict(row, id="b", applies_when="retry", source_files=[])])
        paths = ("/tmp/docs/retry.md",)
        expected = source._recall_reference("task", today, records, target_paths=paths)
        indices = [records.index(r) for r in expected]
        self.assertIn(350, indices)
        self.assertNotIn(353, indices)
        self.assertGreater(len(json.dumps(records)), 1024 * 1024)
        with patch("support.native_memory.NativeProbe.request", return_value={"indices":indices}) as probe:
            def recall():
                return source._recall(Path("."), "task", today=today, records=records, target_paths=paths)
            with patch.object(source, "_recall_reference", side_effect=AssertionError("ranking replay")):
                self.assertEqual(list(map(id, expected)), list(map(id, recall())))
            probe.assert_called_once()
            packet = json.loads(json.dumps(probe.call_args.args[2]))
            self.assertLess(len(json.dumps(packet)), 1024 * 1024)
            self.assertEqual(3, len(packet["lexical"]))
            for record, sent in zip(records, packet["records"]):
                parts = [record["body"], record["source"], record["applies_when"],
                         *(f["path"] for f in record["source_files"])]
                self.assertEqual(parts, packet["lexical"][sent["slot"]])
                self.assertEqual(record.get("replaces"), sent.get("replaces"))
                self.assertFalse(set(sent) & {"body", "source", "not_when", "applies_when", "source_files"})
            for invalid in (None, {"indices":[True]}, {"indices":[0,0]}, {"indices":[len(records)]}):
                probe.return_value = invalid
                self.assertEqual(expected, recall())

    def test_large_identifiers_in_listing_and_search_keep_stable_order_and_links(self):
        today = date(2026, 12, 22)
        row = dict(body="retry", source="guide", status="active", scope="task", review_on="2099-01-01")
        records = [dict(row, id=str(i)+"한"*20000) for i in reversed(range(11))]
        records.extend([dict(row, id=""), dict(row, id='전😀"\\\n'*1000, replaces="missing")])
        records.append(dict(records[0], status="retired", replaces=records[1]["id"]))
        for request in ("", "retry"):
            expected = source._recall_reference("task", today, records, request)
            indices = [records.index(r) for r in expected]
            with patch("support.native_memory.NativeProbe.request", return_value={"indices":indices}) as probe, \
                 patch("support.native_memory._encode_ordered_ids", side_effect=AssertionError("Python ID sort")):
                self.assertEqual(expected, NativeMemory.recall("task", today, records, request, "", ()))
                packet = probe.call_args.args[2]
                self.assertLess(len(json.dumps(packet)), 1024 * 1024)
                sent = packet["records"]
                self.assertEqual(sent[1][0], sent[-1][2])
                chunks = packet["id_chunks"]
                for index, key in ((0, "id"), (2, "replaces")):
                    decoded = [None if r[index] is None else "".join(chunks[j] for j in r[index]) for r in sent]
                    self.assertEqual([r.get(key) for r in records], decoded)
                    if key == "id":
                        self.assertEqual(indices, sorted(indices, key=decoded.__getitem__))
                self.assertEqual(bool(request), "lexical" in packet)

    def test_unencodable_or_excessive_chunks_leave_ordered_id_fallback_intact(self):
        row = dict(body="retry", source="guide", status="active", scope="task", review_on="2099-01-01")
        for suffix in ("한"*1900000, "한"*180000 + "\ud800"):
            records = [dict(row, id=suffix), dict(row, id="a", replaces=suffix)]
            with patch("support.native_memory.NativeProbe.request", return_value={"indices":[1]}) as probe:
                self.assertEqual(records[1:], NativeMemory.recall("task", date(2026,12,22), records, "", "", ()))
                packet = probe.call_args.args[2]
                self.assertNotIn("id_chunks", packet)
                self.assertEqual(packet["records"][0]["id"], packet["records"][1]["replaces"])
                self.assertLess(len(json.dumps(packet)), 1024*1024)

    def test_large_listing_keeps_indices_and_replacement_edges_without_lexical_text(self):
        item = dict(id="a", body="한"*500, source="guide", status="active", scope="task",
                    review_on="2099-01-01", source_files=[{"path":"p", "blob":"b"*40}])
        rows = [dict(item, id=f"z{i:03}", scope="other") for i in range(350)]
        rows.extend((dict(item, id="old"), dict(item, status="retired", replaces="old"),
                     dict(item, scope="all"), item, dict(item, status="approved")))
        today = date(2026, 12, 22)
        expected = source._recall_reference("task", today, rows, "\x1c", "　")
        self.assertEqual([rows[353], rows[354], rows[352]], expected)
        self.assertGreater(len(json.dumps(rows).encode()), 1024 * 1024)
        with patch("support.native_memory.NativeProbe.request", return_value={"indices":[353,354,352]}) as probe, \
             patch.object(source, "_recall_reference", side_effect=AssertionError("ranking replay")):
            result = source._recall(Path("."), "task", today=today, records=rows, request="\x1c", target_summary="　")
        self.assertEqual(expected, result)
        for selected, original in zip(result, expected):
            self.assertIs(selected, original)
        probe.assert_called_once()
        packet = probe.call_args.args[2]
        self.assertLess(len(json.dumps(packet).encode()), 1024 * 1024)
        self.assertIs(packet["sparse"], True)
        self.assertEqual("old", packet["records"][351]["replaces"])
        self.assertEqual({"id","scope","status","review_on"}, set(packet["records"][353]))

    def test_search_preserves_scoring_fields_and_malformed_listing_uses_original_errors(self):
        item = dict(id="a", body="retry", source="guide", status="active", scope="task",
                    review_on="2099-01-01", applies_when="yes", not_when="never",
                    source_files=[{"path":"src/queue.py", "blob":"b"*40}], analysis={"inputs":"unused"})
        with patch("support.native_memory.NativeProbe.request", return_value={"indices":[0]}) as probe:
            for parts in (("retry","",()), ("","guide",()), ("","",[Path("src/queue.py")])):
                self.assertIs(item, NativeMemory.recall("task", date.today(), [item], *parts)[0])
                packet = probe.call_args.args[2]
                self.assertNotIn("sparse", packet)
                row = dict(packet["records"][0])
                self.assertEqual([{"path":"src/queue.py"}], row.pop("source_files"))
                self.assertEqual({k:v for k,v in item.items() if k not in ("analysis","source_files","not_when")}, row)
            probe.return_value = None
            with self.assertRaisesRegex(KeyError, "path"):
                source._recall(Path("."), "task", records=[dict(item, source_files=[{}])])
            self.assertNotIn("sparse", probe.call_args.args[2])

    def test_store_and_cli_preserve_parts_and_fallback(self):
        from argparse import Namespace
        args = Namespace(scope="task", request="", target_summary="한 글", target_path=["x y", ""])
        parts = ["", "한 글", "x y", ""]
        with patch("support.native_memory.store_profile", return_value={"items":[]}) as probe:
            self.assertEqual([], source._recall(Path("."), "task", request=args.request,
                target_summary=args.target_summary, target_paths=tuple(args.target_path)))
            self.assertEqual(parts, probe.call_args.kwargs["context"])
            self.assertTrue(probe.call_args.kwargs["raw"])
            probe.return_value = "rendered"
            self.assertEqual("rendered", source._cli_recall(Path("."), args))
            self.assertEqual(parts, probe.call_args.kwargs["context"])
            probe.return_value = None
            with patch.object(source, "scan_records", return_value=([], [])), patch.object(
                    NativeMemory, "recall", return_value=None):
                self.assertEqual([], source._cli_recall(Path("."), args))

    def test_parts_and_legacy_decline(self):
        rows = [{"id":"a"}, {"id":"b"}]
        args = ("task", date.today(), rows, "", "요약 ", [Path("a b"), ""])
        with patch("support.native_memory.NativeProbe.request", return_value={"indices":[1]}) as probe:
            self.assertIs(NativeMemory.recall(*args)[0], rows[1])
            parts = probe.call_args.args[2]["context"]
            self.assertEqual(["", "요약 ", "a b", ""], parts)
            self.assertEqual(" 요약  a b ", " ".join(parts))
            for invalid in (None, {"indices":[False]}, {"indices":[2]}):
                probe.return_value = invalid
                self.assertIsNone(NativeMemory.recall(*args))


class NativeMemoryTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory(prefix="native-memory-")
        self.addCleanup(temporary.cleanup)
        self.base=Path(temporary.name).resolve()
        self.entry,self.project=prepare(self.base)
        empty=self.base/"empty"; empty.mkdir()
        self.env={**environment(self.base),"PATH":str(empty)}
        self.today=date(2026,11,9)

    def raw(self, operation, payload, **env):
        return subprocess.run([str(self.entry.with_name("moru-hook-native")),str(self.entry),
            "--memory-probe",operation],input=json.dumps(payload).encode(),cwd=self.project,
            env={**self.env,**env},capture_output=True,timeout=8)

    def terms(self,text):
        done=self.raw("terms",{"unicode":unicodedata.unidata_version,"text":text})
        self.assertEqual((0,b""),(done.returncode,done.stderr),done)
        value=json.loads(done.stdout)["result"]
        return tuple(set(value[key]) for key in ("words","paths","modules"))

    def record(self,id="a",body="retry_queue guidance",**fields):
        return {"id":id,"body":body,"source":"checked source","status":"active",
                "scope":"task","review_on":"2027-01-01",**fields}

    def parity(self,records,request="",scope="task",**kwargs):
        before=copy.deepcopy(records)
        with patch.dict(os.environ,{**self.env,"MORU_LAUNCHER_BACKEND":"python"},clear=True):
            expected=source._recall(self.project,scope,today=self.today,records=records,request=request,**kwargs)
        with patch.dict(os.environ,self.env,clear=True):
            actual=NativeMemory.recall(scope,self.today,records,request,
                kwargs.get("target_summary",""),kwargs.get("target_paths",()))
        self.assertIsNotNone(actual); self.assertEqual(expected,actual)
        for a,b in zip(actual,expected): self.assertIs(a,b)
        self.assertEqual(before,records)
        return actual

    def test_source_terms_paths_identifiers_korean_and_casefold(self):
        for text in (""," ","src/main/kotlin/ProfileScreen.kt","../src/./queue.py.",
            "/root/repo/src/retry_queue.py","././a/b.py...","../..","foo.py.json",
            "---foo-bar--- _private camelCase lowerUPPER","foo///bar.py","a.b-c.py",
            "아이 아이랑 차이랑 프로필에서는 화면으로는 프로필을","straße İ ı ΣςΣ ẞ K",
            "Ⅳ ² ¼ 𐐀𐐨 e\u0301 é hello\x1fworld","src/.hidden src/..x foo/.."):
            with self.subTest(text=text): self.assertEqual(source._terms(text),self.terms(text))

    def test_seeded_mixed_script_lexical_corpus(self):
        rng=random.Random(92061)
        alphabet=list("abcDEF09_./- ßİΣς가프로필은랑")+["\u0301","²","Ⅳ","𐐀","\x1c"]
        for _ in range(80):
            text="".join(rng.choice(alphabet) for _ in range(rng.randrange(1,100)))
            self.assertEqual(source._terms(text),self.terms(text),repr(text))

    def test_scope_expiry_replacement_and_stable_ties(self):
        records=[self.record("general",scope="all"),self.record("a"),self.record("b"),
            self.record("expired",review_on="2026-11-09"),self.record("foreign",scope="review"),
            self.record("old"),self.record("retired",status="retired",replaces="old"),
            self.record("pending",status="pending"),self.record("approved",status="approved")]
        for context in (""," \t\x1c","retry_queue","nothing useful"): self.parity(records,context)

    def test_weighted_paths_modules_context_and_korean(self):
        records=[self.record("generic","Fix dispatcher worker errors failed slow"),
            self.record("queue","Check src/dispatch/retry_queue.py.",scope="all"),
            self.record("korean","프로필 화면에서 닉네임 null 크래시",scope="all"),
            self.record("other","Keep app/src/main/java/com/example/shop/data/dto/FeedData.kt nullable"),
            self.record("profile","Profile screen crash; guard ProfileScreen",scope="all")]
        for context in ("Fix dispatcher worker errors failed slow retry_queue","프로필에서는 왜 죽나",
            "Fix crash app/src/main/java/com/example/shop/ui/profile/ProfileScreen.kt"): self.parity(records,context)
        for kwargs in ({"target_summary":"dispatch"},{"target_paths":("/absolute/src/dispatch/retry_queue.py",)},
            {"target_paths":(Path("src/dispatch/retry_queue.py"),)}): self.parity(records,**kwargs)

    def test_exceptions_and_superseded_bodies_are_not_positive_matches(self):
        records=[self.record("a","primary",not_when="retry_queue"),
            self.record("b","primary",applies_when="retry_queue"),self.record("old","retry_queue"),
            self.record("new","different",replaces="old"),
            self.record("file","different",source_files=[{"path":"src/retry_queue.py","blob":"x"}])]
        self.assertEqual(["b","file"],[r["id"] for r in self.parity(records,"retry_queue")])

    def test_duplicate_ids_keep_final_dictionary_score_and_original_objects(self):
        for records in ([self.record("same","retry_queue"),self.record("same","other")],
            [self.record("same","other"),self.record("same","retry_queue")]): self.parity(records,"retry_queue")

    def test_real_caller_does_not_replay_python_lexical_or_ranking(self):
        records=[self.record("a"),self.record("b","other")]
        with patch.dict(os.environ,self.env,clear=True), \
            patch.object(source,"_terms",side_effect=AssertionError("Python terms replay")), \
            patch.object(source,"_relevance",side_effect=AssertionError("Python score replay")):
            selected=source._recall(self.project,"task",today=self.today,records=records,request="retry_queue")
        self.assertEqual([records[0]],selected); self.assertIs(records[0],selected[0])

    def test_malformed_values_keep_original_errors_and_short_circuit_order(self):
        for fields in ({"review_on":"2026-02-30"},{"body":None},{"replaces":[]},
                       {"source_files":None},{"applies_when":None}):
            records=[self.record(**fields)]
            with patch.dict(os.environ,{**self.env,"MORU_LAUNCHER_BACKEND":"python"},clear=True):
                with self.assertRaises(Exception) as expected:
                    source._recall(self.project,"task",today=self.today,records=records,request="x")
            with patch.dict(os.environ,self.env,clear=True):
                with self.assertRaises(type(expected.exception)) as actual:
                    source._recall(self.project,"task",today=self.today,records=records,request="x")
            self.assertEqual(str(expected.exception),str(actual.exception))
        with patch.dict(os.environ,self.env,clear=True):
            self.assertEqual([],source._recall(self.project,"task",today=self.today,
                records=[self.record(status="retired",review_on="bad",body=None)]))

    def test_invalid_responses_and_optional_availability_failure_defer(self):
        records=[self.record()]
        for response in (None,{}, {"indices":[],"extra":0},{"indices":[True]},
            {"indices":[-1]},{"indices":[1]},{"indices":[0,0]},{"indices":"0"}):
            with patch("support.native_memory.NativeProbe.request",return_value=response):
                self.assertIsNone(NativeMemory.recall("task",self.today,records,"","",()))
        for error in (PermissionError("home"),RuntimeError("home"),ValueError("home")):
            with patch("support.native_memory.NativeProbe.available",side_effect=error):
                self.assertEqual(records,source._recall(self.project,"task",today=self.today,records=records))

    def test_protocol_refusals_are_quiet_and_create_no_local_state(self):
        before=sorted(p.relative_to(self.base).as_posix() for p in self.base.rglob("*"))
        for operation,payload,env in (("terms",{"unicode":"unknown","text":"x"},{}),
            ("capture",{},{}),("terms",{"unicode":unicodedata.unidata_version,"text":"x","extra":1},{}),
            ("terms",{"unicode":unicodedata.unidata_version,"text":"x"},{"PYTHONPATH":"custom"})):
            self.assertEqual((125,b"",b""),result(self.raw(operation,payload,**env)))
        self.assertEqual(before,sorted(p.relative_to(self.base).as_posix() for p in self.base.rglob("*")))

    def test_other_unicode_profiles_custom_objects_and_deep_unused_data_fall_back(self):
        records=[self.record()]
        with patch.dict(os.environ,self.env,clear=True), \
            patch("support.native_memory.unicodedata.unidata_version","unsupported"):
            self.assertIsNone(NativeMemory.recall("task",self.today,records,"retry_queue","",()))
            self.assertEqual(records,source._recall(self.project,"task",today=self.today,records=records,
                                                  request="retry_queue"))
        class Custom:
            def __str__(self): raise AssertionError("unused object coerced")
        for unused in (Custom(),"\ud800",float("inf")):
            records=[self.record(unused=unused)]
            with patch.dict(os.environ,self.env,clear=True):
                self.assertEqual(records,source._recall(self.project,"task",today=self.today,records=records))
        deep=[]
        for _ in range(100): deep=[deep]
        records=[self.record(unused=deep)]
        with patch.dict(os.environ,self.env,clear=True):
            self.assertEqual(records,source._recall(self.project,"task",today=self.today,records=records))


if __name__=="__main__": unittest.main()
