"""Analysis reuse must miss on changed inputs, not just changed target files."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_project_memory as memory


class AnalysisProjectionTests(unittest.TestCase):
    def test_trusted_query_only_needs_output_and_freshness_fields_after_selection(self):
        from support import native_memory_analysis as owner

        def wire(items):
            packet = dict(items=items,rows=dict(values=outputs,groups={current:[0,2],stale:[1]}))
            data = json.dumps(dict(schema_version=1,result=packet),separators=(",",":")).encode()
            return owner.NativeProbe._result(data)

        current, stale = "a"*64, "b"*64
        rows = [dict(id=f"{i:016x}", scope="analysis", digest="d"*64, body=f"한글 {i}", source="guide",
                     applies_when="here", not_when="later", source_files=[dict(path="ref",blob=blob*40)],
                     analysis=dict(question="Q",context="C",inputs=current if i != 1 else stale))
                for i,blob in enumerate("abb")]
        full = [dict(row,status="active",review_on="2099-01-01",opaque="x"*400_000) for row in rows]
        outputs = [dict(zip(("item","size"),memory._analysis_output_reference(row))) for row in full]
        self.assertIsNone(wire(full))
        compact = wire(rows)
        self.assertIsNotNone(compact)
        answer = outputs[2]
        status = dict(blobs={"ref":"b"*40},result=[0,answer["size"]])
        with patch.object(memory,"store_dir",return_value=Path("synthetic")), \
             patch.object(memory.EvidenceInputs,"capture",return_value=current), \
             patch.object(owner.NativeMemory,"_source_profile",return_value=True), \
             patch.object(memory,"ordered_paths",side_effect=AssertionError("rescan")), \
             patch.object(memory,"_source_checks",side_effect=AssertionError("replay")), \
             patch.object(owner.NativeProbe,"request",side_effect=[compact,status]) as probe:
            self.assertEqual([answer["item"]],memory._analysis_recall(Path.cwd(),"analysis"," Q "," C "))
            query, evidence = probe.call_args_list
            self.assertEqual("store-analysis",query.args[1])
            self.assertIs(True,query.args[2]["recall_only"])
            self.assertEqual("source-status",evidence.args[1])
            self.assertEqual(rows[0]["source_files"]+rows[2]["source_files"],evidence.args[2]["files"])
            with patch.object(memory,"_source_status",return_value={"source_status":"unchanged"}) as custom:
                probe.side_effect = [dict(items=full,rows=outputs)]
                actual = memory._analysis_recall(Path.cwd(),"analysis","Q","C")
                self.assertNotIn("recall_only",probe.call_args.args[2])
                self.assertEqual([outputs[i]["item"] for i in (0,2)],actual)
                self.assertEqual([full[0],full[2]],[call.args[1] for call in custom.call_args_list])

    def test_bad_recall_evidence_falls_back_before_snapshot_or_source_reads(self):
        from support import native_memory_analysis as owner
        record = dict(id="a",scope="analysis",analysis=dict(question="Q",context="C",inputs="current"))
        with patch.object(memory,"store_dir",return_value=Path("synthetic")), \
             patch.object(owner.NativeProbe,"available",return_value=False), \
             patch.object(memory.EvidenceInputs,"capture",side_effect=AssertionError("snapshot")), \
             patch.object(memory,"_analysis_read",return_value=([],None)) as read:
            for files in (None, [], [dict(path="../elsewhere",blob="a"*40)]):
                with patch("support.native_memory.store_profile",return_value={"items":[dict(record,source_files=files)]}):
                    self.assertEqual([],memory._analysis_recall(Path.cwd(),"analysis","Q","C"))
                    self.assertIs(True,read.call_args.kwargs["store_attempted"])
            self.assertEqual(3,read.call_count)

    def test_compressed_input_plans_restore_only_the_current_ranked_fields(self):
        from support import native_memory_analysis as owner

        current, stale = "a"*64,"b"*64
        active = [7,91]
        records = [dict(id=f"{i:016x}",scope="analysis",body="문"*500,source="guide",
                        analysis={"question":"Q","context":"C","inputs":current if i in active else stale})
                   for i in range(640)]
        for row in records[1::2]:
            row["not_when"] = "except"
        outputs = [memory._analysis_output_reference(row) for row in records]
        self.assertGreater(sum(outputs[i][1] for i in active)+4,memory.MAX_RECALL_CHARS)
        expected = [outputs[active[0]][0]]
        layouts = [list(item)[:-1] for item,size in outputs[:2]]
        costs = [[size,i] for i,(_,size) in enumerate(outputs[:2])]
        values = [[size,layouts[i%2]] for i,(_,size) in enumerate(outputs)]
        order = [i%2 for i in range(len(records))]
        groups = {current:active,stale:[i for i in range(len(records)) if i not in active]}
        items = [dict(row,body=0,source=1,**({"not_when":2} if "not_when" in row else {})) for row in records]
        for plans in (values, {"layouts":layouts,"rows":costs*320},
                      {"layouts":layouts,"rows":costs,"order":order}):
            packet = {"items":items,"item_texts":["문"*500,"guide","except"],
                      "plans":{"values":plans,"groups":groups}}
            calls = []
            def measure(value):
                calls.append(value)
                return json.encoder.encode_basestring(value)
            with patch.object(memory,"store_dir",return_value=Path("synthetic")), \
                 patch.object(owner.NativeProbe,"request",side_effect=[packet]) as probe, \
                 patch.object(memory.EvidenceInputs,"capture",return_value=current), \
                 patch.object(memory,"_source_status",return_value={"source_status":"unchanged"}) as status, \
                 patch.object(owner,"encode_basestring",side_effect=measure), \
                 patch.object(memory,"_analysis_output_reference",side_effect=AssertionError("reprojected")):
                self.assertEqual(expected,memory._analysis_recall(Path("."),"analysis","Q","C"))
                self.assertEqual([records[i] for i in active],[call.args[1] for call in status.call_args_list])
                self.assertEqual(2,calls.count("문"*500))
                probe.assert_called_once()
        for invalid in (values[:-1],dict(plans,order=[1]*len(order)),dict(plans,layouts=layouts[:1])):
            packet["plans"]["values"] = invalid
            with patch.object(memory,"store_dir",return_value=Path("synthetic")), \
                 patch.object(owner.NativeProbe,"request",side_effect=[packet]), \
                 patch.object(owner.NativeProbe,"available",return_value=False), \
                 patch.object(memory.EvidenceInputs,"capture",return_value=current), \
                 patch.object(memory,"_source_status",return_value={"source_status":"unchanged"}):
                self.assertEqual(expected,memory._analysis_recall(Path("."),"analysis","Q","C"))

    def test_query_evidence_groups_only_measure_current_rows_after_snapshot(self):
        from support import native_memory_analysis as owner

        current, stale = "a"*64, "b"*64
        active = [2, 17, 99]
        records = [dict(id=f"{i:016x}",scope="analysis",body=f"answer {i}",source="guide",
                        analysis={"question":"Q","context":"C","inputs":current if i in active else stale})
                   for i in range(120)]
        outputs = [dict(zip(("item","size"),memory._analysis_output_reference(row))) for row in records]
        groups = {current:active,stale:[i for i in range(len(records)) if i not in active]}
        packet = {"items":records,"rows":{"values":outputs,"groups":groups}}
        events = []
        def measure(value):
            events.append(value)
            return json.encoder.encode_basestring(value)
        def status(_, row, cache):
            events.append(("status",row["id"]))
            return {"source_status":"changed" if row is records[2] else "unchanged"}
        with patch.object(memory,"store_dir",return_value=Path("synthetic")), \
             patch.object(owner.NativeProbe,"request",return_value=packet) as probe, \
             patch.object(memory.EvidenceInputs,"capture",side_effect=lambda *_:events.append("snapshot") or current), \
             patch.object(memory,"_source_status",side_effect=status), \
             patch.object(owner,"encode_basestring",side_effect=measure), \
             patch.object(memory,"ordered_paths",side_effect=AssertionError("rescan")):
            actual = memory._analysis_recall(Path("."),"analysis"," Q "," C ")
            self.assertEqual([outputs[i]["item"] for i in active[1:]],actual)
            self.assertEqual("snapshot",events[0])
            self.assertEqual([records[i]["body"] for i in active],[v for v in events if str(v).startswith("answer ")])
            self.assertEqual([("status",records[i]["id"]) for i in active],events[-3:])
            probe.assert_called_once()
            events.clear()
            for inputs in ("c"*64, OSError("snapshot unavailable")):
                with patch.object(memory.EvidenceInputs,"capture",side_effect=[inputs]):
                    self.assertEqual([],memory._analysis_recall(Path("."),"analysis","Q","C"))
                self.assertEqual([],events)
            outputs[17] = outputs[0]
            with patch.object(owner.NativeProbe,"available",return_value=False):
                self.assertEqual(actual,memory._analysis_recall(Path("."),"analysis","Q","C"))
            self.assertEqual(4,probe.call_count)

    def test_bad_evidence_partitions_cannot_drop_reorder_or_promote_candidates(self):
        from support import native_memory_analysis as owner

        a,b = "a"*64,"b"*64
        records = [dict(id=str(i),scope="analysis",body=str(i),source="s",
                        analysis={"question":"Q","context":"C","inputs":digest})
                   for i,digest in enumerate([a,b,a])]
        outputs = [dict(zip(("item","size"),memory._analysis_output_reference(row))) for row in records]
        for groups in (None,{}, {a:[0],b:[1]}, {a:[2,0],b:[1]}, {a:[0,0,2],b:[1]},
                       {a:[0,1],b:[2]}, {a:[0,2],b:[True]}, {a:[0,3],b:[1]}, {a:[0,2],b:None}):
            packet = {"items":records,"rows":{"values":outputs,"groups":groups}}
            with patch.object(memory,"store_dir",return_value=Path("synthetic")), \
                 patch.object(owner.NativeProbe,"request",side_effect=[packet]) as request, \
                 patch.object(memory.EvidenceInputs,"capture",return_value=a), \
                 patch.object(memory,"_source_status",return_value={"source_status":"unchanged"}) as status:
                self.assertEqual([outputs[0]["item"],outputs[2]["item"]],
                                 memory._analysis_recall(Path("."),"analysis","Q","C"))
                self.assertEqual([records[0],records[2]],[call.args[1] for call in status.call_args_list])
                request.assert_called_once()

    def test_repeated_candidate_columns_keep_presence_null_scope_and_original_order(self):
        from support import native_memory_analysis as owner

        examples = [{"scope":"task", "analysis":{"question":"q"}}, {"scope":"task"},
                    {"scope":None, "analysis":object()}, {"scope":"Task", "analysis":object()},
                    {"scope":"task", "analysis":{"question":"Q"}},
                    {"scope":"task", "analysis":{"context":None, "question":"q"}}]
        rows = [dict(examples[i % 6]) for i in range(150000)]
        for binding, matches in (({"question":"q","context":None}, (0,5)), ({}, (0,4,5))):
            expected = memory._analysis_candidates_reference("task", binding, rows)
            indices = [i for i in range(len(rows)) if i % 6 in matches]
            reply = {"indices":indices}
            self.assertIsNotNone(owner.NativeProbe._result(json.dumps(
                {"schema_version":1,"result":reply}, separators=(",", ":")).encode()))
            with patch.object(owner.NativeProbe, "request", return_value=reply) as probe, \
                 patch.object(memory, "_analysis_candidates_reference", side_effect=AssertionError("replay")):
                actual = memory._analysis_candidates("task", binding, rows)
                self.assertEqual(list(map(id, expected)), list(map(id, actual)))
                probe.assert_called_once()
                packet = probe.call_args.args[2]
                self.assertLessEqual(len(json.dumps(packet)), 1024*1024)
                slots = [0,1,2,3,4,0] if binding else [0,1,2,3,0,0]
                self.assertEqual(slots*25000, packet["column_order"])
                self.assertEqual([[0,0,None],[0],[None,None],[1,None],[0,1,None]] if binding else
                                 [[0,True],[0],[None,True],[1,True]], packet["records"])
                probe.return_value = {"indices":[1]}
                self.assertIsNone(owner.NativeMemoryAnalysis.candidates("task", binding, rows))

    def test_repeated_output_columns_share_widths_without_losing_original_fields(self):
        from support import native_memory_analysis as owner

        examples = [{"id":"a","body":"xy"}, {"id":"한한","body":"😀"}, {"source":'"'}]
        rows = [dict(examples[i % 3]) for i in range(135000)]
        expected = [memory._analysis_output_reference(r) for r in examples]
        plans = {"layouts":[["id","body"],["source"]], "rows":[[expected[0][1],0],[expected[2][1],1]],
                 "order":[0,0,1]*45000}
        with patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner.NativeProbe, "request", return_value={"plans":plans}) as probe:
            projected = owner.project_output(rows)
            packet = probe.call_args.args[2]
            self.assertLessEqual(len(json.dumps(packet)), 1024*1024)
            self.assertNotIn("column_bytes", packet)
            self.assertEqual([0,1,2]*45000, packet["column_order"])
            self.assertEqual([[3,None,4,None,None,None],[4,None,3,None,None,None],
                              [None,None,None,4,None,None]], packet["records"])
            self.assertEqual(len(rows), len(projected))
            for i in (0,1,2,-1):
                item, size = expected[i]
                self.assertEqual({"item":item,"size":size}, projected[i])
            plans["order"][-1] = 0
            self.assertIsNone(owner.project_output(rows))

    def test_ranked_cost_dictionary_keeps_all_positions_in_one_reply(self):
        from support import native_memory_analysis as owner

        binding = {"question":"Q", "context":"C"}
        records = [dict(scope="analysis", status="active", review_on="2099-01-01", source="src",
                        id=f"{i:016x}", digest="d"*64, body='한"😀' if i < 40000 else "different",
                        analysis=binding) for i in reversed(range(80000))]
        expected = [memory._analysis_output_reference(records[i]) for i in (-1, 0)]
        layouts = [list(expected[0][0])[:-1]]
        costs = [[size, 0] for _, size in expected]
        order = [0]*40000 + [1]*40000
        indices = list(reversed(range(len(records))))

        def decode(**plans):
            result = {"indices":indices, "plans":{"layouts":layouts, **plans}}
            return owner.NativeProbe._result(json.dumps(
                {"schema_version":1, "result":result}, separators=(",", ":")).encode())

        self.assertIsNone(decode(rows=[costs[i] for i in order]))
        reply = decode(rows=costs, order=order)
        self.assertIsNotNone(reply)
        with patch.object(memory, "scan_records", return_value=(records,0)), \
             patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner, "_encode_ordered_ids", side_effect=AssertionError("Python ID sort")), \
             patch.object(owner.NativeProbe, "request", return_value=reply) as probe:
            selected, projected = memory._analysis_read(Path("."), "analysis", binding, output=True)
            probe.assert_called_once()
            self.assertLessEqual(len(json.dumps(probe.call_args.args[2])), 1024*1024)
            self.assertEqual(list(map(id, reversed(records))), list(map(id, selected)))
            self.assertIsNotNone(projected)
            self.assertEqual([costs[i][0] for i in order], [row["size"] for row in projected])
            for i in (0, 39999, 40000, -1):
                item, size = memory._analysis_output_reference(selected[i])
                self.assertEqual({"item":item, "size":size}, projected[i])

    def test_invalid_shared_cost_rejects_the_whole_projection(self):
        from support import native_memory_analysis as owner

        records = [{"id":"same"}, {"body":"same"}]*2
        a, b = [memory._analysis_output_reference(r)[1] for r in records[:2]]
        plans = {"layouts":[["id"],["body"]], "rows":[[a,0],[b,1]], "order":[0,1,0,1]}
        self.assertEqual(4, len(owner._matching_rows({"plans":plans}, records)))
        for change in (dict(order=[0,1,0]), dict(order=[0,1,0,True]), dict(order=[0,1,0,-1]),
                       dict(order=[0,1,0,2]), dict(order=None), dict(extra=[]),
                       dict(order=[1,0,1,0], rows=[[b,1],[a,0]]), dict(rows=[[a,0],[b,1],[a,1]]),
                       dict(rows=[[a,0],[b,1],[a,0]], order=[0,1,2,1]),
                       dict(rows=[[a,0],[b+1,1]]), dict(rows=[[a,0],[b,0]])):
            self.assertIsNone(owner._matching_rows({"plans":dict(plans, **change)}, records), change)

    def test_consecutive_bindings_keep_exact_criteria_and_distinct_quoted_costs(self):
        from support import native_memory_analysis as owner

        binding = {"question":"Q", "context":"C"}
        rows = [dict(scope="analysis", status="active", review_on="2099-01-01", body="a",
                     source="src", id=f"{i:016x}", replaces=f"{i-1:016x}", analysis=binding)
                for i in range(1, 51001)]
        rows[-2]["analysis"] = dict(binding, context="c")
        rows[-1]["body"] = '한"😀'
        item, size = memory._analysis_output_reference(rows[-1])
        reply = {"indices":[50999], "plans":[[size, list(item)[:-1]]]}
        with patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner, "_encode_ordered_ids", side_effect=AssertionError("Python ID sort")), \
             patch.object(owner.NativeProbe, "request", return_value=reply) as probe:
            output = []
            selected, attempted = owner.NativeMemoryAnalysis.shortlist(
                "analysis", date.today(), rows, binding, output_rows=output)
            self.assertTrue(attempted)
            self.assertIs(rows[-1], selected[0])
            self.assertEqual([{"item":item, "size":size}], output)
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLessEqual(len(json.dumps(packet)), 1024*1024)
            self.assertEqual([50998,1,1], packet["id_bytes"]["runs"])
            self.assertEqual([[0,0],[0,1],[0,2]], packet["records"])
            self.assertNotEqual(packet["details"][1][0], packet["details"][2][0])
            self.assertEqual([3,3,6], [d[3] for d in packet["details"]])
            reply["indices"] = [50998]
            self.assertEqual((None, True), owner.NativeMemoryAnalysis.shortlist(
                "analysis", date.today(), rows, binding, output_rows=[]))

    def test_pooled_identifiers_keep_the_binding_and_original_output_cost(self):
        from support import native_memory_analysis as owner

        binding = {"question":"q", "context":"C"}
        rows = [dict(scope="analysis", status="active", review_on="2099-01-01", body="한",
                     source="src", id=f"{i:016x}", replaces=f"{i-1:016x}", analysis=binding)
                for i in range(1, 40001)]
        rows[-2]["analysis"] = dict(binding, context="c")
        item, cost = memory._analysis_output_reference(rows[-1])
        reply = {"indices":[39999], "plans":[[cost,list(item)[:-1]]]}
        with patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner, "_encode_ordered_ids", side_effect=AssertionError("ID sort")), \
             patch.object(owner.NativeProbe, "request", return_value=reply) as probe:
            output = []
            actual, attempted = owner.NativeMemoryAnalysis.shortlist(
                "analysis", date.today(), rows, binding, output_rows=output)
            self.assertTrue(attempted)
            self.assertIs(rows[-1], actual[0])
            self.assertEqual([{"item":item,"size":cost}], output)
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLessEqual(len(json.dumps(packet)), 1024*1024)
            self.assertEqual({"pool","refs"}, set(packet["id_bytes"]))
            self.assertNotEqual(packet["records"][-1], packet["records"][-2])

    def test_dense_output_preserves_each_width_and_fits_both_wire_limits(self):
        from support import native_memory_analysis as owner

        records = [dict(id=f"한{i:05d}", digest="d", body="x"*(i % 310),
                        source="ref", applies_when="yes", not_when="no") for i in range(60000)]
        records[0].update(id=records[1]["id"], body="\0😀")
        records[2] = {"id":"", "body":"\n"}
        records[-1]["id"] = "한"*65535
        layouts = [list(records[i]) for i in (0, 2)]
        rows = [[memory._analysis_output_reference(row)[1], int(i == 2)] for i,row in enumerate(records)]
        wire = json.dumps({"schema_version":1, "result":{"plans":{"layouts":layouts, "rows":rows}}},
                          separators=(",", ":")).encode()
        reply = owner.NativeProbe._result(wire)
        self.assertIsNotNone(reply)
        with patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner.NativeProbe, "request", return_value=reply) as probe:
            actual = owner.project_output(records)
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLessEqual(len(json.dumps(packet)), 1024*1024)
            self.assertEqual(packet["column_bytes"], [3,1,2,1,1,1])
            raw = base64.b64decode(packet["records"] + "==")
            self.assertEqual(len(raw), 9*len(records))
            self.assertEqual(raw[:9], bytes([0,0,8,3,0,9,5,5,4]))
            self.assertEqual(raw[18:27], bytes([0,0,2,0,0,4,0,0,0]))
            self.assertEqual(raw[-9:-6], bytes([1,0,1]))
            self.assertEqual(len(records), len(actual))
            for i in (0,1,2,309,-1):
                item, size = memory._analysis_output_reference(records[i])
                self.assertEqual({"item":item, "size":size}, actual[i])
            reply["plans"]["rows"][-1][0] += 1
            self.assertIsNone(owner.project_output(records))

    def test_dense_chain_keeps_exact_binding_and_selected_costs_without_id_sort(self):
        import base64
        from support import native_memory_analysis as owner

        binding = {"question":"Q", "context":"C"}
        rows = [dict(scope="analysis", status="active", review_on="2099-01-01", body="one",
                     source="src", id=f"{i:016x}", replaces=f"{i-1:016x}", analysis=binding)
                for i in range(1, 31001)]
        rows[-3].pop("analysis")
        rows[-2].update(analysis=dict(binding, context="c"), replaces=None)
        rows[-1].update(body='한"😀', replaces=None)
        rows.append(dict(rows[-1], body="same id"))
        expected = memory._analysis_candidates_reference("analysis", binding,
            memory._recall_reference("analysis", date.today(), rows))
        self.assertEqual(rows[-2:], expected)
        costs = [memory._analysis_output_reference(row) for row in expected]
        plans = [[size, list(item)[:-1]] for item, size in costs]
        with patch.object(memory, "scan_records", return_value=(rows,0)), \
             patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner, "_encode_ordered_ids", side_effect=AssertionError("Python ID sort")), \
             patch.object(owner.NativeProbe, "request") as probe:
            for output in (False, True):
                probe.return_value = {"indices":[30999,31000], **({"plans":plans} if output else {})}
                selected, projected = memory._analysis_read(Path("."), "analysis", binding, output=output)
                self.assertEqual(list(map(id, expected)), list(map(id, selected)))
                self.assertEqual([dict(item=k, size=v) for k,v in costs] if output else None, projected)
                probe.assert_called_once()
                packet = probe.call_args.args[2]
                self.assertLess(len(json.dumps(packet)), 1024*1024)
                stream = base64.b64decode(packet["id_bytes"]+"==")
                self.assertEqual(b"\1" + bytes.fromhex(rows[0]["id"]) + b"\0"*8, stream[:17])
                self.assertEqual((b"\0" + bytes.fromhex(rows[-1]["id"]))*2, stream[-18:])
                details = [packet["details"][slot] for profile, slot in packet["records"]]
                self.assertEqual(len(rows), len(details))
                self.assertIsNone(details[-4][0])
                self.assertNotEqual(details[-3][0], details[-2][0])
                self.assertEqual(5 if output else 3, len(packet["details"]))
                probe.reset_mock()
            self.assertEqual([6,9], [d[3] for d in details[-2:]])
            probe.return_value = {"indices":[30998]}
            self.assertEqual((expected,None), memory._analysis_read(Path("."), "analysis", binding, output=True))
            probe.assert_called_once()

    def test_profiled_shortlist_keeps_raw_ids_for_rust_ranking_and_costs(self):
        from support import native_memory_analysis as owner

        binding = {"question":"Q", "context":"C"}
        base = dict(scope="analysis", status="active", review_on="2099-01-01", body="one",
                    source="src", analysis=dict(binding, question="q"))
        rows = [dict(base, id=f"r{i:05d}") for i in reversed(range(17000))]
        for index in (0, 1, 2, 3):
            rows[index]["analysis"] = binding
        rows[2].update(id='한"😀', body="different")
        rows[3]["id"] = rows[2]["id"]
        rows.append(dict(base, id="old", status="retired", replaces=rows[0]["id"]))
        rows[-1].pop("analysis")
        expected = [rows[1], rows[2], rows[3]]
        costs = [memory._analysis_output_reference(row) for row in expected]
        plans = [[size, list(item)[:-1]] for item, size in costs]
        with patch.object(memory, "scan_records", return_value=(rows,0)), \
             patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner, "_encode_ordered_ids", side_effect=AssertionError("Python ID sort")), \
             patch.object(owner.NativeProbe, "request") as probe:
            for output in (False, True):
                probe.return_value = {"indices":[1,2,3], **({"plans":plans} if output else {})}
                selected, projected = memory._analysis_read(Path("."), "analysis", binding, output=output)
                self.assertEqual(list(map(id, expected)), list(map(id, selected)))
                self.assertEqual([dict(item=k, size=v) for k,v in costs] if output else None, projected)
                probe.assert_called_once()
                packet = probe.call_args.args[2]
                self.assertLess(len(json.dumps(packet)), 1024*1024)
                self.assertEqual(2, len(packet["profiles"]))
                sent = packet["records"]
                self.assertEqual([r["id"] for r in rows], [r[0] for r in sent])
                self.assertEqual(["old", 1, rows[0]["id"], None], sent[-1][:4])
                self.assertNotEqual(sent[0][3], sent[4][3])
                probe.reset_mock()
            self.assertEqual([None, None, 11, 5, None, None], sent[2][4:])
            probe.return_value = {"indices":[4]}
            self.assertEqual((expected, None), memory._analysis_read(Path("."), "analysis", binding, output=True))
            probe.assert_called_once()

    def test_large_output_layouts_keep_duplicate_id_widths_and_fit_reply_limit(self):
        from support import native_memory_analysis as owner

        records = [dict(id=f"{i:08d}"+"한"*24, digest="d", body="한😀", source="ref",
                        applies_when="yes", not_when="no") for i in range(18000)]
        records[1].update(id=records[0]["id"], body='한😀"')
        records[2].pop("not_when")
        expected = [memory._analysis_output_reference(r) for r in records[:3]]
        layouts = [list(expected[i][0])[:-1] for i in (0,2)]
        rows = [[expected[0][1],0] for _ in records]
        rows[1:3] = [[expected[1][1],0], [expected[2][1],1]]
        def decode(plans):
            wire = json.dumps({"schema_version":1, "result":{"plans":plans}}, separators=(",", ":"))
            return owner.NativeProbe._result(wire.encode())

        self.assertIsNone(decode([[cost, layouts[slot]] for cost, slot in rows]))
        reply = decode({"layouts":layouts, "rows":rows})
        self.assertIsNotNone(reply)
        with patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner.NativeProbe, "request", return_value=reply) as probe:
            projected = owner.project_output(records)
            probe.assert_called_once()
            self.assertLess(len(json.dumps(probe.call_args.args[2])), 1024*1024)
            self.assertEqual(len(records), len(projected))
            self.assertEqual([{"item":item, "size":size} for item, size in expected], projected[:3])
            self.assertEqual(records[-1]["id"], projected[-1]["item"]["id"])
            invalid = ({"layouts":layouts, "rows":rows[:2]}, {"layouts":layouts[::-1], "rows":rows[:3]},
                       {"layouts":[layouts[0]]*2, "rows":rows[:3]})
            for plans in invalid:
                probe.return_value = {"plans":plans}
                self.assertIsNone(owner.project_output(records[:3]))
            for bad in ([rows[0][0],False], [rows[0][0],2], [rows[0][0],-1], [rows[1][0],0]):
                probe.return_value = {"plans":{"layouts":layouts, "rows":[bad,*rows[1:3]]}}
                self.assertIsNone(owner.project_output(records[:3]))

    def test_bulk_analysis_columns_keep_ranking_criteria_and_costs_together(self):
        from support import native_memory_analysis as owner
        binding = {"question":"Q", "context":"C"}
        base = dict(scope="analysis", status="active", review_on="2099-01-01", body="한😀",
                    source="ref", digest="a"*16, applies_when="yes", not_when="no")
        # Force the ordered-code fallback even after sharing identifier chunks.
        rows = [dict(base, id=f"{i:06d}"+'😀"\\'*60,
                     analysis={"question":f"q{i}", "context":"C"}) for i in reversed(range(9000))]
        for index in (1, 3, 4, 8):
            rows[index]["analysis"] = binding
        rows[3]["id"] = rows[4]["id"]
        rows[8]["scope"] = "all"
        rows[3]["body"] = "other"
        rows.append(dict(base, id="old", status="retired", replaces=rows[1]["id"]))
        selected = memory._analysis_candidates_reference("analysis", binding,
            memory._recall_reference("analysis", date.today(), rows))
        self.assertEqual([rows[3], rows[4]], selected)
        expected = [dict(zip(("item","size"), memory._analysis_output_reference(row))) for row in selected]
        plans = [[row["size"],list(row["item"])[:-1]] for row in expected]
        with patch.object(memory, "scan_records", return_value=(rows,0)), \
             patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner.NativeProbe, "request") as probe:
            for output in (False, True):
                probe.return_value = {"indices":[3,4], **({"plans":plans} if output else {})}
                actual, projected = memory._analysis_read(Path("."), "analysis", binding, output=output)
                self.assertEqual(list(map(id, selected)), list(map(id, actual)))
                self.assertEqual(expected if output else None, projected)
                self.assertEqual(["analysis-recall"], [call.args[1] for call in probe.call_args_list])
                packet = probe.call_args.args[2]
                self.assertTrue(packet["packed"])
                self.assertLess(len(json.dumps(packet)), 1024*1024)
                sent = packet["records"]
                self.assertEqual(len(rows), len(sent))
                self.assertEqual(sent[1][0], sent[-1][4])
                self.assertEqual(sent[3][0], sent[4][0])
                self.assertIsNone(sent[-1][5])
                self.assertEqual([packet["binding"][k] for k in ("question","context")], sent[3][5])
                self.assertNotEqual(sent[0][5], sent[3][5])
                self.assertEqual(12 if output else 6, len(sent[0]))
                probe.reset_mock()
            self.assertEqual(len(json.dumps(rows[3]["id"], ensure_ascii=False)), sent[3][6])
            self.assertNotEqual(sent[3][8], sent[4][8])
            probe.return_value = {"indices":[0]}
            self.assertEqual((selected,None), memory._analysis_read(Path("."), "analysis", binding, output=True))
            probe.assert_called_once()

    def test_bulk_standalone_projection_restores_fields_and_rejects_wrong_width(self):
        from support import native_memory_analysis as owner
        rows = [dict(id=f"{i:08d}"+"한"*20, body="한😀", source="ref", digest="d",
                     applies_when="yes", not_when="no") for i in range(11000)]
        item, size = memory._analysis_output_reference(rows[0])
        plan = [size, list(item)[:-1]]
        with patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner.NativeProbe, "request", return_value={"plans":[plan]*len(rows)}) as probe:
            result = owner.project_output(rows)
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertTrue(packet["columns"])
            self.assertLess(len(json.dumps(packet)), 1024*1024)
            self.assertEqual([30,3,4,5,5,4], packet["records"][0])
            self.assertEqual({"item":item,"size":size}, result[0])
            self.assertEqual(rows[-1]["id"], result[-1]["item"]["id"])
            plan[0] += 1
            self.assertIsNone(owner.project_output(rows))

    def test_standalone_output_never_ranks_ids_and_keeps_costs_positional_after_overflow(self):
        from support import native_memory_analysis as owner
        rows = [dict(id=f"{i:08d}" + "한"*24, digest="d", body="한😀", source="ref",
                     applies_when="yes", not_when="no") for i in reversed(range(40000))]
        rows[1].update(id=rows[0]["id"], body='한"')
        rows[2] = {"id":"", "body":"\x00"}
        rows[3] = {"body":"\n"}
        expected = [memory._analysis_output_reference(row) for row in rows[:4]]
        layouts = [list(expected[i][0])[:-1] for i in (0,2,3)]
        plans = [[expected[0][1],0]] * len(rows)
        plans[1:4] = [[expected[i][1],i-1] for i in (1,2,3)]
        with patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner, "_encode_ordered_ids", side_effect=AssertionError("unneeded ID sort")), \
             patch.object(owner.NativeProbe, "request", return_value={"plans":{"layouts":layouts,"rows":plans}}) as probe:
            actual = owner.project_output(rows)
            probe.assert_called_once()
            flag, operation, packet = probe.call_args.args
            self.assertEqual(("--memory-probe","analysis-output"), (flag,operation))
            self.assertLess(len(json.dumps(packet)), 1024*1024)
            self.assertEqual([[34,3,4,5,5,4], [34,3,5,5,5,4], [2,None,8,None,None,None],
                              [None,None,4,None,None,None]], packet["records"][:4])
            self.assertEqual([{"item":item,"size":cost} for item,cost in expected], actual[:4])
            self.assertEqual(rows[-1]["id"], actual[-1]["item"]["id"])
            self.assertEqual(len(rows), len(actual))

    def test_distinct_large_bindings_keep_case_null_scope_and_durable_replacements(self):
        from support import native_memory_analysis as owner

        binding = {"question":"Q", "context":"C"}
        base = dict(id="a", scope="analysis", status="active", review_on="2099-01-01",
                    body="answer", source="ref", analysis=binding)
        rows = [base, dict(base, id="b", analysis=dict(binding, question="q")),
                dict(base, id="c", analysis=dict(binding, context=None)),
                dict(base, id="d", scope="all"), dict(base, id="e", status="retired", replaces="a"),
                dict(base, id="f", analysis=dict(binding, inputs="original"))]
        rows.extend(dict(base, id=f"item{i}", analysis={"question":"한"*290+str(i), "context":"😀"*290})
                    for i in range(220))
        self.assertGreater(len(json.dumps([r["analysis"] for r in rows])), 1024*1024)
        with patch.object(memory, "scan_records", return_value=(rows, 0)), \
             patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner.NativeProbe, "request") as probe:
            for output in (False, True):
                entry, size = memory._analysis_output_reference(rows[5])
                probe.return_value = {"indices":[5], **({"plans":[[size,list(entry)[:-1]]]} if output else {})}
                actual, plans = memory._analysis_read(Path("."), "analysis", binding, output=output)
                self.assertEqual([rows[5]], actual)
                self.assertIs(rows[5], actual[0])
                self.assertEqual([{"item":entry, "size":size}] if output else None, plans)
                probe.assert_called_once()
                packet = probe.call_args.args[2]
                self.assertLess(len(json.dumps(packet)), 1024*1024)
                self.assertTrue(packet["binding_codes"])
                sent = packet["records"]
                self.assertEqual(packet["binding"], sent[5]["analysis"])
                self.assertNotEqual(sent[0]["analysis"], sent[1]["analysis"])
                self.assertIsNone(sent[2]["analysis"]["context"])
                self.assertEqual(sent[0]["id"], sent[4]["replaces"])
                probe.reset_mock()
            for criteria, indices in ((binding, [0,4,5]), ({"context":None}, [2])):
                probe.return_value = {"indices":indices}
                expected = memory._analysis_candidates_reference("analysis", criteria, rows)
                self.assertEqual(expected, owner.NativeMemoryAnalysis.candidates("analysis", criteria, rows))
                self.assertLess(len(json.dumps(probe.call_args.args[2])), 1024*1024)
                probe.return_value = {"indices":[1]}
                self.assertIsNone(owner.NativeMemoryAnalysis.candidates("analysis", criteria, rows))
            probe.return_value = {"indices":[1]}
            self.assertEqual(([rows[5]], None), memory._analysis_read(Path("."), "analysis", binding, output=True))
        self.assertEqual({"question":"Q", "context":"C"}, binding)
        self.assertEqual("original", rows[5]["analysis"]["inputs"])

    def test_oversized_ids_keep_order_links_and_original_costs(self):
        from support import native_memory_analysis as owner
        binding = {"question": "Q", "context": "C"}
        suffix = '😀"\\\n' * 4300
        rows = [dict(id=str(i) + suffix, scope="analysis", status="active",
                     review_on="2099-01-01", body=str(i), source="ref", analysis=binding)
                for i in reversed(range(16))]
        rows += [dict(rows[3], body="duplicate"), dict(rows[0], status="retired", replaces=rows[1]["id"]),
                 dict(rows[0], id="", replaces=None)]
        selected = memory._recall_reference("analysis", date.today(), rows)
        indices = [rows.index(row) for row in selected]
        expected = [dict(zip(("item", "size"), memory._analysis_output_reference(row))) for row in selected]
        plans = [[entry["size"], list(entry["item"])[:-1]] for entry in expected]
        self.assertGreater(len(json.dumps(rows)), 1024 * 1024)
        with patch.object(memory, "scan_records", return_value=(rows, 0)), \
             patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner, "_encode_ordered_ids", side_effect=AssertionError("Python ID sort")), \
             patch.object(owner.NativeProbe, "request") as probe:
            for output in (False, True):
                probe.return_value = {"indices": indices, **({"plans": plans} if output else {})}
                result, projected = memory._analysis_read(Path("."), "analysis", binding, output=output)
                self.assertEqual(expected if output else None, projected)
                self.assertEqual(list(map(id, selected)), list(map(id, result)))
                probe.assert_called_once()
                payload = probe.call_args.args[2]
                self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                sent = payload["records"]
                self.assertEqual(sent[1][0], sent[-2][2])
                self.assertIsNone(sent[-1][2])
                self.assertEqual(sent[3][0], sent[-3][0])
                ids = ["".join(payload["id_chunks"][part] for part in row[0]) for row in sent]
                self.assertEqual([row["id"] for row in rows], ids)
                self.assertEqual(indices, sorted((i for i in range(len(rows)) if i not in (1, 17)),
                                                key=ids.__getitem__))
                if output:
                    self.assertTrue(all(detail[1] is None for detail in payload["details"]))
                    self.assertNotEqual(sent[3][3], sent[-3][3])
                probe.reset_mock()
            probe.return_value = {"plans": plans}
            self.assertEqual(expected, owner.project_output(selected))
            self.assertLess(len(json.dumps(probe.call_args.args[2])), 1024 * 1024)
            plans[1][0] -= 1
            self.assertIsNone(owner.project_output(selected))
            probe.return_value = None
            self.assertEqual((selected, None), memory._analysis_read(Path("."), "analysis", binding, output=True))
        self.assertTrue(rows[0]["id"].endswith(suffix))
        self.assertNotIn("id_width", rows[0])

    def test_chunk_overflow_still_charges_original_identifier_before_projection(self):
        from support import native_memory_analysis as owner
        binding = {"question":"Q", "context":"C"}
        row = dict(id="한"*710000, scope="analysis", status="active", review_on="2099-01-01",
                   body="candidate", source="ref", analysis=binding)
        rows = [row, dict(row, id="a", replaces=row["id"])]
        with patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner.NativeProbe, "request", return_value={"indices":[1]}) as probe:
            result, attempted = owner.NativeMemoryAnalysis.shortlist(
                "analysis", date.today(), rows, binding, output_rows=[])
            self.assertTrue(attempted)
            self.assertIs(rows[1], result[0])
            packet = probe.call_args.args[2]
            self.assertNotIn("id_chunks", packet)
            self.assertLess(len(json.dumps(packet)), 1024*1024)
            first, last = packet["records"]
            self.assertEqual(first["id"], last["replaces"])
            self.assertEqual(len(json.dumps(row["id"], ensure_ascii=False)), first["id_width"])

    def test_long_unique_text_keeps_selection_and_budget_in_one_bounded_request(self):
        from support import native_memory_analysis as owner
        binding = {"question": "Q", "context": "C"}
        rows = [dict(id=str(i), scope="analysis", status="active", review_on="2099-01-01",
                     body=str(i)+"한😀"*250, source='s"\\\n', analysis=dict(binding, inputs="private"))
                for i in range(250)]
        rows.append(dict(rows[0], id="new", status="retired", replaces="0"))
        rows[1]["analysis"]["question"] = "q"
        rows[2]["not_when"] = "except"
        selected = memory._analysis_candidates_reference("analysis", binding,
            memory._recall_reference("analysis", date.today(), rows))
        expected = [dict(zip(("item", "size"), memory._analysis_output_reference(row))) for row in selected]
        plans = [[r["size"], list(r["item"])[:-1]] for r in expected]
        self.assertGreater(len(json.dumps(selected)), 1024*1024)
        with patch.object(memory, "scan_records", return_value=(rows, 0)), \
             patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner.NativeProbe, "request") as probe:
            probe.return_value = {"indices": [int(r["id"]) for r in selected], "plans": plans}
            actual, projected = memory._analysis_read(Path("."), "analysis", binding, output=True)
            self.assertEqual(expected, projected)
            self.assertTrue(all(a is b for a, b in zip(actual, selected)))
            probe.assert_called_once()
            request = probe.call_args.args[2]
            self.assertTrue(request.get("widths"))
            self.assertLess(len(json.dumps(request)), 1024*1024)
            self.assertEqual("0", request["records"][-1]["replaces"])
            self.assertEqual({"question": "q", "context": "C"}, request["records"][1]["analysis"])
            self.assertEqual(len(json.dumps(rows[0]["source"], ensure_ascii=False)),
                             request["records"][0]["source"])
            self.assertEqual(len(rows[0]["body"])+2, request["records"][0]["body"])
            probe.return_value = {"plans": plans}
            self.assertEqual(expected, owner.project_output(selected))
            payload = probe.call_args.args[2]
            self.assertTrue(payload["widths"])
            self.assertNotIn("analysis", payload["records"][0])
            self.assertLess(len(json.dumps(payload)), 1024*1024)
            plans[0][0] += 1
            self.assertIsNone(owner.project_output(selected))
            probe.return_value = None
            self.assertIsNone(owner.project_output(selected))
        self.assertIsInstance(rows[0]["body"], str)

    def test_store_plans_skip_reprojection_but_still_check_inputs_sources_and_budget(self):
        from support import native_memory_analysis as owner
        binding = {"question": "Q", "context": "C", "inputs": "current"}
        template = dict(scope="analysis", analysis=binding, body="한😀", source="s", not_when="except")
        rows = [dict(template, id="a", analysis=dict(binding, inputs="stale")),
                dict(template, id="b", body="x"*500), dict(template, id="c"), dict(template, id="d")]
        plans = [[memory._analysis_output_reference(row)[1], ["id", "body", "source", "not_when"]]
                 for row in rows]
        expected, exact = memory._analysis_output_reference(rows[2])
        packet = {"items": rows, "plans": plans}
        with patch.object(memory, "store_dir", return_value=Path("/synthetic")), \
             patch("support.native_memory.store_profile", return_value=packet) as store, \
             patch.object(memory.EvidenceInputs, "capture", return_value="current"), \
             patch.object(memory, "_source_status", return_value={"source_status": "unchanged"}) as status, \
             patch.object(memory, "MAX_RECALL_CHARS", exact + 2), \
             patch.object(memory, "_analysis_output_reference", side_effect=AssertionError("Python projection")), \
             patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner.NativeProbe, "request", side_effect=AssertionError("second probe")):
            self.assertEqual([expected], memory._analysis_recall(Path("."), "analysis", "Q", "C"))
            store.assert_called_once()
            self.assertEqual(["b", "c", "d"], [call.args[1]["id"] for call in status.call_args_list])

    def test_preloaded_plans_follow_positions_even_for_duplicate_ids(self):
        from support import native_memory_analysis as owner
        binding = {"question": "Q", "context": "C"}
        rows = [dict(id="x", scope="analysis", body="one", source="s", analysis=binding),
                dict(id="x", scope="analysis", body="한😀two", source="s", analysis=binding)]
        expected = [dict(zip(("item", "size"), memory._analysis_output_reference(row))) for row in rows]
        plans = [[r["size"], ["id", "body", "source"]] for r in expected]
        with patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner.NativeProbe, "request", return_value={"indices": [0, 1], "plans": plans}) as probe:
            projected = []
            selected, attempted = owner.NativeMemoryAnalysis.shortlist(
                "analysis", date.today(), rows, binding, output_rows=projected)
            self.assertTrue(attempted)
            self.assertIs(selected[1], rows[1])
            self.assertEqual(expected, projected)
            probe.assert_called_once()
            probe.return_value = {"plans": plans}
            self.assertEqual(expected, owner.project_output(rows))
            probe.return_value = {"plans": plans[::-1]}
            self.assertIsNone(owner.project_output(rows))

    def test_plan_with_wrong_cost_shape_or_evidence_fields_cannot_bypass_reference(self):
        from support import native_memory_analysis as owner
        record = dict(id="a", body="abc", analysis={"inputs": "hidden"}, source_files=[])
        item, size = memory._analysis_output_reference(record)
        keys = ["id", "body"]
        with patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner.NativeProbe, "request") as probe:
            for plans in [None, [], [[True, keys]], [[size-1, keys]], [[size, keys[::-1]]],
                          [[size, ["id"]]], [[size, keys+["body"]]], [[size, keys+["analysis"]]],
                          [[size, keys+["source_files"]]], [[size, [[], "id"]]], [[size, keys, None]]]:
                probe.return_value = {"plans": plans}
                self.assertIsNone(owner.project_output([record]))
            probe.return_value = {"plans": [[size, keys]], "rows": [{"item": item, "size": size}]}
            self.assertIsNone(owner.project_output([record]))

    def test_scanned_listing_keeps_replacements_without_shipping_unrelated_text_or_evidence(self):
        from support import native_memory_analysis as owner
        binding = {"question":"Q", "context":"C"}
        plain = dict(id="other", status="active", scope="all", review_on="2099-01-01",
                     body="한"*500, source="reference", source_files=[{"path":"file", "blob":"a"*40}])
        candidate = dict(plain, id="a", scope="analysis", analysis=dict(binding, inputs="snapshot"),
                         digest="b"*64, applies_when="yes", not_when="except")
        rows = [dict(plain, id=str(i)) for i in range(500)]
        rows += [dict(candidate, id="old"), dict(plain, status="retired", replaces="old"), candidate]
        self.assertGreater(len(json.dumps(rows).encode()), 1024 * 1024)
        item, size = memory._analysis_output_reference(candidate)
        with patch.object(memory, "scan_records", return_value=(rows, 0)), \
                patch.object(owner.NativeProbe, "available", return_value=True), \
                patch.object(owner.NativeProbe, "request") as probe:
            for output in (True, False):
                probe.return_value = {"indices":[502], **({"rows":[{"item":item, "size":size}]} if output else {})}
                selected, projected = memory._analysis_read(Path("."), "analysis", binding, output=output)
                self.assertEqual([candidate], selected)
                self.assertIs(candidate, selected[0])
                self.assertEqual(probe.return_value.get("rows"), projected)
                payload = probe.call_args.args[2]
                self.assertIs(payload["sparse"], True)
                self.assertLess(len(json.dumps(payload).encode()), 1024 * 1024)
                sent = payload["records"]
                self.assertNotIn("body", sent[0])
                self.assertEqual("old", sent[501]["replaces"])
                self.assertEqual(binding, sent[502]["analysis"])
                self.assertNotIn("source_files", sent[502])
                self.assertEqual(output, "body" in sent[502])
                probe.assert_called_once()
                probe.reset_mock()

    def test_scanned_listing_keeps_malformed_path_errors_and_rejects_crossed_identity(self):
        from support import native_memory_analysis as owner
        binding = {"question":"Q", "context":"C"}
        record = dict(id="a", status="active", scope="analysis", body="x", source="s",
                      review_on="2099-01-01", analysis=dict(binding, question="q"))
        with patch.object(memory, "scan_records") as scan, patch.object(owner.NativeProbe, "available", return_value=True), \
                patch.object(owner.NativeProbe, "request") as probe:
            scan.return_value = ([record], 0)
            probe.return_value = {"indices":[0]}
            self.assertEqual([], memory._analysis_selection(Path("."), "analysis", binding))
            self.assertIs(probe.call_args.args[2]["sparse"], True)
            scan.return_value = ([dict(record, source_files=[{}])], 0)
            probe.return_value = None
            with self.assertRaisesRegex(KeyError, "path"):
                memory._analysis_selection(Path("."), "analysis", binding)
            self.assertNotIn("sparse", probe.call_args.args[2])

    def test_projection_rejects_wrong_budget_or_order_with_matching_values(self):
        from support import native_memory_analysis as owner
        record = {"id": "a", "body": "한😀\n" + "".join(map(chr, range(32))), "not_when": 'a"b'}
        item, size = memory._analysis_output_reference(record)
        with patch.object(owner.NativeProbe, "available", return_value=True), \
                patch.object(owner.NativeProbe, "request") as probe:
            for value, count in ((item, size - 1), (item, size + 1),
                                 (dict(reversed(list(item.items()))), size), (item, size)):
                rows = [{"item": value, "size": count}]
                probe.return_value = {"rows": rows}
                self.assertEqual(owner.project_output([record]), rows if value is item and count == size else None)

    def test_binding_reply_must_preserve_case_negation_and_input_validity(self):
        from support.native_memory_analysis import NativeMemoryAnalysis
        expected = {"question": "Do NOT skip", "context": "Case"}
        with patch.object(NativeMemoryAnalysis, "_request") as request:
            request.return_value = {"binding": expected}
            self.assertEqual(NativeMemoryAnalysis.binding(" Do NOT skip ", "Case "), request.return_value)
            for question, context in (("Do skip", "Case"), ("Do NOT skip", "case"),
                                      ("Do NOT skip", "Case\n"), ("Do NOT skip", " " * 300 + "Case")):
                self.assertIsNone(NativeMemoryAnalysis.binding(question, context))
            request.return_value = {"invalid": True}
            self.assertIsNone(NativeMemoryAnalysis.binding("Do NOT skip", "Case"))
            self.assertEqual(memory._analysis_binding("Do NOT skip", "Case"), expected)
            with self.assertRaises(ValueError):
                memory._analysis_binding("Do NOT skip", " ")

    def test_crossed_identity_declines_even_when_indices_and_fields_are_valid(self):
        from support import native_memory_analysis as owner
        binding = {"question": "Q", "context": "C"}
        good = {"id": "a", "scope": "analysis", "analysis": dict(binding, inputs="snapshot")}
        raw = {"question": " Q ", "context": " C "}
        with patch.object(owner.NativeProbe, "available", return_value=True), \
                patch.object(owner.NativeProbe, "request", return_value={"indices": [0]}), \
                patch("support.native_memory.store_profile") as store:
            store.return_value = {"items": [good]}
            self.assertEqual(owner.store_output(Path(), "analysis", date.today(), raw, query=True), ([good], None))
            for bad in (dict(good, scope="all"), dict(good, analysis=dict(good["analysis"], question="q")),
                        dict(good, analysis=dict(good["analysis"], context="other"))):
                store.return_value = {"items": [bad]}
                self.assertEqual(owner.store_output(Path(), "analysis", date.today(), raw, query=True), (None, None))
                self.assertIsNone(owner.NativeMemoryAnalysis.candidates("analysis", binding, [bad]))
                self.assertEqual(owner.NativeMemoryAnalysis.shortlist("analysis", date.today(), [bad], binding),
                                 (None, True))

    def test_separate_output_probe_rejects_crossed_rows_and_missing_fields(self):
        from support import native_memory_analysis as owner
        records = [{"id": "a", "body": "".join(map(chr, range(32))) + '"\\한😀'},
                   {"id": "b", "body": "other"}]
        rows = [dict(zip(("item", "size"), memory._analysis_output_reference(row))) for row in records]
        with patch.object(owner.NativeProbe, "available", return_value=True), \
                patch.object(owner.NativeProbe, "request") as probe:
            probe.return_value = {"rows": rows}
            self.assertEqual(owner.project_output(records), rows)
            probe.return_value = {"rows": rows[::-1]}
            self.assertIsNone(owner.project_output(records))
            probe.return_value = {"rows": rows}
            del rows[0]["item"]["body"]
            self.assertIsNone(owner.project_output(records))


class AnalysisReuseTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.environment = patch.dict(os.environ, {"MORU_STATE_HOME": str(self.root / "state")})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.git("init", "-q")
        for name, text in {"target.py": "from dependency import check\n", "dependency.py": "LIMIT = 1\n",
                           "config.json": '{"strict": true}\n', ".gitignore": ".moru/\n.env\n"}.items():
            (self.project / name).write_text(text)
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "baseline")
        self.review_on = (date.today() + timedelta(days=7)).isoformat()
        self.question = "Can check raise?"
        self.context = "Python 3; local inputs only; no external facts"

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.project), *args], check=True, capture_output=True)

    def capture(self, **overrides):
        values = dict(body="check can raise; inspect dependency before removing its handler.",
                      source="Reviewed target and dependency contract", scope="analysis", review_on=self.review_on,
                      source_paths=("target.py", "dependency.py"), analysis_question=self.question,
                      analysis_context=self.context)
        return memory._capture(self.project, **(values | overrides))

    def recall(self, **overrides):
        return memory._analysis_recall(self.project, overrides.get("scope", "analysis"),
                                       overrides.get("question", self.question), overrides.get("context", self.context))

    def test_raw_query_uses_one_store_request(self):
        from support.native_probe_transport import NativeProbe
        with patch.object(memory, "store_dir", return_value=self.root), \
                patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value={"items": []}) as probe:
            self.assertEqual(self.recall(question=" Q ", context=" C "), [])
            probe.assert_called_once()
            self.assertIn("store-analysis", probe.call_args.args)

    def test_declined_raw_query_uses_original_validation_and_selection(self):
        from support import native_memory_analysis as owner
        with patch.object(owner, "store_output", return_value=(None, None)) as store:
            self.assertEqual(self.recall(), [])
            store.assert_called_once()
            with self.assertRaises(ValueError):
                self.recall(context="   ")
            store.assert_called_once()

    def test_scanned_projection_reuses_original_and_rejects_mismatched_output(self):
        from support.native_probe_transport import NativeProbe
        record = self.capture()
        item, size = memory._analysis_output_reference(record)
        binding = {"question": self.question, "context": self.context}
        packet = {"indices": [0], "rows": [{"item": item, "size": size}]}
        with patch.object(memory, "scan_records", return_value=([record], 0)), \
             patch.object(NativeProbe, "available", return_value=True), \
             patch.object(NativeProbe, "request", return_value=packet) as probe:
            selected, rows = memory._analysis_read(self.project, "analysis", binding, output=True)
            self.assertIs(selected[0], record)
            self.assertEqual(rows, packet["rows"])
            probe.assert_called_once()
            self.assertIs(probe.call_args.args[2]["output"], True)
            packet["rows"][0]["item"] = dict(item, body="wrong")
            selected, rows = memory._analysis_read(self.project, "analysis", binding, output=True)
            self.assertIs(selected[0], record)
            self.assertIsNone(rows)

    def test_repeated_lookup_returns_original_conclusion_without_capture_or_model(self):
        record = self.capture()
        with patch.object(memory, "_capture", side_effect=AssertionError("unexpected write")):
            for _ in range(3):
                result = self.recall()
                self.assertEqual([record["id"]], [item["id"] for item in result])
                self.assertEqual(record["body"], result[0]["body"])
                self.assertEqual("candidate_only", result[0]["analysis_status"])

    def test_target_dependency_and_undeclared_config_drift_all_miss(self):
        self.capture()
        for name in ("target.py", "dependency.py", "config.json"):
            with self.subTest(name=name):
                path = self.project / name
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                self.assertEqual([], self.recall())
                path.write_bytes(original)
                self.assertTrue(self.recall())

    def test_added_deleted_and_renamed_inputs_miss(self):
        self.capture()
        extra = self.project / "new_config.json"
        extra.write_text("{}")
        self.assertEqual([], self.recall())
        extra.unlink()
        target = self.project / "target.py"
        contents = target.read_bytes()
        target.rename(self.project / "renamed.py")
        self.assertEqual([], self.recall())
        (self.project / "renamed.py").unlink()
        self.assertEqual([], self.recall())
        target.write_bytes(contents)
        self.assertTrue(self.recall())

    def test_scope_assumptions_case_negation_and_paraphrase_are_not_identity(self):
        self.capture()
        for values in ({"scope": "review"}, {"context": "production platform"},
                       {"question": "Can check not raise?"}, {"question": "Can CHECK raise?"},
                       {"question": "Does validation throw?"}, {"question": "Can  check raise?"}):
            with self.subTest(values=values):
                self.assertEqual([], self.recall(**values))
        self.assertTrue(self.recall(question=" Can check raise? "))

    def test_missing_declaration_partial_keys_and_invalid_values_rejected(self):
        for values in ({"source_paths": ()}, {"analysis_question": ""}, {"analysis_context": ""},
                       {"analysis_question": "x" * 301}, {"analysis_context": "line\nbreak"}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.capture(**values)
        self.assertEqual([], memory.scan_records(self.project)[0])

    def test_retired_expired_and_interrupted_replacement_never_resurrect(self):
        old = self.capture()
        with patch.object(memory, "_retire"):
            corrected = self.capture(body="Corrected conclusion", replaces=old["id"])
        self.assertEqual([corrected["id"]], [item["id"] for item in self.recall()])
        memory._retire(self.project, corrected["id"])
        self.assertEqual([], self.recall())
        record = self.capture()
        path = memory._record_path(self.project, record["id"])
        record["review_on"] = date.today().isoformat()
        record["digest"] = memory._digest(record)
        path.write_text(json.dumps(record))
        self.assertEqual([], self.recall())

    def test_tampered_or_malformed_analysis_metadata_fails_closed(self):
        record = self.capture()
        path = memory._record_path(self.project, record["id"])
        record["analysis"]["question"] = "Altered question"
        path.write_text(json.dumps(record))
        self.assertIsNone(memory.read_record(path))
        record["analysis"]["inputs"] = []
        record["digest"] = memory._digest(record)
        path.write_text(json.dumps(record))
        self.assertIsNone(memory.read_record(path))

    def test_unavailable_or_oversized_workspace_snapshot_misses(self):
        self.capture()
        for error in (OSError, ValueError, RuntimeError):
            with self.subTest(error=error), patch.object(memory.EvidenceInputs, "capture", side_effect=error):
                self.assertEqual([], self.recall())

    def test_legacy_capture_and_nonmatching_lookup_do_not_hash_workspace(self):
        with patch.object(memory.EvidenceInputs, "capture", side_effect=AssertionError("unexpected scan")):
            record = self.capture(analysis_question="", analysis_context="")
            self.assertTrue(memory.read_record(memory._record_path(self.project, record["id"])))
            self.assertEqual([], self.recall())
        self.capture()
        with patch.object(memory.EvidenceInputs, "capture", side_effect=AssertionError("unexpected scan")):
            self.assertEqual([], self.recall(question="Unrelated question"))

    def test_result_item_and_character_budgets(self):
        for _ in range(8):
            self.capture(body="x" * 500)
        result = self.recall()
        self.assertLessEqual(len(result), memory.MAX_RECALL_ITEMS)
        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False)), memory.MAX_RECALL_CHARS)

    def test_ignored_external_inputs_need_a_fresh_caller_context(self):
        self.capture()
        (self.project / ".env").write_text("MODE=changed\n")
        self.assertTrue(self.recall())  # Explicit limitation: ignored inputs are not auto-observed.
        self.assertEqual([], self.recall(context=self.context + "; MODE=changed"))

    def test_actual_capture_recall_cli_then_config_change(self):
        script = Path(memory.__file__)
        common = [sys.executable, "-B", str(script), "--project", str(self.project)]
        capture = subprocess.run([*common, "capture", "--scope", "analysis", "--source", "CLI evidence",
                                  "--review-on", self.review_on, "--source-path", "target.py",
                                  "--analysis-question", self.question, "--analysis-context", self.context],
                                 input="Stored CLI conclusion", text=True, capture_output=True, check=True)
        record = json.loads(capture.stdout)
        command = [*common, "recall", "--scope", "analysis", "--analysis-question", self.question,
                   "--analysis-context", self.context]
        result = subprocess.run(command, text=True, capture_output=True, check=True)
        self.assertEqual(record["id"], json.loads(result.stdout)[0]["id"])
        (self.project / "config.json").write_text('{"strict": false}\n')
        result = subprocess.run(command, text=True, capture_output=True, check=True)
        self.assertEqual([], json.loads(result.stdout))
        rejected = subprocess.run([*command, "--request", "lexical query"], text=True, capture_output=True)
        self.assertEqual(2, rejected.returncode)


if __name__ == "__main__":
    unittest.main()
