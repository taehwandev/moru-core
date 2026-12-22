"""Exercise ordered source probes through the project-memory recall CLI."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import agent_project_memory as memory
from support.native_memory import NativeMemory
from support.native_probe_transport import NativeProbe


class AnalysisSourceBatchTests(unittest.TestCase):
    def projected_recall(self, groups, reply, *, slots=3, limit=1200):
        self.reads = []
        rows = [{"id":str(i), "body":"결과😀", "analysis":{"inputs":"current"},
                 "source_files":[{"path":p, "blob":expected*40} for p, expected in group]}
                for i, group in enumerate(groups)]
        projected = [dict(zip(("item","size"), memory._analysis_output_reference(row))) for row in rows]

        def read(project, path):
            self.reads.append(path)
            return path * 40

        with patch.object(memory, "_analysis_lookup", return_value=(rows, projected)), \
             patch.object(memory.EvidenceInputs, "capture", return_value="current"), \
             patch.object(memory, "MAX_RECALL_ITEMS", slots), \
             patch.object(memory, "MAX_RECALL_CHARS", limit), \
             patch.object(NativeMemory, "_source_profile", return_value=True), \
             patch.object(NativeProbe, "request", side_effect=reply) as request, \
             patch.object(memory, "_source_blob", side_effect=read):
            result = memory._analysis_recall(Path.cwd(), "analysis", "Q", "C")
        request.assert_called_once()
        return [r["id"] for r in result]

    def test_single_and_shared_source_apply_native_costs_and_stop_at_last_slot(self):
        def respond(protocol, operation, packet):
            self.assertEqual("source-status", operation)
            self.assertIs(True, packet["unchanged_only"])
            self.assertNotIn("current", str(packet))
            self.assertNotIn("결과", str(packet))
            plan = packet["budget"]
            costs = plan["lengths"]
            if len(costs) == 1:
                self.assertNotIn("sizes", packet)
                charges = [costs[0] if costs[0]+2 <= plan["limit"] else 0]
            else:
                self.assertEqual([1,1,1,1], packet["sizes"])
                charges = [costs[0],0,costs[2]+2]
            return {"result":charges, "blobs":{"a":"a"*40}}

        with patch.object(memory, "_source_status", wraps=memory._source_status) as custom:
            # Use the existing custom callback path as an independent oracle.
            self.assertEqual(["0"], self.projected_recall([["aa"]], lambda *args: None))
            custom.assert_called_once()
        self.assertEqual(["0"], self.projected_recall([["aa"]], respond))
        self.assertEqual([], self.reads)
        self.assertEqual([], self.projected_recall([["aa"]], respond, limit=2))
        self.assertEqual([], self.reads)
        self.assertEqual(["0","2"], self.projected_recall([["aa"],["ab"],["aa"],["aa"]], respond, slots=2))
        self.assertEqual([], self.reads)

    def test_cached_tail_needs_no_new_request_and_changed_single_stays_hidden(self):
        def cached_tail(protocol, operation, packet):
            sizes = packet["budget"]["lengths"]
            self.assertEqual(4, len(sizes))
            return {"result":[sizes[0], *(n+2 for n in sizes[1:])], "blobs":{"a":"a"*40}}

        self.assertEqual(list("01234"), self.projected_recall([["aa"]]*5, cached_tail, slots=5))
        self.assertEqual([], self.reads)
        for blob in ("", "a"*40):
            self.assertEqual([], self.projected_recall(
                [["ab"]], lambda *args: {"result":[0],"blobs":{"a":blob}}))
            self.assertEqual([], self.reads)

    def test_single_status_rejects_bad_charges_and_reuses_only_a_verified_prefix(self):
        for answer in (None, {"result":[True],"blobs":{"a":"a"*40,"b":"b"*40}},
                       {"result":[0],"blobs":{"a":"a"*40,"b":"b"*40}},
                       {"result":[1],"blobs":{"b":"b"*40,"a":"a"*40}},
                       {"result":[1],"blobs":{"a":"a"*40}}):
            self.assertEqual(["0"], self.projected_recall([["aa","bb"]], lambda *args: answer))
            self.assertEqual(["a","b"], self.reads)
        prefix = {"blobs":{"a":"a"*40},"result":None}
        self.assertEqual(["0"], self.projected_recall([["aa","bb"]], lambda *args: prefix))
        self.assertEqual(["b"], self.reads)
        with self.assertRaises(UnicodeDecodeError):
            self.projected_recall([["aa","bb"]], lambda *args: {"blobs":{"a":"a"*40},"decode_error":[255]})
        self.assertFalse(self.reads)

    def recall(self, reply, *, limit=3, admitted=True, oversized=False):
        self.calls, self.reads = [], []
        hashes = {key: key * 40 for key in "abcdef"}
        rows = [{"id": key, "body": "한" * (1200 if oversized and key == "a" else 1),
                 "analysis": {"inputs": "old" if key == "b" else "current"},
                 "source_files": [{"path": key, "blob": hashes[key]}]}
                for key in hashes]
        rows[2]["source_files"].append({"path": "a", "blob": "0" * 40})
        projected = [dict(zip(("item", "size"), memory._analysis_output_reference(row))) for row in rows]

        def request(protocol, operation, payload):
            self.assertEqual("source-status", operation)
            self.calls.append(payload)
            return (reply(payload) if callable(reply) else reply) if "sizes" in payload else None

        def read(project, path):
            self.reads.append(path)
            return hashes[path]

        with patch.object(memory, "_analysis_lookup", return_value=(rows, projected)), \
             patch.object(memory.EvidenceInputs, "capture", return_value="current"), \
             patch.object(memory, "MAX_RECALL_ITEMS", limit), \
             patch.object(NativeMemory, "_source_profile", return_value=admitted), \
             patch.object(NativeProbe, "request", side_effect=request), \
             patch.object(memory, "_source_blob", side_effect=read):
            return memory._analysis_recall(Path.cwd(), "analysis", "Q", "C")

    def charges(self, payload):
        plan = payload["budget"]
        self.assertEqual([1, 2, 1, 1], payload["sizes"])
        self.assertEqual(2, plan["used"])
        a, _, d, e = plan["lengths"]
        costs = [a, 0, d + 2, e + 2] if a <= plan["limit"] - 2 else [0, 0, d, e + 2]
        count = {1: 1, 2: 3, 3: 4}[plan["slots"]]
        return {"blobs": {key: key * 40 for key in "acde"[:count]}, "result": costs[:count]}

    def test_freshness_respects_input_identity_shared_hashes_and_remaining_slots(self):
        expected = self.recall(None, admitted=False)
        self.assertEqual(["a", "d", "e"], [row["id"] for row in expected])
        self.assertEqual(list("acde"), self.reads)
        reply = self.charges
        self.assertEqual(expected, self.recall(reply))
        self.assertEqual([], self.reads)
        self.assertEqual(1, len(self.calls))
        self.assertIs(self.calls[0]["unchanged_only"], True)
        self.assertNotIn("current", str(self.calls))
        self.assertEqual(["a"], [row["id"] for row in self.recall(reply, limit=1)])
        self.assertEqual([], self.reads)
        self.assertEqual(1, len(self.calls))
        self.assertEqual(["a", "d"], [row["id"] for row in self.recall(reply, limit=2)])
        self.assertEqual([], self.reads)
        self.assertEqual(1, len(self.calls))

    def test_wrong_cost_early_stop_overread_and_stale_admission_decline_without_caching(self):
        expected = self.recall(None, admitted=False, limit=2)
        for kind in ("missing", "extra", "early", "stale", "separator", "boolean"):
            def bad(payload):
                response = self.charges(payload)
                charges = response["result"]
                if kind == "missing":
                    del response["blobs"]["d"]
                elif kind == "extra":
                    response["blobs"]["e"] = "e" * 40
                elif kind == "early":
                    charges.pop()
                    del response["blobs"]["d"]
                elif kind == "stale":
                    charges[1] = charges[2]
                elif kind == "separator":
                    charges[2] -= 2
                else:
                    charges[1] = False
                return response

            with self.subTest(kind=kind):
                self.assertEqual(expected, self.recall(bad, limit=2))
                self.assertEqual(list("acd"), self.reads)

    def test_partial_batch_and_untrusted_flags_cannot_admit_changed_evidence(self):
        expected = self.recall(None, admitted=False)
        for result in (None, [True, True, True], [1, False, True], [True], []):
            with self.subTest(result=result):
                reply = {"blobs": {key: key * 40 for key in "acde"}, "result": result}
                self.assertEqual(expected, self.recall(reply))
                self.assertEqual(list("acde"), self.reads)
                self.assertEqual(1, sum("sizes" in call for call in self.calls))
        self.assertEqual(expected, self.recall({"blobs": {"a": "a" * 40}, "result": None}))
        self.assertEqual(list("cde"), self.reads)
        for suffix in ({"decode_error": [255]}, {"result": None}):
            self.recall({"blobs": {"a": "a" * 40}, **suffix}, limit=1)
            self.assertEqual(["a"], self.reads)
        with self.assertRaises(UnicodeDecodeError):
            self.recall({"blobs": {"a": "a" * 40}, "decode_error": [255]})
        self.assertEqual([], self.reads)

    def test_oversized_items_still_check_sources_and_custom_status_is_lazy(self):
        expected = self.recall(None, admitted=False, oversized=True)
        reply = self.charges
        self.assertEqual(expected, self.recall(reply, oversized=True))
        self.assertEqual(["d", "e", "f"], [row["id"] for row in expected])
        self.assertEqual(["f"], self.reads)
        with patch.object(memory, "_source_status", return_value={"source_status": "unchanged"}) as custom:
            self.assertEqual(["a", "c"], [row["id"] for row in self.recall(reply, limit=2)])
            self.assertEqual(2, custom.call_count)
            self.assertFalse(self.calls)


class RecallSourceBatchTests(unittest.TestCase):
    def test_cli_shares_oversized_file_lists_across_rendered_states(self):
        from types import SimpleNamespace

        def wire(reply):
            data = json.dumps({"schema_version":1,"result":reply}, ensure_ascii=False, separators=(",",":"))
            return NativeProbe._result(data.encode())

        def render(row):
            return json.dumps(row, sort_keys=True, ensure_ascii=False)

        args = SimpleNamespace(scope="task",request="",target_summary="",target_path=[])
        first = dict(self.a, path="/".join(["문"*58]*4))
        hashes = {first["path"]:first["blob"], "b":""}
        groups = [[first,self.b], [dict(first,blob="c"*40),self.b]]
        statuses = [memory._source_checks(Path("synthetic"),g,hashes.copy()) for g in groups]
        slots = [0,1,None,1,0]*400
        rows, verbose, expected = [], [], []
        for i,slot in enumerate(slots):
            state = "pending" if i%2 else "active"
            item = dict(id=f"{i:016x}", body=f"한글 {i}", previously="prior")
            if slot is None:
                item["status"] = state
                rows.append([render(item),None])
                verbose.append(rows[-1])
                expected.append(item)
            else:
                rows.append([render(item),state])
                item["source_files"] = groups[slot]
                verbose.append([render(item),state])
                expected.append(dict(item,status=state,**statuses[slot]))
        self.assertIsNone(wire(dict(source_rows=verbose)))
        packet = wire(dict(source_rows=rows,source_slots=slots,source_groups=groups))
        self.assertIsNotNone(packet)
        with patch.object(memory,"store_dir",return_value=Path("synthetic")), \
             patch.object(NativeMemory,"_source_profile",return_value=True), \
             patch.object(NativeProbe,"request",side_effect=[packet,dict(blobs=hashes,result=statuses)]) as probe, \
             patch.object(memory,"scan_records",side_effect=AssertionError("rescan")), \
             patch.object(memory,"_source_checks",side_effect=AssertionError("status replay")):
            self.assertEqual(render(expected), memory._cli_recall(Path.cwd(),args))
        self.assertEqual(["store-recall","source-status"], [call.args[1] for call in probe.call_args_list])
        self.assertEqual(groups[0]+groups[1], probe.call_args.args[2]["files"])

    def test_bad_shared_groups_reject_before_reading_any_file(self):
        rows = [['{"id": "first"}',"active"], ['{"id": "second"}',"pending"]]
        packet = dict(source_rows=rows, source_slots=[0,0], source_groups=[[self.a]])
        with patch.object(memory,"_source_blob",side_effect=AssertionError("unexpected read")), \
             patch.object(NativeProbe,"request",side_effect=AssertionError("unexpected request")):
            for groups in (None, [], [[self.a],[self.b]], [[self.a,self.a]], [[dict(self.a,path="../a")]],
                           [[dict(self.a,blob="wrong")]]):
                self.assertIsNone(memory._cli_source_text(Path.cwd(),dict(packet,source_groups=groups)))
            for groups in ([[self.a]], [[self.a],[self.a]]):
                bad = dict(packet,source_slots=[0,1],source_groups=groups)
                self.assertIsNone(memory._cli_source_text(Path.cwd(),bad))
            for name in ("source_files","source_label","source_status","warning"):
                text = json.dumps({"id":"second",name:[self.a]},sort_keys=True)
                broken = dict(packet,source_rows=[rows[0],[text,"active"]])
                self.assertIsNone(memory._cli_source_text(Path.cwd(),broken))

    def test_cli_reuses_rendered_evidence_once_per_ordered_expectation(self):
        from types import SimpleNamespace

        old = dict(self.a,blob="c"*40)
        files = [[self.b,self.a],[self.a,self.b],[old]]
        statuses = [memory._source_checks(Path("synthetic"),group,self.hashes.copy()) for group in files]
        args = SimpleNamespace(scope="task",request="",target_summary="",target_path=[])
        for slots in ([0,0,None,0]*500,[0,1,None,2,0,1,2]*300):
            rows, expected = [], []
            for i,slot in enumerate(slots):
                state = "active" if i%3 else "pending"
                row = {"id":str(i),"body":"한글"}
                if slot is not None:
                    row["source_files"] = files[slot]
                    expected.append(dict(row,status=state,**statuses[slot]))
                else:
                    row["status"] = state
                    expected.append(row)
                rows.append([json.dumps(row,sort_keys=True,ensure_ascii=False),state if slot is not None else None])
            count = max(slot for slot in slots if slot is not None)+1
            result = statuses[0] if count == 1 else statuses
            reply = {"source_rows":rows,"source_slots":slots}
            with patch.object(memory,"store_dir",return_value=Path("synthetic")), \
                 patch.object(NativeMemory,"_source_profile",return_value=True), \
                 patch.object(NativeProbe,"request",side_effect=[reply,{"blobs":{"b":"","a":self.hashes["a"]},
                                                                        "result":result}]) as probe, \
                 patch.object(memory,"_source_checks",side_effect=AssertionError("status replay")), \
                 patch.object(memory,"ordered_paths",side_effect=AssertionError("rescan")):
                text = memory._cli_recall(Path.cwd(),args)
            self.assertEqual(json.dumps(expected,ensure_ascii=False,sort_keys=True),text)
            self.assertEqual(["store-recall","source-status"],[call.args[1] for call in probe.call_args_list])
            packet = probe.call_args.args[2]
            self.assertEqual([f for group in files[:count] for f in group],packet["files"])
            self.assertEqual(None if count == 1 else [2,2,1],packet.get("sizes"))
        with patch.object(memory,"store_dir",return_value=Path("synthetic")), \
             patch.object(NativeMemory,"_source_profile",return_value=True), \
             patch.object(NativeProbe,"request",side_effect=[reply,{"blobs":{"b":""},"result":None},None]), \
             patch.object(memory,"_source_blob",return_value=self.hashes["a"]) as read:
            self.assertEqual(text,memory._cli_recall(Path.cwd(),args))
            read.assert_called_once_with(Path.cwd(),"a")

    def test_bad_source_slots_cannot_reuse_an_unrelated_hash_before_rescan(self):
        from types import SimpleNamespace

        args = SimpleNamespace(scope="task",request="",target_summary="",target_path=[])
        groups = [[self.a,self.b],[self.b,self.a],[dict(self.a,blob="c"*40),self.b]]
        rows = [[json.dumps({"id":str(i),"source_files":g},sort_keys=True),"active"] for i,g in enumerate(groups)]
        rows.append(['{"id":"empty"}',None])
        for slots in (None,[],[0,1,2],[1,0,2,None],[0,0,1,None],[0,1,0,None],[0,1,True,None],
                      [0,1,-1,None],[0,1,2,0],[0,None,1,None]):
            with patch.object(memory,"store_dir",return_value=Path("synthetic")), \
                 patch("support.native_memory.store_profile",return_value={"source_rows":rows,"source_slots":slots}), \
                 patch.object(memory,"scan_records",return_value=([],0)) as scan, \
                 patch.object(memory,"_recall",return_value=[]), \
                 patch.object(memory,"_source_blob",side_effect=AssertionError("untrusted read")), \
                 patch.object(NativeProbe,"request",side_effect=AssertionError("untrusted probe")):
                self.assertEqual([],memory._cli_recall(Path.cwd(),args))
                scan.assert_called_once()

    def setUp(self):
        self.a = {"path": "a", "blob": "a" * 40}
        self.b = {"path": "b", "blob": "b" * 64}
        self.groups = [[self.a], [self.b, self.a]]
        self.hashes = {"a": self.a["blob"], "b": ""}
        self.unchanged = {"source_status": "unchanged"}
        self.warning = {"source_status": "unavailable", "unverified_sources": ["b"],
                        "warning": "Source evidence unavailable — verify before use"}

    def run_cli(self, reply, *, admitted=True):
        rows = [[{"id": str(i), "source_files": files}, {"previously": "prior"}]
                for i, files in enumerate(self.groups)]
        self.calls = []
        self.reads = []

        def request(protocol, operation, payload):
            self.assertEqual("--memory-probe", protocol)
            if operation == "store-recall":
                return {"items": rows}
            self.assertEqual("source-status", operation)
            self.calls.append(payload)
            if "sizes" in payload:
                return reply(payload) if callable(reply) else reply
            return None

        def read(project, path):
            self.reads.append(path)
            return self.hashes[path]

        with patch.object(memory, "store_dir", return_value=Path("/unused")), \
             patch.object(NativeMemory, "_source_profile", return_value=admitted), \
             patch.object(NativeProbe, "request", side_effect=request), \
             patch.object(memory, "_source_blob", side_effect=read), redirect_stdout(StringIO()) as output:
            self.assertEqual(0, memory._main(["--project", ".", "recall"]))
            return json.loads(output.getvalue())

    def test_invalid_history_cannot_override_recalled_record_or_evidence(self):
        from types import SimpleNamespace
        args = SimpleNamespace(scope="task", request="", target_summary="", target_path=[])
        original = {"id": "original", "body": "current"}
        for extra in ({"id": "other"}, {"body": "old"}, {"source_files": []},
                      {"previously": "prior", "source_status": "unchanged"},
                      {"previously": None}, {"previously": "한" * 161}):
            with self.subTest(extra=extra), patch.object(memory, "scan_records", return_value=([original],)), \
                 patch.object(memory, "_recall", return_value=[original]) as fallback, \
                 patch("support.native_memory.store_profile", return_value={"items": [[original, extra]]}):
                self.assertEqual([original], memory._cli_recall(Path("."), args))
                fallback.assert_called_once()

    def test_one_transport_for_overlapping_records_and_shared_hash(self):
        expected = self.run_cli(None, admitted=False)
        self.assertEqual(["a", "b"], self.reads)
        self.assertEqual([], self.calls)
        self.assertEqual(expected, self.run_cli({"blobs": self.hashes, "result": [self.unchanged, self.warning]}))
        self.assertEqual([], self.reads)
        packet, = self.calls
        self.assertEqual([1, 2], packet["sizes"])
        self.assertEqual([self.a, self.b, self.a], packet["files"])
        self.assertEqual({}, packet["blobs"])
        self.assertNotIn("prior", str(packet))

    def test_plain_rows_keep_their_position_without_entering_source_packets(self):
        self.groups = [[], [self.a], [], [self.b, self.a]]
        expected = self.run_cli(None, admitted=False)
        result = self.run_cli({"blobs":self.hashes, "result":[self.unchanged, self.warning]})
        self.assertEqual(result, expected)
        self.assertEqual([None,"unchanged",None,"unavailable"], [row.get("source_status") for row in result])
        self.assertEqual([[1,2]], [packet["sizes"] for packet in self.calls])
        self.assertEqual([], self.reads)
        self.assertEqual(expected, self.run_cli({"blobs":self.hashes, "result":[self.warning]}))
        self.assertEqual(["a","b"], self.reads)
        self.groups = [[], [self.a], [], [self.a]]
        self.run_cli(None)
        self.assertFalse(any("sizes" in packet for packet in self.calls))

    def test_sparse_cli_compares_shared_evidence_once_across_long_plain_gaps(self):
        gap = [[] for _ in range(1000)]
        self.groups = gap + [[self.a]] + gap + [[dict(self.a, blob="c"*40)]] + gap + [[self.b]] + gap
        expected = self.run_cli(None, admitted=False)
        changed = {"source_status":"changed", "unverified_sources":["a"],
                   "warning":"Source evidence changed — verify before use"}
        reply = {"blobs":self.hashes, "result":[self.unchanged, changed, self.warning]}
        with patch.object(memory, "_source_checks", side_effect=AssertionError("Python comparison")):
            self.assertEqual(expected, self.run_cli(reply))
        packet, = self.calls
        self.assertEqual([1,1,1], packet["sizes"])
        self.assertEqual(["a","a","b"], [f["path"] for f in packet["files"]])
        self.assertNotIn("prior", str(packet))
        self.assertEqual([], self.reads)
        self.assertEqual(expected, self.run_cli({"blobs":{"a":self.a["blob"]}, "result":None}))
        self.assertEqual(["b"], self.reads)
        self.assertEqual(expected, self.run_cli(dict(reply, result=reply["result"][::-1])))
        self.assertEqual(["a","b"], self.reads)
        with patch.object(memory, "_source_status", return_value={"custom":True}) as custom:
            result = self.run_cli(reply)
            self.assertEqual(len(result), custom.call_count)
            self.assertTrue(all(r["custom"] for r in result))
            self.assertFalse(self.calls)

    def test_sparse_cli_stops_before_crossing_the_four_path_limit(self):
        self.hashes = {key:key*40 for key in "abcdef"}
        self.groups = []
        for paths in ("ab","cd","ae","f"):
            self.groups.extend([[]]*7)
            self.groups.append([dict(path=p,blob=self.hashes[p]) for p in paths])
        expected = self.run_cli(None, admitted=False)

        def reply(packet):
            return {"blobs":{f["path"]:f["blob"] for f in packet["files"] if f["path"] not in packet["blobs"]},
                    "result":[self.unchanged]*len(packet["sizes"])}

        self.assertEqual(expected, self.run_cli(reply))
        self.assertEqual([], self.reads)
        self.assertEqual([[2,2],[2,1]], [p["sizes"] for p in self.calls])
        self.assertEqual({"a":self.hashes["a"]}, self.calls[1]["blobs"])

    def test_decline_and_malformed_replies_retain_reference_path(self):
        expected = self.run_cli(None, admitted=False)
        for bad in (None, {}, {"blobs": self.hashes, "result": [self.unchanged]},
                    {"blobs": {"b": "", "a": self.a["blob"]}, "result": None},
                    {"blobs": self.hashes, "result": [self.warning, self.unchanged]},
                    {"blobs": self.hashes, "result": None},
                    {"blobs": self.hashes, "result": self.unchanged},
                    {"blobs": {"a": "incorrect"}, "result": None}):
            with self.subTest(reply=bad):
                self.assertEqual(expected, self.run_cli(bad))
                self.assertEqual(["a", "b"], self.reads)
                self.assertEqual([1, 2], self.calls[0]["sizes"])

    def test_inconsistent_evidence_does_not_enter_cache(self):
        expected = self.run_cli(None, admitted=False)
        for status in (self.unchanged, dict(self.warning, unverified_sources=["a"]),
                       {"source_status": "changed", "unverified_sources": ["b"],
                        "warning": "Source evidence changed — verify before use"}):
            reply = {"blobs": self.hashes, "result": [self.unchanged, status]}
            self.assertEqual(expected, self.run_cli(reply))
            self.assertEqual(["a", "b"], self.reads)

    def test_partial_decline_reuses_prefix_and_decode_error_is_not_replayed(self):
        expected = self.run_cli(None, admitted=False)
        self.assertEqual(expected, self.run_cli({"blobs": {"a": self.a["blob"]}, "result": None}))
        self.assertEqual(["b"], self.reads)
        with self.assertRaisesRegex(SystemExit, "2"), patch("sys.stderr", new_callable=StringIO) as error:
            self.run_cli({"blobs": {"a": self.a["blob"]}, "decode_error": [255]})
        self.assertIn("utf-8", error.getvalue())
        self.assertEqual([], self.reads)
        self.assertEqual(1, len(self.calls))

    def test_cache_only_and_unsourced_rows_do_not_trigger_batch(self):
        self.groups = [[], [self.a], [self.a], []]
        output = self.run_cli(None)
        self.assertEqual(["a"], self.reads)
        self.assertEqual(1, len(self.calls))
        self.assertNotIn("sizes", self.calls[0])
        self.assertNotIn("source_status", output[0])
        self.assertEqual("unchanged", output[2]["source_status"])

    def test_repeated_source_between_fresh_rows_keeps_its_own_warning(self):
        self.groups = [[self.a], [dict(self.a, blob="c" * 40)], [self.b]]
        expected = self.run_cli(None, admitted=False)
        packet = {"blobs": self.hashes, "result": [
            self.unchanged, {"source_status": "changed", "unverified_sources": ["a"],
                             "warning": "Source evidence changed — verify before use"}, self.warning]}
        self.assertEqual(expected, self.run_cli(packet))
        self.assertEqual([[1, 1, 1]], [p["sizes"] for p in self.calls])
        self.assertEqual([], self.reads)
        self.assertEqual(expected, self.run_cli({"blobs": {"a": self.a["blob"]}, "result": None}))
        self.assertEqual(["b"], self.reads)

    def test_distinct_expectations_on_one_path_share_verified_native_statuses(self):
        changed = {"source_status":"changed","unverified_sources":["a"],
                   "warning":"Source evidence changed — verify before use"}
        old = dict(self.a,blob="c"*40)
        self.groups = [[self.a], [old], [], [self.a], [old]]*800
        expected = self.run_cli(None,admitted=False)
        reply = {"blobs":{"a":self.hashes["a"]}, "result":[self.unchanged,changed]*2}
        with patch.object(memory,"_source_checks",side_effect=AssertionError("Python replay")):
            self.assertEqual(expected,self.run_cli(reply))
        packet, = self.calls
        self.assertEqual([1]*4,packet["sizes"])
        self.assertEqual([self.a,old]*2,packet["files"])
        self.assertEqual([],self.reads)
        self.assertEqual(expected,self.run_cli(dict(reply,result=[self.unchanged]*4)))
        self.assertEqual(["a"],self.reads)
        with patch.object(memory,"_source_status",return_value={"custom":True}) as status:
            result = self.run_cli(reply)
        self.assertEqual(len(result), status.call_count)
        self.assertEqual([],self.calls)

    def test_cli_compares_seven_shared_groups_and_rejects_bad_tail_evidence(self):
        old = dict(self.a, blob="c"*40)
        other = dict(self.a, blob="d"*40)
        groups = [[self.a], [self.b], [old], [other], [old,self.b], [self.b,old], [self.a,self.b]]
        self.groups = [row for group in groups for row in (group, [])] + groups
        self.groups.insert(9, [old])
        expected = self.run_cli(None, admitted=False)
        statuses = [memory._source_checks(Path("synthetic"), g, self.hashes.copy()) for g in groups]
        reply = {"blobs":self.hashes, "result":statuses}
        with patch.object(memory, "_source_checks", side_effect=AssertionError("Python replay")):
            self.assertEqual(expected, self.run_cli(reply))
        packet, = self.calls
        self.assertEqual([1,1,1,1,2,2,2], packet["sizes"])
        self.assertEqual([], self.reads)
        for bad in (statuses[:-1], statuses[:4]+[None]+statuses[5:],
                    statuses[:4]+[statuses[5],statuses[4],statuses[6]],
                    statuses[:-1]+[self.unchanged]):
            self.assertEqual(expected, self.run_cli(dict(reply, result=bad)))
            self.assertEqual(["a","b"], self.reads)
        self.assertEqual(expected, self.run_cli({"blobs":{"a":self.hashes["a"]}, "result":None}))
        self.assertEqual(["b"], self.reads)

    def test_cli_shared_paths_stop_at_sixteen_entries_without_splitting_a_row(self):
        self.groups = [[dict(self.a, blob=c*40), self.b] for c in "abcdef012"]
        expected = self.run_cli(None, admitted=False)
        statuses = [memory._source_checks(Path("synthetic"), g, self.hashes.copy()) for g in self.groups]
        self.assertEqual(expected, self.run_cli({"blobs":self.hashes, "result":statuses[:8]}))
        packet, = self.calls
        self.assertEqual([2]*8, packet["sizes"])
        self.assertEqual([], self.reads)

    def test_verified_expectations_keep_file_order_and_independent_warning_lists(self):
        from support.native_memory_status import NativeMemoryStatus

        old = dict(self.a,blob="d"*40)
        groups = [[old,self.b],[self.b,old],[self.a],[self.b]]*2
        pairs = [({"id":str(i),"source_files":g},{}) for i,g in enumerate(groups)]
        statuses = [memory._source_checks(Path("synthetic"),g,self.hashes.copy()) for g in groups]
        reply = {"blobs":self.hashes,"result":statuses[:4]}
        with patch.object(NativeMemory,"_source_profile",return_value=True), \
             patch.object(NativeProbe,"request",side_effect=[reply]) as probe, \
             patch.object(memory,"_source_checks",side_effect=AssertionError("Python replay")):
            result = NativeMemoryStatus.attach_sources(Path.cwd(),pairs,memory._source_status,True)
        probe.assert_called_once()
        self.assertEqual([{**row,**s} for (row,_),s in zip(pairs,statuses)],result)
        result[0]["unverified_sources"].clear()
        self.assertEqual(["a","b"],result[4]["unverified_sources"])
        self.assertEqual(["b","a"],result[5]["unverified_sources"])

    def test_large_selection_batches_at_most_four_fresh_paths(self):
        self.hashes = {c: c * 40 for c in "abcdef"}
        self.groups = [[{"path": c, "blob": c * 40} for c in row]
                       for row in ("a", "b", "c", "d", "ea", "f")]
        expected = self.run_cli(None, admitted=False)

        def respond(payload):
            added = {f["path"]: f["blob"] for f in payload["files"] if f["path"] not in payload["blobs"]}
            return {"blobs": added, "result": [self.unchanged] * len(payload["sizes"])}

        self.assertEqual(expected, self.run_cli(respond))
        self.assertEqual([[1] * 4, [2, 1]], [p["sizes"] for p in self.calls])
        self.assertEqual({"a": self.hashes["a"]}, self.calls[1]["blobs"])
        self.assertEqual([], self.reads)
        self.assertEqual(expected, self.run_cli(None))
        self.assertEqual(1, sum("sizes" in p for p in self.calls))
        self.assertEqual(list("abcdef"), self.reads)

    def test_rendered_sources_match_sorted_cli_bytes_with_legacy_states_and_warnings(self):
        from types import SimpleNamespace

        records = [
            {"id":"a","body":'한"\\\n😀',"status":"approved","extra":{"z":None,"a":[False,3]}},
            {"id":"b","body":"new","source_files":[self.a],"previously":"old…","status":"pending"},
            {"id":"c","body":"guide","source_files":[self.b,self.a],"status":"active"},
            {"id":"d","body":"other","source_files":[dict(self.a,blob="c"*40)],"status":"active"}]
        rows = []
        for record in records:
            fields = record.copy()
            state = fields.pop("status") if "source_files" in fields else None
            rows.append([json.dumps(fields,ensure_ascii=False,sort_keys=True),state])
        changed = {"source_status":"changed","unverified_sources":["a"],
                   "warning":"Source evidence changed — verify before use"}
        statuses = [self.unchanged,self.warning,changed]
        expected = json.dumps([dict(record,**s) for record,s in zip(records,[{},*statuses])],
                              ensure_ascii=False,sort_keys=True)
        args = SimpleNamespace(scope="task",request="",target_summary="",target_path=[])
        for response in ({"blobs":self.hashes,"result":statuses}, {"blobs":{"a":self.hashes["a"]},"result":None}):
            def request(_, operation, packet):
                if operation == "store-recall":
                    self.assertIs(packet["prepare_sources"],True)
                    return {"source_rows":rows}
                self.assertEqual("source-status",operation)
                self.assertNotIn("previously",str(packet))
                return response if "sizes" in packet else None
            with patch.object(memory,"store_dir",return_value=Path("synthetic")), \
                 patch.object(memory,"ordered_paths",side_effect=AssertionError("rescan")), \
                 patch.object(NativeMemory,"_source_profile",return_value=True), \
                 patch.object(NativeProbe,"request",side_effect=request), \
                 patch.object(memory,"_source_blob",side_effect=lambda _,p:self.hashes[p]) as read:
                self.assertEqual(expected,memory._cli_recall(Path.cwd(),args))
                self.assertEqual([] if response["result"] else ["b"],[c.args[1] for c in read.call_args_list])

    def test_rendered_sources_decline_malformed_rows_before_first_hash(self):
        base = {"id":"a","source_files":[self.a]}
        text = json.dumps(base,sort_keys=True)
        for bad in [[text,None], [text,"retired"], [text+"\n","active"], [text[:-1]+',"id":"b"}',"active"],
                    [json.dumps(dict(base,source_status="unchanged"),sort_keys=True),"active"],
                    [json.dumps(dict(base,source_files=[dict(self.a,path="../x")]),sort_keys=True),"active"],
                    ['{"id":"b"}',"active"], [None,"active"], None]:
            with patch.object(memory,"store_dir",return_value=Path("synthetic")), \
                 patch("support.native_memory.store_profile",return_value={"source_rows":[[text,"active"],bad]}), \
                 patch.object(memory,"scan_records",return_value=([],0)) as fallback, \
                 patch.object(memory,"_source_blob",side_effect=AssertionError("invalid record")), \
                 patch.object(NativeProbe,"request",return_value={"candidates":[]}) as probe, \
                 redirect_stdout(StringIO()) as output:
                self.assertEqual(0,memory._main(["--project",".","recall"]))
                self.assertEqual("[]\n",output.getvalue())
                fallback.assert_called_once()
                self.assertEqual(["recall-context"],[call.args[1] for call in probe.call_args_list])

    def test_custom_status_owner_retains_control(self):
        with patch.object(memory, "_source_status", return_value={"flag": "custom"}) as custom:
            rows = self.run_cli(None)
        self.assertEqual(["custom", "custom"], [row["flag"] for row in rows])
        self.assertEqual(2, custom.call_count)
        self.assertEqual([], self.calls)


class PreparedContextStatusTests(unittest.TestCase):
    def setUp(self):
        self.fresh = {"source_status": "unchanged"}
        self.rows = [{"id": key, "body": "한😄", "source": "checked", "review_on": "9999-12-31",
                      "source_files": [{"path": key, "blob": key * 40}]} for key in "abc"]
        self.bases = [json.dumps({k: v for k, v in row.items() if k != "source_files"},
                                 ensure_ascii=False) for row in self.rows]
        self.limit = len(self.bases[0]) + len(json.dumps(self.fresh))

    def render(self, reply, *, slots=3):
        self.calls, self.reads = [], []

        def request(protocol, operation, payload):
            self.assertEqual("source-status", operation)
            if "context" in payload:
                self.calls.append(payload)
                return next(reply) if hasattr(reply, "__next__") else reply

        def read(project, path):
            self.reads.append(path)
            return path * 40

        with patch.object(memory, "MAX_RECALL_CHARS", self.limit), \
             patch.object(memory, "MAX_RECALL_ITEMS", slots), \
             patch.object(NativeMemory, "_source_profile", return_value=True), \
             patch.object(NativeProbe, "request", side_effect=request), \
             patch.object(memory, "_source_blob", side_effect=read):
            return memory._recall_lines_reference(Path.cwd(), "task", records=[], _selected=self.rows,
                                                  _bases=self.bases)

    def test_exact_fit_skips_later_hashes_and_obeys_slot_bound(self):
        expected = self.render(None)
        self.assertEqual(["a"], self.reads)
        reply = {"blobs": {"a": "a"*40}, "result": [self.fresh, None, None]}
        self.assertEqual(expected, self.render(reply))
        self.assertFalse(self.reads)
        self.assertEqual(1, len(self.calls))
        self.assertNotIn("한", str(self.calls))
        self.assertEqual(expected, self.render(None, slots=1))
        self.assertFalse(self.calls)

    def test_single_source_uses_its_lookup_for_the_context_cutoff(self):
        self.rows, self.bases = self.rows[:1], self.bases[:1]
        exact = self.limit
        packet = {"blobs":{"a":"a"*40}, "result":[self.fresh]}
        for limit in (exact, exact-1):
            self.limit = limit
            expected = self.render(None)
            self.assertEqual(["a"], self.reads)
            self.assertEqual(limit == exact, bool(expected))
            self.assertEqual(expected, self.render(packet))
            self.assertFalse(self.reads)
            call, = self.calls
            self.assertNotIn("sizes", call)
            self.assertEqual({"remaining":limit, "lengths":[len(self.bases[0])]}, call["context"])
            for bad in (dict(packet,result=self.fresh), dict(packet,result=[None]),
                        dict(packet,result=[]), dict(packet,result=[self.fresh]*2)):
                self.assertEqual(expected, self.render(bad))
                self.assertEqual(["a"], self.reads)

    def test_one_lookup_compares_distinct_expectations_and_charges_plain_alternatives(self):
        changed, = self.displaced("abcd", "a")
        del self.rows[1]["source_files"]
        for row in self.rows[2:]:
            row["source_files"] = [{"path":"a","blob":"a"*40}]
        expected = self.render(None, slots=2)
        self.assertEqual(["a"], self.reads)
        self.assertEqual(["b","c"], [json.loads(line[2:])["id"] for line in expected[1:]])
        reply = {"blobs":{"a":"a"*40}, "result":[changed,{},self.fresh]}
        self.assertEqual(expected, self.render(reply, slots=2))
        self.assertFalse(self.reads)
        call, = self.calls
        self.assertEqual([1,0,1,1], call["sizes"])
        self.assertEqual(2, call["context"]["slots"])
        self.assertEqual(["0"*40,"a"*40,"a"*40], [f["blob"] for f in call["files"]])
        for bad in ([changed,{},changed], [changed,{}], [changed,{},self.fresh,self.fresh]):
            self.assertEqual(expected, self.render(dict(reply,result=bad), slots=2))
            self.assertEqual(["a"], self.reads)

    def test_single_interrupted_group_resumes_only_missing_paths(self):
        self.rows, self.bases = self.rows[:1], self.bases[:1]
        self.rows[0]["source_files"].append({"path":"b","blob":"b"*40})
        expected = self.render(None)
        partial = {"blobs":{"a":"a"*40}, "result":[]}
        self.assertEqual(expected, self.render(partial))
        self.assertEqual(["b"], self.reads)
        with self.assertRaises(UnicodeDecodeError):
            self.render(dict(partial,decode_error=[255]))
        self.assertFalse(self.reads)
        for blobs in ({"b":"b"*40}, {"a":"a"*40,"b":"b"*40}):
            self.assertEqual(expected, self.render(dict(partial,blobs=blobs)))
            self.assertEqual(["a","b"], self.reads)

    def displaced(self, paths, large):
        self.limit *= 3
        self.rows = [dict(self.rows[0], id=p, body="문"*(self.limit-85) if p in large else "한😄",
                          source_files=[{"path":p,"blob":("0" if p in large else p)*40}])
                     for p in paths]
        self.bases = [json.dumps({k:v for k,v in row.items() if k != "source_files"}, ensure_ascii=False)
                      for row in self.rows]
        self.assertTrue(all(len(base) <= self.limit for base in self.bases))
        return [{"source_status":"changed","unverified_sources":[p],
                 "warning":"Source evidence changed — verify before use"} for p in large]

    def test_warning_displaces_first_row_but_last_slot_suppresses_fourth_read(self):
        changed, = self.displaced("abcd", "a")
        expected = self.render(None, slots=2)
        self.assertEqual(["a","b","c"], self.reads)
        self.assertEqual(["b","c"], [json.loads(line[2:])["id"] for line in expected[1:]])
        packet = {"blobs":{p:p*40 for p in "abc"}, "result":[changed,self.fresh,self.fresh]}
        self.assertEqual(expected, self.render(packet, slots=2))
        self.assertEqual([], self.reads)
        call, = self.calls
        self.assertEqual({"slots":2,"remaining":self.limit,"lengths":list(map(len,self.bases))}, call["context"])
        self.assertNotIn("문", str(call))
        for bad in (dict(packet, result=packet["result"]+[None]),
                    dict(packet, blobs=dict(packet["blobs"], d="d"*40)),
                    dict(packet, decode_error=[255]), dict(packet, result=packet["result"][:-1])):
            self.assertEqual(expected, self.render(bad, slots=2))
            self.assertEqual(["a","b","c"], self.reads)

    def test_displaced_candidates_continue_with_cached_prefix_and_remaining_characters(self):
        changed = self.displaced("abcdef", "abc")
        self.rows[4]["source_files"].append({"path":"a","blob":"a"*40})
        expected = self.render(None)
        self.assertEqual(list("abcdef"), self.reads)
        self.assertEqual(list("def"), [json.loads(line[2:])["id"] for line in expected[1:]])
        first = {"blobs":{p:p*40 for p in "abcd"}, "result":[*changed,self.fresh]}
        last = {"blobs":{p:p*40 for p in "ef"}, "result":[self.fresh,self.fresh]}
        for tail, reads in ((last, []), (None, ["e","f"]),
                            ({"blobs":{"e":"e"*40},"result":[self.fresh]}, ["f"])):
            self.assertEqual(expected, self.render(iter([first,tail])))
            self.assertEqual(reads, self.reads)
            start, end = self.calls
            self.assertEqual([1,1,1,1], start["sizes"])
            self.assertEqual([2,1], end["sizes"])
            self.assertEqual({"a":"a"*40}, end["blobs"])
            self.assertEqual(self.limit-len(expected[1])+2, end["context"]["remaining"])

    def test_skipped_middle_and_interrupted_tail_do_not_replay_the_first_hash(self):
        self.limit *= 2
        self.bases[1] += " " * self.limit
        expected = self.render(None)
        self.assertEqual(["a", "c"], self.reads)
        partial = {"blobs": {"a": "a"*40}, "result": [self.fresh, None]}
        self.assertEqual(expected, self.render(partial))
        self.assertEqual(["c"], self.reads)
        with self.assertRaises(UnicodeDecodeError):
            self.render({**partial, "decode_error": [255]})
        self.assertEqual([], self.reads)
        self.assertEqual(expected, self.render({"result": [self.fresh, None, self.fresh],
                                               "blobs": {"a": "a"*40, "c": "c"*40}}))
        self.assertEqual([], self.reads)

    def test_two_plain_lines_fill_all_slots_without_a_speculative_source_probe(self):
        self.displaced("abcd", "")
        for row in self.rows[:2]:
            del row["source_files"]
        result = self.render(None, slots=2)
        self.assertEqual(["a","b"], [json.loads(line[2:])["id"] for line in result[1:]])
        self.assertEqual([], self.calls)
        self.assertEqual([], self.reads)

    def test_plain_rows_and_oversized_warning_preserve_the_remaining_budget(self):
        del self.rows[1]["source_files"]
        self.rows[0]["source_files"][0]["blob"] = "0"*40
        expected = self.render(None)
        changed = {"source_status": "changed", "unverified_sources": ["a"],
                   "warning": "Source evidence changed — verify before use"}
        self.assertEqual(expected, self.render({"blobs": {"a": "a"*40}, "result": [changed, {}, None]}))
        self.assertEqual([1, 0, 1], self.calls[0]["sizes"])
        self.assertEqual([], self.reads)
        self.assertEqual("b", json.loads(expected[1][2:])["id"])

    def test_rejects_missing_extra_misordered_or_unreachable_results_without_caching(self):
        expected = self.render(None)
        for hashes, statuses in [("ab", [self.fresh, None, None]), ("a", [None]*3),
                                 ("a", [self.fresh]), ("", [self.fresh, None, None]),
                                 ("ba", [self.fresh, self.fresh, None]), ("a", [{}, None, None])]:
            reply = {"result": statuses, "blobs": {key: key*40 for key in hashes}}
            self.assertEqual(expected, self.render(reply))
            self.assertEqual(["a"], self.reads)
