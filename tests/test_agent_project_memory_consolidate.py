"""Consolidate reports records that need an agent decision and changes nothing."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from agent_project_memory import SCHEMA_VERSION, _digest, store_dir  # noqa: E402
from agent_project_memory_consolidate import consolidate, summary_line  # noqa: E402

TODAY = date(2026, 10, 7)


class ConsolidateTests(unittest.TestCase):
    def test_large_group_slots_preserve_order_and_skip_rescanning(self):
        from agent_project_memory_consolidate import _read_report, findings
        from support.native_probe_transport import NativeProbe

        def wire():
            packet = json.dumps({"schema_version":1, "result":{"linked_report":report, "templates":table}},
                                ensure_ascii=False, separators=(",",":"))
            return NativeProbe._result(packet.encode())

        ids = [f"{i:016x}" for i in range(20_000)]
        first = dict(id=ids[0], status="active", scope="task", body="one", source="guide",
                     review_on=TODAY.isoformat())
        last = dict(first, id=ids[-1], review_on="2099-01-01", replaces=ids[0])
        with mock.patch.object(NativeProbe, "available", return_value=False), \
             mock.patch.object(NativeProbe, "request", return_value=None):
            small = findings([last, first], 3, today=TODAY)
        texts = {}
        rows = [{k:texts.setdefault(v,len(texts)) for k,v in row.items() if k not in ("id","replaced_by")}
                for row in (small["expired"][0], small["unfinished_replacements"][0],
                            small["duplicate_groups"][0]["records"][-1])]
        table = dict(texts=list(texts), rows=rows)
        report = dict(small, expired=[[name,0] for name in ids[:-1]],
                      unfinished_replacements=[[ids[0],1,[ids[-1]]]])
        keys = ("duplicate_groups", "shared_source_groups")
        for key in keys:
            report[key] = [dict(small[key][0], ids=ids, records=list(ids))]
        report[keys[0]][0]["records"][-1] = [ids[-1],2]
        self.assertIsNone(wire())
        table["member_slots"] = True
        for key in keys:
            report[key] = [dict(reason=small[key][0]["reason"], records=list(range(len(ids))))]
        report[keys[0]][0]["records"][-1] = [ids[-1],2]
        reply = wire()
        self.assertIsNotNone(reply)
        for render in (False, True):
            with mock.patch.object(NativeProbe, "request", return_value=reply) as probe, \
                 mock.patch("support.native_memory.NativeMemory.files", side_effect=AssertionError("rescan")):
                actual = _read_report(self.project, TODAY, 14, render=render)
            probe.assert_called_once()
            self.assertEqual(small["unfinished_replacements"], actual["unfinished_replacements"])
            self.assertEqual(3, actual["unreadable"])
            self.assertEqual([row["id"] for row in actual["expired"]], ids[:-1])
            for key in keys:
                [group] = actual[key]
                self.assertEqual(list(group), ["ids","reason","records"])
                self.assertEqual(group["ids"], ids)
                self.assertEqual([r["id"] for r in group["records"]], ids)
                self.assertEqual(small[key][0]["records"], group["records"][::len(ids)-1])
            actual[keys[0]][0]["records"][-1]["body"] = "changed"
            self.assertEqual("one", actual[keys[1]][0]["records"][-1]["body"])

    def test_bad_member_slots_fall_back_without_partial_decisions(self):
        empty = self.report()
        table = dict(member_slots=True, texts=["task","one","guide",TODAY.isoformat(),"due"],
                     rows=[dict(scope=0,body=1,source=2,review_on=3,reason=4)])
        for records in ([0,True], [0,-1], [0,2], [0,"b"], [1,0], [0,0], [0,["b",0]], None):
            report = dict(empty, expired=[["a",0],["b",0]],
                          duplicate_groups=[dict(reason="review", records=records)])
            reply = dict(linked_report=report, templates=table)
            with mock.patch("support.native_memory.store_profile", return_value=reply):
                self.assertEqual(empty, self.report())

    def test_distinct_template_conditions_share_fields_without_regrouping_or_rescanning(self):
        from agent_project_memory_consolidate import _read_report, findings
        from support.native_probe_transport import NativeProbe

        def wire(table):
            result = {"linked_report":linked,"templates":table}
            packet = json.dumps({"schema_version":1,"result":result},ensure_ascii=False,separators=(",",":"))
            return NativeProbe._result(packet.encode())

        rows = [dict(id=f"{i:016x}",status="active",scope="task",body="한"*490,source="guide",
                     review_on=TODAY.isoformat(),applies_when=f"조건 {i}",not_when="later") for i in range(800)]
        rows[-2]["review_on"] = (TODAY+timedelta(days=1)).isoformat()
        rows[-1].update(replaces=rows[0]["id"],review_on="2099-01-01")
        with mock.patch.object(NativeProbe,"available",return_value=False), \
             mock.patch.object(NativeProbe,"request",return_value=None):
            expected = findings(rows,3,today=TODAY)
        templates, texts, packed = [], {}, []

        def encode(row):
            fields = {k:v for k,v in row.items() if k not in ("id","replaced_by")}
            templates.append(fields)
            packed.append({k:texts.setdefault(v,len(texts)) for k,v in fields.items()})
            return [row["id"],len(templates)-1] + ([row["replaced_by"]] if "replaced_by" in row else [])

        linked = dict(expected)
        for key in ("expired","expiring","unfinished_replacements"):
            linked[key] = [encode(row) for row in expected[key]]
        for key in ("duplicate_groups","shared_source_groups"):
            linked[key] = [dict(group,records=list(group["ids"])) for group in expected[key]]
        linked["duplicate_groups"][0]["records"][-1] = encode(expected["duplicate_groups"][0]["records"][-1])
        self.assertIsNone(wire(templates))
        reply = wire({"texts":list(texts),"rows":packed})
        self.assertIsNotNone(reply)
        for render in (False,True):
            with mock.patch.object(NativeProbe,"request",return_value=reply) as request, \
                 mock.patch("support.native_memory.NativeMemory.files",side_effect=AssertionError("rescan")):
                result = _read_report(self.project,TODAY,14,render=render)
            request.assert_called_once()
            self.assertEqual(json.dumps(expected),json.dumps(result))
            result["expired"][0]["applies_when"] = "edited"
            self.assertEqual(expected["unfinished_replacements"],result["unfinished_replacements"])
            self.assertEqual(expected["duplicate_groups"],result["duplicate_groups"])

    def test_invalid_template_text_slots_trigger_whole_report_fallback(self):
        empty = self.report()
        linked = dict(empty,expired=[["a"*16,0]])
        row = dict(scope=0,body=1,source=2,review_on=3,reason=4)
        texts = ["task","body","guide",TODAY.isoformat(),"due"]
        for table, changes in [
                ([],{}), (None,{}), ([*texts,"unused"],{}), ([*texts,"task"],{}),
                ([False,*texts[1:]],{}), (["t"*42,*texts[1:]],{}), (texts,{"scope":True}),
                (texts,{"scope":1,"body":0}), (texts,{"body":-1}), (texts,{"reason":5}),
                (texts,{"reason":None}), (texts,{"extra":0})]:
            packet = {"linked_report":linked,"templates":{"texts":table,"rows":[dict(row,**changes)]}}
            with mock.patch("support.native_memory.store_profile",return_value=packet):
                self.assertEqual(empty,self.report())

    def test_store_templates_preserve_all_buckets_and_avoid_a_second_scan(self):
        from agent_project_memory_consolidate import _read_report, findings
        from support.native_probe_transport import NativeProbe
        rows = [dict(id=f"{i:016x}", status="active", scope="task", body="한"*490,
                     source="guide", review_on=TODAY.isoformat(), applies_when="here", not_when="later")
                for i in range(640)]
        rows[-2]["review_on"] = (TODAY + timedelta(days=1)).isoformat()
        rows[-1].update(replaces=rows[0]["id"], review_on="2099-01-01")
        with mock.patch.object(NativeProbe, "available", return_value=False), \
             mock.patch.object(NativeProbe, "request", return_value=None):
            expected = findings(rows, 2, today=TODAY)

        def wire(result):
            raw = json.dumps({"schema_version":1, "result":result}, ensure_ascii=False, separators=(",", ":"))
            return NativeProbe._result(raw.encode())

        def fields(row):
            return {k:v for k,v in row.items() if k not in ("id", "replaced_by")}

        linked = dict(expected)
        for key in ("duplicate_groups", "shared_source_groups"):
            linked[key] = [dict(group, records=list(group["ids"])) for group in expected[key]]
        linked["duplicate_groups"][0]["records"][-1] = expected["duplicate_groups"][0]["records"][-1]
        self.assertIsNone(wire({"linked_report":linked}))
        templates = []
        for i, key in enumerate(("expired", "expiring", "unfinished_replacements")):
            templates.append(fields(linked[key][0]))
            linked[key] = [[r["id"], i] + ([r["replaced_by"]] if i == 2 else []) for r in linked[key]]
        group = linked["duplicate_groups"][0]
        templates.append(fields(group["records"][-1]))
        group["records"][-1] = [rows[-1]["id"], 3]
        reply = wire({"linked_report":linked, "templates":templates})
        self.assertIsNotNone(reply)
        for render in (False, True):
            with mock.patch("support.native_memory.store_profile", return_value=reply) as probe, \
                 mock.patch("support.native_memory.NativeMemory.files", side_effect=AssertionError("second scan")):
                actual = _read_report(self.project, TODAY, expected["within_days"], render=render)
            probe.assert_called_once()
            self.assertEqual(json.dumps(expected), json.dumps(actual))
            actual["expired"][0]["body"] = "changed"
            self.assertEqual(expected["expired"][1], actual["expired"][1])
            self.assertEqual(expected["duplicate_groups"], actual["duplicate_groups"])

    def test_broken_store_templates_fall_back_atomically(self):
        row = dict(scope="task", body="one", source="guide", review_on=TODAY.isoformat(), reason="due")
        a, b = "a"*16, "b"*16
        empty = self.report()
        packet = {"linked_report":dict(empty, expired=[[a,0],[b,0]]), "templates":[row]}
        for records in ([[a,0],[b,True]], [[a,0],[b,-1]], [[a,0],[b,1]], [[a,0],[b,0,[]]], [[a,0],None]):
            invalid = dict(packet, linked_report=dict(empty, expired=records))
            with mock.patch("support.native_memory.store_profile", return_value=invalid):
                self.assertEqual(empty, self.report())
        for table in (None, [], [row,row], [row,dict(row, body="unused")],
                      [dict(row, id=a)], [dict(row, extra=1)], [dict(row, body="a"*501)]):
            with mock.patch("support.native_memory.store_profile", return_value=dict(packet, templates=table)):
                self.assertEqual(empty, self.report())

    def test_large_linked_report_crosses_transport_once_and_keeps_separate_entries(self):
        from agent_project_memory_consolidate import findings
        from support.native_probe_transport import NativeProbe
        rows = [dict(id=f"{i:016x}", status="active", scope="task", body="한"*490,
                     source="guide", review_on=TODAY.isoformat(), applies_when="here", not_when="there")
                for i in range(260)]
        rows[-1]["replaces"] = rows[0]["id"]
        with mock.patch.object(NativeProbe, "available", return_value=False), \
                mock.patch.object(NativeProbe, "request", return_value=None):
            expected = findings(rows, 2, today=TODAY)

        def transport(result):
            raw = json.dumps({"schema_version":1, "result":result}, ensure_ascii=False, separators=(",", ":"))
            return NativeProbe._result(raw.encode())

        self.assertIsNone(transport({"report":expected}))
        linked = dict(expected)
        for key in ("duplicate_groups", "shared_source_groups"):
            linked[key] = [dict(group, records=group["ids"]) for group in expected[key]]
        reply = transport({"linked_report":linked})
        self.assertIsNotNone(reply)
        with mock.patch("support.native_memory.store_profile", return_value=reply) as probe, \
                mock.patch("support.native_memory.NativeMemory.files", side_effect=AssertionError("second scan")):
            actual = consolidate(self.project, today=TODAY)
            probe.assert_called_once()
        self.assertEqual(expected, actual)
        actual["duplicate_groups"][0]["records"][0]["body"] = "changed"
        self.assertEqual(expected["shared_source_groups"], actual["shared_source_groups"])
        self.assertEqual(expected["expired"], actual["expired"])

    def test_linked_group_requires_earlier_bound_ids_and_no_reuse_in_one_bucket(self):
        from agent_project_memory_consolidate import findings
        empty = findings([], 0, today=TODAY)
        a = dict(id="a", scope="task", body="one", source="docs", review_on=TODAY.isoformat())
        b = dict(a, id="b")
        group = dict(ids=["a", "b"], reason="review", records=[a, b])
        linked = dict(empty, duplicate_groups=[group], shared_source_groups=[dict(group, records=["a", "b"])])
        with mock.patch("support.native_memory.store_profile") as probe:
            probe.return_value = {"linked_report":linked}
            self.assertEqual(consolidate(self.project, today=TODAY), dict(linked, shared_source_groups=[group]))
            for records in (["b", "a"], ["a", "missing"], [True, "b"], [a, "b"], ["a", {}], None):
                broken = dict(linked, shared_source_groups=[dict(group, records=records)])
                probe.return_value = {"linked_report":broken}
                self.assertEqual(consolidate(self.project, today=TODAY), empty)
            for broken in (dict(linked, duplicate_groups=[]),
                           dict(linked, shared_source_groups=linked["shared_source_groups"]*2)):
                probe.return_value = {"linked_report":broken}
                self.assertEqual(consolidate(self.project, today=TODAY), empty)

    def test_assembled_string_conditions_are_bound_to_original_row(self):
        from agent_project_memory_consolidate import findings
        row = dict(id="a", scope="task", status="active", body="first", source="one",
                   review_on=TODAY.isoformat(), applies_when="연결", not_when="offline")
        with mock.patch("support.native_memory_consolidation.NativeProbe.available", return_value=False):
            expected = findings([row], 0, today=TODAY)
        report = json.loads(json.dumps(expected))
        del report["unreadable"]
        packet = {"review": {"live": [0], "expired": [0], "expiring": []},
                  "relations": {"duplicates": [], "shared_sources": [], "findings": []},
                  "report": report}
        with mock.patch("support.native_memory_consolidation.NativeProbe.available", return_value=True), \
                mock.patch("support.native_memory_consolidation.NativeProbe.request", return_value=packet) as probe:
            with mock.patch("agent_project_memory_consolidate._materialize_report_entries",
                            side_effect=AssertionError("extra projection")):
                self.assertEqual(findings([row], 0, today=TODAY), expected)
            self.assertEqual(probe.call_args.args[2]["records"][0]["applies_when"], "연결")
            self.assertIs(probe.call_args.args[2]["assemble"], True)
            report["expired"][0]["not_when"] = "wrong"
            self.assertEqual(findings([row], 0, today=TODAY), expected)

    def test_assembled_plan_requires_consistent_projection_and_ordinary_metadata(self):
        from agent_project_memory_consolidate import findings
        row = dict(id="a", scope="task", status="active", body="first", source="one",
                   review_on=TODAY.isoformat())
        with mock.patch("support.native_memory_consolidation.NativeProbe.available", return_value=False):
            expected = findings([row], 3, today=TODAY)
        report = {key: value for key, value in expected.items() if key != "unreadable"}
        packet = {"review": {"live": [0], "expired": [0], "expiring": []},
                  "relations": {"duplicates": [], "shared_sources": [], "findings": []},
                  "report": report}
        with mock.patch("support.native_memory_consolidation.NativeProbe.available", return_value=True), \
                mock.patch("support.native_memory_consolidation.NativeProbe.request", return_value=packet) as probe:
            with mock.patch("agent_project_memory_consolidate._materialize_report_entries",
                            side_effect=AssertionError("unnecessary Python projection")):
                self.assertEqual(findings([row], 3, today=TODAY), expected)
            self.assertIs(probe.call_args.args[2]["assemble"], True)
            packet["report"] = dict(report, expired=[{"id": "wrong"}])
            self.assertEqual(findings([row], 3, today=TODAY), expected)
            marker = object()
            row["applies_when"] = marker
            self.assertIs(findings([row], 3, today=TODAY)["expired"][0]["applies_when"], marker)
            self.assertNotIn("assemble", probe.call_args.args[2])

    def test_store_report_rejects_nested_extras_and_crossed_ids(self):
        from agent_project_memory_consolidate import findings
        empty = findings([], 0, today=TODAY, within_days=1)
        row = dict(id="a", scope="task", body="one", source="docs", review_on=TODAY.isoformat())
        group = dict(ids=["a", "b"], reason="review", records=[row, dict(row, id="b")])
        good = dict(empty, duplicate_groups=[group], expired=[dict(row, reason="expired")])
        with mock.patch("support.native_memory.store_profile") as probe:
            probe.return_value = {"report": good}
            self.assertEqual(consolidate(self.project, today=TODAY, within_days=1), good)
            for bad in (dict(good, duplicate_groups=[dict(group, ids=["b", "a"])]),
                        dict(good, expired=[dict(row, reason="expired", analysis={})]),
                        dict(good, unfinished_replacements=[dict(row, reason="link", replaced_by=[1])])):
                probe.return_value = {"report": bad}
                self.assertEqual(consolidate(self.project, today=TODAY, within_days=1), empty)

    def test_cli_report_text_and_invalid_transport_fallback(self):
        from agent_project_memory import _main
        from agent_project_memory_consolidate import findings
        empty = findings([], 0, today=date.today(), within_days=3)
        report = dict(empty, unreadable=2)
        text = json.dumps(report, ensure_ascii=False, sort_keys=True)
        rows = [dict(id=k, scope="task", body="one", source="docs", review_on=TODAY.isoformat()) for k in "ab"]
        group = dict(ids=["a", "b"], reason="review", records=rows)
        linked = dict(report, duplicate_groups=[group], shared_source_groups=[dict(group, records=["a", "b"])])
        for packet, expected in (({"text": text}, report), ({"report": report}, report),
                                 ({"linked_report": linked}, dict(linked, shared_source_groups=[group])),
                                 ({"text": '{"unreadable": 0, ' + text[1:]}, empty),
                                 ({"text": text + "\n"}, empty), ({"text": "{"}, empty)):
            with mock.patch("support.native_memory.store_profile", return_value=packet) as probe, \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(_main(["--project", str(self.project), "consolidate",
                                        "--within-days", "3"]), 0)
                self.assertIs(probe.call_args.kwargs["render"], True)
                self.assertEqual(output.getvalue(), json.dumps(expected, sort_keys=True) + "\n")

    def test_pinned_window_and_declined_responses(self):
        from agent_project_memory_consolidate import findings
        today = date(2024, 2, 29)
        empty = findings([], 0, today=today, within_days=1)
        expected = dict(empty, unreadable=2)
        with mock.patch("support.native_memory.store_profile") as probe:
            probe.return_value = {"report": expected}
            self.assertEqual(consolidate(self.project, today=today, within_days=1), expected)
            review = probe.call_args.kwargs["review"]
            self.assertEqual(review["today"], "2024-02-29")
            self.assertEqual(review["horizon"], "2024-03-01")
            for response in (None, {"report": dict(expected, today="stale")},
                             {"report": dict(expected, expired=None)}):
                probe.return_value = response
                self.assertEqual(consolidate(self.project, today=today, within_days=1), empty)
            probe.reset_mock()
            with self.assertRaises(OverflowError):
                consolidate(self.project, today=date.max, within_days=1)
            probe.assert_not_called()

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name)
        state_home = mock.patch.dict(os.environ, {"MORU_STATE_HOME": str(self.project / "state-home")})
        state_home.start()
        self.addCleanup(state_home.stop)
        self.store = store_dir(self.project)
        self.store.mkdir(parents=True)
        self.counter = 0

    def write(self, body: str, *, scope: str = "task", source: str = "",
              days: int = 60, status: str = "active", replaces: str = "") -> dict:
        """Write a valid record directly, so past review dates are possible."""
        self.counter += 1
        record = {
            "schema_version": SCHEMA_VERSION,
            "id": f"{self.counter:016x}",
            "status": status,
            "scope": scope,
            "body": body,
            "source": source or f"source {self.counter}",
            "review_on": (TODAY + timedelta(days=days)).isoformat(),
            "created_at": "2026-01-01T00:00:00+00:00",
        }
        if replaces:
            record["replaces"] = replaces
        record["digest"] = _digest(record)
        (self.store / f'{record["id"]}.json').write_text(json.dumps(record), encoding="utf-8")
        return record

    def report(self, **kwargs) -> dict:
        return consolidate(self.project, today=TODAY, **kwargs)

    def test_an_empty_or_missing_store_has_no_findings(self) -> None:
        report = self.report()
        self.assertEqual([], report["expired"] + report["expiring"] + report["duplicate_groups"])
        self.assertEqual(0, report["unreadable"])
        self.assertEqual("", summary_line(report, self.project, "moru-hook"))

    def test_expired_and_expiring_follow_the_review_date(self) -> None:
        expired = self.write("Due today", days=0)
        past = self.write("Long overdue", days=-5)
        soon = self.write("Due soon", days=14)
        self.write("Due later", days=15)
        self.write("Retired and overdue", days=-5, status="retired")
        report = self.report()
        self.assertEqual([expired["id"], past["id"]], [item["id"] for item in report["expired"]])
        self.assertEqual([soon["id"]], [item["id"] for item in report["expiring"]])
        self.assertEqual("Due today", report["expired"][0]["body"])
        self.assertIn("reason", report["expired"][0])
        self.assertEqual([], [item["id"] for item in self.report(within_days=13)["expiring"]])

    def test_near_identical_bodies_in_overlapping_scopes_are_grouped(self) -> None:
        first = self.write("Run the adapter contract check before editing the adapter.")
        general = self.write("run the adapter contract check, before editing the adapter", scope="all")
        self.write("Run the adapter contract check before editing the adapter.", scope="review")
        report = self.report()
        # `review` pairs with `all` too, so all three are one chain.
        [group] = report["duplicate_groups"]
        self.assertEqual(3, len(group["ids"]))
        self.assertEqual(sorted(group["ids"]), group["ids"])
        self.assertIn(first["id"], group["ids"])
        self.assertIn(general["id"], group["ids"])

    def test_different_route_scopes_are_not_duplicates(self) -> None:
        self.write("Run the adapter contract check first.", scope="task")
        self.write("Run the adapter contract check first.", scope="review")
        self.assertEqual([], self.report()["duplicate_groups"])

    def test_a_below_threshold_near_duplicate_is_not_reported(self) -> None:
        # 5 shared of 7 distinct words: Jaccard 0.71 < 0.8.
        self.write("run the adapter contract check first")
        self.write("run the adapter contract check now")
        self.assertEqual([], self.report()["duplicate_groups"])

    def test_shared_sources_are_grouped_after_normalization(self) -> None:
        one = self.write("Prefer the queue.", source="docs/design.md")
        two = self.write("Avoid the queue entirely.", source="DOCS/design.md ")
        self.write("Unrelated.", source="docs/other.md")
        self.write("Retired copy.", source="docs/design.md", status="retired")
        [group] = self.report()["shared_source_groups"]
        self.assertEqual(sorted([one["id"], two["id"]]), group["ids"])
        self.assertEqual({"Prefer the queue.", "Avoid the queue entirely."},
                         {item["body"] for item in group["records"]})

    def test_a_replaced_but_live_record_is_an_unfinished_replacement(self) -> None:
        old = self.write("Old advice about the guard.")
        new = self.write("Corrected advice about retries.", replaces=old["id"])
        finished = self.write("Finished replacement.", status="retired")
        self.write("Its successor.", replaces=finished["id"])
        [finding] = self.report()["unfinished_replacements"]
        self.assertEqual(old["id"], finding["id"])
        self.assertEqual([new["id"]], finding["replaced_by"])

    def test_unreadable_files_are_only_counted(self) -> None:
        self.write("Valid record.")
        (self.store / "0123456789abcdef.json").write_text("{not json SECRET", encoding="utf-8")
        tampered = self.write("Tampered body.")
        path = self.store / f'{tampered["id"]}.json'
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["body"] = "Changed on disk"
        path.write_text(json.dumps(payload), encoding="utf-8")
        report = self.report()
        self.assertEqual(2, report["unreadable"])
        self.assertNotIn("SECRET", json.dumps(report))
        self.assertNotIn("Changed on disk", json.dumps(report))

    def test_the_summary_line_holds_counts_only(self) -> None:
        self.write("Confidential guidance body.", days=0)
        self.write("Same source body.", source="shared", days=90)
        self.write("Other source body.", source="shared", days=90)
        line = summary_line(self.report(), self.project, "/home/u/.moru/bin/moru-hook")
        self.assertEqual(
            "Project memory upkeep: expired=1 expiring=0 duplicates=0 shared_source=1 "
            f"unfinished=0 -> /home/u/.moru/bin/moru-hook project-memory --project {self.project} "
            "consolidate",
            line,
        )
        self.assertNotIn("Confidential", line)

    def test_negative_window_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "within-days"):
            self.report(within_days=-1)

    def test_startup_notice_never_runs_pairwise_similarity(self) -> None:
        from agent_project_memory_consolidate import startup_summary_line

        records = [self.write("Secret body one", source="shared", days=0),
                   self.write("Secret body two", source="shared")]
        with mock.patch("agent_project_memory_consolidate._jaccard",
                        side_effect=AssertionError("pairwise work during startup")):
            line = startup_summary_line(records, self.project, "moru-hook", today=TODAY)
        self.assertIn("expired=1 exact_duplicates=0 shared_source=1 unfinished=0", line)
        self.assertNotIn("Secret", line)
        self.assertIn("consolidate", line)

    def test_startup_exact_groups_respect_scope_bridges_and_retirement(self) -> None:
        from agent_project_memory_consolidate import startup_summary_line

        records = [self.write("Same advice.", scope=scope) for scope in ("task", "review")]
        self.assertEqual("", startup_summary_line(records, self.project, "moru-hook", today=TODAY))
        records.append(self.write("SAME advice", scope="all"))
        records.append(self.write("Same advice", scope="all", status="retired"))
        self.assertIn("exact_duplicates=1", startup_summary_line(
            records, self.project, "moru-hook", today=TODAY))

    def test_near_duplicate_detection_stays_available_on_demand(self) -> None:
        from agent_project_memory_consolidate import startup_summary_line

        records = [self.write("alpha bravo charlie delta echo foxtrot"),
                   self.write("alpha bravo charlie delta echo foxtrot golf")]
        self.assertEqual("", startup_summary_line(records, self.project, "moru-hook", today=TODAY))
        self.assertEqual(1, len(self.report()["duplicate_groups"]))

    def test_startup_unfinished_counts_use_current_live_records(self) -> None:
        from agent_project_memory_consolidate import startup_summary_line

        old = self.write("Old advice")
        new = self.write("Corrected advice", replaces=old["id"])
        records = [old, new, self.write("Retired", status="retired", replaces=new["id"])]
        self.assertIn("unfinished=1", startup_summary_line(
            records, self.project, "moru-hook", today=TODAY))

    def test_startup_empty_and_punctuation_only_bodies_do_not_create_duplicate_hints(self) -> None:
        from agent_project_memory_consolidate import startup_summary_line

        self.assertEqual("", startup_summary_line([], self.project, "moru-hook", today=TODAY))
        records = [self.write("!!!"), self.write("???")]
        self.assertEqual("", startup_summary_line(records, self.project, "moru-hook", today=TODAY))

    def test_startup_counts_disjoint_exact_groups_and_legacy_live_statuses(self) -> None:
        from agent_project_memory_consolidate import startup_summary_line

        records = [self.write("Same advice", scope=scope, status=status)
                   for scope in ("task", "review") for status in ("pending", "approved")]
        self.assertIn("exact_duplicates=2", startup_summary_line(
            records, self.project, "moru-hook", today=TODAY))

    def test_startup_work_grows_linearly_without_building_full_findings(self) -> None:
        from agent_project_memory_consolidate import normalize, startup_summary_line

        records = [{"id": f"{n:016x}", "body": f"note{n}", "source": f"source{n}",
                    "scope": "all", "status": "active", "review_on": "2099-01-01"}
                   for n in range(5000)]
        with mock.patch("agent_project_memory_consolidate.normalize", wraps=normalize) as normalized, \
                mock.patch("agent_project_memory_consolidate.findings", side_effect=AssertionError), \
                mock.patch("agent_project_memory_consolidate._duplicate_groups", side_effect=AssertionError):
            self.assertEqual("", startup_summary_line(records, self.project, "moru-hook", today=TODAY))
        self.assertLessEqual(normalized.call_count, 3 * len(records))


if __name__ == "__main__":
    unittest.main()
