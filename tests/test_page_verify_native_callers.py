"""Exercise offline verifier callers with a stub native transport."""

import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import call, patch

from test_page_verify import verify, verify_evidence, verify_judging
from verify_checklist import MENU_ITEMS, ensure_menu_items


class OfflineProbeCallerTests(unittest.TestCase):
    def test_standalone_tables_accept_only_bound_templates_through_4096_rows(self):
        row = dict(id="x\0|", verdict="pass", reason="{}\n한", private="hidden")
        for n in (0, 1, 1025, 4096, 4097):
            rows = [row] * n
            expected = verify._local_table(rows)
            template = verify._local_table([dict(row, id="\0", reason="\0")] * n)
            good = {"table": template, "summary": {"counts": [n, 0, 0, 0], "failing": []}}
            for reply in (good, {"text": "foreign"}, dict(good, table="foreign"), None):
                with (self.subTest(n=n), patch.object(verify.NativeProbe, "available", return_value=True),
                      patch.object(verify.NativeProbe, "request", return_value=reply) as probe,
                      patch.object(verify, "_local_table", wraps=verify._local_table) as local):
                    self.assertEqual(verify.render(rows), expected)
                    admitted = 0 < n <= 4096
                    self.assertEqual(local.call_count, int(not admitted or reply is not good))
                    if admitted:
                        probe.assert_called_once_with("--completion-probe", "page-verify-output", {
                            "mode": "round_slots", "rows": [None] * n,
                        })
                    else:
                        probe.assert_not_called()

    def test_long_standalone_reports_keep_source_and_byte_limits(self):
        render = verify_judging.observation_step_text
        for n in (1025, 4096, 4097):
            rows = [dict(label="seen", seconds=1, text="ok", private="hidden")] * n
            with patch.object(verify.NativeProbe, "available", return_value=False):
                expected = render(rows)
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value={"text": False}) as probe):
                self.assertEqual(render(rows), expected)
                if n > 4096:
                    probe.assert_not_called()
                    continue
                self.assertEqual(probe.call_args.args[1], "page-verify-step-text")
                sent = probe.call_args.args[-1]["rows"]
                self.assertEqual(len(sent), n)
                self.assertNotIn("private", sent[0])
                probe.return_value = {"text": expected}
                self.assertEqual(render(rows), expected)
        with (patch.object(verify.NativeProbe, "available", return_value=True),
              patch.object(verify.NativeProbe, "request") as probe):
            self.assertIsNone(verify_evidence.native_projection("page-verify-source-packet", [{}] * 1025))
            self.assertIsNone(verify_evidence.native_projection("page-verify-result-table", [{"reason": "한" * 40}] * 4096))
            probe.assert_not_called()

    def test_short_effect_summary_uses_positions_for_large_duplicate_identifiers(self):
        key = "한" * 8193
        rows = [dict(id=key, verdict="fail"), dict(verdict="pass"),
                dict(id=key, verdict="fail", basis="unverified")]
        reply = {"counts": [1, 1, 1, 0], "failing": [0, 2]}
        with (patch.object(verify.NativeProbe, "available", return_value=True),
              patch.object(verify.NativeProbe, "request", return_value=reply) as send):
            self.assertEqual(verify._native_round_summary(rows)[1], [key, key])
            self.assertEqual(send.call_args.args[-1], {"rows": ["contradicted", None, "unverified"]})
            for stale in (dict(reply, counts=[1, 2, 0, 0]), dict(reply, failing=[key, key]), None):
                send.return_value = stale
                self.assertIsNone(verify._native_round_summary(rows))

    def test_large_round_summary_keeps_ids_local_and_rejects_misordered_indices(self):
        results = [{"verdict": "pass"}] * 1025
        results[1] = {"verdict": "fail", "id": "private"}
        results[-1] = {"verdict": "fail", "basis": "unchecked", "id": "private"}
        for indices in ([1, 1024], [True, 1024], [1024, 1], [1, 1], [], [1, 1025]):
            reply = {"counts": [1023, 1, 0, 1], "failing": indices}
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value=reply) as request):
                summary = verify._native_round_summary(results)
                if indices == [1, 1024] and type(indices[0]) is int:
                    self.assertEqual(summary[1], ["private", "private"])
                    self.assertEqual(summary[0]["unchecked"], 1)
                else:
                    self.assertIsNone(summary)
                rows = request.call_args.args[-1]["rows"]
                self.assertEqual(rows, [None, "contradicted"] + [None] * 1022 + ["unchecked"])

    def test_effect_log_uses_native_counts_and_recovers_from_invalid_reply(self):
        results = [
            {"id": "pass", "verdict": "pass", "claim": "unused"},
            {"id": "first", "verdict": "fail", "basis": "unverified"},
            {"id": "second", "verdict": "fail"},
        ]
        fallback = {"pass": 1, "contradicted": 1, "unverified": 1, "unchecked": 0}
        for reply, counts in (
            ({"counts": [1, 0, 2, 0], "failing": ["first", "second"]},
             {"pass": 1, "contradicted": 0, "unverified": 2, "unchecked": 0}),
            ({"counts": [1, True, 1, 0], "failing": ["first", "second"]}, fallback),
            (None, fallback),
        ):
            with (self.subTest(reply=reply),
                  tempfile.TemporaryDirectory() as tmp,
                  patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value=reply) as request):
                log = Path(tmp) / "effect.jsonl"
                with patch.dict("os.environ", {"MORU_VERIFY_EFFECT_LOG": str(log)}):
                    verify.log_round([], results, False, 12)
                entry = json.loads(log.read_text())
                self.assertEqual(counts, entry["counts"])
                self.assertEqual(["first", "second"], entry["failing"])
                request.assert_called_once_with("--completion-probe", "page-verify-effect-summary", {
                    "rows": [[None, None], ["unverified", "first"], ["contradicted", "second"]],
                })

    def test_project_fingerprint_uses_native_result_or_preserves_cached_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "dist").mkdir()
            (root / "dist" / "index.html").write_bytes(b"page")
            with patch.object(verify.NativeProbe, "available", return_value=False):
                expected = verify.project_fingerprint(root)
            native = "a" * 64
            for reply, digest in (({"fingerprint": native}, native),
                                  ({"fingerprint": "invalid"}, expected), (None, expected)):
                with (self.subTest(reply=reply),
                      patch.object(verify.NativeProbe, "available", return_value=True),
                      patch.object(verify.NativeProbe, "request", return_value=reply) as request):
                    self.assertEqual(digest, verify.project_fingerprint(root))
                    request.assert_called_once_with("--completion-probe", "page-verify-project-fingerprint", {
                        "project": str(root), "build_root": "auto",
                    })

    def test_relative_fingerprint_anchors_only_workspace_and_preserves_relative_hash_inputs(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
            root = Path(tmp)
            relative = root.relative_to(Path.cwd())
            for name in ("dist", "build", "src"):
                (root / name).mkdir()
                (root / name / "index.html").write_text(name, encoding="utf-8")
            with patch.object(verify.NativeProbe, "available", return_value=False):
                expected = verify.project_fingerprint(root)
                self.assertEqual(verify.project_fingerprint(relative), expected)
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value={"fingerprint": expected}) as send):
                self.assertEqual(verify.project_fingerprint(relative), expected)
                send.assert_called_once_with("--completion-probe", "page-verify-project-fingerprint", {
                    "project": str(root), "build_root": "auto",
                })
                send.reset_mock()
                self.assertEqual(verify.project_fingerprint(relative / "src" / ".."), expected)
                send.assert_not_called()
                send.return_value = None
                self.assertEqual(verify.project_fingerprint(relative), expected)

    def test_source_only_fingerprint_excludes_root_files_until_root_page_exists(self):
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src/a").mkdir(parents=True)
            (root / "src/a/z").write_bytes(b"first")
            (root / "src/a.ts").write_bytes(b"second")
            (root / "notes").write_bytes(b"outside")
            expected = hashlib.sha256(b"src/a/zfirstsrc/a.tssecond").hexdigest()
            with patch.object(verify.NativeProbe, "available", return_value=False):
                self.assertEqual(verify.project_fingerprint(root), expected)
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value={"fingerprint": expected}) as send):
                self.assertEqual(verify.project_fingerprint(root), expected)
                send.assert_called_once_with("--completion-probe", "page-verify-project-fingerprint", {
                    "project": str(root), "build_root": "auto",
                })
                send.return_value = None
                self.assertEqual(verify.project_fingerprint(root), expected)
                (root / "index.html").write_bytes(b"page")
                self.assertNotEqual(verify.project_fingerprint(root), expected)

    def test_fingerprint_selects_build_in_probe_and_defers_to_python_on_decline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("build", "out"):
                (root / name).mkdir()
                (root / name / "index.html").write_text(name)
            with patch.object(verify.NativeProbe, "available", return_value=False):
                fallback = verify.project_fingerprint(root)
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value={"fingerprint": fallback}) as request,
                  patch.object(verify_evidence, "find_dist", side_effect=AssertionError("duplicate lookup"))):
                self.assertEqual(verify.project_fingerprint(root), fallback)
                request.assert_called_once()
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value=None)):
                self.assertEqual(verify.project_fingerprint(root), fallback)
                (root / "out/index.html").write_text("ignored")
                self.assertEqual(verify.project_fingerprint(root), fallback)
                (root / "build/index.html").write_text("changed")
                self.assertNotEqual(verify.project_fingerprint(root), fallback)

    def test_oversized_source_prefix_continues_with_bounded_line_slots(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = [root / name for name in ("large.js", "second.ts", "kept.js", "empty.css")]
            for path, body in zip(paths, ("x" * 280000, "y" * 210000, "a\u2028끝\n", "")):
                path.write_text(body, encoding="utf-8")
            with patch.object(verify_judging, "source_candidates", return_value=paths):
                with patch.object(verify.NativeProbe, "available", return_value=False):
                    expected = verify.collect_source(root)
                self.assertEqual(expected, "=== kept.js\n1: a\n2: 끝\n=== empty.css\n")
                first = dict(numbers=[], included=[], used=0)
                tail = dict(numbers=["1: ", "2: "], included=[1, 2], used=9)
                for last in (tail, None, dict(tail, included=[0, 1, 2]), dict(tail, used=0),
                             dict(tail, included=[]), dict(tail, included=[1])):
                    with (patch.object(verify.NativeProbe, "available", return_value=True),
                          patch.object(verify.NativeProbe, "request", side_effect=[first, last]) as send):
                        self.assertEqual(verify.collect_source(root), expected)
                        self.assertEqual(send.call_count, 2)
                        self.assertEqual(send.call_args_list[0].args[-1], {"rows": [[280000]], "prefix": True})
                        self.assertEqual(send.call_args_list[1].args[-1], {
                            "rows": [[210000], [2, 2], [0, 0]], "prefix": True,
                        })
                with (patch.object(verify.NativeProbe, "available", return_value=True),
                      patch.object(verify.NativeProbe, "request", return_value=None) as send):
                    self.assertEqual(verify.collect_source(root), expected)
                    send.assert_called_once()

    def test_empty_source_receipts_require_proof_of_every_omission(self):
        row = {"name": "x.ts", "text": "a\nb"}
        empty = dict(included=[], used=0, text="")
        with patch.object(verify.NativeProbe, "request", return_value=empty) as probe:
            self.assertEqual(verify_judging._source_prefix([row], 149992), ("", 149992))
            self.assertIsNone(verify_judging._source_prefix([row], 149991))
            self.assertIsNone(verify_judging._source_prefix([dict(row, text="")], 150000))
            for bad in (dict(empty, text="x"), dict(empty, used=True), dict(empty, used=1)):
                probe.return_value = bad
                self.assertIsNone(verify_judging._source_prefix([row], 149992))
            probe.return_value = dict(numbers=[], included=[], used=0)
            large = dict(row, text="a" * 150001)
            self.assertEqual(verify_judging._source_line_plan([large], 149998), ("", 149998))
            self.assertEqual(probe.call_args.args[-1], {"rows": [[150001]], "prefix": True, "prior": 149998})
            self.assertIsNone(verify_judging._source_line_plan([row], 149991))

    def test_source_overflow_after_exact_body_keeps_empty_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = [root / name for name in ("full.js", "next.js", "empty.ts")]
            paths[0].write_text("x" * 149997)
            paths[1].write_text("y" * 260000)
            paths[2].write_text("")
            prefix = "=== full.js\n1: " + "x" * 149997
            replies = [dict(text=prefix, included=[0], used=150000),
                       dict(numbers=[], included=[1], used=0)]
            with (patch.object(verify_judging, "source_candidates", return_value=paths),
                  patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", side_effect=replies) as send):
                self.assertEqual(verify.collect_source(root), prefix + "\n=== empty.ts\n")
                self.assertEqual(send.call_count, 2)
                self.assertEqual(send.call_args.args[-1], {
                    "rows": [[260000], [0, 0]], "prefix": True, "prior": 150000,
                })

    def test_large_first_source_does_not_disable_native_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = [root / name for name in ("huge.js", "wide.ts", "end.js")]
            for path, body in zip(paths, ("x" * 410000, "界" * 140000, "ok")):
                path.write_text(body, encoding="utf-8")
            tail = "=== end.js\n1: ok"
            with patch.object(verify_judging, "source_candidates", return_value=paths):
                with patch.object(verify.NativeProbe, "available", return_value=False):
                    expected = verify.collect_source(root)
                self.assertEqual(expected, "=== wide.ts\n1: " + "界" * 140000 + "\n" + tail)
                for used in (140008, 10000, True):
                    reply = {"numbers": ["1: "], "included": [0, 1], "used": used}
                    with (patch.object(verify.NativeProbe, "available", return_value=True),
                          patch.object(verify.NativeProbe, "request", return_value=reply) as send):
                        self.assertEqual(verify.collect_source(root), expected)
                        send.assert_called_once_with("--completion-probe", "page-verify-source-packet", {
                            "rows": [[1, 140000], [1, 2]], "prefix": True,
                        })

    def test_wide_source_uses_local_lines_and_one_shared_number_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = [root / name for name in ("a.js", "wide.ts", "skip.ts", "empty.js", "end.js")]
            for token, length in (("界", 140000), ("🧪", 90000), ("\x01", 70000)):
                bodies = ("a", token * length + "\u2028\n끝\x85", "x" * (150000 - length), "", "ok")
                for path, body in zip(paths, bodies):
                    path.write_text(body, encoding="utf-8")
                with (patch.object(verify_judging, "source_candidates", return_value=paths),
                      patch.object(verify.NativeProbe, "available", return_value=False)):
                    expected = verify.collect_source(root)
                self.assertNotIn("skip.ts", expected)
                self.assertTrue(expected.endswith("2: \n3: 끝\n=== empty.js\n\n=== end.js\n1: ok"))
                plan = dict(included=[0, 1, 3, 4], numbers=["1: ", "2: ", "3: "], used=length + 21)
                with (patch.object(verify_judging, "source_candidates", return_value=paths),
                      patch.object(verify.NativeProbe, "available", return_value=True),
                      patch.object(verify.NativeProbe, "request", return_value=plan) as send):
                    self.assertEqual(verify.collect_source(root), expected)
                    send.assert_called_once_with("--completion-probe", "page-verify-source-packet", {
                        "rows": [[1, 1], [3, length + 1], [1, 150000 - length], [0, 0], [1, 2]], "prefix": True,
                    })
                    for bad in (None, dict(plan, included=[0, 3, 4]), dict(plan, used=True),
                                dict(plan, numbers=["1: ", "3: ", "2: "]), dict(plan, included=[0, True, 3, 4])):
                        send.return_value = bad
                        self.assertEqual(verify.collect_source(root), expected)

    def test_local_line_plan_checks_prior_and_rejects_unproven_omissions(self):
        rows = [{"name": "long", "text": "\n" * 10}, {"name": "fits", "text": "끝"},
                {"name": "empty", "text": ""}]
        plan = dict(included=[1, 2], numbers=["1: ", "2: "], used=4)
        with patch.object(verify.NativeProbe, "request", return_value=plan) as send:
            self.assertEqual(verify_judging._source_line_plan(rows, 149996),
                             ("=== fits\n1: 끝\n=== empty\n", 150000))
            self.assertEqual(send.call_args.args[-1], {
                "rows": [[10, 0], [1, 1], [0, 0]], "prefix": True, "prior": 149996,
            })
            for bad in (dict(plan, used=3), dict(plan, numbers=["1: "]), dict(plan, numbers=["1: ", "9: "]),
                        dict(plan, included=[1]), dict(plan, included=[2, 1]), dict(plan, included=[True, 2])):
                send.return_value = bad
                self.assertIsNone(verify_judging._source_line_plan(rows, 149996))

    def test_source_prefix_retains_later_files_and_checks_body_cost(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = [root / name for name in ("a.ts", "big.js", "skip.js", "end.js")]
            for path, content in zip(paths, ("界", "x" * 400_000, "y" * 149_994, "ok")):
                path.write_text(content, encoding="utf-8")
            prefix = {"text": "=== a.ts\n1: 界", "included": [0], "used": 4}
            for response in (prefix, None, {**prefix, "used": 0}, {**prefix, "included": [True]},
                             {**prefix, "included": [1]}, {**prefix, "text": "other"}):
                with (patch.object(verify_judging, "source_candidates", return_value=paths),
                      patch.object(verify.NativeProbe, "available", return_value=True),
                      patch.object(verify.NativeProbe, "request", return_value=response) as probe):
                    self.assertEqual(verify.collect_source(root), "=== a.ts\n1: 界\n=== end.js\n1: ok")
                    probe.assert_called_once_with("--completion-probe", "page-verify-source-packet", {
                        "rows": [{"name": "a.ts", "text": "界"}], "prefix": True,
                    })

    def test_source_continuation_preserves_prior_and_falls_back_only_for_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "a.ts"
            path.write_text("界", encoding="utf-8")
            paths = [path] * 1025
            unit = "=== a.ts\n1: 界"
            first = {"text": "\n".join([unit] * 1024), "included": list(range(1024)), "used": 4096}
            last = {"text": unit, "included": [0], "used": 4}
            for reply in (last, None, dict(last, used=150000), dict(last, included=[False])):
                with (patch.object(verify_judging, "source_candidates", return_value=paths),
                      patch.object(verify.NativeProbe, "available", return_value=True),
                      patch.object(verify.NativeProbe, "request", side_effect=[first, reply]) as probe):
                    self.assertEqual(verify.collect_source(root), "\n".join([unit] * 1025))
                    self.assertEqual(probe.call_args.args[-1], {
                        "rows": [{"name": "a.ts", "text": "界"}], "prefix": True, "prior": 4096,
                    })

    def test_source_packets_charge_utf8_and_json_escaping_separately_from_numbered_cost(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = [root / "한.ts", root / "b.js"]
            for token in ("界", "\x01"):
                content = token * 70000
                if token == "\x01":
                    content = token * 35000
                for path in paths:
                    path.write_text(content, encoding="utf-8")
                used = len(content) + 3
                chunks = [f"=== {p.name}\n1: {content}" for p in paths]
                replies = [dict(text=text, used=used, included=[0]) for text in chunks]
                for tail in (replies[1], None):
                    with (patch.object(verify_judging, "source_candidates", return_value=paths),
                          patch.object(verify.NativeProbe, "available", return_value=True),
                          patch.object(verify.NativeProbe, "request", side_effect=[replies[0], tail]) as send):
                        self.assertEqual(verify.collect_source(root), "\n".join(chunks))
                        self.assertEqual(send.call_count, 2)
                        self.assertEqual(send.call_args.args[-1]["prior"], used)
                        for request in send.call_args_list:
                            rows = request.args[-1]["rows"]
                            self.assertEqual(len(rows), 1)
                            self.assertLess(len(json.dumps(rows, ensure_ascii=False).encode()), 400000)

    def test_source_packet_splits_escaped_transport_before_utf8_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = [root / name for name in ("a.js", "b.ts")]
            content = "🧪" * 45000
            for path in paths:
                path.write_text(content, encoding="utf-8")
            chunks = [f"=== {path.name}\n1: {content}" for path in paths]
            replies = [dict(text=text, included=[0], used=45003) for text in chunks]
            with (patch.object(verify_judging, "source_candidates", return_value=paths),
                  patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", side_effect=replies) as send):
                self.assertEqual(verify.collect_source(root), "\n".join(chunks))
                self.assertEqual(send.call_count, 2)
                self.assertEqual(send.call_args.args[-1]["prior"], 45003)
                for request in send.call_args_list:
                    self.assertLessEqual(len(json.dumps(request.args[-1])), 1024 * 1024)
                both = {"rows": [call.args[-1]["rows"][0] for call in send.call_args_list]}
                self.assertGreater(len(json.dumps(both)), 1024 * 1024)
                self.assertLess(len(json.dumps(both, ensure_ascii=False).encode()), 400000)

    def test_unicode_source_budget_matches_split_lines(self):
        for delimiter in ("\r\n", "\x85", "\u2028", "\u2029", "\x1f"):
            for tail in ("", "마지막"):
                text = f"화면{delimiter}{delimiter}😀{delimiter}{tail}"
                raw = {"name": "a.ts", "text": text}
                legacy = {"name": "a.ts", "lines": text.splitlines()}
                self.assertEqual(verify_judging._source_size(raw), verify_judging._source_size(legacy))

    def test_projection_callers_send_only_admitted_rows_and_fall_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "page.ts").write_text("α\n\nω", encoding="utf-8")
            (root / "secret.ts").write_text("excluded", encoding="utf-8")
            cases = [
                ("source-packet", lambda: verify.collect_source(root),
                 [{"name": "page.ts", "text": "α\n\nω"}],
                 "=== page.ts\n1: α\n2: \n3: ω"),
                ("step-text", lambda: verify_judging.observation_step_text([
                    {"label": "mobile-1", "seconds": 0.5, "text": "界" * 401, "overflowX": 0, "ignored": "x"},
                ]), [{"label": "mobile-1", "seconds": 0.5, "text": "界" * 401, "overflow": 0}],
                 "- mobile-1 (0.5s): " + "界" * 400 + " [overflowX=0]"),
            ]
            for operation, project_rows, rows, expected in cases:
                calls = [call("--completion-probe", f"page-verify-{operation}", {"rows": rows})]
                if operation == "source-packet":
                    calls.insert(0, call("--workflow-query-probe", "path-inventory", {
                        "root": str(root), "patterns": ["*"], "recursive": True, "exclude": [],
                    }))
                for response, output in (({"text": "native"}, "native"), ({"text": []}, expected), (None, expected)):
                    replies = [response]
                    if operation == "source-packet":
                        inventory = {"paths": ["page.ts", "secret.ts"], "count": 2}
                        replies.insert(0, inventory if response is not None else None)
                    with (self.subTest(operation=operation, response=response),
                          patch.object(verify_judging.subprocess, "run", side_effect=OSError("no Git")),
                          patch.object(verify.NativeProbe, "available", return_value=True),
                          patch.object(verify.NativeProbe, "request", side_effect=replies) as request):
                        self.assertEqual(output, project_rows())
                        self.assertEqual(calls, request.call_args_list)

    def test_unverified_plan_selects_rows_and_falls_back_on_invalid_plan(self):
        rows = [
            {"id": "first", "verdict": "fail", "basis": "unverified", "reason": "missed"},
            {"id": "hidden", "verdict": "pass", "basis": "unverified"},
            {"id": "last", "verdict": "fail", "basis": "unverified"},
        ]
        for reply in ({"indices": [0, 2], "all_unverified": False}, None,
                      {"indices": [2, 0], "all_unverified": False},
                      {"indices": [0, True], "all_unverified": False},
                      {"indices": [0, 2], "all_unverified": True}):
            with (self.subTest(reply=reply),
                  patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value=reply) as request):
                self.assertEqual([rows[0], rows[2]], verify.unverified_items(rows))
                request.assert_called_once_with("--completion-probe", "page-verify-unverified-plan", {
                    "rows": [[True, True], [False, True], [True, True]],
                })
        with patch.object(verify.NativeProbe, "request") as request:
            self.assertEqual([], verify.unverified_items([]))
            self.assertEqual(4097, len(verify.unverified_items([rows[0]] * 4097)))
            request.assert_not_called()

    def test_unverified_summary_uses_one_native_call_with_selected_rows(self):
        rows = [
            {"id": "first", "verdict": "fail", "basis": "unverified", "claim": "Moves"},
            {"id": "hidden", "verdict": "pass", "basis": "unverified", "claim": "Other"},
            {"id": "last", "verdict": "fail", "basis": "unverified", "reason": "Not seen"},
        ]
        for reply in ({"text": "Native summary"}, {"text": []}, {"text": ""}, None):
            with (self.subTest(reply=reply),
                  patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value=reply) as request):
                summary = verify.reported_unverified_text(rows)
                if reply == {"text": "Native summary"}:
                    self.assertEqual("Native summary", summary)
                else:
                    self.assertIn("- first: Moves (unverified)\n- last:  (Not seen)", summary)
                    self.assertNotIn("hidden", summary)
                request.assert_called_once_with("--completion-probe", "page-verify-unverified-plan", {
                    "report_rows": [
                        {"id": "first", "claim": "Moves", "reason": "unverified"},
                        {"id": "last", "claim": "", "reason": "Not seen"},
                    ],
                })

    def test_long_disclosure_reuses_direct_reasons_without_losing_items(self):
        reason = "unknown " * 9
        rows = [dict(id=str(i), verdict="fail", basis="unverified", reason=reason) for i in range(1025)]
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify.reported_unverified_text(rows)
        for reply in ({"text": expected}, {"text": "missing"}, {"text": expected.replace("- 1:", "1:")}, None):
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value=reply) as send):
                self.assertEqual(verify.reported_unverified_text(rows), expected)
                projected = send.call_args.args[-1]["report_rows"]
                self.assertEqual(projected[0]["reason"], reason)
                self.assertEqual(projected[-1], {"id": "1024", "claim": "", "reason_ref": 0})
                self.assertNotIn("reason_ref", rows[-1])

    def test_cli_all_unverified_exits_unsuccessfully_without_observer_error(self):
        missed = {"id": "missed", "verdict": "fail", "basis": "unverified", "reason": "missing"}
        passed = {"id": "passed", "verdict": "pass", "reason": "seen"}
        for rows, expected in (([], 0), ([missed], 1), ([missed, passed], 0)):
            reply = {"indices": [0], "failed": len(rows) == 1}
            for response in (reply, None):
                with (self.subTest(rows=rows, response=response),
                      tempfile.TemporaryDirectory() as tmp,
                      patch.object(verify, "derive_any", return_value=[]),
                      patch.object(verify, "observe_with_mobile"),
                      patch.object(verify, "judge_any", return_value=rows),
                      patch.object(verify, "finalize", return_value=rows),
                      patch.object(verify.NativeProbe, "available", return_value=True),
                      patch.object(verify.NativeProbe, "request", side_effect=lambda _, operation, payload:
                                   response if operation == "page-verify-output" else None) as request,
                      redirect_stdout(StringIO())):
                    evidence = Path(tmp) / "evidence"
                    evidence.mkdir()
                    (evidence / "observations.json").write_text("{}")
                    self.assertEqual(expected, verify.main([
                        "--url", "offline", "--request", "fixture", "--out", tmp,
                    ]))
                    if rows:
                        request.assert_called_once_with("--completion-probe", "page-verify-output", {
                            "mode": "cli_slots", "rows": [[True, True, False, False]] + [[False] * 4] * (len(rows) - 1),
                        })
                    else:
                        request.assert_not_called()

    def test_feedback_keeps_pass_metadata_local_and_reuses_earlier_failure_reasons(self):
        reason = "공통" * 100
        rows = [{"id": "pass", "verdict": "pass", "reason": "private" * 60000},
                {"id": "a", "verdict": "fail", "claim": "A", "reason": reason, "private": True},
                {"id": "b", "verdict": "fail", "claim": "B", "reason": reason, "basis": "unverified"},
                {"id": "c", "verdict": "fail", "basis": "unchecked", "claim": "private"}]
        with patch.object(verify.NativeProbe, "available", return_value=False):
            lines, unchecked = verify.failing_lines(rows)
            message = verify.feedback_text(rows)
        for render, expected, success, empty in (
                (verify.failing_lines, (lines, unchecked), {"lines": lines, "unchecked": unchecked},
                 {"lines": [], "unchecked": []}),
                (verify.feedback_text, message, {"text": message}, {"text": ""})):
            for reply in (success, empty, None):
                with (patch.object(verify.NativeProbe, "available", return_value=True),
                      patch.object(verify.NativeProbe, "request", return_value=reply) as send):
                    self.assertEqual(render(rows), expected)
                    wire = send.call_args.args[-1]["results"]
                    self.assertNotIn("private", str(wire))
                    self.assertEqual(wire[1]["reason_ref"], 0)
                    self.assertNotIn("reason", wire[1])

    def test_retry_feedback_consumes_native_failure_lines_with_exact_fallback(self):
        rows = [{"id": "first", "verdict": "fail", "claim": "Works.", "reason": "broken"},
                {"id": "maybe", "verdict": "fail", "basis": "unverified", "claim": "Moves.", "reason": "not seen"},
                {"id": "later", "verdict": "fail", "basis": "unchecked"}]
        lines = ["- first: Works. Observed: broken",
                 "- maybe: Moves. Could not be confirmed (not seen); report this as unverified rather than claiming it passed."]
        for formatter, mode, note in (
            (verify.feedback_text, "retry", "Not checked yet because a basic check failed: later."),
            (verify.remaining_text, "final", "Not checked because a basic check was still failing: later."),
        ):
            with patch.object(verify_evidence.NativeProbe, "available", return_value=False):
                expected = formatter(rows)
            self.assertIn("\n".join(lines), expected)
            self.assertIn(note, expected)
            for response in ({"text": expected}, {"text": False}, None, {"lines": lines, "unchecked": ["later"]}):
                with (self.subTest(mode=mode, response=response),
                      patch.object(verify_evidence.NativeProbe, "available", return_value=True),
                      patch.object(verify_evidence.NativeProbe, "request", return_value=response) as request,
                      patch.object(verify, "_reference_failing_lines", wraps=verify._reference_failing_lines) as fallback):
                    self.assertEqual(formatter(rows), expected)
                    request.assert_called_once_with("--completion-probe", "page-verify-failure-lines", {
                        "results": rows, "message": mode,
                    })
                    self.assertEqual(fallback.call_count, 0 if response == {"text": expected} else 1)

    def test_standard_ux_coverage_adds_only_missing_applicable_menu_items(self):
        rules = [[row["applies"], row["covered"], row.get("excludes", "")] for row in MENU_ITEMS]
        for request_text, items, flags in (
            ("TAKE-OFF and orbit", [], [True, True]),
            ("비행land 화면drag", [], [False, False]),
            ("비행 land・dragging", [], [True, True]),
            ("take✈off・pan글", [], [True, False]),
            ("take✈✈off・pan", [], [False, True]),
            ("flİght and ſwipe", [], [True, True]),
            ("lıft off rocKet", [], [False, False]),
            ("²land pan²", [], [False, False]),
            ("비행 flight", [{"id": "ready", "claim": "한글 PITCH"}], [False, False]),
            ("Rocket takeoff over a panorama", [], [False, False]),
            ("take\noff", [], [False, False]),
            ("Landing and mouse", [{"id": "pitch", "claim": "Already covers pointer."}], [False, False]),
        ):
            for response in ({"flags": flags}, None, {"flags": [1, False]}):
                with (self.subTest(request_text=request_text, response=response),
                      patch.object(verify_evidence.NativeProbe, "request", return_value=response) as request):
                    result = ensure_menu_items(request_text, items)
                    self.assertEqual([row["id"] for row in items] +
                                     [row["id"] for row, enabled in zip(MENU_ITEMS, flags) if enabled],
                                     [row["id"] for row in result])
                    request.assert_called_once_with("--completion-probe", "page-verify-menu-coverage", {
                        "request": request_text,
                        "observed": " ".join(f"{row['id']} {row['claim']}" for row in items).lower(),
                        "rules": rules,
                    })

    def test_pointer_occlusion_preserves_group_order_and_python_repr(self):
        text = {"caption": "it's hidden\n"}
        hit = {"reaches": False, "invisible": True, "x": 2, "y": 3, "by": "div", "text": text}
        evidence = {
            "inputProbes": {"primary": [hit, {"invisible": True}]},
            "mobileInputProbes": {"canvasRunning": {**hit, "reaches": None, "x": 4}},
        }
        expected = [f"desktop primary: input at (2,3) for the main action lands on invisible <div> {text!r}",
                    f"mobile canvasRunning: input at (4,3) for the scene lands on invisible <div> {text!r}"]
        for response in ({"indices": [[0], [], [], [], [], [0]]}, None,
                         {"indices": [[2], [], [], [], [], [0]]}):
            with (self.subTest(response=response),
                  patch.object(verify_evidence.NativeProbe, "available", return_value=True),
                  patch.object(verify_evidence.NativeProbe, "request", return_value=response) as request):
                self.assertEqual(expected, verify.invisible_blockers(evidence))
                request.assert_called_once_with("--completion-probe", "page-verify-pointer-occlusion", {
                    "groups": [[{"reaches": False, "invisible": True}, {"invisible": True}],
                               [], [], [], [], [{"reaches": None, "invisible": True}]],
                })

    def test_compact_pointers_hide_values_and_reject_missing_or_invented_blockers(self):
        points = [{"reaches": 0}, {}, {"reaches": [], "invisible": "private", "x": 1, "y": 2},
                  {"reaches": "false", "invisible": {"private": True}}]
        evidence = {"inputProbes": {"primary": points}}
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify.invisible_blockers(evidence)
        self.assertEqual(len(expected), 1)
        for indices in ([2], [], [3], [1, 2], [True], None):
            reply = {"indices": [indices, [], [], [], [], []]}
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value=reply) as send):
                self.assertEqual(verify.invisible_blockers(evidence), expected)
                self.assertEqual(send.call_args.args[-1]["groups"], ["0123", "", "", "", "", ""])

    def test_sparse_pointer_points_preserve_missing_and_null(self):
        points = [{}, {"invisible": True}, {"reaches": None, "invisible": True, "x": 0, "y": 1},
                  {"reaches": False}]
        evidence = {"inputProbes": {"primary": points}}
        with patch.object(verify_evidence.NativeProbe, "available", return_value=False):
            expected = verify.invisible_blockers(evidence)
        self.assertEqual(len(expected), 1)
        for reply in (None, {"indices": [[2], [], [], [], [], []]}, {"indices": [[False], [], [], [], [], []]},
                      {"indices": [[], [], [], [], [], []]}, {"indices": [[1], [], [], [], [], []]}):
            with (patch.object(verify_evidence.NativeProbe, "available", return_value=True),
                  patch.object(verify_evidence.NativeProbe, "request", return_value=reply) as request):
                self.assertEqual(verify.invisible_blockers(evidence), expected)
                self.assertEqual(request.call_args.args[-1]["groups"][0], [
                    {}, {"invisible": True}, {"reaches": None, "invisible": True}, {"reaches": False},
                ])

    def test_derived_checklist_validates_native_shape_and_keeps_python_defaults(self):
        raw = [{"id": "Show -- Progress!", "claim": "🧪" * 301, "evidence": ["unknown"]},
               {"id": "missing claim"}]
        derived = {"id": "show----progress", "claim": "🧪" * 300, "phase": "any",
                   "evidence": ["screenshots"], "source": "derived"}
        for reply in ({"rows": [derived]}, None, {"rows": [{}]},
                      {"rows": [{**derived, "evidence": ["unknown"]}]}):
            with (self.subTest(reply_kind=type(reply).__name__),
                  patch.object(verify_evidence.NativeProbe, "request",
                               side_effect=lambda _, operation, payload:
                               reply if operation == "page-verify-checklist-items" else None) as request):
                items = verify.derive_checklist("Show progress.", ask=lambda *a, **k: json.dumps(raw))
                self.assertEqual([derived], [item for item in items if item["source"] == "derived"])
                request.assert_any_call(
                    "--completion-probe", "page-verify-checklist-items", {"items": raw})

    def test_multilingual_ids_keep_lowercase_order_and_reject_unfiltered_replies(self):
        from verify_checklist import clean_items
        raw = [{"id": name, "claim": "표시"} for name in
               ("한글 Loads🌎Clean!", "İK--한글 2", "화면", "A" * 47 + "界x")]
        with patch.object(verify.NativeProbe, "request", return_value=None):
            expected = clean_items(raw)
        self.assertEqual([row["id"] for row in expected], ["loads-clean", "i-k---2", "", "a" * 47 + "-"])
        for reply in (expected, [dict(expected[0], id="한글")], [dict(expected[0], id="a" * 49)],
                      [dict(expected[0], claim="x" * 301)], [dict(expected[0], phase="")]):
            with patch.object(verify.NativeProbe, "request", return_value={"rows": reply}):
                self.assertEqual(clean_items(raw), expected)

    def test_large_observer_errors_keep_details_local_and_reject_later_matches(self):
        detail = "private" * 30000 + "observer failed: first"
        rows = [{"verdict": "fail", "basis": basis, "reason": reason}
                for basis, reason in [("contradicted", detail), ("unverified", detail),
                                      ("unverified", "observer failed: later")]]
        for index in (1, True, 0, 2, 3, -1, None):
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value={"index": index}) as request):
                self.assertEqual(verify.observer_error_reason(rows), detail)
                request.assert_called_once_with("--completion-probe", "page-verify-observer-error", {
                    "signals": [[True, False, True], [True, True, True], [True, True, True]]})

    def test_observer_error_recognition_retains_first_unverified_observer_failure(self):
        expected = "observer failed: no captured frames"
        rows = [{"verdict": "fail", "basis": "contradicted", "reason": "observer failed: not unverified"},
                {"verdict": "fail", "basis": "unverified", "reason": "missing evidence"},
                {"verdict": "fail", "basis": "unverified", "reason": expected},
                {"verdict": "fail", "basis": "unverified", "reason": "observer failed: later"}]
        for reply in ({"reason": expected}, None, {"reason": False}, {"reason": expected, "extra": 1},
                      {"reason": ""}, {"reason": "observer failed: later"}):
            with (self.subTest(reply=reply),
                  patch.object(verify_evidence.NativeProbe, "available", return_value=True),
                  patch.object(verify_evidence.NativeProbe, "request", return_value=reply) as request):
                self.assertEqual(expected, verify.observer_error_reason(rows))
                request.assert_called_once_with(
                    "--completion-probe", "page-verify-observer-error", {"results": rows})

    def test_standalone_render_reuses_only_visible_step_prefixes(self):
        prefix = "界" * 400
        steps = [{"label": "first", "seconds": 0, "text": prefix + "private" * 60000},
                 {"label": "mobile-a", "seconds": 1, "overflowX": 2, "text": prefix + "different"},
                 {"label": "last", "seconds": 2, "text": prefix}]
        expected = f"- first (0s): {prefix}\n- mobile-a (1s): {prefix} [overflowX=2]\n- last (2s): {prefix}"
        for reply in ({"text": expected}, {"text": False}, None):
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value=reply) as send):
                self.assertEqual(verify_judging.observation_step_text(steps), expected)
                rows = send.call_args.args[-1]["rows"]
                self.assertEqual([r["text"] for r in rows], [prefix, {"excerpt": 0}, {"excerpt": 0}])
                self.assertTrue(steps[1]["text"].endswith("different"))

    def test_dense_observation_frames_preserve_visible_text_and_label_identity(self):
        steps = [dict(label=f"late-0123456{i}-" + "hidden" * 25, seconds=i,
                      text="가" * 400 + str(i), screenshot="private") for i in range(4096)]
        steps[0].update(label="mobile-01234hidden", seconds=-0.0, overflowX=1.25)
        steps[1].update(label="initial-extra-hidden", seconds=1e-7, text="")
        steps[2].update(label="default-view-hidden", seconds=2**64)
        steps[4]["text"] = steps[3]["text"]
        steps[5] = dict(steps[3])
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify_judging.observation_step_text(steps)
            chosen = verify.select_steps(steps)
        selected = [i for i, s in enumerate(steps) if any(s is c for c in chosen)]
        self.assertIn(5, selected)
        self.assertNotIn(4, selected)
        frames = [[f"- {s['label'][:12]} ({s['seconds']}s): ", " [overflowX=1.25]" if not i else ""]
                  for i, s in enumerate(steps)]
        with (patch.object(verify.NativeProbe, "available", return_value=True),
              patch.object(verify.NativeProbe, "request", return_value={"frames": frames}) as send):
            self.assertTrue(verify_judging.observation_step_text(steps) == expected)
            send.assert_called_once()
            rows = send.call_args.args[-1]["rows"]
            self.assertEqual(rows[0], ["mobile-01234", -0.0, "+", "1.25"])
            self.assertEqual(rows[1], ["initial-extr", "1e-07", "", None])
            self.assertEqual(rows[2], ["default-view", str(2**64), "+", None])
            self.assertLess(len(json.dumps(rows).encode()), 400000)
            send.return_value = {"frames": frames, "indices": selected, "timeline": "(none)"}
            send.reset_mock()
            view = verify_judging._native_evidence_view(steps, {}, True)
            self.assertTrue(view == (expected + "\nTIMELINE:\n(none)", chosen))
            send.assert_called_once()
            wire = send.call_args.args[-1]
            self.assertEqual(wire["local_steps"], rows)
            self.assertEqual(wire["row_refs"][3:6], [3, 4, 3])
            self.assertEqual(wire["text_ids"][3:6], [3, 3, 3])
            for literal in ("hidden", "가", "private"):
                self.assertNotIn(literal, str(wire))
            send.return_value = {"selected": selected}
            send.reset_mock()
            self.assertEqual(verify.select_steps(steps), chosen)
            send.assert_called_once()
            sample = send.call_args.args[-1]
            self.assertEqual(sample["row_refs"], wire["row_refs"])
            self.assertEqual(sample["frames"], [[r[0], i] for r, i in zip(rows, wire["text_ids"])])
            self.assertTrue(steps[-1]["text"].endswith("4095"))

    def test_compact_step_rows_validate_every_slot_and_decline_oversized_batches(self):
        steps = [dict(label="mobile-long-key", seconds=i, text="🧪" * 401, overflowX=i) for i in range(256)]
        frames = [[f"- mobile-long- ({i}s): ", f" [overflowX={i}]"] for i in range(256)]
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify_judging.observation_step_text(steps)
        with (patch.object(verify.NativeProbe, "available", return_value=True),
              patch.object(verify.NativeProbe, "request", return_value={"frames": frames}) as send):
            self.assertTrue(verify_judging.observation_step_text(steps) == expected)
            self.assertEqual(send.call_args.args[-1]["rows"][-1], ["mobile-long-", 255, "+", 255])
            for malformed in (None, {"frames": frames, "extra": 0}, {"frames": frames[:-1]},
                              {"frames": frames[::-1]}, {"frames": [False, *frames[1:]]},
                              {"frames": [[frames[0][0], ""], *frames[1:]]}):
                send.return_value = malformed
                self.assertTrue(verify_judging.observation_step_text(steps) == expected)
            send.reset_mock()
            verify_judging.observation_step_text(steps * 16 + steps[:1])
            send.assert_not_called()

    def test_observer_numbers_keep_signed_zero_and_unusual_python_spellings(self):
        steps = [{"label": "initial", "seconds": -0.0},
                 {"label": "mobile-menu", "seconds": 2.0, "overflowX": -12},
                 {"label": "late", "seconds": 1e-7},
                 {"label": "last", "seconds": 2**64}]
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify_judging.observation_step_text(steps)
        for reply in (None, {"text": expected}, {"text": True}):
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value=reply) as probe):
                self.assertEqual(verify_judging.observation_step_text(steps), expected)
                rows = probe.call_args.args[-1]["rows"]
                self.assertEqual(json.dumps([r["seconds"] for r in rows]), json.dumps([-0.0, 2.0, "1e-07", str(2**64)]))
                self.assertEqual(rows[1]["overflow"], -12)

    def test_combined_view_keeps_dense_timeline_text_and_times_local(self):
        samples = [{"t": i / 10, "text": "private" if i < 479 else "changed"} for i in range(480)]
        steps = [dict(label="initial", seconds=0, text="start", screenshot="private.jpg")]
        for positions in ([0, 479], [0, 478], [False, 479], None):
            reply = {"indices": [0], "text": "- initial (0s): start", "timeline": positions}
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value=reply) as send):
                view = verify_judging._native_evidence_view(steps, {"timeline": samples}, True)
                send.assert_called_once()
                self.assertEqual(send.call_args.args[-1]["samples"], [0] * 479 + [1])
                self.assertNotIn("private", str(send.call_args))
                if positions and type(positions[0]) is int and positions[1] == 479:
                    self.assertEqual(view, ("- initial (0s): start\nTIMELINE:\n- 0.0s: private\n- 47.9s: changed", steps))
                else:
                    self.assertIsNone(view)

    def test_dense_timelines_project_full_identities_before_clipping(self):
        samples = [{"t": i / 10, "text": "界" * 160 + str((i // 2) % 2)} for i in range(4096)]
        evidence = {"timeline": samples}
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify_judging.timeline_text(evidence)
        indices = verify_judging.spread(list(range(0, 4096, 2)), 70)
        self.assertEqual(len(expected.splitlines()), 70)
        for positions in (indices, [False] + indices[1:], indices[:-1], [0, 4095], None):
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value={"indices": positions}) as send):
                self.assertEqual(verify_judging.timeline_text(evidence), expected)
                self.assertEqual(send.call_args.args[-1], {"samples": [0, 0, 1, 1] * 1024})

    def test_recurring_timeline_text_keeps_transitions_without_mutating_evidence(self):
        first, second = "a" * 160 + "1" * 401000, "a" * 160 + "2" * 401000
        samples = [{"t": i + 0.125, "text": text, "private": "hidden"}
                   for i, text in enumerate((first, first, second, first))]
        evidence = {"timeline": samples}
        expected = "\n".join(f"- {t}s: " + "a" * 160 for t in (0.125, 2.125, 3.125))
        for result in ({"text": expected}, None, {"text": False}):
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value=result) as probe):
                self.assertEqual(verify_judging.timeline_text(evidence), expected)
                self.assertEqual(probe.call_args.args[-1]["samples"], [
                    {"seconds": "0.125", "excerpt": first[:160]}, {"seconds": "1.125", "text_ref": 0},
                    {"seconds": "2.125", "excerpt": second[:160]}, {"seconds": "3.125", "text_ref": 0},
                ])
                self.assertEqual(samples[1]["text"], first)

    def test_judge_prompt_uses_timeline_projection_with_exact_fallback(self):
        evidence = {"timeline": [
            {"t": 0, "text": None}, {"t": 0.5, "text": "🧪" * 161},
            {"t": 1, "text": "🧪" * 161}, {"t": 1.5, "text": "ready"},
        ]}
        expected = "- 0.5s: " + "🧪" * 160 + "\n- 1.5s: ready"
        for reply in ({"text": expected}, None, {"text": []}, {"text": expected, "extra": True}):
            with (self.subTest(reply=reply),
                  patch.object(verify_evidence.NativeProbe, "available", return_value=True),
                  patch.object(verify_evidence.NativeProbe, "request", return_value=reply) as request):
                def ask(_model, content, **_kwargs):
                    self.assertEqual(expected + "\n", content[0]["text"].partition("\nTIMELINE:\n")[2])
                    return "[]"

                self.assertEqual([], verify.judge_loaded([], evidence, {}, ask=ask))
                request.assert_called_once_with("--completion-probe", "page-verify-timeline-text", {
                    "samples": [evidence["timeline"][0], {"t": 0.5, "excerpt": "🧪" * 160},
                                {"t": 1, "text_ref": 1}, evidence["timeline"][3]],
                })

    def test_code_judge_qualifies_only_failure_citations_and_falls_back(self):
        items = [{"id": key, "claim": key, "evidence": ["code"]} for key in ("line", "bare", "pass")]
        answers = [{"id": "line", "verdict": "fail", "evidence": "src/app.test-file.ts:22 counter"},
                   {"id": "bare", "verdict": "fail", "evidence": "counter expression"},
                   {"id": "pass", "verdict": "pass", "evidence": ""}]
        for reply in ({"flags": [True, False]}, None, {"flags": [True, 0]}, {"flags": [True]}):
            with (self.subTest(reply=reply),
                  patch.object(verify_evidence.NativeProbe, "available", return_value=True),
                  patch.object(verify_evidence.NativeProbe, "request", side_effect=[None, reply]) as request):
                result = verify.judge_code(items, "fixture source", ask=lambda *a, **k: json.dumps(answers))
                self.assertEqual(["fail", "unobserved", "pass"], [row["verdict"] for row in result.values()])
                self.assertEqual(request.call_args_list, [
                    call("--completion-probe", "page-verify-answers", {
                        "kind": "code", "ids": ["line", "bare", "pass"], "answer": json.dumps(answers),
                    }),
                    call("--completion-probe", "page-verify-code-citation-flags", {
                        "citations": [answers[0]["evidence"], answers[1]["evidence"]],
                    }),
                ])
        unicode_answer = {**answers[0], "evidence": "화면.ts:٢ code"}
        with patch.object(verify_evidence.NativeProbe, "request", return_value=None):
            self.assertEqual("fail", verify.judge_code(
                items[:1], "fixture source", ask=lambda *a, **k: json.dumps([unicode_answer]))["line"]["verdict"])

    def test_long_step_view_keeps_full_text_equality_without_sending_suffixes(self):
        prefix = "界" * 400
        steps = [{"label": f"late-{i}", "seconds": i, "text": prefix + suffix}
                 for i, suffix in enumerate(("private", "private", "changed"))]
        steps.append({"label": "initial", "seconds": 0})
        with (patch.object(verify_evidence.NativeProbe, "available", return_value=True),
              patch.object(verify_evidence.NativeProbe, "request", return_value=None) as probe):
            self.assertIsNone(verify_judging._native_evidence_view(steps, {"timeline": [{"t": 1, "text": "ok"}]}, True))
            payload = probe.call_args.args[-1]
            self.assertEqual(payload["text_ids"], [1, 1, 2, 0])
            self.assertEqual([row["text"] for row in payload["steps"]], [prefix] * 3 + [""])
            self.assertEqual(steps[0]["text"], prefix + "private")

    def test_long_view_keeps_hidden_suffix_identity_and_shares_rendered_excerpts(self):
        steps = [dict(label="late-view", seconds=i, text="x" * 400 + "private") for i in range(1025)]
        for step in steps[900:-1]:
            step.update(label="idle", text="")
        steps[-1]["text"] += "changed"
        with patch.object(verify.NativeProbe, "available", return_value=False):
            text = verify_judging.observation_step_text(steps) + "\nTIMELINE:\n(none)"
            selected = verify.select_steps(steps)
        with (patch.object(verify.NativeProbe, "available", return_value=True),
              patch.object(verify.NativeProbe, "request",
                           return_value={"text": text, "indices": [0, 1024]}) as send):
            self.assertEqual(verify_judging._native_evidence_view(steps, {}, True), (text, selected))
            payload = send.call_args.args[-1]
            self.assertEqual(payload["text_ids"][-2:], [0, 2])
            self.assertEqual(payload["steps"][-1]["text"], {"excerpt": 0})
            self.assertNotIn("private", str(payload))

    def test_large_distinct_excerpts_use_one_view_and_keep_local_text_at_each_position(self):
        steps = [dict(label=f"idle-{i}", seconds=i, text=f"{i}:" + "가" * 400 + "hidden")
                 for i in range(500)]
        steps[0].update(label="mobile-test", seconds=-0.0, overflowX=1.25)
        steps[1].update(label="initial", text="")
        for i in (4, 5, 6):
            steps[i].update(label="late-same", text="🧪" * 400 + ("b" if i == 6 else "a"))
        timeline = [{"t": i, "text": str(i // 150)} for i in range(300)]
        evidence = {"steps": steps, "timeline": timeline}
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify_judging.observation_step_text(steps) + "\nTIMELINE:\n" + verify_judging.timeline_text(evidence)
            chosen = verify.select_steps(steps)
        frames = [[f"- {s['label']} ({s['seconds']}s): ", " [overflowX=1.25]" if not i else ""]
                  for i, s in enumerate(steps)]
        reply = {"frames": frames, "indices": [0, 1, 4, 6], "timeline": [0, 150]}
        with (patch.object(verify.NativeProbe, "available", return_value=True),
              patch.object(verify.NativeProbe, "request", return_value=reply) as send):
            self.assertEqual(verify_judging._native_evidence_view(steps, evidence, True), (expected, chosen))
            send.assert_called_once()
            wire = send.call_args.args[-1]
            self.assertNotIn("가", str(wire))
            self.assertNotIn("hidden", str(wire))
            self.assertEqual(wire["text_ids"][4:7], [4, 4, 5])
            self.assertEqual(wire["local_steps"][1]["text"], "")
            self.assertEqual(wire["row_refs"][6], 6)
            for broken in (dict(reply, frames=frames[:-1]), dict(reply, frames=frames[::-1]),
                           dict(reply, frames=[["bad", 1], *frames[1:]]), dict(reply, timeline=[0]),
                           dict(reply, indices=[1, 0]), dict(reply, text="extra"), None):
                send.return_value = broken
                self.assertIsNone(verify_judging._native_evidence_view(steps, evidence, True))
            send.return_value = dict(reply, indices=[], timeline="(none)")
            view = verify_judging._native_evidence_view(steps, {"timeline": [{"t": 0, "text": None}]}, False)
            self.assertEqual(view, (expected.split("\nTIMELINE:")[0] + "\nTIMELINE:\n(none)", []))
            self.assertTrue(steps[-1]["text"].endswith("hidden"))

    def test_repeated_control_identity_expands_only_equal_frames(self):
        for same in (True, False):
            steps = [{"label": "initial", "seconds": 0}]
            steps.extend({"label": f"control-{i}", "seconds": i} for i in range(10))
            steps[-1]["screenshot"] = "private-a"
            steps.append(dict(steps[-1], screenshot="private-a" if same else "private-b"))
            steps.extend({"label": f"late-{i}", "seconds": i} for i in range(5))
            with patch.object(verify.NativeProbe, "available", return_value=False):
                expected = verify.select_steps(steps)
            indices = list(range(16)) if same else [*range(11), *range(12, 17)]
            response = {"text": "- initial (0s): \nTIMELINE:\n(none)", "indices": indices}
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value=response) as send):
                view = verify_judging._native_evidence_view(steps, {}, True)
                self.assertEqual(view[1], expected)
                self.assertEqual(send.call_args.args[-1]["row_refs"][11], 10 if same else 11)
                self.assertNotIn("private-", str(send.call_args))

    def test_repeated_label_distinct_text_view_matches_reference(self):
        steps = [{"label": "initial", "seconds": 0}]
        steps.extend({"label": "late-view", "seconds": i, "text": str(i), "image": f"private-{i}"}
                     for i in range(1, 18))
        with patch.object(verify_evidence.NativeProbe, "available", return_value=False):
            expected = verify.select_steps(steps)
        reply = {"text": "- initial (0s): \nTIMELINE:\n(none)",
                 "indices": [0, 1, 5, 9, 13, 17]}
        for response in (reply, None, {**reply, "indices": [0, 1, 1]}):
            with (patch.object(verify_evidence.NativeProbe, "available", return_value=True),
                  patch.object(verify_evidence.NativeProbe, "request", return_value=response) as probe):
                view = verify_judging._native_evidence_view(steps, {}, True)
                self.assertNotIn("private-", str(probe.call_args))
                if response is reply:
                    self.assertEqual(view[1], expected)
                    self.assertIs(view[1][-1], steps[-1])
                else:
                    self.assertIsNone(view)

    def test_unicode_code_citation_flags_match_offline_regex(self):
        for citation, valid in (("화면.ts:٢", True), ("src/界.脚本:４", True), ("a.b:²", False),
                                (".ts:1", False), ("a.b/c:2", False), ("🍀.ts:3", False)):
            item = {"id": "a", "claim": "visible", "evidence": ["code"]}
            answer = json.dumps([{"id": "a", "verdict": "fail", "evidence": citation}])
            for flags in (None, {"flags": [valid]}, {"flags": [1]}):
                with (self.subTest(citation=citation, flags=flags),
                      patch.object(verify_evidence.NativeProbe, "available", return_value=True),
                      patch.object(verify_evidence.NativeProbe, "request", side_effect=[None, flags])):
                    rows = verify.judge_code([item], "fixture", ask=lambda *a, **kw: answer)
                    self.assertEqual(rows["a"]["verdict"], "fail" if valid else "unobserved")

    def test_sample_preserves_old_probe_order_and_equal_frame_expansion(self):
        late = {"label": "late-a", "text": "same"}
        initial = {"label": "initial"}
        for steps, indices, expected in [
            ([late, initial, {"label": "mobile-a"}], [1, 2, 0], [late, initial]),
            ([late, late.copy(), initial], [0, 2], [late, late]),
        ]:
            with (patch.object(verify_evidence.NativeProbe, "available", return_value=True),
                  patch.object(verify_evidence.NativeProbe, "request", return_value={"indices": indices})):
                self.assertEqual(verify.select_steps(steps, 2), expected)

    def test_long_repeated_labels_expand_exact_rows_before_truncation(self):
        late = {"label": "late-a", "text": "abc", "screenshot": "private"}
        steps = [late, dict(late, screenshot="other"), late.copy()] + [{"label": "initial"}] * 1023
        for selected in ([0, 2], [2, 0], [0, 2, 3], [True]):
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value={"selected": selected}) as send):
                chosen = verify.select_steps(steps, 2)
                self.assertEqual(chosen, [late, late])
                self.assertIs(chosen[1], steps[2])
                payload = send.call_args.args[-1]
                self.assertEqual(payload["row_refs"][:5], [0, 1, 0, 3, 3])
                self.assertNotIn("private", str(payload))

    def test_long_sample_compares_hidden_suffix_and_preserves_empty_frames(self):
        prefix = "비공개" * 50000
        texts = [prefix, prefix, prefix + "!", None, "", prefix]
        steps = [{"label": f"late-{i}", "text": value} for i, value in enumerate(texts)]
        indices = [0, 2, 3, 4, 5]
        for reply in ({"indices": indices}, None, {"indices": [False]}):
            with (patch.object(verify_evidence.NativeProbe, "available", return_value=True),
                  patch.object(verify_evidence.NativeProbe, "request", return_value=reply) as request):
                self.assertEqual(verify.select_steps(steps, 5), [steps[i] for i in indices])
                self.assertEqual(request.call_args.args[-1], {
                    "frames": [[f"late-{i}", n] for i, n in enumerate([1, 1, 2, 0, 0, 1])],
                    "limit": 5, "late_limit": 5,
                })

    def test_sample_indices_select_original_frames_and_preserve_late_sampling_fallback(self):
        steps = [{"label": "initial"}, {"label": "control-menu"}]
        steps += [{"label": f"late-{index}", "text": str(index)} for index in range(7)]
        steps.insert(3, {"label": "late-repeated", "text": "0"})
        indices = [0, 2, 5, 6, 7, 9]
        expected = [steps[index] for index in indices]
        for reply in ({"indices": indices}, None, {"indices": [True]}, {"indices": [0, 0]},
                      {"indices": [len(steps)]}):
            with (self.subTest(reply=reply),
                  patch.object(verify_evidence.NativeProbe, "available", return_value=True),
                  patch.object(verify_evidence.NativeProbe, "request", return_value=reply) as request):
                selected = verify.select_steps(steps, 6)
                self.assertEqual(expected, selected)
                self.assertIs(expected[-1], selected[-1])
                request.assert_called_once_with("--completion-probe", "page-verify-screenshot-sample", {
                    "steps": [{"label": step["label"], "text": step.get("text")} for step in steps],
                    "limit": 6, "late_limit": 5,
                })

    def test_citation_flags_validate_only_failure_citations_and_keep_python_fallback(self):
        items = [{"id": key, "claim": key, "phase": "initial", "evidence": ["text"]}
                 for key in ("captured", "invented", "passed")]
        evidence = {"steps": [{"label": "initial", "seconds": 0}]}
        answers = [
            {"id": "captured", "verdict": "fail", "reason": "observed", "contradicting_step": "initial"},
            {"id": "invented", "verdict": "fail", "reason": "asserted", "contradicting_step": "never captured"},
            {"id": "passed", "verdict": "pass", "reason": "visible"},
        ]
        expected = [
            {**items[0], "verdict": "fail", "reason": "observed"},
            {**items[1], "verdict": "unobserved",
             "reason": "downgraded: a fail needs a contradicting step; judge said: asserted"},
            {**items[2], "verdict": "pass", "reason": "visible"},
        ]
        for reply in ({"flags": [True, False, True]}, None, {"flags": [True]}, {"flags": [True, 0, True]}):
            with (self.subTest(reply=reply),
                  patch.object(verify_evidence.NativeProbe, "available", return_value=True),
                  patch.object(verify_evidence.NativeProbe, "request", side_effect=[None, None, reply]) as request):
                self.assertEqual(expected, verify.judge_loaded(
                    items, evidence, {}, ask=lambda *args, **kwargs: json.dumps(answers)))
                self.assertEqual(request.call_args_list, [
                    call("--completion-probe", "page-verify-step-text", {
                        "rows": [{"label": "initial", "seconds": 0, "text": "", "overflow": None}],
                    }),
                    call("--completion-probe", "page-verify-answers", {
                        "kind": "screen", "ids": ["captured", "invented", "passed"], "answer": json.dumps(answers),
                        "labels": ["initial"], "has_timeline": False, "observer_error": None,
                    }),
                    call("--completion-probe", "page-verify-citation-flags", {
                        "labels": ["initial"], "has_timeline": False,
                        "citations": ["initial", "never captured", None],
                    }),
                ])

    def test_large_blocking_rounds_share_classes_and_keep_mixed_reasons_local(self):
        first = dict(verdict="fail", basis="private", reason=23)
        second = dict(verdict="fail", basis="unverified", reason="observer failed: first")
        rows = [first, second, dict(verdict="pass"), dict(verdict="fail", basis="unchecked")] * 1024
        with patch.object(verify.NativeProbe, "available", return_value=True):
            for flags in ([True, False, False, False], [False] * 4, [True] * 4):
                with patch.object(verify.NativeProbe, "request", return_value={"flags": flags}) as send:
                    self.assertEqual(verify.blocking_failures(rows), [first] * 1024)
                    self.assertEqual(len(send.call_args.args[-1]["results"]), 4)
                    self.assertNotIn("private", str(send.call_args))
            with patch.object(verify.NativeProbe, "request", return_value={"index": 1}) as send:
                self.assertEqual(verify.observer_error_reason(rows[:2]), second["reason"])
                self.assertEqual(send.call_args.args[-1], {"signals": [[True, False, False], [True]*3]})

    def test_blocking_flags_keep_original_rows_and_ignore_unverified_checks(self):
        rows = [{"id": "visible", "verdict": "fail"},
                {"id": "not observed", "verdict": "fail", "basis": "unverified"},
                {"id": "not checked", "verdict": "fail", "basis": "unchecked"},
                {"id": "pass", "verdict": "pass"}]
        for reply in ({"flags": [True, False, False, False]}, None, {"flags": []},
                      {"flags": [1, False, False, False]}):
            with (self.subTest(reply=reply),
                  patch.object(verify_evidence.NativeProbe, "available", return_value=True),
                  patch.object(verify_evidence.NativeProbe, "request", return_value=reply) as request):
                selected = verify.blocking_failures(rows)
                self.assertEqual([rows[0]], selected)
                self.assertIs(rows[0], selected[0])
                request.assert_called_once_with("--completion-probe", "page-verify-blocking-flags", {
                    "results": [{"verdict": row["verdict"], "basis": row.get("basis")} for row in rows],
                })

    def assert_probe(self, operation, payload, call, fallback):
        rows = [dict(fallback[0], reason="observer failed: failed")]
        reply = {"rows": rows}

        def respond(_protocol, selected, _payload):
            return reply if selected == operation else None

        with patch.object(verify_evidence.NativeProbe, "available", return_value=True), \
                patch.object(verify_evidence.NativeProbe, "request", side_effect=respond) as request:
            self.assertEqual(call(), fallback)
            request.assert_any_call("--completion-probe", operation, payload)
            for declined in (None, {"rows": ["bad row"]}, {"rows": [], "unknown": True}, {"rows": []},
                             {"rows": [{"id": "stub", "verdict": "pass"}]},
                             {"rows": [dict(rows[0], verdict="pass")]}):
                with self.subTest(declined=declined):
                    reply = declined
                    self.assertEqual(call(), fallback)

    def test_basic_results_forward_offline_inputs(self):
        items = [{"id": "action-responds"}]
        self.assert_probe(
            "page-verify-basic-results",
            {"items": items, "observer_error": "failed", "has_primary_action": False, "failures": []},
            lambda: verify.basic_results(items, {"observerError": "no page"}, []),
            [{"id": "action-responds", "verdict": "unobserved", "reason": "observer failed: no page"}],
        )

    def test_basic_retry_preserves_private_metadata_and_last_failure(self):
        items = [dict(id="other"), dict(id="failed", claim="private"), dict(id="action-responds")] * 1024
        failures = [dict(id="other", verdict="fail", reason="private-" + str(i)) for i in range(2)]
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify.basic_results(items, {}, failures)
        rows = [dict(id="failed", verdict="fail", reason=""),
                dict(id="other", verdict="pass", reason="no basic problem observed"),
                dict(id="action-responds", verdict="unobserved", reason="no main action was found to use")]
        for reply in (rows, rows[::-1], rows[1:], [dict(rows[0], verdict="pass"), *rows[1:]]):
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value={"rows": reply}) as send):
                actual = verify.basic_results(items, {}, failures)
                self.assertEqual(actual, expected)
                self.assertIs(actual[0], failures[1])
                self.assertNotIn("private", str(send.call_args))
                self.assertEqual(len(send.call_args.args[-1]["items"]), 3)

    def test_long_action_history_keeps_late_canvas_changes_and_declines_raw_frames(self):
        items = [{"id": "action-responds"}]
        base = {"label": "initial", "text": "private", "shotHash": "same"}
        for count, change in [(1025, {}), (4096, {"shotHash": "different"}),
                              (4096, {"text": 3}), (4097, {})]:
            steps = [base] * (count - 1) + [{**base, "label": "end", **change}]
            evidence = {"steps": steps, "primaryAction": True, "secondaryControls": []}
            with patch.object(verify.NativeProbe, "available", return_value=False):
                expected = verify_evidence.floor_results(items, evidence)
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", return_value={"rows": expected}) as probe):
                self.assertEqual(verify_evidence.floor_results(items, evidence), expected)
                if count > 4096 or "text" in change:
                    probe.assert_not_called()
                else:
                    frames = probe.call_args.args[-1]["steps"]
                    self.assertEqual(frames[-1], {"label": "end", "text": 0,
                                                  "shotHash": count - 1 if change else 0})
                    self.assertNotIn("private", str(frames))

    def test_floor_payload_uses_independent_frame_positions_without_capture_data(self):
        items = [{"id": "action-responds"}]
        base = {"label": "initial", "text": "private page", "shotHash": "private hash", "screenshot": "private.png"}
        for change in ({}, {"text": ""}, {"shotHash": "other"}):
            steps = [base, {**base, **change}, {**base, "label": "end"}]
            evidence = {"steps": steps, "primaryAction": True, "secondaryControls": []}
            with patch.object(verify.NativeProbe, "available", return_value=False):
                expected = verify_evidence.floor_results(items, evidence)
            self.assertEqual(bool(expected), not change)
            for reply in (None, {"rows": expected}, {"rows": [False]}):
                with (patch.object(verify.NativeProbe, "available", return_value=True),
                      patch.object(verify.NativeProbe, "request", return_value=reply) as probe):
                    self.assertEqual(verify_evidence.floor_results(items, evidence), expected)
                    self.assertEqual(probe.call_args.args[-1]["steps"], [
                        {"text": 0, "shotHash": 0},
                        {"text": int("text" in change), "shotHash": int("shotHash" in change)},
                        {"text": 0, "shotHash": 0, "label": "end"},
                    ])

    def test_floor_results_forward_console_and_observation_flags(self):
        items = [{"id": "loads-clean", "claim": "private"}, {"id": "no-console-errors"},
                 {"id": "unrelated"}, {"id": "loads-clean", "basis": "custom"}]
        steps = [{"label": "first"}]
        evidence = {"steps": steps, "consoleErrors": ["broken"], "secondaryControls": []}
        keys = [{"id": "loads-clean"}, {"id": "no-console-errors"}]
        rows = [{**key, "verdict": "fail", "reason": "first: console error broken"} for key in keys]
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify_evidence.floor_results(items, evidence)
        with (patch.object(verify.NativeProbe, "available", return_value=True),
              patch.object(verify.NativeProbe, "request", return_value={"rows": rows}) as probe):
            with patch.object(verify_evidence, "_floor_reference", side_effect=AssertionError):
                self.assertEqual(verify_evidence.floor_results(items, evidence), expected)
            probe.assert_any_call("--completion-probe", "page-verify-floor-results", {
                "items": keys, "steps": steps, "first_console_error": "broken",
                "invisible_blockers": [], "has_primary_action": False, "has_secondary_controls": True})
            for bad in ([], rows[:1], rows * 2, [*rows, {"id": "foreign"}],
                        [{**rows[0], "claim": "replacement"}, rows[1]], [{**rows[0], "verdict": "pass"}, rows[1]]):
                probe.return_value = {"rows": bad}
                self.assertEqual(verify_evidence.floor_results(items, evidence), expected)

    def test_distinct_retry_reasons_keep_private_metadata_and_explicit_basis(self):
        items = [dict(id=f"private-{i}", verdict="unobserved", reason=str(i) + "💡" * 400,
                      source="local") for i in range(129)]
        items.append(dict(id="error", verdict="fail", basis="custom", reason="private"))
        with patch.object(verify.NativeProbe, "request", return_value=None):
            expected = verify.finalize(items, {})
        reply = [dict(id=str(i), verdict="fail", basis="unverified", reason=row["reason"])
                 for i, row in enumerate(expected[:-1])]
        reply.append(dict(id="129", verdict="fail", basis="contradicted"))
        with patch.object(verify, "native_rows", return_value=reply) as probe:
            self.assertEqual(verify._normalize_retry(items), expected)
            wire = probe.call_args.args[1]["settled"]
            self.assertEqual(wire[0], dict(id="0", verdict="unobserved", reason=items[0]["reason"][:388]))
            self.assertEqual(wire[-1], dict(id="129", verdict="fail"))
            for bad in (dict(reply[0], reason="changed"), dict(reply[0], source="changed"),
                        dict(id="0", verdict="fail", reason=reply[0]["reason"])):
                probe.return_value = [bad, *reply[1:]]
                self.assertIsNone(verify._normalize_retry(items))

    def test_normalization_receives_already_settled_input(self):
        original = [{"id": "input-reaches-controls", "verdict": "pass", "reason": "judge answer"}]
        settled = [{"id": "input-reaches-controls", "verdict": "unobserved", "reason": "input was not probed"}]
        expected = [{"id": "input-reaches-controls", "verdict": "fail", "basis": "unverified",
                     "reason": "unverified: input was not probed"}]
        operation = "page-verify-normalize-verdicts"
        for rows in (expected, [], original, [dict(expected[0], id="other")], ["bad row"], None):
            with (patch.object(verify.NativeProbe, "available", return_value=True),
                  patch.object(verify.NativeProbe, "request", side_effect=lambda _, op, data:
                               {"rows": rows} if op == operation else None) as request):
                self.assertEqual(verify.finalize(original, {}), expected)
                request.assert_any_call("--completion-probe", operation, {"settled": settled})

    def test_mixed_clear_points_share_one_request_and_long_blockers_preserve_separators(self):
        target = {"id": "input-reaches-controls"}
        points = [{"reaches": ["private"], "invisible": "yes"}, {"reaches": 0, "invisible": {}},
                  {"invisible": []}, {"reaches": 0.5}]
        evidence = {"inputProbes": {"canvasRunning": points}}
        screen = [dict(target, verdict="fail", reason="judge")]
        with patch.object(verify.NativeProbe, "available", return_value=False):
            expected = verify.finalize(screen, evidence)
        with (patch.object(verify.NativeProbe, "available", return_value=True),
              patch.object(verify.NativeProbe, "request", return_value={"rows": expected}) as send):
            self.assertEqual(verify.finalize(screen, evidence), expected)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[-1]["groups"], ["", "", "3011", "", "", ""])
            self.assertNotIn("private", str(send.call_args))
        for length in (397, 398, 399, 400, 2000):
            lines = ["界" * length, "💡" * 1000, "private"]
            row = dict(target, verdict="fail", reason="; ".join(lines)[:400])
            for result in (row, dict(row, reason="stale")):
                with patch.object(verify.NativeProbe, "request", return_value={"rows": [result]}) as send:
                    self.assertEqual(verify_evidence.settle_input_items([target], {}, blockers=lines), [row])
                    self.assertNotIn("private", str(send.call_args))
                    self.assertEqual("; ".join(send.call_args.args[-1]["invisible_blockers"])[:400], row["reason"])

    def test_input_settlement_is_driven_by_formatted_pointer_probe_evidence(self):
        target = {"id": "input-reaches-controls", "verdict": "pass", "reason": "judge", "source": "checklist"}
        unrelated = {"id": "loads-clean", "verdict": "pass"}
        results = [target, unrelated]
        evidence = {
            "inputProbes": {"primary": {"reaches": True}},
            "mobileInputProbes": {"primary": {"reaches": False, "invisible": True, "x": 1, "y": 2,
                                               "by": "div", "text": "🧪" * 400}},
        }
        prefix = "mobile primary: input at (1,2) for the main action lands on invisible <div> '"
        blocker = prefix + "🧪" * 400 + "'"
        results.append({**target, "source": "derived"})
        decision = {"id": target["id"], "verdict": "fail", "reason": blocker[:400]}
        for rows in ([decision], [], [decision, decision], [{**decision, "verdict": "pass"}],
                     [{**decision, "source": "changed"}], [{**decision, "reason": blocker}]):
            def respond(protocol, operation, payload):
                return {"rows": rows} if operation == "page-verify-settle-input-items" else None

            with patch.object(verify.NativeProbe, "request", side_effect=respond) as request:
                actual = verify_evidence.settle_input_items(results, evidence)
                self.assertEqual(actual, [{**target, **decision}, unrelated, {**results[-1], **decision}])
                self.assertIs(actual[1], unrelated)
                request.assert_any_call("--completion-probe", "page-verify-settle-input-items", {
                    "results": [{"id": target["id"]}], "invisible_blockers": [blocker], "probed": True,
                })
        with patch.object(verify.NativeProbe, "request") as request:
            self.assertEqual(verify_evidence.settle_input_items([unrelated], {}, blockers=[]), [unrelated])
            request.assert_not_called()

    def test_repeated_merge_facts_keep_local_ids_and_validate_code_evidence(self):
        statuses = ["pass", "unobserved", "fail"]
        results = [dict(id=f"private-{i}", verdict=statuses[i % 3], reason="seen", claim=i)
                   for i in range(4095)]
        code = {row["id"]: dict(verdict=statuses[(i // 3) % 3], reason="bug", evidence="a.rs:1")
                for i, row in enumerate(results)}
        results.append(dict(id="other", verdict="pass"))
        expected = verify_judging._combine_reference(results, code)
        rows = [dict(id=str(i), verdict=row["verdict"], reason=row["reason"])
                for i, row in enumerate(expected[:9])]
        with patch.object(verify.NativeProbe, "request", return_value={"rows": rows}) as send:
            with patch.object(verify_judging, "_combine_reference", side_effect=AssertionError):
                merged = verify.combine(results, code)
            self.assertEqual(merged, expected)
            self.assertIs(merged[-1], results[-1])
            self.assertEqual(len(send.call_args.args[-1]["results"]), 9)
            self.assertNotIn("private-", str(send.call_args))
            for invalid in (rows[:-1], rows[::-1], [dict(rows[0], reason="screens: seen | code: bug [stale]"), *rows[1:]]):
                send.return_value = {"rows": invalid}
                self.assertEqual(verify.combine(results, code), expected)

    def test_distinct_verdict_text_stays_local_and_reuses_only_matching_cuts(self):
        statuses = ["unobserved", "pass", "fail"]
        results = [dict(id=f"local-{i}", verdict=statuses[i % 3],
                        reason=f"{i:04d}" + "봄" * (i % 603), claim=object()) for i in range(4096)]
        code = {row["id"]: dict(verdict=statuses[(i // 3) % 3], reason="🧪" * 310, evidence="private.py:1")
                for i, row in enumerate(results)}
        results.extend([dict(results[4], claim=None), {"id": "missing"}])
        expected = verify_judging._combine_reference(results, code)
        plans = {}
        shapes = []
        for i, row in enumerate(results[:4096]):
            source = code[row["id"]]
            visual, other = row["verdict"], source["verdict"]
            shape = (visual, other, min(600, len(row["reason"])), 310, 12)
            shapes.append(list(shape))
            winner = expected[i]["verdict"]
            if winner != visual:
                widths = [0, 0, 6, 310, 2, 12, 1]
            elif winner != other:
                widths = [9, shape[2], 0, 0, 0, 0, 0]
            else:
                widths = [9, shape[2], 9, 310, 2, 12, 1]
            for j, width in enumerate(widths):
                widths[j] = min(width, 600 - sum(widths[:j]))
            plan = plans.setdefault(shape, dict(verdict=winner, take=widths, indices=[]))
            plan["indices"].append(i)
        rows = list(plans.values())
        with patch.object(verify.NativeProbe, "request", return_value={"rows": rows}) as send:
            with patch.object(verify_judging, "_combine_reference", side_effect=AssertionError):
                actual = verify.combine(results, code)
            self.assertEqual(actual, expected)
            self.assertIs(actual[-1], results[-1])
            self.assertIsNone(actual[-2]["claim"])
            send.assert_called_once_with("--completion-probe", "page-verify-combine-verdicts", {"shapes": shapes})
            self.assertLess(len(json.dumps(send.call_args.args[-1])), 400_000)
            for invalid in (rows[:-1], rows[::-1], [dict(rows[0], indices=[0, 0]), *rows[1:]],
                            [dict(rows[0], indices=[0, 1]), *rows[1:]], [dict(rows[0], verdict="pass"), *rows[1:]],
                            [dict(rows[0], take=[9, 4, 9, 310, 2, 12, True]), *rows[1:]],
                            [*rows[:-1], dict(rows[-1], take=[0] * 7)], None):
                send.return_value = None if invalid is None else {"rows": invalid}
                with patch.object(verify_judging, "_combine_reference", return_value=expected) as fallback:
                    self.assertIs(verify.combine(results, code), expected)
                    fallback.assert_called_once_with(results, code)
        self.assertEqual(results[-3]["reason"][:4], "4095")

    def test_verdict_reconciliation_keeps_failure_precedence_and_both_winning_reasons(self):
        losing = {"id": "losing", "verdict": "pass", "reason": "saw success"}
        tied = {"id": "tied", "verdict": "fail", "reason": "incomplete", "basis": "contradicted"}
        unmatched = {"id": "unmatched", "verdict": "pass", "reason": "visible"}
        code = {
            "losing": {"verdict": "fail", "reason": "wrong", "evidence": "src/app.js:3"},
            "tied": {"verdict": "fail", "reason": "🧪" * 600, "evidence": "src/app.js:4"},
        }
        results = [losing, tied, unmatched]
        code["private"] = {"metadata": object()}
        expected = [{**losing, "verdict": "fail", "reason": "code: wrong [src/app.js:3]"},
                    {**tied, "reason": ("screens: incomplete | code: " + "🧪" * 600)[:600]},
                    unmatched]
        rows = [{k: row[k] for k in losing} for row in expected[:2]]
        payload = {"results": [losing, {k: tied[k] for k in losing}],
                   "code": {k: code[k] for k in ("losing", "tied")}}
        with patch.object(verify_evidence.NativeProbe, "available", return_value=True), \
                patch.object(verify_evidence.NativeProbe, "request", return_value={"rows": rows}) as request:
            with patch.object(verify_judging, "_combine_reference", side_effect=AssertionError):
                actual = verify.combine(results, code)
            request.assert_any_call("--completion-probe", "page-verify-combine-verdicts", payload)
            self.assertEqual(actual, expected)
            self.assertIs(actual[-1], unmatched)
            for bad in ([], rows[::-1], [{**losing, "reason": "screens: saw success"}, rows[1]], [{**rows[0], "reason": None}, rows[1]],
                        [rows[0], {**rows[1], "basis": "changed"}], [{**rows[0], "verdict": "bad"}, rows[1]]):
                request.return_value = {"rows": bad}
                self.assertEqual(verify.combine(results, code), expected)
