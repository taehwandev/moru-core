"""Real native memory files/scans against the original reader; synthetic data only."""
from datetime import date
import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unicodedata
import unittest
from unittest.mock import patch
import agent_project_memory as source
from native_pretool_support import environment,prepare,result
from support.native_memory import NativeMemory
from support.native_probe_transport import NativeProbe


class ScanResponseTests(unittest.TestCase):
    def test_profile_columns_keep_full_scan_and_ranked_records_after_layout_overflow(self):
        from support.native_memory import store_profile

        def wire(packet):
            raw = json.dumps({"schema_version":1,"result":packet},separators=(",",":"))
            return NativeProbe._result(raw.encode())

        rows = []
        for i in range(6000):
            row = dict(schema_version=1, id=f"{i:016x}", status="active" if i%2 == 0 else "approved",
                       scope="project-" + "x"*32, source="guide", body=f"body{i}",
                       review_on="2099-01-01" if i%3 else "2099-02-01", extra={"test":i})
            row["digest"] = source._digest(row)
            rows.append(dict(reversed(list(row.items()))) if i%2 else row)
        for operation in ("scan", "raw", "recall"):
            ordered = rows if operation == "scan" else rows[::-1]
            texts, layouts, before, after = {}, {}, [], []
            profiles = {k:{} for k in ("status","scope","review_on")}
            for row in ordered:
                item = row.copy()
                for name in ("body","source"):
                    item[name] = texts.setdefault(item[name],len(texts))
                layout = layouts.setdefault(tuple(item),len(layouts))
                before.append([layout,*item.values()])
                for name, slots in profiles.items():
                    item[name] = slots.setdefault(item[name],len(slots))
                after.append([layout,*item.values()])
            table = {"keys":[list(keys) for keys in layouts],"values":list(texts)}
            self.assertIsNone(wire(dict(records=before,unreadable=15,scan_texts=table)))
            table["profiles"] = {k:list(values) for k,values in profiles.items()}
            expected = ordered
            if operation == "recall":
                table["previous"] = ["prior"]
                after = [[item,{"previously":0}] for item in after]
                expected = [[row,{"previously":"prior"}] for row in ordered]
            packet = (dict(records=after,unreadable=15,scan_texts=table) if operation == "scan"
                      else dict(items=after,item_texts=table))
            reply = wire(packet)
            self.assertIsNotNone(reply)
            with patch.object(source,"store_dir",return_value=Path("synthetic")), \
                 patch.object(source,"ordered_paths",side_effect=AssertionError("directory replay")), \
                 patch.object(NativeProbe,"request",return_value=reply) as probe:
                if operation == "scan":
                    actual, rejected = source.scan_records(Path("synthetic"))
                    self.assertEqual(15,rejected)
                else:
                    flags = {"raw":True} if operation == "raw" else {}
                    actual = store_profile("recall",Path("synthetic"),**flags)["items"]
            probe.assert_called_once()
            self.assertEqual(json.dumps(expected),json.dumps(actual))
            self.assertEqual(packet,reply)

    def test_invalid_profile_columns_decline_before_exposing_any_record(self):
        from support.native_memory import store_profile

        keys = [["id","body","source","scope","status","review_on"]]
        rows = [[0,f"{i:016x}",0,1,0,i,0] for i in range(2)]
        profiles = dict(scope=["task"],status=["active","retired"],review_on=["2028-02-29"])
        table = dict(keys=keys,values=["text","guide"],profiles=profiles)
        invalid = [None,{},dict(profiles,extra=[]),dict(profiles,scope=["X"]),
                   dict(profiles,status=["active","retired","pending"]),dict(profiles,status=["active"]*2),
                   dict(profiles,status=["active","invalid"]),dict(profiles,review_on=["1999-01-01"]),
                   dict(profiles,review_on=["2026-02-29"]),dict(profiles,review_on=["20281231"])]
        cases = [(rows, dict(table,profiles=value)) for value in invalid]
        for index, value in ((4,True),(4,-1),(5,1),(6,"0")):
            bad = copy.deepcopy(rows)
            bad[0][index] = value
            cases.append((bad,table))
        for data, fields in cases:
            with patch.object(NativeProbe,"request",side_effect=[
                    dict(records=data,unreadable=0,scan_texts=fields),dict(items=data,item_texts=fields)]):
                self.assertIsNone(NativeMemory.files("scan",Path("synthetic")))
                self.assertIsNone(store_profile("recall",Path("synthetic"),raw=True))

    def test_profile_columns_preserve_evidence_and_analysis_plan_positions(self):
        from support.native_memory import store_profile

        keys = ["id","body","source","scope","status","review_on","source_files","analysis"]
        profiles = dict(scope=["task"], status=["active"], review_on=["2028-02-29"])
        table = dict(keys=[keys],values=["text","guide"],profiles=profiles,queries=["Q","C"],
                     files=[dict(path="file",blob="c"*40)])
        rows = [[0,f"{i:016x}",0,1,0,0,0,[0],dict(question=0,context=1,inputs=f"{i:064x}")] for i in (2,1)]
        expected = [dict(id=row[1],body="text",source="guide",scope="task",status="active",
                         review_on="2028-02-29",source_files=table["files"],
                         analysis=dict(question="Q",context="C",inputs=row[-1]["inputs"])) for row in rows]
        plans = [[size,list(item)[:-1]] for item,size in map(source._analysis_output_reference,expected)]
        packet = dict(items=rows,item_texts=table,plans=plans)
        original = copy.deepcopy(packet)
        with patch.object(NativeProbe,"request",return_value=packet):
            actual = store_profile("analysis",Path("synthetic"),output=True)
        self.assertEqual(dict(items=expected,plans=plans),actual)
        actual["items"][0]["source_files"][0]["path"] = "changed"
        self.assertEqual("file",actual["items"][1]["source_files"][0]["path"])
        self.assertEqual(original,packet)

    def test_shared_analysis_queries_keep_each_input_digest_and_reject_stale_sources(self):
        def wire(packet):
            envelope = {"schema_version":1,"result":packet}
            return NativeProbe._result(json.dumps(envelope,ensure_ascii=False,separators=(",",":")).encode())

        query = ["문"*300,"답"*300]
        files = [{"path":"guide","blob":"a"*40}]
        current = "f"*64
        rows, layouts, legacy, packed, plans = [], {}, [], [], []
        for i in range(1200):
            row = self.row(i)
            fields = {"question":query[0],"context":query[1],"inputs":current if i in (9,13) else f"{i:064x}"}
            row["analysis"] = fields if i%2 == 0 else dict(reversed(list(fields.items())))
            row["source_files"] = files
            row["digest"] = source._digest(row)
            item, size = source._analysis_output_reference(row)
            plans.append([size,list(item)[:-1]])
            rows.append(row)
        for record in self.packet(rows)["records"]:
            record["source_files"] = [0]
            layout = layouts.setdefault(tuple(record),len(layouts))
            legacy.append([layout,*record.values()])
            record["analysis"] = dict(record["analysis"],question=0,context=1)
            packed.append([layout,*record.values()])
        table = {"keys":list(layouts),"files":files,"values":self.packet([])["scan_texts"]}
        self.assertIsNone(wire({"items":legacy,"item_texts":table}))
        table["queries"] = query
        reply = wire({"items":packed,"item_texts":table,"plans":plans})
        self.assertIsNotNone(reply)
        with patch.object(source,"store_dir",return_value=Path("synthetic")), \
             patch.object(source,"ordered_paths",side_effect=AssertionError("rescan")), \
             patch.object(source.EvidenceInputs,"capture",return_value=current), \
             patch.object(source,"_source_status",side_effect=[{"source_status":"changed"},
                                                              {"source_status":"unchanged"}]) as status, \
             patch.object(NativeProbe,"request",side_effect=[reply]) as probe:
            result = source._analysis_recall(Path("synthetic"),"task",*query)
            self.assertEqual([source._analysis_output_reference(rows[13])[0]],result)
            self.assertEqual([rows[9],rows[13]],[c.args[1] for c in status.call_args_list])
            self.assertEqual(["store-analysis"],[c.args[1] for c in probe.call_args_list])
        scan = wire({"records":packed,"scan_texts":table,"unreadable":3})
        with patch.object(NativeProbe,"request",return_value=scan):
            restored = NativeMemory.files("scan",Path("synthetic"))
            self.assertEqual(3,restored["unreadable"])
            self.assertEqual(json.dumps(rows),json.dumps(restored["records"]))

    def test_decline_invalid_query_tables_before_accepting_analysis_candidates(self):
        from support.native_memory import store_profile

        binding = {"question":0,"context":1,"inputs":"b"*64}
        queries = ["Q","C"]
        for texts, change in [
                (None,{}), ([],{}), (["Q","Q"],{}), (["Q","C","D"],{}), ([" Q","C"],{}),
                (["Q","C"*301],{}), (["Q","C\n"],{}), ([1,"C"],{}), (queries,{"inputs":"old"}),
                (queries,{"context":True}), (queries,{"question":1,"context":0}),
                (queries,{"context":2}), (queries,{"context":-1}), (queries,{"extra":"!"})]:
            table = {"keys":[["id","source_files","analysis","body","source"]],"queries":texts,
                     "files":[{"path":"a","blob":"a"*40}],"values":["body","src"]}
            data = [[0,"0"*16,[0],dict(binding,**change),0,1]]
            with patch.object(NativeProbe,"request",return_value={"items":data,"item_texts":table}):
                self.assertIsNone(store_profile("analysis",Path("synthetic")))

    def test_previous_table_preserves_rank_gaps_overrides_and_source_checks_without_rescan(self):
        from types import SimpleNamespace

        def wire(items, table):
            packet = {"schema_version":1, "result":{"items":items,"item_texts":table}}
            return NativeProbe._result(json.dumps(packet,ensure_ascii=False,separators=(",",":")).encode())

        prior = ["이"*159+"…","😀"*160]
        files = [{"path":"guide","blob":"b"*40}]
        rows, layouts, legacy, packed, expected = [], {}, [], [], []
        for i in range(2000):
            row = self.row(2000-i)
            row["previously"] = "stored"
            if i%5 == 4:
                row.pop("replaces")
            else:
                row["replaces"] = f"{3000+i%2:016x}"
            if i%3 == 0:
                row["source_files"] = files
            row["digest"] = source._digest(row)
            rows.append(row)
        for i, record in enumerate(self.packet(rows)["records"]):
            if "source_files" in record:
                record["source_files"] = [0]
            layout = layouts.setdefault(tuple(record),len(layouts))
            cells = [layout,*record.values()]
            previous = {} if i%5 == 4 else {"previously":prior[i%2]}
            legacy.append([cells,previous])
            packed.append([cells,{} if not previous else {"previously":i%2}])
            evidence = {"source_status":"changed"} if i%3 == 0 else {}
            expected.append(dict(rows[i],**previous,**evidence))
        table = {"keys":list(layouts),"files":files,"values":self.packet([])["scan_texts"]}
        self.assertIsNone(wire(legacy,table))
        response = wire(packed,dict(table,previous=prior))
        self.assertIsNotNone(response)
        args = SimpleNamespace(scope="task",request="",target_summary="",target_path=[])
        with patch.object(source,"store_dir",return_value=Path("synthetic")), \
             patch.object(source,"scan_records",side_effect=AssertionError("rescan")), \
             patch.object(source,"_source_status",side_effect=lambda _,r,b:{"source_status":"changed"}
                          if "source_files" in r else {}) as status, \
             patch.object(NativeProbe,"request",return_value=response) as request:
            self.assertEqual(expected,source._cli_recall(Path("synthetic"),args))
            request.assert_called_once()
            self.assertEqual(len(rows),status.call_count)

    def test_invalid_previous_table_declines_all_pairs_and_non_cli_consumers(self):
        from support.native_memory import store_profile

        data = [0,"0"*16,0,1]
        table = {"keys":[["id","body","source"]],"values":["body","src"]}
        for previous, value in [
                ([],0), ([""],0), (["a"*161],0), ([False],0), (["a","a"],0), (["a","b"],1),
                (["a","b"],0), (["a"],-1), (["a"],True), (["a"],1), (["a"],"raw"), (None,0)]:
            reply = {"items":[[data,{"previously":value}]],"item_texts":dict(table,previous=previous)}
            with patch.object(NativeProbe,"request",return_value=reply):
                self.assertIsNone(store_profile("recall",Path("synthetic")))
        reply = {"items":[data],"item_texts":dict(table,previous=["a"])}
        with patch.object(NativeProbe,"request",return_value=reply):
            self.assertIsNone(store_profile("analysis",Path("synthetic")))
            self.assertIsNone(store_profile("recall",Path("synthetic"),raw=True))

    def test_source_table_keeps_order_and_independent_files_for_scan_recall_and_analysis(self):
        from support.native_memory import store_profile

        def wire(result):
            raw = json.dumps({"schema_version":1,"result":result}, ensure_ascii=False, separators=(",",":"))
            return NativeProbe._result(raw.encode())

        files = [{"path":f"docs/{i}/"+"메"*100, "blob":"b"*40} for i in range(3)]
        files.append(dict(reversed(list(files[0].items()))))
        rows = []
        for i in range(1200):
            row = self.row(i)
            if i%4:
                row["source_files"] = [files[0 if i%2 else 3],files[1],files[2]]
            row["digest"] = source._digest(row)
            rows.append(row)
        for op in ("scan","recall","analysis"):
            ordered = rows if op == "scan" else rows[::-1]
            layouts, columns, legacy = {}, [], []
            prior = [{"previously":str(i)} for i in range(len(ordered))]
            for row in self.packet(ordered)["records"]:
                slot = layouts.setdefault(tuple(row), len(layouts))
                legacy.append([slot,*row.values()])
                if "source_files" in row:
                    row["source_files"] = [0 if row["extra"]["index"]%2 else 3,1,2]
                columns.append([slot,*row.values()])
            table = {"keys":list(layouts), "values":self.packet([])["scan_texts"]}
            self.assertIsNone(wire({"items":legacy, "item_texts":table}))
            table["files"] = files
            expected = ordered
            if op == "recall":
                columns = list(zip(columns,prior))
                expected = [[row,prev] for row,prev in zip(ordered,prior)]
            reply = wire({"records":columns,"unreadable":7,"scan_texts":table} if op == "scan"
                         else {"items":columns,"item_texts":table})
            self.assertIsNotNone(reply)
            with patch.object(NativeProbe,"request",return_value=reply) as probe:
                if op == "scan":
                    packet = NativeMemory.files("scan",Path("synthetic"))
                    self.assertIsNotNone(packet)
                    self.assertEqual(packet["unreadable"],7)
                    actual = packet["records"]
                else:
                    actual = store_profile(op,Path("synthetic"))["items"]
                probe.assert_called_once()
            self.assertEqual(json.dumps(expected),json.dumps(actual))
            if op == "scan":
                actual[1]["source_files"][0].clear()
                self.assertEqual(files[0],actual[3]["source_files"][0])

    def test_invalid_source_table_declines_before_returning_any_record(self):
        from support.native_memory import store_profile

        a = {"path":"a", "blob":"a"*40}
        b = {"blob":"b"*64, "path":"b"}
        for files, refs in [
            ([],[0]), (None,[0]), ([a,b],[1,0]), ([a,b],[0]), ([a,a],[0,1]),
            ([a,b],[0,True]), ([a],[0,0]), ([a],[]), ([a],-1), ([a],[0,1]),
            ([a,dict(a,blob=b["blob"])],[0,1]), ([dict(a,path="../outside")],[0]),
            ([dict(a,blob="x"*40)],[0]), ([dict(a,extra=True)],[0]), ([None],[0]),
        ]:
            table = {"keys":[["id","body","source","source_files"]],"values":["text","src"],"files":files}
            data = [[0,"0"*16,0,1,refs]]
            with patch.object(NativeProbe,"request",side_effect=[
                    {"records":data,"unreadable":0,"scan_texts":table},{"items":data,"item_texts":table}]):
                self.assertIsNone(NativeMemory.files("scan",Path("synthetic")))
                self.assertIsNone(store_profile("analysis",Path("synthetic")))

    def test_compressed_analysis_keeps_costs_and_checks_evidence_without_an_output_probe(self):
        from support.native_memory_analysis import store_output

        binding = {"question":"Q", "context":"C"}
        rows = []
        for i in range(640):
            row = self.row(i)
            row.pop("replaces", None)
            row["analysis"] = dict(binding, inputs="current" if i in (4,6) else "old")
            row["source_files"] = [{"path":"guide.md", "blob":"b"*40}]
            row["digest"] = source._digest(row)
            rows.append(row)
        expected = [source._analysis_output_reference(row) for row in rows]
        plans = [[size,list(item)[:-1]] for item,size in expected]
        packed = self.packet(rows)
        response = {"items":packed["records"],"item_texts":packed["scan_texts"],"plans":plans}

        def wire(result):
            raw = json.dumps({"schema_version":1,"result":result}, ensure_ascii=False, separators=(",", ":"))
            return NativeProbe._result(raw.encode())

        self.assertIsNone(wire({"items":rows}))
        self.assertIsNotNone(wire(response))
        with patch.object(source,"store_dir",return_value=Path("synthetic")), \
             patch.object(source,"ordered_paths",side_effect=AssertionError("rescan")), \
             patch.object(source.EvidenceInputs,"capture",return_value="current"), \
             patch.object(source,"_source_status",side_effect=[{"source_status":"changed"},
                                                              {"source_status":"unchanged"}]) as status, \
             patch.object(NativeProbe,"request",side_effect=[wire(response)]) as probe:
            actual = source._analysis_recall(Path("synthetic"), "task", " Q ", " C ")
            self.assertEqual([expected[6][0]],actual)
            self.assertEqual([rows[4],rows[6]],[call.args[1] for call in status.call_args_list])
            probe.assert_called_once()
            self.assertEqual("store-analysis", probe.call_args.args[1])
        projected = [{"item":item, "size":size} for item,size in expected]
        for changes, result in [
            ({"plans":plans}, (rows,projected)),
            ({"plans":[[0,plans[0][1]],*plans[1:]]}, (rows,None)),
            ({"plans":plans[::-1]}, (rows,None)),
            ({"plans":[],"rows":[]}, (None,None)),
            ({"item_texts":[]}, (None,None)),
        ]:
            with patch.object(NativeProbe,"request",return_value=wire(dict(response,**changes))):
                self.assertEqual(result, store_output(Path("synthetic"),"task",date(2026,12,22),binding))

    def test_distinct_short_bodies_share_ordered_fields_for_scan_and_selection(self):
        from support.native_memory import store_profile

        def wire(packet):
            raw = json.dumps({"schema_version":1,"result":packet},ensure_ascii=False,separators=(",",":"))
            return NativeProbe._result(raw.encode())

        rows = []
        for i in range(3300):
            row = dict(self.row(i), body=f"{i:016x} synthetic distinct source text")
            row["digest"] = source._digest(row)
            if i%2:
                row = dict(reversed(list(row.items())))
            rows.append(row)
        for operation in ("scan","recall","analysis","raw"):
            scan = operation == "scan"
            ordered = rows if scan else rows[::-1]
            layouts, texts, packed, columns = {}, {}, [], []
            for row in ordered:
                item = row.copy()
                for key in ("body","source","applies_when","not_when"):
                    if key in item:
                        item[key] = texts.setdefault(item[key],len(texts))
                packed.append(item)
                columns.append([layouts.setdefault(tuple(item),len(layouts)),*item.values()])
            self.assertIsNone(wire({"records":packed,"unreadable":2,"scan_texts":list(texts)}))
            table = {"keys":list(layouts),"values":list(texts)}
            expected = ordered
            if operation == "recall":
                previous = [{"previously":str(i)} for i in range(len(rows))]
                columns = list(zip(columns,previous))
                expected = [[row,prior] for row,prior in zip(ordered,previous)]
            response = wire({"records":columns,"unreadable":2,"scan_texts":table} if scan
                            else {"items":columns,"item_texts":table})
            self.assertIsNotNone(response)
            with patch.object(source,"store_dir",return_value=Path("synthetic")), \
                 patch.object(source,"ordered_paths",side_effect=AssertionError("directory replay")), \
                 patch.object(NativeProbe,"request",return_value=response) as probe:
                if scan:
                    actual, rejected = source.scan_records(Path("synthetic"))
                    self.assertEqual(2,rejected)
                else:
                    actual = (store_profile("recall",Path("synthetic"),raw=True) if operation == "raw"
                              else store_profile(operation,Path("synthetic")))["items"]
            probe.assert_called_once()
            self.assertEqual(json.dumps(expected),json.dumps(actual))
            if scan:
                actual[0]["extra"]["nested"].clear()
                self.assertEqual([True,None],actual[1]["extra"]["nested"])

    def test_invalid_key_tables_never_return_partial_scan_or_selection(self):
        from support.native_memory import store_profile

        keys = ["id","body","source"]
        rows = [[0,f"{i:016x}",0,1] for i in range(2)]
        table = {"keys":[keys],"values":["text","guide"]}
        oversized = dict(table,keys=[[*keys,"한"*180000]])
        for fields, data in [
                (dict(table,keys=bad),rows) for bad in
                (None,[],[{}],[keys,keys],[keys,keys[::-1]],[[*keys,1]],[[*keys,"id"]])
        ] + [(dict(table,extra=True),rows), (table, [rows[0],None]),
             (oversized,[[*r,None] for r in rows]), (dict(table,keys=[[*keys,"\ud800"]]),[[*r,None] for r in rows]),
             (table,[rows[0],rows[1][:-1]]), (table,[rows[0],rows[1]+[0]]),
             (table,[[True,*rows[0][1:]],rows[1]]),(table,[[1,*rows[0][1:]],rows[1]])]:
            with patch.object(NativeProbe,"request",side_effect=[
                    {"records":data,"unreadable":0,"scan_texts":fields},
                    {"items":data,"item_texts":fields}]):
                self.assertIsNone(NativeMemory.files("scan",Path("synthetic")))
                self.assertIsNone(store_profile("analysis",Path("synthetic")))

    def test_store_selection_keeps_ranked_items_previous_and_analysis_without_rescan(self):
        from types import SimpleNamespace
        from support.native_memory_analysis import store_output

        binding = {"question":"Q", "context":"C"}
        # Earlier dates come first even when the filename order is reversed.
        rows = [self.row(i) for i in reversed(range(640))]
        for i, row in enumerate(rows):
            row["replaces"] = f"{i+640:016x}"
            row["review_on"] = date.fromordinal(date(2099,1,1).toordinal()+i).isoformat()
            row["analysis"] = dict(binding, inputs="a"*64)
            row["source_files"] = [{"path":"guide.md", "blob":"b"*40}]
            row["digest"] = source._digest(row)
        packed = self.packet(rows)
        previous = [{"previously":f"entry {i}"} for i in range(len(rows))]
        flat = {"items":packed["records"], "item_texts":packed["scan_texts"]}
        pairs = dict(flat, items=list(zip(flat["items"], previous)))

        def wire(obj):
            raw = json.dumps({"schema_version":1, "result":obj}, ensure_ascii=False, separators=(",", ":"))
            return NativeProbe._result(raw.encode())

        self.assertIsNone(wire({"items":rows}))
        self.assertIsNone(wire({"items":list(zip(rows, previous))}))
        today = date(2026,12,22)
        args = SimpleNamespace(scope="task", request="", target_summary="", target_path=[])
        with tempfile.TemporaryDirectory() as tmp, patch.object(source, "store_dir", return_value=Path(tmp)), \
             patch.object(source, "ordered_paths", side_effect=AssertionError("directory replay")), \
             patch.object(NativeProbe, "request", side_effect=[wire(flat), wire(pairs), wire(flat)]) as request, \
             patch.object(source, "_source_status", return_value={"source_status":"changed"}) as status:
            self.assertEqual(rows, source._recall(Path(tmp), "task", today=today))
            expected = [dict(r, **p, source_status="changed") for r,p in zip(rows, previous)]
            self.assertEqual(expected, source._cli_recall(Path(tmp), args))
            self.assertEqual(len(rows), status.call_count)
            self.assertEqual((rows, None), store_output(Path(tmp), "task", today, binding))
        self.assertEqual(["store-recall", "store-recall", "store-analysis"],
                         [call.args[1] for call in request.call_args_list])

    def test_invalid_selected_items_decline_before_consuming_any_rows(self):
        from support.native_memory import store_profile

        row = self.row(0)
        packed = self.packet([row])
        item = packed["records"][0]
        packet = {"items":[item], "item_texts":packed["scan_texts"]}
        for op, fields, reply in (
                ("recall", {}, packet),
                ("recall", {"raw":True}, dict(packet, items=[[item, {}]])),
                ("recall", {}, dict(packet, items=[[item]])),
                ("analysis", {}, dict(packet, items=[item,item])),
                ("analysis", {}, dict(packet, items=[dict(item, body=False)])),
                ("analysis", {}, dict(packet, plans=[])),
                ("history", {}, packet)):
            with self.subTest(op=op, fields=fields), patch.object(NativeProbe, "request", return_value=reply):
                self.assertIsNone(store_profile(op, Path("synthetic"), **fields))
        with tempfile.TemporaryDirectory() as tmp, patch.object(source, "store_dir", return_value=Path(tmp)), \
             patch.object(NativeProbe, "request", side_effect=[dict(packet, item_texts=[]),
                          {"records":[row],"unreadable":0}, None]) as request:
            self.assertEqual([row], source._recall(Path(tmp), "task"))
        self.assertEqual(["store-recall", "scan", "recall"], [c.args[1] for c in request.call_args_list])

    def row(self, index):
        row = {"schema_version":1, "id":f"{index:016x}", "status":"active", "scope":"task",
               "source":"Guide!", "body":"검" * 500, "review_on":"2099-01-01",
               "applies_when":"오늘", "extra":{"index":index, "nested":[True, None]}}
        if index:
            row.update(replaces=f"{index-1:016x}", not_when="Guide!")
        row["digest"] = source._digest(row)
        return row

    def packet(self, rows):
        packed = [dict(row, body=0, source=1, applies_when=2,
                       **({"not_when":1} if "not_when" in row else {})) for row in rows]
        return {"records":packed, "unreadable":2, "scan_texts":["검"*500, "Guide!", "오늘"]}

    def test_large_scan_keeps_record_order_metadata_and_rejected_count_without_reopening(self):
        def receive(packet):
            wire = json.dumps({"schema_version":1, "result":packet}, ensure_ascii=False, separators=(",", ":"))
            return NativeProbe._result(wire.encode())

        rows = [self.row(i) for i in range(640)]
        self.assertIsNone(receive({"records":rows, "unreadable":2}))
        response = receive(self.packet(rows))
        self.assertIsNotNone(response)
        with tempfile.TemporaryDirectory() as tmp, patch.object(source, "store_dir", return_value=Path(tmp)), \
             patch.object(source, "ordered_paths", side_effect=AssertionError("Python directory replay")), \
             patch.object(NativeProbe, "request", return_value=response) as request:
            records, unreadable = source.scan_records(Path(tmp))
        request.assert_called_once()
        self.assertEqual((rows, 2), (records, unreadable))
        self.assertEqual(json.dumps(rows), json.dumps(records))
        self.assertEqual(0, response["records"][0]["body"])
        records[0]["extra"]["nested"].clear()
        self.assertEqual([True, None], records[1]["extra"]["nested"])

    def test_invalid_slots_decline_the_whole_scan_and_use_the_original_reader(self):
        rows = [self.row(i) for i in range(2)]
        packet = self.packet(rows)
        table = packet["scan_texts"]
        first, second = packet["records"]
        bad_rows = [dict(second, source=i) for i in (True, -1, 3, "1", 0)]
        bad_rows += [dict(second, id=first["id"]), dict(second, not_when=None),
                     {k:v for k,v in second.items() if k != "body"}]
        invalid = [dict(packet, records=[first, row]) for row in bad_rows]
        invalid.extend(dict(packet, scan_texts=items)
                       for items in (None, [], table+["unused"], [*table[:2], 2], [*table[:2], table[1]]))
        invalid.extend([dict(packet, unreadable=True), dict(packet, extra=True)])
        with tempfile.TemporaryDirectory() as tmp, patch.object(source, "store_dir", return_value=Path(tmp)):
            directory = Path(tmp)
            (directory / (rows[0]["id"] + ".json")).write_text(json.dumps(rows[0]), encoding="utf-8")
            (directory / "bad.json").write_text("{", encoding="utf-8")
            for i, response in enumerate(invalid):
                with self.subTest(i=i), patch.object(NativeProbe, "request", side_effect=[response, None, None]):
                    self.assertEqual(([rows[0]], 1), source.scan_records(directory))

    def test_plain_responses_keep_the_old_scan_and_record_contracts(self):
        row = self.row(0)
        scan = {"records":[row], "unreadable":0}
        with patch.object(NativeProbe, "request", side_effect=[scan, {"record":row}, self.packet([row])]):
            self.assertEqual(scan, NativeMemory.files("scan", Path("synthetic")))
            self.assertEqual({"record":row}, NativeMemory.files("record", Path("synthetic")))
            self.assertIsNone(NativeMemory.files("record", Path("synthetic")))


class NativeMemoryFilesTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory(prefix="native-memory-files-")
        self.addCleanup(temporary.cleanup)
        self.base=Path(temporary.name).resolve()
        self.entry,self.project=prepare(self.base)
        empty=self.base/"empty"; empty.mkdir()
        self.env={**environment(self.base),"PATH":str(empty)}
        self.directory=self.base/"records"; self.directory.mkdir()
        self.path=self.directory/"0123456789abcdef.json"

    def record(self,**fields):
        value={"schema_version":1,"id":"0123456789abcdef","status":"active","scope":"task",
               "body":"프로필 화면; src/ui/ProfileScreen.kt","source":"checked source",
               "review_on":"2099-01-01",**fields}
        value["digest"]=source._digest(value)
        return value

    def write(self,value,path=None):
        path=path or self.path
        path.write_text(json.dumps(value,ensure_ascii=False),encoding="utf-8")
        return path

    def native(self,operation,path=None):
        with patch.dict(os.environ,self.env,clear=True):
            return NativeMemory.files(operation,path or self.path)

    def original(self,path=None):
        with patch.dict(os.environ,{**self.env,"MORU_LAUNCHER_BACKEND":"python"},clear=True):
            return source.read_record(path or self.path)

    def parity(self,value):
        self.write(value)
        before=self.path.read_bytes()
        expected=self.original()
        actual=self.native("record")
        self.assertIsNotNone(actual)
        self.assertEqual(expected,actual["record"])
        if expected is not None:
            self.assertEqual(list(expected),list(actual["record"]))
        self.assertEqual(before,self.path.read_bytes())
        return actual["record"]

    def raw(self,operation,path,**options):
        return subprocess.run([str(self.entry.with_name("moru-hook-native")),str(self.entry),
            "--memory-probe",operation],input=json.dumps({"unicode":unicodedata.unidata_version,
            "path":str(path)}).encode(),capture_output=True,cwd=self.project,env=self.env,timeout=8,**options)

    def test_valid_fields_metadata_types_and_python_schema_equality(self):
        for schema in (1,True,1.0):
            value=self.record(schema_version=schema,created_at="unchanged",unknown={"z":[],"a":-0.0},
                extra=[None,False,1,1.0,2**63,2**64-1])
            actual=self.parity(value)
            self.assertIs(type(actual["schema_version"]),type(schema))
            for a,b in zip(value["extra"],actual["extra"]): self.assertIs(type(a),type(b))
        for replaces in (None,False,0,0.0,"",[],{},"a"*16): self.parity(self.record(replaces=replaces))

    def test_conditions_sources_analysis_and_canonical_digest_match(self):
        files=[{"blob":"b"*64,"path":"src/프로필.py"},{"path":"docs/schema.json","blob":"a"*40}]
        value=self.record(source_files=files,applies_when="when queue changes",not_when="not billing",
            analysis={"inputs":"c"*64,"context":"Exact Case != identity","question":"Can check fail?"})
        self.assertEqual(value,self.parity(value))
        for body in ('quotes " and \\ and tab words','한글 é e\u0301 😀 \u007f','line separator \u2028'):
            # Unprintable characters make a record invalid even with a valid digest.
            self.parity(self.record(body=body))

    def test_invalid_schema_fields_dates_names_and_integrity_are_rejected(self):
        variants=[{"schema_version":v} for v in (None,False,0,2,"1",[],{})]
        variants += [{key:value} for key,values in {
            "id":["A"*16,"a"*15,None],"status":["unknown",None,[]],"scope":["a","UPPER",None],
            "body":[None,"","x"*501,"line\nbreak"],"source":["","x"*201,None],
            "review_on":["1999-12-31","2000-02-30","2026-13-01"],
            "replaces":["bad",True,1,["x"]],"source_files":[[],None,[{"path":"a.py","blob":"A"*40}]],
            "applies_when":["",None,"x"*161],"not_when":["bad\nline"]}.items() for value in values]
        for fields in variants:
            with self.subTest(fields=fields): self.assertIsNone(self.parity(self.record(**fields)))
        for key in ("id","status","scope","body","source","review_on","digest"):
            value=self.record(); del value[key]
            self.assertIsNone(self.parity(value))
        value=self.record(); value["body"]="tampered"
        self.assertIsNone(self.parity(value))
        self.write(self.record(),self.directory/"wrong.json")
        self.assertEqual({"record":None},self.native("record",self.directory/"wrong.json"))

    def test_source_paths_analysis_and_duplicate_sources_preserve_validation(self):
        for path in ("../a.py",".git/config","a//b.py","./a.py","a/./b.py","a\\b.py","/a.py","a.py/","."):
            self.assertIsNone(self.parity(self.record(source_files=[{"path":path,"blob":"a"*40}])))
        files=[{"path":"src/a.py","blob":"a"*40}]
        self.assertIsNone(self.parity(self.record(source_files=files*2)))
        self.assertIsNone(self.parity(self.record(source_files=files*5)))
        for analysis in (None,{}, {"question":" q","context":"c","inputs":"a"*64},
            {"question":"q","context":"c ","inputs":"a"*64},
            {"question":"q","context":"c","inputs":"bad"},
            {"question":"q","context":"c","inputs":"a"*64,"extra":1}):
            self.assertIsNone(self.parity(self.record(source_files=files,analysis=analysis)))
        self.assertIsNone(self.parity(self.record(analysis={"question":"q","context":"c","inputs":"a"*64})))

    def test_byte_decoder_invalid_rows_bom_newlines_duplicates_and_unknown_types(self):
        for raw in (b"",b"\xff",b"\xef\xbb\xbf{}",b"[]",b"null",b"{bad}",b'{"x":1,}'):
            self.path.write_bytes(raw)
            self.assertEqual({"record":self.original()},self.native("record"))
        text=json.dumps(self.record(),ensure_ascii=False)
        self.path.write_bytes((text.replace(', ',',\r\n')+'\r\n').encode())
        self.assertEqual({"record":self.original()},self.native("record"))
        self.path.write_text(text[:-1]+',"status":"retired","schema_version":true}',encoding="utf-8")
        expected=self.original(); actual=self.native("record")["record"]
        self.assertEqual(expected,actual); self.assertEqual(list(expected),list(actual))
        self.assertIs(type(actual["schema_version"]),bool)

    def test_sorted_directory_scan_counts_bad_hidden_directory_and_symlink_entries(self):
        a=self.record(id="a"*16); b=self.record(id="b"*16)
        self.write(b,self.directory/("b"*16+".json")); self.write(a,self.directory/("a"*16+".json"))
        for name in ("broken.json",".hidden.json"): (self.directory/name).write_text("bad")
        self.write(a,self.directory/"mismatch.json")
        (self.directory/"directory.json").mkdir()
        (self.directory/"linked.json").symlink_to(self.directory/("a"*16+".json"))
        (self.directory/"ignored.JSON").write_text("bad")
        before={p.name:p.lstat().st_ino for p in self.directory.iterdir()}
        with patch.object(source,"store_dir",return_value=self.directory), \
             patch.dict(os.environ,{**self.env,"MORU_LAUNCHER_BACKEND":"python"},clear=True):
            expected=source.scan_records(self.project)
        self.assertEqual(([a,b],5),expected)
        self.assertEqual({"records":expected[0],"unreadable":expected[1]},self.native("scan",self.directory))
        self.assertEqual(before,{p.name:p.lstat().st_ino for p in self.directory.iterdir()})

    def test_actual_helpers_do_not_replay_python_file_read_digest_or_scan(self):
        value=self.record(); self.write(value)
        with patch.dict(os.environ,self.env,clear=True), \
             patch.object(Path,"read_text",side_effect=AssertionError("Python file read")), \
             patch.object(source,"_digest",side_effect=AssertionError("Python digest replay")):
            self.assertEqual(value,source.read_record(self.path))
            with patch.object(source,"store_dir",return_value=self.directory), \
                 patch.object(source,"read_record",side_effect=AssertionError("Python record loop")):
                self.assertEqual(([value],0),source.scan_records(self.project))

    def test_missing_directory_and_final_symlinks_preserve_empty_results(self):
        self.assertEqual({"record":None},self.native("record"))
        self.assertEqual({"records":[],"unreadable":0},self.native("scan",self.directory/"missing"))
        self.assertEqual({"records":[],"unreadable":0},self.native("scan",self.path))
        self.write(self.record()); link=self.base/"alias.json"; link.symlink_to(self.path)
        self.assertEqual({"record":None},self.native("record",link))
        directory_link=self.base/"directory-link"; directory_link.symlink_to(self.directory)
        self.assertEqual({"records":[],"unreadable":0},self.native("scan",directory_link))

    def test_ancestor_symlink_search_only_directory_and_large_record_defer(self):
        value=self.record(); self.write(value)
        alias=self.base/"ancestor"; alias.symlink_to(self.directory)
        self.assertIsNone(self.native("record",alias/self.path.name))
        with patch.dict(os.environ,self.env,clear=True): self.assertEqual(value,source.read_record(alias/self.path.name))
        try:
            self.directory.chmod(0o111)
            expected=self.original()
            with patch.dict(os.environ,self.env,clear=True): self.assertEqual(expected,source.read_record(self.path))
        finally: self.directory.chmod(0o700)
        value=self.record(unused="x"*(1024*1024)); self.write(value)
        self.assertIsNone(self.native("record"))
        with patch.dict(os.environ,self.env,clear=True): self.assertEqual(value,source.read_record(self.path))

    def test_fifo_and_inherited_descriptor_queries_decline_without_consumption(self):
        fifo=self.directory/"fifo.json"; os.mkfifo(fifo)
        self.assertEqual((125,b"",b""),result(self.raw("record",fifo)))
        self.assertEqual((125,b"",b""),result(self.raw("scan",self.directory)))
        self.write(self.record())
        with self.path.open("rb",buffering=0) as handle:
            handle.read(3)
            for prefix in ("/dev/fd","/proc/self/fd"):
                if not Path(prefix).exists(): continue
                done=self.raw("record",Path(prefix)/str(handle.fileno()),pass_fds=(handle.fileno(),))
                self.assertIn(result(done),((125,b"",b""),(0,b'{"schema_version":1,"result":{"record":null}}\n',b"")))
                self.assertEqual(3,os.lseek(handle.fileno(),0,os.SEEK_CUR))

    def test_unsupported_values_and_profile_preserve_original_fallback(self):
        for extra in (float("nan"),float("inf"),2**100,"\ud800"):
            value=self.record(unused=extra)
            self.path.write_text(json.dumps(value),encoding="utf-8")
            self.assertIsNone(self.native("record"))
            with patch.dict(os.environ,self.env,clear=True):
                actual=source.read_record(self.path)
            self.assertEqual(list(value),list(actual)); self.assertEqual(value["digest"],actual["digest"])
        value=self.record(review_on="20990101"); self.write(value)
        self.assertIsNone(self.native("record"))
        expected=self.original()
        with patch.dict(os.environ,self.env,clear=True): self.assertEqual(expected,source.read_record(self.path))

    def test_bridge_malformed_packets_and_optional_availability_failures(self):
        for response in (None,{}, {"record":[]},{"record":None,"extra":0}):
            with patch("support.native_memory.NativeProbe.request",return_value=response):
                self.assertIsNone(NativeMemory.files("record",self.path))
        for response in ({"records":[],"unreadable":True},{"records":[None],"unreadable":0},
                         {"records":[],"unreadable":-1},{"records":[],"unreadable":0,"extra":0}):
            with patch("support.native_memory.NativeProbe.request",return_value=response):
                self.assertIsNone(NativeMemory.files("scan",self.directory))
        value=self.record(); self.write(value)
        for error in (PermissionError("home"),RuntimeError("home"),ValueError("home")):
            with patch("support.native_memory.NativeProbe.available",side_effect=error):
                self.assertEqual(value,source.read_record(self.path))


if __name__=="__main__": unittest.main()
