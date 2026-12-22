"""Offline tests for whole-answer page verifier batches and their Python fallback."""

import json
import unittest
from unittest.mock import Mock, patch

from test_page_verify import verify, verify_judging


class AnswerBatchTests(unittest.TestCase):
    def test_overflowing_unicode_decisions_keep_last_votes_missing_rows_and_late_errors(self):
        keys = [f"item-{i}" for i in range(1400)]
        items = [dict(id=key, claim="private", phase="any", evidence=["code"]) for key in keys]
        items.append(dict(items[0], claim="copy"))
        common = dict(verdict="fail", reason="화" * 145, evidence="a.js:1", contradicting_step="unknown")
        raw = [dict(id=keys[0], verdict=[]), dict(id="ignored", reason="private")]
        raw.extend(dict(id=key, **common, unused="private") for key in keys[:-1])
        raw.append(dict(id=keys[1], verdict="pass"))
        answer = json.dumps(raw, ensure_ascii=False)
        self.assertLess(len(answer.encode()), 1024 * 1024)
        self.assertGreater(len(json.dumps({"stream": answer})), 1024 * 1024)
        for kind in ("code", "screen", "screen-error"):
            def run(ask):
                if kind == "code":
                    return verify_judging.judge_code(items, "private source", ask=ask)
                evidence = {"observerError": "private error"} if kind == "screen-error" else {}
                return verify_judging.judge_loaded(items, evidence, {}, ask=ask)
            with patch.object(verify.NativeProbe, "available", return_value=False), \
                 patch.object(verify.NativeProbe, "request", return_value=None):
                expected = run(Mock(return_value=answer))
            if kind == "code":
                rows = [dict(expected[key], id=key) for key in keys]
            else:
                fields = ("id", "verdict") if kind == "screen-error" else ("id", "verdict", "reason")
                rows = [{k: row[k] for k in fields} for row in expected[:-1]]
            good = [dict(rows[0], indices=[0, *range(2, len(keys) - 1)]),
                    dict(rows[1], indices=[1]), dict(rows[-1], indices=[len(keys) - 1])]
            for result in (good, good[:-1], [dict(good[0], indices=[False]), *good[1:]], None):
                def respond(_, operation, packet):
                    if operation != "page-verify-answers":
                        return None
                    self.assertEqual(packet["kind"], kind)
                    self.assertLess(len(json.dumps(packet)), 1024 * 1024)
                    self.assertNotIn("private", str(packet))
                    wire = packet["answer"]
                    self.assertEqual(wire["order"], [[0, 0], *[[i, 1] for i in range(1399)], [1, 2]])
                    votes = list(map(json.loads, wire["decisions"]))
                    citation = "evidence" if kind == "code" else "contradicting_step"
                    self.assertEqual(votes, [{"verdict": []}, {k: common[k] for k in ("verdict", "reason", citation)},
                                             {"verdict": "pass"}])
                    return {"rows": result} if result is not None else None
                ask = Mock(return_value=answer)
                with patch.object(verify.NativeProbe, "available", return_value=True), \
                     patch.object(verify.NativeProbe, "request", side_effect=respond) as send, \
                     patch.object(verify_judging, "parse_array", wraps=verify_judging.parse_array) as parse:
                    self.assertTrue(run(ask) == expected)
                    ask.assert_called_once()
                    self.assertEqual(parse.call_count, 1 if result is good else 2)
                    self.assertEqual(sum(c.args[1] == "page-verify-answers" for c in send.call_args_list), 1)
            for last in (dict(id=[]), dict(id=keys[-1], verdict={})):
                ask = Mock(return_value=json.dumps([*raw, last], ensure_ascii=False))
                with patch.object(verify.NativeProbe, "available", return_value=True), \
                     patch.object(verify.NativeProbe, "request", return_value=None), self.assertRaises(TypeError):
                    run(ask)
                ask.assert_called_once()

    def test_distinct_checklist_ids_share_claims_after_ascii_transport_overflow(self):
        import verify_checklist
        claims = ["눈" * 300 + "pitch", "🙂" * 250]
        rows = [dict(id="Loads Clean" if i == 0 else f"step-{i}", claim=claims[i % 2],
                     evidence={"text": 0, "code": 1}, unused="private") for i in range(800)]
        raw = [None, rows[0], *rows]
        answer = json.dumps(raw, ensure_ascii=False)
        legacy, order = verify_checklist._indexed_checklist(raw)
        self.assertGreater(len(json.dumps(legacy)), 1024 * 1024)
        with patch.object(verify.NativeProbe, "available", return_value=False), \
             patch.object(verify.NativeProbe, "request", return_value=None):
            expected = verify.derive_checklist("hover", ask=Mock(return_value=answer))
        self.assertEqual(expected[-1]["source"], "menu")
        self.assertEqual(expected[2]["evidence"], ["text", "code"])
        self.assertEqual(expected[2:4], [expected[2]] * 2)
        good = dict(processed=len(raw), claim_count=2, flags=[True, False],
                    generic=[1, 2], derived=expected[2:-1])
        for plan in (good, dict(good, claim_count=True), dict(good, claim_count=1),
                     dict(good, processed=len(rows)), {k: v for k, v in good.items() if k != "claim_count"}, None):
            ask = Mock(return_value=answer)
            with patch.object(verify.NativeProbe, "available", return_value=True), \
                 patch.object(verify.NativeProbe, "request", side_effect=lambda _, op, data:
                              plan if op == "page-verify-answers" else None) as send, \
                 patch.object(verify_checklist, "_clean_reference", wraps=verify_checklist._clean_reference) as local:
                self.assertEqual(verify.derive_checklist("hover", ask=ask), expected)
                ask.assert_called_once()
                self.assertEqual(local.call_count, int(plan is not good))
                wire = send.call_args_list[0].args[2]
                self.assertLess(len(json.dumps(wire)), 1024 * 1024)
                self.assertNotIn("private", json.dumps(wire))
                self.assertEqual(wire["order"], order)
                self.assertEqual(wire["answer"]["claim_table"], claims)
                definitions = json.loads(wire["answer"]["definitions"])
                for row in definitions[1:]:
                    row["claim"] = claims[row["claim"]]
                self.assertEqual(definitions, json.loads(legacy["stream"]))
                if plan is good:
                    send.assert_called_once()
        rows[-1]["evidence"] = [[]]
        ask = Mock(return_value=json.dumps(raw, ensure_ascii=False))
        with patch.object(verify.NativeProbe, "available", return_value=True), \
             patch.object(verify.NativeProbe, "request", return_value=None) as send, self.assertRaises(TypeError):
            verify.derive_checklist("hover", ask=ask)
        ask.assert_called_once()
        self.assertEqual(json.loads(send.call_args.args[2]["answer"]["definitions"])[-1]["evidence"], [[]])

    def test_joint_code_plan_grounds_repeated_answers_and_binds_distinct_visual_reasons(self):
        items = [dict(id=str(i), evidence=["code"], claim="private") for i in range(2048)]
        screens = [dict(row, verdict="pass", reason=f"{i:04}:" + "화" * 620) for i, row in enumerate(items[:-1])]
        screens.append(dict(screens[0], verdict="fail", reason="other"))
        screens.append(dict(screens[1], id="screen only"))
        for streamed in (False, True):
            answers = [dict(id=str(i), verdict="fail", reason="bug", evidence="a.js:1")
                       for i in range(2048 if streamed else 1)]
            answer = json.dumps(answers)
            with patch.object(verify.NativeProbe, "available", return_value=False):
                expected = verify_judging._judge_code_into(screens, items, "private", ask=Mock(return_value=answer))
            fail = dict(id="0", verdict="fail", reason="bug", evidence="a.js:1",
                        indices=list(range(2048)) if streamed else [0])
            votes = [fail]
            winner = dict(indices=list(range(2047)) if streamed else [0], verdict="fail", take=[0,0,6,3,2,6,1])
            plan = [winner]
            if not streamed:
                votes.append(dict(id="1", verdict="unobserved", reason="", evidence="", indices=list(range(1,2048))))
                plan.append(dict(indices=list(range(1,2047)), verdict="pass", take=[9,591,0,0,0,0,0]))
            plan.append(dict(indices=[2047], verdict="fail", take=[9,5,9,3,2,6,1]))
            good = dict(votes=votes, plan=plan)
            for row in (good, dict(good, plan=[dict(winner, take=[0] * 7), *plan[1:]]),
                        dict(good, plan=plan[:-1]), dict(good, votes=[dict(fail, indices=[False]), *votes[1:]]),
                        dict(good, votes=[dict(fail, evidence=1), *votes[1:]]), dict(good, plan=[None]), None):
                ask = Mock(return_value=answer)
                with patch.object(verify.NativeProbe, "available", return_value=True), \
                     patch.object(verify.NativeProbe, "request", return_value={"rows":[row]}) as send, \
                     patch.object(verify_judging, "_code_reference", wraps=verify_judging._code_reference) as local:
                    actual = verify_judging._judge_code_into(screens, items, "private", ask=ask)
                    self.assertTrue(actual == expected)
                    self.assertIs(actual[-1], screens[-1])
                    ask.assert_called_once()
                    send.assert_called_once()
                    self.assertEqual(local.call_count, int(row is not good))
                    payload = send.call_args.args[-1]
                    self.assertEqual(payload["kind"], "code-repeated")
                    self.assertEqual(payload["unmatched"], ["2047"])
                    self.assertEqual(payload["screens"], {"lengths": [["pass",591]] * 2047 + [["fail",5]]})
                    self.assertNotIn("화", str(payload))
                    self.assertNotIn("private", str(payload))

    def test_shared_streamed_answers_bind_all_positions_and_preserve_last_grounding(self):
        keys = ["rule-" + str(i) for i in range(4095)]
        items = [dict(id=key, claim="private", evidence=["code"], phase="any") for key in keys]
        items.append(dict(items[0], claim="duplicate"))
        common = dict(verdict="fail", reason="same failure " * 6, evidence="a.js:2", contradicting_step="unknown")
        answers = [dict(id=key, **common) for key in keys[:-1]] + [dict(id=keys[1], verdict="pass")]
        answer = json.dumps(answers, separators=(",", ":"))
        self.assertLess(len(answer), 1024 * 1024)
        self.assertGreater(sum(len(json.dumps(row["reason"])) for row in answers[:-1]), 65536)
        for kind in ("screen", "code", "screen-error"):
            def run(ask):
                if kind == "code":
                    return verify_judging.judge_code(items, "private source", ask=ask)
                evidence = {"observerError": "private error"} if kind == "screen-error" else {}
                return verify_judging.judge_loaded(items, evidence, {}, ask=ask)
            with patch.object(verify.NativeProbe, "available", return_value=False), \
                 patch.object(verify.NativeProbe, "request", return_value=None):
                expected = run(Mock(return_value=answer))
            if kind == "code":
                rows = [dict(expected[key], id=key) for key in keys]
                self.assertEqual(rows[0]["verdict"], "fail")
            else:
                fields = ("id", "verdict") if kind == "screen-error" else ("id", "verdict", "reason")
                rows = [{k: row[k] for k in fields} for row in expected[:-1]]
                self.assertEqual(rows[0]["verdict"], "unobserved")
                self.assertEqual(expected[-1]["claim"], "duplicate")
            indices = [0, *range(2, len(keys) - 1)]
            first = dict(rows[0], indices=indices)
            tail = [dict(rows[1], indices=[1]), dict(rows[-1], indices=[len(keys) - 1])]
            for head in (first, dict(first, id=keys[1]), dict(first, indices=[False, *indices[1:]]),
                         dict(first, indices=indices[:-1]), dict(first, indices=[0, 1, *indices[1:]]),
                         dict(first, indices=indices[::-1]), dict(first, indices=[]), dict(first, extra=True)):
                def respond(_, operation, packet):
                    if operation == "page-verify-answers":
                        self.assertEqual(packet["kind"], kind)
                        self.assertIs(packet.get("sparse"), True)
                        self.assertEqual(packet["max_output_bytes"], 400000)
                        self.assertEqual(packet["answer"], {"stream": answer})
                        self.assertNotIn("private", str(packet))
                        return {"rows": [head, *tail]}
                ask = Mock(return_value=answer)
                with patch.object(verify.NativeProbe, "available", return_value=True), \
                     patch.object(verify.NativeProbe, "request", side_effect=respond), \
                     patch.object(verify_judging, "parse_array", wraps=verify_judging.parse_array) as parse:
                    self.assertEqual(run(ask), expected)
                    self.assertEqual(parse.call_count, int(head is not first))
                    ask.assert_called_once()

    def test_menu_evidence_across_windows_keeps_exclusions_and_late_coverage(self):
        import verify_checklist
        # The longest coverage term straddles the first boundary, a second
        # term straddles the next. Neither term is present in a single part.
        first = "한" * (16_384 - len("x ") - 4) + "atti"
        second = "tude" + "🎯" * (65_536 - 7 - 4 - 3) + "poi"
        for request, text, initial, after, final in (
            ("drone orbit", first + second + "nter" + "한" * 32000, [True, True], [False, True], [False, False]),
            ("rocket landing and orbit", first + second + "nted" + "한" * 32000,
             [False, True], [False, True], [False, True]),
            ("drone orbit", "한" * 180000 + " pıtch ſwipe",
             [True, True], [True, True], [True, True]),
        ):
            items = [dict(id="x", claim=text, private="unrelated")]
            with patch.object(verify.NativeProbe, "request", return_value=None):
                expected = verify.ensure_menu_items(request, items)
            calls = []
            observed = "x " + text
            def send(_, op, payload):
                self.assertEqual(op, "page-verify-menu-coverage")
                self.assertLessEqual(len(json.dumps(payload)), 1024 * 1024)
                self.assertNotIn("unrelated", str(payload))
                prior = len(calls)
                if not prior:
                    self.assertEqual(payload["request"], request)
                else:
                    self.assertEqual(payload["eligible"], initial if prior == 1 else after)
                    self.assertNotIn("request", payload)
                    self.assertEqual(calls[-1][-7:], payload["observed"][:7])
                calls.append(payload["observed"])
                return {"flags": initial if not prior else after if prior == 1 else final}
            with (patch.object(verify.NativeProbe, "request", side_effect=send),
                  patch.object(verify_checklist, "re", Mock(search=Mock(side_effect=AssertionError)))):
                self.assertEqual(verify.ensure_menu_items(request, items), expected)
            self.assertEqual(calls[0] + "".join(part[7:] for part in calls[1:]), observed)
            self.assertGreaterEqual(len(calls), 3)

    def test_menu_bad_continuation_restarts_from_the_complete_python_text(self):
        items = [{"id": "x", "claim": "pitch" + "한" * 180000 + "swipe"}]
        for bad in (None, {"flags": [True, True]}, {"flags": [False, 0]}, {"flags": [False]}):
            with patch.object(verify.NativeProbe, "request",
                              side_effect=[{"flags": [False, True]}, bad]) as send:
                self.assertEqual(verify.ensure_menu_items("drone orbit", items), items)
                self.assertEqual(send.call_count, 2)
        with patch.object(verify.NativeProbe, "request", side_effect=AssertionError):
            self.assertEqual(verify.ensure_menu_items("x" * 65537, items), items)

    def test_long_checklist_keeps_ordered_claims_repeated_items_and_late_failures(self):
        import verify_checklist
        first = {"id": "Loads Clean", "claim": {"z": 1, "a": False}, "evidence": {"text": 0, "code": 1}}
        second = dict(first, claim={"a": False, "z": 1}, evidence={"code": 1, "text": 0})
        raw = [None] * 500 + [dict(item, unused=i) for i, item in enumerate([first, second] * 1000)]
        raw.append({"id": "input-reaches-controls", "claim": "pitch"})
        answer = json.dumps(raw)
        self.assertGreater(len(answer), 65_536)
        with (patch.object(verify.NativeProbe, "available", return_value=False),
              patch.object(verify.NativeProbe, "request", return_value=None)):
            expected = verify.derive_checklist("hover", ask=Mock(return_value=answer))
        self.assertEqual(expected[2]["claim"], "{'z': 1, 'a': False}")
        self.assertEqual(expected[3]["evidence"], ["code", "text"])
        self.assertEqual(expected[-1]["source"], "menu")
        plan = {"generic": [1, 2], "derived": expected[2:-1], "flags": [True, False]}
        for reply in (plan, dict(plan, generic=[0, 1, 2]), dict(plan, flags=[1, False]), None):
            ask = Mock(return_value=answer)
            with (patch.object(verify.NativeProbe, "request", side_effect=lambda _, op, data:
                               reply if op == "page-verify-answers" else None) as send,
                  patch.object(verify_checklist, "_clean_reference", wraps=verify_checklist._clean_reference) as local):
                result = verify.derive_checklist("hover", ask=ask)
                self.assertEqual(result, expected)
                self.assertIs(result[0], verify.GENERIC_ITEMS[1])
                ask.assert_called_once()
                self.assertEqual(local.call_count, int(reply is not plan))
                if reply is plan:
                    send.assert_called_once()
                wire, = [c.args[-1] for c in send.call_args_list if c.args[1] == "page-verify-answers"]
                self.assertEqual(wire["kind"], "checklist-indexed")
                self.assertEqual(wire["order"], [0] * 500 + [1, 2] * 1000 + [3])
                self.assertEqual(wire["answer"], json.dumps([None, first, second, raw[-1]], separators=(",", ":")))
                self.assertFalse(any(c.args[1] == "page-verify-checklist-items" for c in send.call_args_list))
        raw[-1]["evidence"] = [{}]
        ask = Mock(return_value=json.dumps(raw))
        with patch.object(verify.NativeProbe, "request", return_value=None) as send, self.assertRaises(TypeError):
            verify.derive_checklist("hover", ask=ask)
        ask.assert_called_once()
        self.assertEqual(json.loads(send.call_args.args[-1]["answer"])[-1], raw[-1])

    def test_indexed_checklist_budget_counts_definitions_and_all_positions(self):
        from verify_checklist import _indexed_checklist
        self.assertIsNone(_indexed_checklist([None] * 4097))
        self.assertIsNone(_indexed_checklist([{"claim": "x" * (1024 * 1024)}]))
        self.assertIsNone(_indexed_checklist([{"phase": float("inf")}]))
        row = {"id": "a", "claim": "한" * 40000}
        text, order = _indexed_checklist([row] * 2)
        self.assertIs(type(text), str)
        self.assertEqual(order, [0, 0])
        unique = [row, dict(row, id="b")]
        wire, order = _indexed_checklist(unique)
        self.assertEqual(json.loads(wire["stream"]), unique)
        self.assertEqual(order, [0, 1])

    def test_distinct_long_checklist_stream_keeps_only_observed_fields_and_checks_receipt(self):
        import verify_checklist
        first = {"id": "Loads Clean", "claim": "한" * 300 + "pitch", "evidence": {"text": 1, "code": 0}}
        raw = [None, first, first] + [
            {"id": f"row-{i}", "claim": "x" * 400, "unused": "private"} for i in range(200)
        ]
        raw.append({"id": "input-reaches-controls", "claim": "pitch"})
        answer = json.dumps(raw)
        with (patch.object(verify.NativeProbe, "available", return_value=False),
              patch.object(verify.NativeProbe, "request", return_value=None)):
            expected = verify.derive_checklist("hover", ask=Mock(return_value=answer))
        self.assertEqual(expected[2:4], [expected[2]] * 2)
        self.assertEqual(expected[-2]["id"], "row-7")
        self.assertEqual(expected[-1]["source"], "menu")
        plan = dict(generic=[1, 2], derived=expected[2:-1], flags=[True, False], processed=len(raw))
        for reply in (plan, dict(plan, processed=True), dict(plan, processed=len(raw)-1),
                      dict(plan, generic=[]), {k: v for k, v in plan.items() if k != "processed"}, None):
            ask = Mock(return_value=answer)
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", side_effect=lambda _, op, data:
                               reply if op == "page-verify-answers" else None) as send,
                  patch.object(verify_checklist, "_clean_reference", wraps=verify_checklist._clean_reference) as local):
                self.assertEqual(verify.derive_checklist("hover", ask=ask), expected)
                ask.assert_called_once()
                self.assertEqual(local.call_count, int(reply is not plan))
                wire, = [c.args[-1] for c in send.call_args_list if c.args[1] == "page-verify-answers"]
                self.assertEqual(wire["kind"], "checklist-indexed")
                self.assertNotIn("private", wire["answer"]["stream"])
                definitions = json.loads(wire["answer"]["stream"])
                self.assertEqual([definitions[i] for i in wire["order"]],
                                 [{k: v for k, v in row.items() if k != "unused"} if row else None for row in raw])
                if reply is plan:
                    send.assert_called_once()
        raw[-1]["evidence"] = [[]]
        ask = Mock(return_value=json.dumps(raw))
        with (patch.object(verify.NativeProbe, "available", return_value=True),
              patch.object(verify.NativeProbe, "request", return_value=None) as send,
              self.assertRaises(TypeError)):
            verify.derive_checklist("hover", ask=ask)
        ask.assert_called_once()
        send.assert_called_once()
        self.assertEqual(json.loads(send.call_args.args[-1]["answer"]["stream"])[-1], raw[-1])

    def test_dense_verdicts_use_the_last_requested_answer_or_replay_locally(self):
        stale = [{"id": "a", "verdict": []}] + [{"id": "other", "verdict": {}}] * 1500
        last = {"id": "a", "verdict": "fail", "evidence": "a.rs:4", "reason": "broken"}
        answer = json.dumps(stale + [last])
        for reply, parses in (({"rows": [last]}, 0), ({"rows": []}, 1), (None, 1)):
            ask = Mock(return_value=answer)
            with (patch.object(verify.NativeProbe, "request", side_effect=lambda _, op, data:
                               reply if op == "page-verify-answers" else None) as send,
                  patch.object(verify_judging, "parse_array", wraps=verify_judging.parse_array) as parse):
                self.assertEqual(verify.judge_code(self.items[:1], "private", ask=ask),
                                 {"a": {"verdict": "fail", "evidence": "a.rs:4", "reason": "broken"}})
                ask.assert_called_once()
                self.assertEqual(send.call_args_list[0].args[-1], {"kind": "code", "ids": ["a"], "answer": answer})
                self.assertEqual(parse.call_count, parses)
        for invalid in ({"id": []}, {"id": "a", "verdict": {}}):
            ask = Mock(return_value=json.dumps(stale + [last, invalid]))
            with patch.object(verify.NativeProbe, "request", return_value=None), self.assertRaises(TypeError):
                verify.judge_code(self.items[:1], "private", ask=ask)
            ask.assert_called_once()

    def test_long_verdicts_preserve_request_order_and_reuse_the_original_on_decline(self):
        items = [self.items[1], self.items[0], dict(self.items[1], claim="private copy")]
        stale = {"id": "a", "verdict": [], "reason": "x" * 40000}
        final = {"id": "a", "verdict": "fail", "reason": {"z": 1, "a": False},
                 "evidence": "." * 310 + " file.js:4", "contradicting_step": "unknown"}
        answer = "prefix " + json.dumps([stale, stale, final]) + " tail"
        for kind in ("screen", "screen-error", "code", "code-repeated"):
            def run(ask):
                if kind == "code":
                    return verify_judging.judge_code(items, "private source", ask=ask)
                if kind == "code-repeated":
                    screens = [dict(item, verdict="pass", reason=str(i)) for i, item in enumerate(items)]
                    return verify_judging._judge_code_into(screens, items, "private source", ask=ask)
                evidence = {"observerError": "offline"} if kind == "screen-error" else {}
                return verify_judging.judge_loaded(items, evidence, {}, ask=ask)

            with (patch.object(verify.NativeProbe, "available", return_value=False),
                  patch.object(verify.NativeProbe, "request", return_value=None)):
                expected = run(Mock(return_value=answer))
            if kind == "code":
                rows = [dict(expected[item["id"]], id=item["id"]) for item in items]
                self.assertEqual(rows[1]["verdict"], "fail")
            else:
                fields = ("id", "verdict") if kind == "screen-error" else ("id", "verdict", "reason")
                rows = [{k: row[k] for k in fields} for row in expected]
            for reply in ({"rows": rows}, {"rows": rows[1:] + rows[:1]}, None):
                ask = Mock(return_value=answer)
                with (patch.object(verify.NativeProbe, "request", side_effect=lambda _, op, data:
                                   reply if op == "page-verify-answers" else None) as send,
                      patch.object(verify_judging, "parse_array", wraps=verify_judging.parse_array) as parse):
                    self.assertEqual(run(ask), expected)
                    ask.assert_called_once()
                    self.assertEqual(parse.call_count, int(reply != {"rows": rows}))
                    packets = [c.args[-1] for c in send.call_args_list if c.args[1] == "page-verify-answers"]
                    self.assertEqual(len(packets), 1)
                    self.assertEqual(packets[0]["answer"], {"stream": answer})
                    self.assertEqual(packets[0]["kind"], kind)
                    self.assertEqual(packets[0]["ids"], ["b", "a", "b"])
                    self.assertNotIn("private", str(packets))

    def test_long_verdicts_keep_late_python_errors_and_the_transport_boundary(self):
        prefix = "x" * 65537
        for tail, error in (('[{"id":[]}]', TypeError), ('[{"id":"a","verdict":{}}]', TypeError),
                            ('[] []', json.JSONDecodeError)):
            ask = Mock(return_value=prefix + tail)
            with patch.object(verify.NativeProbe, "request", return_value=None), self.assertRaises(error):
                verify_judging.judge_code(self.items, "local", ask=ask)
            ask.assert_called_once()
        with patch.object(verify.NativeProbe, "request") as send:
            self.assertIsNone(verify_judging._answer_rows("code", self.items, "x" * (1024 * 1024 + 1)))
            send.assert_not_called()

    def test_sparse_screen_and_code_answers_keep_all_ids_without_repeating_the_judge(self):
        items = [dict(id=str(i), claim="private", phase="any", evidence=["code"]) for i in range(4096)]
        answer = json.dumps([dict(id="4095", verdict="fail", reason="bug", evidence="a.rs:1",
                                  contradicting_step="missing")])
        for kind in ("screen", "code"):
            def run(ask):
                if kind == "code":
                    return verify_judging.judge_code(items, "source", ask=ask)
                return verify_judging.judge_loaded(items, {}, {}, ask=ask)
            with (patch.object(verify.NativeProbe, "available", return_value=False),
                  patch.object(verify.NativeProbe, "request", return_value=None)):
                expected = run(Mock(return_value=answer))
            rows = ([dict(row, id=key) for key, row in expected.items()] if kind == "code" else
                    [{key: row[key] for key in ("id", "verdict", "reason")} for row in expected])
            for reply in ({"rows": rows}, {"rows": rows[:-1]}, None):
                ask = Mock(return_value=answer)
                def respond(_, op, data):
                    return reply if op == "page-verify-answers" else None
                with (patch.object(verify.NativeProbe, "available", return_value=True),
                      patch.object(verify.NativeProbe, "request", side_effect=respond) as send):
                    self.assertEqual(run(ask), expected)
                    ask.assert_called_once()
                    packets = [c.args[-1] for c in send.call_args_list if c.args[1] == "page-verify-answers"]
                    self.assertEqual(len(packets), 1)
                    self.assertEqual(packets[0]["max_output_bytes"], 400_000)
                    self.assertEqual(len(packets[0]["ids"]), 4096)
                    self.assertNotIn("private", str(packets))

    def test_sparse_answer_gaps_restore_long_ids_and_only_explicitly_missing_rows(self):
        keys = ["candidate-requirement-" + str(i) + "-화면-verification" for i in range(4095)]
        items = [dict(id=key, claim="private", phase="any", evidence=["code"]) for key in keys]
        items.append(dict(items[1], claim="different copy"))
        answer = json.dumps([dict(id=keys[1], verdict="pass"), dict(id=keys[1], verdict="fail",
                             evidence="x" * 300 + " 화면.ts:٢", reason="bug", contradicting_step="unknown")])
        for kind in ("screen", "code"):
            def run(ask):
                if kind == "code":
                    return verify_judging.judge_code(items, "source", ask=ask)
                return verify_judging.judge_loaded(items, {}, {}, ask=ask)
            with (patch.object(verify.NativeProbe, "available", return_value=False),
                  patch.object(verify.NativeProbe, "request", return_value=None)):
                expected = run(Mock(return_value=answer))
            rows = ([dict(row, id=key) for key, row in expected.items()] if kind == "code" else
                    [{key: row[key] for key in ("id", "verdict", "reason")} for row in expected[:-1]])
            self.assertGreater(len(json.dumps({"rows": rows}, separators=(",", ":"), ensure_ascii=False)
                                   .encode()), 400_000)
            packed = [{"gap": 1}, rows[1], {"gap": 4093}]
            for receipt, parses in ((packed, 0), (packed[:-1], 1), ([{"gap": True}, *packed[1:]], 1),
                                    ([{"gap": 4096}], 1), ([{"gap": 1, "id": "bad"}, *packed[1:]], 1),
                                    ([{"gap": 2}, rows[1], {"gap": 4092}], 1)):
                ask = Mock(return_value=answer)
                def respond(_, op, payload):
                    if op == "page-verify-answers":
                        self.assertIs(payload.get("sparse"), True)
                        self.assertEqual(payload["ids"], keys)
                        self.assertEqual(payload["max_output_bytes"], 400_000)
                        return {"rows": receipt}
                with (patch.object(verify.NativeProbe, "available", return_value=True),
                      patch.object(verify.NativeProbe, "request", side_effect=respond),
                      patch.object(verify_judging, "parse_array", wraps=verify_judging.parse_array) as parse):
                    self.assertEqual(run(ask), expected)
                    ask.assert_called_once()
                    self.assertEqual(parse.call_count, parses)

    def test_standalone_derived_rows_preserve_nested_spelling(self):
        from verify_checklist import clean_items
        raw = [{"id": 0, "claim": "skip"}, {"id": -7, "claim": ["화면", False, None], "phase": True},
               {"id": True, "claim": {"a": 1}, "phase": []}]
        rows = [{"id": "7", "claim": "['화면', False, None]", "phase": "True"},
                {"id": "true", "claim": "{'a': 1}", "phase": "any"}]
        rows = [dict(row, evidence=["screenshots"], source="derived") for row in rows]
        for reply in ({"rows": rows}, None, {"rows": raw}):
            with patch.object(verify.NativeProbe, "request", return_value=reply) as send:
                self.assertEqual(clean_items(raw), rows)
                send.assert_called_once_with("--completion-probe", "page-verify-checklist-items", {"items": raw})
        with patch.object(verify.NativeProbe, "request", return_value=None):
            self.assertEqual(clean_items([{"id": 1, "claim": {"z": 1, "a": 2}}])[0]["claim"], "{'z': 1, 'a': 2}")

    def test_service_uses_combined_verdict_without_sockets_or_a_second_answer(self):
        from io import BytesIO
        import judge_service

        item = self.items[0]
        screen = {**item, "verdict": "pass", "reason": "visible"}
        decision = {"id": "a", "verdict": "fail", "reason": "code: broken [app.js:1]"}
        answer = json.dumps([{"id": "a", "verdict": "fail", "reason": "broken", "evidence": "app.js:1"}])
        for source, response in [("private source", {"rows": [decision]}), ("private source", None),
                                 ("private source", {"rows": []}), ("  ", None)]:
            judge = Mock(return_value=[screen])
            handler_type = judge_service.make_handler("fixture", judge=judge)
            handler = object.__new__(handler_type)
            body = json.dumps({"items": [item], "evidence": {}, "images": {}, "source": source}).encode()
            handler.rfile = BytesIO(body)
            handler.headers = {"Authorization": "Bearer fixture", "Content-Length": str(len(body))}
            handler.path = "/judge"
            handler.reply = Mock()
            with (patch.object(verify, "chat", return_value=answer) as ask,
                  patch.object(verify.NativeProbe, "request", return_value=response) as send):
                handler.do_POST()
            judge.assert_called_once_with([item], {}, {})
            expected = {**screen, **decision} if source.strip() else screen
            handler.reply.assert_called_once_with(200, {"results": [expected]})
            if source.strip():
                ask.assert_called_once()
                send.assert_called_once_with("--completion-probe", "page-verify-answers", {
                    "kind": "code-combined", "answer": answer, "ids": ["a"], "screens": [["pass", "visible"]]})
            else:
                ask.assert_not_called()
                send.assert_not_called()

    def setUp(self):
        self.items = [
            {"id": key, "claim": key, "phase": "any", "evidence": ["code"]}
            for key in ("a", "b")
        ]
        available = patch.object(verify.NativeProbe, "available", return_value=True)
        available.start()
        self.addCleanup(available.stop)
        self.rows = [{"id": "a", "verdict": "pass", "reason": "visible"},
                     {"id": "b", "verdict": "unobserved", "reason": "not shown"}]

    def test_large_answer_sets_restore_repeated_claims_and_fall_back_on_incomplete_coverage(self):
        items = [dict(self.items[0], id=str(i), claim=f"private-{i}") for i in range(129)]
        items.append(dict(items[0], claim="last"))
        answer = json.dumps([{"id": "0", "verdict": "pass", "reason": "yes"}])
        for kind in ("screen", "code"):
            def run():
                ask = Mock(return_value=answer)
                if kind == "screen":
                    result = verify_judging.judge_loaded(items, {}, {}, ask=ask)
                else:
                    result = verify.judge_code(items, "local", ask=ask)
                ask.assert_called_once()
                return result
            with patch.object(verify.NativeProbe, "available", return_value=False):
                expected = run()
            if kind == "screen":
                rows = [{k: row[k] for k in ("id", "verdict", "reason")} for row in expected[:-1]]
            else:
                rows = [dict(id=k, **v) for k, v in expected.items()]
            for projected in (rows, rows[:-1], rows[::-1]):
                with patch.object(verify.NativeProbe, "request", return_value={"rows": projected}) as send:
                    self.assertEqual(run(), expected)
                    send.assert_called_once()
                    payload = send.call_args.args[-1]
                    self.assertEqual(payload["ids"], [str(i) for i in range(129)])
                    self.assertNotIn("private", str(payload))

    def test_local_judge_combines_only_code_items_and_keeps_metadata(self):
        items = [self.items[0], {"id": "image", "claim": "private", "evidence": ["screenshots"]}, self.items[1]]
        screens = [{**items[0], **self.rows[0], "extra": ["local"]},
                   {**items[1], "verdict": "fail", "reason": "only screen"},
                   {**items[2], **self.rows[1], "basis": "unchecked"}]
        answer = json.dumps([{"id": "b", "verdict": "fail", "evidence": "app.js:1", "reason": "broken"}])
        rows = [{"id": "a", "verdict": "pass", "reason": "screens: visible"},
                {"id": "b", "verdict": "fail", "reason": "code: broken [app.js:1]"}]
        with (patch.dict("os.environ", {"MORU_VERIFY_JUDGE_URL": ""}),
              patch.object(verify, "judge", return_value=screens) as visual,
              patch.object(verify, "judge_code", side_effect=AssertionError("separate code map")),
              patch.object(verify, "chat", return_value=answer) as ask,
              patch.object(verify_judging, "parse_array", side_effect=AssertionError("reparsed")),
              patch.object(verify.NativeProbe, "request", return_value={"rows": rows}) as probe):
            result = verify.judge_any(items, "offline", "source stays here")
        visual.assert_called_once_with(items, "offline")
        ask.assert_called_once()
        self.assertNotIn("private", ask.call_args.args[1])
        probe.assert_called_once_with("--completion-probe", "page-verify-answers", {
            "kind": "code-combined", "ids": ["a", "b"], "answer": answer,
            "screens": [["pass", "visible"], ["unobserved", "not shown"]],
        })
        self.assertEqual(result, [{**screens[0], **rows[0]}, screens[1], {**screens[2], **rows[1]}])
        self.assertIs(result[1], screens[1])
        self.assertIs(result[0]["extra"], screens[0]["extra"])
        self.assertEqual(screens[2]["verdict"], "unobserved")

    def test_long_screen_reason_uses_visible_prefix_and_reuses_answer_on_decline(self):
        answer = json.dumps([{"id": "a", "verdict": "fail", "reason": "missing", "evidence": "a.js:2"}])
        original = "界" * 5000
        for visual, text in (("fail", "screens: " + original[:591]), ("pass", "code: missing [a.js:2]")):
            screen = {**self.items[0], "verdict": visual, "reason": original}
            row = {"id": "a", "verdict": "fail", "reason": text}
            for reply in ({"rows": [row]}, None, {"rows": [dict(row, reason="stale")]}):
                ask = Mock(return_value=answer)
                with patch.object(verify.NativeProbe, "request", return_value=reply) as probe:
                    result = verify_judging._judge_code_into([screen], self.items[:1], "x", ask=ask)
                self.assertEqual(result, [{**screen, **row}])
                self.assertEqual(probe.call_args.args[-1]["screens"], [[visual, original[:591]]])
                self.assertEqual(screen["reason"], original)
                ask.assert_called_once()

    def test_local_combination_decline_or_old_rows_reuse_the_original_answer(self):
        screens = [{**self.items[0], "verdict": "fail", "reason": "seen"}]
        answer = json.dumps([{"id": "a", "verdict": "fail", "reason": "broken", "evidence": "화면.ts:٢"}])
        expected = [{**screens[0], "reason": "screens: seen | code: broken [화면.ts:٢]"}]
        row = {"id": "a", "verdict": "fail", "reason": "screens: seen"}
        for reply in (None, {"rows": []}, {"rows": [{**row, "evidence": ""}]},
                      {"rows": [{**row, "verdict": "pass", "reason": "code: ok []"}]},
                      {"rows": [{**row, "reason": "screens: seen | code: "}]},
                      {"rows": [{**row, "reason": "screens: stale"}]}, {"rows": [{**row, "id": "b"}]}):
            with (self.subTest(reply=reply), patch.dict("os.environ", {"MORU_VERIFY_JUDGE_URL": ""}),
                  patch.object(verify, "judge", return_value=screens),
                  patch.object(verify, "judge_code", side_effect=AssertionError("repeated call")),
                  patch.object(verify, "chat", return_value=answer) as ask,
                  patch.object(verify.NativeProbe, "request", return_value=reply) as probe):
                self.assertEqual(verify.judge_any(self.items[:1], "offline", "x"), expected)
                ask.assert_called_once()
                probe.assert_called_once()

    def test_winning_code_requires_evidence_delimiters_unless_clipped(self):
        answer = json.dumps([{"id": "a", "verdict": "pass", "reason": "ok"}])
        row = {"id": "a", "verdict": "pass", "reason": "code: ok []"}
        screens = [{**self.items[0], "verdict": "unobserved", "reason": "unknown"}]
        for reason in ("code: ", "code: ok", "code: ok [", "code: ok ]", "code: bad []"):
            reply = {**row, "reason": reason, "verdict": "fail" if reason == "code: bad []" else "pass"}
            with (self.subTest(reason=reason),
                  patch.object(verify.NativeProbe, "request", return_value={"rows": [reply]})):
                result = verify_judging._judge_code_into(screens, self.items[:1], "x", ask=Mock(return_value=answer))
                self.assertEqual(result, [{**screens[0], **row}])

    def test_expanded_combined_answer_counts_unmatched_ids_and_keeps_visual_order(self):
        items = [dict(id=str(i), claim="private", evidence=["code"]) for i in range(4096)]
        answer = json.dumps([dict(id="0", verdict="fail", reason="bug", evidence="a.js:1")])
        for length in (1, 4095):
            screens = [dict(item, verdict="pass", reason="seen") for item in reversed(items[:length])]
            with patch.object(verify.NativeProbe, "available", return_value=False):
                expected = verify_judging._judge_code_into(screens, items, "source", ask=Mock(return_value=answer))
            rows = [{k: row[k] for k in ("id", "verdict", "reason")} for row in expected]
            for reply in ({"rows": rows}, {"rows": rows[:-1]}, None):
                ask = Mock(return_value=answer)
                with patch.object(verify.NativeProbe, "request", return_value=reply) as send:
                    actual = verify_judging._judge_code_into(screens, items, "source", ask=ask)
                    self.assertEqual(actual, expected)
                    ask.assert_called_once()
                    send.assert_called_once()
                    data = send.call_args.args[-1]
                    self.assertEqual(data["max_output_bytes"], 400_000)
                    self.assertEqual(len(data["unmatched"]), 4096 - length)
                    self.assertEqual(data["ids"][-1], "0")
                    self.assertNotIn("private", str(data))

    def test_large_combined_answer_reuses_only_identical_screen_facts(self):
        items = [dict(self.items[0], claim=str(i)) for i in range(1025)]
        screens = [dict(item, verdict="pass", reason="seen") for item in items]
        screens[-1].update(verdict="fail", reason="last")
        answer = json.dumps([dict(id="a", verdict="fail", reason="bug", evidence="x.ts:1")])
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify_judging._judge_code_into(screens, items, "local", ask=Mock(return_value=answer))
        rows = [{k: row[k] for k in ("id", "verdict", "reason")} for row in (expected[0], expected[-1])]
        for reply in ({"rows": rows}, {"rows": rows[::-1]}, None):
            ask = Mock(return_value=answer)
            with patch.object(verify.NativeProbe, "request", return_value=reply) as send:
                self.assertEqual(verify_judging._judge_code_into(screens, items, "local", ask=ask), expected)
                ask.assert_called_once()
                send.assert_called_once()
                self.assertEqual(send.call_args.args[-1]["screens"], [["pass", "seen"], ["fail", "last"]])

    def test_partial_screens_validate_missing_ids_without_synthesizing_rows(self):
        screens = [self.rows[0], dict(self.rows[1], id="other")]
        answer = json.dumps([dict(id=i, verdict="fail", reason="bug", evidence="a.ts:3") for i in ("a", "b")])
        decision = dict(id="a", verdict="fail", reason="code: bug [a.ts:3]")
        for reply in ({"rows": [decision]}, {"rows": [decision, dict(decision, id="b")]}, None):
            ask = Mock(return_value=answer)
            with patch.object(verify.NativeProbe, "request", return_value=reply) as send:
                result = verify_judging._judge_code_into(screens, self.items, "private", ask=ask)
                self.assertEqual(result, [decision, screens[1]])
                self.assertIs(result[1], screens[1])
                ask.assert_called_once()
                send.assert_called_once_with("--completion-probe", "page-verify-answers", {
                    "kind": "code-combined", "ids": ["a"], "unmatched": ["b"],
                    "answer": answer, "screens": [["pass", "visible"]]})
        with patch.object(verify.NativeProbe, "request", return_value=None), self.assertRaises(TypeError):
            verify_judging._judge_code_into(screens, self.items, "private",
                                            ask=Mock(return_value='[{"id":"b","verdict":[]}]'))

    def test_duplicate_code_id_also_applies_to_its_screen_only_copy(self):
        items = [self.items[0], {**self.items[0], "evidence": ["screenshots"]}]
        screens = [{**item, "verdict": "pass", "reason": "seen"} for item in items]
        ask = Mock(return_value='[{"id":"a","verdict":"fail","evidence":"file.js:7"}]')
        with patch.object(verify.NativeProbe, "request", return_value=None) as probe:
            merged = verify_judging._judge_code_into(screens, items, "x", ask=ask)
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[-1]["kind"], "code-repeated")
            probe.reset_mock()
            self.assertEqual([row["verdict"] for row in merged], ["fail", "fail"])
            self.assertEqual(verify_judging._judge_code_into(screens[1:], items[1:], "x", ask=ask), screens[1:])
            self.assertEqual(verify_judging._judge_code_into(screens, items, "  ", ask=ask), screens)
            ask.assert_called_once()
            probe.assert_not_called()

    def test_repeated_ids_validate_each_screen_and_fall_back_as_one_batch(self):
        items = [self.items[0], {**self.items[0], "evidence": ["screenshots"]}]
        screens = [{**items[0], "verdict": "pass", "reason": "ok"},
                   {**items[1], "verdict": "fail", "reason": "hidden"}]
        reply = '[{"id":"a","verdict":"fail","reason":"missing","evidence":"app.js:2"}]'
        code = "code: missing [app.js:2]"
        rows = [{"id": "a", "verdict": "fail", "reason": reason}
                for reason in (code, "screens: hidden | " + code)]
        for output in (rows, rows[:1], rows[::-1], None):
            with patch.object(verify.NativeProbe, "request", return_value={"rows": output}) as probe:
                result = verify_judging._judge_code_into(screens, items, "private", ask=Mock(return_value=reply))
                self.assertEqual(result, [{**screen, **row} for screen, row in zip(screens, rows)])
                probe.assert_called_once_with("--completion-probe", "page-verify-answers", {
                    "kind": "code-repeated", "ids": ["a", "a"], "answer": reply,
                    "screens": [["pass", "ok"], ["fail", "hidden"]],
                })

    def test_native_merge_allows_empty_pass_evidence_and_citations_after_the_limit(self):
        screens = [{**item, "verdict": "unobserved", "reason": "missing"} for item in self.items]
        answers = [{"id": "a", "verdict": "pass", "reason": "ok"},
                   {"id": "b", "verdict": "fail", "reason": "界" * 300, "evidence": "x" * 300 + " a.js:3"}]
        rows = [{"id": "a", "verdict": "pass", "reason": "code: ok []"},
                {"id": "b", "verdict": "fail", "reason": ("code: " + "界" * 300 + " [" + "x" * 300)[:600]}]
        ask = Mock(return_value=json.dumps(answers))
        with (patch.object(verify.NativeProbe, "request", return_value={"rows": rows}) as probe,
              patch.object(verify_judging, "parse_array", side_effect=AssertionError("reparsed"))):
            merged = verify_judging._judge_code_into(screens, self.items, "x", ask=ask)
            self.assertEqual(merged, [{**screen, **row} for screen, row in zip(screens, rows)])
            ask.assert_called_once()
            probe.assert_called_once()

    def test_scalar_checklist_batch_matches_reference_and_keeps_unhashable_errors(self):
        answer = json.dumps([{"id": 0, "claim": "ignore"}, {"id": True, "claim": False},
                             {"id": -7, "claim": True, "phase": 0, "evidence": [False, None, 1, "text", "text"]},
                             {"id": True, "claim": 42, "phase": -1}])
        rows = [{"id": "7", "claim": "True", "phase": "any", "evidence": ["text", "text"], "source": "derived"},
                {"id": "true", "claim": "42", "phase": "-1", "evidence": ["screenshots"], "source": "derived"}]
        plan = {"generic": [0, 1, 2], "derived": rows, "flags": [False, False]}
        for reply in (plan, None):
            ask = Mock(return_value=answer)
            with patch.object(verify.NativeProbe, "request", return_value=reply) as send:
                self.assertEqual(verify.derive_checklist("page", ask=ask), [*verify.GENERIC_ITEMS, *rows])
                ask.assert_called_once()
                if reply:
                    self.assertEqual(send.call_count, 1)
        with patch.object(verify.NativeProbe, "request", return_value=None), self.assertRaises(TypeError):
            verify.derive_checklist("page", ask=Mock(return_value='[{"id":"a","claim":"x","evidence":[[]]}]'))

    def test_iterable_evidence_defaults_and_retains_order_on_decline(self):
        for value, kinds in (("code", ["screenshots"]), ({"skip": 1, "code": False}, ["code"]),
                             ({"text": 0, "code": 1}, ["text", "code"])):
            answer = json.dumps([dict(id="extra", claim="extra", evidence=value)])
            with patch.object(verify.NativeProbe, "request", return_value=None):
                expected = verify.derive_checklist("page", ask=Mock(return_value=answer))
            self.assertEqual(expected[-1]["evidence"], kinds)
            if len(kinds) == 1:
                plan = {"generic": [0, 1, 2], "derived": [expected[-1]], "flags": [False, False]}
                with patch.object(verify.NativeProbe, "request", return_value=plan) as send:
                    self.assertEqual(verify.derive_checklist("page", ask=Mock(return_value=answer)), expected)
                    send.assert_called_once()
        for value in (None, 1, [{}]):
            answer = json.dumps([dict(id="extra", claim="extra", evidence=value)])
            with patch.object(verify.NativeProbe, "request", return_value=None), self.assertRaises(TypeError):
                verify.derive_checklist("page", ask=Mock(return_value=answer))

    def test_list_citation_uses_full_evidence_before_display_clipping(self):
        reasons = ["can't", "한\n글", "'quoted\""]
        evidence = ["x" * 320, "화면.ts:٢"]
        answer = json.dumps([{"id": "a", "verdict": "fail", "reason": reasons, "evidence": evidence}])
        row = {"id": "a", "verdict": "fail", "reason": str(reasons), "evidence": str(evidence)[:300]}
        for response in ({"rows": [row]}, None, {"rows": [dict(row, evidence=evidence)]}):
            ask = Mock(return_value=answer)
            with patch.object(verify.NativeProbe, "request", return_value=response):
                actual = verify.judge_code(self.items[:1], "source", ask=ask)
            self.assertEqual(actual, {"a": {"verdict": "fail", "reason": str(reasons),
                                             "evidence": "['" + "x" * 298}})
            ask.assert_called_once()

    def test_nested_citation_preserves_inner_false_values_and_python_quoting(self):
        reason = {"detail": [None, 0, False, "can't", {}, []]}
        for location, verdict in (("화면.ts:٢", "fail"), ("unknown", "unobserved")):
            evidence = [{"source": [location, 0, False]}]
            answer = json.dumps([dict(id="a", verdict="fail", reason=reason, evidence=evidence)])
            with patch.object(verify.NativeProbe, "available", return_value=False):
                expected = verify.judge_code(self.items[:1], "source", ask=Mock(return_value=answer))
            self.assertEqual(expected["a"]["verdict"], verdict)
            self.assertEqual(expected["a"]["reason"], str(reason))
            self.assertEqual(expected["a"]["evidence"], str(evidence))
            reply = {"rows": [dict(id="a", **expected["a"])]}
            with patch.object(verify.NativeProbe, "request", return_value=reply) as send:
                self.assertEqual(verify.judge_code(self.items[:1], "source", ask=Mock(return_value=answer)), expected)
                send.assert_called_once()

    def test_original_answer_dictionary_order_affects_screen_citations_and_menu(self):
        answer = ('[{"id":"a","verdict":"fail","reason":{"z":0,"a":{"y":false,"b":null},"z":true},'
                  '"contradicting_step":{"z":1,"a":2}}]')
        reason = "{'z': True, 'a': {'y': False, 'b': None}}"
        for label, verdict in (("{'z': 1, 'a': 2}", "fail"), ("{'a': 2, 'z': 1}", "unobserved")):
            evidence = {"steps": [{"label": label, "seconds": 0}]}
            with patch.object(verify.NativeProbe, "request", return_value=None):
                expected = verify.judge_loaded(self.items[:1], evidence, {}, ask=Mock(return_value=answer))
            self.assertEqual(expected[0]["verdict"], verdict)
            self.assertTrue(expected[0]["reason"].endswith(reason))
            row = {k: expected[0][k] for k in ("id", "reason", "verdict")}
            with (patch.object(verify.NativeProbe, "request", side_effect=lambda _, op, data:
                               {"rows": [row]} if op == "page-verify-answers" else None),
                  patch.object(verify_judging, "parse_array", side_effect=AssertionError)):
                self.assertEqual(verify.judge_loaded(self.items[:1], evidence, {}, ask=Mock(return_value=answer)),
                                 expected)

        raw = [{"id": "a", "claim": {"z": "pitch", "a": 1},
                "evidence": {"text": False, "unknown": [], "code": True}}]
        derived = {"id": "a", "claim": "{'z': 'pitch', 'a': 1}", "phase": "any",
                   "evidence": ["text", "code"], "source": "derived"}
        plan = {"generic": [0, 1, 2], "derived": [derived], "flags": [False, False]}
        for reply in (plan, None):
            with patch.object(verify.NativeProbe, "request", return_value=reply):
                self.assertEqual(verify.derive_checklist("hover", ask=Mock(return_value=json.dumps(raw))),
                                 [*verify.GENERIC_ITEMS, derived])

    def test_unicode_answer_and_menu_limits_count_characters(self):
        request = "한" * 65532 + " fly"
        answer = "🚀" * 65534 + "[]"
        with patch.object(verify.NativeProbe, "request", return_value=None):
            expected = verify.derive_checklist(request, ask=Mock(return_value=answer))
        self.assertEqual(len(expected), len(verify.GENERIC_ITEMS) + 1)
        plan = {"generic": [0, 1, 2], "derived": [], "flags": [True, False]}
        with patch.object(verify.NativeProbe, "request", return_value=plan) as send:
            self.assertEqual(verify.derive_checklist(request, ask=Mock(return_value=answer)), expected)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[-1]["kind"], "checklist-menu")
        with patch.object(verify.NativeProbe, "request", return_value=None) as send:
            self.assertEqual(verify.derive_checklist(request + "!", ask=Mock(return_value=answer + "!")), expected)
            self.assertFalse(any(c.args[1] in ("page-verify-answers", "page-verify-menu-coverage")
                                 for c in send.call_args_list))

    def test_dense_checklist_retains_ten_valid_claims_and_checks_late_evidence(self):
        import verify_checklist
        raw = [None] * 1500 + [{"id": "Loads Clean", "claim": "ready"}]
        raw.extend({"id": i, "claim": "ready"} for i in range(1, 10))
        raw.append({"id": "input-reaches-controls", "claim": "pitch"})
        answer = json.dumps(raw)
        with patch.object(verify.NativeProbe, "request", return_value=None):
            expected = verify.derive_checklist("hover", ask=Mock(return_value=answer))
        self.assertEqual(expected[:2], verify.GENERIC_ITEMS[1:])
        self.assertEqual(expected[-2]["id"], "9")
        self.assertEqual(expected[-1]["source"], "menu")
        plan = {"generic": [1, 2], "derived": expected[2:-1], "flags": [True, False]}
        ask = Mock(return_value=answer)
        with (patch.object(verify.NativeProbe, "request", return_value=plan) as send,
              patch.object(verify_checklist, "parse_array", side_effect=AssertionError)):
            self.assertEqual(verify.derive_checklist("hover", ask=ask), expected)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[-1]["answer"], answer)
            ask.assert_called_once()
        raw.append({"id": "bad", "claim": "late", "evidence": [{}]})
        ask = Mock(return_value=json.dumps(raw))
        with patch.object(verify.NativeProbe, "request", return_value=None), self.assertRaises(TypeError):
            verify.derive_checklist("hover", ask=ask)
        ask.assert_called_once()

    def test_checklist_batch_keeps_remaining_generic_objects_in_order(self):
        answer = 'Here is the list.\n[{"id":"Loads Clean","claim":"Chosen"}]\nDone.'
        derived = {"id": "loads-clean", "claim": "Chosen", "phase": "any",
                   "evidence": ["screenshots"], "source": "derived"}
        ask = Mock(return_value=answer)
        for reply in ({"generic": [1, 2], "derived": [derived]}, None,
                      {"generic": [True, 2], "derived": [derived]},
                      {"generic": [1, 2], "derived": [{}]}):
            with self.subTest(reply=reply), patch.object(
                verify.NativeProbe, "request", side_effect=lambda _, op, data:
                reply if op == "page-verify-answers" else None,
            ) as request:
                result = verify.derive_checklist("A simple page", ask=ask)
                self.assertEqual(result, [*verify.GENERIC_ITEMS[1:], derived])
                self.assertIs(result[0], verify.GENERIC_ITEMS[1])
                request.assert_any_call("--completion-probe", "page-verify-answers", {
                    "kind": "checklist", "answer": answer,
                    "ids": [item["id"] for item in verify.GENERIC_ITEMS],
                })
                used_old_cleaner = any(call.args[1] == "page-verify-checklist-items"
                                       for call in request.call_args_list)
                self.assertEqual(used_old_cleaner, not reply or reply["derived"] == [{}]
                                 or type(reply["generic"][0]) is bool)
        self.assertEqual(ask.call_count, 4)

    def test_failed_observation_keeps_long_diagnostic_local_and_reuses_answer(self):
        error = "private" * 70000
        evidence = {"observerError": error}
        answer = '[{"id":"a","verdict":"pass"}]'
        rows = [{"id": key, "verdict": "unobserved"} for key in ("a", "b")]
        expected = [{**item, "verdict": "unobserved", "reason": "observer failed: " + error}
                    for item in self.items]
        for reply in ({"rows": rows}, {"rows": rows[::-1]}, {"rows": self.rows}, None):
            ask = Mock(return_value=answer)
            with patch.object(verify.NativeProbe, "request", return_value=reply) as send:
                self.assertEqual(verify.judge_loaded(self.items, evidence, {}, ask=ask), expected)
                send.assert_called_once_with("--completion-probe", "page-verify-answers", {
                    "kind": "screen-error", "answer": answer, "ids": ["a", "b"],
                })
                ask.assert_called_once()
        with patch.object(verify.NativeProbe, "request", return_value=None), self.assertRaises(TypeError):
            verify.judge_loaded(self.items, evidence, {}, ask=Mock(return_value='[{"id":"a","verdict":[]}]'))

    def test_screen_answer_batch_returns_only_decisions_and_preserves_metadata(self):
        ask = Mock(return_value=json.dumps(self.rows))
        with (patch.object(verify.NativeProbe, "request", return_value={"rows": self.rows}) as request,
              patch.object(verify_judging, "parse_array", side_effect=AssertionError)):
            result = verify.judge_loaded(self.items, {}, {"never": "image"}, ask=ask)
        self.assertEqual(result, [{**item, **row} for item, row in zip(self.items, self.rows)])
        request.assert_called_once_with("--completion-probe", "page-verify-answers", {
            "kind": "screen", "answer": ask.return_value, "ids": ["a", "b"],
            "labels": [], "has_timeline": False, "observer_error": None,
        })
        ask.assert_called_once()

    def test_code_batch_selects_only_code_rows_and_omits_source(self):
        items = [*self.items, {"id": "unused", "claim": "private"}]
        rows = [{**row, "evidence": ""} for row in self.rows]
        ask = Mock(return_value=json.dumps(rows))
        with (patch.object(verify.NativeProbe, "request", return_value={"rows": rows}) as request,
              patch.object(verify_judging, "parse_array", side_effect=AssertionError)):
            result = verify.judge_code(items, "source stays here", ask=ask)
        self.assertEqual(result, {row["id"]: {key: row[key] for key in ("verdict", "reason", "evidence")}
                                  for row in rows})
        request.assert_called_once_with("--completion-probe", "page-verify-answers", {
            "kind": "code", "answer": ask.return_value, "ids": ["a", "b"],
        })
        ask.assert_called_once()

    def test_screen_decline_or_invalid_order_falls_back_without_repeating_judge(self):
        answer = json.dumps([None, self.rows[0], {"id": "a", "verdict": "fail", "reason": "changed"}])
        for reply in (None, {"rows": self.rows[::-1]}, {"rows": self.rows[:1]},
                      {"rows": [{**self.rows[0], "verdict": "maybe"}, self.rows[1]]},
                      {"rows": [{**self.rows[0], "reason": 0}, self.rows[1]]}):
            ask = Mock(return_value=answer)
            with self.subTest(reply=reply), patch.object(verify.NativeProbe, "request", return_value=reply):
                result = verify.judge_loaded(self.items, {}, {}, ask=ask)
            self.assertEqual([row["verdict"] for row in result], ["unobserved", "unobserved"])
            self.assertIn("downgraded", result[0]["reason"])
            self.assertEqual(result[1]["reason"], "the judge gave no answer for this item")
            ask.assert_called_once()

    def test_code_decline_rechecks_full_unicode_citation_before_clipping(self):
        cited = "x" * 302 + " 화면.ts:٢"
        ask = Mock(return_value=json.dumps([{"id": "a", "verdict": "fail", "evidence": cited}]))
        with patch.object(verify.NativeProbe, "request", return_value={"rows": self.rows}):
            result = verify.judge_code(self.items, "source", ask=ask)
        self.assertEqual(result["a"], {"verdict": "fail", "evidence": "x" * 300, "reason": ""})
        self.assertEqual(result["b"]["verdict"], "unobserved")
        ask.assert_called_once()

    def test_scalar_code_reasons_and_evidence_keep_python_spelling(self):
        answer = json.dumps([{"id": "a", "verdict": "fail", "reason": True, "evidence": 42},
                             {"id": "b", "verdict": "pass", "reason": [], "evidence": -3}])
        rows = [{"id": "a", "verdict": "unobserved", "reason": "True", "evidence": "42"},
                {"id": "b", "verdict": "pass", "reason": "", "evidence": "-3"}]
        expected = {row["id"]: {k: v for k, v in row.items() if k != "id"} for row in rows}
        for result in (None, {"rows": rows}, {"rows": [{**rows[0], "reason": True}, rows[1]]}):
            ask = Mock(return_value=answer)
            with patch.object(verify.NativeProbe, "request", return_value=result):
                self.assertEqual(verify.judge_code(self.items, "source", ask=ask), expected)
            ask.assert_called_once()

    def test_scalar_ids_and_verdicts_do_not_alias_strings(self):
        items = [{**self.items[0], "id": "1"}, self.items[1]]
        answer = json.dumps([{"id": "1", "verdict": "pass", "reason": "ok", "contradicting_step": [1]},
                             {"id": 1, "verdict": "fail"}, {"id": True, "verdict": "fail"},
                             {"id": "b", "verdict": 1, "reason": "unknown"}])
        rows = [{"id": "1", "verdict": "pass", "reason": "ok"},
                {"id": "b", "verdict": "unobserved", "reason": "unknown"}]
        for reply in (None, {"rows": rows}):
            with patch.object(verify.NativeProbe, "request", return_value=reply):
                self.assertEqual(verify.judge_loaded(items, {}, {}, ask=Mock(return_value=answer)),
                                 [{**item, **row} for item, row in zip(items, rows)])
        for bad in ([{"id": []}], [{"id": "b", "verdict": {}}]):
            with patch.object(verify.NativeProbe, "request", return_value=None), self.assertRaises(TypeError):
                verify.judge_loaded(items, {}, {}, ask=Mock(return_value=json.dumps(bad)))

    def test_malformed_answer_keeps_python_exception(self):
        ask = Mock(return_value="prefix [] []")
        with patch.object(verify.NativeProbe, "request", return_value=None):
            with self.assertRaises(json.JSONDecodeError):
                verify.judge_loaded(self.items, {}, {}, ask=ask)
        ask.assert_called_once()
