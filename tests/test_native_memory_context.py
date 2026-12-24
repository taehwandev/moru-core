"""Native recall projection/budget against the unmodified rendering contract."""
from datetime import date
import functools
import importlib.util
import json
import os
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest.mock import patch

import agent_project_memory as source
from native_pretool_support import environment
from native_launcher_support import install
from support.native_memory_context import NativeMemoryContext
from support.native_memory_status import NativeMemoryStatus
from support.native_probe_transport import NativeProbe


def row(name="a", **values):
    return {"id":name, "status":"active", "scope":"task", "body":"한글 body",
            "source":"checked", "review_on":"9999-12-31", **values}


class CliParentSelectionTests(unittest.TestCase):
    def test_compressed_search_preserves_lexical_body_end_for_shared_parent_clipping(self):
        import base64

        for fragmented in (False, True):
            rows = [row(f"{i:016x}", body=(("근거자료에  " * 68) if fragmented else chr(0xac00+i)*465) + str(i),
                        source="docs guide") for i in range(550 if fragmented else 460)]
            self.assertGreater(len(json.dumps(rows)),1024*1024)
            rows[0].update(status="retired", body=' 한  😀  ' + "긴"*200 + " ")
            rows[1].update(body="retry", replaces=rows[0]["id"])
            rows[2].update(body="retry", replaces=rows[0]["id"])
            rows[3].update(body="retry docs", source="guide", status="retired")
            self.args.request = "retry"
            previous = rows[0]["body"][:159] + "…"
            reply = {"candidates":[1,2], "parent_indices":[0], "previous":[previous]}
            with patch.object(source, "store_dir", return_value=Path("synthetic")), \
                 patch.object(source, "scan_records", return_value=(rows,0)), \
                 patch.object(source, "_recall_reference", side_effect=AssertionError("ranking replay")), \
                 patch.object(NativeProbe, "request", side_effect=[None,reply]) as calls:
                actual = source._cli_recall(Path("."), self.args)
            self.assertEqual([dict(r, previously=previous) for r in rows[1:3]], actual)
            self.assertIs(previous, actual[0]["previously"])
            self.assertIs(previous, actual[1]["previously"])
            self.assertEqual(2, calls.call_count)
            packet = calls.call_args.args[2]
            self.assertLessEqual(len(json.dumps(packet)),1024*1024)
            table = packet["ranking"]["lexical"]
            if fragmented:
                texts = [" ".join(table["parts"][n] for n in entry) for entry in table["entries"]]
            else:
                texts = json.loads(base64.b64decode(table+"==="))
            self.assertEqual(texts[1], texts[2])
            self.assertEqual([len(r["body"]) for r in [*rows[:2], *rows[3:]]], packet["body_ends"])
            for text, end, record in zip(texts, packet["body_ends"], [*rows[:2], *rows[3:]]):
                self.assertEqual(record["body"],text[:end])
                self.assertEqual(" "+record["source"]+" ", text[end:])

    def test_optional_body_offsets_cannot_displace_a_fitting_ranking(self):
        from support.native_memory import _cli_body_ends
        rows = [{"slot":0, "replaces":"old"}]
        packet = {"ranking":{"lexical":""}, "all_matches":True}
        packet["ranking"]["lexical"] = "A" * (1024*1024-len(json.dumps(packet)))
        _cli_body_ends(packet, rows, [row("a")])
        self.assertNotIn("body_ends", packet)
        self.assertEqual(1024*1024, len(json.dumps(packet)))

    def setUp(self):
        from argparse import Namespace

        self.args = Namespace(scope="task", request="", target_summary="", target_path=[])
        self.rows = [row("old", status="retired", body="earlier"), row("a", replaces="old"),
                     row("b", replaces="absent"), row("c", replaces="old"), row("d"),
                     row("old", status="retired", body="한😀" * 100)]
        self.reply = {"candidates":[1,2,3,4], "parent_indices":[5], "missing_parents":True}

    def run_cli(self, reply):
        with patch.object(source, "store_dir", return_value=Path("synthetic")), \
             patch.object(source, "scan_records", return_value=(self.rows, 0)), \
             patch.object(NativeProbe, "request", side_effect=[None, reply]) as calls:
            result = source._cli_recall(Path("."), self.args)
        self.assertEqual(["store-recall", "recall-context"], [c.args[1] for c in calls.call_args_list])
        packet = calls.call_args.args[2]
        self.assertEqual({"ranking", "all_matches"}, set(packet))
        self.assertIs(packet["all_matches"], True)
        self.assertLessEqual(len(json.dumps(packet)), 1024*1024)
        return result, packet["ranking"]

    def test_cli_selects_every_match_using_only_selected_predecessors(self):
        expected = [dict(r) for r in self.rows[1:5]]
        for i in (0, 2):
            expected[i]["previously"] = self.rows[-1]["body"][:159]+"…"
        for query in ("", "body"):
            self.args.request = query
            with patch.object(source, "_recall_reference", side_effect=AssertionError("replay")):
                actual, ranking = self.run_cli(self.reply)
            self.assertEqual(expected, actual)
            self.assertEqual(not query, bool(ranking.get("sparse")))
            self.assertEqual([query,""], ranking["context"])
            if not query:
                self.assertTrue(all("body" not in r for r in ranking["records"]))
        self.rows = [row(f"{i:016x}", scope="other") for i in range(12000)]
        self.rows[-1].update(scope="task", replaces=self.rows[0]["id"])
        with patch.object(source, "_recall_reference", side_effect=AssertionError("replay")):
            actual, ranking = self.run_cli({"candidates":[11999], "parent_indices":[0]})
        self.assertEqual([dict(self.rows[-1], previously=self.rows[0]["body"])], actual)

    def test_cli_declines_invalid_parents_without_repeating_the_probe(self):
        for reply in (None, dict(self.reply, parent_indices=[0]), dict(self.reply, parent_indices=[False]),
                      dict(self.reply, parent_indices=[3]), dict(self.reply, candidates=[1,1]),
                      dict(self.reply, parent_indices=[]), dict(self.reply, missing_parents=False)):
            with patch.object(source, "_recall_reference", wraps=source._recall_reference) as fallback:
                result, _ = self.run_cli(reply)
            fallback.assert_called_once()
            self.assertEqual(["a","b","c","d"], [r["id"] for r in result])
            self.assertEqual(self.rows[-1]["body"][:159]+"…", result[0]["previously"])

    def test_lexical_matches_reuse_one_clipped_parent_and_batch_only_selected_sources(self):
        from support.native_memory import NativeMemory

        self.args.request = "body"
        self.rows[0]["source_files"] = [{"path":"never", "blob":"9"*40}]
        self.rows[1]["source_files"] = [{"path":"a", "blob":"a"*40}]
        self.rows[3]["source_files"] = [{"path":"b", "blob":"b"*40}, {"path":"a", "blob":"a"*40}]
        prior = self.rows[-1]["body"][:159]+"…"
        status = {"blobs":{"a":"a"*40,"b":""}, "result":[{"source_status":"unchanged"},
                  {"source_status":"unavailable","unverified_sources":["b"],
                   "warning":"Source evidence unavailable — verify before use"}]}
        expected = [dict(record) for record in self.rows[1:5]]
        for index, state in zip((0,2), status["result"]):
            expected[index].update(previously=prior, **state)
        with patch.object(source, "store_dir", return_value=Path("synthetic")), \
             patch.object(source, "scan_records", return_value=(self.rows, 0)), \
             patch.object(source, "_recall_reference", side_effect=AssertionError("reranking")), \
             patch.object(source, "_source_blob", side_effect=AssertionError("rehash")), \
             patch.object(NativeMemory, "_source_profile", return_value=True), \
             patch.object(NativeProbe, "request", side_effect=[None,dict(self.reply,previous=[prior]),status]) as calls:
            actual = source._cli_recall(Path.cwd(), self.args)
        self.assertEqual(expected, actual)
        self.assertIs(actual[0]["previously"], actual[2]["previously"])
        self.assertEqual(["store-recall","recall-context","source-status"],
                         [call.args[1] for call in calls.call_args_list])
        packet = calls.call_args.args[2]
        self.assertEqual([1,2], packet["sizes"])
        self.assertEqual(["a","b","a"], [f["path"] for f in packet["files"]])
        self.assertNotIn("한", str(packet))

    def test_clipped_parent_must_match_last_original_and_legacy_limits(self):
        self.args.request = "body"
        expected, _ = self.run_cli(self.reply)
        previous = expected[0]["previously"]
        actual, _ = self.run_cli(dict(self.reply, previous=[previous]))
        self.assertEqual(expected, actual)
        self.assertIs(previous, actual[0]["previously"])
        for bad in (None, [], [False], ["earlier"], [previous[:-1]], [previous,previous]):
            with patch.object(source, "_recall_reference", wraps=source._recall_reference) as fallback:
                actual, _ = self.run_cli(dict(self.reply, previous=bad))
            self.assertEqual(expected, actual)
            fallback.assert_called_once()
        with patch.object(source, "MAX_PREVIOUS_CHARS", 3):
            actual, _ = self.run_cli(dict(self.reply, previous=[previous]))
            self.assertEqual("한😀…", actual[0]["previously"])

    def test_no_links_and_duplicate_positions_use_only_validated_records(self):
        from support.native_memory import NativeMemory

        rows = self.rows
        rows[2].pop("replaces")
        expected = rows[1:5]
        for positions, outcome in (([5], expected), ([0], None), ([5,5], None)):
            result = {"candidates":[1,2,3,4], "parent_indices":positions}
            parents = []
            with patch.object(NativeProbe, "request", return_value=result):
                actual = NativeMemory.recall("task", date.today(), rows, "", "", (), parent_rows=parents)
            self.assertEqual(outcome, actual)
            self.assertEqual([rows[-1]] if outcome else [], parents)
        for reply, wanted in (({"candidates":[2,3]}, rows), ({"candidates":[2], "parent_indices":[]}, [])):
            parents = []
            with patch.object(NativeProbe, "request", return_value=reply):
                actual = NativeMemory.recall("task", date.today(), rows, "", "", (), parent_rows=parents)
            self.assertEqual([rows[i] for i in reply["candidates"]], actual)
            self.assertEqual(wanted, parents)

    def test_source_evidence_stays_with_selected_rows_and_shares_cached_hashes(self):
        from support.native_memory import NativeMemory

        self.rows[0]["source_files"] = [{"path":"skip", "blob":"a"*40}]
        self.rows[1]["source_files"] = [{"path":"p", "blob":"a"*40}]
        self.rows[3]["source_files"] = [{"path":"p", "blob":"b"*40}]
        with patch.object(NativeMemory, "_source_profile", return_value=False), \
             patch.object(source, "_source_blob", return_value="a"*40) as read:
            result, _ = self.run_cli(self.reply)
        read.assert_called_once_with(Path("."), "p")
        self.assertEqual(["unchanged",None,"changed",None], [r.get("source_status") for r in result])
        self.assertEqual(["p"], result[2]["unverified_sources"])

    def test_custom_ranking_keeps_legacy_arguments_and_order(self):
        from support.native_memory import NativeMemory

        with patch.object(source, "store_dir", return_value=Path("synthetic")), \
             patch.object(source, "scan_records", return_value=(self.rows, 0)), \
             patch.object(NativeProbe, "request", return_value=None) as calls, \
             patch.object(NativeMemory, "recall", return_value=[self.rows[4]]) as custom:
            self.assertEqual([self.rows[4]], source._cli_recall(Path("."), self.args))
        self.assertEqual({}, custom.call_args.kwargs)
        self.assertEqual(1, calls.call_count)


class ContextReplyTests(unittest.TestCase):
    def test_long_prepared_fields_stay_shared_until_the_source_window_is_reached(self):
        from support import native_memory_context as owner
        from support.native_memory import NativeMemory

        def wire(packet):
            envelope = json.dumps({"schema_version":1,"result":packet},ensure_ascii=False,separators=(",",":"))
            return NativeProbe._result(envelope.encode())

        fields = dict(body="한"*490,source="s",review_on="9999-12-31",previously="😀…")
        tails = [json.dumps(item,ensure_ascii=False) for item in (fields,dict(fields,body='한"글'))]
        ids = [f"{i:016x}" for i in range(1600)]
        templates = [[name, int(i==1)] for i,name in enumerate(ids)]
        groups = [[dict(path=p,blob=p*40)] for p in "abc"]
        pairs = [[part,min(i,2)] for i,part in enumerate(templates)]
        def text(name, slot):
            return '{"id": "' + name + '", ' + tails[slot][1:]

        prefix = ["- "+json.dumps(dict(id=k,body="prefix",source="s",review_on="9999-12-31")) for k in "xy"]
        verbose = [[text(*part),slot] for part,slot in pairs]
        self.assertIsNone(wire(dict(prepared=dict(rows=verbose,groups=groups),prefix=prefix)))
        packet = dict(prepared=dict(rows=pairs,groups=groups),tails=tails,prefix=prefix)
        result = wire(packet)
        self.assertIsNotNone(result)
        remaining = len(verbose[0][0])
        limit = remaining+sum(len(line)-2 for line in prefix)
        warning = {"source_status":"unavailable","unverified_sources":["a"],
                   "warning":"Source evidence unavailable — verify before use"}
        fresh = {"source_status":"unchanged"}
        status = dict(blobs={"a":"","b":"b"*40}, result=[warning,fresh])
        expected = [source._RECALL_HEADER,*prefix,"- "+verbose[1][0][:-1]+', "source_status": "unchanged"}']
        visits = []
        original = owner._PreparedBases.__getitem__

        def visit(bases,index):
            if type(index) is int and index < len(bases):
                visits.append(bases.parts[index][0])
            return original(bases,index)

        with patch.object(source,"MAX_RECALL_CHARS",limit), patch.object(source,"MAX_PREVIOUS_CHARS",2), \
             patch.object(source,"store_dir",return_value=Path("synthetic")), \
             patch.object(owner._PreparedBases,"__getitem__",visit), \
             patch.object(NativeMemory,"_source_profile",return_value=True), \
             patch.object(NativeProbe,"request",side_effect=[result,status]) as probe, \
             patch.object(source,"ordered_paths",side_effect=AssertionError("rescan")), \
             patch.object(source,"_source_blob",side_effect=AssertionError("hash replay")):
            self.assertEqual(expected,source.recall_lines(Path.cwd(),"task"))
            self.assertEqual(["store-context","source-status"],[c.args[1] for c in probe.call_args_list])
            self.assertTrue(set(visits) <= set(ids[:4]))
            self.assertIn(ids[1],visits)
        packet = dict(prepared=[[part,groups[slot]] for part,slot in pairs],tails=tails,prefix=prefix)
        decoded = owner._prepared_store(packet,dict(items=3,chars=limit,previous=2))
        self.assertEqual(verbose[-1][0],decoded["bases"][4:][-1])

    def test_invalid_prepared_templates_reject_all_rows_before_reading(self):
        from support.native_memory_context import _prepared_store
        files = [dict(path="a",blob="a"*40)]
        ids = [f"{i:016x}" for i in range(3)]
        limits = dict(items=3,chars=1200,previous=2)
        tail = json.dumps(dict(body="hello",source="s",review_on="9999-12-31"))
        def decode(tails, slots, keys=ids):
            return _prepared_store(dict(prepared=[[[i,s],files] for i,s in zip(keys,slots)],tails=tails),limits)
        for bad in ([],[None],[tail,tail],[tail,tail.replace("hello","unused")],
                    [tail.replace("body","id")],[tail[:-1]+', "previously": "long"}'],[tail+" "]):
            self.assertIsNone(decode(bad,[0]*3))
        for slot in (False,1,-1,None):
            self.assertIsNone(decode([tail],[0,0,slot]))
        for name in (ids[1],"wrong",None):
            self.assertIsNone(decode([tail],[0]*3,ids[:2]+[name]))

    def test_wide_ranked_context_uses_one_bounded_status_window_with_clipped_prior(self):
        from support.native_memory import NativeMemory
        from support.native_memory_context import _candidate_context

        rows = [row("0")]
        rows.extend(row(key,body="문"*400 if key=="a" else "짧은 답",
                        source_files=[dict(path=key,blob=key*40)]) for key in "abcde")
        rows[2]["replaces"] = "old"
        rows.append(row("old",body="😀long",status="retired"))
        rows.extend(row(f"other-{i}",scope="other",body="한"*500) for i in range(500))
        fields = [{k:r[k] for k in ("id","body","source","review_on")} for r in rows[:5]]
        fields[2]["previously"] = "😀…"
        costs = [len(json.dumps(item,ensure_ascii=False)) for item in fields]
        packet = dict(candidates=list(range(6)),parent_indices=[6],window=costs)
        limits = dict(items=3,chars=costs[0]+costs[1],previous=2)
        fresh = {"source_status":"unchanged"}
        warning = {"source_status":"unavailable","unverified_sources":["a"],
                   "warning":"Source evidence unavailable — verify before use"}
        blobs = {"a":"","b":"b"*40,"c":"c"*40}
        status = dict(blobs=blobs,result=[warning,fresh,fresh])
        with patch.object(source,"MAX_RECALL_CHARS",limits["chars"]), \
             patch.object(source,"MAX_PREVIOUS_CHARS",2), \
             patch.object(NativeMemoryStatus,"evaluate",return_value=None), \
             patch.object(NativeMemory,"_source_profile",return_value=True), \
             patch.object(NativeProbe,"available",return_value=True), \
             patch.object(source,"_source_blob",side_effect=lambda _,path:blobs[path]) as read:
            expected = source._recall_lines_reference(Path.cwd(),"task",records=rows,_selected=rows[:6])
            self.assertEqual(["0","b","c"],[json.loads(line[2:])["id"] for line in expected[1:]])
            read.reset_mock()
            with patch.object(NativeProbe,"request",side_effect=[packet,status]) as probe, \
                 patch.object(source,"_recall_reference",side_effect=AssertionError("ranking replay")):
                self.assertEqual(expected,source.recall_lines(Path.cwd(),"task",records=rows))
            read.assert_not_called()
            rank, evidence = probe.call_args_list
            self.assertIn("widths",rank.args[2])
            self.assertEqual("source-status",evidence.args[1])
            self.assertEqual(dict(remaining=costs[1],slots=2,lengths=costs[1:]),evidence.args[2]["context"])
            self.assertEqual(list("abcd"),[f["path"] for f in evidence.args[2]["files"]])
            for reply in (dict(packet,window=[costs[0]-1,*costs[1:]]),
                          dict(packet,window=[*costs[:-1],costs[-1]+1])):
                with patch.object(NativeProbe,"request",side_effect=[reply]) as probe:
                    self.assertEqual(expected,source.recall_lines(Path.cwd(),"task",records=rows))
                    probe.assert_called_once()
                self.assertEqual(list("abc"),[call.args[1] for call in read.call_args_list])
                read.reset_mock()
        for costs in (None, [],costs[:-1],costs+[1],[True,*costs[1:]],[0,*costs[1:]]):
            self.assertIsNone(_candidate_context(dict(packet,window=costs),rows,limits))
        self.assertIsNone(_candidate_context(packet,rows,{}))

    def test_prefix_leaves_one_status_slot_for_warned_and_shorter_candidates(self):
        from support.native_memory import NativeMemory
        from support.native_memory_context import _indexed_context

        rows = [row("0"),row("1")]
        rows.extend(row(key,body="문"*400 if key == "a" else "한글",
                        source_files=[dict(path=key,blob=key*40)]) for key in "abcd")
        rows[3]["replaces"] = "old"
        rows.append(row("old",status="retired",body="prior"))
        fields = [{k:r[k] for k in ("id","body","source","review_on")} for r in rows[:6]]
        fields[3]["previously"] = "prior"
        texts = [json.dumps(item,ensure_ascii=False) for item in fields]
        prefix = ["- "+text for text in texts[:2]]
        bases = texts[2:]
        fresh = {"source_status":"unchanged"}
        warning = {"source_status":"unavailable","unverified_sources":["a"],
                   "warning":"Source evidence unavailable — verify before use"}
        remaining = len(bases[0])+len(json.dumps(fresh))
        limit = sum(map(len,texts[:2]))+remaining
        indexed = dict(indices=[2,3,4,5],parents={"old":6},prefix=prefix,
                       bases=bases[:1],alternatives=bases[1:])
        stored = dict(prefix=prefix,prepared=[[base,r["source_files"]] for base,r in zip(bases,rows[2:])])
        with patch.object(source,"MAX_RECALL_CHARS",limit), \
             patch.object(source,"store_dir",return_value=Path("synthetic")), \
             patch.object(NativeMemoryStatus,"evaluate",return_value=None), \
             patch.object(NativeMemory,"_source_profile",return_value=True), \
             patch.object(NativeProbe,"available",return_value=True):
            for missing in (False,True):
                blobs = {"a":"","b":"b"*40} if missing else {"a":"a"*40}
                status = {"blobs":blobs,"result":[warning,fresh] if missing else [fresh]}
                with patch.object(source,"_source_blob",side_effect=lambda _,path:blobs[path]) as read:
                    expected = source._recall_lines_reference(Path.cwd(),"task",records=rows,_selected=rows[:6])
                    self.assertEqual(list(blobs), [c.args[1] for c in read.call_args_list])
                    read.reset_mock()
                    for packet, records in ((stored,None),(indexed,rows)):
                        with patch.object(NativeProbe,"request",side_effect=[packet,status]) as probe, \
                             patch.object(source,"ordered_paths",side_effect=AssertionError("rescan")):
                            self.assertEqual(expected,source.recall_lines(Path.cwd(),"task",records=records))
                        self.assertEqual(2,probe.call_count)
                        self.assertEqual("source-status",probe.call_args.args[1])
                        self.assertEqual(dict(slots=1,remaining=remaining,lengths=list(map(len,bases))),
                                         probe.call_args.args[2]["context"])
                    read.assert_not_called()
            partial = dict(blobs={"a":""},result=[warning])
            with patch.object(NativeProbe,"request",side_effect=[indexed,partial]), \
                 patch.object(source,"_source_blob",return_value="b"*40) as read:
                self.assertEqual(expected,source.recall_lines(Path.cwd(),"task",records=rows))
                read.assert_called_once_with(Path.cwd(),"b")
        limits = dict(items=3,chars=limit,previous=160)
        for extra in (bases[1:3],bases[1:][::-1],[bases[1].replace("prior","other"),*bases[2:]]):
            self.assertIsNone(_indexed_context(dict(indexed,alternatives=extra),rows,limits))

    def test_prepared_groups_retain_prior_and_prefix_without_reading_displaced_tail(self):
        def wire(obj):
            raw = json.dumps({"schema_version":1,"result":obj},ensure_ascii=False,separators=(",",":"))
            return NativeProbe._result(raw.encode())

        paths = [str(i)+"한"*245 for i in range(3)]
        groups = [[{"path":path, "blob":"a"*40}] for path in paths]
        prefix = ['- '+json.dumps({"id":"p","body":"prefix","source":"s","review_on":"9999-12-31"})]
        records, pairs = [], []
        prior = row("old", body="old"*65)
        for i in range(1500):
            slot = 1 if i == 2 else min(i,2)
            fields = {"id":f"{i:016x}", "body":'한"😀', "source":"s", "review_on":"9999-12-31"}
            if i == 0:
                fields["not_when"] = "x"*120
            records.append(dict(fields, replaces="old", source_files=groups[slot]))
            fields.update(source._previously(records[-1], {"old":prior}))
            pairs.append([json.dumps(fields, ensure_ascii=False),slot])
        self.assertIsNone(wire({"prepared":[[text,groups[slot]] for text,slot in pairs],"prefix":prefix}))
        reply = wire({"prepared":{"rows":pairs,"groups":groups},"prefix":prefix})
        self.assertIsNotNone(reply)
        project = Path("synthetic")
        with patch.object(source,"MAX_RECALL_ITEMS",3), patch.object(source,"MAX_RECALL_CHARS",760), \
             patch.object(source,"store_dir",return_value=project), \
             patch.object(NativeMemoryStatus,"evaluate",return_value=None), \
             patch.object(source,"_source_blob",side_effect=lambda _,p:"" if p==paths[0] else "a"*40) as read:
            expected = source._recall_lines_reference(project,"task",records=[prior],_selected=records,_prefix=prefix)
            self.assertEqual([paths[0],paths[1]],[c.args[1] for c in read.call_args_list])
            self.assertEqual([records[1]["id"],records[2]["id"]],[json.loads(line[2:])["id"] for line in expected[2:]])
            read.reset_mock()
            with patch.object(NativeProbe,"request",side_effect=[reply]) as request, \
                 patch.object(source,"ordered_paths",side_effect=AssertionError("unexpected scan")):
                self.assertEqual(expected,source.recall_lines(project,"task"))
                self.assertEqual([paths[0],paths[1]],[c.args[1] for c in read.call_args_list])
                request.assert_called_once()

    def test_prepared_groups_reject_unconsumed_files_and_unbound_positions_before_reads(self):
        base = json.dumps({"id":"a","body":"b","source":"s","review_on":"9999-12-31"})
        files = [{"path":"a","blob":"a"*40}]
        for groups, slots in [([], [0]), ([files], [0,True]), ([files], [0,-1]), ([files], [0,1]),
                              ([files,[]],[1,0,1]), ([files,[]],[0,0,0]), ([files,files],[0,1,0]),
                              ([files,None],[0,1,0]), ([files,[dict(files[0],path="../x")]],[0,1,0])]:
            packet = {"prepared":{"rows":[[base,i] for i in slots],"groups":groups}}
            with patch.object(source,"store_dir",return_value=Path("synthetic")), \
                 patch("support.native_memory.store_profile",return_value=packet), \
                 patch("support.native_memory.NativeMemory.files",return_value={"records":[],"unreadable":0}) as scan, \
                 patch.object(source,"_source_blob",side_effect=AssertionError("invalid packet")), \
                 patch.object(NativeMemoryStatus,"evaluate",side_effect=AssertionError("invalid packet")):
                self.assertEqual([],source.recall_lines(Path("synthetic"),"task"))
                scan.assert_called_once()

    def test_prepared_alternatives_replace_a_displaced_candidate_without_reading_the_tail(self):
        from support.native_memory import NativeMemory
        from support.native_memory_context import _indexed_context

        rows = [row(key, body="문"*260 if key == "a" else '한"😀',
                    source_files=[{"path":key, "blob":key*40}]) for key in "abcd"]
        rows[2]["replaces"] = "old"
        rows.append(row("old", status="retired", body="😀long"))
        fields = [{k:r[k] for k in ("id","body","source","review_on")} for r in rows[:4]]
        fields[2]["previously"] = "😀…"
        bases = [json.dumps(f, ensure_ascii=False) for f in fields]
        packet = {"indices":[0,1,2,3], "parents":{"old":4}, "bases":bases[:2], "alternatives":bases[2:]}
        limits = {"items":2, "chars":len(bases[0]), "previous":2}
        warning = {"source_status":"unavailable", "unverified_sources":["a"],
                   "warning":"Source evidence unavailable — verify before use"}
        status = {"blobs":{"a":"", "b":"b"*40, "c":"c"*40},
                  "result":[warning, {"source_status":"unchanged"}, {"source_status":"unchanged"}]}
        with patch.object(source, "MAX_RECALL_ITEMS", 2), patch.object(source, "MAX_PREVIOUS_CHARS", 2), \
             patch.object(source, "MAX_RECALL_CHARS", limits["chars"]), \
             patch.object(NativeMemoryStatus, "evaluate", return_value=None), \
             patch.object(source, "_source_blob", side_effect=lambda _, path:status["blobs"][path]) as read:
            expected = source._recall_lines_reference(Path.cwd(),"task",records=rows,_selected=rows[:4])
            self.assertEqual(["a","b","c"], [call.args[1] for call in read.call_args_list])
            read.reset_mock()
            with patch.object(NativeMemory, "_source_profile", return_value=True), \
                 patch.object(NativeProbe, "available", return_value=True), \
                 patch.object(NativeProbe, "request", side_effect=[packet,status]) as probe, \
                 patch.object(source, "_recall_reference", side_effect=AssertionError("ranking replay")):
                self.assertEqual(expected, source.recall_lines(Path.cwd(),"task",records=rows))
            read.assert_not_called()
            self.assertEqual(["recall-context","source-status"], [c.args[1] for c in probe.call_args_list])
            self.assertEqual(dict(lengths=list(map(len,bases)), slots=2, remaining=limits["chars"]),
                             probe.call_args.args[2]["context"])
        for bad in (None, [], bases[2:3], bases[2:]*2, bases[2:][::-1],
                    [bases[2].replace("😀…","x…"),bases[3]], [bases[2],False]):
            self.assertIsNone(_indexed_context(dict(packet, alternatives=bad), rows, limits))
        self.assertIsNone(_indexed_context(dict(packet, bases=bases[:1], alternatives=bases[1:]), rows, limits))

    def test_dense_width_variation_preserves_lazy_context_without_python_sort_or_replay(self):
        import base64

        files = [{"path": "unselected", "blob": "a"*40}]
        rows = []
        for i in range(34000):
            item = row(f"{i:016x}", scope="other", body='"'*(i % 50) + "한"*(100 + i % 53),
                       source="s"*(100 + i % 149), not_when="x"*(100 + i % 255))
            if i % 3:
                item["applies_when"] = "y"*(100 + i % 157)
            if i % 2:
                item["source_files"] = files
            rows.append(item)
        rows[0].update(status="retired", body='한"\n😀'*60)
        rows[1] = row(rows[1]["id"], replaces=rows[0]["id"], applies_when="")
        rows[2] = row(rows[2]["id"])
        with patch.object(source, "MAX_PREVIOUS_CHARS", 60), patch.object(NativeProbe, "available", return_value=True), \
             patch.object(source, "_source_blob", side_effect=AssertionError("unselected source")), \
             patch("support.native_memory._encode_ordered_ids", side_effect=AssertionError("ID sort")), \
             patch.object(NativeProbe, "request", return_value={"candidates":[1,2], "parent_indices":[0]}) as probe:
            expected = source._recall_lines_reference(Path("."), "task", records=rows, _selected=rows[1:3])
            with patch.object(source, "_recall_reference", side_effect=AssertionError("ranking replay")):
                self.assertEqual(expected, source.recall_lines(Path("."), "task", records=rows))
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLessEqual(len(json.dumps(packet)), 1024 * 1024)
            columns = dict(packet["widths"]["columns"])
            self.assertEqual(256, len(columns["not_when"]["values"]))
            for key in ("body", "source", "applies_when", "not_when", "prefix", "sourced"):
                table = columns[key]
                slots = base64.b64decode(table["slots"] + "==")
                columns[key] = [table["values"][slot] for slot in slots]
                if key == "sourced":
                    values = [bool(r.get("source_files")) for r in rows]
                elif key == "prefix":
                    values = [len(json.dumps(r["body"][:59], ensure_ascii=False))
                              if len(r["body"]) > 60 else None for r in rows]
                else:
                    values = [len(json.dumps(r[key], ensure_ascii=False)) if key in r else None for r in rows]
                self.assertEqual(values, columns[key])
            self.assertGreater(len(json.dumps(dict(packet, widths={"columns": columns}))), 1024 * 1024)
            probe.return_value = {"candidates": [1, 2], "parent_indices": [True]}
            self.assertEqual(expected, source.recall_lines(Path("."), "task", records=rows))

    def test_dangling_link_keeps_prepared_sources_and_last_available_parent(self):
        files = [{"path": "checked", "blob": "a"*40}]
        rows = [row("a", replaces="gone", source_files=files), row("b", replaces="old"),
                row("old", body="first"), row("old", status="retired", body='한"\n😀tail')]
        items = [{k: r[k] for k in ("id", "body", "source", "review_on")} for r in rows[:2]]
        items[1]["previously"] = '한"\n…'
        bases = [json.dumps(item, ensure_ascii=False) for item in items]
        indexed = {"indices": [0, 1], "parents": {"old": 3}, "missing_parents": True, "bases": bases}
        compact = {"candidates": [0, 1], "parent_indices": [3], "missing_parents": True}
        project = Path(".")
        with patch.object(source, "MAX_PREVIOUS_CHARS", 4), patch.object(NativeProbe, "available", return_value=True), \
             patch.object(NativeMemoryStatus, "evaluate", return_value=None), \
             patch.object(source, "_source_blob", return_value="a"*40) as read:
            expected = source._recall_lines_reference(project, "task", records=rows, _selected=rows[:2])
            self.assertNotIn("previously", json.loads(expected[1][2:]))
            self.assertEqual(items[1]["previously"], json.loads(expected[2][2:])["previously"])
            for packet in (indexed, compact):
                if packet is compact:
                    rows.extend(row(str(i), scope="other", not_when="한"*500) for i in range(360))
                read.reset_mock()
                with patch.object(NativeProbe, "request", return_value=packet) as probe, \
                     patch.object(source, "_recall_reference", side_effect=AssertionError("ranking replay")), \
                     patch.object(source, "_recall_lines_reference", wraps=source._recall_lines_reference) as render:
                    self.assertEqual(expected, source.recall_lines(project, "task", records=rows))
                    probe.assert_called_once()
                    read.assert_called_once_with(project, "checked")
                    self.assertEqual([rows[3]], render.call_args.kwargs["records"])
                    self.assertEqual(bases if packet is indexed else None, render.call_args.kwargs["_bases"])

    def test_missing_parent_marker_cannot_hide_existing_rows_or_inject_previous_text(self):
        from support.native_memory_context import _candidate_context, _indexed_context
        rows = [row("a", replaces="gone"), row("b", replaces="old"), row("old")]
        limits = {"items": 3, "chars": 1200, "previous": 160}
        packet = {"indices": [0, 1], "parents": {"old": 2}, "missing_parents": True}
        for bad in (dict(packet, parents={}), dict(packet, indices=[1]), dict(packet, missing_parents=1),
                    dict(packet, missing_parents=False), dict(packet, parents={"gone": 2}),
                    {"indices": [0], "missing_parents": True}):
            self.assertIsNone(_indexed_context(bad, rows, limits))
        base = {k: rows[0][k] for k in ("id", "body", "source", "review_on")}
        forged = json.dumps(dict(base, previously="forged"), ensure_ascii=False)
        self.assertIsNone(_indexed_context(dict(packet, indices=[0], parents={}, bases=[forged]), rows, limits))
        compact = {"candidates": [0, 1], "parent_indices": [2], "missing_parents": True}
        for extra in (row("old", status="retired"), row("", status="retired")):
            self.assertIsNone(_candidate_context(compact, [*rows, extra], limits))
        rows.append(row("gone", status="retired"))
        self.assertIsNone(_indexed_context(packet, rows, limits))
        self.assertIsNone(_candidate_context(compact, rows, limits))

    def test_distinct_width_columns_keep_lazy_sources_and_exact_clipped_parent_costs(self):
        self.check_width_columns(12000, sparse=False)

    def test_sparse_width_changes_preserve_lazy_parent_and_source_selection(self):
        self.check_width_columns(33000, sparse=True)

    def check_width_columns(self, count, *, sparse):
        rows = [row(f"{i:016x}", body="retry", scope="other",
                    source="s" * (i % 120 + 1), not_when="한" * (i // 120))
                for i in range(count)]
        rows[0].update(status="retired", body='한"\n😀tail')
        rows[1].update(scope="task", replaces=rows[0]["id"], applies_when="")
        rows[2].update(scope="task")
        rows[-1].update(source_files=[{"path":"skip","blob":"a"*40}])
        with patch.object(source, "MAX_PREVIOUS_CHARS", 4), patch.object(NativeProbe, "available", return_value=True), \
             patch.object(source, "_source_blob", side_effect=AssertionError("unselected source")):
            expected = source._recall_lines_reference(Path("."), "task", records=rows, _selected=rows[1:3])
            self.assertEqual('한"\n…', json.loads(expected[1][2:])["previously"])
            for query in ("", "retry"):
                with patch.object(NativeProbe, "request", return_value={"candidates":[1,2],"parent_indices":[0]}) as probe, \
                     patch("support.native_memory._encode_ordered_ids", side_effect=AssertionError("ID sort")):
                    with patch.object(source, "_recall_reference", side_effect=AssertionError("ranking replay")):
                        self.assertEqual(expected, source.recall_lines(Path("."), "task", records=rows, request=query))
                    probe.assert_called_once()
                    packet = probe.call_args.args[2]
                    self.assertLess(len(json.dumps(packet)), 1024*1024)
                    columns = dict(packet["widths"]["columns"])
                    if sparse:
                        self.assertEqual({"default":5,"changes":[[0,7]]}, columns["prefix"])
                        self.assertEqual({"default":None,"changes":[[1,2]]}, columns["applies_when"])
                        self.assertEqual({"default":False,"changes":[[count-1,True]]}, columns["sourced"])
                        for key in ("prefix","applies_when","sourced","body"):
                            values = [columns[key]["default"]]*count
                            for i, value in columns[key]["changes"]:
                                values[i] = value
                            columns[key] = values
                        self.assertGreater(len(json.dumps(dict(packet, widths={"columns":columns}))), 1024*1024)
                    self.assertEqual(18, columns["id"])
                    self.assertEqual(12, columns["review_on"])
                    self.assertEqual([7,5], columns["prefix"][:2])
                    self.assertEqual([None,2,None], columns["applies_when"][:3])
                    self.assertEqual([False,True], columns["sourced"][-2:])
                    for key in ("source","not_when","body"):
                        self.assertEqual([len(json.dumps(r[key], ensure_ascii=False)) for r in rows], columns[key])
                    probe.return_value = {"candidates":[1,2],"parent_indices":[2]}
                    with patch.object(source, "_recall_reference", wraps=source._recall_reference) as fallback:
                        self.assertEqual(expected, source.recall_lines(Path("."), "task", records=rows, request=query))
                        fallback.assert_called_once()

    def test_shared_widths_fit_large_context_without_losing_original_costs(self):
        rows = [row("id-"+str(i).zfill(6)+"z"*100, body="retry", not_when='한"')
                for i in range(8000)]
        rows[0].update(status="retired", body='한"\n😀old')
        rows[1].update(replaces=rows[0]["id"], applies_when="")
        rows[-1].update(source_files=[{"path":"p", "blob":"a"*40}])
        with patch.object(source, "MAX_PREVIOUS_CHARS", 4), patch.object(NativeProbe, "available", return_value=True):
            expected = source._recall_lines_reference(Path("."), "task", records=rows, _selected=rows[1:3])
            for query in ("", "retry"):
                reply = {"candidates":[1,2], "parent_indices":[0]}
                with patch.object(NativeProbe, "request", return_value=reply) as probe, \
                     patch.object(source, "_recall_reference", side_effect=AssertionError("ranking replay")), \
                     patch.object(source, "_source_blob", side_effect=AssertionError("unselected source")):
                    self.assertEqual(expected, source.recall_lines(Path("."), "task", records=rows, request=query))
                probe.assert_called_once()
                packet = probe.call_args.args[2]
                self.assertLess(len(json.dumps(packet)), 1024*1024)
                entries, slots = (packet["widths"][k] for k in ("entries", "slots"))
                self.assertEqual(4, len(entries))
                self.assertEqual(len(rows), len(slots))
                self.assertGreater(len(json.dumps(dict(packet, widths=[entries[i] for i in slots]))), 1024*1024)
                self.assertEqual(7, entries[slots[0]]["prefix"])
                self.assertEqual(2, entries[slots[1]]["fields"]["applies_when"])
                self.assertEqual(111, entries[slots[2]]["fields"]["id"])
                self.assertTrue(entries[slots[-1]]["sourced"])
                ranking = packet["ranking"]
                self.assertEqual(rows[0]["id"], ranking["records"][0][0])
                self.assertEqual(rows[0]["id"], ranking["records"][1][2])
                self.assertEqual("retired", ranking["profiles"][ranking["records"][0][1]][0])

    def test_oversized_parent_positions_avoid_full_python_index_after_selection(self):
        parent = "한" * 45000
        rows = [row(parent, body="stale"), row(parent, body="한😀new", status="retired"),
                row("a", body="retry", replaces=parent), row("b", body="retry", replaces=parent)]
        rows.extend(row(str(i), scope="other") for i in range(400))
        self.assertGreater(len(json.dumps(rows)), 1024*1024)
        with patch.object(source, "MAX_PREVIOUS_CHARS", 4), patch.object(NativeProbe, "available", return_value=True):
            expected = source._recall_lines_reference(Path("."), "task", records=rows, _selected=rows[2:4])
            self.assertEqual(["한😀n…"]*2, [json.loads(line[2:])["previously"] for line in expected[1:]])
            for query in ("", "retry"):
                reply = {"candidates":[2,3], "parent_indices":[1]}
                with patch.object(NativeProbe, "request", return_value=reply) as probe, \
                     patch.object(source, "_recall_lines_reference", wraps=source._recall_lines_reference) as render:
                    self.assertEqual(expected, source.recall_lines(Path("."), "task", records=rows, request=query))
                    probe.assert_called_once()
                    packet = probe.call_args.args[2]
                    self.assertLess(len(json.dumps(packet)), 1024*1024)
                    ranking = packet["ranking"]["records"]
                    chunks = packet["ranking"]["id_chunks"]
                    self.assertEqual(parent, "".join(chunks[i] for i in ranking[1][0]))
                    self.assertEqual(ranking[1][0], ranking[3][2])
                    render.assert_called_once()
                    supplied = render.call_args.kwargs["records"]
                    self.assertEqual(1, len(supplied))
                    self.assertIs(rows[1], supplied[0])
                for bad in ([], [True], [1,1], [0,1], [2], [len(rows)], None):
                    with patch.object(NativeProbe, "request", return_value=dict(reply, parent_indices=bad)) as probe, \
                         patch.object(source, "_recall_reference", wraps=source._recall_reference) as fallback:
                        result = source.recall_lines(Path("."), "task", records=rows, request=query)
                        self.assertEqual(expected, result)
                        probe.assert_called_once()
                        fallback.assert_called_once()

    def test_oversized_no_links_and_legacy_empty_identifier_parent(self):
        rows = [row("a", body="retry")]
        rows.extend(row(str(i), scope="other", not_when="한"*500) for i in range(360))
        with patch.object(NativeProbe, "available", return_value=True), \
             patch.object(NativeProbe, "request", return_value={"candidates":[0],"parent_indices":[]}) as probe, \
             patch.object(source, "_recall_lines_reference", wraps=source._recall_lines_reference) as render:
            result = source.recall_lines(Path("."), "task", records=rows, request="retry")
            self.assertNotIn("previously", json.loads(result[1][2:]))
            self.assertEqual([], render.call_args.kwargs["records"])
            rows.append(row("", body="implicit", status="retired"))
            probe.return_value = {"candidates":[0]}
            result = source.recall_lines(Path("."), "task", records=rows, request="retry")
            self.assertEqual("implicit", json.loads(result[1][2:])["previously"])
            self.assertIs(rows, render.call_args.kwargs["records"])

    def test_oversized_context_keeps_original_rows_and_exact_predecessor_costs(self):
        files = [{"path":"p", "blob":"a"*40}]
        first = row("a", body="retry", replaces="old", source_files=files, not_when='"\n')
        rows = [row("old"), row("old", body='한"\n😀x', status="retired"), first, row("b", body="retry")]
        rows.extend(row(str(i), body="retry"*120, not_when="한"*500, scope="other") for i in range(310))
        self.assertGreater(len(json.dumps(rows)), 1024*1024)
        with patch.object(source, "MAX_PREVIOUS_CHARS", 4), patch.object(NativeProbe, "available", return_value=True), \
             patch.object(NativeMemoryStatus, "evaluate", return_value=None), \
             patch.object(source, "_source_blob", return_value="a"*40) as read:
            expected = source._recall_lines_reference(Path("."), "task", records=rows, _selected=rows[2:4])
            self.assertEqual('한"\n…', json.loads(expected[1][2:])["previously"])
            for query in ("", "retry"):
                read.reset_mock()
                with patch.object(NativeProbe, "request", return_value={"candidates":[2,3]}) as probe, \
                     patch.object(source, "_recall_reference", side_effect=AssertionError("ranking replay")):
                    self.assertEqual(expected, source.recall_lines(Path("."), "task", records=rows, request=query))
                read.assert_called_once_with(Path("."), "p")
                probe.assert_called_once()
                packet = json.loads(json.dumps(probe.call_args.args[2]))
                self.assertLess(len(json.dumps(packet)), 1024*1024)
                self.assertEqual(not query, bool(packet["ranking"].get("sparse")))
                self.assertEqual(len(json.dumps('한"\n', ensure_ascii=False)), packet["widths"][1]["prefix"])
                self.assertEqual(6, packet["widths"][2]["fields"]["not_when"])
                self.assertTrue(packet["widths"][2]["sourced"])
                self.assertNotIn("blob", json.dumps(packet))
            for bad in (None, {"indices":[2]}, {"candidates":[True]}, {"candidates":[2,2]},
                        {"candidates":[len(rows)]}, {"candidates":[], "lines":[]}):
                with patch.object(NativeProbe, "request", return_value=bad) as probe:
                    self.assertEqual(expected, source.recall_lines(Path("."), "task", records=rows, request="retry"))
                    probe.assert_called_once()

    def test_preloaded_clipped_parent_skips_status_only_below_exact_fit(self):
        files = [{"path":"first", "blob":"a"*40}]
        records = [row("a", body="prefix"), row("b", body="now", replaces="old", source_files=files),
                   row("c", body="tail"), row("old", body="x"), row("old", body='😀"\nabc', status="retired")]
        def base(current, **extra):
            fields = {key:current[key] for key in ("id", "body", "source", "review_on")}
            return json.dumps({**fields, **extra}, ensure_ascii=False)

        prefix = ["- " + base(records[0])]
        current = base(records[1], previously='😀"\n…')
        tail = base(records[2])
        exact = len(prefix[0]) - 2 + len(current)
        for sourced_tail in (False, True):
            if sourced_tail:
                records[2]["source_files"] = [{"path":"second", "blob":"b"*40}]
            for budget in (exact - 1, exact):
                if budget == exact:
                    packet = {"indices":[1,2], "parents":{"old":4}, "prefix":prefix, "bases":[current,tail]}
                elif sourced_tail:
                    packet = {"indices":[2], "parents":{}, "prefix":prefix, "bases":[tail]}
                else:
                    packet = {"lines":[*prefix, "- " + tail]}
                with self.subTest(budget=budget, sourced_tail=sourced_tail), \
                     patch.object(source, "MAX_PREVIOUS_CHARS", 4), patch.object(source, "MAX_RECALL_CHARS", budget), \
                     patch.object(NativeMemoryStatus, "evaluate", return_value=None), \
                     patch.object(source, "_source_blob", return_value="") as read, \
                     patch.object(NativeProbe, "available", return_value=True):
                    expected = source._recall_lines_reference(Path("."), "task", records=records, _selected=records[:3])
                    reads = read.call_args_list
                    self.assertEqual(budget == exact, any(c.args[1] == "first" for c in reads))
                    read.reset_mock()
                    with patch.object(NativeProbe, "request", return_value=packet) as probe, \
                         patch.object(source, "_recall_reference", side_effect=AssertionError("ranking replay")):
                        self.assertEqual(expected, source.recall_lines(Path("."), "task", records=records))
                        self.assertEqual(reads, read.call_args_list)
                        probe.assert_called_once()
                        self.assertEqual(4, probe.call_args.args[2]["limits"]["previous"])

    def test_store_discards_outsize_predecessor_before_reading_the_next_source(self):
        def evidence(path):
            return [{"path":path, "blob":"a"*40}]

        prior = row("old", body='"'*180)
        rows = [row("a", body="😀"), row("b", body="skip", replaces="old", source_files=evidence("never")),
                row("c", body="next"), row("d", body="x", source_files=evidence("p")), row("e", body="x")]
        def base(index):
            return json.dumps({key:rows[index][key] for key in ("id","body","source","review_on")},
                              ensure_ascii=False)

        prefix = ["- " + base(i) for i in (0,2)]
        exact = sum(len(base(i)) for i in (0,2,3))
        packet = {"prefix":prefix, "prepared":[[base(3), evidence("p")], [base(4), []]]}
        for budget, reply in ((exact-1, {"lines":prefix}), (exact, packet), (exact+32, packet)):
            with self.subTest(budget=budget), patch.object(source, "MAX_RECALL_CHARS", budget), \
                 patch.object(NativeMemoryStatus, "evaluate", return_value=None), \
                 patch.object(source, "_source_blob", return_value="a"*40) as read:
                expected = source._recall_lines_reference(Path("."), "task", records=[prior], _selected=rows)
                reads = read.call_args_list
                self.assertEqual([] if budget < exact else ["p"], [call.args[1] for call in reads])
                read.reset_mock()
                with patch.object(source, "store_dir", return_value=Path(".")), \
                     patch("support.native_memory.store_profile", return_value=reply) as probe, \
                     patch("support.native_memory.NativeMemory.files", side_effect=AssertionError("second scan")):
                    self.assertEqual(expected, source.recall_lines(Path("."), "task"))
                    self.assertEqual(reads, read.call_args_list)
                    probe.assert_called_once()

    def test_shorter_fallback_after_status_has_identical_output_and_lazy_reads(self):
        first = [{"path":"p", "blob":"a"*40}]
        later = [{"path":"unreachable", "blob":"b"*40}]
        records = [row("a", body="prefix"), row("b", body="x", source_files=first),
                   row("c", body="a\nb"), row("d", body="longer", source_files=later),
                   row("e", body="😀"), row("f", body="x")]
        def base(item):
            return json.dumps({k:item[k] for k in ("id", "body", "source", "review_on")}, ensure_ascii=False)
        prefix = base(records[0])
        packet = {"prefix":["- " + prefix], "parents":{}, "indices":[1,2,4], "bases":[base(records[1])]}
        choices = set()
        with patch.object(source, "MAX_RECALL_ITEMS", 2), patch.object(NativeProbe, "available", return_value=True), \
             patch.object(NativeMemoryStatus, "evaluate", return_value=None):
            for blob in ("a"*40, "b"*40, ""):
                for extra in (0, 1, 2, 3, 30, 200):
                    size = len(prefix) + len(base(records[1])) + extra
                    with self.subTest(extra=extra, status=blob[:1]), \
                         patch.object(source, "MAX_RECALL_CHARS", size), \
                         patch.object(source, "_source_blob", return_value=blob) as read:
                        expected = source._recall_lines_reference(Path("."), "task", records=records, _selected=records)
                        read.assert_called_once_with(Path("."), "p")
                        read.reset_mock()
                        with patch.object(NativeProbe, "request", return_value=packet) as probe, \
                             patch.object(source, "_recall_reference", side_effect=AssertionError("ranking replay")):
                            actual = source.recall_lines(Path("."), "task", records=records)
                        self.assertEqual(expected, actual)
                        choices.add(json.loads(actual[-1][2:])["id"])
                        read.assert_called_once_with(Path("."), "p")
                        probe.assert_called_once()
        self.assertEqual({"b","c","e"}, choices)
        with patch.object(source, "MAX_RECALL_ITEMS", 2), \
             patch.object(source, "MAX_RECALL_CHARS", len(prefix) + len(base(records[1]))), \
             patch.object(NativeMemoryStatus, "evaluate", return_value=None), \
             patch.object(source, "_source_blob", return_value=""):
            missing_shorter = source._recall_lines_reference(Path("."), "task", records=records,
                                                              _selected=records[:3])
            complete = source._recall_lines_reference(Path("."), "task", records=records, _selected=records)
            self.assertNotEqual(missing_shorter, complete)
            self.assertEqual("e", json.loads(complete[-1][2:])["id"])

    def test_preloaded_bases_keep_prefix_budget_lazy_status_and_unprepared_tail(self):
        files = [{"path":"file", "blob":"a"*40}]
        rows = [row("a"), row("b", body='한"\n😀', replaces="z", source_files=files, applies_when="when"),
                row("c", body="tail"), row("z", body="old😀" * 60, status="retired")]
        fields = {key:rows[1][key] for key in ("id", "body", "source", "review_on", "applies_when")}
        base = json.dumps({**fields, **source._previously(rows[1], {"z":rows[3]})}, ensure_ascii=False)
        prefix = source._recall_lines_reference(Path("."), "task", records=rows, _selected=rows[:1])[1:]
        packet = {"indices":[1, 2], "parents":{"z":3}, "prefix":prefix, "bases":[base]}
        exact = len(prefix[0]) - 2 + len(base)
        with patch.object(source, "MAX_RECALL_ITEMS", 2), patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeMemoryStatus, "evaluate", return_value=None):
            for budget in (exact-1, exact, 1200):
                with self.subTest(budget=budget), patch.object(source, "MAX_RECALL_CHARS", budget), \
                        patch.object(source, "_source_blob", return_value="") as blob:
                    expected = source._recall_lines_reference(Path("."), "task", records=rows, _selected=rows[:3])
                    blob.reset_mock()
                    with patch.object(NativeProbe, "request", return_value=packet) as probe, \
                            patch.object(source, "_recall_reference", side_effect=AssertionError("ranking replay")), \
                            patch.object(source, "_recall_lines_reference", wraps=source._recall_lines_reference) as render:
                        self.assertEqual(expected, source.recall_lines(Path("."), "task", records=rows))
                        self.assertIs(probe.call_args.args[2]["prepared"], True)
                        self.assertEqual([base], render.call_args.kwargs["_bases"])
                        self.assertEqual(int(budget >= exact), blob.call_count)
                        self.assertEqual("b" if budget == 1200 else "c", json.loads(expected[-1][2:])["id"])

    def test_indexed_bases_reject_crossed_rows_bad_predecessors_and_status_injection(self):
        from support.native_memory_context import _indexed_context
        records = [row("a", source_files=[{"path":"p", "blob":"b"*40}], replaces="old"), row("old", body="abc")]
        limits = {"items":1, "chars":300, "previous":2}
        fields = {key:records[0][key] for key in ("id", "body", "source", "review_on")}
        fields["previously"] = "a…"
        base = json.dumps(fields, ensure_ascii=False)
        packet = {"indices":[0], "parents":{"old":1}, "bases":[base]}
        self.assertEqual([base], _indexed_context(packet, records, limits)["bases"])
        for bad in (None, [], [1], [base, base], [base+" "], [base.replace("a…", "b…")],
                    [base.replace("body", "fake")], [base.replace('"a"', '"old"')],
                    [json.dumps(dict(fields, source_status="unchanged"), ensure_ascii=False)]):
            with self.subTest(bad=bad):
                self.assertIsNone(_indexed_context(dict(packet, bases=bad), records, limits))

    def test_prepared_store_keeps_previous_and_lazy_hashes_at_json_boundaries(self):
        files = [{"path": "a", "blob": "a"*40}]
        prior = row("old", body="한😀" * 90)
        selected = [row("a", body='한"\n😀', replaces="old", source_files=files, not_when="x"),
                    row("b", body="short"), row("c", body="x" * 220, source_files=files)]
        prefix = ['- ' + json.dumps({k: v for k, v in row("p").items() if k not in ("scope", "status")},
                                    ensure_ascii=False)]
        pairs = []
        for item in selected:
            fields = {k: item[k] for k in ("id", "body", "source", "review_on", "not_when") if k in item}
            fields.update(source._previously(item, {"old": prior}))
            pairs.append([json.dumps(fields, ensure_ascii=False), item.get("source_files", [])])
        project = Path(".")
        exact = len(prefix[0]) - 2 + len(pairs[0][0])
        for blob in ("a"*40, "b"*40, ""):
            for limit in (exact - 1, exact, 1200):
                with self.subTest(blob=blob[:1], limit=limit), patch.object(source, "MAX_RECALL_CHARS", limit), \
                        patch.object(NativeMemoryStatus, "evaluate", return_value=None), \
                        patch.object(source, "_source_blob", return_value=blob) as read:
                    expected = source._recall_lines_reference(project, "task", records=[prior],
                                                              _selected=selected, _prefix=prefix)
                    reads = read.call_args_list
                    read.reset_mock()
                    with patch.object(source, "store_dir", return_value=project), \
                            patch("support.native_memory.store_profile", return_value={
                                "prepared": pairs, "prefix": prefix}) as store, \
                            patch("support.native_memory.NativeMemory.files", side_effect=AssertionError("rescan")):
                        self.assertEqual(expected, source.recall_lines(project, "task"))
                        self.assertIs(store.call_args.kwargs["prepared"], True)
                        self.assertEqual(reads, read.call_args_list)
                        self.assertEqual(int(limit >= exact), read.call_count)

    def test_prepared_store_rejects_injected_status_and_unvalidated_files_before_reads(self):
        fields = {"id": "a", "body": "b", "source": "s", "review_on": "9999-12-31"}
        base = json.dumps(fields)
        files = [{"path": "a", "blob": "a"*40}]
        for bad in (None, [], [[base, []]], [[base, None]], [[base, files], [base, [{"path": "../x"}]]],
                    [[json.dumps(dict(fields, source_status="unchanged")), files]],
                    [[json.dumps(dict(fields, previously="x"*161)), files]],
                    [[base + " ", files]], [[base[:-1] + ', "id": "a"}', files]], [[base, files, {}]]):
            with self.subTest(bad=bad), patch.object(source, "store_dir", return_value=Path(".")), \
                    patch("support.native_memory.store_profile", return_value={"prepared": bad}), \
                    patch("support.native_memory.NativeMemory.files", return_value={"records": [], "unreadable": 0}) as scan, \
                    patch.object(source, "_source_blob", side_effect=AssertionError("invalid packet")), \
                    patch.object(NativeMemoryStatus, "evaluate", side_effect=AssertionError("invalid packet")):
                self.assertEqual([], source.recall_lines(Path("."), "task"))
                scan.assert_called_once()

    def test_mixed_prefix_reuses_rendered_lines_and_charges_status_to_remaining_budget(self):
        records = [row("a", body='😀"한\n'), row("b", source_files=[{"path":"a","blob":"a"*40}]),
                   row("c", body="short"), row("d")]
        project = Path(".")
        with patch.object(source, "_source_blob", return_value="a"*40), \
             patch.object(NativeMemoryStatus, "evaluate", return_value=None):
            expected = source._recall_lines_reference(project, "task", records=records, _selected=records)
            prefix = expected[1:2]
            exact = sum(len(line) - 2 for line in expected[1:3])
            for budget in (exact - 1, exact, 1200):
                with patch.object(source, "MAX_RECALL_CHARS", budget):
                    reference = source._recall_lines_reference(project, "task", records=records, _selected=records)
                    with patch.object(NativeProbe, "available", return_value=True), \
                         patch.object(NativeProbe, "request", return_value={
                             "indices":[1,2,3], "parents":{}, "prefix":prefix}) as probe, \
                         patch.object(source, "_recall_reference", side_effect=AssertionError("ranking replay")), \
                         patch.object(source, "_recall_lines_reference", wraps=source._recall_lines_reference) as render:
                        self.assertEqual(reference, source.recall_lines(project, "task", records=records))
                        self.assertTrue(probe.call_args.args[2]["prefix"])
                        self.assertEqual(records[1:], render.call_args.kwargs["_selected"])
                        self.assertEqual(prefix, render.call_args.kwargs["_prefix"])
                    packet = {"selected":records[1:], "previous":{}, "prefix":prefix}
                    with patch.object(source, "store_dir", return_value=project), \
                         patch("support.native_memory.store_profile", return_value=packet) as store, \
                         patch("support.native_memory.NativeMemory.files", side_effect=AssertionError("rescan")):
                        self.assertEqual(reference, source.recall_lines(project, "task"))
                        self.assertTrue(store.call_args.kwargs["prefix"])
            self.assertEqual(expected[1:2], prefix)

    def test_mixed_prefix_rejects_over_budget_crossed_and_malformed_replies(self):
        from support.native_memory_context import _indexed_context
        records = [row("a"), row("b", source_files=[{"path":"a","blob":"a"*40}])]
        first, second = ["- " + json.dumps({k:r[k] for k in ("id","body","source","review_on")},
                                         ensure_ascii=False) for r in records]
        limits = {"items":2, "chars":len(first) - 2, "previous":160}
        for prefix in (None, [], [first, first], [first + " "], [second], ["- {}"], [first[:-1]], [False]):
            with self.subTest(prefix=prefix), patch("support.native_memory.store_profile", return_value={
                    "selected":records[1:], "previous":{}, "prefix":prefix}):
                self.assertIsNone(_indexed_context({"indices":[1], "prefix":prefix}, records, limits))
                self.assertIsNone(NativeMemoryContext.store_lines(Path("."), "task", date.today(), "", "", (), limits))
        self.assertIsNone(_indexed_context({"indices":[1], "prefix":[first]},
                                           records, dict(limits, chars=limits["chars"]-1)))
        self.assertIsNone(_indexed_context({"indices":[1], "prefix":[first.replace('"a"', '"z"')]}, records, limits))

    def test_context_parts_preserve_order_empty_summary_and_path_text(self):
        limits = {"items":1, "chars":200, "previous":3}
        parts = ["request ", "", "경로 a", "next"]
        with patch("support.native_memory.store_profile", return_value=None) as store:
            self.assertIsNone(NativeMemoryContext.store_lines(
                Path("."), "task", date.today(), *parts[:2], parts[2:], limits))
            self.assertEqual(parts, store.call_args.kwargs["context"])
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value=None) as probe:
            result = NativeMemoryContext.render("task", date.today(), [row()],
                *parts[:2], [Path(parts[2]), parts[3]], limits)
            self.assertEqual((None, True), result)
            self.assertEqual(parts, probe.call_args.args[2]["context"])

    def test_indexed_parent_rows_are_bounded_and_reuse_original_objects(self):
        from support.native_memory_context import _indexed_context
        records = [row("old", body="first"), row("now", replaces="old"), row("old", body="last")]
        limits = {"items":3, "chars":1200, "previous":160}
        packet = {"indices":[1], "parents":{"old":2}}
        projected = _indexed_context(packet, records, limits)
        self.assertIs(projected["parents"][0], records[2])
        for parents in ({}, {"old":True}, {"old":1}, {"old":3}, {"other":0}, None):
            self.assertIsNone(_indexed_context(dict(packet, parents=parents), records, limits))
        self.assertNotIn("parents", _indexed_context({"indices":[1]}, records, limits))

    def test_mixed_source_recall_uses_only_projected_predecessors(self):
        records = [row("old", body="first"), row("now", replaces="old",
                   source_files=[{"path":"a","blob":"a"*40}]), row("old", body="last")]
        packet = {"indices":[1], "parents":{"old":2}}
        with patch.object(NativeProbe, "available", return_value=True), \
             patch.object(NativeProbe, "request", return_value=packet) as probe, \
             patch.object(source, "_source_blob", return_value="a"*40), \
             patch("support.native_memory_status.NativeMemoryStatus.evaluate", return_value=None), \
             patch.object(source, "_recall_lines_reference", wraps=source._recall_lines_reference) as render:
            lines = source.recall_lines(Path("."), "task", records=records)
            self.assertTrue(probe.call_args.args[2]["parents"])
            self.assertEqual([records[2]], render.call_args.kwargs["records"])
            self.assertEqual("last", json.loads(lines[1][2:])["previously"])

    def test_mixed_prefix_only_checks_workspace_at_exact_fit(self):
        records = [row("a", body="😀"), row("b", body="x"*80, source_files=[{"path":"a"}]),
                   row("c", body="end")]
        size = sum(len(json.dumps({k:r[k] for k in ("id","body","source","review_on")},
                                  ensure_ascii=False)) for r in records[:2])
        for budget, expected in ((size, ["a","b"]), (size-1, ["a","c"])):
            with patch.object(source, "MAX_RECALL_CHARS", budget), patch.object(
                    source, "_source_status", return_value={}) as status:
                lines = source._recall_lines_reference(Path("."), "task", records=records,
                                                       _selected=records)
                self.assertEqual(expected, [json.loads(line[2:])["id"] for line in lines[1:]])
                self.assertEqual(expected, [call.args[1]["id"] for call in status.call_args_list])

    def test_filtered_suffix_keeps_the_original_predecessor(self):
        records = [row("a", source_files=[{"path":"a","blob":"a"*40}]),
                   row("b", body="x"*1500), row("c", replaces="b")]
        with patch.object(source, "MAX_RECALL_CHARS", 1200), patch.object(
                source, "_source_status", return_value={}) as status:
            full = source._recall_lines_reference(Path("."), "task", records=records,
                                                  _selected=records)
            self.assertEqual(2, status.call_count)
            filtered = source._recall_lines_reference(Path("."), "task", records=records,
                                                      _selected=[records[0], records[2]])
            self.assertEqual(full, filtered)
            self.assertTrue(json.loads(filtered[-1][2:])["previously"].endswith("…"))

    def test_store_predecessors_are_bounded_and_belong_to_selected_rows(self):
        limits = {"items": 1, "chars": 200, "previous": 3}
        packet = {"selected": [row(replaces="old")], "previous": {"old": "한글…"}}
        with patch("support.native_memory.store_profile", return_value=packet):
            def render():
                return NativeMemoryContext.store_lines(Path("."), "task", date.today(), "", "", (), limits)

            self.assertEqual(render(), packet)
            for previous in ({"old": "한글본문"}, {"other": "abc"}, {"old": "", "other": ""}):
                packet["previous"] = previous
                self.assertIsNone(render())
            packet["previous"] = {}
            self.assertEqual(render(), packet)

    def test_plain_lines_must_match_the_canonical_record_profile(self):
        record = row()
        fields = {key: record[key] for key in ("id", "body", "source", "review_on")}
        line = "- " + json.dumps(fields, ensure_ascii=False)
        limits = {"items": 1, "chars": 200, "previous": 3}
        with patch.object(NativeProbe, "available", return_value=True), \
             patch.object(NativeProbe, "request") as probe:
            for candidate in (line, "- {bad}", "- {}", line.replace('"a"', '"other"'),
                              line[:-1] + ', "previously": "long"}',
                              line[:-1] + ', "id": "a"}', line.replace(": ", ":")):
                with self.subTest(candidate=candidate):
                    probe.return_value = {"lines": [candidate]}
                    actual = NativeMemoryContext.render(
                        "task", date(2026, 1, 1), [record], "", "", [], limits)
                    self.assertEqual(([line] if candidate == line else None, True), actual)


class NativeMemoryContextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(prefix="native-memory-context-")
        cls.addClassCleanup(temporary.cleanup)
        cls.base = Path(temporary.name).resolve()
        home = cls.base / "home"
        home.mkdir()
        cls.project = cls.base / "project space 한글"
        cls.project.mkdir()
        with patch.dict(os.environ,environment(cls.base),clear=True):
            install(home)
        cls.entry = home / ".moru/bin/moru-hook"
        if not cls.entry.with_name("moru-hook-native").is_file():
            raise AssertionError("source-matching debug fixture missing")
        if (cls.project / ".git").exists():
            raise AssertionError("pure context fixture unexpectedly has Git state")
        empty = cls.base / "empty"
        empty.mkdir()
        cls.env = {**environment(cls.base), "PATH":str(empty)}

    def reference(self, rows, **kwargs):
        with patch.dict(os.environ, {**self.env,"MORU_LAUNCHER_BACKEND":"python"}, clear=True):
            return source._recall_lines_reference(self.project,"task",records=rows,**kwargs)

    def actual(self, rows, **kwargs):
        with patch.dict(os.environ,self.env,clear=True):
            return source.recall_lines(self.project,"task",records=rows,**kwargs)

    def test_context_bundle_projection_matches_python_without_an_interpreter(self):
        import subprocess

        with tempfile.TemporaryDirectory(dir=self.project) as directory:
            root = Path(directory)
            local = root / ".moru"
            local.mkdir()
            plan = {"workers": [
                {"id": "other", "contract": 10**30},
                {"id": "-", "owned_scope": [{"ready": True}, " ", False, None, "extra"],
                 "contract": {"z": [-0.0, 1.0, 1e-7, 2**64 - 1], "a": "한글"}},
            ]}
            (local / "agent-delegation-plan.json").write_text(json.dumps(plan))
            (local / "project-memory.json").write_text(json.dumps([
                {"id": 10**30, "summary": "extra"},
                {"id": 1, "summary": False, "lesson": ["한국어", None], "applies_when": {"ready": True}},
                {"id": 2, "summary": "false"},
            ]))
            cmd = [str(self.entry), "context-bundle", "--pro", ".", "--re=a", "--re=a", "--w", "-"]
            env = {**environment(self.base), "MORU_LAUNCHER_BACKEND": "python"}
            for extra in ([], ["--q", "-.5"]):
                expected = subprocess.run(cmd + extra, cwd=root, env=env, capture_output=True, timeout=8, check=True)
                actual = subprocess.run(cmd + extra, cwd=root, env=self.env, capture_output=True, timeout=8)
                self.assertEqual((0, expected.stdout, b""), (actual.returncode, actual.stdout, actual.stderr))
                rows = json.loads(actual.stdout)["project_memory"]
                self.assertEqual([] if extra else [1, 2], [row["id"] for row in rows])

    def test_native_selection_projection_budget_use_one_request_without_python_replay(self):
        rows = [row("a", body="first"), row("b", body="second", applies_when="when", not_when="unless")]
        expected = self.reference(rows)
        codes = {getattr(source,name).__code__:name for name in ("_recall","_previously","_source_status")}
        calls = []
        def observe(frame,event,value):
            if event == "call" and frame.f_code in codes:
                calls.append(codes[frame.f_code])
        previous = sys.getprofile()
        with patch.object(source,"_recall_lines_reference",side_effect=AssertionError("Python replay")), \
             patch.object(NativeProbe,"request",wraps=NativeProbe.request) as requested:
            try:
                sys.setprofile(observe)
                actual = self.actual(rows)
            finally:
                sys.setprofile(previous)
        self.assertEqual(expected,actual)
        self.assertEqual([],calls)
        self.assertEqual(1,requested.call_count)
        self.assertEqual("recall-context",requested.call_args.args[1])

    def test_unicode_json_spacing_escape_and_exact_character_budget_match_reference(self):
        texts = ["한글😀", "quotes\" slash\\\n\t", "\u007f\u0085\u2028", "é e\u0301", "", "\0"]
        for text in texts:
            rows = [row("a",body="x"*2000),row("b",body=text),row("c",body=text)]
            fields = {k:rows[1][k] for k in ("id","body","source","review_on")}
            size = len(json.dumps(fields,ensure_ascii=False))
            for budget in (size-1,size,2*size):
                with self.subTest(text=repr(text),budget=budget), patch.object(source,"MAX_RECALL_CHARS",budget):
                    expected = self.reference(rows)
                    with patch.object(source,"_recall_lines_reference",side_effect=AssertionError("Python replay")):
                        self.assertEqual(expected,self.actual(rows))

    def test_previous_body_uses_last_duplicate_and_unicode_scalar_truncation(self):
        rows = [row("old",body="first",status="retired"),
                row("old",body="😀😀😀😀",status="retired"),row("new",replaces="old")]
        for limit in (1,3,160):
            with patch.object(source,"MAX_PREVIOUS_CHARS",limit):
                expected = self.reference(rows)
                with patch.object(source,"_recall_lines_reference",side_effect=AssertionError("Python replay")):
                    self.assertEqual(expected,self.actual(rows))
        rows = [row("",body="empty predecessor",status="retired"),row("new",applies_when="")]
        self.assertEqual(self.reference(rows),self.actual(rows))

    def test_seeded_status_scope_replacement_order_and_context_match(self):
        rng = random.Random(61115)
        for _ in range(8):
            rows = [row(str(i%7),body=rng.choice(["프로필에서는", "src/queue.py", "unrelated", ""]),
                status=rng.choice(["active","pending","approved","retired"]),
                scope=rng.choice(["all","task","review"]),replaces=rng.choice([None,"old",""]),
                review_on=rng.choice(["0001-01-01","9999-12-31"])) for i in range(24)]
            for kwargs in ({},{"request":"프로필"},{"target_paths":(Path("src/queue.py"),)}):
                expected = self.reference(rows,**kwargs)
                with patch.object(source,"_recall_lines_reference",side_effect=AssertionError("Python replay")):
                    self.assertEqual(expected,self.actual(rows,**kwargs))

    def test_declined_or_malformed_packet_uses_reference_without_second_ranking_request(self):
        rows = [row("a"),row("b")]
        expected = self.reference(rows)
        for packet in (None,{}, {"items":None}, {"items":[{}]},
                       {"items":[{"id":"unknown","body":"x","source":"y","review_on":"2099-01-01"}]},
                       {"items":[{"id":"a","body":True,"source":"y","review_on":"2099-01-01"}]}):
            with self.subTest(packet=packet), patch.object(NativeProbe,"request",return_value=packet) as requested:
                self.assertEqual(expected,self.actual(rows))
                self.assertEqual(1,requested.call_count)
                self.assertEqual("recall-context",requested.call_args.args[1])

    def test_source_backed_records_keep_existing_ranking_cache_and_warning_order(self):
        files = [{"path":"a","blob":"old"},{"path":"b","blob":"old"},{"path":"a","blob":"new"}]
        rows = [row("a",source_files=files),row("b",source_files=files)]
        with patch.object(NativeMemoryStatus,"evaluate",return_value=None), \
             patch.object(source,"_source_blob",side_effect=lambda project,path: "new" if path=="a" else "") as blob:
            expected = self.reference(rows)
            blob.reset_mock()
            with patch.object(NativeProbe,"request",wraps=NativeProbe.request) as requested:
                self.assertEqual(expected,self.actual(rows))
                self.assertEqual(["recall"],[c.args[1] for c in requested.call_args_list])
            self.assertEqual(2,blob.call_count)
        self.assertEqual(["a","b"],json.loads(expected[1][2:])["unverified_sources"])

    def test_fully_cached_sources_never_start_a_process_and_preserve_duplicate_statuses(self):
        files = [{"path":"a","blob":"old"},{"path":"b","blob":"old"},{"path":"a","blob":"old"}]
        with patch.object(NativeProbe,"request",side_effect=AssertionError("cached RPC")), \
             patch.object(source,"_source_blob",side_effect=AssertionError("cached hash")):
            actual = source._source_status(self.project,{"source_files":files},{"a":"new","b":""})
        self.assertEqual("changed",actual["source_status"])
        self.assertEqual(["a","b","a"],actual["unverified_sources"])

    def test_source_backed_oversize_is_skipped_before_any_hashing(self):
        rows = [row("a",body="x"*2000,source_files=[{"path":"never","blob":"old"}]),row("b")]
        with patch.object(source,"_source_blob",side_effect=AssertionError("oversize hash")), \
             patch.object(NativeMemoryStatus,"evaluate",side_effect=AssertionError("oversize status")):
            self.assertEqual(self.reference(rows),self.actual(rows))

    def test_custom_projection_json_and_in_place_code_bindings_keep_original_callbacks(self):
        rows = [row("a")]
        with patch.object(source,"_previously",return_value={"previously":"custom"}), \
             patch.object(NativeMemoryContext,"render",side_effect=AssertionError("custom bypass")):
            self.assertEqual(self.reference(rows),self.actual(rows))
        original = source.json.dumps
        with patch.object(source.json,"dumps",wraps=original), \
             patch.object(NativeMemoryContext,"render",side_effect=AssertionError("encoder bypass")):
            self.assertEqual(self.reference(rows),self.actual(rows))
        original_code = source._recall.__code__
        def altered(*args,**kwargs):
            return []
        try:
            source._recall.__code__ = altered.__code__
            with patch.object(NativeMemoryContext,"render",side_effect=AssertionError("code bypass")):
                self.assertEqual(self.reference(rows),self.actual(rows))
        finally:
            source._recall.__code__ = original_code

    def test_encoder_method_separator_and_keyword_default_overrides_keep_reference(self):
        rows = [row("a"),row("b")]
        original_encode = source.json.JSONEncoder.encode
        def compact(encoder,value):
            return original_encode(encoder,value).replace(", ",",")
        for name,value in (("encode",compact),("item_separator",",")):
            with patch.object(source.json.JSONEncoder,name,value), \
                 patch.object(NativeMemoryContext,"render",side_effect=AssertionError("encoder bypass")):
                self.assertEqual(self.reference(rows),self.actual(rows))
        keywords = dict(source.json.dumps.__kwdefaults__)
        try:
            source.json.dumps.__kwdefaults__["separators"] = (",",":")
            with patch.object(NativeMemoryContext,"render",side_effect=AssertionError("defaults bypass")):
                self.assertEqual(self.reference(rows),self.actual(rows))
        finally:
            source.json.dumps.__kwdefaults__.clear()
            source.json.dumps.__kwdefaults__.update(keywords)

    def test_preimport_wrapped_json_binding_loads_and_keeps_reference(self):
        original = source.json.dumps
        with patch.object(source.json,"dumps",functools.partial(original,sort_keys=True)):
            spec = importlib.util.spec_from_file_location("memory_context_custom_json",source.__file__)
            custom = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(custom)
            rows = [row("a")]
            with patch.dict(os.environ,{**self.env,"MORU_LAUNCHER_BACKEND":"python"},clear=True):
                expected = custom._recall_lines_reference(self.project,"task",records=rows)
            with patch.dict(os.environ,self.env,clear=True), \
                 patch.object(NativeMemoryContext,"render",side_effect=AssertionError("preimport bypass")):
                self.assertEqual(expected,custom.recall_lines(self.project,"task",records=rows))

    def test_opaque_metadata_malformed_records_and_surrogates_keep_reference_values_or_errors(self):
        cases = ([row("a",opaque=object())],[row("a",body="A\ud800B")],[{}],
                 [row("a",review_on="invalid")],[row("a",not_when=[])])
        for rows in cases:
            try:
                expected = self.reference(rows)
            except Exception as error:
                with self.assertRaises(type(error)) as actual:
                    self.actual(rows)
                self.assertEqual(error.args,actual.exception.args)
            else:
                self.assertEqual(expected,self.actual(rows))
        with patch.dict(os.environ,self.env,clear=True):
            with self.assertRaises(KeyError):
                source.recall_lines(self.project,"!",records=[{}])

    def test_empty_zero_and_unsupported_budgets_preserve_reference_behavior(self):
        with patch.object(NativeProbe,"request",side_effect=AssertionError("empty RPC")):
            self.assertEqual([],self.actual([]))
        rows = [row("a",replaces="old"),row("old",status="retired")]
        for name,value in (("MAX_RECALL_ITEMS",0),("MAX_RECALL_CHARS",0),
                           ("MAX_RECALL_CHARS",-1),("MAX_PREVIOUS_CHARS",0)):
            with patch.object(source,name,value):
                self.assertEqual(self.reference(rows),self.actual(rows))

    def test_native_wiring_negative_control_detects_python_replay(self):
        rows = [row("a")]
        expected = self.reference(rows)
        with patch.object(source,"_recall_lines_reference",side_effect=AssertionError("Python replay")):
            self.assertEqual(expected,self.actual(rows))
            with patch.object(NativeMemoryContext,"render",return_value=(None,True)):
                with self.assertRaisesRegex(AssertionError,"Python replay"):
                    self.actual(rows)
