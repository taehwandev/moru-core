"""Whole-round page reports, using in-memory captured checks."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_page_verify import verify
import agy_hook_verify as hook


class PageOutputBatchTests(unittest.TestCase):
    def test_dense_blocked_round_joins_floor_basic_and_observer_without_sending_point_text(self):
        pointer = "input-reaches-controls"
        items = [dict(id=pointer, claim="first"), dict(id="loads-clean", claim="private"),
                 dict(id=pointer, claim="last"), dict(id="other", claim="private")] * 1024
        point = dict(x=-1, y=2, by="private", text="\0{}\n한", reaches=False, invisible=True)
        template = "mobile primary: input at (\0,\0) for the main action lands on invisible <\0> \0"
        for mode, count in (("basic", 257), ("floor", 16384), ("observer", 512)):
            evidence = {"steps": [{"label": "last"}], "consoleErrors": ["error"],
                        "mobileInputProbes": {"primary": [point] * count}}
            if mode == "observer":
                evidence["observerError"] = "lost"
            with patch.object(verify.NativeProbe, "available", return_value=False):
                if mode == "floor":
                    expected = verify._judged_floor(items, evidence)
                else:
                    failing = verify.floor_results(items, evidence)
                    expected = verify.finalize(verify.basic_results(items, evidence, failing), evidence)
            self.assertEqual(expected[0]["claim"], "first" if mode == "observer" else "last")
            self.assertEqual(len(expected[0]["reason"]), 400)
            rows = [{k: v for k, v in expected[i].items() if k != "claim"} for i in (0, 1, 3)]
            rows[0]["reason"] = "\0"
            report = {"count": count, "prefix": [[3, i, template] for i in range(6)]}
            good = dict(rows=rows, report=report)
            run = verify._judged_floor if mode == "floor" else verify.native_basic_round
            for reply in (good, dict(good, report=dict(report, count=True)), dict(good, report=dict(report, prefix=[])),
                          dict(good, rows=[dict(rows[0], reason="forged"), *rows[1:]]),
                          dict(good, rows=[dict(rows[0], verdict="pass"), *rows[1:]]),
                          dict(good, rows=rows[:-1]), dict(good, rows=[None]), None):
                def respond(_, operation, packet):
                    if operation == "page-verify-output" and "report" in packet:
                        return reply
                with patch.object(verify.NativeProbe, "request", side_effect=respond) as send:
                    actual = run(items, evidence)
                    packet = send.call_args_list[0].args[-1]
                    self.assertEqual(packet["mode"], mode)
                    self.assertEqual(packet["report"], ["", "", "", "2" * count, "", ""])
                    self.assertNotIn("private", str(packet))
                    self.assertEqual(send.call_count == 1, reply is good)
                    self.assertEqual(actual, expected if mode == "floor" or reply is good else None)
            evidence["mobileInputProbes"]["primary"][-1] = dict(reaches=False, invisible=True)
            with patch.object(verify.NativeProbe, "request", return_value=good), self.assertRaises(KeyError):
                run(items, evidence)

    def test_dense_blocked_floor_declines_unprojectable_capture_before_export(self):
        points = [dict(x=1, y=2, reaches=False, invisible=True)] * 257
        items = [{"id": "input-reaches-controls"}]
        evidence = {"inputProbes": {"primary": points},
                    "steps": [{"text": ["private frame"]}, {"text": "new"}]}
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify._judged_floor(items, evidence)
        with patch.object(verify.NativeProbe, "request", return_value=None) as send:
            self.assertEqual(verify._judged_floor(items, evidence), expected)
            self.assertIsNone(verify.native_basic_round(items, evidence))
            self.assertNotIn("private frame", str(send.call_args_list))

    def test_large_disclosure_selects_original_indices_and_binds_missing_fields(self):
        hidden = {"id": "hidden", "verdict": "pass", "basis": "unverified", "claim": "private"}
        other = dict(hidden, verdict="fail", basis="unchecked")
        missed = {"id": "dup\0{}", "verdict": "fail", "basis": "unverified"}
        reason = "private\0{}\n- wrong" * 100
        block = [hidden, missed, dict(missed, claim=""), other,
                 dict(missed, reason=reason), dict(missed, claim="last\n", reason="")]
        rows = block * 512
        indices = [6 * n + i for n in range(512) for i in (1, 2, 4, 5)]
        slots = [dict(row, **{k: "\0" for k in ("id", "claim", "reason") if k in row}) for row in rows]
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify.reported_unverified_text(rows)
            text = verify.reported_unverified_text(slots)
        good = {"indices": indices, "text": text}
        for reply in (good, dict(good, indices=[True, *indices[1:]]), dict(good, indices=indices[::-1]),
                      dict(good, indices=indices[1:]), dict(good, text=text.replace("unverified)", "\0)", 1)),
                      dict(good, text=text + "\n"), dict(good, text=text.replace("\0", "{}", 1)),
                      dict(good, stale=True), None):
            with (patch.object(verify.NativeProbe, "request", return_value=reply) as send,
                  patch.object(verify, "_format_unverified_items", wraps=verify._format_unverified_items) as local):
                actual = verify.reported_unverified_text(rows)
                self.assertTrue(actual == expected)
                self.assertEqual(local.call_count, int(reply is not good))
                send.assert_called_once()
                packet = send.call_args.args[-1]
                self.assertEqual(set(packet), {"disclosure", "presence"})
                self.assertEqual(packet["presence"], "001023" * 512)
                self.assertEqual(packet["disclosure"][:6], [[False, True], [True, True], [True, True],
                                                            [True, False], [True, True], [True, True]])
                self.assertNotIn("private", str(packet))

    def test_disclosure_limit_includes_last_item_without_expanding_repeated_reasons(self):
        rows = [dict(id=str(i), verdict="fail", basis="unverified", reason="not seen" * 80)
                for i in range(4096)]
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify.reported_unverified_text(rows)
            text = verify.reported_unverified_text([dict(rows[0], id="\0", reason="\0")] * 4096)
        reply = {"indices": list(range(4096)), "text": text}
        with (patch.object(verify.NativeProbe, "request", return_value=reply) as send,
              patch.object(verify, "_format_unverified_items", side_effect=AssertionError)):
            self.assertTrue(verify.reported_unverified_text(rows) == expected)
            self.assertEqual(send.call_args.args[-1]["presence"], "2" * 4096)
        with patch.object(verify.NativeProbe, "request", side_effect=AssertionError):
            self.assertIn("\n- 4096:", verify.reported_unverified_text(rows + [dict(rows[0], id="4096")]))

    def setUp(self):
        available = patch.object(verify.NativeProbe, "available", return_value=True)
        available.start()
        self.addCleanup(available.stop)
        self.rows = [{"id": "item", "claim": "Visible", "verdict": "fail", "reason": "missing",
                      "basis": "unverified"}]

    def test_large_feedback_binds_private_text_only_after_whole_template_validation(self):
        opaque = "private\0{}\n대상" * 10
        rows = [dict(id="dup", verdict="fail", claim=opaque, reason="broken" * 256),
                dict(id="skip\n\0", verdict="fail", basis="unchecked"),
                dict(id="dup", verdict="fail", claim="{}", basis="unverified", reason="broken" * 256),
                dict(id="ignore", verdict="pass", claim="private")] * 512
        bases = [None, "unchecked", "unverified"] * 512
        slots = [dict(id="\0", verdict="fail", basis=b, claim="\0", reason="\0") for b in bases]
        for render, mode in ((verify.failing_lines, None), (verify.feedback_text, "retry"),
                             (verify.remaining_text, "final")):
            with patch.object(verify.NativeProbe, "available", return_value=False):
                expected, template = render(rows), render(slots)
            payload = {"bases": bases}
            if mode:
                payload["message"] = mode
                good = {"text": template}
                bad = [{"text": ""}, {"text": template.replace("Observed:", "Invented:", 1)},
                       {"text": template[:-1]}, {"text": template.replace("\0", "", 1)}]
            else:
                lines, skipped = template
                good = {"lines": lines, "unchecked": skipped}
                bad = [dict(good, unchecked=skipped[:-1]), dict(good, lines=lines[::-1]),
                       dict(good, unchecked=[None] * len(skipped))]
            for reply in [good, *bad, None, {"text": False}, dict(good, extra=True)]:
                with (patch.object(verify.NativeProbe, "request", return_value=reply) as send,
                      patch.object(verify, "_reference_failing_lines", wraps=verify._reference_failing_lines) as ref):
                    actual = render(rows)
                    self.assertEqual(len(actual), len(expected))
                    self.assertTrue(actual == expected)
                    self.assertEqual(ref.call_count, int(reply is not good))
                    send.assert_called_once_with("--completion-probe", "page-verify-failure-lines", payload)

    def test_feedback_templates_keep_nonblocking_and_distinct_unchecked_order(self):
        rows = [dict(id=str(i), verdict="fail", basis="unchecked") for i in range(4095)] + self.rows
        with patch.object(verify.NativeProbe, "request", return_value={"text": ""}) as send:
            self.assertEqual(verify.remaining_text(rows), "")
            self.assertEqual(send.call_args.args[-1]["bases"], ["unchecked"] * 4095 + ["unverified"])
            with patch.object(verify.NativeProbe, "available", return_value=False):
                expected = verify.failing_lines(rows)
            send.return_value = {"lines": ["- \0: \0 Could not be confirmed (\0); report this as unverified "
                                           "rather than claiming it passed."], "unchecked": ["\0"] * 4095}
            with patch.object(verify, "_reference_failing_lines", side_effect=AssertionError):
                self.assertEqual(verify.failing_lines(rows), expected)

    def test_single_long_failure_rejects_foreign_mode_and_preserves_fallback(self):
        rows = [dict(id="one", verdict="fail", claim="x", reason="한" * 200000, basis="private label")]
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify.feedback_text(rows)
            foreign = verify.remaining_text([dict(rows[0], id="\0", claim="\0", reason="\0")])
        with patch.object(verify.NativeProbe, "request", return_value={"text": foreign}) as send:
            result = verify.feedback_text(rows)
            self.assertTrue(send.call_args.args[-1] == {"bases": [None], "message": "retry"})
            self.assertTrue(result == expected)

    def test_short_round_sends_only_effects_and_restores_each_literal(self):
        for count in (1, 1024):
            rows = [dict(id="private", reason="한\0{}|\n", verdict="pass", basis="unchecked")] * count
            rows[-1] = dict(self.rows[0], id="last", reason="한\0{}\n")
            template = verify._local_table([dict(row, id="\0", reason="\0") for row in rows])
            summary = {"counts": [count - 1, 0, 1, 0], "failing": [count - 1]}
            table = verify._local_table(rows)
            with (self.subTest(count=count), patch.object(verify, "_local_table", side_effect=AssertionError),
                  patch.object(verify.NativeProbe, "request", return_value={"table": template, "summary": summary}) as send):
                self.assertEqual(verify._native_round_report(rows),
                                 (table, (dict(zip(verify._ROUND_BUCKETS, summary["counts"])), ["last"])))
                send.assert_called_once_with("--completion-probe", "page-verify-output", {
                    "mode": "round_slots", "rows": [None] * (count - 1) + ["unverified"],
                })

    def test_project_report_decline_never_reprobes_or_logs_twice(self):
        rows = [dict(id="ok", reason="hidden", verdict="pass"),
                dict(self.rows[0], id="dup"), dict(id="dup", reason="{}\0\n", verdict="fail")]
        table = verify._local_table(rows)
        template = verify._local_table([dict(row, id="\0", reason="\0") for row in rows])
        summary = {"counts": [1, 1, 1, 0], "failing": [1, 2]}
        valid = {"table": template, "summary": summary}
        for reply in (valid, None, dict(valid, table=template.replace("fail", "pass", 1)),
                      dict(valid, summary=dict(summary, failing=[2, 1])),
                      dict(valid, summary=dict(summary, counts=[1, 2, 0, 0]))):
            with (self.subTest(reply=reply), tempfile.TemporaryDirectory() as tmp,
                  patch.dict(verify.os.environ, {"MORU_VERIFY_EFFECT_LOG": str(Path(tmp) / "effect.jsonl")}),
                  patch.object(verify, "find_dist", return_value=Path(tmp)),
                  patch.object(verify, "judge_configured", return_value=False),
                  patch.object(verify, "judge_settings", return_value={"backend": "none", "model": "offline", "effort": "low"}),
                  patch("socket.socket"), patch.object(verify.subprocess, "Popen"), patch("time.sleep"),
                  patch.object(verify, "observe_with_mobile", return_value={}),
                  patch.object(verify, "native_basic_round", return_value=rows),
                  patch.object(verify.NativeProbe, "request", return_value=reply) as send,
                  patch.object(verify, "_local_table", wraps=verify._local_table) as local):
                out = Path(tmp) / "round"
                verify.verify_project(Path(tmp), "offline", out, checklist=[])
                send.assert_called_once_with("--completion-probe", "page-verify-output", {
                    "mode": "round_slots", "rows": [None, "unverified", "contradicted"],
                })
                self.assertEqual(local.call_count, int(reply is not valid))
                self.assertEqual((out / "report.md").read_text(encoding="utf-8"), table)
                self.assertEqual(json.loads((out / "report.json").read_text(encoding="utf-8")), rows)
                line, = (Path(tmp) / "effect.jsonl").read_text(encoding="utf-8").splitlines()
                log = json.loads(line)
                self.assertEqual(log["counts"], dict(zip(verify._ROUND_BUCKETS, summary["counts"])))
                self.assertEqual(log["failing"], ["dup", "dup"])

    def test_oversized_round_shares_the_table_and_summary_without_literals(self):
        block = [dict(id="x\0", verdict="pass", basis="unverified", reason="{}" * 300),
                 dict(id="dup", verdict="fail", reason="bad | \n"),
                 dict(self.rows[0], id="dup", reason="private\0{}"),
                 dict(self.rows[0], id="last", basis="unchecked")]
        rows = block * 1024
        table = verify._local_table(rows)
        template = verify._local_table([dict(r, id="\0", reason="\0") for r in rows])
        summary = {"counts": [1024] * 4, "failing": [i for i in range(4096) if i % 4]}
        expected = (dict(zip(verify._ROUND_BUCKETS, [1024] * 4)), ["dup", "dup", "last"] * 1024)
        with patch.object(verify.NativeProbe, "request", return_value={"table": template, "summary": summary}) as send, \
             patch.object(verify, "_local_table", side_effect=AssertionError):
            result = verify._native_round_report(rows)
            self.assertIsNotNone(result)
            self.assertTrue(result[0] == table)
            self.assertEqual(result[1], expected)
            send.assert_called_once_with("--completion-probe", "page-verify-output", {
                "mode": "round_slots", "rows": [None, "contradicted", "unverified", "unchecked"] * 1024,
            })
            self.assertTrue(verify.render(rows) == table)
        with patch.object(verify.NativeProbe, "request", side_effect=AssertionError):
            self.assertIsNone(verify._native_round_report(rows + [block[0]]))

    def test_wide_round_declines_stale_positions_counts_and_unsafe_table_text(self):
        rows = [dict(id="한글", verdict="pass", reason="한" * 133334), dict(self.rows[0])]
        table = verify._local_table(rows)
        template = verify._local_table([dict(r, id="\0", reason="\0") for r in rows])
        summary = {"counts": [1, 0, 1, 0], "failing": [1]}
        valid = {"table": template, "summary": summary}
        for reply in (valid, dict(valid, table=template.replace("pass", "fail")),
                      dict(valid, table=template.replace("\0", "{x}", 1)), dict(valid, table=template[:-1]),
                      dict(valid, summary=dict(summary, failing=[True])),
                      dict(valid, summary=dict(summary, counts=[1, 1, 0, 0])), None):
            with patch.object(verify.NativeProbe, "request", return_value=reply) as send:
                result = verify._native_round_report(rows)
                self.assertEqual(send.call_args.args[-1], {"mode": "round_slots", "rows": [None, "unverified"]})
                if reply is valid:
                    self.assertTrue(result[0] == table)
                else:
                    self.assertIsNone(result)
                self.assertTrue(verify.render(rows) == table)

    def test_repeated_report_reasons_stay_local_and_preserve_last_row(self):
        reason = "observer failed: " + "x" * 330
        results = [dict(self.rows[0], reason=reason)] * 1025
        table = verify._local_table(results)
        template = verify._local_table([dict(self.rows[0], id="\0", reason="\0")] * 1025)
        summary = {"counts": [0, 0, 1025, 0], "failing": list(range(1025))}
        with (patch.object(verify.NativeProbe, "request", return_value={"table": template, "summary": summary}) as send,
              patch.object(verify, "_local_table", side_effect=AssertionError)):
            self.assertEqual(verify._native_round_report(results)[0], table)
            payload = {"mode": "round_slots", "rows": ["unverified"] * 1025}
            send.assert_called_once_with("--completion-probe", "page-verify-output", payload)
            send.reset_mock()
            self.assertEqual(verify.render(results), table)
            send.assert_called_once_with("--completion-probe", "page-verify-output", payload)
        self.assertEqual(results[-1]["reason"], reason)

    def test_large_round_keeps_duplicate_failure_ids_and_declines_partial_output(self):
        results = [dict(id="x", verdict="pass", reason="ok", claim="private")] * 1024
        results[512] = dict(self.rows[0], reason="한글\0{}\n| fail |")
        results.append(dict(self.rows[0], basis="unchecked", reason="later"))
        with patch.object(verify.NativeProbe, "available", return_value=False):
            table = verify.render(results)
        ids = ["item", "item"]
        counts = [1023, 0, 1, 1]
        template = verify._local_table([dict(row, id="\0", reason="\0") for row in results])
        summary = {"counts": counts, "failing": [512, 1024]}
        reply = {"table": template, "summary": summary}
        for value in (reply, dict(reply, table=template.rsplit("\n", 1)[0]),
                      dict(reply, table=template.replace("fail", "pass", 1)),
                      dict(reply, summary=dict(summary, counts=[1023, 1, 0, 1])),
                      dict(reply, summary=dict(summary, failing=[511, 1024])),
                      dict(reply, summary=dict(summary, failing=[1024, 512])),
                      {"table": table, "summary": {"counts": counts, "failing": ids}}, None):
            with (patch.object(verify.NativeProbe, "request", return_value=value) as send,
                  patch.object(verify, "_local_table", wraps=verify._local_table) as local):
                expected = (table, (dict(zip(verify._ROUND_BUCKETS, counts)), ids)) if value is reply else None
                self.assertEqual(verify._native_round_report(results), expected)
                send.assert_called_once_with("--completion-probe", "page-verify-output", {
                    "mode": "round_slots", "rows": [None] * 512 + ["unverified"] + [None] * 511 + ["unchecked"],
                })
                send.reset_mock()
                self.assertEqual(verify.render(results), table)
                self.assertEqual(local.call_count, int(value is not reply))
                send.assert_called_once()

    def test_large_checklists_share_verdict_classes_and_restore_local_identity(self):
        pointer = "input-reaches-controls"
        results = [{"id": f"local-{i}", "verdict": "fail", "reason": str(i), "claim": [i]}
                   for i in range(4096)]
        results[1].update(id=pointer)
        results[2].update(verdict="unobserved", reason="timeout")
        results[3].update(basis="unchecked")
        results[-1].update(id=pointer)
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify.finalize(results, {})
        reply = [{"id": "0", "verdict": "fail", "basis": "contradicted", "reason": ""},
                 {"id": pointer, "verdict": "fail", "basis": "unverified", "reason": "unverified: input was not probed"},
                 {"id": "2", "verdict": "fail", "basis": "unverified", "reason": "unverified: "},
                 {"id": "3", "verdict": "fail", "basis": "unchecked", "reason": ""}]
        for row, indices in zip(reply, [[0, *range(4, 4095)], [1, 4095], [2], [3]]):
            row["indices"] = indices
        with patch.object(verify.NativeProbe, "request", return_value={"rows": reply}) as send:
            actual = verify.native_finalized(results, [], False)
            self.assertEqual(actual, expected)
            self.assertIs(actual[-1]["claim"], results[-1]["claim"])
            send.assert_called_once()
            wire = send.call_args.args[-1]["rows"]
            self.assertEqual(send.call_args.args[-1]["mode"], "verdict_groups")
            self.assertEqual(len(wire), 4096)
            self.assertEqual(wire[1:4], [[True, "fail", None], [False, "unobserved", None],
                                        [False, "fail", "unchecked"]])
            self.assertNotIn("local-", str(wire))
            self.assertNotIn("timeout", str(wire))
            reply.reverse()
            self.assertIsNone(verify.native_finalized(results, [], False))
            send.reset_mock()
            self.assertIsNone(verify.native_finalized(results + results[:1], [], False))
            send.assert_not_called()

    def test_distinct_unobserved_reasons_stay_local_and_bad_positions_decline(self):
        results = [dict(id="duplicate", verdict="unobserved", reason=f"private-{i}" + "🧪" * 410)
                   for i in range(129)]
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify.finalize(results, {})
        row = dict(id="0", verdict="fail", basis="unverified", reason="unverified: ",
                   indices=list(range(129)))
        with patch.object(verify.NativeProbe, "request", return_value={"rows": [row]}) as send:
            self.assertEqual(verify.finalize(results, {}), expected)
            send.assert_called_once()
            self.assertNotIn("private", str(send.call_args))
            for bad in (dict(row, indices=[True, *range(1, 129)]), dict(row, indices=list(range(128))),
                        dict(row, indices=[0, *range(129)]), dict(row, indices=[129]),
                        dict(row, indices=list(reversed(range(129)))), dict(row, reason="wrong"),
                        dict(row, verdict="pass"), dict(row, claim="injected")):
                send.return_value = {"rows": [bad]}
                self.assertIsNone(verify.native_finalized(results, [], False))
            send.return_value = None
            self.assertEqual(verify.finalize(results, {}), expected)

    def test_grouped_pointer_facts_override_judge_and_never_accept_false_clear(self):
        pointer = "input-reaches-controls"
        rows = [dict(id=pointer, verdict="unobserved", reason="judge", basis="unchecked")] * 129
        reply = dict(id=pointer, verdict="pass", basis="unchecked", indices=list(range(129)),
                     reason="no invisible element sat over the probed controls or scene")
        masks = ["1", "", "", "", "", ""]
        with patch.object(verify.NativeProbe, "request", return_value={"rows": [reply]}) as send:
            actual = verify.native_finalized(rows, [], True, masks=masks)
            self.assertEqual(send.call_args.args[-1]["groups"], masks)
            self.assertEqual((actual[-1]["verdict"], actual[-1]["basis"]), ("pass", "unchecked"))
            self.assertIsNone(verify.native_finalized(rows, ["blocked"], True))
            self.assertIsNone(verify.native_finalized(rows, [], False))
            reply.update(verdict="fail", reason="blocked")
            self.assertEqual(verify.native_finalized(rows, ["blocked"], True)[0]["reason"], "blocked")
            rows[-1] = dict(rows[-1], verdict="pass")
            self.assertIsNone(verify.native_finalized(rows, ["blocked"], True))

    def test_long_finalization_restores_local_reasons_and_checks_pointer_text(self):
        original = "界" * 401000
        rows = [{"id": "a", "verdict": "pass", "reason": original},
                {"id": "b", "verdict": "fail", "reason": original},
                {"id": "c", "verdict": "unobserved", "reason": original},
                {"id": "input-reaches-controls", "verdict": "pass", "reason": original}]
        reply = [{"id": "a", "verdict": "pass", "reason": ""},
                 {"id": "b", "verdict": "fail", "basis": "contradicted", "reason": ""},
                 {"id": "c", "verdict": "fail", "basis": "unverified", "reason": "unverified: " + original[:388]},
                 {"id": rows[-1]["id"], "verdict": "fail", "basis": "contradicted", "reason": original[:400]}]
        with patch.object(verify.NativeProbe, "request", return_value={"rows": reply}) as probe:
            actual = verify.native_finalized(rows, [original], False)
            self.assertEqual([r["reason"] for r in actual], [original, original, reply[2]["reason"], original[:400]])
            payload = probe.call_args.args[-1]
            self.assertEqual(payload["invisible_blockers"], [original[:400]])
            self.assertEqual([r["reason"] for r in payload["rows"]], ["", "", original[:388], ""])
            reply[-1]["reason"] = "unrelated"
            self.assertIsNone(verify.native_finalized(rows, [original], False))
            self.assertTrue(all(r["reason"] == original for r in rows))

    def test_single_capture_and_long_blockers_send_only_visible_floor_data(self):
        steps = [{"label": "first", "text": "private", "screenshot": "private.jpg", "shotHash": "private"}]
        errors = ["界" * 160 + "private"]
        for size in (0, 397, 398, 399, 400, 401):
            lines = ["🧪" * size, "x" * 450, "private"]
            data = verify._floor_payload([], {}, steps, errors, lines)
            self.assertEqual(data["steps"], [{"label": "first"}])
            self.assertEqual(data["first_console_error"], errors[0][:160])
            self.assertEqual("; ".join(data["invisible_blockers"])[:400], "; ".join(lines)[:400])
            self.assertNotIn("private", str(data))
        self.assertEqual(verify._floor_payload([], {}, [{}], [], [])["steps"], [{}])
        self.assertEqual(steps[0]["text"], "private")

    def test_basic_round_reuses_decisions_with_last_failure_metadata_only(self):
        items = [{"id": key, "claim": claim} for claim in ("first", "last")
                 for key in ("loads-clean", "other", "action-responds")]
        for error in (None, "界" * 500, "a" * 401000):
            evidence = {"steps": [{"label": "start"}], "consoleErrors": ["bad"], "observerError": error}
            with patch.object(verify.NativeProbe, "available", return_value=False):
                failures = verify.floor_results(items, evidence)
                expected = verify.finalize(verify.basic_results(items, evidence, failures), evidence)
            self.assertEqual(expected[0]["claim"], "first" if error else "last")
            rows = [{key: value for key, value in row.items() if key != "claim"} for row in expected[:3]]
            with patch.object(verify.NativeProbe, "request", return_value={"rows": rows}) as probe:
                self.assertEqual(verify.native_basic_round(items, evidence), expected)
                self.assertEqual(probe.call_args.args[-1]["items"], [{"id": item["id"]} for item in items[:3]])
                if error:
                    data = probe.call_args.args[-1]
                    self.assertEqual(data["mode"], "observer")
                    self.assertEqual(data["observer_error"], error[:371])
                    self.assertNotIn("steps", data)
                    probe.return_value = {"rows": [dict(row, reason="wrong") for row in rows]}
                    self.assertIsNone(verify.native_basic_round(items, evidence))
                for bad in (rows[:2], rows[::-1], rows * 2, [{**rows[0], "claim": "wrong"}, *rows[1:]]):
                    probe.return_value = {"rows": bad}
                    self.assertIsNone(verify.native_basic_round(items, evidence))

    def test_large_floor_roles_keep_individual_claims_and_last_failure_metadata(self):
        items = [{"id": "loads-clean", "claim": "first"}, {"id": "other", "claim": "literal"}]
        items.extend(dict(id=f"private-{i}", claim=i) for i in range(4093))
        items.append({"id": "loads-clean", "claim": "last"})
        evidence = {"steps": [{"label": "start"}], "consoleErrors": ["broken"]}
        with patch.object(verify.NativeProbe, "available", return_value=False):
            failures = verify.floor_results(items, evidence)
            basic = verify.finalize(verify.basic_results(items, evidence, failures), evidence)
            skipped = verify._judged_floor(items, evidence)
        for check, expected in ((verify.native_basic_round, basic), (verify._judged_floor, skipped)):
            rows = [{k: v for k, v in row.items() if k != "claim"} for row in expected[:2]]
            with patch.object(verify.NativeProbe, "request", return_value={"rows": rows}) as send:
                self.assertEqual(check(items, evidence), expected)
                send.assert_called_once()
                self.assertNotIn("private-", str(send.call_args))
                self.assertEqual(expected[0]["claim"], "last")
                self.assertEqual(expected[-2]["claim"], 4092)
        with patch.object(verify.NativeProbe, "request", return_value={"rows": [
                dict(id=k, verdict="pass", reason="clear") for k in ("loads-clean", "other")]}):
            self.assertIsNone(verify.native_basic_round(items, evidence))

    def test_dense_blocker_reports_bound_rendering_without_losing_tail_diagnostics(self):
        from test_page_verify import verify_evidence as evidence_module

        point = dict(x=1, y=2, by="div", text="private \0{}\n한", reaches=False, invisible=True)
        evidence = {"inputProbes": {"primary": [point, {}], "canvasRunning": point},
                    "mobileInputProbes": {"canvasInitial": [point] * 16381}}
        target = {"id": "input-reaches-controls"}
        with patch.object(verify.NativeProbe, "available", return_value=False):
            full = verify.invisible_blockers(evidence)
        self.assertEqual(len(full), 16383)
        reason = "; ".join(full)[:400]
        failed = dict(target, verdict="fail", reason=reason)
        templates = [
            "desktop primary: input at (\0,\0) for the main action lands on invisible <\0> \0",
            "desktop canvasRunning: input at (\0,\0) for the scene lands on invisible <\0> \0",
            "mobile canvasInitial: input at (\0,\0) for the scene lands on invisible <\0> \0",
        ]
        prefix = [[0, 0, templates[0]], [2, 0, templates[1]]] + [[4, i, templates[2]] for i in range(4)]
        valid = {"count": len(full), "prefix": prefix}

        def respond(_, operation, packet):
            if operation == "page-verify-pointer-occlusion":
                self.assertEqual(packet, {"report": ["21", "", "2", "", "2" * 16381, ""]})
                return valid
            if operation == "page-verify-basic-round":
                self.assertEqual("; ".join(packet["invisible_blockers"])[:400], reason)
                return {"rows": [dict(failed, basis="contradicted")]}
            return None

        with patch.object(verify.NativeProbe, "request", side_effect=respond), \
             patch.object(evidence_module, "_blocker_lines", side_effect=AssertionError("rendered all")), \
             patch.object(evidence_module, "_native_occluded_indices", side_effect=AssertionError("full list")):
            self.assertEqual(verify.floor_results([target], evidence), [failed])
            self.assertEqual(verify.native_basic_round([target], evidence), [dict(failed, basis="contradicted")])
            self.assertEqual(verify.settle_input_items([target], evidence), [failed])
            self.assertEqual(verify.finalize([target], evidence), [dict(failed, basis="contradicted")])
            self.assertEqual(verify._judged_floor([target], evidence), [dict(failed, basis="contradicted")])
        with patch.object(verify.NativeProbe, "request", return_value=valid):
            self.assertEqual(verify.invisible_blockers(evidence), full)

    def test_dense_blocker_reports_reject_missing_false_or_unsafe_positions(self):
        point = dict(x=1, y=2, by="div", text="x", reaches=False, invisible=True)
        evidence = {"inputProbes": {"primary": [point] * 257}}
        target = {"id": "input-reaches-controls"}
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify.floor_results([target], evidence)
        template = "desktop primary: input at (\0,\0) for the main action lands on invisible <\0> \0"
        prefix = [[0, i, template] for i in range(6)]
        for count, rows in ((0, []), (257, prefix[:1]), (257, prefix[::-1]),
                            (257, [[False, 0, template], *prefix[1:]]),
                            (257, [[0, 0, "{}"], *prefix[1:]])):
            with patch.object(verify.NativeProbe, "request", return_value={"count": count, "prefix": rows}) as send:
                self.assertEqual(verify.floor_results([target], evidence), expected)
                self.assertIn("report", send.call_args_list[0].args[-1])
        evidence["inputProbes"]["primary"][-1] = dict(reaches=False, invisible=True)
        with patch.object(verify.NativeProbe, "request", return_value=None):
            with self.assertRaises(KeyError):
                verify.floor_results([target], evidence)

    def test_clear_probe_groups_share_basic_and_judged_floor_requests(self):
        items = [{"id": "input-reaches-controls"}]
        evidence = {"inputProbes": {"primary": {"reaches": True, "text": "private"}},
                    "mobileInputProbes": {"canvasRunning": [{"reaches": False}]}}
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify.finalize(verify.basic_results(items, evidence, []), evidence)
        for check, mode, rows in ((verify.native_basic_round, "basic", expected),
                                  (verify._judged_floor, "floor", [])):
            with patch.object(verify.NativeProbe, "request", return_value={"rows": rows}) as send:
                self.assertEqual(check(items, evidence), rows)
                send.assert_called_once()
                payload = send.call_args.args[-1]
                self.assertEqual(payload["mode"], mode)
                self.assertEqual(payload["groups"], ["1", "", "", "", "", "0"])
                self.assertNotIn("private", str(payload))
        evidence["mobileInputProbes"]["canvasRunning"][0].update(invisible=True, x=1, y=2)
        with patch.object(verify.NativeProbe, "request", return_value=None) as send:
            self.assertEqual(verify._judged_floor(items, evidence)[0]["basis"], "contradicted")
            self.assertEqual(send.call_args_list[0].args[1], "page-verify-pointer-occlusion")

    def test_blocked_finalization_keeps_local_details_and_group_coverage_in_one_request(self):
        pointer = "input-reaches-controls"
        point = dict(x=11, y=22, by="private-node", text="private \0{}\n한", reaches=False, invisible=True)
        template = "mobile primary: input at (\0,\0) for the main action lands on invisible <\0> \0"
        for size, count in ((2, 1), (4096, 16384)):
            results = [dict(id=pointer, verdict="pass", reason="private", basis="unchecked", claim=i)
                       for i in range(size)]
            results[1] = dict(id="private-id", verdict="unobserved", reason="private-" + "🧪" * 500)
            evidence = {"mobileInputProbes": {"primary": [point] * count}}
            with patch.object(verify.NativeProbe, "available", return_value=False):
                expected = verify.finalize(results, evidence)
            self.assertEqual(expected[0]["verdict"], "fail")
            self.assertEqual(expected[0]["basis"], "unchecked")
            report = {"count": count, "prefix": [[3, i, template] for i in range(min(6, count))]}
            first = dict(id=pointer, verdict="fail", basis="unchecked", reason="\0", indices=[0, *range(2, size)])
            second = dict(id="1", verdict="fail", basis="unverified", reason="unverified: ", indices=[1])
            reply = {"rows": [first, second], "report": report}
            for value in (reply, dict(reply, report=dict(report, count=0)), dict(reply, report=dict(report, prefix=[])),
                          dict(reply, rows=[dict(first, verdict="pass"), second]),
                          dict(reply, rows=[dict(first, reason="stale"), second]),
                          dict(reply, rows=[first, dict(second, indices=[0])]), None):
                def respond(_, op, data):
                    if data.get("mode") == "blocked_verdicts":
                        return value
                with patch.object(verify.NativeProbe, "request", side_effect=respond) as send:
                    self.assertEqual(verify.finalize(results, evidence), expected)
                    packet = send.call_args_list[0].args[-1]
                    self.assertEqual(packet["mode"], "blocked_verdicts")
                    self.assertEqual(packet["report"], ["", "", "", "2" * count, "", ""])
                    self.assertNotIn("private", str(packet))
                    self.assertEqual(send.call_count == 1, value is reply)
            evidence["mobileInputProbes"]["primary"][-1] = dict(reaches=False, invisible=True, x=0)
            with patch.object(verify.NativeProbe, "request", return_value=None), self.assertRaises(KeyError):
                verify.finalize(results, evidence)

    def test_clear_pointer_facts_join_final_verdicts_and_observer_failure(self):
        evidence = {"inputProbes": {"primary": {"reaches": True, "text": "private"}},
                    "observerError": "lost"}
        items = [{"id": "input-reaches-controls"}]
        screen = [dict(items[0], verdict="fail", reason="judge")]
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify.finalize(screen, evidence)
        for mode, check, rows in (("finalized", verify.finalize, screen),
                                  ("observer", verify.native_basic_round, items)):
            with patch.object(verify.NativeProbe, "request", return_value={"rows": expected}) as send:
                self.assertEqual(check(rows, evidence), expected)
                send.assert_called_once()
                payload = send.call_args.args[-1]
                self.assertEqual(payload["mode"], mode)
                self.assertEqual(payload["groups"], ["1", "", "", "", "", ""])
                self.assertNotIn("private", str(payload))
        with patch.object(verify.NativeProbe, "request", return_value=None):
            self.assertEqual(verify.finalize(screen, evidence), expected)

    def test_observer_failure_rejects_pointer_success_without_probes(self):
        item = {"id": "input-reaches-controls"}
        success = {**item, "verdict": "pass", "reason": "clear"}
        with patch.object(verify.NativeProbe, "request", return_value={"rows": [success]}):
            self.assertIsNone(verify.native_basic_round([item], {"observerError": "lost"}))

    def test_long_judged_floor_does_not_rebuild_accepted_rows_or_lose_failures(self):
        items = [{"id": "action-responds"}, {"id": "other"}]
        steps = [{"label": "first", "text": "private"}] * 1024 + [{"label": "end", "text": "private"}]
        evidence = {"steps": steps, "primaryAction": True, "secondaryControls": []}
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify._judged_floor(items, evidence)
        with patch.object(verify.NativeProbe, "request", return_value={"rows": []}):
            self.assertEqual(verify._judged_floor(items, evidence), expected)
        for change, rows in [({}, expected), ({"shotHash": "new"}, [])]:
            steps[-1].update(change)
            with (patch.object(verify.NativeProbe, "request", return_value={"rows": rows}) as send,
                  patch.object(verify, "_floor_reference", side_effect=AssertionError("recomputed"))):
                self.assertEqual(verify._judged_floor(items, evidence), rows)
                send.assert_called_once()
                self.assertNotIn("private", str(send.call_args.args[-1]))

    def test_floor_settles_once_and_declines_incomplete_rows(self):
        items = [{"id": "loads-clean"}, {"id": "other"}]
        evidence = {"steps": [{"label": "first"}], "consoleErrors": ["broken"]}
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify._judged_floor(items, evidence)
        self.assertEqual("unchecked", expected[1]["basis"])
        for rows in (expected, [], expected[::-1], expected[:1], None):
            with (patch.object(verify, "_verdict_blockers", return_value=[]) as blockers,
                  patch.object(verify.NativeProbe, "request", side_effect=lambda _, op, data:
                               {"rows": rows} if data.get("mode") == "floor" else None) as send):
                actual = verify._judged_floor(items, evidence if rows != [] else {})
                self.assertEqual([] if rows == [] else expected, actual)
                if rows in (expected, []):
                    blockers.assert_called_once()
                    self.assertEqual(1, send.call_count)

    def test_judged_floor_keeps_claims_local_and_restores_duplicate_failures(self):
        items = [{"id": key, "claim": claim} for claim in ("first", "last")
                 for key in ("loads-clean", "later")]
        evidence = {"steps": [{"label": "start"}], "consoleErrors": ["broken"]}
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify._judged_floor(items, evidence)
        rows = [{k: v for k, v in row.items() if k != "claim"} for row in expected[:2]]
        with patch.object(verify.NativeProbe, "request", return_value={"rows": rows}) as probe:
            self.assertEqual(verify._judged_floor(items, evidence), expected)
            self.assertEqual(probe.call_count, 1)
            self.assertEqual(probe.call_args.args[-1]["floor"]["items"], [{"id": "loads-clean"}, {"id": "later"}])
        with patch.object(verify.NativeProbe, "request", side_effect=lambda _, op, data:
                          {"rows": [{**rows[0], "claim": "bad"}, rows[1]]} if data.get("mode") == "floor" else None):
            self.assertEqual(verify._judged_floor(items, evidence), expected)

    def test_floor_does_not_hide_observed_failure_or_allow_judging(self):
        cases = [
            ("loads-clean", {"steps": [{"label": "first"}], "consoleErrors": ["broken"]}),
            ("action-responds", {"steps": [{"label": "a"}, {"label": "b"}],
                                 "primaryAction": True, "secondaryControls": []}),
        ]
        for key, evidence in cases:
            items = [{"id": key}]
            hidden = [{**items[0], "verdict": "fail", "basis": "unchecked", "reason": "ignored"}]
            for rows in ([], hidden):
                with patch.object(verify.NativeProbe, "request", side_effect=lambda _, op, data:
                                  {"rows": rows} if op == "page-verify-output" else None):
                    result = verify._judged_floor(items, evidence)
                    self.assertEqual("contradicted", result[0]["basis"])
                    self.assertEqual("fail", result[0]["verdict"])

    def test_skipped_retry_shares_only_unchecked_items_after_large_floor_declines(self):
        items = [dict(id="other", claim="first"), dict(id="0", claim="private"),
                 dict(id="input-reaches-controls"), dict(id="other", claim="last")] * 1024
        failures = [dict(items[0], verdict="fail", reason="first")] * 1024
        failures[-1] = dict(items[-1], verdict="fail", reason="last")
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify._skipped_round(items, failures, {})
        self.assertEqual(expected[0]["claim"], "last")
        self.assertEqual(expected[1]["basis"], "unchecked")
        rows = [{k: v for k, v in row.items() if k != "claim"} for row in expected[:3]]
        rows[0]["id"], rows[1]["id"] = "0", "other"
        for candidate in (rows, rows[::-1], rows[1:], None):
            with patch.object(verify.NativeProbe, "request", side_effect=lambda _, op, data:
                              {"rows": candidate} if data.get("mode") == "skipped" else None) as send:
                self.assertEqual(verify._skipped_round(items, failures, {}), expected)
                if candidate == rows:
                    send.assert_called_once()
                    payload = send.call_args.args[-1]
                    self.assertEqual(len(payload["items"]), 3)
                    self.assertEqual(payload["failures"], [{"id": "0", "verdict": "fail", "reason": "last"}])
                    self.assertNotIn("private", str(payload))

    def test_skipped_round_rejects_fabricated_pointer_pass_and_foreign_metadata(self):
        items = [{"id": "a", "claim": "private"}, {"id": "input-reaches-controls", "claim": "local"}]
        failures = [{**items[0], "verdict": "fail", "reason": "bad", "claim": "last"}]
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify._skipped_round(items, failures, {})
        clean = [{k: v for k, v in row.items() if k != "claim"} for row in expected]
        for pointer in (clean[1], {**clean[1], "verdict": "pass"}, {**clean[1], "claim": "injected"}):
            with patch.object(verify.NativeProbe, "request", side_effect=lambda _, op, data:
                              {"rows": [clean[0], pointer]} if data.get("mode") == "skipped" else None) as probe:
                self.assertEqual(verify._skipped_round(items, failures, {}), expected)
                self.assertNotIn("claim", str(probe.call_args_list[0]))
                if pointer == clean[1]:
                    probe.assert_called_once()

    def test_unchecked_round_skips_later_probes_when_complete(self):
        items = [{"id": "a"}, {"id": "b"}]
        failures = [{"id": "a", "verdict": "fail", "reason": why} for why in ("first", "last")]
        expected = [{**failures[-1], "basis": "contradicted"},
                    {"id": "b", "verdict": "fail", "basis": "unchecked",
                     "reason": "not checked yet: a basic check failed, fix that first"}]
        for reply in ({"rows": expected}, None, {"rows": expected[::-1]}, {"rows": [{}]}):
            with (self.subTest(reply=reply),
                  patch.object(verify.NativeProbe, "request", side_effect=lambda _, op, data:
                               reply if op == "page-verify-output" else None) as send):
                self.assertEqual(expected, verify._skipped_round(items, failures, {}))
                if reply == {"rows": expected}:
                    send.assert_called_once_with("--completion-probe", "page-verify-output", {
                        "mode": "skipped", "items": items, "failures": failures,
                        "invisible_blockers": [], "probed": False,
                    })

    def test_cli_binds_large_table_and_disclosure_in_one_private_round(self):
        passed = dict(id="dup", verdict="pass", reason="observer failed: ignored")
        skipped = dict(passed, verdict="fail", basis="unchecked")
        missed = dict(id="dup\0", verdict="fail", basis="unverified", reason="private {}\0\n한" * 20)
        for tail, failed in ((passed, False), (dict(missed, reason="observer failed: x"), True),
                             (dict(missed, basis="contradicted"), True)):
            rows = [passed, skipped, missed, dict(missed, claim="{}\n")] * 1024
            rows[-1] = tail
            indices = [i for i, row in enumerate(rows) if row.get("basis") == "unverified"]
            slots = [dict(row, id="\0", reason="\0", claim="\0") for row in rows]
            with patch.object(verify.NativeProbe, "available", return_value=False):
                expected = verify._cli_output(rows)
            self.assertEqual(expected[2], int(failed))
            table = verify._local_table(slots)
            summary = verify._format_unverified_items([slots[i] for i in indices])
            good = {"indices": indices, "failed": failed, "table": table, "summary": summary}
            with patch.object(verify.NativeProbe, "request", return_value=good) as send, \
                 patch.object(verify, "_local_table", side_effect=AssertionError), \
                 patch.object(verify, "_format_unverified_items", side_effect=AssertionError):
                self.assertTrue(verify._cli_output(rows) == expected)
                send.assert_called_once()
                packet = send.call_args.args[-1]
                self.assertEqual(packet["mode"], "cli_slots")
                self.assertEqual(packet["rows"][:3], [[False, False, False, True],
                                                      [True, False, True, True], [True, True, False, False]])
                self.assertNotIn("private", str(packet))
            for bad in (dict(good, indices=indices[:-1]), dict(good, failed=not failed),
                        dict(good, table=table.replace("fail", "pass", 1)),
                        dict(good, summary=summary.replace("\0", "{}", 1)), dict(good, summary="")):
                with patch.object(verify.NativeProbe, "request", side_effect=lambda _, op, data:
                                  bad if data.get("mode") == "cli_slots" else None):
                    self.assertTrue(verify._cli_output(rows) == expected)

    def test_cli_all_or_no_disclosures_and_untyped_fallback(self):
        for unknown in (True, False):
            row = dict(self.rows[0], verdict="fail" if unknown else "pass", reason="x" * 65537)
            slot = dict(row, id="\0", claim="\0", reason="\0")
            reply = {"table": verify._local_table([slot]), "indices": [0] if unknown else [],
                     "summary": verify._format_unverified_items([slot] if unknown else []), "failed": unknown}
            expected = (verify._local_table([row]), verify._format_unverified_items([row] if unknown else []),
                        int(unknown))
            with patch.object(verify.NativeProbe, "request", return_value=reply), \
                 patch.object(verify, "_local_table", side_effect=AssertionError):
                self.assertEqual(verify._cli_output([row]), expected)
        rows = [dict(row, id=9, verdict="fail", claim=None)]
        with patch.object(verify.NativeProbe, "request", return_value={"indices": [0], "failed": True}) as send:
            self.assertEqual(verify._cli_output(rows), (verify._local_table(rows),
                                                       verify._format_unverified_items(rows), 1))
            self.assertEqual(send.call_args.args[-1]["mode"], "cli_plan")

    def test_large_cli_keeps_private_text_local_and_recovers_from_bad_indices(self):
        passing = {"id": "ok", "verdict": "pass", "reason": "private"}
        for reason, failed in (("missing", False), ("observer failed: timeout", True)):
            rows = [passing] * 1024 + [dict(self.rows[0], reason=reason)]
            with patch.object(verify.NativeProbe, "available", return_value=False):
                expected = verify._cli_output(rows)
            self.assertEqual(expected[2], int(failed))
            valid = {"indices": [1024], "failed": failed}
            with patch.object(verify.NativeProbe, "request", return_value=valid) as send:
                self.assertEqual(verify._cli_output(rows), expected)
                send.assert_called_once_with("--completion-probe", "page-verify-output", {
                    "mode": "cli_slots", "rows": [[False] * 4] * 1024 + [[True, True, False, failed]],
                })
            for bad in (None, dict(valid, indices=[]), dict(valid, indices=[0]), dict(valid, failed=False),
                        dict(valid, indices=[True]), dict(valid, indices=[1025]),
                        dict(valid, indices=[1024, 1024]), dict(valid, failed=int(failed))):
                with patch.object(verify.NativeProbe, "request",
                                  side_effect=lambda _, op, data: bad if data.get("mode") == "cli_slots" else None):
                    self.assertEqual(verify._cli_output(rows), expected)

    def test_cli_long_text_uses_only_signals_and_rejects_spurious_failure(self):
        rows = [{"id": "ok", "verdict": "pass", "reason": "비" * 65537},
                dict(self.rows[0], reason="missing")]
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify._cli_output(rows)
        self.assertEqual(expected[2], 0)
        for failed in (False, True):
            with patch.object(verify.NativeProbe, "request", side_effect=lambda _, op, data:
                              {"indices": [1], "failed": failed} if data.get("mode") == "cli_slots" else None) as send:
                self.assertEqual(verify._cli_output(rows), expected)
                if not failed:
                    send.assert_called_once_with("--completion-probe", "page-verify-output", {
                        "mode": "cli_slots", "rows": [[False] * 4, [True, True, False, False]],
                    })
        with patch.object(verify.NativeProbe, "request", return_value={"indices": [], "all_unverified": False}):
            self.assertEqual(verify.unverified_items(rows), rows[1:])

    def test_cli_uses_byte_budget_and_checks_short_report_disclosures(self):
        passed = dict(id="ok", verdict="pass", reason="한" * 21846)
        with patch.object(verify.NativeProbe, "request", return_value={"indices": [], "failed": False}) as send:
            self.assertEqual(verify._cli_output([passed]), (verify._local_table([passed]), "", 0))
            send.assert_called_once_with("--completion-probe", "page-verify-output", {
                "mode": "cli_slots", "rows": [[False] * 4],
            })
        for reason, failed in (("missing", False), ("observer failed: timeout", True)):
            rows = [dict(passed, reason="ok"), dict(self.rows[0], reason=reason)]
            expected = verify._local_table(rows), verify._format_unverified_items(rows[1:]), int(failed)
            slots = [dict(row, id="\0", reason="\0", claim="\0") for row in rows]
            good = dict(indices=[1], failed=failed, table=verify._local_table(slots),
                        summary=verify._format_unverified_items(slots[1:]))
            for reply in (dict(good, summary=""), dict(good, failed=not failed), dict(good, indices=[0]),
                          dict(good, table=good["table"].replace("fail", "pass")),
                          dict(good, table=good["table"].rsplit("\n", 1)[0])):
                with patch.object(verify.NativeProbe, "request", return_value=reply) as send:
                    self.assertEqual(verify._cli_output(rows), expected)
                    send.assert_called_once_with("--completion-probe", "page-verify-output", {
                        "mode": "cli_slots", "rows": [[False] * 4, [True, True, False, failed]],
                    })

    def test_cli_table_disclosure_and_exit_share_one_probe(self):
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = (verify.render(self.rows), verify.reported_unverified_text(self.rows), 1)
        slots = [dict(self.rows[0], id="\0", reason="\0", claim="\0")]
        success = {"table": verify._local_table(slots), "summary": verify._format_unverified_items(slots),
                   "failed": True, "indices": [0]}
        for reply in (success, None, {**success, "failed": 0}, {**success, "table": ""}):
            with (self.subTest(reply=reply),
                  patch.object(verify.NativeProbe, "request", return_value=reply) as send,
                  patch.object(verify, "_local_table", wraps=verify._local_table) as local):
                self.assertEqual(expected, verify._cli_output(self.rows))
                send.assert_called_once_with("--completion-probe", "page-verify-output", {
                    "mode": "cli_slots", "rows": [[True, True, False, False]],
                })
                if reply is success:
                    local.assert_not_called()

    def test_cli_unsupported_reasons_and_empty_round_stay_local(self):
        rows = [dict(self.rows[0], reason=None)]
        with patch.object(verify.NativeProbe, "request") as send:
            self.assertEqual(verify._cli_output(rows), (verify._local_table(rows),
                                                       verify._format_unverified_items(rows), 1))
            self.assertEqual(verify._cli_output([]), (verify._local_table([]), "", 0))
            send.assert_not_called()

    def test_session_notice_uses_one_precedence_decision_or_falls_back(self):
        for basis, reason, slot in (("unverified", "missing", 2),
                                    ("unverified", "observer failed: error", 1),
                                    ("contradicted", "blocked", 0)):
            rows = [{**self.rows[0], "reason": reason, "basis": basis}]
            with patch.object(verify.NativeProbe, "available", return_value=False):
                expected = (verify.remaining_text(rows), verify.observer_error_reason(rows),
                            verify.reported_unverified_text(rows) if slot == 2 else "")
            self.assertTrue(expected[slot])
            success = {"feedback": expected[0], "observer": expected[1], "summary": expected[2]}
            for reply in (success, None, {"feedback": "x", "observer": "y", "summary": ""}):
                with (self.subTest(reply=reply),
                      patch.object(verify.NativeProbe, "request", side_effect=lambda _, op, data:
                                   reply if op == "page-verify-output" else None) as send):
                    self.assertEqual(expected, hook._session_notice(verify, rows, True))
                    if reply == success:
                        send.assert_called_once_with("--completion-probe", "page-verify-output", {
                            "mode": "final", "rows": rows,
                        })
