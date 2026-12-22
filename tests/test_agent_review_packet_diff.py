"""Review-packet diffs over admitted snapshots, with an offline probe boundary."""
import base64
import difflib
import json
import os
import subprocess
import unittest
from unittest.mock import patch

import agent_review_packet as packet
from support.native_probe_transport import NativeProbe


class DisplayChangeTests(unittest.TestCase):
    def test_interleaved_short_rows_use_shared_labels_before_recovering_invalid_hunks(self):
        import re

        head = [str(i) for i in range(120)]
        old, new = (head + ["", "x"] * 60000 + [tail] for tail in ("old", "new"))
        self.assertLess(len("\r".join(old)), packet._MAX_SOURCE_BYTES)
        diff = list(difflib.unified_diff(old, new, "a/p", "b/p", lineterm=""))
        ops = [*diff[:3], [" ", 3], ["-", 1], ["+", 1]]
        for reply in ({"line_ops": ops}, {"line_ops": ops[:-1]}, None):
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value=reply) as probe,
                  patch.object(difflib, "unified_diff", wraps=difflib.unified_diff) as local):
                result = packet._render_diff(old, new, "p")
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), packet._MAX_BYTES)
            labels = {}
            for rows, side in zip((old, new), payload["aligned_lines"]):
                tokens = re.findall("[a-z]{0,4}[A-Z]", side["labels"])
                self.assertEqual("".join(tokens), side["labels"])
                self.assertEqual([labels.setdefault(line, code)
                                  for line, code in zip(rows, tokens)], tokens)
                self.assertEqual(len(rows), len(tokens))
            self.assertEqual(len(set(labels.values())), len(set(old + new)))
            self.assertEqual(result, (diff, None))
            self.assertEqual(local.called, not reply or reply["line_ops"] != ops)

    def test_alignment_after_plain_normalization_keeps_popular_tail_out_of_definitions(self):
        old, new = (["def work():", "    return " + n] + ["# same"] * 5000 for n in ("1", "2"))
        diff = list(difflib.unified_diff(old, new, "a/p.py", "b/p.py", lineterm=""))
        valid = {"line_ops": [*diff[:3], [" ", 1], ["-", 5001], ["+", 5001]],
                 "definitions": [0], "unindexed": False}
        for change in (valid, dict(valid, line_ops=valid["line_ops"][:-1]), None):
            def respond(_, operation, payload):
                if operation == "normalize-lines":
                    return {"lines": [old, new]}
                if operation == "unified-diff":
                    left, right = payload["aligned_lines"]
                    self.assertIsInstance(left, str)
                    self.assertEqual(left[2:], right[2:])
                    self.assertNotEqual(left[1], right[1])
                    self.assertEqual(payload["definition_spans"], [(1, 2)])
                    return change

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond),
                  patch.object(packet._Context, "changed_defs",
                               return_value=(["work"], False)) as fallback,
                  patch.object(difflib, "unified_diff", wraps=difflib.unified_diff) as local):
                rows, (actual, _, names, gap), combined = packet._packet_change(
                    "p.py", "\r".join(old), "\r".join(new))
            self.assertEqual((actual, rows, names, gap, combined), (diff, new, ["work"], False, False))
            self.assertEqual((fallback.called, local.called), (change is not valid,) * 2)

    def test_display_only_alignment_and_reordered_unique_rows_keep_legacy_recovery(self):
        for tail, spans in (([""] * 130000, None), ([str(i) for i in range(4999)], [])):
            old = tail + ["old"]
            new = tail + ["new"] if spans is None else [*tail[1:], tail[0], "new"]
            diff = list(difflib.unified_diff(old, new, "a/p", "b/p", lineterm=""))
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value=None) as probe):
                self.assertEqual(packet._render_diff(old, new, "p", spans), (diff, None))
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), 1024 * 1024)
            a, b = payload["aligned_lines"]
            if spans is None:
                self.assertNotIn("definition_spans", payload)
                self.assertEqual(a[:-1], b[:-1])
            else:
                self.assertEqual(a[0], b[-2])
                self.assertEqual(a[1:-1], b[:-2])
            self.assertNotEqual(a[-1], b[-1])

    def test_moved_singletons_preserve_definition_edges_around_repeated_comments(self):
        from itertools import groupby

        old, new = [], []
        for i in range(300):
            body = [f"def f{i}():", f"    return {i}"]
            old.extend(["# shared", "# old", *body, "# old"])
            new.extend([*body, "# new", "# shared", "# new"])
        texts = ["\n".join(rows) for rows in (old, new)]
        with (patch.object(NativeProbe, "available", return_value=False),
              patch.object(NativeProbe, "request", return_value=None)):
            _, (diff, _, names, outside), _ = packet._packet_change("p.py", *texts)
        # Deletion at the start touches line one, other edits stay outside.
        self.assertEqual((names, outside), (["f0"], True))
        self.assertNotIn(" # shared", diff)
        ops = diff[:3] + [[sign, len(list(rows))]
                          for sign, rows in groupby(diff[3:], key=lambda line: line[0])]
        for definitions in ([0], [300], [False]):
            def respond(_, action, payload):
                if action == "normalize-lines":
                    self.assertEqual(len(payload["change"]["definition_spans"]), 300)
                    return {"lines": [old, new], "change": {
                        "line_ops": ops, "definitions": definitions, "unindexed": True}}

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond)):
                rows, (actual, _, found, unindexed), combined = packet._packet_change("p.py", *texts)
            self.assertEqual((rows, actual, found, unindexed), (new, diff, names, outside))
            self.assertEqual(combined, type(definitions[0]) is int and definitions[0] == 0)

    def test_insertions_alone_bound_crossing_pairs_with_an_unbroken_old_file(self):
        old = [line for i in range(1200) for line in (str(i % 150), str(150 + i % 150))]
        new = [line for i in range(1, 1201) for line in
               (str(i % 150), str(150 + i % 150), "added")]
        pairs = [(2 * i, 3 * i + 447, 2) for i in range(1051)]
        for display in (False, True):
            blocks = difflib.SequenceMatcher(None, old, new, autojunk=display).get_matching_blocks()
            self.assertEqual(blocks[:-1], pairs)
        expected = list(difflib.unified_diff(old, new, "a/i", "b/i", lineterm=""))
        ops = [*expected[:3], ["+", 447], *([[" ", 2], ["+", 1]] * 1050),
               [" ", 2], ["-", 298], ["+", 1]]
        for lines in (ops, ops[:-2] + [ops[-1]]):
            def respond(_, action, payload):
                if action == "normalize-lines":
                    return {"lines": [old, new], "change": {"line_ops": lines}}

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond),
                  patch.object(difflib, "unified_diff", wraps=difflib.unified_diff) as fallback):
                actual = packet._packet_change("i", "\n".join(old), "\n".join(new))
            self.assertEqual(actual, (new, (expected, None, [], False), False))
            self.assertEqual(fallback.call_count, int(lines is not ops))

    def test_crossing_pairs_keep_longest_ties_and_reject_a_truncated_suffix(self):
        from itertools import groupby

        def rows(shift, gap):
            return [line for i in range(1200) for line in
                    (str((i + shift) % 150), str(150 + (i + shift) % 150), gap)]

        old, new = rows(0, "old"), rows(1, "new")
        blocks = difflib.SequenceMatcher(None, old, new, autojunk=False).get_matching_blocks()
        self.assertEqual(blocks[:-1], [(3 * i, 3 * i + 447, 2) for i in range(1051)])
        expected = list(difflib.unified_diff(old, new, "a/r.txt", "b/r.txt", lineterm=""))
        ops = expected[:3] + [[key, len(list(run))]
                              for key, run in groupby(expected[3:], key=lambda line: line[0])]
        for lines in (ops, ops[:-1], None):
            def respond(_, action, payload):
                if action == "normalize-lines" and lines is not None:
                    return {"lines": [old, new], "change": {"line_ops": lines}}

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond),
                  patch.object(difflib, "unified_diff", wraps=difflib.unified_diff) as fallback):
                actual = packet._packet_change("r.txt", "\n".join(old), "\n".join(new))
            self.assertEqual(actual, (new, (expected, None, [], False), False))
            self.assertEqual(fallback.call_count, int(lines is not ops))

    def test_crossing_single_rows_keep_the_earliest_tie_and_recover_a_bad_tail(self):
        from itertools import groupby

        old = [line for i in range(1500) for line in (str(i % 150), "old")]
        new = [line for i in range(1500) for line in (str((i + 1) % 150), "new")]
        texts = ["\n".join(lines) for lines in (old, new)]
        # Every possible seed has width one. The earliest old row wins
        # even though the first equal new row is late in the first cycle.
        expected = list(difflib.unified_diff(old, new, "a/r.txt", "b/r.txt", lineterm=""))
        self.assertEqual(expected.index(" 0"), 3 + 298)
        ops = expected[:3] + [[key, len(list(run))]
                              for key, run in groupby(expected[3:], key=lambda line: line[0])]
        for rows in (ops, ops[:-1]):
            def respond(_, action, payload):
                if action == "normalize-lines":
                    self.assertEqual(payload["change"], {"before": "a/r.txt", "after": "b/r.txt"})
                    return {"lines": [old, new], "change": {"line_ops": rows}}

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond) as probe,
                  patch.object(difflib, "unified_diff", wraps=difflib.unified_diff) as fallback):
                actual = packet._packet_change("r.txt", *texts)
            self.assertEqual(actual, (new, (expected, None, [], False), False))
            self.assertEqual(fallback.call_count, int(rows is not ops))
            if rows is ops:
                probe.assert_called_once()

    def test_dense_display_extends_popular_edges_without_seeding_a_second_match(self):
        seeds = [str(i) for i in range(100)] * 201
        self.assertGreater(100 * 201 ** 2, 4_000_000)
        for popular in (False, True):
            edge = ["p"] * (400 if popular else 0)
            gap = ["p"] * (700 if popular else 0)
            old, new = ([label, *gap, label, *edge, *seeds, *edge, label] for label in ("a", "b"))
            texts = ["\r".join(rows) for rows in (old, new)]
            self.assertLess(max(map(len, texts)), 256 * 1024)
            expected = list(difflib.unified_diff(old, new, "a/d.txt", "b/d.txt", lineterm=""))
            width = len(gap) + 2
            ops = [*expected[:3], ["-", width], ["+", width], [" ", 3],
                   expected[-6], [" ", 3], ["-", 1], ["+", 1]]
            for reply in (ops, ops[:-1], [*ops[:3], ["-", False], *ops[4:]]):
                def respond(_, action, payload):
                    if action == "normalize-lines":
                        return {"lines": [old, new], "change": {"line_ops": reply}}
                    return None

                with (patch.object(NativeProbe, "available", return_value=True),
                      patch.object(NativeProbe, "request", side_effect=respond) as probe,
                      patch.object(difflib, "unified_diff", wraps=difflib.unified_diff) as local):
                    actual = packet._packet_change("d.txt", *texts)
                self.assertEqual(actual, (new, (expected, None, [], False), False))
                self.assertEqual(local.call_count, int(reply is not ops))
                if reply is ops:
                    probe.assert_called_once()

    def test_alternating_short_rows_keep_the_combined_hunk_after_run_overflow(self):
        count = 85_000
        old, new = [["", "x"] * count + [tail] for tail in ("old", "new")]
        texts = ["\rx\r" * count + tail for tail in ("old", "new")]
        self.assertLess(max(map(len, texts)), 256 * 1024)
        self.assertGreater(len(json.dumps([old, new], separators=(",", ":"))), 1024 * 1024)
        diff = list(difflib.unified_diff(old, new, "a/n.txt", "b/n.txt", lineterm=""))
        reply = {"line_runs": [["", "x"] + [0, 1] * (count - 1) + [tail] for tail in ("old", "new")],
                 "change": {"line_ops": [*diff[:3], [" ", 3], ["-", 1], ["+", 1]]}}
        self.assertLess(len(json.dumps(reply, separators=(",", ":"))), 1024 * 1024)
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value=reply) as probe, \
                patch.object(packet, "_lines", side_effect=AssertionError("normalization replay")), \
                patch.object(difflib, "unified_diff", side_effect=AssertionError("diff replay")):
            self.assertEqual(packet._packet_change("n.txt", *texts), (new, (diff, None, [], False), False))
            probe.assert_called_once()

    def test_backward_run_references_are_local_literal_bounded_and_source_bound(self):
        texts = ("b\nb", "한\r한\r\nb\r한\n한\rb\n한\r한")
        expected = [["b", "b"], ["한", "한", "b", "한", "한", "b", "한", "한"]]
        runs = [["한", 2], "b", 0, 1, 0]
        for second in (runs, [0], [False], [1, "b"], [*runs[:4], 2], [*runs[:4], -1],
                       [*runs[:4], 10**30], [*runs[:4], 1], [*runs, 0], [["x", 2], *runs[1:]]):
            reply = {"line_runs": [[["b", 2]], second], "change": {"line_ops": []}}
            with patch.object(NativeProbe, "request", return_value=reply), \
                    patch.object(packet, "_lines", wraps=packet._lines) as local:
                rows, change = packet._normalized_rows(texts, {})
            self.assertEqual(rows, expected)
            self.assertEqual(change, reply["change"] if second is runs else None)
            self.assertEqual(local.call_count, 0 if second is runs else 2)

    def test_dense_blank_rows_preserve_the_native_hunk_under_the_reply_limit(self):
        count = 180000
        old, new = [[""] * count + [tail] for tail in ("old", "new")]
        self.assertGreater(len(json.dumps([old, new], separators=(",", ":"))), 1024 * 1024)
        texts = ["\r" * count + tail for tail in ("old", "new")]
        diff = list(difflib.unified_diff(old, new, "a/n.txt", "b/n.txt", lineterm=""))
        reply = {"line_runs": [[["", count], tail] for tail in ("old", "new")],
                 "change": {"line_ops": [*diff[:3], [" ", 3], ["-", 1], ["+", 1]]}}
        self.assertLess(len(json.dumps(reply)), 1024)
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value=reply) as probe, \
                patch.object(packet, "_lines", side_effect=AssertionError("normalization replay")), \
                patch.object(difflib, "unified_diff", side_effect=AssertionError("diff replay")):
            self.assertEqual(packet._packet_change("n.txt", *texts), (new, (diff, None, [], False), False))
            probe.assert_called_once()

    def test_row_runs_reject_mixed_shapes_wrong_totals_and_oversized_expansion(self):
        texts = ("한\r\n한\r\r", "x\nx")
        expected = [["한", "한", ""], ["x", "x"]]
        valid = {"line_runs": [[["한", 2], ""], [["x", 2]]]}
        invalid = [None, [["x", True]], [["x", 1]], [["x", 10**30]], [["x", 3]],
                   [["xx", 2]], [["", 2]], [["y", 2]], [[1, 2]], ["x", "\n"], [["x", 2, 3]]]
        for reply in (valid, {**valid, "lines": expected}, {"line_runs": []},
                      *({"line_runs": [valid["line_runs"][0], bad]} for bad in invalid)):
            with patch.object(NativeProbe, "request", return_value=reply), \
                    patch.object(packet, "_lines", wraps=packet._lines) as local:
                self.assertEqual(packet._source_lines(*texts), expected)
                self.assertEqual(local.call_count, 0 if reply is valid else 2)

    def test_dense_unicode_survives_the_real_json_budget_with_combined_selection(self):
        shared = "# " + "한😀" * 37440
        old, new = ([shared, "def f():", f"    return {value}"] for value in (1, 2))
        texts = ["\r\n".join(old) + "\r", "\r".join(new)]
        self.assertLess(max(len(text.encode()) for text in texts), 256 * 1024)
        self.assertGreater(len(json.dumps({"texts": texts})), 1024 * 1024)
        diff = list(difflib.unified_diff(old, new, "a/p.py", "b/p.py", lineterm=""))
        reply = {"lines": [old, new], "change": {
            "line_ops": [*diff[:3], [" ", 2], ["-", 1], ["+", 1]],
            "definitions": [0], "unindexed": False,
        }}

        def respond(args, **kwargs):
            self.assertEqual(args[-2:], ["--review-packet-probe", "normalize-lines"])
            self.assertLess(len(kwargs["input"]), 1024 * 1024)
            request = json.loads(kwargs["input"])
            self.assertEqual(set(request), {"texts_b64", "change"})
            self.assertEqual(request["change"]["definition_spans"], [[2, 3]])
            self.assertEqual([base64.b64decode(s + "==").decode() for s in request["texts_b64"]], texts)
            response = json.dumps({"schema_version": 1, "result": reply}, ensure_ascii=False).encode()
            return subprocess.CompletedProcess(args, 0, response, b"")

        with patch.dict(os.environ, {}, clear=True), patch.object(NativeProbe, "available", return_value=True), \
                patch.object(subprocess, "run", side_effect=respond) as transport, \
                patch.object(packet, "_lines", side_effect=AssertionError("unexpected fallback")):
            rows, (actual, _, names, outside), combined = packet._packet_change("p.py", *texts)
            self.assertEqual((rows, actual, names, outside, combined), (new, diff, ["f"], False, True))
            transport.assert_called_once()

    def test_compact_normalization_recovers_originals_on_decline_and_keeps_small_inputs_plain(self):
        texts = ("😀" * 60000 + "\r\n", "한" * 60000 + "\r")
        for reply in (None, {"lines": [[]]}, {"lines": [["ignored"], [False]]}):
            with patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value=reply) as request:
                self.assertEqual(packet._source_lines(*texts), [[text.rstrip()] for text in texts])
                self.assertEqual(set(request.call_args.args[2]), {"texts_b64"})
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value=None) as request:
            self.assertEqual(packet._source_lines("한\r\n😀"), [["한", "😀"]])
            self.assertEqual(request.call_args.args[2], {"texts": ("한\r\n😀",)})
            self.assertEqual(packet._source_lines(texts[0] + "\ud800", texts[1]),
                             [[texts[0][:-2], "\ud800"], [texts[1][:-1]]])
            request.assert_called_once()

    def test_display_hunks_share_normalization_without_definition_or_contract_work(self):
        # CR-only input can cross 4096 normalized rows inside the LF admission budget.
        tail = ["same"] * 4100
        for rel, old, new, runs in [
            ("notes.txt", ["old", *tail], ["new", *tail], [["-", 4101], ["+", 4101]]),
            ("bad.py", ["a"], ["a", "def ("], [[" ", 1], ["+", 1]]),
            ("new.md", [], ["한글", "😀"], [["+", 2]]),
            ("old.md", ["한글"], [], [["-", 1]]),
        ]:
            before, after = "a/" + rel, "b/" + rel
            diff = list(difflib.unified_diff(old, new, before, after, lineterm=""))
            ops = [*diff[:3], *runs]
            valid = {"line_ops": ops}
            for reply in (valid, None, {"line_ops": ops[:-1]}, {**valid, "definitions": []},
                          {"line_ops": [*ops[:3], ["+", True]]}, {"line_ops": ["wrong", *ops[1:]]}):
                def request(_, action, payload):
                    if action == "normalize-lines":
                        return {"lines": [old, new], "change": reply}
                    return None

                with self.subTest(rel=rel, accepted=reply is valid), \
                        patch.object(NativeProbe, "available", return_value=True), \
                        patch.object(NativeProbe, "request", side_effect=request) as probe, \
                        patch.object(difflib, "unified_diff", wraps=difflib.unified_diff) as fallback:
                    result = packet._packet_change(rel, "\r".join(old), "\r".join(new))
                    self.assertEqual(result, (new, (diff, None, [], False), False))
                    self.assertEqual(probe.call_args_list[0].args[2].get("change"),
                                     {"before": before, "after": after})
                    self.assertEqual(fallback.call_count, int(reply is not valid))
                    self.assertEqual(probe.call_count, 1 if reply is valid else 2)

    def test_normalized_equality_does_not_create_a_diff(self):
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value={"lines": [["a"], ["a"]]}) as probe:
            self.assertIsNone(packet._packet_change("readme.md", "a\r\n", "a\n"))
            probe.assert_called_once()


class SplitDefinitionTests(unittest.TestCase):
    def test_separate_popular_bodies_leave_the_middle_function_unchanged(self):
        a, b = ([f"def {label}_a():"] + ["    pass"] * x +
                [f"    x={x}", "def stable():", "    return 3", f"def {label}_z():"] + ["    ..."] * y
                for label, x, y in (("old", 1600, 1400), ("next", 1500, 1600)))
        for old, new, i, j, label, outside in ((a, b, 1602, 1502, "next", False),
                                               (b, a, 1502, 1602, "old", True)):
            args = ("p.py", "\n".join(old), "\n".join(new))
            with (patch.object(NativeProbe, "available", return_value=False),
                  patch.object(NativeProbe, "request", return_value=None)):
                _, (diff, _, names, gap), _ = packet._packet_change(*args)
            self.assertEqual((names, gap), ([label + "_a", label + "_z"], outside))
            ops = [*diff[:3], ["-", i], ["+", j], [" ", 2],
                   ["-", len(old) - i - 2], ["+", len(new) - j - 2]]
            valid = {"line_ops": ops, "definitions": [0, 1], "unindexed": outside}
            for reply in (valid, dict(valid, line_ops=ops[:-1]), None):
                def respond(_, action, payload):
                    if action == "normalize-lines":
                        return {"lines": [old, new], "change": reply}

                with (patch.object(NativeProbe, "available", return_value=True),
                      patch.object(NativeProbe, "request", side_effect=respond),
                      patch.object(difflib, "SequenceMatcher", wraps=difflib.SequenceMatcher) as matcher):
                    _, (actual, _, chosen, missing), combined = packet._packet_change(*args)
                self.assertEqual((actual, chosen, missing), (diff, names, gap))
                self.assertEqual((combined, matcher.called), (reply is valid, reply is not valid))

    def test_alternating_popular_lines_tie_on_left_start_and_keep_deletion_boundary(self):
        p, q = "    pass", "    ..."
        old = ["def old():"] + [p, q] * 1500
        new = ["def work():"] + [q, p] * 1500
        args = "p.py", "\n".join(old), "\n".join(new)
        exact = difflib.SequenceMatcher(None, old, new, autojunk=False)
        self.assertEqual(exact.get_matching_blocks()[:-1], [(1, 2, 2999)])
        with (patch.object(NativeProbe, "available", return_value=False),
              patch.object(NativeProbe, "request", return_value=None)):
            _, (diff, _, names, gap), _ = packet._packet_change(*args)
        self.assertEqual((names, gap), (["work"], True))
        self.assertEqual(len(diff), len(old) + len(new) + 3)
        ops = [*diff[:3], ["-", len(old)], ["+", len(new)]]
        valid = {"line_ops": ops, "definitions": [0], "unindexed": True}
        for reply in (valid, dict(valid, line_ops=ops[:-1]), dict(valid, definitions=[1]), None):
            def respond(_, action, payload):
                if action == "normalize-lines":
                    return {"lines": [old, new], "change": reply}

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond),
                  patch.object(difflib, "SequenceMatcher", wraps=difflib.SequenceMatcher) as matcher):
                _, (actual, _, selected, missing), combined = packet._packet_change(*args)
            self.assertEqual((actual, selected, missing), (diff, names, gap))
            self.assertEqual((combined, matcher.called), (reply is valid, reply is not valid))

    def test_crossing_popular_runs_keep_exact_selection_and_replay_bad_hunks(self):
        p, q = "    pass", "    ..."
        a = ["def old():"] + [p] * 1300 + [q] * 1100 + [p] * 900 + [q] * 500
        b = ["def work():"] + [q] * 800 + [p] * 1150 + [q] * 1100 + [p] * 950
        for old, new, symbol, i, j in ((a, b, "work", 151, 801), (b, a, "old", 801, 151)):
            args = "p.py", "\n".join(old), "\n".join(new)
            exact = difflib.SequenceMatcher(None, old, new, autojunk=False)
            self.assertEqual(exact.get_matching_blocks()[:-1], [(i, j, 3150)])
            with (patch.object(NativeProbe, "available", return_value=False),
                  patch.object(NativeProbe, "request", return_value=None)):
                _, (diff, _, names, gap), _ = packet._packet_change(*args)
            self.assertEqual((names, gap), ([symbol], False))
            self.assertEqual(len(diff), len(old) + len(new) + 3)
            ops = [*diff[:3], ["-", len(old)], ["+", len(new)]]
            valid = {"line_ops": ops, "definitions": [0], "unindexed": False}
            for reply in (valid, dict(valid, line_ops=ops[:-1]), None):
                def respond(_, action, payload):
                    if action == "normalize-lines":
                        return {"lines": [old, new], "change": reply}

                with (patch.object(NativeProbe, "available", return_value=True),
                      patch.object(NativeProbe, "request", side_effect=respond),
                      patch.object(difflib, "SequenceMatcher", wraps=difflib.SequenceMatcher) as matcher):
                    _, (actual, _, selected, missing), combined = packet._packet_change(*args)
                self.assertEqual((actual, selected, missing), (diff, names, gap))
                self.assertEqual((combined, matcher.called), (reply is valid, reply is not valid))

    def test_uneven_repeated_runs_keep_display_and_exact_deletion_boundaries_separate(self):
        a = ["def old():", *(["    pass"] * 650), "    a=1", *(["    pass"] * 1440),
             "    b=2", *(["    pass"] * 3)]
        b = ["def work():", *(["    pass"] * 900), "    x=3", *(["    pass"] * 1200),
             "    y=4", *(["    pass"] * 13)]
        for old, new, symbol, outside in ((a, b, "work", True), (b, a, "old", False)):
            args = ("p.py", "\n".join(old), "\n".join(new))
            with (patch.object(NativeProbe, "available", return_value=False),
                  patch.object(NativeProbe, "request", return_value=None)):
                _, (diff, _, names, gap), _ = packet._packet_change(*args)
            self.assertEqual((names, gap), ([symbol], outside))
            self.assertEqual(len(diff), 3 + len(old) + len(new))
            ops = [*diff[:3], ["-", len(old)], ["+", len(new)]]
            good = {"line_ops": ops, "definitions": [0], "unindexed": outside}
            for result in (good, dict(good, definitions=[1]), dict(good, line_ops=ops[:-1]), None):
                def respond(_, op, payload):
                    return {"lines": [old, new], "change": result} if op == "normalize-lines" else None

                with (patch.object(NativeProbe, "available", return_value=True),
                      patch.object(NativeProbe, "request", side_effect=respond)):
                    _, (actual, _, selected, gap), combined = packet._packet_change(*args)
                self.assertEqual((actual, selected, gap, combined), (diff, [symbol], outside, result is good))

    def test_sparse_reorder_selects_inserted_and_deletion_neighbors_or_replays(self):
        old = [f"# {i}" for i in range(4100)] + ["def a(): pass", "def b(): pass", "def c(): pass"]
        new = [*old[:-3], old[-2], old[-3], old[-1]]
        args = ("p.py", "\r".join(old), "\r".join(new))
        with patch.object(NativeProbe, "available", return_value=False), \
                patch.object(NativeProbe, "request", return_value=None):
            _, (diff, _, names, outside), _ = packet._packet_change(*args)
        self.assertEqual((names, outside), (["b", "a", "c"], False))
        ops = [*diff[:3], [" ", 3], ["+", 1], [" ", 1], ["-", 1], [" ", 1]]
        valid = {"line_ops": ops, "definitions": [1, 0, 2], "unindexed": False}
        for reply in (valid, None, {**valid, "line_ops": ops[:-1]}, {**valid, "definitions": [3]}):
            def respond(_, action, payload):
                if action == "normalize-lines":
                    self.assertEqual(payload["change"]["definition_spans"],
                                     [(4102, 4102), (4101, 4101), (4103, 4103)])
                    return {"lines": [old, new], "change": reply}
                return None

            with patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", side_effect=respond) as probe, \
                    patch.object(difflib, "SequenceMatcher", wraps=difflib.SequenceMatcher) as matcher:
                rows, (actual, _, selected, gap), combined = packet._packet_change(*args)
                self.assertEqual((rows, actual, selected, gap), (new, diff, names, outside))
                self.assertEqual(combined, reply is valid)
                self.assertEqual(matcher.called, reply is not valid)
                if combined:
                    probe.assert_called_once()

    def test_separated_edits_replay_both_hunks_or_recover_the_whole_change(self):
        plain = ["def work():", *(["    pass"] * 2298), "    return 0"]
        plain[850] = "    middle = 1"
        edited = [*plain[:300], "    left = 2", *plain[300:1500], "    right = 3", *plain[1500:]]
        for old, new, sign in [(plain, edited, "+"), (edited, plain, "-")]:
            diff = list(difflib.unified_diff(old, new, "a/p.py", "b/p.py", lineterm=""))
            headers = [row for row in diff if row.startswith("@@")]
            self.assertEqual(len(headers), 2)
            ops = diff[:2]
            for header in headers:
                ops.extend([header, [" ", 3], [sign, 1], [" ", 3]])
            valid = {"line_ops": ops, "definitions": [0], "unindexed": False}
            for change in (valid, None, {**valid, "line_ops": ops[:-4]},
                           {**valid, "definitions": [0, 0]}):
                def request(_, op, payload):
                    if op == "normalize-lines":
                        self.assertEqual(payload["change"]["definition_spans"], [(1, len(new))])
                        return {"lines": [old, new], "change": change}
                    return None

                with self.subTest(sign=sign, change=change), \
                        patch.object(NativeProbe, "available", return_value=True), \
                        patch.object(NativeProbe, "request", side_effect=request) as probe:
                    _, (actual, _, names, outside), combined = packet._packet_change(
                        "p.py", "\n".join(old), "\n".join(new))
                    self.assertEqual((actual, names, outside, combined), (diff, ["work"], False, change is valid))
                    if combined:
                        probe.assert_called_once()

    def test_unequal_runs_choose_first_complete_window_in_source_order(self):
        long = ["a", "b", "a", "b", "a", "a", "b", "a", "a"]
        short = ["a", "b", "a", "a"]
        for old, new, expected, sign in ((long, short, (2, 0, 4), "-"), (short, long, (0, 2, 4), "+")):
            blocks = difflib.SequenceMatcher(None, old, new, autojunk=False).get_matching_blocks()
            self.assertEqual(blocks[:-1], [expected])
            diff = list(difflib.unified_diff(old, new, "a/p.py", "b/p.py", lineterm=""))
            change = {"line_ops": [*diff[:3], [sign, 2], [" ", 4], [sign, 3]],
                      "definitions": [], "unindexed": True}
            with patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value={
                        "lines": [old, new], "change": change,
                    }) as probe:
                _, (actual, _, names, outside), combined = packet._packet_change(
                    "p.py", "\n".join(old), "\n".join(new))
                self.assertEqual((actual, names, outside, combined), (diff, [], True, True))
                probe.assert_called_once()

    def test_repeated_function_keeps_exact_insert_delete_hunks_and_definition(self):
        plain = ["def work():", *(["    pass"] * 2100), "    return 0"]
        inserted = [*plain[:600], "    switch = True", *plain[600:]]
        for old, new, sign in [(plain, inserted, "+"), (inserted, plain, "-")]:
            args = ("p.py", "\n".join(old), "\n".join(new))
            with patch.object(NativeProbe, "available", return_value=False), \
                    patch.object(NativeProbe, "request", return_value=None):
                _, (diff, _, names, outside), _ = packet._packet_change(*args)
            self.assertEqual((names, outside), (["work"], False))
            self.assertEqual(diff[6], sign + "    switch = True")
            ops = [*diff[:3], [" ", 3], [sign, 1], [" ", 3]]
            valid = {"line_ops": ops, "definitions": [0], "unindexed": False}
            for change in (valid, None, {**valid, "line_ops": ops[:-1]}, {**valid, "definitions": [1]}):
                def request(_, action, payload):
                    if action == "normalize-lines":
                        self.assertEqual(payload["change"]["definition_spans"], [(1, len(new))])
                        return {"lines": [old, new], "change": change}
                    return None

                with self.subTest(sign=sign, accepted=change is valid), \
                        patch.object(NativeProbe, "available", return_value=True), \
                        patch.object(NativeProbe, "request", side_effect=request) as probe:
                    _, (actual, _, selected, gap), combined = packet._packet_change(*args)
                    self.assertEqual((actual, selected, gap), (diff, names, outside))
                    self.assertEqual(combined, change is valid)
                    if combined:
                        probe.assert_called_once()

    def test_longer_unanchored_tail_can_match_an_earlier_position(self):
        plain = ["def work():", *(["    pass"] * 2100)]
        inserted = [*plain[:600], "    switch = True", *plain[600:]]
        matcher = difflib.SequenceMatcher(None, plain, inserted, autojunk=False)
        self.assertEqual(matcher.get_matching_blocks()[1], (1, 601, 1501))
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value=None):
            _, (_, _, names, outside), combined = packet._packet_change(
                "p.py", "\n".join(plain), "\n".join(inserted))
        self.assertEqual((names, outside, combined), (["work"], True, False))
        # The display keeps a much longer prefix. Deriving definitions from
        # that prefix would miss the final deletion outside the function.
        diff = list(difflib.unified_diff(plain, inserted, "a/p.py", "b/p.py", lineterm=""))
        ops = [*diff[:3], [" ", 3], ["-", 1501], ["+", 1502]]
        change = {"line_ops": ops, "definitions": [0], "unindexed": True}
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value={
                    "lines": [plain, inserted], "change": change,
                }) as probe:
            _, (actual, _, selected, gap), combined = packet._packet_change(
                "p.py", "\n".join(plain), "\n".join(inserted))
            self.assertEqual((actual, selected, gap, combined), (diff, names, outside, True))
            probe.assert_called_once()
