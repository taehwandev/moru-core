"""Process parity for native workflow query output and Python rollback."""
from __future__ import annotations

from argparse import Namespace
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
from textwrap import dedent
import unicodedata
import unittest
from unittest.mock import patch

from native_launcher_support import NATIVE as DEFAULT_NATIVE, PROJECT, install as install_fixture
from native_pretool_support import environment


TEST_BINARY = os.environ.get("MORU_WORKFLOW_QUERY_TEST_BINARY")
NATIVE = Path(TEST_BINARY).resolve() if TEST_BINARY else DEFAULT_NATIVE


def install(home, project):
    if not TEST_BINARY:
        return install_fixture(home, project)
    state = home / ".moru"
    (state / "bin").mkdir(parents=True)
    (state / "moru-root").write_text(str(project) + "\n")
    (state / "bin/moru-hook-native").symlink_to(NATIVE)


class WorkflowOfflineFileTests(unittest.TestCase):
    def test_distinct_index_metadata_keeps_bounded_file_and_decoded_scoring(self):
        import workflow_search as search

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            paths = [(f"{i:02}.md", root / f"{i:02}.md") for i in range(16)]
            for name, path in paths:
                path.write_text("# " + name)
            desc = {name: "한😀" * 4300 + name + " ΟΣ" for name, _ in paths}
            boosts = {name: i - 3 for i, (name, _) in enumerate(paths)}
            self.assertGreater(len(json.dumps(list(desc.values()))), 1024 * 1024)
            stack.enter_context(patch.object(search, "_searchable_markdown_paths", return_value=paths))
            stack.enter_context(patch.object(search, "_parse_index_descriptions", return_value=desc))
            args = (root, ["ος"], [], [], boosts, -1)
            with patch.object(search.NativeProbe, "available", return_value=False):
                expected = search._legacy_search_docs(*args)
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            for mode in ("files", "decoded", "malformed"):
                seen = []

                def respond(_, operation, payload):
                    if operation not in ("extract-offline-files", "extract-offline"):
                        return None
                    seen.append(operation)
                    self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                    meta = payload["scoring"]["metadata"]
                    alphabet = meta["alphabet"]
                    for (slot, boost), (name, _) in zip(meta["rows"], paths):
                        order = iter(meta["descriptions"][slot]["order"])
                        value = "".join(alphabet[95 * (ord(a) - 32) + ord(b) - 32] for a, b in zip(order, order))
                        self.assertEqual((value, boost), (desc[name], boosts[name]))
                    if mode == "malformed":
                        return {"scored": [], "consumed": False}
                    if mode == "files" or operation == "extract-offline":
                        return {"scored": [[name, boosts[name] + 8] for name, _ in paths]}

                with patch.object(search.NativeProbe, "request", side_effect=respond):
                    self.assertEqual(search._legacy_search_docs(*args), expected)
                self.assertEqual(seen, ["extract-offline-files"] + ([] if mode == "files" else ["extract-offline"]))

    def test_relative_offline_walk_and_scoring_share_root_without_rereading_files(self):
        import workflow_search as search

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            stack.callback(os.chdir, Path.cwd())
            os.chdir(directory)
            root = Path("rules")
            (root / "nested").mkdir(parents=True)
            (root / "scripts").mkdir()
            (root / "scripts/drop.md").write_text("# X")
            (root / "ignored.md").write_text("# X")
            (root / "nested/b.md").write_text("# B\nx")
            (root / "a.md").write_text("# X\n")
            stack.enter_context(patch.object(search, "git_ignored", return_value={"ignored.md"}))
            stack.enter_context(patch.object(search, "_parse_index_descriptions", return_value={"a.md": "first"}))
            args = (["x"], [], [], {"nested/b.md": 7}, 8)
            with patch.object(search.NativeProbe, "available", return_value=False):
                expected = search._legacy_search_docs(root, *args)
            self.assertEqual([r["path"] for r in expected], ["nested/b.md", "a.md"])
            scores = {r["path"]: [r["title"], r["score"]] for r in expected}
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            for base in (root, Path(".")):
                if base == Path("."):
                    os.chdir(root)
                absolute = Path.cwd() / base
                seen = []

                def respond(_, operation, payload):
                    if operation == "project-walk-paths":
                        self.assertEqual(payload["root"], str(absolute))
                        self.assertIn(".moru", payload["pruned"])
                        seen.append(operation)
                        return {"paths": ["nested/b.md", "scripts/drop.md", "ignored.md", "a.md"]}
                    if operation == "extract-offline-files":
                        self.assertEqual(payload["root"], str(absolute))
                        seen.append(payload["paths"])
                        self.assertEqual(payload["scoring"]["metadata"],
                                         [["first", 0], ["", 7]] if len(seen) == 2 else [["", 7]])
                        if len(seen) == 2:
                            return {"scored": [scores["a.md"]], "consumed": 1}
                        return {"scored": [scores["nested/b.md"]]}

                with (patch.object(search.NativeProbe, "request", side_effect=respond),
                      patch.object(Path, "read_text", side_effect=AssertionError("reopened source")),
                      patch("os.walk", side_effect=AssertionError("replayed walk"))):
                    self.assertEqual(search._legacy_search_docs(base, *args), expected)
                self.assertEqual(seen, ["project-walk-paths", ["a.md", "nested/b.md"], ["nested/b.md"]])

    def test_relative_offline_declines_keep_original_paths_and_decode_once(self):
        import workflow_search as search

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            stack.callback(os.chdir, Path.cwd())
            os.chdir(directory)
            Path("real/child").mkdir(parents=True)
            Path("link").symlink_to("real/child", target_is_directory=True)
            Path("real/doc.md").write_bytes(b"# Right\r\nbody\xff")
            Path("doc.md").write_text("# Wrong")
            root = Path("link/..")
            stack.enter_context(patch.object(search, "git_ignored", return_value=set()))
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            for missing_cwd in (False, True):
                with ExitStack() as case:
                    if missing_cwd:
                        case.enter_context(patch.object(Path, "cwd", side_effect=OSError("unavailable")))
                    probe = case.enter_context(patch.object(search.NativeProbe, "request", return_value=None))
                    read = case.enter_context(patch.object(Path, "read_text", autospec=True, side_effect=Path.read_text))
                    self.assertEqual(list(search._offline_fields(root)),
                                     [("doc.md", search._python_offline_fields("# Right\nbody"))])
                self.assertEqual(read.call_count, 1)
                calls = {call.args[1]: call.args[2] for call in probe.call_args_list}
                self.assertEqual(calls["extract-offline"]["texts"], ["# Right\nbody"])
                if missing_cwd:
                    self.assertNotIn("extract-offline-files", calls)
                    self.assertNotIn("project-walk-paths", calls)
                else:
                    self.assertEqual(calls["extract-offline-files"]["root"], str(Path.cwd() / root))

    def test_dense_signed_scores_keep_boosts_ties_and_deferred_document_positions(self):
        import workflow_search as search

        size = 280_005
        bases = [8, 8, 1] + [-1, -4] * 140_000 + [0, -1]
        self.assertGreater(len(json.dumps(bases)), 1024 * 1024)
        valid = {"weighted": [[size - 1, ["topic"], 79], [0, [], 8], [1, ["topic"], 8],
                              [size - 2, [], 6]], "titles": ["X"]}
        for reply in (valid, None, {"weighted": [[1, [], 8], [0, [], 8]], "titles": ["wrong"]}):
            def inventory(rows, raw, expanded, deferred):
                deferred[size - 2] = "# X"
                return ([dict(path=c, score=n) for c, n in zip("abc", bases[:3])]
                        + [dict(path="d", score=-1), dict(path="d", score=-4)] * 140_000
                        + [dict(path="y", score=0, description="", title=""), dict(path="z", score=-1)])

            with ExitStack() as stack:
                stack.enter_context(patch.object(search, "_scored_offline_rows", side_effect=inventory))
                stack.enter_context(patch.object(search, "facet_docs", return_value={"b"}))
                stack.enter_context(patch.object(search, "CONCERNS", {"topic": ("z",)}))
                stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
                probe = stack.enter_context(patch.object(search.NativeProbe, "request", return_value={"selected": reply}))
                recover = stack.enter_context(patch.object(search, "_recover_markdown", wraps=search._recover_markdown))
                result = search._legacy_search_docs(Path("."), ["x"], [], ["topic"], {}, -1,
                                                    weighting=([], [("z",)]))
            self.assertEqual([(r["path"], r["score"], r["matched_facets"]) for r in result],
                             [("z", 79, ["topic"]), ("a", 8, []), ("b", 8, ["topic"]), ("y", 6, [])])
            self.assertEqual(result[-1]["title"], "X")
            self.assertEqual(recover.call_count, int(reply is not valid))
            probe.assert_called_once()
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), 1024 * 1024)
            scores = payload["ordered_scores"]
            self.assertEqual([scores["values"][ord(c) - 32] for c in scores["order"]], bases)
            self.assertEqual(payload["boosts"]["members"], [(size - 1, 0)])
            self.assertEqual(payload["deferred"]["fields"][0][0], size - 2)
            self.assertEqual(payload["facet_slots"], [("topic", [1], [size - 1])])

    def test_dense_scores_decline_boolean_aliases_and_preserve_small_arrays(self):
        import workflow_search as search

        for values in ([1, 2] * 100, [1, True] * 180_000, list(range(96)) * 4000):
            payload = {"ordered_scores": values}
            search._compact_ordered_scores(payload)
            self.assertIs(payload["ordered_scores"], values)

    def test_sparse_inventory_recovers_zero_bases_before_boosts_and_signed_ranking(self):
        import workflow_search as search

        size = 350_000
        self.assertGreater(len(json.dumps([0] * size)), 1024 * 1024)
        for reply in ({"weighted": [[size - 1, ["topic"], 80], [0, [], 6]], "titles": ["X"]},
                      None, {"weighted": [[size, [], 80]], "titles": ["X"]}):
            def inventory(rows, raw, expanded, deferred):
                deferred[size - 2] = "# X"
                empty = dict(path="b.md", score=0)
                return ([dict(path="a.md", score=6)] + [empty] * (size - 3)
                        + [dict(path="c.md", score=0, description="", title=""),
                           dict(path="z.md", score=0)])

            with ExitStack() as stack:
                stack.enter_context(patch.object(search, "_scored_offline_rows", side_effect=inventory))
                stack.enter_context(patch.object(search, "facet_docs", return_value=set()))
                stack.enter_context(patch.object(search, "CONCERNS", {"topic": ("z.md",)}))
                stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
                probe = stack.enter_context(patch.object(search.NativeProbe, "request", return_value={"selected": reply}))
                recover = stack.enter_context(patch.object(search, "_recover_markdown", wraps=search._recover_markdown))
                result = search._legacy_search_docs(Path("."), ["x"], [], ["topic"], {}, -1,
                                                    weighting=([], [("z.md",)]))
            self.assertEqual([(row["path"], row["score"], row["matched_facets"]) for row in result],
                             [("z.md", 80, ["topic"]), ("a.md", 6, [])])
            probe.assert_called_once()
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), 1024 * 1024)
            self.assertEqual(payload["ordered_scores"], {"size": size, "nonzero": [(0, 6)]})
            self.assertEqual(payload["boosts"]["members"], [(size - 1, 0)])
            self.assertEqual(payload["deferred"]["fields"][0][0], size - 2)
            self.assertEqual(recover.call_count, int(reply is None or reply["weighted"][0][0] == size))

    def test_interleaved_headings_rank_with_one_ordinal_per_line_and_recover_on_decline(self):
        import workflow_search as search

        text = "---\n# hidden\n---\n" + "## A\n### B\n" * 60000 + "# Last\n# Last\nbody\n"
        self.assertGreater(text.count("\n") * 3, search._OFFLINE_BATCH_CHARS)
        args = (Path("."), ["b a", "hidden", "last"], ["body"], [], {}, 1)
        valid = {"ranked": [[0, []]], "scores": [11], "titles": ["Last"]}
        for reply in (valid, None, dict(valid, scores=[False], titles=["wrong"])):
            rows = [({"path": "large.md", "description": "", "title": "", "score": -2}, text)]
            with ExitStack() as stack:
                stack.enter_context(patch.object(search, "_legacy_search_rows", return_value=rows))
                stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
                probe = stack.enter_context(patch.object(search.NativeProbe, "request", return_value={"selected": reply}))
                local = stack.enter_context(patch.object(search, "_python_offline_fields", wraps=search._python_offline_fields))
                result = search._legacy_search_docs(*args)
            self.assertEqual([(r["title"], r["score"]) for r in result], [("Last", 11)])
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[1], "select-offline")
            doc = probe.call_args.args[2]["deferred"]["fields"][0][1]["markdown"]
            self.assertIsInstance(doc["order"], str)
            self.assertEqual("\n".join(doc["lines"][ord(c) - 32] for c in doc["order"]), text)
            if reply is valid:
                local.assert_not_called()
            else:
                local.assert_called_once_with(text)
        cost = len(json.dumps(doc))
        self.assertEqual(search._rank_markdown(text, cost), (doc, cost))
        self.assertIsNone(search._compact_line_order(text.split("\n"), cost - 1))
        smaller, size = search._rank_markdown(text, cost - 1)
        self.assertLess(size, cost)
        self.assertEqual(search._recover_markdown({"description": ""}, smaller)[1:],
                         search._python_offline_fields(text))

    def test_numbered_heading_prefixes_keep_full_unicode_text_and_atomic_recovery(self):
        import workflow_search as search

        prefix = "## " + "Product." * 10 + "한😀"
        text = ("---\n# hidden\n---\nbody\n" +
                "".join(f"{prefix}{i:04}\n" for i in range(3600)) + "# Last\n# Last\n")
        self.assertGreater(len(text), search._OFFLINE_BATCH_CHARS)
        self.assertLess(len(text.encode()), 1024 * 1024)
        terms = ["3599", "hidden", "last", "0000 product."]
        fields = search._python_offline_fields(text)
        score = search._offline_field_score(("", *fields), terms, ["body"])
        valid = {"ranked": [[1, []], [0, []]], "scores": [score - 2, score], "titles": ["Last"]}
        for reply in (valid, None, dict(valid, scores=[True, 9], titles=["wrong"])):
            rows = [({"path": name, "description": "", "title": "", "score": base}, text)
                    for name, base in (("a.md", -2), ("b.md", 0))]
            with (patch.object(search, "_legacy_search_rows", return_value=rows),
                  patch.object(search.NativeProbe, "available", return_value=True),
                  patch.object(search.NativeProbe, "request", return_value={"selected": reply}) as probe,
                  patch.object(search, "_python_offline_fields", wraps=search._python_offline_fields) as local):
                result = search._legacy_search_docs(Path("."), terms, ["body"], [], {}, 2)
            self.assertEqual([(r["path"], r["title"], r["score"]) for r in result],
                             [("b.md", "Last", score), ("a.md", "Last", score - 2)])
            self.assertEqual(local.call_count, 0 if reply is valid else 2)
            if local.called:
                self.assertEqual([call.args[0] for call in local.call_args_list], [text, text])
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[1], "select-offline")
            query = probe.call_args.args[2]["deferred"]
            doc = query["document_pool"][0]["markdown"]
            self.assertEqual(len(query["document_pool"]), 1)
            self.assertEqual(doc["prefix_lines"][5], (len(prefix) + 3, "1"))
            self.assertEqual(search._markdown_text(doc), text)
        cost = len(json.dumps(doc))
        self.assertEqual(search._rank_markdown(text, cost), (doc, cost))
        self.assertIsNone(search._rank_markdown(text, cost - 1))

    def test_repeated_markdown_blocks_keep_heading_order_and_restore_failed_rank(self):
        import workflow_search as search

        group = "".join(f"## h{i}\n" for i in range(128))
        text = "---\n# hidden\n---\n" + group * 740 + "# Last\n# Last\nbody\n"
        self.assertGreater(text.count("\n") * 3, search._OFFLINE_BATCH_CHARS)
        self.assertLess(len(text.encode()), 1024 * 1024)
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            path = root / "guide.md"
            path.write_text(text)
            stack.enter_context(patch.object(search, "_searchable_markdown_paths", return_value=[(path.name, path)]))
            stack.enter_context(patch.object(search, "_parse_index_descriptions", return_value={}))
            args = (root, ["h127 h0", "hidden", "last"], ["body"], [], {path.name: -2}, 1)
            with patch.object(search.NativeProbe, "available", return_value=False):
                expected = search._legacy_search_docs(*args)
            self.assertEqual([(r["title"], r["score"]) for r in expected], [("Last", 11)])
            valid = {"ranked": [[0, []]], "scores": [11], "titles": ["Last"]}
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            for reply in (valid, None, dict(valid, scores=[False], titles=["wrong"])):
                with (patch.object(search.NativeProbe, "request", side_effect=[
                        {"scored": [None]}, {"selected": reply}]) as probe,
                      patch.object(search, "_python_offline_fields", wraps=search._python_offline_fields) as local):
                    self.assertEqual(search._legacy_search_docs(*args), expected)
                self.assertEqual(local.call_count, int(reply is not valid))
                if reply is not valid:
                    local.assert_called_once_with(text)
                self.assertEqual([c.args[1] for c in probe.call_args_list], ["extract-offline-files", "select-offline"])
                doc = probe.call_args.args[2]["deferred"]["fields"][0][1]["markdown"]
                self.assertEqual("\n".join(doc["blocks"][i] for i in doc["sequence"]), text)
        cost = len(json.dumps(doc))
        self.assertEqual(search._rank_markdown(text, cost), (doc, cost))
        self.assertIsNone(search._rank_markdown(text, cost - 1))
        payload = {"deferred": {"fields": [(i, {"markdown": doc, "description": ""}) for i in range(2)]}}
        self.assertEqual(search._pool_large_fields(payload, shared=True), [0, 0])
        self.assertEqual(len(payload["deferred"]["document_pool"]), 1)

    def test_compact_order_counts_escapes_and_declines_unrepresentable_rows(self):
        import workflow_search as search

        source = [f"## {i} 한" for i in range(95)] * 100
        doc, cost = search._compact_line_order(source, search._OFFLINE_BATCH_CHARS)
        self.assertEqual(set(doc["order"]), {chr(i) for i in range(32, 127)})
        self.assertEqual(cost, len(json.dumps(doc)))
        self.assertIsNone(search._compact_line_order(source, cost - 1))
        self.assertIsNone(search._compact_line_order([*source, "other"], search._OFFLINE_BATCH_CHARS))
        self.assertEqual(search._recover_markdown({"description": ""}, doc)[1:],
                         search._python_offline_fields("\n".join(source)))

    def test_deferred_documents_share_index_text_without_losing_distinct_titles(self):
        import workflow_search as search

        prefix = "한" * 999 + " "
        descriptions = [prefix + "ΟΣ", prefix + "ΟΣΑ"]
        titles = [f"Doc {i}" for i in range(320)]
        scores = [i - 1 + (8 if i % 2 == 0 else 0) for i in range(len(titles))]
        indices = sorted(range(len(titles)), key=lambda i: -scores[i])[:3]
        valid = {"scores": scores, "titles": titles, "ranked": [[i, []] for i in indices]}
        replay = {"scores": scores, "titles": titles, "pending": [[318, [True, False, None, None]]]}
        for reply in (valid, None, dict(valid, titles=titles[:-1]), replay):
            rows = [({"path": f"{i:03}", "title": "", "score": i - 1,
                      "description": descriptions[i % 2]}, "# " + title)
                    for i, title in enumerate(titles)]
            with (patch.object(search, "_legacy_search_rows", return_value=rows),
                  patch.object(search.NativeProbe, "available", return_value=True),
                  patch.object(search.NativeProbe, "request", return_value={"selected": reply}) as probe,
                  patch.object(search, "_python_offline_fields", wraps=search._python_offline_fields) as local):
                result = search._legacy_search_docs(Path("."), ["ος"], [], [], {}, 3)
            self.assertEqual([(r["title"], r["score"]) for r in result],
                             [(titles[i], scores[i]) for i in indices])
            self.assertEqual(local.call_count, 0 if reply is valid else len(titles))
            probe.assert_called_once()
            query = probe.call_args.args[2]["deferred"]
            self.assertLess(len(json.dumps(query)), 1024 * 1024)
            self.assertEqual(query["field_pool"], [desc.lower() for desc in descriptions])
            self.assertEqual(query["fields"], [(i, {"document": i, "description": i % 2})
                                               for i in range(len(titles))])
            self.assertEqual(query["document_pool"],
                             [{"markdown": "# " + title, "description": ""} for title in titles])

    def test_shared_markdown_ranks_distinct_descriptions_and_recovers_one_title(self):
        import workflow_search as search

        source = "# ΟΣ\n" + "한😀" * 950
        descriptions = [f"{i} {'ΟΣ' if i % 2 == 0 else 'other'}" for i in range(80)]
        scores = [i + 2 + (8 if i % 2 == 0 else 0) for i in range(80)]
        valid = {"scores": scores, "titles": ["ΟΣ"], "pending": [[0, [False, True, None, None]]]}
        for reply in (valid, None, dict(valid, titles=["X", "Y"]),
                      dict(valid, pending=[[0, [True, True, None, None]]])):
            rows = [({"path": f"{i:03}", "title": "", "score": i, "description": desc}, source)
                    for i, desc in enumerate(descriptions)]
            with patch.object(search, "_legacy_search_rows", return_value=rows), \
                    patch.object(search.NativeProbe, "available", return_value=True), \
                    patch.object(search.NativeProbe, "request", return_value={"selected": reply}) as probe, \
                    patch.object(search, "_offline_field_score", wraps=search._offline_field_score) as local:
                result = search._legacy_search_docs(Path("."), ["ος", "😀"], [], [], {}, 2)
            self.assertEqual([(r["path"], r["title"], r["score"]) for r in result],
                             [("078", "ΟΣ", 94), ("076", "ΟΣ", 92)])
            probe.assert_called_once()
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), 1024 * 1024)
            query = payload["deferred"]
            self.assertEqual(query["document_pool"], [{"markdown": source, "description": ""}])
            self.assertEqual(query["field_pool"], [desc.lower() for desc in descriptions])
            self.assertEqual(query["fields"], [(i, {"document": 0, "description": i}) for i in range(80)])
            self.assertEqual(local.call_count, 1 if reply is valid else 80)

    def test_partial_rank_merges_corrected_rows_before_signed_slice_or_recovers_all(self):
        import workflow_search as search

        def rows(*_):
            for key, base in zip("abcde", (7, -6, 3, 8, -10)):
                yield {"path": key, "score": base, "description": "", "title": ""}, (
                    "# ΟΣ" if key in "be" else None)

        fixed = [[3, [], 8], [0, [], 7], [2, ["topic"], 3]]
        adjustable = [[1, ["topic"], -3], [4, [], -10]]
        masks = [[i, [False, True, None, None]] for i in (0, 1)]
        expected = [("d", 8, []), ("a", 7, []), ("b", 3, ["topic"]), ("c", 3, ["topic"])]
        for limit in (0, 1, 3, 5, -1, -8):
            valid = {"fixed": fixed if limit < 0 else fixed[:limit], "adjustable": adjustable,
                     "pending": masks, "titles": ["ΟΣ", "ΟΣ"]}
            bad = [dict(valid, adjustable=adjustable[:1]), dict(valid, adjustable=adjustable[::-1]),
                   dict(valid, adjustable=[adjustable[0], [4, [], True]]), dict(valid, fixed=[adjustable[0]]),
                   dict(valid, fixed=fixed[::-1]), dict(valid, fixed=[[3, [], 8], [3, [], 8]])]
            for reply in [valid, *bad]:
                with self.subTest(limit=limit, reply=reply), ExitStack() as stack:
                    stack.enter_context(patch.object(search, "_legacy_search_rows", side_effect=rows))
                    stack.enter_context(patch.object(search, "facet_docs", return_value={"b", "c"}))
                    stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
                    probe = stack.enter_context(patch.object(search.NativeProbe, "request",
                                                             return_value={"selected": reply}))
                    local = stack.enter_context(patch.object(search, "_local_boosts", wraps=search._local_boosts))
                    result = search._legacy_search_docs(Path("."), ["ος"], [], ["topic"], {}, limit,
                                                        weighting=([(3, {"b"})], []))
                    self.assertEqual([(r["path"], r["score"], r["matched_facets"]) for r in result], expected[:limit])
                    self.assertEqual(local.call_count, int(reply is not valid))
                    probe.assert_called_once()
                    self.assertTrue(probe.call_args.args[2]["deferred"]["rank_partial"])

    def test_deferred_markdown_reuses_other_scores_and_recovers_only_pending_columns(self):
        import workflow_search as search

        def rows(*_):
            yield {"path": "a", "title": "", "score": -2, "description": "X"}, "# ΟΣ\n## X\nx"
            yield {"path": "b", "title": "X", "score": 1}, ("", "X", "", "")
            yield {"path": "c", "title": "", "score": 0, "description": "ΟΣ"}, "# X\n## ΟΣΑ\nΟΣ"
            yield {"path": "d", "title": "", "score": 2, "description": ""}, "# X"

        valid = {"scores": [12, 7, 6, 8], "titles": ["ΟΣ", "X", "X"],
                 "pending": [[0, [False, True, None, None]], [1, [True, False, "ΟΣΑ", "ΟΣ"]]]}
        bad = [dict(valid, scores=[100, 0, 0, True]), dict(valid, titles=["leak"]),
               dict(valid, pending=[]), dict(valid, pending=valid["pending"] * 2)]
        for slot, mask in ((True, [True, False, None, None]), (3, [False, True, None, None]),
                           (1, [1, False, None, None]), (1, [False, False, None, None])):
            bad.append(dict(valid, pending=[valid["pending"][0], [slot, mask]]))
        for reply in [valid, None, *bad]:
            with self.subTest(reply=reply), ExitStack() as stack:
                stack.enter_context(patch.object(search, "_legacy_search_rows", side_effect=rows))
                stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
                probe = stack.enter_context(patch.object(search.NativeProbe, "request",
                                                         return_value={"selected": reply}))
                score = stack.enter_context(patch.object(search, "_offline_field_score",
                                                         wraps=search._offline_field_score))
                results = search._legacy_search_docs(Path("."), ["x", "ος"], ["οσ"], [], {}, -1,
                                                     weighting=([(20, {"b"})], []))
                self.assertEqual([(r["path"], r["title"], r["score"]) for r in results],
                                 [("b", "X", 27), ("a", "ΟΣ", 18), ("c", "X", 18)])
                probe.assert_called_once()
                if reply is valid:
                    self.assertEqual([call.args[0] for call in score.call_args_list],
                                     [("", "ΟΣ", "", ""), ("ΟΣ", "", "ΟΣΑ", "ΟΣ")])
                else:
                    self.assertEqual(score.call_count, 4)

    def test_pooled_markdown_applies_one_unicode_correction_across_distinct_bases(self):
        import workflow_search as search

        source = "# ΟΣ\n" + "한😀" * 950
        rows = [({"path": f"{i:03}", "title": "", "score": i, "description": ""}, source)
                for i in range(80)]
        reply = {"scores": [i + 2 for i in range(80)], "titles": ["ΟΣ"],
                 "pending": [[0, [False, True, None, None]]]}
        with patch.object(search, "_legacy_search_rows", return_value=rows), \
                patch.object(search.NativeProbe, "available", return_value=True), \
                patch.object(search.NativeProbe, "request", return_value={"selected": reply}) as probe, \
                patch.object(search, "_offline_field_score", wraps=search._offline_field_score) as score:
            result = search._legacy_search_docs(Path("."), ["ος", "😀"], [], [], {}, 2)
        self.assertEqual([(r["title"], r["score"]) for r in result], [("ΟΣ", 87), ("ΟΣ", 86)])
        score.assert_called_once_with(("", "ΟΣ", "", ""), ["ος", "😀"], [])
        probe.assert_called_once()
        query = probe.call_args.args[2]["deferred"]
        self.assertIs(query["partial_fields"], True)
        self.assertEqual(query["document_pool"], [{"markdown": source, "description": ""}])

    def test_partial_file_scores_send_only_declined_columns_to_selection(self):
        import workflow_search as search

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            paths = [(name, root / name) for name in ("a.md", "b.md")]
            paths[0][1].write_text("# ΟΣ\n## X\nx", encoding="utf-8")
            paths[1][1].write_text("# X\n## ΟΣΑ\nΟΣ", encoding="utf-8")
            stack.enter_context(patch.object(search, "_searchable_markdown_paths", return_value=paths))
            stack.enter_context(patch.object(search, "_parse_index_descriptions",
                                             return_value={"a.md": "X", "b.md": "ΟΣ"}))
            args = (root, ["x", "ος"], ["οσ"], [], {"a.md": -2, "b.md": 1}, 2)
            with patch.object(search.NativeProbe, "available", return_value=False):
                expected = search._legacy_search_docs(*args)
            self.assertEqual([(r["title"], r["score"]) for r in expected], [("X", 19), ("ΟΣ", 18)])
            partial = [
                {"title": "ΟΣ", "score": 12, "pending": [False, True, None, None]},
                {"title": "X", "score": 7, "pending": [True, False, "ΟΣΑ", "ΟΣ"]},
            ]
            valid = {"ranked": [[1, []], [0, []]], "scores": [18, 19]}
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            for reply in (valid, None, {**valid, "scores": [99, False]}):
                with patch.object(search.NativeProbe, "request", side_effect=[
                    {"scored": partial}, {"selected": reply},
                ]) as probe, patch.object(search, "_offline_field_score", wraps=search._offline_field_score) as fallback:
                    self.assertEqual(search._legacy_search_docs(*args), expected)
                self.assertEqual(fallback.call_count, 0 if reply is valid else 2)
                first, second = probe.call_args_list
                self.assertTrue(first.args[2]["scoring"]["partial_fields"])
                self.assertEqual(second.args[1], "select-offline")
                self.assertEqual(second.args[2]["ordered_scores"], [12, 7])
                self.assertEqual(second.args[2]["deferred"]["fields"],
                                 [(0, ["", "ος", "", ""]), (1, ["ος", "", "οσα", "ος"])])
            for bad in ({"score": False}, {"title": 1}, {"pending": [True]},
                        {"pending": [0, True, None, None]}, {"pending": [False, True, 0, None]},
                        {"pending": [False, False, None, None]}, {"unknown": True}):
                invalid = {"scored": [{**partial[0], "score": 999}, {**partial[1], **bad}]}
                with patch.object(search.NativeProbe, "request", side_effect=[invalid, None, None, None]):
                    self.assertEqual(search._legacy_search_docs(*args), expected)

    def test_dense_heading_runs_rank_once_or_recover_exact_source_on_decline(self):
        import workflow_search as search

        text = "---\n# hidden\n---\n" + "## Alpha\n" * 100000 + "# Last\n# Last\nbody\n"
        self.assertGreater(3 * text.count("\n"), search._OFFLINE_BATCH_CHARS)
        args = (Path("."), ["alpha alpha", "last", "hidden"], ["body"], [], {}, 1)
        valid = {"ranked": [[0, []]], "scores": [11], "titles": ["Last"]}
        for reply in (valid, None, dict(valid, scores=[False], titles=["wrong"])):
            rows = [({"path": "large.md", "description": "", "title": "", "score": -2}, text)]
            with ExitStack() as stack:
                stack.enter_context(patch.object(search, "_legacy_search_rows", return_value=rows))
                stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
                probe = stack.enter_context(patch.object(search.NativeProbe, "request", return_value={"selected": reply}))
                local = stack.enter_context(patch.object(search, "_python_offline_fields", wraps=search._python_offline_fields))
                result = search._legacy_search_docs(*args)
            self.assertEqual([(r["title"], r["score"]) for r in result], [("Last", 11)])
            self.assertEqual(probe.call_count, 1)
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), 1024)
            doc = payload["deferred"]["fields"][0][1]["markdown"]
            self.assertIn((doc["lines"].index("## Alpha"), 100000), doc["order"])
            if reply is valid:
                local.assert_not_called()
            else:
                local.assert_called_once_with(text)
        size = len(json.dumps(doc))
        self.assertEqual(search._rank_markdown(text, size), (doc, size))
        self.assertIsNone(search._rank_markdown(text, size - 1))

    def test_repeated_lines_keep_order_across_frontmatter_title_and_heading_matches(self):
        import workflow_search as search

        text = ("---\n# hidden\n## hidden\n---\n\n" + "## Alpha 한\n### Beta\n" * 18000
                + "# Last\n# Last\nbody\n")
        self.assertGreater(len(text), search._OFFLINE_BATCH_CHARS)
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            path = root / "large.md"
            path.write_text(text, encoding="utf-8")
            stack.enter_context(patch.object(search, "_searchable_markdown_paths", return_value=[(path.name, path)]))
            stack.enter_context(patch.object(search, "_parse_index_descriptions", return_value={}))
            args = (root, ["beta alpha", "hidden", "last"], ["body"], [], {path.name: -2}, 1)
            with patch.object(search.NativeProbe, "available", return_value=False):
                expected = search._legacy_search_docs(*args)
            self.assertEqual([(r["title"], r["score"]) for r in expected], [("Last", 11)])
            valid = {"ranked": [[0, []]], "scores": [11], "titles": ["Last"]}
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            for reply in (valid, None, {**valid, "titles": ["wrong"], "scores": [False]}):
                with patch.object(search.NativeProbe, "request", side_effect=[
                    {"scored": [None]}, {"selected": reply},
                ]) as probe, patch.object(search, "_python_offline_fields", wraps=search._python_offline_fields) as recover:
                    self.assertEqual(search._legacy_search_docs(*args), expected)
                self.assertEqual(recover.call_count, 0 if reply is valid else 1)
                self.assertEqual([c.args[1] for c in probe.call_args_list], ["extract-offline-files", "select-offline"])
                payload = probe.call_args.args[2]
                self.assertLess(len(json.dumps(payload)), search._OFFLINE_BATCH_CHARS)
                doc = payload["deferred"]["fields"][0][1]["markdown"]
                self.assertEqual("\n".join(doc["lines"][i] for i in doc["order"]), text)
        self.assertIsNone(search._rank_markdown(text, 2100))
        self.assertIsNone(search._rank_markdown("## 한\n" * 160000, search._OFFLINE_BATCH_CHARS))
        escaped = ("## " + "한" * 30 + "\n") * 7000
        self.assertLess(len(escaped), search._OFFLINE_BATCH_CHARS)
        self.assertGreater(len(json.dumps(escaped)), 1024 * 1024)
        document, cost = search._rank_markdown(escaped, search._OFFLINE_BATCH_CHARS)
        self.assertEqual(cost, len(json.dumps(document)))
        self.assertEqual(search._recover_markdown({"description": ""}, document)[1:],
                         search._python_offline_fields(escaped))

    def test_large_declined_document_is_extracted_during_ranking_or_recovered_atomically(self):
        import workflow_search as search

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            paths = [(name, root / name) for name in ("a.md", "b.md", "c.md")]
            body = "---\n# hidden\n---\n# X\n" + "z" * (128 * 1024) + "x\n## X"
            paths[1][1].write_bytes(body.replace("\n", "\r\n").encode() + b"\xff")
            stack.enter_context(patch.object(search, "_searchable_markdown_paths", return_value=paths))
            stack.enter_context(patch.object(search, "_parse_index_descriptions", return_value={"b.md": "X"}))
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            valid = {"ranked": [[1, []], [0, []]], "scores": [16, 6], "titles": ["X"]}
            for reply in (valid, None, {"ranked": [], "scores": [99, 99]},
                          {**valid, "titles": [True]}, {**valid, "titles": []},
                          {**valid, "titles": ["leak"], "scores": [99, False]},
                          {**valid, "titles": ["leak"], "ranked": [[3, []]]}):
                first = {"scored": [["A", 6], None, ["X", "", ""]]}
                with self.subTest(reply=reply), patch.object(
                    search.NativeProbe, "request", side_effect=[first, {"selected": reply}],
                ) as probe, patch.object(search, "_python_offline_fields", wraps=search._python_offline_fields) as extract:
                    rows = search._legacy_search_docs(root, ["x"], [], [], {"b.md": -2}, -1)
                self.assertEqual([(row["title"], row["score"]) for row in rows], [("X", 16), ("A", 6)])
                self.assertEqual(extract.call_count, int(reply is not valid))
                self.assertEqual([call.args[1] for call in probe.call_args_list],
                                 ["extract-offline-files", "select-offline"])
                payload = probe.call_args.args[2]
                self.assertEqual(payload["deferred"]["fields"], [
                    (1, {"markdown": body, "description": "X"}), (2, ["", "x", "", ""]),
                ])

    def test_repeated_large_markdown_uses_one_source_without_losing_row_metadata(self):
        import workflow_search as search

        text = "# X\n#### " + "y" * (128 * 1024)
        scores = [i + 6 + (8 if i % 2 else 0) for i in range(8)]
        ranked = sorted(range(8), key=lambda i: -scores[i])[:-1]
        valid = {"ranked": [[i, []] for i in ranked], "scores": scores, "titles": ["X"]}
        for reply in (valid, None, dict(valid, titles=[]), dict(valid, scores=scores[:-1])):
            rows = [({"path": str(i), "title": "", "description": "X" if i % 2 else "", "score": i},
                     text.encode().decode()) for i in range(8)]
            with (patch.object(search, "_legacy_search_rows", return_value=rows),
                  patch.object(search.NativeProbe, "available", return_value=True),
                  patch.object(search.NativeProbe, "request", return_value={"selected": reply}) as probe,
                  patch.object(search, "_python_offline_fields", wraps=search._python_offline_fields) as extract):
                result = search._legacy_search_docs(Path("."), ["x"], [], [], {}, -1)
            self.assertEqual([(r["path"], r["title"], r["score"]) for r in result],
                             [(str(i), "X", scores[i]) for i in ranked])
            self.assertEqual(extract.call_count, 0 if reply is valid else 8)
            probe.assert_called_once()
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), search._OFFLINE_BATCH_CHARS)
            query = payload["deferred"]
            self.assertEqual(query["document_pool"], [{"markdown": text, "description": ""}])
            self.assertEqual(query["field_pool"], ["", "x"])
            self.assertEqual(query["fields"], [(i, {"document": 0, "description": i % 2}) for i in range(8)])

    def test_shared_markdown_still_charges_row_overhead_and_declines_empty_terms(self):
        import workflow_search as search

        text = "# X\n#### " + "y" * 1000
        for remaining, terms, expanded, expected in (
                (33, ["x"], [], True), (32, ["x"], [], False),
                (33, [""], [], False), (33, ["x"], [""], False)):
            rows = [({"path": "a", "title": "", "description": "", "score": 0}, text),
                    ({"path": "b", "title": "", "description": "X", "score": 0}, text)]
            deferred = {}
            with (patch.object(search, "_OFFLINE_BATCH_CHARS", len(text) + 32 + remaining),
                  patch.object(search.NativeProbe, "available", return_value=True),
                  patch.object(search.NativeProbe, "request", return_value=None),
                  patch.object(search, "_python_offline_fields", wraps=search._python_offline_fields) as extract):
                list(search._scored_offline_rows(rows, terms, expanded, deferred))
            self.assertEqual(extract.call_count, int(not expected))
            self.assertEqual(1 in deferred, expected)

    def test_declined_markdown_respects_remaining_rank_budget(self):
        import workflow_search as search

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            paths = [(name, root / name) for name in ("a.md", "b.md", "c.md")]
            for name, path in paths:
                path.write_text("# X\n#### " + "y" * (128 * 1024) + name)
            stack.enter_context(patch.object(search, "_searchable_markdown_paths", return_value=paths))
            stack.enter_context(patch.object(search, "_parse_index_descriptions", return_value={}))
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            probe = stack.enter_context(patch.object(search.NativeProbe, "request",
                                                      side_effect=[{"scored": [None] * 3}, None]))
            rows = search._legacy_search_docs(root, ["x"], [], [], {}, 3)
            self.assertEqual([(r["path"], r["score"]) for r in rows], [(n, 6) for n, _ in paths])
            fields = probe.call_args.args[2]["deferred"]["fields"]
            self.assertEqual([i for i, row in fields if isinstance(row, dict)], [0])

    def test_contiguous_body_uses_only_the_remaining_rank_budget(self):
        import workflow_search as search

        text = "# X\n" + "y" * (128 * 1024)
        rows = [({"path": str(i), "description": "", "score": 0}, text) for i in range(3)]
        deferred = {}
        self.assertEqual(len(list(search._scored_offline_rows(rows, [], [], deferred))), 3)
        self.assertEqual(deferred[0], text)
        for i in (1, 2):
            self.assertEqual(deferred[i], {"segments": ["# X\n" + "y" * 2000]})
        self.assertIsNone(search._rank_markdown(text, 2000))
        self.assertIsNone(search._rank_markdown("## " + text, 2000))
        self.assertIsNone(search._rank_markdown("## " + "x" * 3000, 3000))

    def test_oversized_plain_runs_preserve_frontmatter_and_late_headers_at_selection(self):
        import workflow_search as search

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            paths = [(name, root / name) for name in ("a.md", "b.md", "c.md")]
            long_run = "한" * (search._OFFLINE_BATCH_CHARS + 1)
            texts = [
                "---\n" + long_run + "\n# X\n\u001c---\u2003\n\n" + long_run + "\n# Late\n## X",
                "X" + long_run + "\n## X\n# B\n# X",
                "---\n" + long_run + "\n# X",
            ]
            for (_, path), source in zip(paths, texts):
                path.write_text(source, encoding="utf-8")
            stack.enter_context(patch.object(search, "_searchable_markdown_paths", return_value=paths))
            stack.enter_context(patch.object(search, "_parse_index_descriptions", return_value={}))
            args = (root, ["x"], [], [], {"c.md": 1}, 3)
            with patch.object(search.NativeProbe, "available", return_value=False):
                expected = search._legacy_search_docs(*args)
            self.assertEqual([(r["title"], r["score"]) for r in expected], [("B", 6), ("Late", 4), ("", 1)])
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            valid = {"ranked": [[1, []], [0, []], [2, []]], "scores": [4, 6, 1], "titles": ["Late", "B", ""]}
            for reply in (valid, None, {**valid, "titles": ["partial"]}):
                with patch.object(search.NativeProbe, "request", side_effect=[
                    {"scored": [None] * 3}, {"selected": reply},
                ]) as probe, patch.object(search, "_python_offline_fields", wraps=search._python_offline_fields) as recover:
                    self.assertEqual(search._legacy_search_docs(*args), expected)
                self.assertEqual(recover.call_count, 0 if reply is valid else 3)
                self.assertEqual([call.args[1] for call in probe.call_args_list],
                                 ["extract-offline-files", "select-offline"])
                payload = probe.call_args.args[2]
                self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                for i, row in payload["deferred"]["fields"]:
                    restored = "\n".join(row["markdown"]["segments"])
                    self.assertEqual(search._python_offline_fields(restored), search._python_offline_fields(texts[i]))

    def test_declined_text_batch_moves_extraction_and_scoring_into_selection(self):
        import workflow_search as search

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            paths = [(name, root / name) for name in ("a.md", "missing.md", "b.md")]
            paths[0][1].write_bytes(b"# One\r\nprivate\xff")
            paths[2][1].write_text("---\n# One\n---\n# 한\n## One\nprivate", encoding="utf-8")
            stack.enter_context(patch.object(search, "_searchable_markdown_paths", return_value=paths))
            stack.enter_context(patch.object(search, "_parse_index_descriptions", return_value={"a.md": "One"}))
            args = (root, ["one"], ["private"], [], {"a.md": -3}, -1)
            with patch.object(search.NativeProbe, "available", return_value=False):
                expected = search._legacy_search_docs(*args)
            self.assertEqual([(r["title"], r["score"]) for r in expected], [("One", 12)])
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            valid = {"ranked": [[0, []]], "titles": ["One", "한"], "scores": [12, 5]}
            for extracted in (None, {"scored": [["stale", 99], None]}, {"fields": []}):
                for reply in (valid, None, dict(valid, titles=["stale"]), dict(valid, scores=[True, 5])):
                    def respond(_, operation, payload):
                        if operation == "extract-offline":
                            return extracted
                        if operation == "select-offline":
                            return {"selected": reply}

                    with (patch.object(search.NativeProbe, "request", side_effect=respond) as probe,
                          patch.object(search, "_python_offline_fields", wraps=search._python_offline_fields) as parse,
                          patch.object(search, "_offline_field_score", wraps=search._offline_field_score) as score):
                        self.assertEqual(search._legacy_search_docs(*args), expected)
                    self.assertEqual([call.args[1] for call in probe.call_args_list],
                                     ["extract-offline-files", "extract-offline", "select-offline"])
                    rank = probe.call_args.args[2]
                    self.assertEqual(rank["ordered_scores"], [-3, 0])
                    self.assertEqual(rank["deferred"]["fields"], [
                        (0, {"description": "One", "markdown": "# One\nprivate"}),
                        (1, {"description": "", "markdown": "---\n# One\n---\n# 한\n## One\nprivate"}),
                    ])
                    self.assertEqual((parse.call_count, score.call_count), (0, 0) if reply is valid else (2, 2))

    def test_python_read_text_scores_in_place_without_replaying_the_batch(self):
        import workflow_search as search

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            paths = [(name, root / name) for name in ("a.md", "missing.md", "b.md")]
            paths[0][1].write_bytes(b"# One\r\nprivate\xff")
            paths[2][1].write_text("# Σ\nprivate", encoding="utf-8")
            stack.enter_context(patch.object(search, "_searchable_markdown_paths", return_value=paths))
            stack.enter_context(patch.object(search, "_parse_index_descriptions", return_value={"a.md": "One"}))
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            args = (["one"], ["private"], [], {"a.md": -3}, 8)
            fields = [["One", "", "private"], ["Σ", "", "private"]]
            compact = {"scored": [["One", 12], ["Σ", 1]]}
            mixed = {"scored": [["Native", 50], fields[1]]}
            for base in (root, Path("relative")):
                for reply in (
                    compact, mixed, {"scored": [["Bad", 42], None]}, {"scored": [["Bad", True], fields[1]]},
                    {"scored": [["Bad", 42]], "consumed": 1}, {"fields": fields},
                    {"scored": [["Bad", 42], fields[1]], "extra": 1}, None,
                ):
                    calls = []

                    def probe(_, op, payload):
                        calls.append(op)
                        if op == "extract-offline":
                            self.assertEqual(payload["texts"], ["# One\nprivate", "# Σ\nprivate"])
                            self.assertEqual(payload["scoring"], {
                                "partial_fields": True,
                                "unicode_version": unicodedata.unidata_version,
                                "raw": [["one"], 2], "expanded": [["private"], 1],
                                "metadata": [["One", -3], ["", 0]],
                            })
                            return reply

                    with self.subTest(base=base, reply=reply), patch.object(search.NativeProbe, "request", side_effect=probe):
                        rows = search._legacy_search_docs(base, *args)
                        first = ("Native", 50) if reply is mixed else ("One", 12)
                        self.assertEqual([(row["title"], row["score"]) for row in rows], [first, ("Σ", 1)])
                        prefix = ["extract-offline-files"] if base.is_absolute() else []
                        if reply is compact:
                            self.assertEqual(calls, prefix + ["extract-offline", "select-offline"])

    def test_file_score_prefix_consumes_only_confirmed_paths_and_rebuilds_metadata(self):
        import workflow_search as search

        root = Path("/fixture")
        paths = [(name, root / name) for name in ("a.md", "b.md", "c.md", "d.md")]
        calls = []

        def reply(_, operation, payload):
            if operation == "select-offline":
                return None
            self.assertEqual(operation, "extract-offline-files")
            self.assertIs(payload.get("allow_prefix"), True)
            calls.append((payload["paths"], payload["scoring"]["metadata"]))
            if len(calls) == 1:
                return {"scored": [["A", 1]], "consumed": 1}
            return {"scored": [["B", 8], ["C", 7], ["D", 8]]}

        with patch.object(search, "_searchable_markdown_paths", return_value=paths), \
                patch.object(search, "_OFFLINE_READ_DOCS", 3), \
                patch.object(search, "_parse_index_descriptions", return_value={"c.md": "third"}), \
                patch.object(search.NativeProbe, "available", return_value=True), \
                patch.object(search.NativeProbe, "request", side_effect=reply):
            rows = search._legacy_search_docs(root, [], [], [], {"b.md": 8, "d.md": 8}, -1)
        self.assertEqual([row["title"] for row in rows], ["B", "D", "C"])
        self.assertEqual(calls, [
            (["a.md", "b.md", "c.md"], [["", 0], ["", 8], ["third", 0]]),
            (["b.md", "c.md", "d.md"], [["", 8], ["third", 0], ["", 8]]),
        ])

    def test_mixed_decode_prefix_only_reopens_declined_rows(self):
        import workflow_search as search

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            paths = [(name, root / name) for name in ("a.md", "b.md", "link.md", "c.md", "d.md")]
            for (_, path), content in zip(paths, (b"# X\r\n## X", b"# B\r\nx\xff", None, b"# Y\rx", b"# X")):
                if content is not None:
                    path.write_bytes(content)
            (root / "link.md").symlink_to("a.md")
            stack.enter_context(patch.object(search, "_searchable_markdown_paths", return_value=paths))
            stack.enter_context(patch.object(search, "_parse_index_descriptions", return_value={}))
            boosts = {name: i for i, (name, _) in enumerate(paths, 1)}
            args = (root, ["x"], [], [], boosts, 8)
            with patch.object(search.NativeProbe, "available", return_value=False):
                expected = search._legacy_search_docs(*args)
            calls = []

            def respond(_, operation, data):
                if operation == "select-offline":
                    return None
                self.assertEqual(operation, "extract-offline-files")
                calls.append(data["paths"])
                if len(calls) == 1:
                    return {"scored": [["X", 11], None, None, ["Y", 6]], "consumed": 4}
                self.assertEqual(data["scoring"]["metadata"], [["", 5]])
                return {"scored": [["X", 11]]}

            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            stack.enter_context(patch.object(search.NativeProbe, "request", side_effect=respond))
            read = stack.enter_context(patch.object(Path, "read_text", autospec=True, side_effect=Path.read_text))
            self.assertEqual(search._legacy_search_docs(*args), expected)
            self.assertEqual(calls, [list(boosts), ["d.md"]])
            self.assertEqual([call.args[0].name for call in read.call_args_list], ["b.md", "link.md"])

    def test_invalid_progress_reverts_only_the_unconsumed_suffix(self):
        import workflow_search as search

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            paths = [(name, root / name) for name in ("a.md", "b.md", "c.md")]
            paths[1][1].write_bytes(b"# B\r\nmatch\xff")
            paths[2][1].write_text("# C\nmatch", encoding="utf-8")
            stack.enter_context(patch.object(search, "_searchable_markdown_paths", return_value=paths))
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            for consumed, rows in ((0, []), (True, [["X", 99]]), (2, [["X", 99]]),
                                   (-1, []), (3, [[1], [2], [3]]), (1, [[1, 2]])):
                with self.subTest(consumed=consumed), patch.object(
                    search.NativeProbe, "request", side_effect=[
                        {"scored": [["A", 9]], "consumed": 1},
                        {"scored": rows, "consumed": consumed}, None, None, None,
                    ],
                ):
                    result = search._legacy_search_docs(root, ["match"], [], [], {}, 8)
                    self.assertEqual([(r["title"], r["score"]) for r in result], [("A", 9), ("B", 2), ("C", 2)])

    def test_offline_query_scores_files_without_resending_document_text(self):
        import workflow_search as search
        from workflow_wikimap import WikimapSearchResult

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            paths = [(name, root / name) for name in ("a.md", "b.md", "c.md")]
            paths[0][1].write_text("# One\nprivate", encoding="utf-8")
            paths[1][1].write_bytes(b"# One\r\nprivate\xff")
            paths[2][1].write_text("# Σ\nprivate", encoding="utf-8")
            stack.enter_context(patch.object(search, "_searchable_markdown_paths", return_value=paths))
            stack.enter_context(patch.object(search, "_parse_index_descriptions", return_value={"a.md": "One"}))
            stack.enter_context(patch.object(search, "query_groups", return_value=(
                ["one"], ["private"], [], [(-3, {"a.md"})],
            )))
            stack.enter_context(patch.object(search, "infer_concerns_from_request", return_value=[]))
            unavailable = WikimapSearchResult(results=[], error="offline")
            stack.enter_context(patch.object(search, "search_wikimap", return_value=unavailable))
            with patch.object(search.NativeProbe, "available", return_value=False):
                expected = search.search_docs_outcome(root, "one")
            self.assertEqual([row["score"] for row in expected.results], [12, 7, 1])
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            complete = {"scored": [["One", 15], ["One", 7], ["Σ", 1]]}
            for reply in (
                complete,
                {"scored": [None, ["One", 7], ["Σ", "", "private"]]},
                {"scored": [["One", 15], None, ["Σ", "", "private"]]},
                {"fields": [["One", "", "private"], None, ["Σ", "", "private"]]},
                {"scored": [["Bad", 55], ["Bad", False], None]},
                {"scored": [["Bad", 55]]},
                {"scored": [[False, 55], None, None]},
                {"scored": [None, None, None], "fields": []},
                None,
            ):
                with self.subTest(reply=reply), patch.object(
                    search.NativeProbe, "request",
                    side_effect=lambda _, op, data: reply if op == "extract-offline-files" else None,
                ) as probe:
                    self.assertEqual(search.search_docs_outcome(root, "one"), expected)
                    payload = probe.call_args_list[0].args[2]
                    self.assertEqual(payload["scoring"], {
                        "partial_fields": True,
                        "unicode_version": unicodedata.unidata_version,
                        "raw": [["one"], 2], "expanded": [["private"], 1],
                        "metadata": [["One", 0], ["", 0], ["", 0]],
                    })
                    if reply is complete:
                        self.assertEqual([call.args[1] for call in probe.call_args_list],
                                         ["extract-offline-files", "select-offline"])
            with patch.object(search.NativeProbe, "request", side_effect=[
                {"scored": [["Accepted", 40], None, ["Σ", "", "private"]]}, None, None,
            ]):
                first = search.search_docs_outcome(root, "one").results[0]
                self.assertEqual((first["title"], first["score"]), ("Accepted", 37))

    def test_candidate_order_and_invalid_replies(self):
        import workflow_search as search

        root = Path("/fixture")
        paths = [root / name for name in ("한.md", "skip.md", "a.md", "scripts/a.md", "x/.wikimap/b.md", "../escape.md")]
        for order in ([2, 0], [0, 2], [2, False], [2, 2, 0], [1], [9], [2, 3, 0], [4], [5], None):
            with patch.object(search, "iter_project_files", return_value=paths), \
                    patch.object(search, "git_ignored", return_value={"skip.md"}), \
                    patch.object(search.NativeProbe, "available", return_value=True), \
                    patch.object(search.NativeProbe, "request", return_value={"order": order}) as probe:
                self.assertEqual(search._searchable_markdown_paths(root),
                                 [("a.md", paths[2]), ("한.md", paths[0])])
                self.assertEqual(probe.call_args.args[1], "offline-candidates")
                payload = probe.call_args.args[2]
                self.assertNotIn("paths", payload)
                self.assertIn("scripts/a.md", payload["raw_paths"])
                self.assertIn("..", payload["pruned"])

    def test_large_candidate_scan_preserves_order_and_exclusions_without_full_path_replay(self):
        import workflow_search as search

        root = Path("/fixture")
        prefix = "검증/" * 24
        names = [f"{prefix}{i:04}.md" for i in reversed(range(4096))]
        names += [names[1], "scripts/a.md", "../a.md", "x/.wikimap/b.md", "a.md", "a/b.md"]
        ignored = set(names[::7])
        paths = [root / name for name in names]
        self.assertGreater(len(json.dumps(names)), 1024 * 1024)
        with ExitStack() as stack:
            stack.enter_context(patch.object(search, "iter_project_files", return_value=paths))
            stack.enter_context(patch.object(search, "git_ignored", return_value=ignored))
            with patch.object(search.NativeProbe, "available", return_value=False):
                expected = search._searchable_markdown_paths(root)
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            order = sorted((i for i, name in enumerate(names)
                            if name not in ignored and not search._is_excluded_search_doc(name)),
                           key=names.__getitem__)
            for reply in ({"order": order}, None, {"order": order[1:]}, {"order": order[::-1]}):
                with patch.object(search.NativeProbe, "request", return_value=reply) as probe:
                    self.assertEqual(search._searchable_markdown_paths(root), expected)
                    probe.assert_called_once()
                    data = probe.call_args.args[2]
                    self.assertLess(len(json.dumps(data)), 1024 * 1024)
                    self.assertNotIn("raw_paths", data)
                    directories = data["directories"]
                    self.assertEqual([directories[i] + name for i, name in data["entries"]], names)
                    self.assertEqual({directories[i] + name for i, name in data["ignored_entries"]}, ignored)

    def test_shared_filenames_keep_ignored_pairs_and_full_path_order(self):
        import workflow_search as search

        root = Path("/fixture")
        leaves = ["작업안내" * 12 + str(i) + ".md" for i in range(16)]
        names = [f"d{d}/{leaf}" for d in reversed(range(256)) for leaf in leaves]
        names.extend([names[0], names[1], "scripts/a.md", "../a.md", "d1/.wikimap/a.md",
                      "a/b.md", "a/b/c.md", "a/b~.md", "a.md"])
        ignored = set(names[::5]) | {"other/skip.md"}
        paths = [root / name for name in names]
        self.assertGreater(len(json.dumps([name.split("/")[-1] for name in names])), 1024 * 1024)
        order = sorted((i for i, name in enumerate(names)
                        if name not in ignored and not search._is_excluded_search_doc(name)),
                       key=names.__getitem__)
        expected = [(names[i], paths[i]) for i in order]
        with ExitStack() as stack:
            stack.enter_context(patch.object(search, "iter_project_files", return_value=paths))
            stack.enter_context(patch.object(search, "git_ignored", return_value=ignored))
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            for reply in ({"order": order}, None, {"order": order[::-1]},
                          {"order": order + [0]}, {"order": order[:-1] + [False]}):
                with (patch.object(search.NativeProbe, "request", return_value=reply) as probe,
                      patch.object(search, "_is_excluded_search_doc",
                                   wraps=search._is_excluded_search_doc) as local):
                    self.assertEqual(search._searchable_markdown_paths(root), expected)
                self.assertEqual(local.called, reply is None or reply["order"] is not order)
                probe.assert_called_once()
                data = probe.call_args.args[2]
                self.assertLess(len(json.dumps(data)), 1024 * 1024)
                dirs, files = data["directories"], data["filenames"]
                self.assertEqual(len(files), len(set(files)))
                self.assertEqual([dirs[i] + files[j] for i, j in data["entries"]], names)
                self.assertEqual({dirs[i] + files[j] for i, j in data["ignored_entries"]}, ignored)

    def test_candidate_directory_runs_keep_duplicates_and_filter_only_exact_pairs(self):
        import workflow_search as search

        root = Path("/fixture")
        names = [f"d{d}/문서_{i}.md" for d in reversed(range(1400)) for i in range(64)]
        names += [names[1], "scripts/a.md", "pkg/.wikimap/b.md", "a/b.md", "a/b/c.md", "a/b~.md"]
        ignored = set(names[::5]) | {"unseen/other.md"}
        paths = [root / name for name in names]
        order = sorted((i for i, name in enumerate(names)
                        if name not in ignored and not search._is_excluded_search_doc(name)),
                       key=names.__getitem__)
        expected = [(names[i], paths[i]) for i in order]
        with ExitStack() as stack:
            stack.enter_context(patch.object(search, "iter_project_files", return_value=paths))
            stack.enter_context(patch.object(search, "git_ignored", return_value=ignored))
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            original = search._is_excluded_search_doc
            for reply in (order, None, order[::-1], order[:-1] + [0]):
                def local(name):
                    if reply is order:
                        raise AssertionError("candidate replay")
                    return original(name)

                with (patch.object(search, "_is_excluded_search_doc", local),
                      patch.object(search.NativeProbe, "request", return_value={"order": reply}) as probe):
                    self.assertEqual(search._searchable_markdown_paths(root), expected)
                probe.assert_called_once()
                data = probe.call_args.args[2]
                self.assertLess(len(json.dumps(data)), 1024 * 1024)
                self.assertNotIn("entries", data)
                dirs, files = data["directories"], data["filenames"]
                actual = [dirs[d] + files[f] for d, group in data["entry_groups"] for f in group]
                excluded = {dirs[d] + files[f] for d, group in data["ignored_groups"] for f in group}
                self.assertEqual(actual, names)
                self.assertEqual(excluded, ignored)

    def test_ascii_score_transport_and_declined_batch(self):
        import workflow_search as search

        expected = -1 + 7 * search.RAW_TERM_WEIGHT + 2 * search.EXPANDED_TERM_WEIGHT
        for reply in (None, {"scores": [False]}, {"scores": [expected]}):
            with patch.object(search.NativeProbe, "request", return_value=reply) as probe:
                batch = [({"score": -1}, ("ABC", "한ABC", "İ", "漢あア한XYZ"))]
                rows = list(search._score_offline_batch(batch, ["abc"], ["i"], True))
                self.assertEqual(rows, [{"score": expected}])
                self.assertEqual(probe.call_args.args[2]["rows"][0][1],
                                 [{"raw": field} for field in batch[0][1]])

    def test_unicode_scoring_uses_whole_field_context_and_recovers_on_decline(self):
        import workflow_search as search

        fields = ("ΟΣ", "ΟΣΑ", "ΌΣ́", "𐐀 İ")
        for reply in (None, {"scores": [False]}, {"scores": [15]}):
            with self.subTest(reply=reply), patch.object(
                search.NativeProbe, "request", return_value=reply,
            ) as probe:
                rows = list(search._score_offline_batch(
                    [({"score": -3}, fields)], ["ος", "οσ"], ["ός́", "𐐨", "i̇"], True,
                ))
                self.assertEqual(rows, [{"score": 15}])
                self.assertEqual(probe.call_args.args[2]["unicode_version"], unicodedata.unidata_version)

    def test_latin_score_declined(self):
        import workflow_search as search

        with patch.object(search.NativeProbe, "request", return_value=None) as probe:
            batch = [({"score": 0}, ("É한ß", "", "", ""))]
            rows = list(search._score_offline_batch(batch, ["é"], [], True))
            self.assertEqual(rows, [{"score": 4 * search.RAW_TERM_WEIGHT}])
            self.assertEqual(probe.call_args.args[2]["rows"][0][1][0], {"raw": "É한ß"})

    def test_score_batch_replays_only_declined_columns_or_recovers_all_on_invalid_mask(self):
        import workflow_search as search

        fields = ("X", "ΟΣ", "ΟΣΑ", "x")
        other = ("", "X", "", "")
        partial = {"score": 9, "pending": [False, True, True, False]}
        invalid = [dict(partial, pending=mask) for mask in (
            None, [False] * 4, [False, 1, True, False], [True], [True] * 5, [True, False, True, False],
        )]
        invalid.extend([dict(partial, score=True), dict(partial, extra=0)])
        for scores, expected in (
            ([partial], [("", "ΟΣ", "ΟΣΑ", "")]),
            ([partial, 6], [("", "ΟΣ", "ΟΣΑ", "")]),
            ([None, 6], [fields]),
            *[([partial, bad], [fields, other]) for bad in invalid],
        ):
            batch = [({"score": -1}, fields), ({"score": 0}, other)][:len(scores)]
            with self.subTest(scores=scores), patch.object(
                search.NativeProbe, "request", return_value={"scores": scores},
            ) as probe, patch.object(search, "_offline_field_score", wraps=search._offline_field_score) as local:
                result = list(search._score_offline_batch(batch, ["x", "ος"], ["οσ"], True))
            self.assertEqual([row["score"] for row in result], [17, 6][:len(scores)])
            self.assertEqual([call.args[0] for call in local.call_args_list], expected)
            probe.assert_called_once()
            self.assertIs(probe.call_args.args[2]["partial_fields"], True)

        with patch.object(search.NativeProbe, "request", return_value={"scores": [partial]}):
            result = list(search._score_offline_batch([({"score": -1}, fields)], [""], [], True))
            self.assertEqual(result, [{"score": 19}])

    def test_mixed_batch_keeps_native_neighbors_and_ranks_recovered_scores(self):
        import workflow_search as search

        def rows():
            return [
                ({"path": "z.md", "score": -1}, ("X", "", "", "")),
                ({"path": "b.md", "score": 1}, ("", "ΟΣ", "", "")),
                ({"path": "a.md", "score": 5}, ("", "", "", "X")),
                ({"path": "zero.md", "score": 0}, ("", "", "", "")),
            ]

        for scores, rescored in (
            ([7, None, 7, 0], 1), ([7, 7, 7, 0], 0),
            ([99, None, 7, False], 4), ([99, None], 4), (None, 4),
        ):
            def probe(_, operation, payload):
                if operation == "score-offline":
                    self.assertIs(payload.get("allow_partial"), True)
                    return {"scores": scores} if scores is not None else None
                self.assertEqual(operation, "select-offline")
                self.assertEqual(payload["rows"], [("z.md", 7), ("b.md", 7), ("a.md", 7), ("zero.md", 0)])
                return None

            with self.subTest(scores=scores), patch.object(
                search, "_legacy_search_rows", return_value=rows(),
            ), patch.object(search.NativeProbe, "available", return_value=True), patch.object(
                search.NativeProbe, "request", side_effect=probe,
            ) as request, patch.object(search, "_score_terms", wraps=search._score_terms) as fallback:
                result = search._legacy_search_docs(Path("."), ["x", "ος"], [], [], {}, 2)
                self.assertEqual([item["path"] for item in result], ["a.md", "b.md"])
                self.assertEqual(fallback.call_count, 2 * rescored)
                self.assertEqual(request.call_count, 2)

    def test_interleaved_fields_are_scored_at_selection_or_recovered_once(self):
        import workflow_search as search

        def rows(*_):
            for name, boost, fields in (
                ("a", -2, ("", "ΟΣ", "", "X")), ("b", 6, None),
                ("c", 0, ("", "", "X", "X")), ("d", -1, None),
                ("e", -8, ("X", "", "", "")),
            ):
                yield {"path": name, "score": boost}, fields

        ranked = [[0, []], [1, []], [2, []]]
        valid = {"ranked": ranked, "scores": [6, 6, 0]}
        for reply in (valid, None, ranked, {**valid, "scores": [99, 99, True]},
                      {**valid, "scores": [99]}, {"ranked": [[8, []]], "scores": [99, 99, 99]}):
            with self.subTest(reply=reply), ExitStack() as stack:
                stack.enter_context(patch.object(search, "_legacy_search_rows", side_effect=rows))
                stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
                probe = stack.enter_context(patch.object(search.NativeProbe, "request",
                                                         return_value={"selected": reply}))
                fallback = stack.enter_context(patch.object(search, "_score_terms", wraps=search._score_terms))
                result = search._legacy_search_docs(Path("."), ["ος", "x"], [], [], {}, 3)
                self.assertEqual([(r["path"], r["score"]) for r in result], [("a", 6), ("b", 6), ("c", 6)])
                self.assertEqual(fallback.call_count, 0 if reply is valid else 6)
                probe.assert_called_once()
                _, op, payload = probe.call_args.args
                self.assertEqual(op, "select-offline")
                self.assertEqual(payload["ordered_scores"], [-2, 6, 0, -1, -8])
                self.assertEqual(payload["deferred"]["fields"], [
                    (0, ["", "ος", "", "x"]), (2, ["", "", "x", "x"]), (4, ["x", "", "", ""]),
                ])

    def test_interrupted_rows_over_budget_recover_without_losing_positions(self):
        import workflow_search as search

        rows = [({"path": str(i), "score": 1}, None if i % 2 else ("", "X", "", "")) for i in range(4)]
        with patch.object(search, "_legacy_search_rows", return_value=rows), patch.object(
            search, "_OFFLINE_BATCH_CHARS", 33,
        ), patch.object(search.NativeProbe, "available", return_value=True), patch.object(
            search.NativeProbe, "request", return_value=None,
        ) as probe:
            result = search._legacy_search_docs(Path("."), ["x"], [], [], {}, -1)
            self.assertEqual([(r["path"], r["score"]) for r in result], [("0", 7), ("2", 7), ("1", 1)])
            payload = probe.call_args.args[2]
            self.assertEqual(payload["deferred"]["fields"], [(0, ["", "x", "", ""])])
            self.assertEqual(payload["ordered_scores"], [1, 1, 7, 1])

    def test_mixed_unicode_documents_keep_distinct_boosts_and_atomic_titles(self):
        import workflow_search as search

        body = "한😀" * 950
        fields = ("", "ΟΣ", "İ", body)
        document = "# X\n" + body
        other = "# Other\n" + body
        valid = {"scores": [9, 10, 11, 18] + [9] * 79, "titles": ["X", "Other"],
                 "ranked": [[3, []], [2, []], [1, []], [0, []]]}
        for reply in (valid, None, {**valid, "titles": ["partial"]},
                      {**valid, "titles": ["bad", "bad"], "scores": [False] + [99] * 82}):
            rows = [({"path": f"{i:03}.md", "score": -1, "title": "ΟΣ"}, fields) for i in range(80)]
            inputs = [(2, "", document), (3, "", document), (8, "X", other)]
            rows[1:1] = [({"path": f"000{n}.md", "score": boost, "title": "", "description": desc}, source)
                         for n, (boost, desc, source) in enumerate(inputs)]
            with self.subTest(reply=reply), patch.object(search, "_legacy_search_rows", return_value=rows), \
                    patch.object(search.NativeProbe, "available", return_value=True), \
                    patch.object(search.NativeProbe, "request", return_value={"selected": reply}) as probe, \
                    patch.object(search, "_offline_field_score", wraps=search._offline_field_score) as fallback:
                result = search._legacy_search_docs(Path("."), ["ος", "😀", "x"], ["i̇"], [], {}, 4)
            self.assertEqual([(r["title"], r["score"]) for r in result],
                             [("Other", 18), ("X", 11), ("X", 10), ("ΟΣ", 9)])
            self.assertEqual(fallback.call_count, 0 if reply is valid else len(rows))
            probe.assert_called_once()
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), 1024 * 1024)
            query = payload["deferred"]
            self.assertEqual(query["field_pool"], ["", "ος", "i̇", body])
            self.assertEqual(query["document_pool"], [
                {"markdown": document, "description": ""}, {"markdown": other, "description": "X"},
            ])
            self.assertEqual(query["fields"][1:4], [(1, {"document": 0}), (2, {"document": 0}),
                                                    (3, {"document": 1})])

    def test_distinct_unicode_fields_preserve_phrase_boundaries_after_pool_overflow(self):
        import workflow_search as search

        body = " 한😀😀😀 " * 300
        fields = [("", "ΟΣ", "", f"{i}{body}  END ") for i in range(80)]
        self.assertLess(sum(sum(map(len, row)) + 32 for row in fields), search._OFFLINE_BATCH_CHARS)
        self.assertGreater(len(json.dumps([row[3] for row in fields])), 1024 * 1024)
        for deferred in (False, True):
            for mode in ("ok", "declined", "invalid"):
                rows = [({"path": f"{i:03}", "score": -1}, row) for i, row in enumerate(fields)]
                if deferred:
                    rows.append(({"path": "last", "score": 0}, None))
                calls = []

                def probe(_, operation, payload):
                    calls.append(operation)
                    if operation == "select-offline" and not deferred:
                        return None
                    self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                    query = payload["deferred"] if deferred else payload
                    words = query["field_words"]
                    table = [" ".join(words[i] for i in parts) for parts in query["field_pool"]]
                    restored = [[table[i] for i in refs] for _, refs in query["fields" if deferred else "rows"]]
                    self.assertEqual(restored, [[s.lower() for s in row] for row in fields])
                    if mode == "declined":
                        return None
                    scores = [8] * 80 if mode == "ok" else [99] * 79 + [True]
                    if deferred:
                        return {"selected": {"ranked": [[0, []]], "scores": scores}}
                    return {"scores": scores}

                with self.subTest(mode=mode, deferred=deferred), ExitStack() as stack:
                    stack.enter_context(patch.object(search, "_legacy_search_rows", return_value=rows))
                    stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
                    stack.enter_context(patch.object(search.NativeProbe, "request", side_effect=probe))
                    local = stack.enter_context(patch.object(search, "_offline_field_score",
                                                           wraps=search._offline_field_score))
                    result = search._legacy_search_docs(Path("."), ["ος", "😀  한"], ["😀   end "], [], {}, 1)
                    self.assertEqual([(r["path"], r["score"]) for r in result], [("000", 8)])
                    self.assertEqual(local.call_count, 0 if mode == "ok" else 80)
                    self.assertEqual(calls, ["select-offline"] if deferred else ["score-offline", "select-offline"])

    def test_escaped_unicode_fields_share_one_pool_in_scoring_and_deferred_ranking(self):
        import workflow_search as search

        body = "한😀" * 950
        fields = ("", "ΟΣ", "İ", body)
        self.assertGreater(len(json.dumps([fields] * 80)), 1024 * 1024)
        self.assertLess(80 * (sum(map(len, fields)) + 32), search._OFFLINE_BATCH_CHARS)
        for deferred in (False, True):
            for mode in ("ok", "declined", "invalid"):
                rows = [({"path": f"{i:03}.md", "score": -1}, fields) for i in range(80)]
                if deferred:
                    rows.insert(1, ({"path": "000b.md", "score": 9}, None))
                calls = []

                def request(_, op, data):
                    calls.append(op)
                    if op == "select-offline" and not deferred:
                        return None
                    self.assertLess(len(json.dumps(data)), 30000)
                    query = data["deferred"] if deferred else data
                    table = query["field_pool"]
                    self.assertEqual(table, ["", "ος", "i̇", body])
                    indexed = query["fields" if deferred else "rows"]
                    self.assertEqual([i for i, _ in indexed],
                                     [0, *range(2, 81)] if deferred else [-1] * 80)
                    self.assertTrue(all(ids == [0, 1, 2, 3] for _, ids in indexed))
                    if mode == "declined":
                        return None
                    scores = [9] * 80 if mode == "ok" else [99] * 79 + [True]
                    if deferred:
                        return {"selected": {"scores": scores, "ranked": [[0, []], [1, []]]}}
                    return {"scores": scores}

                with self.subTest(deferred=deferred, mode=mode), ExitStack() as stack:
                    stack.enter_context(patch.object(search, "_legacy_search_rows", return_value=rows))
                    stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
                    stack.enter_context(patch.object(search.NativeProbe, "request", side_effect=request))
                    fallback = stack.enter_context(patch.object(
                        search, "_offline_field_score", wraps=search._offline_field_score))
                    actual = search._legacy_search_docs(Path("."), ["ος", "😀"], ["i̇"], [], {}, 2)
                    self.assertEqual([(r["path"], r["score"]) for r in actual],
                                     [("000.md", 9), ("000b.md" if deferred else "001.md", 9)])
                    self.assertEqual(fallback.call_count, 0 if mode == "ok" else 80)
                    self.assertEqual(calls, (["select-offline"] if deferred else ["score-offline", "select-offline"]))

    def test_sorted_long_paths_fit_one_selection_with_duplicate_facets(self):
        import workflow_search as search

        prefix = "검증/" * 24
        rows = [
            {"path": f"{prefix}{i // 2:04}.md", "score": 1, "ordinal": i}
            for i in range(4096)
        ]
        rows[-1]["score"] = 3
        legacy = [(row["path"], row["score"]) for row in rows]
        self.assertGreater(len(json.dumps(legacy)), 1024 * 1024)
        with ExitStack() as stack:
            stack.enter_context(patch.object(search, "_scored_offline_rows", return_value=rows))
            stack.enter_context(patch.object(search, "facet_docs", return_value={rows[0]["path"], "missing.md"}))
            stack.enter_context(patch.dict(search.CONCERNS, {"tag": [rows[-1]["path"]] * 2}))
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            selected = [[i, ["tag", "tag"]] for i in (4095, 0, 1)]
            for reply in ({"selected": selected}, None, {"selected": [[4096, []]]}):
                with self.subTest(reply=reply), patch.object(
                    search.NativeProbe, "request", return_value=reply,
                ) as request:
                    result = search._legacy_search_docs(Path("."), [], [], ["tag", "tag"], {}, 3)
                    self.assertEqual([[r["ordinal"], r["matched_facets"]] for r in result], selected)
                    request.assert_called_once()
                    payload = request.call_args.args[2]
                    self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                    self.assertNotIn("rows", payload)
                    self.assertEqual(payload["ordered_scores"], [1] * 4095 + [3])
                    self.assertEqual(payload["facet_slots"], [("tag", [0, 1], [4094, 4095])] * 2)

    def test_signed_limit_preserves_duplicate_order_on_invalid_selection(self):
        import workflow_search as search

        rows = [dict(path=path, score=score, ordinal=i) for i, (path, score) in enumerate(
            [("한", 2), ("a", 2), ("x", 0), ("z", 3), ("a", 2)]
        )]
        for selected in ([[3, []], [1, ["tag", "tag"]]], [[True, []]], [[5, []]], None):
            with patch.object(search, "_scored_offline_rows", return_value=rows), patch.object(
                search, "facet_docs", return_value={"other"},
            ), patch.dict(search.CONCERNS, {"tag": ["a", "other"]}), patch.object(
                search.NativeProbe, "available", return_value=True,
            ), patch.object(
                search.NativeProbe, "request", return_value={"selected": selected},
            ) as request:
                result = search._legacy_search_docs(Path("."), [], [], ["tag", "tag"], {}, -2)
                self.assertEqual(request.call_args.args[2]["limit"], -2)
                self.assertEqual(request.call_args.args[2]["facet_groups"],
                                 [("tag", ["other"], ["a", "other"])] * 2)
                self.assertEqual([(r["ordinal"], r["matched_facets"]) for r in result],
                                 [(3, []), (1, ["tag", "tag"])])

    def test_offline_scanner_passes_admitted_files_and_reopens_only_declined_rows(self):
        import workflow_search as search

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [(name, root / name) for name in ("a.md", "b.md", "c.md")]
            (root / "b.md").write_bytes(b"# Heading\r\nBody\xff\r\n")
            with patch.object(search, "_searchable_markdown_paths", return_value=paths), patch.object(
                search.NativeProbe, "available", return_value=True,
            ), patch.object(search.NativeProbe, "request", return_value={
                "fields": [["A", "", "Alpha"], None, ["C", "", "Gamma"]],
            }) as request:
                self.assertEqual(list(search._offline_fields(root)), [
                    ("a.md", ["A", "", "Alpha"]),
                    ("b.md", ("Heading", "", "Body ")),
                    ("c.md", ["C", "", "Gamma"]),
                ])
                request.assert_called_once_with("--workflow-query-probe", "extract-offline-files", {
                    "root": str(root), "paths": ["a.md", "b.md", "c.md"],
                })

    def test_old_binary_keeps_legacy_file_scan_after_first_decline(self):
        import workflow_search as search

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [(name, root / name) for name in ("a.md", "b.md")]
            for _, path in paths:
                path.write_text("# Fixture", encoding="utf-8")
            with patch.object(search, "_OFFLINE_READ_DOCS", 1), patch.object(
                search, "_searchable_markdown_paths", return_value=paths,
            ), patch.object(search.NativeProbe, "available", return_value=True), patch.object(
                search.NativeProbe, "request", side_effect=[None, {"fields": []}],
            ) as request:
                self.assertEqual(list(search._offline_fields(root)), [
                    ("a.md", ("Fixture", "", "")), ("b.md", ("Fixture", "", "")),
                ])
            self.assertEqual([call.args[1] for call in request.call_args_list], [
                "extract-offline-files", "extract-offline",
            ])


class WorkflowQueryMetadataTests(unittest.TestCase):
    def test_weighted_facet_join_reuses_document_keys_for_repeated_rows(self):
        import workflow_search as search

        paths = ["a.md"] * 1200 + ["b.md", "z.md"]
        docs = {"facet": {"a.md"}, "topic": set()}
        concerns = {"topic": ("missing", "a.md", "a.md", "b.md")}
        expected = [("a.md", 75, ["facet", "topic"])] * 2 + [("b.md", 65, ["topic"]), ("z.md", 1, [])]
        weighted = [[0, expected[0][2], 75], [1, expected[1][2], 75],
                    [1200, ["topic"], 65], [1201, [], 1]]
        valid = {"weighted": weighted, "titles": []}
        for reply in (valid, None, {"weighted": weighted + [[0, [], 1]], "titles": []}):
            bases = [0, 0] + [-100] * 1198 + [0, 1]
            rows = [({"path": path, "score": score}, None) for path, score in zip(paths, bases)]
            with ExitStack() as stack:
                stack.enter_context(patch.object(search, "_legacy_search_rows", return_value=rows))
                stack.enter_context(patch.object(search, "CONCERNS", concerns))
                stack.enter_context(patch.object(search, "facet_docs", side_effect=docs.__getitem__))
                stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
                probe = stack.enter_context(patch.object(search.NativeProbe, "request", return_value={"selected": reply}))
                result = search._legacy_search_docs(Path("."), [], [], list(docs), {}, 4,
                                                     weighting=([(30, docs["facet"])], [concerns["topic"]]))
            self.assertEqual([(r["path"], r["score"], r["matched_facets"]) for r in result], expected)
            probe.assert_called_once()
            payload = probe.call_args.args[2]
            self.assertNotIn("facet_slots", payload.keys())
            self.assertEqual(payload["facet_keys"], [("facet", [0], []), ("topic", [], [1, 0, 2])])
            self.assertEqual(payload["boosts"]["plan"]["groups"], [[1, 0, 0, 2]])
            self.assertEqual(payload["boosts"]["members"], [(i, 0) for i in range(1200)] + [(1200, 2)])

    def test_offline_boosts_join_deferred_rows_before_ranking_in_one_selection(self):
        import workflow_search as search
        from workflow_wikimap import WikimapSearchResult

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            paths = [(name, root / name) for name in ("a.md", "b.md", "c.md", "d.md")]
            for name, path in paths:
                path.write_text("# X" if name == "b.md" else "# Title", encoding="utf-8")
            stack.enter_context(patch.object(search, "_searchable_markdown_paths", return_value=paths))
            stack.enter_context(patch.object(search, "_parse_index_descriptions", return_value={}))
            stack.enter_context(patch.object(search, "query_groups", side_effect=lambda _: (
                ["x"], [], ["facet"], [(30, {"a.md"})] * 3,
            )))
            stack.enter_context(patch.object(search, "facet_docs", side_effect=lambda n: {"a.md"} if n == "facet" else set()))
            stack.enter_context(patch.object(search, "infer_concerns_from_request", return_value=["topic"]))
            stack.enter_context(patch.object(search, "CONCERNS", {"topic": ("c.md", "c.md", "missing", "b.md")}))
            offline = WikimapSearchResult(results=[], error="offline")
            stack.enter_context(patch.object(search, "search_wikimap", return_value=offline))
            with patch.object(search.NativeProbe, "available", return_value=False):
                expected = search.search_docs_outcome(root, "fixture", -1)
            self.assertEqual([(r["path"], r["score"]) for r in expected.results], [("a.md", 90), ("c.md", 80)])
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))
            valid = {"weighted": [[0, ["facet"], 90], [2, ["topic"], 80]], "titles": ["X"]}
            for result in (valid, None, [[0, []]], {**valid, "titles": []},
                           {**valid, "weighted": [[0, [], 99], [2, [], True]]},
                           {**valid, "weighted": [[2, [], 81], [2, [], 80]]}):
                with patch.object(search.NativeProbe, "request", side_effect=[
                    {"scored": [["Title", 0], None, ["Title", 0], ["Title", 0]]},
                    {"selected": result},
                ]) as probe, patch.object(search, "facet_boosts", wraps=search.facet_boosts) as fallback:
                    self.assertEqual(search.search_docs_outcome(root, "fixture", -1), expected)
                self.assertEqual(fallback.call_count, int(result is not valid))
                first, second = probe.call_args_list
                self.assertEqual([first.args[1], second.args[1]], ["extract-offline-files", "select-offline"])
                self.assertEqual(first.args[2]["scoring"]["metadata"], [["", 0]] * 4)
                self.assertEqual(second.args[2]["boosts"], {
                    "plan": {"facets": [(30, [0])] * 3, "groups": [[1, 1, 2, 3]],
                             "rank_base": 80, "rank_step": 5},
                    "members": [(0, 0), (1, 3), (2, 1)],
                })
            valid["weighted"].append([1, ["topic"], 71])
            with patch.object(search.NativeProbe, "request", side_effect=[
                {"scored": [["Title", 0], None, ["Title", 0], ["Title", 0]]},
                {"selected": valid},
            ]):
                last = search.search_docs_outcome(root, "fixture", 4).results[-1]
                self.assertEqual((last["path"], last["title"], last["score"]), ("b.md", "X", 71))

    def test_single_source_boosts_need_no_new_process_or_protocol(self):
        import workflow_search as search

        with patch.object(search.NativeProbe, "request", return_value={"scores": [80]}) as probe:
            self.assertEqual(search._merge_concern_boosts([(30, {"a"}), (30, {"a"})], [()]), {"a": 60})
            probe.assert_not_called()
            self.assertEqual(search._merge_concern_boosts([], [("a",)]), {"a": 80})
            probe.assert_called_once_with("--workflow-query-probe", "merge-concern-boosts", {
                "bases": [0], "groups": [[0]], "rank_base": 80, "rank_step": 5,
            })

    def test_facet_weights_and_ranked_concerns_share_one_numeric_batch(self):
        import workflow_search as search
        from workflow_wikimap import WikimapSearchResult

        facets = tuple({"name": name, "patterns": ("fixture",), "docs": ("a.md", "a.md")}
                       for name in ("one", "two", "three"))
        facets += ({"name": "four", "patterns": ("fixture",), "docs": ("b.md",)},)
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            paths = [(name, root / name) for name in ("a.md", "b.md", "c.md")]
            for _, path in paths:
                path.write_text("# Title\n", encoding="utf-8")
            stack.enter_context(patch("workflow_search_facets.QUERY_FACETS", facets))
            stack.enter_context(patch.object(search, "_searchable_markdown_paths", return_value=paths))
            stack.enter_context(patch.object(search, "search_wikimap",
                                             return_value=WikimapSearchResult(results=[], error="offline")))
            stack.enter_context(patch.object(search, "infer_concerns_from_request", return_value=["alpha"]))
            stack.enter_context(patch.object(search, "CONCERNS", {"alpha": ("a.md", "c.md")}))
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=False))
            for reply in (None, {"scores": [90, 30, 75]}, {"scores": [91, 30, 75]},
                          {"scores": [90, False, 75]}, {"scores": [0, 1]}):
                with self.subTest(reply=reply), patch.object(search.NativeProbe, "request", return_value=reply) as probe:
                    result = search.search_docs_outcome(root, "fixture")
                    probe.assert_called_once_with("--workflow-query-probe", "merge-concern-boosts", {
                        "facets": [(30, [0])] * 3 + [(30, [1])], "groups": [[0, 2]],
                        "rank_base": 80, "rank_step": 5,
                    })
                    first = 91 if reply == {"scores": [91, 30, 75]} else 90
                    self.assertEqual([(r["path"], r["score"], r["matched_facets"]) for r in result.results], [
                        ("a.md", first, ["one", "two", "three", "alpha"]),
                        ("c.md", 75, ["alpha"]), ("b.md", 30, ["four"]),
                    ])

    def test_offline_concern_ranks_include_duplicates_and_restart_per_group(self):
        import workflow_search as search
        from workflow_wikimap import WikimapSearchResult

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            names = ("a.md", "b.md", "c.md", "z.md")
            for name in names:
                (root / name).write_text("# Example\n", encoding="utf-8")
            stack.enter_context(patch.object(search, "_searchable_markdown_paths",
                                             return_value=[(name, root / name) for name in names]))
            stack.enter_context(patch.object(search, "search_wikimap",
                                             return_value=WikimapSearchResult(results=[], error="offline")))
            stack.enter_context(patch.object(search, "infer_concerns_from_request",
                                             return_value=["alpha", "empty", "beta"]))
            stack.enter_context(patch.object(search, "CONCERNS", {
                "alpha": ("c.md", "c.md", "b.md", "a.md"),
                "beta": ("a.md",) * 17 + ("z.md",),
            }))
            stack.enter_context(patch.object(search, "query_groups", return_value=(
                [], [], [], [(93, {"c.md"}), (-10, {"z.md"})],
            )))
            stack.enter_context(patch.object(search.NativeProbe, "available", return_value=False))
            for reply in (None, {"scores": [93, -5, 70, 80]}, {"scores": [1]},
                          {"scores": [1, 2, 3, False]}, {"scores": [1, 2, 3, 4], "extra": []}):
                with self.subTest(reply=reply), patch.object(
                    search.NativeProbe, "request", return_value=reply,
                ) as probe:
                    result = search.search_docs_outcome(root, "query")
                    probe.assert_called_once_with("--workflow-query-probe", "merge-concern-boosts", {
                        "facets": [(93, [0]), (-10, [1])], "groups": [[0, 0, 2, 3], [], [3] * 17 + [1]],
                        "rank_base": 80, "rank_step": 5,
                    })
                    self.assertEqual(result.backend, "legacy")
                    self.assertEqual([(row["path"], row["score"], row["matched_facets"])
                                      for row in result.results], [
                        ("c.md", 93, ["alpha"]), ("a.md", 80, ["alpha", "beta"]), ("b.md", 70, ["alpha"]),
                    ])

    def test_query_uses_prepared_metadata_and_recovers_on_decline_or_malformed_reply(self):
        import workflow
        import workflow_search as search
        from workflow_wikimap import WikimapSearchResult

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "scripts").mkdir()
            for name in ("가.md", "b.md", "plain.md", "scripts/excluded.md"):
                (root / name).write_text("# Private fixture body\n", encoding="utf-8")
            hits = WikimapSearchResult(results=[
                {"path": "scripts/excluded.md"}, {"path": "plain.md"}, {"path": "b.md"},
            ])
            fixtures = {
                "merge-concern-boosts": (
                    {"facets": [(-3, [0]), (90, [1])], "groups": [[0, 1, 2], [1, 0]],
                     "rank_base": 80, "rank_step": 5}, {"scores": [80, 90, 70]},
                ),
                "project-wikimap-facets": (
                    {"row_count": 3, "members": [[1], [1, 0], [0, 1]], "merge_memberships": True},
                    {"slots": [[1, 2], [0, 1, 2], []]},
                ),
            }
            for mode in ("accepted", "observed", "declined", "malformed"):
                with (
                    self.subTest(mode=mode),
                    patch.object(search, "search_wikimap", return_value=hits),
                    patch.object(search, "query_groups", return_value=(
                        ["fixture"], [], ["facet"], [(-3, {"b.md"}), (90, {"가.md"})],
                    )),
                    patch.object(search, "infer_concerns_from_request", return_value=["first", "second"]),
                    patch.object(search, "CONCERNS", {
                        "first": ("b.md", "가.md", "scripts/excluded.md"), "second": ("가.md", "b.md"),
                    }),
                    patch.object(search, "facet_docs", side_effect=lambda name: {"b.md"} if name == "facet" else set()),
                    patch.object(search.NativeProbe, "available", return_value=False),
                    patch.object(search.NativeProbe, "request") as probe,
                    redirect_stdout(io.StringIO()) as output,
                ):
                    def fixture(protocol, operation, payload):
                        self.assertEqual(protocol, "--workflow-query-probe")
                        expected, reply = fixtures[operation]
                        self.assertEqual(payload, expected)
                        if mode == "observed":
                            return ({"scores": [80, 91, 70]} if operation == "merge-concern-boosts"
                                    else {"slots": [[2], [0, 1, 2], []]})
                        if mode == "malformed":
                            return ({"scores": [True, 90, 70]} if operation == "merge-concern-boosts"
                                    else {"slots": [[3], [1], []]})
                        return reply if mode == "accepted" else None

                    probe.side_effect = fixture
                    self.assertEqual(workflow.print_query(Namespace(
                        terms=["fixture"], rules=root, max_results=8, project=None, format="json",
                    )), 0)
                    self.assertEqual([call.args[1] for call in probe.call_args_list], list(fixtures))
                    rows = json.loads(output.getvalue())["results"]
                    first_score = 1091 if mode == "observed" else 1090
                    first_facets = ["second"] if mode == "observed" else ["first", "second"]
                    self.assertEqual(
                        [(row["path"], row["score"], row["matched_facets"]) for row in rows],
                        [("가.md", first_score, first_facets),
                         ("b.md", 1080, ["facet", "first", "second"]), ("plain.md", 499, [])],
                    )


class WorkflowWikimapBatchTests(unittest.TestCase):
    def setUp(self):
        import workflow_search as search

        self.search = search
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "scripts").mkdir()
        for path in ("가.md", "b.md", "last.md", "scripts/excluded.md"):
            (self.root / path).write_text("# Title\nBody", encoding="utf-8")
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(search, "CONCERNS", {
            "policy": ("가.md", "b.md", "missing.md", "가.md"),
            "facet": ("b.md", "scripts/excluded.md"),
        }))
        stack.enter_context(patch.object(search, "facet_docs", side_effect=lambda name: (
            {"b.md", "last.md", "scripts/excluded.md"} if name == "facet" else set()
        )))
        self.args = (self.root, [
            {"path": "scripts/excluded.md"}, {"path": "b.md", "line": 7},
            {"path": "b.md", "line": 8}, {"path": "last.md"},
        ], ["facet", "policy", "facet"], {"가.md": 30}, -1)
        with patch.object(search.NativeProbe, "available", return_value=False), patch.object(
            search.NativeProbe, "request", return_value=None,
        ):
            self.expected = search._wikimap_results(*self.args)
        self.rows = [{**row, "matched_facets": []} for row in self.expected]
        stack.enter_context(patch.object(search.NativeProbe, "available", return_value=True))

    def test_rank_and_facet_ordinals_share_one_admitted_batch(self):
        self.assertEqual([(row["path"], row["matched_facets"]) for row in self.expected], [
            ("가.md", ["policy"]), ("b.md", ["facet", "policy", "facet"]),
        ])
        for slots in ([[1], [0, 1, 2]], [[], [2]]):
            with self.subTest(slots=slots), patch.object(self.search.NativeProbe, "request", return_value={
                "results": [dict(row) for row in self.rows], "slots": slots,
            }) as request:
                result = self.search._wikimap_results(*self.args)
                request.assert_called_once()
                protocol, operation, payload = request.call_args.args
                self.assertEqual((protocol, operation), ("--workflow-query-probe", "rank-wikimap"))
                self.assertIs(payload["merge_memberships"], True)
                for group in (0, 2):
                    self.assertCountEqual(payload["facet_paths"][group], ["b.md", "last.md", "b.md"])
                self.assertEqual(payload["facet_paths"][1], ["가.md", "b.md", "가.md"])
                self.assertEqual(result, [
                    {**row, "matched_facets": [self.args[2][i] for i in ids]}
                    for row, ids in zip(self.expected, slots)
                ])

    def test_legacy_rank_projects_only_surviving_ordinals_with_overlapping_memberships(self):
        for slots in ([[1], [0, 1, 2]], [[1, 1], [0]], [[True], []], None):
            replies = [{"results": [dict(row) for row in self.rows]}, {"slots": slots}]
            with self.subTest(slots=slots), patch.object(self.search.NativeProbe, "request", side_effect=replies) as probe:
                self.assertEqual(self.search._wikimap_results(*self.args), self.expected)
                self.assertEqual(probe.call_count, 2)
                self.assertEqual(probe.call_args.args[1:], ("project-wikimap-facets", {
                    "row_count": 2, "members": [[1, 1], [0, 1, 0], [1, 1]], "merge_memberships": True,
                }))

    def test_rank_declines_legacy_replies_and_invalid_slots_keep_python_result(self):
        for reply in (
            None,
            {"results": [dict(row) for row in self.rows]},
            {"results": self.rows, "slots": [[1], [0, 0]]},
            {"results": self.rows, "slots": [[1], [True]]},
            {"results": [{"path": "scripts/excluded.md"}], "slots": [[]]},
        ):
            with self.subTest(reply=reply), patch.object(
                self.search.NativeProbe, "request", side_effect=[reply, None],
            ):
                self.assertEqual(self.search._wikimap_results(*self.args), self.expected)


class WorkflowQueryTextTests(unittest.TestCase):
    def test_reports_match_python_and_decline_unsupported_shapes(self):
        if not NATIVE.is_file():
            self.skipTest("native test artifact unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary).resolve()
            (base / "home").mkdir()
            install(base / "home", PROJECT)
            entry = base / "home/.moru/bin/moru-hook"
            env = environment(base, PROJECT)
            native = [str(entry.with_name("moru-hook-native")), str(entry),
                      "--workflow-query-probe", "render-text"]
            oracle = (
                "import json,sys; sys.path.insert(0, sys.argv[1]); "
                "from workflow_search import print_query_results; "
                "print_query_results(**json.load(sys.stdin))"
            )
            cases = (
                ([], True),
                ([{"path": "plain.md"}], True),
                ([
                    {"path": "가이드.md", "description": "설명 [link](doc.md) | *note*", "title": "Guide", "line": 7,
                     "search_backend": "wikimap", "heading": "절", "matched_facets": ["triage", "요청"],
                     "graph_reasons": ["first", "second", "omitted"]},
                    {"path": "다음.md", "description": "", "title": "다음", "line": 0, "heading": None},
                ], True),
                ([{"path": "first.md"}, {"path": "compat.md", "line": True, "matched_facets": [3]}], False),
            )
            for rows, supported in cases:
                with self.subTest(rows=rows):
                    message = json.dumps({"query": '검색 "triage"', "results": rows}).encode("utf-8")
                    expected = subprocess.run([sys.executable, "-c", oracle, str(PROJECT / "scripts")],
                                              input=message, env={**env, "MORU_LAUNCHER_BACKEND": "python"},
                                              capture_output=True, timeout=10, check=True)
                    result = subprocess.run(native, input=message, env=env,
                                            capture_output=True, timeout=10)
                    if supported:
                        self.assertEqual((result.returncode, result.stderr), (0, b""))
                        self.assertEqual(json.loads(result.stdout),
                                         {"schema_version": 1, "result": {"text": expected.stdout.decode("utf-8")}})
                    else:
                        self.assertEqual((result.returncode, result.stdout, result.stderr), (125, b"", b""))
                    actual = subprocess.run([sys.executable, "-c", oracle, str(PROJECT / "scripts")],
                                            input=message, env=env, capture_output=True, timeout=10)
                    self.assertEqual((actual.returncode, actual.stdout, actual.stderr),
                                     (0, expected.stdout, b""))
            for message in (b'{"query":', b" " * (1024 * 1024 + 1)):
                result = subprocess.run(native, input=message, env=env, capture_output=True, timeout=10)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (125, b"", b""))

    def test_workflow_cli_uses_native_report_with_unchanged_output(self):
        if not NATIVE.is_file():
            self.skipTest("native test artifact unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary).resolve()
            (base / "home").mkdir()
            install(base / "home", PROJECT)
            native = base / "home/.moru/bin/moru-hook-native"
            binary = native.with_name("native-fixture")
            native.rename(binary)
            trace = base / "query-text-calls"
            native.write_text(
                "#!/bin/sh\n"
                'if [ "${2-}" = --workflow-query-probe ]; then\n'
                f'    {shlex.quote(str(binary))} "$@"\n'
                "    status=$?\n"
                f"    printf '%s %s\\n' \"$3\" \"$status\" >> {shlex.quote(str(trace))}\n"
                '    exit "$status"\n'
                "fi\n"
                f'exec {shlex.quote(str(binary))} "$@"\n',
                encoding="utf-8",
            )
            native.chmod(0o755)
            env = environment(base, PROJECT)
            args = [sys.executable, str(PROJECT / "scripts/workflow.py"), "query", "triage"]
            expected = subprocess.run(args, env={**env, "MORU_LAUNCHER_BACKEND": "python"},
                                      capture_output=True, timeout=15, check=True)
            self.assertFalse(trace.exists())
            actual = subprocess.run(args, env=env, capture_output=True, timeout=15, check=True)
            self.assertEqual((actual.stdout, actual.stderr), (expected.stdout, expected.stderr))
            self.assertEqual(trace.read_text().splitlines(),
                             ["wikimap-index-signature 0", "index-descriptions 0",
                              "rank-wikimap 0", "render-text 0"])

    def test_rank_preserves_first_match_positions_and_policy_ties(self):
        if not NATIVE.is_file():
            self.skipTest("native test artifact unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary).resolve()
            (base / "home").mkdir()
            install(base / "home", PROJECT)
            corpus = base / "corpus"
            corpus.mkdir()
            for path in ("a.md", "b.md", "가.md", "z.md"):
                (corpus / path).write_text(f"# {path}\n", encoding="utf-8")
            (corpus / "scripts").mkdir()
            (corpus / "scripts/hidden.md").write_text("# Hidden\n", encoding="utf-8")
            env = environment(base, PROJECT)
            process = (
                "import json,sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
                "import workflow_search as search; payload=json.load(sys.stdin); "
                "probe=search.NativeProbe.request\n"
                "def observe(*args, **kwargs):\n"
                "    result=probe(*args, **kwargs)\n"
                "    print(args[1], bool(result), file=sys.stderr)\n"
                "    return result\n"
                "search.NativeProbe.request=observe\n"
                "print(json.dumps(search._wikimap_results(Path(sys.argv[2]), **payload)))"
            )
            command = [sys.executable, "-c", process, str(PROJECT / "scripts"), str(corpus)]
            matches = [
                {"path": "missing.md", "line": 99},
                {"path": "b.md", "line": 7, "heading": "First", "matched": ["text"], "sources": "original"},
                {"path": "b.md", "line": 8, "heading": "Ignored"},
                {"path": "scripts/hidden.md", "line": 19},
                {"path": "z.md", "line": 4},
            ]
            boosts = {"가.md": 40, "missing.md": 10000, "a.md": 40, "b.md": -1000, "scripts/hidden.md": 500}
            cases = ((8, False, False), (2, False, False), (0, False, False),
                     (-1, False, False), (8, True, False), (8, False, True))
            for limit, unsupported, negative_rank in cases:
                with self.subTest(limit=limit, unsupported=unsupported, negative_rank=negative_rank):
                    hits = [*matches, {"path": "a.md", "line": "11"}] if unsupported else matches
                    if negative_rank:
                        hits = [*matches[:-1], *([matches[1]] * 500), matches[-1]]
                    data = json.dumps({"matches": hits, "doc_boosts": boosts,
                                       "matched_facets": [], "max_results": limit}).encode()
                    expected = subprocess.run(command, input=data, env={**env, "MORU_LAUNCHER_BACKEND": "python"},
                                              capture_output=True, timeout=10, check=True)
                    actual = subprocess.run(command, input=data, env=env, capture_output=True, timeout=10, check=True)
                    self.assertEqual(actual.stdout, expected.stdout)
                    self.assertEqual(actual.stderr, f"rank-wikimap {not unsupported}\n".encode())
                    if limit == 8 and not unsupported:
                        rows = json.loads(actual.stdout)
                        self.assertEqual([(row["path"], row["score"]) for row in rows],
                                         [("a.md", 1040), ("가.md", 1040), ("b.md", 499),
                                          ("z.md", -4 if negative_rank else 496)])
                        self.assertEqual((rows[2]["heading"], rows[2]["line"]), ("First", 7))

    def test_offline_score_preserves_weights_unicode_cutoff_and_batch_fallback(self):
        if not NATIVE.is_file():
            self.skipTest("native test artifact unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary).resolve()
            (base / "home").mkdir()
            install(base / "home", PROJECT)
            corpus = base / "corpus"
            corpus.mkdir()
            files = {
                "index.md": "- `positive.md` Repeat\n",
                "positive.md": "---\r\nignored\r\n---\r\n# REPEAT\r\n## Repeat\r\n한 repeat repeat\r\n",
                "cutoff.md": "가" * 1999 + "한",
                "beyond.md": "가" * 2000 + "한",
                "negative.md": "# Repeat\n",
            }
            for path, content in files.items():
                (corpus / path).write_text(content, encoding="utf-8")
            env = environment(base, PROJECT)
            process = (
                "import json,os,sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]);\n"
                "import workflow_search as search\n"
                "search._OFFLINE_BATCH_CHARS = 2048\n"
                "probe=search.NativeProbe.request\n"
                "def observe(*args, **kwargs):\n"
                "    if args[1] == 'extract-offline-files' and os.environ.get('REJECT_BATCH'):\n"
                "        args[2].pop('scoring')  # Exercise the existing split scoring path.\n"
                "        args[2].pop('allow_prefix')\n"
                "    result=probe(*args, **kwargs)\n"
                "    if args[1] in ('extract-offline-files', 'extract-offline'):\n"
                "        if result and 'scored' in result and not os.environ.get('REJECT_EXTRACTION'):\n"
                "            print('compact', len(result['scored']), file=sys.stderr)\n"
                "            return result\n"
                "        print('extract-offline', bool(result), file=sys.stderr)\n"
                "        return {'fields': []} if os.environ.get('REJECT_EXTRACTION') else result\n"
                "    if args[1] != 'score-offline': return result\n"
                "    body=args[2]['rows']\n"
                "    if os.environ.get('REJECT_BATCH') and any('한' in str(row[1][3]) for row in body):\n"
                "        result={'scores': []}\n"
                "    print(args[1], len(body), len(result['scores']) if result else -1, file=sys.stderr)\n"
                "    return result\n"
                "search.NativeProbe.request=observe\n"
                "search.search_wikimap=lambda *a: type('Unavailable', (), {'available': False, 'error': 'offline'})()\n"
                "search.query_groups=lambda query: (['한', 'repeat'], ['repeat'], [], [(7, {'positive.md'}), (-50, {'negative.md'})])\n"
                "search.infer_concerns_from_request=lambda query: []\n"
                "print(json.dumps(search.search_docs_outcome(Path(sys.argv[2]), 'offline').results))\n"
            )
            command = [sys.executable, "-c", process, str(PROJECT / "scripts"), str(corpus)]
            expected = subprocess.run(command, env={**env, "MORU_LAUNCHER_BACKEND": "python"},
                                      capture_output=True, timeout=10, check=True)
            rows = {row["path"]: row["score"] for row in json.loads(expected.stdout)}
            self.assertEqual(rows, {"positive.md": 39, "index.md": 3, "cutoff.md": 2})
            for override in ({}, {"REJECT_BATCH": "1"}, {"REJECT_EXTRACTION": "1"}):
                actual = subprocess.run(command, env={**env, **override},
                                        capture_output=True, timeout=10, check=True)
                self.assertEqual(actual.stdout, expected.stdout)
                batches = [line.split() for line in actual.stderr.decode().splitlines()]
                if not override:
                    self.assertEqual(batches, [["compact", str(len(files))]])
                    continue
                self.assertIn(["extract-offline", "True"], batches)
                batches = [row for row in batches if row[0] != "extract-offline"]
                self.assertGreater(len(batches), 1)
                self.assertTrue(all(operation == "score-offline" for operation, _, _ in batches))
                self.assertTrue(any(count == scored for _, count, scored in batches))
                self.assertEqual(any(scored == "0" for _, _, scored in batches), "REJECT_BATCH" in override)

    def test_index_parser_preserves_regex_and_cached_file_read_behavior(self):
        if not NATIVE.is_file():
            self.skipTest("native test artifact unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary).resolve()
            (base / "home").mkdir()
            install(base / "home", PROJECT)
            corpus = base / "corpus"
            corpus.mkdir()
            index = corpus / "index.md"
            index.write_bytes(
                (
                    "- `a.md`, `b.md` Summary with `code`:\r\n"
                    "  continued with 한글\r\n"
                    "- `a.md` later should lose\r\n"
                    "- `unmatched`shift.md` suffix\n"
                    "- ``tight.md`` surrounding delimiters\n"
                    "- `.md` `UP.MD` unchanged inline code\n"
                    "\x1c--- `space.md`\u2003 punctuation:,\u2003\n"
                    "- `break.md` first line\n"
                    "  \t\n"
                    "  independent continuation\n"
                    "- `empty.md`\n"
                    "- `empty.md` later title\n"
                    "- `invalid.md` bad"
                ).encode("utf-8") + b"\xff\r\n"
            )
            env = environment(base, PROJECT)
            process = (
                "import json,sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]);\n"
                "import workflow_search as search\n"
                "probe=search.NativeProbe.request\n"
                "def observe(*args, **kwargs):\n"
                "    result=probe(*args, **kwargs)\n"
                "    print(args[1], bool(result), file=sys.stderr)\n"
                "    return result\n"
                "search.NativeProbe.request=observe\n"
                "first=search._parse_index_descriptions(Path(sys.argv[2]))\n"
                "second=search._parse_index_descriptions(Path(sys.argv[2]))\n"
                "assert first == second\n"
                "print(json.dumps(first))\n"
            )
            command = [sys.executable, "-c", process, str(PROJECT / "scripts"), str(corpus)]
            expected = subprocess.run(command, env={**env, "MORU_LAUNCHER_BACKEND": "python"},
                                      capture_output=True, timeout=10, check=True)
            actual = subprocess.run(command, env=env, capture_output=True, timeout=10, check=True)
            self.assertEqual(actual.stdout, expected.stdout)
            self.assertEqual(actual.stderr, b"index-descriptions True\n")
            rows = json.loads(actual.stdout)
            self.assertEqual(rows["a.md"], ",  Summary with `code`: continued with 한글")
            self.assertEqual(rows["shift.md"], "`unmatched suffix")
            self.assertEqual(rows["tight.md"], "`` surrounding delimiters")
            self.assertEqual(rows["empty.md"], "")
            self.assertEqual(rows["break.md"], "first line")
            self.assertEqual(rows["space.md"], "punctuation")
            self.assertEqual(rows["invalid.md"], "bad")
            self.assertNotIn(".md", rows)
            self.assertNotIn("UP.MD", rows)

    def test_offline_selection_matches_python_and_recovers_on_decline(self):
        if not NATIVE.is_file():
            self.skipTest("native test artifact unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary).resolve()
            install(base / "home", PROJECT)
            corpus = base / "corpus"
            corpus.mkdir()
            for path in ("a.md", "z.md", "가.md", "zero.md", "negative.md"):
                (corpus / path).write_text("# Document\n", encoding="utf-8")
            process = dedent("""
                import json, sys
                from pathlib import Path
                sys.path.insert(0, sys.argv[1])
                import workflow_search as search

                search._OFFLINE_BATCH_CHARS = 32
                search.facet_docs = lambda name: {'z.md', 'a.md'} if name == 'facet' else set()
                search.CONCERNS = {'concern': ('가.md', 'a.md'), 'facet': ('a.md',)}
                probe = search.NativeProbe.request
                def observe(*args, **kwargs):
                    result = probe(*args, **kwargs)
                    if args[1] == 'select-offline':
                        print(bool(result), file=sys.stderr)
                    return result
                search.NativeProbe.request = observe
                boosts = {'z.md': 9, '가.md': 6, 'a.md': 6, 'negative.md': -1}
                rows = search._legacy_search_docs(Path(sys.argv[2]), [], [],
                                                  ['concern', 'facet', 'facet'], boosts,
                                                  int(sys.argv[3]))
                print(json.dumps(rows))
            """)
            command = [sys.executable, "-c", process, str(PROJECT / "scripts"), str(corpus)]
            env = environment(base, PROJECT)
            cases = {
                "positive scores and global score order": (8, ["z.md", "a.md", "가.md"], True),
                "path tie break at limit": (2, ["z.md", "a.md"], True),
                "zero limit": (0, [], True),
                "negative limit": (-1, ["z.md", "a.md"], True),
                "unsupported limit falls back": (1 << 100, ["z.md", "a.md", "가.md"], False),
            }
            facets = {"z.md": ["facet", "facet"], "a.md": ["concern", "facet", "facet"],
                      "가.md": ["concern"]}
            for case, (limit, paths, supported) in cases.items():
                with self.subTest(case=case):
                    args = [*command, str(limit)]
                    expected = subprocess.run(args, env={**env, "MORU_LAUNCHER_BACKEND": "python"},
                                              capture_output=True, timeout=10, check=True)
                    actual = subprocess.run(args, env=env, capture_output=True, timeout=10, check=True)
                    self.assertEqual(actual.stdout, expected.stdout)
                    self.assertEqual(actual.stderr, f"{supported}\n".encode())
                    self.assertEqual([(row["path"], row["matched_facets"])
                                      for row in json.loads(actual.stdout)],
                                     [(path, facets[path]) for path in paths])
