"""Observe exact consolidation groups, source normalization and report authority."""
import io
import json
import os
from pathlib import Path
import random
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date
from unittest.mock import patch

import agent_project_memory as memory
import agent_project_memory_consolidate as source
from native_pretool_support import environment, prepare
from support.native_memory_consolidation import NativeMemoryConsolidation


class ConsolidationReportGroupsTests(unittest.TestCase):
    def test_dense_targets_keep_report_and_direct_replacement_spaces_distinct(self):
        from support.native_probe_transport import NativeProbe

        count = 68000
        rows = [dict(self.records()[0], id=f"{i:016x}", review_on="2026-12-22",
                     replaces=f"{i-1:016x}" if i else None) for i in reversed(range(count))]
        forward = {"first":0, "last":count-1}
        backward = {"first":count-1, "last":0}
        review = {"first":count, "last":1}
        old = [[i,[i+1]] for i in range(count-1)]

        def receive(columns):
            wire = json.dumps({"schema_version":1,"result":{"positions":columns}}, separators=(",",":"))
            return NativeProbe._result(wire.encode())

        self.assertIsNone(receive([review,review,[],[forward],[forward],old]))
        for direct in (False, True):
            if direct:
                targets = [None, *range(count-1)]
                columns = [[backward], [backward]]
            else:
                targets = [*range(1,count), None]
                columns = [review, review, [], [forward], [forward]]
            reply = receive([*columns, {"targets":targets, "count":count-1}])
            self.assertIsNotNone(reply)
            with patch.object(NativeProbe, "available", return_value=True), \
                 patch.object(NativeProbe, "request", return_value=reply) as probe:
                if direct:
                    (groups, replacements), attempted = NativeMemoryConsolidation.report_relations(rows)
                else:
                    result, attempted = NativeMemoryConsolidation.report_plan(
                        [{"status":"retired"}, *rows], date(2026,12,22), 14, memory.RECALLABLE_STATUSES)
                    selected, (groups, replacements) = result
                    self.assertEqual((rows[::-1], rows[::-1], []), selected)
            self.assertTrue(attempted)
            probe.assert_called_once()
            self.assertLessEqual(len(json.dumps(probe.call_args.args[2])), 1024*1024)
            self.assertEqual(([rows[::-1]], [rows[::-1]]), groups)
            order = range(1,count) if direct else range(count-1,0,-1)
            self.assertEqual([(rows[i], [rows[i-1]["id"]]) for i in order], replacements)

    def test_dense_target_gaps_forks_and_malformed_replies(self):
        from support.native_probe_transport import NativeProbe

        rows = [dict(self.records()[0], id=f"{i:016x}", body="문"*500,
                     replaces=f"{1:016x}" if i in (2,4) else None) for i in range(400)]
        group = [{"first":0, "last":len(rows)-1}]
        gaps = [None]*(len(rows)-2)
        good = {"targets":[None,[2,4]]+gaps, "count":1}
        for values in (good, dict(good, count=0), dict(good, extra=True), dict(good, count=True),
                       dict(good, targets=good["targets"][:-1]), dict(good, targets=None),
                       *(dict(good, targets=[None,value]+gaps)
                         for value in (False, None, [2], [], [4,2], [2,6], [2,True], 99))):
            with patch.object(NativeProbe, "available", return_value=True), \
                 patch.object(NativeProbe, "request", return_value={"positions":[group,group,values]}) as probe:
                result, attempted = NativeMemoryConsolidation.report_relations(rows)
            self.assertTrue(attempted)
            probe.assert_called_once()
            expected = (([rows],[rows]), [(rows[1],[rows[2]["id"],rows[4]["id"]])])
            self.assertEqual(expected if values is good else None, result)

    def test_standalone_groups_share_metadata_without_coding_distinct_ids(self):
        import base64
        from support import native_memory_consolidation as owner

        # Even the narrowest one-slot-per-row shared-source packet overflows.
        count = 68000
        rows = [dict(id=f"{i:016x}", scope="task" if i%2 else "all", body="retry",
                     source="Docs!" if i%2 else "docs") for i in reversed(range(count))]
        rows[0]["replaces"] = rows[-1]["id"]
        order = list(reversed(range(count)))
        group = [order]
        report = {"duplicates":group, "shared_sources":group}
        findings = [{"index":count-1, "replacements":[0]}]
        with patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner, "_encode_ordered_ids", side_effect=AssertionError("Python ID sort")), \
             patch.object(owner.NativeProbe, "request") as probe:
            for mode in ("duplicate-groups", "shared-source-groups", "report", "relations"):
                if mode == "relations":
                    probe.return_value = dict(report, findings=findings)
                    (groups, links), attempted = NativeMemoryConsolidation.report_relations(rows)
                    self.assertEqual([(rows[-1],[rows[0]["id"]])], links)
                elif mode == "report":
                    probe.return_value = report
                    groups, attempted = NativeMemoryConsolidation.report_groups(rows)
                else:
                    probe.return_value = {"groups":group}
                    bucket, attempted = NativeMemoryConsolidation.raw_groups(mode, rows)
                    groups = (bucket,)
                self.assertTrue(attempted)
                for bucket in groups:
                    self.assertEqual(list(map(id, reversed(rows))), list(map(id, bucket[0])))
                probe.assert_called_once()
                packet = probe.call_args.args[2]
                self.assertLess(len(json.dumps(packet)), 1024*1024)
                self.assertLess(len(json.dumps(probe.return_value, separators=(",",":"))), 1024*1024-64)
                fields = packet["id_bytes"]
                self.assertEqual([] if mode == "shared-source-groups" else ["task","all"], fields["scopes"])
                data = fields["group_rows"]
                self.assertEqual(bytes([0,1])*(count//2), base64.b64decode(data["slots"]+"=="))
                raw = b"".join(i.to_bytes(8,"big") for i in order)
                if mode == "relations":
                    expected = b"\x01"+raw[:8]+bytes(8)+b"".join(
                        b"\0"+i.to_bytes(8,"big") for i in order[1:])
                    self.assertEqual(expected, base64.b64decode(data["ids"]+"=="))
                else:
                    self.assertEqual(raw, base64.b64decode(data["ids"]["unlinked"]+"=="))
                probe.reset_mock()
            probe.return_value = dict(report, findings=[{"index":count-1,"replacements":[1]}])
            self.assertEqual((None, True), NativeMemoryConsolidation.report_relations(rows))

    def test_overflow_positions_preserve_dates_groups_and_every_replacement(self):
        from support.native_probe_transport import NativeProbe

        count = 22000
        rows = [dict(self.records()[0], id=f"{i:016x}", review_on="2026-12-22",
                     replaces=f"{i-1:016x}" if i else None) for i in reversed(range(count))]
        rows.insert(0, {"status":"retired"})
        original = list(range(count, 0, -1))
        live = list(range(count))
        links = [[i, [i+1]] for i in live[:-1]]
        plain = {"review":{"live":original, "expired":original, "expiring":[]},
                 "relations":{"duplicates":[live], "shared_sources":[live],
                              "findings":[{"index":i, "replacements":r} for i, r in links]}}
        backwards = {"first":count, "last":1}
        forward = {"first":0, "last":count-1}
        compact = {"positions":[backwards, backwards, [], [forward], [forward], links]}

        def receive(reply):
            wire = json.dumps({"schema_version":1, "result":reply}, separators=(",", ":"))
            return NativeProbe._result(wire.encode())

        self.assertIsNone(receive(plain))
        reply = receive(compact)
        self.assertIsNotNone(reply)
        with patch.object(NativeProbe, "available", return_value=True), \
             patch.object(NativeProbe, "request", return_value=reply) as probe:
            result, attempted = NativeMemoryConsolidation.report_plan(
                rows, date(2026,12,22), 14, memory.RECALLABLE_STATUSES, render_dates=True)
        self.assertTrue(attempted)
        probe.assert_called_once()
        packet = probe.call_args.args[2]
        self.assertIn("texts", packet)
        self.assertLessEqual(len(json.dumps(packet)), 1024*1024)
        self.assertIsNotNone(result)
        selected, (groups, replacements), entries = result
        self.assertEqual((rows[:0:-1], rows[:0:-1], []), selected)
        self.assertEqual(([selected[0]], [selected[0]]), groups)
        self.assertEqual([(rows[i], [rows[i-1]["id"]]) for i in original[:-1]], replacements)
        self.assertEqual({}, entries)

    def test_position_errors_replay_the_original_report_once_without_partial_results(self):
        from support.native_probe_transport import NativeProbe

        rows = [dict(self.records()[0], id=str(i), body="a"*140000) for i in reversed(range(8))]
        rows[0]["replaces"] = "0"
        rows[1].update(review_on="2026-12-21", applies_when="only here")
        today = date(2026,12,22)
        with patch.object(NativeProbe, "available", return_value=False), \
             patch.object(NativeProbe, "request", return_value=None):
            expected = source.findings(rows, 0, today=today)
        group = {"first":0, "last":7}
        good = [{"first":7, "last":0}, [1], [], [group], [group], [[0, [7]]]]
        original = source._report_inputs

        def observe(*args):
            result = original(*args)
            self.assertIs(result[2], positions is not good)
            return result

        for positions in (good, good[:-1], None, [{"first":7, "last":True}, *good[1:]],
                          [{"first":10**30, "last":0}, *good[1:]], [*good[:3], [group]*2, *good[4:]],
                          [*good[:4], [dict(group, extra=0)], good[5]],
                          [*good[:5], [[0, [6]]]], [*good[:5], [[0]]]):
            with self.subTest(positions=positions), patch.object(source, "_report_inputs", side_effect=observe), \
                 patch.object(NativeProbe, "available", return_value=True), \
                 patch.object(NativeProbe, "request", return_value={"positions":positions}) as probe:
                self.assertEqual(expected, source.findings(rows, 0, today=today))
                probe.assert_called_once()

    def test_report_runs_keep_earlier_targets_status_gaps_and_both_index_spaces(self):
        import base64
        from support import native_memory_consolidation as owner

        count = 40000
        base = self.records()[0]
        rows = [dict(base, id=f"{i:016x}", replaces="0"*16) for i in reversed(range(count))]
        rows[-1].pop("replaces")
        rows[-1].update(status="pending", review_on="2026-12-22", applies_when="only here")
        gaps = [[0, "retired"], [13, "retired"], [count + 2, "retired"]]
        for offset, status in gaps:
            rows.insert(offset, {"status": status, "body": object()})
        live = [i for i in reversed(range(len(rows))) if "id" in rows[i]]
        positions = list(range(count))
        response = {"review":{"live":live, "expired":[live[0]], "expiring":[]},
                    "relations":{"duplicates":[positions], "shared_sources":[positions],
                                 "findings":[{"index":0, "replacements":positions[1:]}]}}
        self.assertLess(len(json.dumps(response, separators=(",", ":"))), 1024*1024-64)
        with patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner, "_encode_ordered_ids", side_effect=AssertionError("Python ID sort")), \
             patch.object(owner.NativeProbe, "request", return_value=response) as probe:
            def plan():
                return NativeMemoryConsolidation.report_plan(
                    rows, date(2026, 12, 22), 14, memory.RECALLABLE_STATUSES, render_dates=True)
            result, attempted = plan()
            self.assertTrue(attempted)
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLessEqual(len(json.dumps(packet)), 1024*1024)
            self.assertEqual([[0,0,1], [1,0,1]], packet["records"])
            column = packet["id_bytes"]
            self.assertEqual(gaps, column["inactive"])
            self.assertEqual([count-1, 1], column["active"]["runs"])
            encoded = column["active"]["ids"]["refs"]
            refs = base64.b64decode(encoded + "==")
            self.assertEqual(count * 4, len(refs))
            self.assertEqual([2] * (count-1) + [0],
                             [int.from_bytes(refs[i:i+2], "big") for i in range(2, len(refs), 4)])
            selected, relations, _ = result
            self.assertIs(rows[live[0]], selected[1][0])
            self.assertEqual("only here", selected[1][0]["applies_when"])
            self.assertEqual([rows[i]["id"] for i in live[1:]], relations[1][0][1])
            self.assertIs(rows[live[-1]], relations[0][0][0][-1])
            live[0] = 13
            self.assertEqual((None, True), plan())

    def test_large_shared_text_projects_decisions_without_rebuilding_groups(self):
        from support.native_probe_transport import NativeProbe

        today = date(2026, 12, 22)
        rows = [dict(self.records()[0], id=f"{i:016x}", body="한"*490,
                     source="Guide!", review_on="2099-01-01") for i in reversed(range(350))]
        rows[0].update(review_on="2026-12-22", replaces=rows[-1]["id"], applies_when="")
        rows[-1].update(review_on="2026-12-23", not_when="제외")
        rows.insert(1, {"status":"retired", "body":object()})
        with patch.object(NativeProbe, "available", return_value=False), \
             patch.object(NativeProbe, "request", return_value=None):
            expected = source.findings(rows, 7, today=today)

        def slots(items):
            return [{k: (0 if k == "body" else 1 if k == "source" else v)
                     for k, v in row.items() if k not in ("applies_when", "not_when")} for row in items]

        live = list(reversed(range(2, 351))) + [0]
        group = list(range(350))
        reply = {"review":{"live":live,"expired":[0],"expiring":[350]},
                 "relations":{"duplicates":[group],"shared_sources":[group],
                              "findings":[{"index":0,"replacements":[349]}]},
                 "date_entries":{k:slots(expected[k]) for k in ("expired", "expiring")},
                 "replacement_entries":slots(expected["unfinished_replacements"]),
                 "group_entries":{k:[dict(g, records=slots(g["records"])) for g in expected[k]]
                                  for k in ("duplicate_groups", "shared_source_groups")}}
        with patch.object(NativeProbe, "available", return_value=True), \
             patch.object(NativeProbe, "request", return_value=reply) as probe:
            with patch.object(source, "_ordered_group", side_effect=AssertionError("group replay")), \
                 patch.object(source, "_materialize_report_entries",
                              wraps=source._materialize_report_entries) as materialize:
                actual = source.findings(rows, 7, today=today)
                self.assertEqual(5, materialize.call_count)
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertEqual(14, packet["entry_days"])
            self.assertEqual(["한"*490, "Guide!"], packet["texts"])
            self.assertLessEqual(len(json.dumps(packet)), 1024*1024)
            self.assertEqual(json.dumps(expected), json.dumps(actual))
            self.assertEqual(0, reply["date_entries"]["expired"][0]["body"])
            for bad in (False, -1, 2, "0", 1):
                probe.reset_mock()
                reply["date_entries"]["expired"][0]["body"] = bad
                self.assertEqual(expected, source.findings(rows, 7, today=today))
                probe.assert_called_once()

    def test_pooled_report_preserves_live_order_and_zero_target_across_inactive_rows(self):
        from support import native_memory_consolidation as owner

        count = 32000
        rows = [dict(self.records()[0], id=f"{i:016x}", replaces="0"*16) for i in reversed(range(count))]
        rows[-1].pop("replaces")
        rows.insert(1, {"status":"retired"})
        live = list(reversed(range(2,count+1))) + [0]
        positions = list(range(count))
        plan = {"review":{"live":live,"expired":[],"expiring":[]},
                "relations":{"duplicates":[positions],"shared_sources":[positions],
                             "findings":[{"index":0,"replacements":positions[1:]}]}}
        with patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner, "_encode_ordered_ids", side_effect=AssertionError("ID sort")), \
             patch.object(owner.NativeProbe, "request", return_value=plan) as probe:
            result = source.findings(rows, 2, today=date(2026,12,22))
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLessEqual(len(json.dumps(packet)), 1024*1024)
            self.assertEqual({"pool","refs"}, set(packet["id_bytes"]))
            self.assertEqual("retired", packet["records"][1])
            self.assertEqual([rows[i]["id"] for i in live[1:]],
                             result["unfinished_replacements"][0]["replaced_by"])

    def test_dense_links_keep_zero_target_and_retired_position_without_id_sort(self):
        import base64
        from support import native_memory_consolidation as owner

        count = 24000
        base = self.records()[0]
        rows = [dict(base, id=f"{i:016x}", replaces="0"*16) for i in reversed(range(count))]
        rows[-1].pop("replaces")
        indices = list(reversed(range(count)))
        relations = {"duplicates":[indices], "shared_sources":[indices],
                     "findings":[{"index":count-1, "replacements":indices[1:]}]}
        with patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner, "_encode_ordered_ids", side_effect=AssertionError("Python ID sort")), \
             patch.object(owner.NativeProbe, "request", return_value=relations) as probe:
            (_, links), attempted = NativeMemoryConsolidation.report_relations(rows)
            self.assertTrue(attempted)
            self.assertIs(rows[-1], links[0][0])
            self.assertEqual([rows[i]["id"] for i in indices[1:]], links[0][1])
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLess(len(json.dumps(packet)), 1024*1024)
            self.assertEqual(["task",0,1], packet["records"][0])
            raw = base64.b64decode(packet["id_bytes"] + "==")
            self.assertEqual(b"".join(b"\x01" + i.to_bytes(8, "big") + bytes(8)
                                      for i in indices[:-1]) + bytes(9), raw)
            probe.reset_mock()
            rows.insert(1, {"status":"retired", "body":object()})
            probe.return_value = {
                "review":{"live":list(range(count,1,-1)) + [0], "expired":[], "expiring":[]},
                "relations":{**relations, "duplicates":[indices[::-1]], "shared_sources":[indices[::-1]],
                             "findings":[{"index":0, "replacements":list(range(1,count))}]}}
            result = source.findings(rows, 2, today=date(2026,12,22))
            probe.assert_called_once()
            plan = probe.call_args.args[2]
            self.assertLess(len(json.dumps(plan)), 1024*1024)
            self.assertEqual(packet["id_bytes"], plan["id_bytes"])
            self.assertEqual([[0,0,1],"retired"], plan["records"][:2])
            self.assertEqual(links[0][1], result["unfinished_replacements"][0]["replaced_by"])
            probe.return_value["relations"]["findings"][0]["replacements"] = [0]
            self.assertEqual((None, True), NativeMemoryConsolidation.report_plan(
                rows, date(2026,12,22), 2, memory.RECALLABLE_STATUSES))

    def test_profiled_report_keeps_original_ids_and_all_positions_without_python_sort(self):
        from support import native_memory_consolidation as owner

        count = 24000
        base = self.records()[0]
        rows = [dict(base, id=f"{i:016x}", review_on="2099-01-01") for i in reversed(range(count))]
        rows[0].update(replaces=rows[-1]["id"], review_on="2026-12-22")
        rows[-1].update(status="pending", review_on="2026-12-23", applies_when="only here")
        rows.insert(1, {"status":"retired", "body":object()})
        live = list(reversed(range(2, count+1))) + [0]
        positions = list(range(count))
        plan = {"review":{"live":live, "expired":[0], "expiring":[count]},
                "relations":{"duplicates":[positions], "shared_sources":[positions],
                             "findings":[{"index":0, "replacements":[count-1]}]}}
        with patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner, "_encode_ordered_ids", side_effect=AssertionError("Python ID sort")), \
             patch.object(owner.NativeProbe, "request", return_value=plan) as probe:
            result = source.findings(rows, 2, today=date(2026,12,22))
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLess(len(json.dumps(packet)), 1024*1024)
            self.assertEqual(3, len(packet["profiles"]))
            self.assertEqual([rows[0]["id"],0,rows[-1]["id"],0,1], packet["records"][0])
            self.assertEqual("retired", packet["records"][1])
            self.assertEqual(("pending","task","2026-12-23"), tuple(packet["profiles"][2]))
            self.assertEqual([r["id"] for r in reversed(rows) if "id" in r],
                             result["duplicate_groups"][0]["ids"])
            self.assertEqual(rows[0]["id"], result["expired"][0]["id"])
            self.assertEqual(rows[-1]["id"], result["expiring"][0]["id"])
            self.assertEqual("only here", result["unfinished_replacements"][0]["applies_when"])
            plan["review"]["live"][0] = 1
            probe.reset_mock()
            self.assertEqual((None, True), NativeMemoryConsolidation.report_plan(
                rows, date(2026,12,22), 2, memory.RECALLABLE_STATUSES))
            probe.assert_called_once()

    def test_dense_individual_and_combined_groups_share_exact_text_slots_before_id_coding(self):
        self.check_group_columns([26000]*3, binary=False)

    def test_unlinked_columns_preserve_original_group_ids_beyond_text_limit(self):
        self.check_group_columns([40000,45000,38000], binary=True)

    def check_group_columns(self, counts, *, binary):
        import base64
        from support import native_memory_consolidation as owner

        base = self.records()[0]
        with patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner, "_encode_ordered_ids", side_effect=AssertionError("id sort")), \
             patch.object(owner.NativeProbe, "request") as probe:
            for count, (op, cells, texts) in zip(counts, (
                ("duplicate-groups", ["task",0], ["one two"]),
                ("shared-source-groups", [0], ["Guide!"]),
                ("report", ["task",0,1], ["one two","Guide!"]),
            )):
                rows = [dict(base, id=f"{i:016x}") for i in reversed(range(count))]
                group = [list(reversed(range(count)))]
                if op == "report":
                    probe.return_value = {"duplicates":group,"shared_sources":group}
                    groups, attempted = owner.NativeMemoryConsolidation.report_groups(rows)
                    self.assertEqual(groups[0], groups[1])
                    groups = groups[0]
                else:
                    probe.return_value = {"groups":group}
                    groups, attempted = owner.NativeMemoryConsolidation.raw_groups(op, rows)
                self.assertTrue(attempted)
                self.assertEqual(list(map(id, reversed(rows))), list(map(id, groups[0])))
                probe.assert_called_once()
                packet = probe.call_args.args[2]
                self.assertLess(len(json.dumps(packet)), 1024*1024)
                self.assertEqual(texts, packet["texts"])
                if binary:
                    self.assertEqual([cells]*count, packet["records"])
                    self.assertNotIn("id_chunks", packet)
                    raw = base64.b64decode(packet["id_bytes"]["unlinked"] + "==")
                    self.assertEqual(b"".join(i.to_bytes(8, "big") for i in reversed(range(count))), raw)
                    group[0][-1] = count
                    if op == "report":
                        self.assertEqual((None, True), owner.NativeMemoryConsolidation.report_groups(rows))
                    else:
                        self.assertEqual((None, True), owner.NativeMemoryConsolidation.raw_groups(op, rows))
                else:
                    self.assertEqual([rows[0]["id"], *cells], packet["records"][0])
                probe.reset_mock()

    def test_dense_review_and_relations_keep_original_ids_and_both_index_spaces(self):
        from support import native_memory_consolidation as owner

        count = 14000
        records = [dict(self.records()[0], id=f"{i:016x}") for i in reversed(range(count))]
        records[0].update(replaces=records[-1]["id"], review_on="2026-12-22")
        records[-1].update(applies_when="only here", review_on="2026-12-23")
        descending = list(reversed(range(count)))
        positions = list(range(count))
        relations = {"duplicates":[descending], "shared_sources":[descending],
                     "findings":[{"index":count-1, "replacements":[0]}]}
        with patch.object(owner.NativeProbe, "available", return_value=True), \
             patch.object(owner, "_encode_ordered_ids", side_effect=AssertionError("id sort")), \
             patch.object(owner.NativeProbe, "request", return_value=relations) as probe:
            groups, links = owner.NativeMemoryConsolidation.report_relations(records)[0]
            self.assertIs(records[-1], groups[0][0][0])
            self.assertEqual([(records[-1], [records[0]["id"]])], links)
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLess(len(json.dumps(packet)), 1024*1024)
            self.assertEqual([records[0]["id"], "task", 0, 1, records[-1]["id"]], packet["records"][0])
            probe.reset_mock()
            records.insert(1, {"status":"retired", "body":object()})
            live = list(reversed(range(2, count+1))) + [0]
            probe.return_value = {"review":{"live":live, "expired":[0], "expiring":[count]},
                "relations":{"duplicates":[positions], "shared_sources":[positions],
                             "findings":[{"index":0, "replacements":[count-1]}]}}
            with patch.object(source, "sorted", create=True, side_effect=AssertionError("report replay")):
                result = source.findings(records, 2, today=date(2026,12,22))
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLess(len(json.dumps(packet)), 1024*1024)
            self.assertIs(packet["packed"], True)
            self.assertEqual("retired", packet["records"][1])
            self.assertEqual(["one two","Guide!"], packet["texts"])
            self.assertEqual([records[0]["id"], "task", 0, 1, records[-1]["id"], "active", "2026-12-22"],
                             packet["records"][0])
            self.assertEqual([records[i]["id"] for i in live], result["duplicate_groups"][0]["ids"])
            self.assertEqual(records[0]["id"], result["expired"][0]["id"])
            self.assertEqual(records[-1]["id"], result["expiring"][0]["id"])
            self.assertEqual("only here", result["unfinished_replacements"][0]["applies_when"])
            probe.return_value["relations"]["duplicates"] = [[0,count]]
            self.assertEqual((None, True), owner.NativeMemoryConsolidation.report_plan(
                records, date(2026,12,22), 1, memory.RECALLABLE_STATUSES))

    def test_utf8_review_uses_input_positions_for_dates_and_live_positions_for_links(self):
        import base64
        from support.native_probe_transport import NativeProbe

        records = [dict(self.records()[0], id=f"{i:04}", body=chr(0xac00+i)*480,
                        source=f"guide {i}") for i in reversed(range(380))]
        records[0].update(replaces=records[-1]["id"], review_on="2026-12-22")
        records[-1].update(review_on="2026-12-23", source=records[0]["source"])
        records.insert(1, {"status":"retired"})
        live = [i for i in reversed(range(len(records))) if i != 1]
        relation = {"duplicates":[], "shared_sources":[[0,379]],
                    "findings":[{"index":0, "replacements":[379]}]}
        review = {"live":live, "expired":[0], "expiring":[380]}
        def report():
            return source.findings(records, 2, today=date(2026,12,22))

        with patch.object(NativeProbe, "available", return_value=False):
            expected = report()
        with patch.object(NativeProbe, "available", return_value=True), \
             patch.object(NativeProbe, "request", return_value={"review":review,"relations":relation}) as probe:
            with patch.object(source, "sorted", create=True, side_effect=AssertionError("ranking replay")):
                self.assertEqual(expected, report())
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            encoded = packet["texts"]
            table = json.loads(base64.b64decode(encoded + "="*(-len(encoded)%4), validate=True))
            self.assertEqual({"status":"retired"}, packet["records"][1])
            self.assertEqual(len(table)-1, packet["records"][380]["body"])
            self.assertEqual(records[380]["body"], table[-1])
            for invalid in (dict(review, expired=[1]), dict(review, expiring=[0])):
                probe.reset_mock()
                probe.return_value = {"review":invalid,"relations":relation}
                self.assertEqual(expected, report())
                probe.assert_called_once()

    def test_distinct_unicode_slots_match_group_and_report_index_spaces(self):
        import base64
        from support.native_probe_transport import NativeProbe

        rows = [dict(self.records()[0], id=f"{i:016x}", body=chr(0xac00+i)*470 + " 😀",
                     source=f"ref {i}", not_when=f"except {i}") for i in range(400)]
        rows[1].update(body=rows[0]["body"]+"!", source="ΟΣ!  guide guide",
                       replaces=rows[0]["id"], review_on="2026-12-22")
        rows[2].update(source="ος\tGuide guide", review_on="2026-12-23")
        rows[3]["source"] = "guide ος guide"
        groups = {"duplicates":[[0,1]], "shared_sources":[[1,2]]}
        relations = dict(groups, findings=[{"index":0, "replacements":[1]}])
        plan = {"review":{"live":list(range(len(rows))), "expired":[1], "expiring":[2]},
                "relations":relations}
        sources = [dict(rows[0], id=str(i), source=chr(0xac00+i)*190) for i in range(950)]
        sources[1]["source"] = sources[0]["source"] + "!"
        for records, invoke, reply, field in (
            (rows, source._duplicate_groups, {"groups":[[0,1]]}, "body"),
            (sources, source._shared_source_groups, {"groups":[[0,1]]}, "source"),
            (rows, source._report_groups, groups, "body"),
            (rows, source._report_relations, relations, "body"),
            (rows, lambda r: source.findings(r, 1, today=date(2026,12,22)), plan, "body"),
        ):
            self.assertGreater(len(json.dumps([r[field] for r in records])), 1024*1024)
            with patch.object(NativeProbe, "available", return_value=False), \
                 patch.object(NativeProbe, "request", return_value=None):
                expected = invoke(records)
            with patch.object(NativeProbe, "available", return_value=True), \
                 patch.object(NativeProbe, "request", return_value=reply) as probe:
                with patch.object(source, "sorted", create=True, side_effect=AssertionError("replayed")):
                    self.assertEqual(expected, invoke(records))
                probe.assert_called_once()
                packet = probe.call_args.args[2]
                self.assertLess(len(json.dumps(packet)), 1024*1024)
                encoded = packet["texts"]
                texts = json.loads(base64.b64decode(encoded + "="*(-len(encoded)%4), validate=True))
                for row, sent in zip(records, packet["records"]):
                    for key in ("body", "source"):
                        if key in sent:
                            self.assertEqual(row[key], texts[sent[key]])
                probe.reset_mock()
                probe.return_value = {"groups":[[0,len(records)]]}
                self.assertEqual(expected, invoke(records))
                probe.assert_called_once()

    def test_unique_text_plan_preserves_source_order_dates_and_replacements(self):
        from support.native_probe_transport import NativeProbe

        count = 550
        body = "한글 자료 분류 확인 문서 비교 점검 버전 작업 기준 " * 15
        rows = [dict(self.records()[0], id=f"{i:016x}", body=body + str(i),
                     source="Guide!  file" if i < 2 else f"file Guide {i}",
                     not_when=f"exception {i}") for i in range(count)]
        rows[1].update(review_on="2026-12-22", replaces=rows[0]["id"], source="guide FILE")
        rows[2]["review_on"] = "2026-12-23"
        rows.reverse()
        rows.insert(0, {"status":"retired", "body":object()})
        live = list(reversed(range(1, count+1)))
        plan = {"review":{"live":live, "expired":[live[1]], "expiring":[live[2]]},
                "relations":{"duplicates":[list(range(count))], "shared_sources":[[0,1]],
                             "findings":[{"index":0, "replacements":[1]}]}}
        def report():
            return source.findings(rows, 1, today=date(2026,12,22))

        with patch.object(NativeProbe, "available", return_value=False):
            expected = report()
        self.assertEqual(1, len(expected["duplicate_groups"]))
        self.assertEqual("exception 0", expected["unfinished_replacements"][0]["not_when"])
        self.assertGreater(len(json.dumps([r["body"] for r in rows[1:]])), 1024*1024)
        with patch.object(NativeProbe, "available", return_value=True), \
             patch.object(NativeProbe, "request", return_value=plan) as probe:
            with patch.object(source, "sorted", create=True, side_effect=AssertionError("repeated sort")):
                self.assertEqual(expected, report())
            probe.assert_called_once()
            wire = json.dumps(probe.call_args.args[2])
            self.assertLess(len(wire), 1024*1024)
            packet = json.loads(wire)
            table = packet["texts"]
            self.assertEqual({"status":"retired"}, packet["records"][0])
            for row, sent in zip(rows[1:], packet["records"][1:]):
                for key in ("body", "source"):
                    refs = table["entries"][sent[key]]
                    self.assertEqual(row[key], " ".join(table["parts"][i] for i in refs))
            for invalid in (None, dict(plan, relations=dict(plan["relations"], shared_sources=[[0,count]]))):
                probe.reset_mock()
                probe.return_value = invalid
                self.assertEqual(expected, report())
                probe.assert_called_once()

    def test_oversized_offline_groups_and_relations_keep_original_index_spaces(self):
        from support.native_probe_transport import NativeProbe

        rows = [dict(self.records()[0], id=str(i) + "한"*18000, applies_when=str(i))
                for i in reversed(range(12))]
        rows[0]["replaces"] = rows[-1]["id"]
        order = sorted(range(len(rows)), key=lambda i: rows[i]["id"])
        groups = {"duplicates": [order], "shared_sources": [order]}
        relations = dict(groups, findings=[{"index": 11, "replacements": [0]}])
        positions = list(range(len(rows)))
        plan = {"review": {"live": order, "expired": [], "expiring": []},
                "relations": {"duplicates": [positions], "shared_sources": [positions],
                              "findings": [{"index": 0, "replacements": [order.index(0)]}]}}
        self.assertGreater(len(json.dumps(rows)), 1024 * 1024)
        for operation, invoke, reply in (
            ("duplicate-text-groups", source._duplicate_groups, {"groups": [order]}),
            ("shared-source-text-groups", source._shared_source_groups, {"groups": [order]}),
            ("report-text-groups", source._report_groups, groups),
            ("report-text-groups", source._report_relations, relations),
            ("report-text-groups", lambda r: source.findings(r, 1, today=date(2026, 12, 22)), plan),
        ):
            with self.subTest(operation=operation), patch.object(NativeProbe, "available", return_value=False), \
                    patch.object(NativeProbe, "request", return_value=None):
                expected = invoke(rows)
            with patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value=reply) as probe, \
                    patch("support.native_memory_consolidation._encode_ordered_ids",
                          side_effect=AssertionError("Python ID sort")), \
                    patch.object(source, "sorted", create=True, side_effect=AssertionError("group replay")):
                self.assertEqual(expected, invoke(rows))
                probe.assert_called_once()
                _, name, packet = probe.call_args.args
                self.assertEqual(operation, name)
                self.assertLess(len(json.dumps(packet)), 1024 * 1024)
                sent = packet["records"]
                chunks = packet["id_chunks"]
                decoded = ["".join(chunks[i] for i in row[0]) for row in sent]
                self.assertEqual([r["id"] for r in rows], decoded)
                self.assertEqual(order, sorted(range(len(rows)), key=decoded.__getitem__))
                if reply is plan or reply is relations:
                    self.assertEqual(sent[-1][0], sent[0][2])
                keys = {"duplicate-text-groups":("body",), "shared-source-text-groups":("source",),
                        "report-text-groups":("body","source")}[operation]
                self.assertEqual([rows[0][key] for key in keys],
                                 [packet["texts"][i] for i in sent[0][-len(keys):]])
            for bad in (None, {"groups": [[True, 0]]}):
                with patch.object(NativeProbe, "available", return_value=True), \
                        patch.object(NativeProbe, "request", return_value=bad) as probe:
                    self.assertEqual(expected, invoke(rows))
                    probe.assert_called_once()
        self.assertTrue(rows[-1]["id"].endswith("한"*18000))

    def test_group_chunk_overflow_retries_with_original_ids_and_links(self):
        from support.native_probe_transport import NativeProbe

        rows = self.records()
        rows[1]["id"] = rows[0]["replaces"] = "한" * 710000
        result = {"duplicates":[[0,1]], "shared_sources":[[0,1]],
                  "findings":[{"index":1, "replacements":[0]}]}
        with patch.object(NativeProbe, "available", return_value=True), \
             patch.object(NativeProbe, "request", return_value=result) as probe:
            (_, links), attempted = NativeMemoryConsolidation.report_relations(rows)
            self.assertTrue(attempted)
            self.assertEqual([(rows[1], ["b"])], links)
            probe.assert_called_once()
            packet = probe.call_args.args[2]
            self.assertLess(len(json.dumps(packet)), 1024*1024)
            self.assertNotIn("id_chunks", packet)
            self.assertEqual(packet["records"][1]["id"], packet["records"][0]["replaces"])

    def test_oversized_input_shares_text_without_regrouping_or_dropping_conditions(self):
        from support.native_probe_transport import NativeProbe

        count = 350
        rows = [dict(self.records()[0], id=f"{i:016x}", body="한"*490,
                     review_on="2026-11-16", applies_when=f"local {i}") for i in range(count)]
        rows[-1]["replaces"] = rows[0]["id"]
        rows.reverse()
        rows.insert(1, {"status": "retired", "body": object()})
        today = date(2026, 11, 16)
        with patch.object(NativeProbe, "available", return_value=False), \
             patch.object(NativeProbe, "request", return_value=None):
            expected = source.findings(rows, 2, today=today)
        live = [i for i in reversed(range(len(rows))) if i != 1]
        positions = list(range(count))
        reply = {"review": {"live": live, "expired": live, "expiring": []},
                 "relations": {"duplicates": [positions], "shared_sources": [positions],
                               "findings": [{"index": 0, "replacements": [count-1]}]}}
        with patch.object(NativeProbe, "available", return_value=True), \
             patch.object(NativeProbe, "request", return_value=reply) as probe, \
             patch.object(source, "sorted", create=True, side_effect=AssertionError("repeated sort")):
            actual = source.findings(rows, 2, today=today)
            probe.assert_called_once()
        self.assertEqual(expected, actual)
        packet = probe.call_args.args[2]
        self.assertEqual(["한"*490, "Guide!"], packet["texts"])
        # The repeated text fits on its own, the complete rows do not.
        self.assertLess(len(json.dumps(["한"*490]*count)), 1024*1024)
        self.assertGreater(len(json.dumps([row for row in rows if "id" in row])), 1024*1024)
        self.assertLess(len(json.dumps(packet)), 1024*1024)
        self.assertNotIn("assemble", packet)
        self.assertNotIn("render_days", packet["review"])
        self.assertEqual({"status": "retired"}, packet["records"][1])
        self.assertEqual(rows[-1]["id"], packet["records"][0]["replaces"])
        self.assertEqual((0, 1), tuple(packet["records"][0][key] for key in ("body", "source")))
        self.assertNotIn("applies_when", packet["records"][0])
        self.assertEqual("local 0", rows[-1]["applies_when"])
        for bad in (None, dict(reply, report={}),
                    dict(reply, relations=dict(reply["relations"], duplicates=[[0, count]]))):
            with patch.object(NativeProbe, "available", return_value=True), \
                 patch.object(NativeProbe, "request", return_value=bad) as probe:
                self.assertEqual(expected, source.findings(rows, 2, today=today))
                probe.assert_called_once()

    def test_oversized_report_reuses_compact_decisions_without_repeating_grouping(self):
        from support.native_probe_transport import NativeProbe

        rows = [dict(self.records()[0], id=f"{i:016x}", body="한"*490, review_on="2026-11-16",
                     applies_when="use here") for i in range(260)]
        rows[-1]["replaces"] = rows[0]["id"]
        rows.reverse()
        today = date(2026, 11, 16)
        with patch.object(NativeProbe, "available", return_value=False), patch.object(
                NativeProbe, "request", return_value=None):
            expected = source.findings(rows, 2, today=today)
        positions = list(range(len(rows)))
        packet = {"review":{"live":positions[::-1], "expired":positions[::-1], "expiring":[]},
                  "relations":{"duplicates":[positions], "shared_sources":[positions],
                               "findings":[{"index":0, "replacements":[len(rows)-1]}]}}

        def decode(result):
            return NativeProbe._result(json.dumps({"schema_version":1, "result":result},
                                                   separators=(",", ":"), ensure_ascii=False).encode())

        report = {key:value for key, value in expected.items() if key != "unreadable"}
        self.assertIsNone(decode(dict(packet, report=report)))
        with patch.object(NativeProbe, "available", return_value=True), \
             patch.object(NativeProbe, "request", return_value=decode(packet)) as probe, \
             patch.object(source, "sorted", create=True, side_effect=AssertionError("repeated grouping")):
            self.assertEqual(expected, source.findings(rows, 2, today=today))
            probe.assert_called_once()
            payload = probe.call_args.args[2]
            self.assertTrue(payload["assemble"])
            self.assertLess(len(json.dumps(payload).encode()), 1024 * 1024)

        linked = dict(report)
        for key in ("duplicate_groups", "shared_source_groups"):
            linked[key] = [dict(group, records=group["ids"]) for group in report[key]]
        reply = decode(dict(packet, linked_report=linked))
        self.assertIsNotNone(reply)
        with patch.object(NativeProbe, "available", return_value=True), \
             patch.object(NativeProbe, "request", return_value=reply) as probe, \
             patch.object(source, "_report_date_entries", side_effect=AssertionError("report replay")):
            actual = source.findings(rows, 2, today=today)
            probe.assert_called_once()
        self.assertEqual(expected, actual)
        first = actual["duplicate_groups"][0]["records"][0]
        first["body"] = "changed"
        self.assertEqual(rows[-1]["body"], actual["expired"][0]["body"])
        self.assertEqual(rows[-1]["body"], actual["shared_source_groups"][0]["records"][0]["body"])

    def test_preloaded_links_decline_bad_members_and_mismatched_text(self):
        from support.native_probe_transport import NativeProbe

        rows = self.records()
        rows[1]["review_on"] = "2026-11-16"
        today = date(2026, 11, 16)
        with patch.object(NativeProbe, "available", return_value=False), \
             patch.object(NativeProbe, "request", return_value=None):
            expected = source.findings(rows, 2, today=today)
        packet = {"review":{"live":[1,0],"expired":[1],"expiring":[]},
                  "relations":{"duplicates":[[0,1]],"shared_sources":[[0,1]],"findings":[]}}
        report = {key:value for key, value in expected.items() if key != "unreadable"}
        duplicate = report["duplicate_groups"][0]
        shared = report["shared_source_groups"][0]
        other = duplicate["records"][1]
        for members in (["a","b"], ["a","a"], [True,other], ["a",dict(other, body="wrong")]):
            linked = dict(report, duplicate_groups=[dict(duplicate, records=members)],
                          shared_source_groups=[dict(shared, records=["a","b"])])
            with self.subTest(members=members), patch.object(NativeProbe, "available", return_value=True), \
                 patch.object(NativeProbe, "request", return_value=dict(packet, linked_report=linked)) as probe:
                self.assertEqual(expected, source.findings(rows, 2, today=today))
                probe.assert_called_once()

    def test_live_indices_cover_all_active_rows_in_stable_order(self):
        from support.native_memory_review import NativeMemoryReview, NativeMemoryUpkeep
        records = self.records() + [{"id":"b", "status":"pending"}, {"id":"a", "status":"retired"}]
        statuses = source.RECALLABLE_STATUSES
        for indices in ([1,0,2], [1,0], [1,2,0], [1,3,0], [1,0,0], []):
            expected = [records[i] for i in indices] if indices == [1,0,2] else None
            packet = {"live":indices, "expired":[], "expiring":[]}
            actual = NativeMemoryReview._decode(packet, records, statuses)
            self.assertEqual(None if actual is None else actual[0], expected)
            with patch.object(NativeMemoryUpkeep, "_request", return_value={"indices":indices}):
                self.assertEqual(NativeMemoryUpkeep.live(records,statuses), expected)

    def records(self):
        return [{"id":name,"body":"one two","scope":"task","source":"Guide!",
                 "status":"active","review_on":"2099-01-01"} for name in ("b","a")]

    def test_validated_groups_use_rust_order_without_resorting(self):
        records = self.records()
        records.append(dict(records[1], applies_when="second"))
        expected = source._duplicate_groups_reference(records)
        with patch("support.native_memory_consolidation.NativeProbe.available", return_value=True), \
             patch("support.native_memory_consolidation.NativeProbe.request",
                   return_value={"groups":[[1,2,0]]}) as probe:
            with patch.object(source, "sorted", create=True, side_effect=AssertionError("resort")):
                self.assertEqual(expected, source._duplicate_groups(records))
            probe.return_value = {"groups":[[2,1,0]]}
            self.assertEqual(expected, source._duplicate_groups(records))
            probe.return_value = {"groups":[[1,2,0]]}
            with patch.object(source, "_group", return_value="custom") as custom:
                self.assertEqual(["custom"], source._duplicate_groups(records))
                custom.assert_called_once()

    def test_sparse_report_omits_retired_content_and_retains_positions(self):
        marker = object()
        rows = self.records()
        rows.insert(1, {"id":"retired", "status":"retired", "body":marker, "not_when":marker})
        with patch("support.native_memory_consolidation.NativeProbe.available", return_value=False):
            expected = source.findings(rows, 0, today=date(2026,11,16))
        packet = {"review":{"live":[2,0],"expired":[],"expiring":[]},
                  "relations":{"duplicates":[[0,1]],"shared_sources":[[0,1]],"findings":[]}}
        with patch("support.native_memory_consolidation.NativeProbe.available", return_value=True), \
             patch("support.native_memory_consolidation.NativeProbe.request", return_value=packet) as probe:
            self.assertEqual(expected, source.findings(rows, 0, today=date(2026,11,16)))
            probe.assert_called_once()
            self.assertEqual({"status":"retired"}, probe.call_args.args[2]["records"][1])
            del rows[1]["id"]
            self.assertEqual(expected, source.findings(rows, 0, today=date(2026,11,16)))
            self.assertEqual(2, probe.call_count)
            self.assertTrue(probe.call_args.args[2]["assemble"])
            packet["review"]["live"] = [1,0]
            self.assertEqual(expected, source.findings(rows, 0, today=date(2026,11,16)))
        self.assertIs(marker, rows[1]["body"])

    def test_complete_report_uses_one_request_for_dates_groups_and_relations(self):
        records = self.records()
        records[0].update(review_on="2026-11-16",replaces="a")
        marker = object()
        records[1]["applies_when"] = marker
        with patch("support.native_memory_consolidation.NativeProbe.available",return_value=False):
            expected = source.findings(records,2,today=date(2026,11,16))
        def request(flag,operation,payload):
            self.assertEqual("report-text-groups",operation,"date selection is still separate")
            self.assertEqual({"today":"2026-11-16","horizon":"2026-11-30",
                              "statuses":sorted(source.RECALLABLE_STATUSES),"render_days":14},payload["review"])
            return {"review":{"live":[1,0],"expired":[0],"expiring":[]},
                    "date_entries":{"expired":[{"id":"wrong"}],"expiring":[]},
                    "replacement_entries":[{"id":"wrong"}],
                    "group_entries":{"duplicate_groups":[],"shared_source_groups":[]},
                    "relations":{"duplicates":[[0,1]],"shared_sources":[[0,1]],
                                 "findings":[{"index":0,"replacements":[1]}]}}
        with patch("support.native_memory_consolidation.NativeProbe.available",return_value=True), \
             patch("support.native_memory_consolidation.NativeProbe.request",side_effect=request) as probe:
            actual = source.findings(records,2,today=date(2026,11,16))
        self.assertEqual(1,probe.call_count)
        self.assertEqual(expected,actual)
        self.assertEqual(list(expected),list(actual))
        self.assertIs(marker,actual["unfinished_replacements"][0]["applies_when"])

    def test_invalid_full_plan_uses_original_report_without_more_native_attempts(self):
        records = self.records()
        records[0].update(review_on="2026-11-16",replaces="a")
        with patch("support.native_memory_consolidation.NativeProbe.available",return_value=False):
            expected = source.findings(records,2,today=date(2026,11,16))
        good = {"review":{"live":[1,0],"expired":[0],"expiring":[]},
                "relations":{"duplicates":[[0,1]],"shared_sources":[[0,1]],
                             "findings":[{"index":0,"replacements":[1]}]}}
        for reply in (None,{}, {**good,"extra":True},
                      {**good,"review":{"live":[True],"expired":[],"expiring":[]}},
                      {**good,"relations":{"duplicates":[],"shared_sources":[],
                                           "findings":[{"index":3,"replacements":[0]}]}}):
            with self.subTest(reply=reply), \
                 patch("support.native_memory_consolidation.NativeProbe.available",return_value=True), \
                 patch("support.native_memory_consolidation.NativeProbe.request",return_value=reply) as probe:
                self.assertEqual(expected,source.findings(records,2,today=date(2026,11,16)))
                self.assertEqual(1,probe.call_count)
        with patch("support.native_memory_consolidation.NativeProbe.request",side_effect=AssertionError("empty transport")):
            self.assertEqual([],source.findings([],0,today=date(2026,11,16))["expired"])
            with self.assertRaises(OverflowError):source.findings([],0,today=date.max,within_days=1)

    def test_custom_projection_fields_still_run_before_group_classification(self):
        class Fields:
            def __iter__(self): raise RuntimeError("projection first")
        records = self.records()
        records[0]["review_on"] = "2026-11-16"
        def request(flag,operation,payload):
            self.assertEqual("review-findings",operation)
            return {"live":[1,0],"expired":[0],"expiring":[]}
        with patch.object(source,"_DECISION_FIELDS",Fields()), \
             patch("support.native_memory_consolidation.NativeProbe.request",side_effect=request) as probe:
            with self.assertRaisesRegex(RuntimeError,"projection first"):
                source.findings(records,0,today=date(2026,11,16))
        self.assertEqual(1,probe.call_count)

    def test_report_combines_replacements_with_groups_without_another_request(self):
        records = self.records()
        records[0]["replaces"] = "a"
        marker = object()
        records[1]["applies_when"] = marker
        with patch("support.native_memory_review.NativeMemoryReview.findings_inputs",
                   return_value=(records,[],[])):
            with patch("support.native_memory_consolidation.NativeProbe.available",return_value=False):
                expected = source.findings(records,0,today=date(2026,11,16))
            def request(flag,operation,payload):
                self.assertEqual("report-text-groups",operation)
                self.assertIs(True,payload.get("relations"),"replacement decision is still separate")
                return {"duplicates":[[1,0]],"shared_sources":[[1,0]],
                        "findings":[{"index":1,"replacements":[0]}]}
            with patch("support.native_memory_consolidation.NativeProbe.available",return_value=True), \
                 patch("support.native_memory_consolidation.NativeProbe.request",side_effect=request) as probe:
                actual = source.findings(records,0,today=date(2026,11,16))
            self.assertEqual(1,probe.call_count)
        self.assertEqual(expected,actual)
        self.assertEqual(list(expected),list(actual))
        self.assertEqual(["b"],actual["unfinished_replacements"][0]["replaced_by"])
        self.assertIs(marker,actual["unfinished_replacements"][0]["applies_when"])

    def test_invalid_relations_reply_replays_neither_native_operation(self):
        records = self.records()
        records[0]["replaces"] = "a"
        expected = {"duplicate_groups":source._duplicate_groups_reference(records),
                    "shared_source_groups":source._shared_source_groups_reference(records),
                    "unfinished_replacements":source._unfinished_replacements_reference(records)}
        for findings in (None,[{"index":True,"replacements":[0]}],
                         [{"index":0,"replacements":[0]}],
                         [{"index":1,"replacements":[1]}],
                         [{"index":1,"replacements":[1,0]}],
                         [{"index":1,"replacements":[2]}],
                         [{"index":1,"replacements":[0,0]}],
                         [{"index":1,"replacements":[0],"extra":1}]):
            reply = {"duplicates":[[1,0]],"shared_sources":[[1,0]],"findings":findings}
            with self.subTest(findings=findings), \
                 patch("support.native_memory_consolidation.NativeProbe.available",return_value=True), \
                 patch("support.native_memory_consolidation.NativeProbe.request",return_value=reply) as probe:
                self.assertEqual(expected,source._report_relations(records))
                self.assertEqual(1,probe.call_count)
        with patch("support.native_memory_consolidation.NativeProbe.request",side_effect=AssertionError("transport")):
            self.assertEqual({key:[] for key in expected},source._report_relations([]))

    def test_custom_replacement_adapter_stays_after_legacy_group_projection(self):
        records = self.records()
        def request(flag,operation,payload):
            self.assertNotIn("relations",payload)
            return {"duplicates":[[1,0]],"shared_sources":[[1,0]]}
        with patch("support.native_memory_upkeep.NativeMemoryUpkeep.replacements",
                   return_value=[(records[1],["custom"])]) as replacements, \
             patch("support.native_memory_consolidation.NativeProbe.available",return_value=True), \
             patch("support.native_memory_consolidation.NativeProbe.request",side_effect=request):
            result = source._report_relations(records)
        self.assertEqual(["custom"],result["unfinished_replacements"][0]["replaced_by"])
        replacements.assert_called_once_with(records)
        class CustomUpkeep:
            replacements = staticmethod(lambda rows:[(rows[1],["custom class"])])
        with patch("support.native_memory_upkeep.NativeMemoryUpkeep",CustomUpkeep), \
             patch("support.native_memory_consolidation.NativeProbe.available",return_value=True), \
             patch("support.native_memory_consolidation.NativeProbe.request",side_effect=request):
            result = source._report_relations(records)
        self.assertEqual(["custom class"],result["unfinished_replacements"][0]["replaced_by"])

    def test_report_uses_one_group_request_and_preserves_original_projection(self):
        records = self.records()
        marker = object()
        records[1]["applies_when"] = marker
        with patch("support.native_memory_review.NativeMemoryReview.findings_inputs",
                   return_value=(records,[],[])), \
             patch("support.native_memory_upkeep.NativeMemoryUpkeep.replacements",return_value=[]):
            with patch("support.native_memory_consolidation.NativeProbe.available",return_value=False):
                expected = source.findings(records,0,today=date(2026,11,16))
            def request(flag, operation, payload):
                self.assertEqual("report-text-groups",operation,"split group requests")
                return {"duplicates":[[1,0]],"shared_sources":[[1,0]]}
            with patch("support.native_memory_consolidation.NativeProbe.available",return_value=True), \
                 patch("support.native_memory_consolidation.NativeProbe.request",side_effect=request) as probe:
                actual = source.findings(records,0,today=date(2026,11,16))
            self.assertEqual(1,probe.call_count)
        self.assertEqual(expected,actual)
        self.assertEqual(list(expected),list(actual))
        self.assertIs(marker,actual["shared_source_groups"][0]["records"][0]["applies_when"])

    def test_invalid_combined_reply_falls_back_once_without_partial_groups(self):
        records = self.records()
        expected = source._duplicate_groups_reference(records),source._shared_source_groups_reference(records)
        for reply in (None,{}, {"duplicates":[],"shared_sources":[[0,1]]},
                      {"duplicates":[[True,0]],"shared_sources":[]},
                      {"duplicates":[[1,0]],"shared_sources":[[1,1]]},
                      {"duplicates":[[1,0]],"shared_sources":[],"extra":True}):
            with self.subTest(reply=reply), \
                 patch("support.native_memory_consolidation.NativeProbe.available",return_value=True), \
                 patch("support.native_memory_consolidation.NativeProbe.request",return_value=reply) as probe:
                self.assertEqual(expected,source._report_groups(records))
                self.assertEqual(1,probe.call_count)

    def test_empty_unavailable_and_exceptional_profiles_do_not_submit_combined_work(self):
        with patch("support.native_memory_consolidation.NativeProbe.request",
                   side_effect=AssertionError("transport")):
            self.assertEqual(([],[]),source._report_groups([]))
            with patch("support.native_memory_consolidation.NativeProbe.available",return_value=False):
                self.assertEqual((None,False),NativeMemoryConsolidation.report_groups(self.records()))
            with patch("support.native_memory_consolidation.NativeProbe.available",return_value=True):
                for records in ([{}],[{**self.records()[0],"source":None}]):
                    self.assertEqual((None,False),NativeMemoryConsolidation.report_groups(records))
                self.assertEqual((None,False),NativeMemoryConsolidation.report_groups(self.records(),0.5))

    def test_custom_report_callbacks_keep_their_order_and_output(self):
        calls = []
        with patch.object(source,"_duplicate_groups",side_effect=lambda rows:calls.append("duplicate") or [1]), \
             patch.object(source,"_shared_source_groups",side_effect=lambda rows:calls.append("source") or [2]), \
             patch("support.native_memory_consolidation.NativeProbe.request",side_effect=AssertionError("transport")):
            self.assertEqual(([1],[2]),source._report_groups(self.records()))
        self.assertEqual(["duplicate","source"],calls)


class NativeMemoryConsolidationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="native-memory-consolidation-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.entry, self.project = prepare(self.base)
        empty = self.base / "empty"
        empty.mkdir()
        self.env = {**environment(self.base), "PATH": str(empty)}

    def record(self, id, body="a b c d", scope="task", source="docs/Guide.md", **fields):
        return {"id": id, "body": body, "scope": scope, "source": source,
                "status": "active", "review_on": "2099-01-01", **fields}

    def groups(self, records, operation="duplicate", backend="auto", required=False):
        name = "_duplicate_groups" if operation == "duplicate" else "_shared_source_groups"
        with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": backend}, clear=True):
            if required:
                with patch.object(source, name + "_reference", side_effect=AssertionError("Python grouping replay")):
                    return getattr(source, name)(records)
            return getattr(source, name)(records)

    def parity(self, records, operation="duplicate"):
        expected = self.groups(records, operation, "python")
        actual = self.groups(records, operation, required=True)
        self.assertEqual(expected, actual)
        return actual

    def test_exact_threshold_and_below_are_not_greedy_similarity(self):
        records = [self.record("a"), self.record("b", "a b c d e"), self.record("c", "a b c x y")]
        self.assertEqual([["a", "b"]], [g["ids"] for g in self.parity(records)])

    def test_fused_report_matches_seeded_original_without_python_group_replay(self):
        rng = random.Random(261116)
        watched = {getattr(source,name).__code__ for name in
            ("normalize","_tokens","_jaccard","_duplicate_groups_reference","_shared_source_groups_reference",
             "_unfinished_replacements_reference","_live_records_reference","_review_buckets_reference")}
        from support.native_probe_transport import NativeProbe
        for _ in range(16):
            records = [self.record(str(rng.randrange(5)),
                " ".join(rng.sample(list("abcdef"),rng.randrange(7))),
                rng.choice(["task","review","all"]),source=rng.choice(["a","B!","b",""]),
                replaces=rng.choice([None,"","0","1","missing"]),
                status=rng.choice(["active","pending","approved","retired"]),
                review_on=rng.choice(["2026-11-15","2026-11-16","2026-11-17","2099-01-01"]))
                for _ in range(rng.randrange(1,9))]
            with patch.dict(os.environ,{**self.env,"MORU_LAUNCHER_BACKEND":"python"},clear=True):
                expected = source.findings(records,0,today=date(2026,11,16))
            replay = []
            def profile(frame,event,arg):
                if event == "call" and frame.f_code in watched: replay.append(frame.f_code.co_name)
            original = sys.getprofile()
            with patch.dict(os.environ,self.env,clear=True), \
                 patch.object(NativeProbe,"request",wraps=NativeProbe.request) as probe:
                try:
                    sys.setprofile(profile)
                    actual = source.findings(records,0,today=date(2026,11,16))
                finally: sys.setprofile(original)
            self.assertEqual(expected,actual)
            self.assertEqual([],replay)
            operations = [call.args[1] for call in probe.call_args_list]
            self.assertEqual(1,operations.count("report-text-groups"))
            self.assertFalse({"duplicate-text-groups","shared-source-text-groups"}.intersection(operations))
            self.assertNotIn("upkeep-replacements",operations)
            self.assertNotIn("review-findings",operations)
            self.assertEqual(1,len(operations))

    def test_pre_edit_projection_values_reasons_and_key_order(self):
        # Captured from the unchanged source before extracting the references.
        records = [self.record(name, source="Docs!") for name in ("b", "a")]
        projected = [{"id":name,"scope":"task","body":"a b c d","source":"Docs!",
                      "review_on":"2099-01-01"} for name in ("a", "b")]
        reasons = {"duplicate":"bodies share at least 80% of their words in overlapping scopes; "
                                "merge with `capture --replaces <one>`, then retire the others",
                   "source":"records cite the same source; open it and keep, merge or retire the ones that disagree"}
        for mode, reason in reasons.items():
            expected = [{"ids":["a","b"],"reason":reason,"records":projected}]
            actual = self.groups(records, mode, required=True)
            self.assertEqual(expected, actual)
            self.assertEqual(list(expected[0]), list(actual[0]))
            self.assertEqual([list(row) for row in projected], [list(row) for row in actual[0]["records"]])

    def test_reordered_groups_and_equal_id_ties_defer(self):
        records = [self.record("a"), self.record("b"), self.record("c"), self.record("d")]
        for groups in ([[1,0]], [[2,3],[0,1]]):
            with patch("support.native_memory_consolidation.NativeProbe.request", return_value={"groups":groups}):
                self.assertIsNone(NativeMemoryConsolidation.groups("duplicate-groups", records, source._tokens))
        tied = [self.record("x") for _ in range(4)]
        for groups in ([[1,0]], [[2,3],[0,1]]):
            with patch("support.native_memory_consolidation.NativeProbe.request", return_value={"groups":groups}):
                self.assertIsNone(NativeMemoryConsolidation.groups("duplicate-groups", tied, source._tokens))
        with patch("support.native_memory_consolidation.NativeProbe.request", return_value={"groups":[[0,2],[1,3]]}):
            selected = NativeMemoryConsolidation.groups("duplicate-groups", tied, source._tokens)
        self.assertIs(tied[2], selected[0][1])

    def test_transitive_chain_and_all_scope_bridge_connect_endpoints(self):
        records = [self.record("c", "a b c d e f", "review"), self.record("a", "a b c d", "task"),
                   self.record("b", "a b c d e", "all")]
        self.assertLess(source._jaccard(source._tokens(records[0]["body"]), source._tokens(records[1]["body"])), 0.8)
        self.assertEqual([["a", "b", "c"]], [g["ids"] for g in self.parity(records)])
        records[2]["scope"] = "task"
        self.assertEqual([["a", "b"]], [g["ids"] for g in self.parity(records)])

    def test_empty_repeated_tokens_and_distinct_scopes_keep_original_decisions(self):
        self.assertEqual([], self.parity([self.record("a", "!!!"), self.record("b", "???")]))
        self.assertEqual([], self.parity([self.record("a", scope="task"), self.record("b", scope="review")]))
        self.assertEqual([["a", "b"]], [g["ids"] for g in self.parity([
            self.record("b", "a b a b c d"), self.record("a")])])

    def test_original_unicode_lower_punctuation_and_whitespace_are_preserved(self):
        for left, right in (("ABC_DEF, 한글\u00a0é", "abc_def 한글 é"), ("ΟΣ", "ος"),
                            ("Straße", "STRASSE"), ("é", "é"), ("İ", "i"), ("\x1ca\tb", "a b")):
            self.parity([self.record("a", left), self.record("b", right)])
            self.parity([self.record("a", source=left), self.record("b", source=right)], "source")

    def test_seeded_unsorted_components_match_original_algorithm(self):
        rng = random.Random(261112)
        for _ in range(24):
            records = [self.record(str(rng.randrange(5)),
                " ".join(rng.sample(list("abcdef"), rng.randrange(7))),
                rng.choice(["task", "review", "all"]), source=rng.choice(["a", "B!", "b", ""]))
                for _ in range(rng.randrange(9))]
            self.parity(records)
            self.parity(records, "source")

    def test_duplicate_id_ties_and_groups_retain_stable_original_values(self):
        marker = object()
        records = [self.record("x", "one", source="z", applies_when=marker),
                   self.record("x", "two", source="a", applies_when="\ud800"),
                   self.record("x", "one", source="z", applies_when=2**100),
                   self.record("x", "two", source="a", not_when=marker)]
        for mode in ("duplicate", "source"):
            groups = self.parity(records, mode)
            self.assertIs(marker, groups[0]["records"][0]["applies_when"])
            self.assertIs(marker, groups[1]["records"][1]["not_when"])

    def test_empty_sources_group_across_scopes_and_output_is_id_sorted(self):
        records = [self.record("z", source=""), self.record("b", scope="review", source="!!!"),
                   self.record("a", source="DOCS/guide.md "), self.record("c", source="docs/Guide.md")]
        self.assertEqual([["a", "c"], ["b", "z"]], [g["ids"] for g in self.parity(records, "source")])

    def test_empty_helpers_keep_no_probe_fast_path(self):
        with patch("support.native_memory_consolidation.NativeProbe.request", side_effect=AssertionError("transport")):
            self.assertEqual([], source._duplicate_groups([]))
            self.assertEqual([], source._shared_source_groups([]))

    def test_actual_grouping_wiring_has_negative_controls(self):
        records = [self.record("a"), self.record("b")]
        with patch.object(source, "_jaccard", side_effect=AssertionError("Python pair replay")), \
             patch.object(source, "_scopes_overlap", side_effect=AssertionError("Python scope replay")):
            self.groups(records, required=True)
        for mode in ("duplicate", "source"):
            with patch.object(NativeMemoryConsolidation, "groups", return_value=None):
                with self.assertRaisesRegex(AssertionError, "Python grouping replay"):
                    self.groups(records, mode, required=True)

    def test_malformed_and_custom_profiles_preserve_original_errors(self):
        class Custom(str):
            def lower(self):
                raise RuntimeError("custom lower")
        for records, mode in (([{}], "duplicate"), ([self.record("a", body=None)], "duplicate"),
                              ([self.record("a", body=Custom("a"))], "duplicate"),
                              ([self.record("a", source=Custom("a"))], "source")):
            with patch("support.native_memory_consolidation.NativeProbe.request", side_effect=AssertionError("transport")):
                try:
                    expected = self.groups(records, mode, "python")
                except Exception as error:
                    with self.assertRaises(type(error)) as actual:
                        self.groups(records, mode)
                    self.assertEqual(error.args, actual.exception.args)
                else:
                    self.assertEqual(expected, self.groups(records, mode))
        with patch.object(source, "DUPLICATE_JACCARD", 0.5), \
             patch("support.native_memory_consolidation.NativeProbe.request", side_effect=AssertionError("transport")):
            self.assertEqual(self.groups([self.record("a"), self.record("b", "a b")], backend="python"),
                             self.groups([self.record("a"), self.record("b", "a b")]))

    def test_malformed_packets_and_unavailable_transport_defer(self):
        records = [self.record("a"), self.record("b")]
        for result in (None, {}, {"groups": None}, {"groups": [[True, 1]]}, {"groups": [[0]]},
                       {"groups": [[-1, 1]]}, {"groups": [[0, 2]]}, {"groups": [[0, 0]]},
                       {"groups": [[0, 1], [0, 1]]}, {"groups": [], "extra": 1}):
            with patch("support.native_memory_consolidation.NativeProbe.request", return_value=result):
                self.assertIsNone(NativeMemoryConsolidation.groups("duplicate-groups", records, source._tokens))
        for error in (OSError("transport"), ValueError("transport"), RuntimeError("transport")):
            with patch("support.native_memory_consolidation.NativeProbe.request", side_effect=error):
                self.assertIsNone(NativeMemoryConsolidation.groups("shared-source-groups", records, source.normalize))

    def test_findings_preserves_dates_reasons_and_retired_record_exclusion(self):
        records = [self.record("a", review_on="2026-11-12"), self.record("b", status="pending"),
                   self.record("c", status="approved", review_on="2026-11-26", replaces="a"),
                   self.record("d", status="retired", review_on="2020-01-01")]
        with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            expected = source.findings(records, 2, today=date(2026, 11, 12))
        with patch.dict(os.environ, self.env, clear=True), \
             patch.object(source, "_duplicate_groups_reference", side_effect=AssertionError("Python grouping replay")), \
             patch.object(source, "_shared_source_groups_reference", side_effect=AssertionError("Python grouping replay")):
            self.assertEqual(expected, source.findings(records, 2, today=date(2026, 11, 12)))
        self.assertEqual(["a"], [r["id"] for r in expected["expired"]])
        self.assertEqual(["c"], [r["id"] for r in expected["expiring"]])
        self.assertEqual(["c"], expected["unfinished_replacements"][0]["replaced_by"])

    def test_native_date_entries_preserve_order_and_original_metadata_without_entry_replay(self):
        from support.native_probe_transport import NativeProbe

        marker = object()
        records = [
            self.record("a", "alpha", source="First", review_on="2026-11-12", applies_when=marker),
            self.record("b", "beta", source="Second", review_on="2026-11-13", not_when=marker),
        ]
        today = date(2026, 11, 12)
        with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            expected = source.findings(records, 2, today=today, within_days=2)
        calls = []
        code = source._entry.__code__
        def observe(frame, event, arg):
            if event == "call" and frame.f_code is code:
                calls.append(True)
        previous = sys.getprofile()
        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(NativeProbe, "request", wraps=NativeProbe.request) as request:
            try:
                sys.setprofile(observe)
                actual = source.findings(records, 2, today=today, within_days=2)
            finally:
                sys.setprofile(previous)
        self.assertEqual([], calls)
        self.assertEqual(1, request.call_count)
        self.assertEqual(2, request.call_args.args[2]["review"]["render_days"])
        self.assertEqual(expected, actual)
        for bucket, key in (("expired", "applies_when"), ("expiring", "not_when")):
            self.assertEqual(list(expected[bucket][0]), list(actual[bucket][0]))
            self.assertIs(marker, actual[bucket][0][key])

    def test_native_replacement_entries_preserve_metadata_and_skip_python_entry_assembly(self):
        from support.native_probe_transport import NativeProbe

        marker = object()
        records = [
            self.record("c", "charlie", source="Third", replaces="a"),
            self.record("a", "alpha", source="First", applies_when=marker),
            self.record("b", "bravo", source="Second", replaces="a"),
        ]
        today = date(2026, 11, 12)
        with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            expected = source.findings(records, 0, today=today)
        calls = []
        code = source._replacement_entries.__code__
        def observe(frame, event, arg):
            if event == "call" and frame.f_code is code:
                calls.append(True)
        previous = sys.getprofile()
        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(NativeProbe, "request", wraps=NativeProbe.request) as request:
            try:
                sys.setprofile(observe)
                actual = source.findings(records, 0, today=today)
            finally:
                sys.setprofile(previous)
        self.assertEqual([], calls)
        self.assertEqual(1, request.call_count)
        self.assertEqual(expected, actual)
        row = actual["unfinished_replacements"][0]
        self.assertEqual(["b", "c"], row["replaced_by"])
        self.assertEqual(list(expected["unfinished_replacements"][0]), list(row))
        self.assertIs(marker, row["applies_when"])

    def test_native_groups_preserve_order_and_metadata_without_python_group_assembly(self):
        from support.native_probe_transport import NativeProbe

        marker = object()
        records = [self.record("b", applies_when=marker), self.record("a", not_when=marker)]
        today = date(2026, 11, 12)
        with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            expected = source.findings(records, 0, today=today)
        calls = []
        code = source._group_entries.__code__
        def observe(frame, event, arg):
            if event == "call" and frame.f_code is code:
                calls.append(True)
        previous = sys.getprofile()
        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(NativeProbe, "request", wraps=NativeProbe.request) as request:
            try:
                sys.setprofile(observe)
                actual = source.findings(records, 0, today=today)
            finally:
                sys.setprofile(previous)
        self.assertEqual([], calls)
        self.assertEqual(1, request.call_count)
        self.assertEqual(expected, actual)
        for bucket in ("duplicate_groups", "shared_source_groups"):
            group = actual[bucket][0]
            self.assertEqual(["a", "b"], group["ids"])
            self.assertEqual(list(expected[bucket][0]), list(group))
            self.assertIs(marker, group["records"][0]["not_when"])
            self.assertIs(marker, group["records"][1]["applies_when"])

    def test_real_store_cli_is_read_only_and_requires_native_grouping(self):
        directory = self.base / "records"
        directory.mkdir()
        records = [self.record("a" * 16, schema_version=1), self.record("b" * 16, schema_version=1)]
        for record in records:
            record["digest"] = memory._digest(record)
            path = directory / (record["id"] + ".json")
            path.write_text(json.dumps(record), encoding="utf-8")
        before = {p.name: p.read_bytes() for p in directory.iterdir()}
        with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            for path in directory.iterdir():
                self.assertIsNotNone(memory.read_record(path), "fixture must satisfy original record schema")
            expected = source.findings(records, 0, today=date.today())
        with patch.dict(os.environ, self.env, clear=True), patch.object(memory, "store_dir", return_value=directory), \
             patch.object(source, "_duplicate_groups_reference", side_effect=AssertionError("Python grouping replay")), \
             patch.object(source, "_shared_source_groups_reference", side_effect=AssertionError("Python grouping replay")):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(0, memory._main(["--project", str(self.project), "consolidate"]))
            self.assertEqual(expected, json.loads(output.getvalue()))
        self.assertEqual(before, {p.name: p.read_bytes() for p in directory.iterdir()})
