"""Review assembly retains source once, with budget-safe fallback definitions."""
import base64
import hashlib
import json
import os
import unittest
from unittest.mock import patch

import test_agent_review_packet as fixture
from agent_review_packet import ReviewPacket
from agent_review_packet_assembly import ReviewAssembly, _compact_pool
from support.native_probe_transport import NativeProbe


class AssemblyTests(unittest.TestCase):
    setUp = fixture.ReviewPacketTest.setUp
    write = fixture.ReviewPacketTest.write

    def test_related_snapshots_share_approved_entries_across_contracts_and_findings(self):
        packet = fixture.packet_module
        root = os.path.realpath(self.root)
        self.write("fixtures.py", "\ufeff" + fixture.FIXTURE + "# 확인\n")
        with patch.object(NativeProbe, "available", return_value=False):
            head, results, _ = packet._guard_and_load_targets(
                root, [("source", "fixtures.py"), ("source", "notes.txt")])
        contract, finding = results["fixtures.py"], results["notes.txt"]
        loaded, files = {}, []

        def contracts(project, sources, read, **options):
            self.assertEqual(read("fixtures.py"), contract[1])
            self.assertEqual(read("fixtures.py"), contract[1])
            return [], []

        def findings(project, raw, read, **options):
            return [read("fixtures.py"), read("notes.txt"), read("notes.txt")], None

        replies = [dict(head=head, entry=contract[0], current=contract[1]),
                   dict(head=head, entry=finding[0])]
        with (patch.dict(os.environ, dict(packet._GIT_ENV, MORU_LAUNCHER_BACKEND="python"), clear=True),
              patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", side_effect=replies) as probe,
              patch.object(packet, "_load", side_effect=AssertionError("loaded twice")),
              patch.object(packet._Contracts, "collect_many", side_effect=contracts),
              patch.object(packet, "collect_packet_findings", side_effect=findings)):
            packet._collect_contracts(root, head, loaded, files, {}, False)
            rows, _, gaps = packet._packet_findings(root, head, loaded, files, ["issue"], set())
        self.assertEqual(gaps, [])
        self.assertEqual(rows, [contract[0], finding[0], finding[0]])
        self.assertEqual(files, [dict(contract[0], role="contract"), dict(finding[0], role="finding")])
        self.assertEqual(probe.call_count, 2)
        for call, label, path in zip(probe.call_args_list, ("local contract", "finding"), results):
            self.assertEqual(call.args, ("--completion-probe", "review-packet-guard-load", {
                "project": root, "targets": [[label, path]], "head": head, "head_pinned": True,
                "related": label}))

    def test_finding_batch_pins_head_and_preserves_order_and_existing_sources(self):
        packet = fixture.packet_module
        root = os.path.realpath(self.root)
        paths = ["notes.txt", "fixtures.py"]
        raw = [{"id": str(i), "file": path, "claim": "private claim"}
               for i, path in enumerate(["app.py", *paths, paths[0]])]
        for head in (fixture.git(self.root, "rev-parse", "HEAD"), None):
            with (patch.object(NativeProbe, "available", return_value=False),
                  patch.object(NativeProbe, "request", return_value=None)):
                selected = {"app.py": packet._load(root, "app.py", head)}
                expected_files = []
                expected = packet._packet_findings(root, head, dict(selected), expected_files, raw, set())
            entries = [{k: v for k, v in item.items() if k != "role"} for item in expected_files]
            self.assertEqual([item["path"] for item in entries], paths)
            loaded, files = dict(selected), []
            calls = []

            def probe(protocol, op, payload):
                if op == "review-packet-guard-load":
                    calls.append(payload)
                    return {"head": head, "entries": entries}
                return None

            with (self.subTest(head=head), patch.dict(os.environ, packet._GIT_ENV, clear=True),
                  patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=probe),
                  patch.object(packet, "_load_related", side_effect=AssertionError("duplicate read"))):
                self.assertEqual(packet._packet_findings(root, head, loaded, files, raw, set()), expected)
                self.assertEqual(files, expected_files)
                self.assertEqual(calls, [{"project": root, "head": head, "head_pinned": True,
                                          "related": "finding", "targets": [["finding", p] for p in paths]}])
                for path in paths:
                    self.assertEqual(loaded[path][1:], (None, None, None))

    def test_finding_batch_rejects_whole_response_on_uncertain_metadata(self):
        packet = fixture.packet_module
        root = os.path.realpath(self.root)
        paths = ["app.py", "notes.txt"]
        raw = [{"id": str(i), "file": path} for i, path in enumerate(paths)]
        with patch.object(NativeProbe, "available", return_value=False):
            local = {path: packet._load(root, path, None) for path in paths}
        a, b = (local[path][0] for path in paths)
        valid = {"head": None, "entries": [a, b]}
        for bad in (None, {"error": "unsupported"}, dict(valid, head="f" * 40), dict(valid, current="private"),
                    dict(valid, entries=[b, a]), dict(valid, entries=[a]), dict(valid, entries=[a, a]),
                    dict(valid, entries=[a, dict(b, sha256="bad")]), dict(valid, entries=[a, dict(b, bytes=True)])):
            def probe(protocol, op, payload):
                return bad if op == "review-packet-guard-load" else None

            with (self.subTest(reply=bad), patch.dict(os.environ, packet._GIT_ENV, clear=True),
                  patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=probe),
                  patch.object(packet, "_load_related", side_effect=lambda r, l, p, h: local[p]) as individual):
                loaded = {}
                packet._packet_findings(root, None, loaded, [], raw, set())
                self.assertEqual(loaded, local)
                self.assertEqual([call.args[2] for call in individual.call_args_list], paths)

    def test_finding_batch_never_expands_the_guard_or_count_limits(self):
        packet = fixture.packet_module
        root = os.path.realpath(self.root)
        rows = [{"file": "app.py"}, {"file": "notes.txt"}]
        with (patch.dict(os.environ, packet._GIT_ENV, clear=True),
              patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", return_value=None) as probe):
            for path in (".env", "link.py", "ignored.txt", "untracked.py", "../outside/secret.py"):
                self.assertEqual(packet._finding_snapshots(root, None, {}, [*rows, {"file": path}]), {})
            self.assertEqual(packet._finding_snapshots(root, None, dict.fromkeys(range(49)), rows), {})
            self.assertEqual(packet._finding_snapshots(root, None, {}, [rows[0]] * 50 + [rows[1]]), {})
            probe.assert_not_called()
            packet._finding_snapshots(root, None, dict.fromkeys(range(48)), rows)
            probe.assert_called_once()

    def test_related_snapshot_preserves_guards_and_falls_back_on_malformed_or_stale_content(self):
        packet = fixture.packet_module
        root = os.path.realpath(self.root)
        with patch.object(NativeProbe, "available", return_value=False):
            expected = packet._load(root, "fixtures.py", None)
        entry, text = expected[:2]
        reply = dict(head=None, entry=entry, current=text)
        args = root, "local contract", "fixtures.py", None
        with (patch.dict(os.environ, dict(packet._GIT_ENV, MORU_LAUNCHER_BACKEND="python"), clear=True),
              patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request") as probe,
              patch.object(packet, "_load", return_value=expected) as local):
            for path in ("link.py", ".env", "ignored.txt", "untracked.py", "../outside/secret.py"):
                with self.assertRaises(ValueError):
                    packet._load_related(root, "local contract", path, None)
            probe.assert_not_called()
            local.assert_not_called()
            probe.return_value = reply
            self.assertEqual(packet._load_related(*args)[:2], expected[:2])
            self.assertIsNone(probe.call_args.args[2]["head"])
            self.assertIs(probe.call_args.args[2]["head_pinned"], True)
            local.assert_not_called()
            probe.return_value = {"error": "refused"}
            with self.assertRaisesRegex(ValueError, "refused"):
                packet._load_related(*args)
            local.assert_not_called()
            bom = "\ufeff" + text
            undecoded = dict(reply, current=bom, entry=dict(entry, bytes=len(bom.encode()),
                                                            sha256=hashlib.sha256(bom.encode()).hexdigest()))
            for bad in (None, undecoded, dict(reply, head="b"*40), dict(reply, entry=dict(entry, path="app.py")),
                        dict(reply, current=text.upper()), dict(reply, current=None),
                        dict(reply, entry=dict(entry, bytes=True)), dict(reply, previous=""),
                        dict(reply, entry=dict(entry, head_sha256="e"*64)),
                        dict(reply, entry=dict(entry, status="unchanged")), {"loaded": {}, "head": None}):
                probe.return_value = bad
                self.assertEqual(packet._load_related(*args), expected)
                local.assert_called_once_with(root, "fixtures.py", None)
                local.reset_mock()
            probe.reset_mock()
            with patch.dict(os.environ, {"GIT_DIR": "different"}):
                self.assertEqual(packet._load_related(*args), expected)
            probe.assert_not_called()
            local.assert_called_once_with(root, "fixtures.py", None)

    def test_snapshot_prefix_keeps_recorded_baseline_and_discards_partial_results(self):
        packet = fixture.packet_module
        root = os.path.realpath(self.root)
        targets = [("paths[0]", "app.py"), ("paths[1]", "big.py"), ("contexts[0]", "app.py"),
                   ("contexts[1]", "fixtures.py")]
        with patch.object(NativeProbe, "available", return_value=False):
            head, expected, combined = packet._guard_and_load_targets(root, targets)
            self.assertFalse(combined)

        def page(*names, more=False):
            loaded = {name: dict(zip(("entry", "current", "previous", "reason"), expected[name]))
                      for name in names}
            return dict(head=head, loaded=loaded, **({"consumed": len(names)} if more else {}))

        first = page("app.py", more=True)
        second = page("big.py", more=True)
        last = page("fixtures.py")
        env = dict(packet._GIT_ENV, MORU_LAUNCHER_BACKEND="python")
        for tail in (last, None, dict(last, head="b" * 40), dict(last, head=None),
                     dict(last, consumed=1), dict(last, loaded={}), page("big.py")):
            with (patch.dict(os.environ, env, clear=True),
                  patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=[first, second, tail]) as probe,
                  patch.object(packet, "_load", wraps=packet._load) as local):
                self.assertEqual(packet._guard_and_load_targets(root, targets), (head, expected, tail is last))
            self.assertEqual(local.call_count, 0 if tail is last else 3)
            self.assertEqual(probe.call_count, 3)
            for i, call in enumerate(probe.call_args_list):
                self.assertEqual(call.args[:2], ("--completion-probe", "review-packet-guard-load"))
                payload = call.args[2]
                self.assertEqual(payload["targets"], [list(t) for t in (targets, [targets[1], targets[3]], targets[-1:])[i]])
                if i:
                    self.assertEqual(payload["head"], head)
                    self.assertIs(payload["head_pinned"], True)
                else:
                    self.assertNotIn("head", payload)
                    self.assertIs(payload["allow_prefix"], True)
        foreign = page("app.py", more=True)
        foreign["loaded"]["app.py"]["previous"] = True
        for bad in (foreign, dict(first, consumed=0), dict(first, consumed=True), dict(first, consumed=3),
                    page("big.py", more=True), dict(first, head="HEAD"), dict(first, extra=True)):
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value=bad) as probe):
                self.assertIsNone(packet._native_guard_load(root, targets))
            probe.assert_called_once()
        with (patch.dict(os.environ, {"GIT_DIR": "different"}),
              patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", return_value=first) as probe):
            self.assertIsNone(packet._native_guard_load(root, targets))
        probe.assert_called_once()

    def test_snapshot_prefix_pins_unborn_baseline_and_keeps_guard_errors_terminal(self):
        packet = fixture.packet_module
        first = {"head": None, "consumed": 1, "loaded": {
            "big.py": {"entry": {"path": "big.py"}, "current": "", "previous": "", "reason": None}}}
        error = {"error": "paths[1]: path is ignored by Git"}
        env = dict(packet._GIT_ENV, MORU_LAUNCHER_BACKEND="python")
        with (patch.dict(os.environ, env, clear=True),
              patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", side_effect=[first, error]) as probe,
              patch.object(packet, "_load", side_effect=AssertionError("replayed refusal"))):
            with self.assertRaisesRegex(ValueError, "ignored by Git"):
                packet._guard_and_load_targets(os.path.realpath(self.root),
                                               [("paths[0]", "big.py"), ("paths[1]", "app.py")])
        payload = probe.call_args.args[2]
        self.assertIs(payload["head_pinned"], True)
        self.assertIsNone(payload["head"])
        with (patch.dict(os.environ, env, clear=True),
              patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", return_value=first) as probe):
            with self.assertRaisesRegex(ValueError, "ignored by Git"):
                packet._native_guard_load(os.path.realpath(self.root),
                                          [("paths[0]", "big.py"), ("paths[1]", "ignored.txt")])
            probe.assert_called_once()

    def test_grouped_assembly_and_decline_preserve_count_omissions(self):
        self.write("big.py", "".join(f"def item{i}():\n    return {i}\n\n" for i in range(130)))
        options = dict(contexts=["fixtures.py:Fixture"], max_bytes=500000,
                       findings=[{"id": "check", "file": "big.py", "claim": "review"}])
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = ReviewPacket.build(self.root, ["big.py"], **options)
        self.assertEqual(len(expected["definitions"]), 125)
        self.assertEqual([item["symbol"] for item in expected["omissions"]
                          if item["reason"] == "section_count_budget"],
                         [f"item{i}" for i in range(125, 130)])

        for reply in ({"packet": expected}, None, {"packet": {"no_execution": False}}):
            calls = []

            def request(protocol, action, payload):
                if action != "assemble":
                    return None
                calls.append(protocol)
                self.assertNotIn("pending", payload)
                self.assertEqual([row["role"] for row in payload["groups"]["source_excerpts"]],
                                 ["changed"] * 130 + ["context"])
                self.assertEqual(payload["groups"]["findings"][0]["id"], "check")
                self.assertFalse(any(o["reason"] == "section_count_budget" for o in payload["fixed"]))
                return reply

            with (patch.object(NativeProbe, "request", side_effect=request),
                  patch.object(ReviewAssembly, "prioritize", wraps=ReviewAssembly.prioritize) as fallback):
                actual = ReviewPacket.build(self.root, ["big.py"], **options)
            self.assertEqual(calls, ["--review-packet-probe"])
            self.assertEqual(fallback.call_count, int(reply != {"packet": expected}))
            self.assertEqual(ReviewPacket.render(actual), ReviewPacket.render(expected))

    def test_declined_assembly_only_probes_the_final_requested_render(self):
        self.write("big.py", "def wide(): return '" + "한😀" * 1000 + "'\ndef tiny(): pass\n")
        options = dict(contexts=["fixtures.py:Fixture"], checks=[], findings=[], max_bytes=4096)
        with (patch.object(NativeProbe, "available", return_value=False),
              patch.object(NativeProbe, "request", return_value=None)):
            expected = ReviewPacket.build(self.root, ["big.py"], **options)
            text = ReviewPacket.render(expected)
        self.assertTrue(expected["omissions"])
        self.assertTrue(expected["definitions"])
        body = {key: value for key, value in expected.items() if key != "packet_sha256"}
        raw = json.dumps(body, ensure_ascii=False, sort_keys=True, indent=1) + "\n"
        self.assertEqual(expected["packet_sha256"], hashlib.sha256(raw.encode()).hexdigest())
        for reply in (None, {"packet": {}}):
            for output in (False, True):
                calls = []

                def respond(_, operation, payload):
                    if operation == "assemble":
                        calls.append(operation)
                        return reply
                    if operation in ("render-packet", "render-packet-utf8"):
                        calls.append(operation)
                        self.assertEqual(payload, expected)

                with (patch.object(NativeProbe, "available", return_value=True),
                      patch.object(NativeProbe, "request", side_effect=respond)):
                    result = ReviewPacket._build(self.root, ["big.py"], render_output=output, **options)
                self.assertEqual(result, text if output else expected)
                self.assertEqual(calls, ["assemble", "render-packet"] if output else ["assemble"])

    def test_cli_accepts_exact_utf8_budget_without_rendering_again(self):
        self.write("notes.txt", 'line "한😀"\\\t' * 170 + "\n")
        with (patch.object(NativeProbe, "available", return_value=False),
              patch.object(NativeProbe, "request", return_value=None)):
            packet = ReviewPacket.build(self.root, ["notes.txt"], max_bytes=9999)
            limit = len(ReviewPacket.render(packet).encode())
            self.assertTrue(2048 <= limit <= 9999)
            packet = ReviewPacket.build(self.root, ["notes.txt"], max_bytes=limit)
            text = ReviewPacket.render(packet)
        self.assertEqual(len(text.encode()), limit)
        self.assertIn("한😀", text)
        for extra in ("", " "):
            calls = []

            def respond(_, operation, payload):
                if operation == "assemble":
                    self.assertIs(payload["render_output"], True)
                    self.assertEqual(payload["packet"]["max_bytes"], limit)
                    calls.append(operation)
                    return {"text": text[:-2] + extra + "}\n"}
                if operation == "render-packet":
                    calls.append(operation)

            output = self.base / f"cli-{len(extra)}.json"
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond)):
                code = fixture._main(["--project", str(self.root), "--path", "notes.txt",
                                      "--max-bytes", str(limit), "--output", str(output)])
            self.assertEqual(code, 0)
            self.assertEqual(output.read_bytes(), text.encode())
            self.assertEqual(calls, ["assemble", "render-packet"] if extra else ["assemble"])

    def test_resolution_priority_is_stable_in_fallback(self):
        items = [("findings", {"state": state}, {"symbol": index})
                 for index, state in enumerate(("resolved", "open", "resolved", "stale"))]
        groups = dict(diffs=[], findings=items, contexts=[], contracts=[], changed=[], helpers=[])
        self.assertEqual([row[2]["symbol"] for row in ReviewAssembly.prioritize(groups, [])], [1, 3, 0, 2])

    def test_explicit_contexts_share_selected_source_and_skip_changed_and_helper_duplicates(self):
        options = dict(contexts=["app.py:Service.run", "app.py:helper", "app.py:unrelated",
                                 "fixtures.py:Fixture.make", "fixtures.py:Fixture"])
        with patch.object(NativeProbe, "request", return_value=None):
            expected = ReviewPacket.build(self.root, ["app.py"], **options)
        self.assertEqual([s["symbol"] for s in expected["contexts"]], ["unrelated", "Fixture.make", "Fixture"])
        self.assertEqual([s["role"] for s in expected["definitions"]], ["changed", "helper", "helper"])
        for reply in ({"packet": expected}, None, {"packet": {"schema_version": 0}}):
            def respond(_, action, payload):
                if action == "assemble":
                    groups = payload["groups"]
                    self.assertEqual(groups["diffs"], expected["diffs"])
                    self.assertEqual([s["symbol"] for s in groups["source_excerpts"][3:]],
                                     [s.split(":")[1] for s in options["contexts"]])
                    return reply
                return None

            with (patch.object(NativeProbe, "request", side_effect=respond) as request,
                  patch("agent_review_packet._fallback_groups", wraps=fixture.packet_module._fallback_groups) as fallback):
                actual = ReviewPacket.build(self.root, ["app.py"], **options)
            self.assertEqual(actual, expected)
            self.assertEqual(fallback.call_count, int(reply != {"packet": expected}))
            self.assertEqual(sum(c.args[1] == "normalize-lines" for c in request.call_args_list), 2)

    def test_context_batches_preserve_order_and_recover_stale_or_missing_rows(self):
        texts = ["def left():\r\n    return '한🙂'\r\ndef right(): pass\r\n",
                 "def middle():\r    return 'middle'\r", "def last(): pass"]
        for name, text in zip(("a.py", "b.py", "c.py"), texts):
            self.write(name, text)
        fixture.git(self.root, "add", "a.py", "b.py", "c.py")
        contexts = ["a.py:left", "big.py:missing", "b.py:middle", "a.py:right", "c.py:last"]
        with patch.object(NativeProbe, "available", return_value=False), patch.object(
                NativeProbe, "request", return_value=None):
            expected = ReviewPacket.build(self.root, ["notes.txt"], contexts=contexts)
        self.assertEqual([s["symbol"] for s in expected["contexts"]], ["left", "middle", "right", "last"])
        rows = [text.splitlines() for text in texts]
        for reply in ({"lines": rows}, {"line_runs": rows}, None, {"lines": rows[::-1]},
                      {"lines": rows[:-1]}, {"lines": [rows[0], ["\n".join(rows[1])], rows[2]]},
                      {"lines": rows, "change": {}}):
            calls = []

            def respond(_, operation, payload):
                if operation == "normalize-lines" and "change" not in payload:
                    calls.append(payload)
                    return reply

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond)):
                self.assertEqual(ReviewPacket.build(self.root, ["notes.txt"], contexts=contexts), expected)
            self.assertEqual(calls, [{"texts": tuple(texts)}])

    def test_context_batches_bound_compact_utf8_and_skip_retries_on_decline(self):
        packet = fixture.packet_module
        texts = [f"def f(): return {i}\r\n# " + "🙂" * 62500 for i in range(4)]
        loaded = {f"{i}.py": ({}, text, None, None) for i, text in enumerate(texts)}
        specs = [(path, "f") for path in loaded]
        for decline in (True, False):
            cache, batches = {}, []

            def respond(_, operation, payload):
                self.assertEqual(operation, "normalize-lines")
                self.assertLessEqual(len(json.dumps(payload)), 1024 * 1024)
                self.assertEqual(set(payload), {"texts" if batches else "texts_b64"})
                batch = (list(payload["texts"]) if "texts" in payload else
                         [base64.b64decode(item + "==").decode() for item in payload["texts_b64"]])
                batches.append(batch)
                if not decline:
                    return {"lines": [text.splitlines() for text in batch]}

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond),
                  patch.object(packet, "_lines", wraps=packet._lines) as local):
                packet._prepare_context_rows(specs, loaded, cache)
            self.assertEqual(batches, [texts[:3], texts[3:]])
            self.assertEqual(local.call_count, 4 if decline else 0)
            self.assertEqual([cache[path][1] for path in loaded], [text.splitlines() for text in texts])

    def test_changed_nested_body_is_borrowed_even_when_its_owner_is_omitted(self):
        before = ("# unrelated-marker\n" + "\n" * 9 + "def outer():\n    # " + "x" * 8000 + "\n" * 9
                  + "    @wrapper\n    def inner():\n        return 'old'\n    return inner\n")
        self.write("app.py", before)
        fixture.git(self.root, "add", "app.py")
        fixture.git(self.root, "commit", "-qm", "nested baseline")
        self.write("app.py", before.replace("'old'", "'+한'").replace("return inner", "return inner()"))
        for budget in (4096, 32768):
            with (patch.object(NativeProbe, "available", return_value=False),
                  patch.object(NativeProbe, "request", return_value=None)):
                expected = ReviewPacket.build(self.root, ["app.py"], max_bytes=budget)
            self.assertEqual([s["symbol"] for s in expected["definitions"]],
                             ["outer.inner"] + (["outer"] if budget == 32768 else []))
            child = expected["definitions"][0]
            self.assertEqual(child["lines"], ["    @wrapper", "    def inner():", "        return '+한'"])
            for reply in ({"packet": expected}, None, {"packet": {}}):
                requests = []
                def respond(_, action, payload):
                    if action == "assemble":
                        requests.append(payload["groups"])
                        return reply

                with (patch.object(NativeProbe, "available", return_value=True),
                      patch.object(NativeProbe, "request", side_effect=respond),
                      patch.object(ReviewAssembly, "materialize", wraps=ReviewAssembly.materialize) as fallback):
                    actual = ReviewPacket.build(self.root, ["app.py"], max_bytes=budget)
                self.assertEqual(actual, expected)
                self.assertEqual(fallback.called, reply != {"packet": expected})
                self.assertEqual(len(requests), 1)
                borrowed, owner = requests[0]["source_spans"]
                self.assertNotIn("lines", borrowed)
                self.assertEqual(borrowed["symbol"], "outer.inner")
                self.assertEqual(owner["symbol"], "outer")
                self.assertNotIn("unrelated-marker", "".join(owner["lines"]))
                start = borrowed["start_line"] - owner["start_line"]
                self.assertEqual(owner["lines"][start:start + 3], child["lines"])

    def test_explicit_nested_context_uses_only_its_selected_enclosing_definition(self):
        before = ("# outside-marker\n" + "\n" * 8 + "def outer():\n    # " + "x" * 8000 +
                  "\n    @wrapper\n    def inner():\n        return '한'\n" + "\n" * 8 +
                  "    return 1\n\ndef other():\n    def inner(): pass\n    return inner\n")
        self.write("app.py", before)
        fixture.git(self.root, "add", "app.py")
        fixture.git(self.root, "commit", "-qm", "explicit nested context")
        self.write("app.py", before.replace("return 1", "return 2"))
        specs = ["app.py:outer.inner", "app.py:other.inner", "app.py:outer"]
        for budget in (4096, 32768):
            with (patch.object(NativeProbe, "available", return_value=False),
                  patch.object(NativeProbe, "request", return_value=None)):
                expected = ReviewPacket.build(self.root, ["app.py"], contexts=specs, max_bytes=budget)
            self.assertEqual([s["symbol"] for s in expected["contexts"]], ["outer.inner", "other.inner"])
            self.assertEqual(expected["contexts"][0]["lines"],
                             ["    @wrapper", "    def inner():", "        return '한'"])
            self.assertEqual([s["symbol"] for s in expected["definitions"]], ["outer"] if budget > 8000 else [])
            for reply in ({"packet": expected}, None, {"packet": {}}):
                requests = []
                def respond(_, action, payload):
                    if action == "assemble":
                        requests.append(payload["groups"])
                        return reply

                with (patch.object(NativeProbe, "available", return_value=True),
                      patch.object(NativeProbe, "request", side_effect=respond),
                      patch.object(ReviewAssembly, "materialize", wraps=ReviewAssembly.materialize) as fallback):
                    actual = ReviewPacket.build(self.root, ["app.py"], contexts=specs, max_bytes=budget)
                self.assertEqual(actual, expected)
                self.assertEqual(fallback.called, reply != {"packet": expected})
                self.assertEqual(len(requests), 1)
                parent, borrowed, separate, duplicate = requests[0]["source_spans"]
                self.assertNotIn("lines", borrowed)
                self.assertEqual(borrowed["context_owner"], parent["symbol"])
                self.assertNotIn("outside-marker", "".join(parent["lines"]))
                self.assertEqual(separate["lines"], expected["contexts"][1]["lines"])
                self.assertEqual(duplicate["symbol"], "outer")

    def test_added_source_is_not_repeated_when_whole_diff_is_kept(self):
        self.write('new.py', 'def new():\n    return "single-source-marker"\n')
        fixture.git(self.root, 'add', 'new.py')
        packet = ReviewPacket.build(self.root, ['new.py'])
        self.assertEqual(1, ReviewPacket.render(packet).count('single-source-marker'))
        self.assertEqual([], packet['definitions'])
        self.assertTrue(any(o['reason'] == 'covered_by_diff' for o in packet['omissions']))

    def test_large_added_diff_falls_back_to_complete_small_definitions(self):
        self.write('new.py', '\n'.join(f'VALUE_{i} = "long padding {i}"' for i in range(400)) + '\ndef tiny():\n    return 1\n')
        fixture.git(self.root, 'add', 'new.py')
        packet = ReviewPacket.build(self.root, ['new.py'], max_bytes=4000)
        self.assertEqual([], packet['diffs'])
        self.assertEqual(['tiny'], [d['symbol'] for d in packet['definitions']])
        self.assertLessEqual(len(ReviewPacket.render(packet).encode()), 4000)

    def test_escaped_unique_pool_keeps_one_whole_diff_and_the_other_definition(self):
        paths = ["left.py", "right.py"]
        for path in paths:
            self.write(path, f"# {path} " + "😀" * 50000 + "\ndef tiny():\n    return '한'\n")
            fixture.git(self.root, "add", path)
        with patch.object(NativeProbe, "available", return_value=False):
            expected = ReviewPacket.build(self.root, paths, max_bytes=240000)
        self.assertEqual([d["path"] for d in expected["diffs"]], paths[:1])
        self.assertEqual([s["path"] for s in expected["definitions"]], paths[1:])
        for reply in ({"packet": expected}, None, {"packet": {"context_only": False}}):
            def respond(_, operation, payload):
                if operation != "assemble":
                    return None
                self.assertNotIn("line_pool", payload)
                self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                table = json.loads(base64.b64decode(payload["line_pool_b64"] + "=="))
                self.assertGreater(len(json.dumps(table)), 1024 * 1024)
                groups = payload["bounded_groups"]
                self.assertEqual([table[i] for i in groups["diffs"][0]["lines"]], expected["diffs"][0]["lines"])
                self.assertEqual([table[i] for i in groups["source_excerpts"][1]["lines"]],
                                 expected["definitions"][0]["lines"])
                return reply

            with patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", side_effect=respond) as probe, \
                    patch.object(ReviewAssembly, "build", wraps=ReviewAssembly.build) as fallback:
                actual = ReviewPacket.build(self.root, paths, max_bytes=240000)
                self.assertEqual(sum(call.args[1] == "assemble" for call in probe.call_args_list), 1)
                self.assertEqual(fallback.call_count, int(reply != {"packet": expected}))
                self.assertEqual(ReviewPacket.render(actual), ReviewPacket.render(expected))

    def test_modified_source_shares_unicode_literals_before_utf8_encoding(self):
        paths = ["one.py", "two.py", "three.py"]
        for path in paths:
            self.write(path, "def work():\n    return 0\n")
        fixture.git(self.root, "add", *paths)
        fixture.git(self.root, "commit", "-qm", "unicode baseline")
        for path in paths:
            self.write(path, f"def work():\n    return '{path}{'한😀' * 27000}'\n")
        with patch.object(NativeProbe, "available", return_value=False):
            expected = ReviewPacket.build(self.root, paths, max_bytes=800000)
        self.assertEqual([d["path"] for d in expected["diffs"]], paths)
        self.assertEqual([d["path"] for d in expected["definitions"]], paths[:1])
        self.assertEqual([d["path"] for d in expected["omissions"]], paths[1:])
        for reply in ({"packet": expected}, {"packet": {}}, None):
            requests = []

            def respond(_, action, payload):
                if action == "assemble":
                    requests.append(json.dumps(payload))
                    return reply

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond),
                  patch.object(ReviewAssembly, "build", wraps=ReviewAssembly.build) as fallback):
                actual = ReviewPacket.build(self.root, paths, max_bytes=800000)
            self.assertEqual(actual, expected)
            self.assertEqual(fallback.call_count, int(reply != {"packet": expected}))
            raw, = requests
            self.assertLess(len(raw), 1024 * 1024)
            payload = json.loads(raw)
            pool = json.loads(base64.b64decode(payload["shared_line_pool_b64"] + "=="))
            self.assertGreater(len(json.dumps(pool)), 1024 * 1024)
            plain = [pool[v][1:] if type(v) is int else v for v in pool]
            self.assertGreater(len(json.dumps(plain, ensure_ascii=False).encode()), 1024 * 1024)
            for source in payload["bounded_groups"]["source_excerpts"]:
                self.assertEqual([plain[i] for i in source["lines"]],
                                 (self.root / source["path"]).read_text().splitlines())

    def test_modified_source_borrows_diff_text_without_dropping_the_definition(self):
        paths = ["first.py", "second.py", "third.py"]
        for path in paths:
            self.write(path, "def work():\n    # +literal\n    return 0\n")
        fixture.git(self.root, "add", *paths)
        fixture.git(self.root, "commit", "-qm", "modified baselines")
        for path in paths:
            self.write(path, f"def work():\n    # +literal\n    return '{path}{'x' * 180000}'\n")
        with patch.object(NativeProbe, "available", return_value=False):
            expected = ReviewPacket.build(self.root, paths, max_bytes=800000)
        self.assertEqual([d["path"] for d in expected["diffs"]], paths)
        self.assertEqual([d["path"] for d in expected["definitions"]], paths[:1])
        self.assertEqual([d["path"] for d in expected["omissions"]], paths[1:])
        for reply in ({"packet": expected}, None, {"packet": {"no_execution": False}}):
            requests = []

            def respond(_, action, payload):
                if action == "assemble":
                    # Local fallback fills the original packet in place.
                    requests.append(json.loads(json.dumps(payload)))
                    return reply

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond),
                  patch.object(ReviewAssembly, "build", wraps=ReviewAssembly.build) as fallback):
                actual = ReviewPacket.build(self.root, paths, max_bytes=800000)
            self.assertEqual(actual, expected)
            self.assertEqual(fallback.called, reply != {"packet": expected})
            self.assertEqual(len(requests), 1)
            payload = requests[0]
            self.assertLess(len(json.dumps(payload)), 1024 * 1024)
            self.assertNotIn("line_pool", payload)
            pool = payload["shared_line_pool"]
            plain = [pool[v][1:] if type(v) is int else v for v in pool]
            self.assertGreater(len(json.dumps(plain)), 1024 * 1024)
            groups = payload["bounded_groups"]
            for diff, source in zip(groups["diffs"], groups["source_excerpts"]):
                self.assertEqual([plain[i] for i in source["lines"]],
                                 (self.root / source["path"]).read_text().splitlines())
                self.assertTrue(all(pool[i] in diff["lines"] for i in source["lines"]))

    def test_modified_source_shares_literals_used_by_runs_and_interleaved_segments(self):
        paths = ["first.py", "second.py", "third.py"]
        for path in paths:
            self.write(path, "def work():\n    return 0\n")
        fixture.git(self.root, "add", *paths)
        fixture.git(self.root, "commit", "-qm", "baseline without repeated comments")
        for path in paths:
            body = "    # repeat\n" * 8 + "    # left\n    # right\n" * 90
            self.write(path, "def work():\n" + body + f"    return '{path}{'x' * 180000}'\n")
        with (patch.object(NativeProbe, "available", return_value=False),
              patch.object(NativeProbe, "request", return_value=None)):
            expected = ReviewPacket.build(self.root, paths, max_bytes=800000)
        self.assertEqual([d["path"] for d in expected["diffs"]], paths)
        self.assertEqual([d["path"] for d in expected["definitions"]], paths[:1])
        self.assertEqual([d["path"] for d in expected["omissions"]], paths[1:])
        for reply in ({"packet": expected}, None, {"packet": {}}):
            seen = []

            def respond(_, operation, payload):
                if operation == "assemble":
                    seen.append(json.loads(json.dumps(payload)))
                    return reply

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond),
                  patch.object(ReviewAssembly, "build", wraps=ReviewAssembly.build) as fallback):
                actual = ReviewPacket.build(self.root, paths, max_bytes=800000)
            self.assertEqual(actual, expected)
            self.assertEqual(fallback.call_count, int(reply != {"packet": expected}))
            request, = seen
            self.assertLess(len(json.dumps(request)), 1024 * 1024)
            pool = request["shared_line_pool"]
            groups = request["bounded_groups"]
            for diff, source, ref in zip(groups["diffs"], groups["source_excerpts"], expected["diffs"]):
                self.assertTrue(any(isinstance(v, list) for v in diff["lines"]))
                self.assertTrue(any(isinstance(v, dict) for v in diff["lines"]))
                ordered = []
                for token in diff["lines"]:
                    if isinstance(token, list):
                        ordered.extend([token[0]] * token[1])
                    elif isinstance(token, dict):
                        ordered.extend(token["slots"][ord(c) - 32] for c in token["order"])
                    else:
                        ordered.append(token)
                self.assertEqual([pool[i] for i in ordered], ref["lines"])
                borrowed = [pool[i] for i in source["lines"]]
                self.assertTrue(set(borrowed).issubset(ordered))
                self.assertEqual([pool[i][1:] for i in borrowed],
                                 (self.root / source["path"]).read_text().splitlines())

    def test_large_packet_render_preserves_unicode_types_and_canonical_bytes(self):
        packet = {"schema_version": 1, "z": "한😀" * 60000, "a": [{"q": True, "b": 42}]}
        expected = json.dumps(packet, ensure_ascii=False, sort_keys=True, indent=1) + "\n"
        self.assertGreater(len(json.dumps(packet)), 1024 * 1024)
        for reply in ({"text": expected}, None, {"text": None}, {"text": "{\n?}\n"},
                      {"text": expected.replace("true", "1")},
                      {"text": expected.replace("42", "42.0")},
                      {"text": expected.replace("한", "글", 1)}, {"text": expected, "other": True}):
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=[None, reply]) as probe,
                  patch.object(json, "dumps", wraps=json.dumps) as fallback):
                actual = ReviewPacket.render(packet)
            self.assertEqual([call.args[1] for call in probe.call_args_list],
                             ["render-packet", "render-packet-utf8"])
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), 1024 * 1024)
            self.assertEqual(json.loads(base64.b64decode(payload["packet_b64"] + "==")), packet)
            self.assertEqual(actual.encode(), expected.encode())
            self.assertEqual(fallback.call_count, int(reply != {"text": expected}))

    def test_render_skips_retries_for_small_sizing_and_unencodable_packets(self):
        for fields in ({"z": "한"}, {"z": "한" * 180000, "packet_sha256": "0" * 64},
                       {"z": "한" * 180000 + "\ud800"}, {"z": "😀" * 200000}):
            packet = dict(schema_version=1, **fields)
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value=None) as probe):
                result = ReviewPacket.render(packet)
            self.assertEqual(result, json.dumps(packet, ensure_ascii=False, sort_keys=True, indent=1) + "\n")
            probe.assert_called_once_with("--review-packet-probe", "render-packet", packet)

    def test_pool_compaction_leaves_small_unencodable_and_over_budget_tables_alone(self):
        for pool in (["한"], ["한" * 180000, "\ud800"], ["😀" * 200000]):
            self.assertEqual(_compact_pool({"line_pool": pool}), {"line_pool": pool})

    def test_repeated_large_sources_share_lines_and_recover_the_original_packet(self):
        repeated = "# " + "한😀" * 15 + "\n"
        for path in ("left.py", "right.py"):
            self.write(path, repeated * 2100 + "def tiny():\n    return '+한'\n")
            fixture.git(self.root, "add", path)
        paths = ["left.py", "right.py", "app.py"]
        with patch.object(NativeProbe, "available", return_value=False):
            expected = ReviewPacket.build(self.root, paths, max_bytes=8000)
        self.assertEqual([d["path"] for d in expected["diffs"]], ["app.py"])
        self.assertEqual([s["path"] for s in expected["definitions"] if s["symbol"] == "tiny"],
                         ["left.py", "right.py"])
        for reply in ({"packet": expected}, None, {"packet": {"no_execution": False}}):
            calls = []

            def respond(_, operation, payload):
                if operation != "assemble":
                    return None
                calls.append(operation)
                self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                self.assertNotIn("groups", payload)
                table = payload["line_pool"]
                groups = payload["packed_groups"]
                self.assertEqual(len(table), len(set(table)))
                self.assertEqual([table[i] for i in groups["diffs"][2]["lines"]], expected["diffs"][0]["lines"])
                self.assertEqual(table[groups["diffs"][0]["lines"][3]], "+" + repeated.rstrip("\n"))
                self.assertEqual(groups["diffs"][0]["lines"][3:], groups["diffs"][1]["lines"][3:])
                self.assertNotIn("lines", groups["source_spans"][0])
                return reply

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond),
                  patch.object(ReviewAssembly, "build", wraps=ReviewAssembly.build) as fallback):
                actual = ReviewPacket.build(self.root, paths, max_bytes=8000)
            self.assertEqual(calls, ["assemble"])
            self.assertEqual(ReviewPacket.render(actual), ReviewPacket.render(expected))
            self.assertEqual(fallback.call_count, int(reply != {"packet": expected}))

    def test_dense_diff_runs_keep_one_whole_file_and_recover_omissions_on_decline(self):
        paths = [f"dense{i:02}.txt" for i in range(16)]
        for path in paths:
            self.write(path, path + "x" * 56000 + "\n" * 4096)
        fixture.git(self.root, "add", *paths)
        with patch.object(NativeProbe, "available", return_value=False):
            expected = ReviewPacket.build(self.root, paths, max_bytes=135000)
        self.assertEqual([d["path"] for d in expected["diffs"]], paths[:1])
        self.assertEqual(expected["omissions"], [
            *[{"kind": "definition", "path": p, "reason": "unsupported_language"} for p in paths],
            *[{"kind": "diff", "path": p, "reason": "exceeds_max_bytes"} for p in paths[1:]],
        ])

        for answer in ({"packet": expected}, None, {"packet": {"context_only": False}}):
            def respond(_, operation, payload):
                if operation != "assemble":
                    return None
                self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                table = payload["line_pool"]
                diffs = payload["bounded_groups"]["diffs"]
                self.assertEqual([d["path"] for d in diffs], paths)
                for diff in diffs:
                    self.assertEqual(diff["lines"][4:], [[table.index("+"), 4095]])
                flat = [diff["lines"][:4] + [table.index("+")] * 4095 for diff in diffs]
                self.assertGreater(len(json.dumps([table, flat])), 1024 * 1024)
                self.assertEqual([table[i] for i in flat[0]], expected["diffs"][0]["lines"])
                return answer

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond) as probe,
                  patch.object(ReviewAssembly, "build", wraps=ReviewAssembly.build) as recover):
                actual = ReviewPacket.build(self.root, paths, max_bytes=135000)
            self.assertEqual(actual, expected)
            self.assertEqual(sum(c.args[1] == "assemble" for c in probe.call_args_list), 1)
            self.assertEqual(recover.call_count, int(answer != {"packet": expected}))

    def test_interleaved_indices_preserve_adjacent_runs_and_printable_boundaries(self):
        from agent_review_packet_assembly import _interleaved_indices

        slots = list(range(10000, 10095))
        source = slots * 5 + [[8, 10], 5, 6, 9] + [[4, 3]] + [701, 999] * 30
        first, *middle, last = _interleaved_indices(source)
        self.assertEqual(first["slots"], slots)
        self.assertEqual(first["order"], "".join(map(chr, range(32, 127))) * 5)
        self.assertEqual(middle, [[8, 10], 5, 6, 9, [4, 3]])
        self.assertEqual(last, {"slots": [701, 999], "order": " !" * 30})
        wider = (slots + [999]) * 5
        self.assertEqual(_interleaved_indices(wider), wider)

    def test_wide_interleaved_diffs_preserve_all_sections_and_first_use_order(self):
        paths = [f"wide{i:02}.txt" for i in range(16)]
        for i, path in enumerate(paths):
            mixed = [str((j * 37 + i) % 200) for j in range(4000)]
            self.write(path, path + "x" * 50000 + "\n" + "head\n" * 3 + "\n".join(mixed) + "\n")
        fixture.git(self.root, "add", *paths)
        with (patch.object(NativeProbe, "available", return_value=False),
              patch.object(NativeProbe, "request", return_value=None)):
            expected = ReviewPacket.build(self.root, paths, max_bytes=135000)
        self.assertEqual([row["path"] for row in expected["diffs"]], paths[:1])
        self.assertEqual([row["path"] for row in expected["omissions"] if row["kind"] == "diff"], paths[1:])
        for reply in ({"packet": expected}, None, {"packet": {}}):
            requests = []

            def respond(_, action, payload):
                if action == "assemble":
                    requests.append(payload)
                    return reply

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond),
                  patch.object(ReviewAssembly, "build", wraps=ReviewAssembly.build) as fallback):
                self.assertEqual(ReviewPacket.build(self.root, paths, max_bytes=135000), expected)
                self.assertEqual(fallback.call_count, int(reply != {"packet": expected}))
            payload, = requests
            self.assertLess(len(json.dumps(payload)), 1024 * 1024)
            pool, rows = payload["line_pool"], payload["bounded_groups"]["diffs"]
            self.assertEqual([row["path"] for row in rows], paths)
            expanded = []
            for i, row in enumerate(rows):
                *lead, run, entry = row["lines"]
                self.assertEqual(run[1], 3)
                self.assertEqual(len(entry["slots"]), 200)
                order = entry["pairs"]
                self.assertEqual(len(order), 8000)
                indices = [entry["slots"][(ord(a) - 32) * 95 + ord(b) - 32]
                           for a, b in zip(order[::2], order[1::2])]
                self.assertEqual(list(dict.fromkeys(indices)), entry["slots"])
                self.assertEqual([pool[k] for k in indices], ["+" + str((j * 37 + i) % 200) for j in range(4000)])
                expanded.append(lead + [run[0]] * 3 + indices)
            self.assertGreater(len(json.dumps([pool, expanded])), 1024 * 1024)
            self.assertEqual([pool[k] for k in expanded[0]], expected["diffs"][0]["lines"])

    def test_interleaved_diffs_keep_original_order_and_section_omissions_on_decline(self):
        paths = [f"alternating{i:02}.txt" for i in range(16)]
        for path in paths:
            self.write(path, path + "x" * 54000 + "\n" + "\nx\n" * 2047 + "\n")
        fixture.git(self.root, "add", *paths)
        with (patch.object(NativeProbe, "available", return_value=False),
              patch.object(NativeProbe, "request", return_value=None)):
            expected = ReviewPacket.build(self.root, paths, max_bytes=135000)
        self.assertEqual([row["path"] for row in expected["diffs"]], paths[:1])
        self.assertEqual([row["path"] for row in expected["omissions"] if row["kind"] == "diff"], paths[1:])
        for reply in ({"packet": expected}, None, {"packet": {}}):
            requests = []
            def respond(_, action, payload):
                if action == "assemble":
                    requests.append(payload)
                    return reply

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond),
                  patch.object(ReviewAssembly, "build", wraps=ReviewAssembly.build) as fallback):
                actual = ReviewPacket.build(self.root, paths, max_bytes=135000)
            self.assertEqual(actual, expected)
            self.assertEqual(fallback.call_count, int(reply != {"packet": expected}))
            self.assertEqual(len(requests), 1)
            payload = requests[0]
            self.assertLess(len(json.dumps(payload)), 1024 * 1024)
            pool, rows = payload["line_pool"], payload["bounded_groups"]["diffs"]
            self.assertEqual([row["path"] for row in rows], paths)
            expanded = []
            for row in rows:
                entry, = row["lines"]
                expanded.append([entry["slots"][ord(code) - 32] for code in entry["order"]])
            self.assertGreater(len(json.dumps([pool, expanded])), 1024 * 1024)
            self.assertLess(sum(len(pool[i].encode()) + 1 for line in expanded for i in line), 1024 * 1024)
            self.assertEqual([pool[i] for i in expanded[0]], expected["diffs"][0]["lines"])

    def test_unique_large_sections_keep_tiny_added_definitions_and_omit_whole_bodies(self):
        paths = ["left.py", "right.py", "app.py"]
        for path in paths[:2]:
            body = "".join(f"    # {path} {i} {'한😀' * 18}\n" for i in range(1600))
            self.write(path, f"def huge():\n{body}    pass\ndef tiny():\n    return '+한'\n")
            fixture.git(self.root, "add", path)
        with patch.object(NativeProbe, "available", return_value=False):
            expected = ReviewPacket.build(self.root, paths, max_bytes=8000)
        self.assertEqual([row["path"] for row in expected["diffs"]], ["app.py"])
        self.assertEqual([row["path"] for row in expected["definitions"] if row["symbol"] == "tiny"], paths[:2])
        for reply in ({"packet": expected}, None, {"packet": {"schema_version": 0}}):
            calls = []

            def respond(_, operation, payload):
                if operation != "assemble":
                    return None
                calls.append(operation)
                self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                self.assertFalse({"groups", "packed_groups", "pending"} & payload.keys())
                groups = payload["bounded_groups"]
                self.assertEqual(groups["diffs"][0]["lines"]["count"], 1607)
                rows = groups["source_excerpts"]
                huge = next(s for s in rows if s["symbol"] == "huge")
                self.assertGreater(huge["lines"]["utf8"], 200000)
                tiny = next(s for s in rows if s["symbol"] == "tiny")
                self.assertEqual([payload["line_pool"][i] for i in tiny["lines"]],
                                 ["def tiny():", "    return '+한'"])
                return reply

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond),
                  patch.object(ReviewAssembly, "build", wraps=ReviewAssembly.build) as fallback):
                actual = ReviewPacket.build(self.root, paths, max_bytes=8000)
            self.assertEqual(calls, ["assemble"])
            self.assertEqual(ReviewPacket.render(actual), ReviewPacket.render(expected))
            self.assertEqual(fallback.call_count, int(reply != {"packet": expected}))

    def test_added_excerpts_share_diff_rows_and_recover_on_old_or_malformed_assembly(self):
        self.write("new.py", "# padding\n" * 400 + "class New:\n    @staticmethod\n    def tiny():\n        return '+한글'\n")
        fixture.git(self.root, "add", "new.py")
        paths = ["app.py", "new.py"]
        options = dict(contexts=["new.py:New", "new.py:New.tiny"], max_bytes=4000)
        with patch.object(NativeProbe, "available", return_value=False):
            expected = ReviewPacket.build(self.root, paths, **options)
        self.assertEqual([s["symbol"] for s in expected["contexts"]], ["New"])
        tiny = next(s for s in expected["definitions"] if s["path"] == "new.py")
        self.assertEqual(tiny["lines"], ["    @staticmethod", "    def tiny():", "        return '+한글'"])
        self.assertNotIn("new.py", [d["path"] for d in expected["diffs"]])

        for reply in ({"packet": expected}, None, {"packet": {"schema_version": 0}}):
            def respond(_, operation, payload):
                if operation != "assemble":
                    return None
                groups = payload["groups"]
                self.assertNotIn("source_excerpts", groups)
                added = [row for row in groups["source_spans"] if row["path"] == "new.py"]
                self.assertEqual([(s["symbol"], s["start_line"], s["end_line"]) for s in added],
                                 [("New.tiny", 402, 404), ("New", 401, 404), ("New.tiny", 402, 404)])
                self.assertTrue(all("lines" not in row for row in added))
                self.assertTrue(all("lines" in row for row in groups["source_spans"] if row["path"] == "app.py"))
                return reply

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond),
                  patch.object(ReviewAssembly, "build", wraps=ReviewAssembly.build) as fallback):
                self.assertEqual(ReviewPacket.build(self.root, paths, **options), expected)
                self.assertEqual(fallback.call_count, int(reply != {"packet": expected}))

    def test_inconsistent_added_diff_cannot_replace_the_section_source(self):
        self.write("new.py", "def run(): return 1\n")
        fixture.git(self.root, "add", "new.py")
        observed = []

        def respond(_, operation, payload):
            if operation == "unified-diff":
                return {"lines": ["--- a/new.py", "+++ b/new.py", "@@ -0,0 +1 @@", "+wrong"]}
            if operation == "assemble":
                observed.extend(payload["groups"]["source_excerpts"])
            return None

        with (patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", side_effect=respond)):
            ReviewPacket.build(self.root, ["new.py"])
        self.assertEqual([row["lines"] for row in observed], [["def run(): return 1"]])

    def test_native_assembly_matches_reference_at_multiple_byte_budgets(self):
        from native_launcher_support import NATIVE, install
        from native_pretool_support import environment

        if not NATIVE.is_file():
            self.skipTest("native test artifact unavailable")
        home = self.base / "home"
        home.mkdir()
        install(home)
        self.write("new.py", "padding = \"" + "한😀" * 280 + "\"\ndef tiny():\n    return 1\n")
        fixture.git(self.root, "add", "new.py")
        paths = ["new.py", "app.py", "notes.txt"]
        env = environment(self.base)
        for limit in (4000, 32768):
            with self.subTest(limit=limit):
                with patch.dict(os.environ, {**env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
                    expected = ReviewPacket.build(self.root, paths, max_bytes=limit)
                with patch.dict(os.environ, env, clear=True), \
                        patch.object(ReviewAssembly, "build", side_effect=AssertionError("Python assembly")):
                    actual = ReviewPacket.build(self.root, paths, max_bytes=limit)
                    with patch.object(ReviewPacket, "render", side_effect=AssertionError("duplicate render")):
                        cli_text = ReviewPacket._build(self.root, paths, max_bytes=limit, contexts=[],
                                                       checks=[], findings=[], render_output=True)
                rendered = ReviewPacket.render(actual).encode("utf-8")
                self.assertEqual(cli_text.encode("utf-8"), rendered)
                self.assertEqual(rendered, ReviewPacket.render(expected).encode("utf-8"))
                self.assertLessEqual(len(rendered), limit)
                body = {key: value for key, value in actual.items() if key != "packet_sha256"}
                self.assertEqual(actual["packet_sha256"], hashlib.sha256(ReviewPacket.render(body).encode()).hexdigest())
                self.assertNotIn(fixture.SECRET.encode(), rendered)
        self.assertFalse((self.root / "EXECUTED").exists())

    def test_native_metadata_overflow_preserves_packet_error(self):
        from native_launcher_support import NATIVE, install
        from native_pretool_support import environment

        if not NATIVE.is_file():
            self.skipTest("native test artifact unavailable")
        home = self.base / "home"
        home.mkdir()
        install(home)
        checks = [{"check": f"fixture {index}", "result": "한글" * 120} for index in range(12)]
        with patch.dict(os.environ, environment(self.base), clear=True), \
                patch.object(ReviewAssembly, "build", side_effect=AssertionError("Python assembly")):
            with self.assertRaisesRegex(ValueError, "max_bytes is too small for the packet metadata and omissions"):
                ReviewPacket.build(self.root, ["app.py"], checks=checks, max_bytes=2048)
