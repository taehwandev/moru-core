"""Offline workflow score and rank requests with dense multilingual fields."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import workflow_search as search


class OfflineFieldPoolTests(unittest.TestCase):
    def test_shared_index_text_keeps_per_file_boosts_across_partial_reads_and_declines(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [(f"{i}.md", root / f"{i}.md") for i in range(12)]
            for i, (_, path) in enumerate(paths):
                path.write_text(f"# Item{i}\n" + ("yes" if i % 2 else "no"), encoding="utf-8")
            shared = "한" * 20000 + " YES"
            descriptions = {name: shared if i % 5 else "other" for i, (name, _) in enumerate(paths)}
            boosts = {name: i - 2 for i, (name, _) in enumerate(paths)}
            args = (root, ["yes"], [], [], boosts, -1)
            with (patch.object(search, "_searchable_markdown_paths", return_value=paths),
                  patch.object(search, "_parse_index_descriptions", return_value=descriptions),
                  patch.object(search.NativeProbe, "available", return_value=False)):
                expected = search._legacy_search_docs(*args)
            scores = [[f"Item{i}", boosts[name] + (8 if i % 5 else 0) + (2 if i % 2 else 0)]
                      for i, (name, _) in enumerate(paths)]
            self.assertGreater(len(json.dumps(list(descriptions.values()))), 1024 * 1024)
            for mode in ("prefix", "text", "malformed", "decline"):
                requests = []

                def reply(_, op, payload):
                    if op not in ("extract-offline-files", "extract-offline"):
                        return None
                    requests.append(op)
                    self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                    if mode == "prefix" and len(requests) == 2:
                        self.assertEqual(payload["scoring"]["metadata"],
                                         [[descriptions[p], boosts[p]] for p, _ in paths[6:]])
                        return {"scored": scores[6:]}
                    table = payload["scoring"]["metadata"]
                    self.assertEqual(table["descriptions"], ["other", shared])
                    self.assertEqual(table["rows"], [[int(i % 5 != 0), i - 2] for i in range(len(paths))])
                    if mode == "prefix":
                        return {"scored": scores[:6], "consumed": 6}
                    if op == "extract-offline" and mode == "text":
                        return {"scored": scores}
                    if mode == "malformed":
                        return {"scored": scores[:1], "consumed": True}

                with (patch.object(search, "_searchable_markdown_paths", return_value=paths),
                      patch.object(search, "_parse_index_descriptions", return_value=descriptions),
                      patch.object(search.NativeProbe, "available", return_value=True),
                      patch.object(search.NativeProbe, "request", side_effect=reply),
                      patch.object(Path, "read_text", autospec=True, side_effect=Path.read_text) as read):
                    self.assertEqual(search._legacy_search_docs(*args), expected)
                self.assertEqual(requests, ["extract-offline-files",
                                            "extract-offline-files" if mode == "prefix" else "extract-offline"])
                self.assertEqual(read.call_count, 0 if mode == "prefix" else len(paths))

    def test_irregular_headings_keep_wide_line_indices_and_exact_fallback(self):
        from random import Random

        rng = Random(2206)
        headings = [f"## h{i}" for i in range(180)]
        text = "\n".join(["---", "# hidden", "---", *headings,
                           *rng.choices(headings, k=100000), "# Last", "# Last", "body", ""])
        self.assertLess(len(text.encode()), 1024 * 1024)
        self.assertIsNone(search._block_markdown(text.split("\n"), search._OFFLINE_BATCH_CHARS))
        expected = search._python_offline_fields(text)
        terms = ["h94 h95", "hidden", "last"]
        self.assertEqual(search._offline_field_score(("", *expected), terms, ["body"]), 13)
        valid = {"ranked": [[0, []]], "scores": [11, 6], "titles": ["Last"]}
        for reply in (valid, None, dict(valid, scores=[11, False])):
            rows = [({"path": str(i), "title": "", "description": "", "score": base}, text)
                    for i, base in enumerate((-2, -7))]
            with (patch.object(search, "_legacy_search_rows", return_value=rows),
                  patch.object(search.NativeProbe, "available", return_value=True),
                  patch.object(search.NativeProbe, "request", return_value={"selected": reply}) as probe,
                  patch.object(search, "_python_offline_fields", wraps=search._python_offline_fields) as local):
                result = search._legacy_search_docs(Path("."), terms, ["body"], [], {}, -1)
            self.assertEqual([(r["path"], r["title"], r["score"]) for r in result], [("0", "Last", 11)])
            self.assertEqual(local.call_count, 0 if reply is valid else 2)
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[1], "select-offline")
            doc = probe.call_args.args[2]["deferred"]["document_pool"][0]["markdown"]
            self.assertEqual(len(doc["pairs"]), (text.count("\n") + 1) * 2)
            self.assertGreater(len(doc["lines"]), 95)
            self.assertEqual(search._markdown_text(doc), text)
        cost = len(json.dumps(doc))
        self.assertEqual(search._rank_markdown(text, cost), (doc, cost))
        self.assertIsNone(search._rank_markdown(text, cost - 1))
        self.assertIsNone(search._pair_codes(range(95 * 95 + 1), {}))

    def test_indexed_copies_share_one_expansion_with_independent_metadata(self):
        headings = "".join(f"## h{i}\n" for i in range(128))
        valid = {"ranked": [[3, []], [1, []], [2, []]], "scores": [6, 15, 8, 17], "titles": ["X"]}
        for prefix in ("## A\n### B\n" * 60000, headings * 740, "## A\n" * 120000):
            text = "---\n# hidden\n---\n" + prefix + "# X\n"
            self.assertGreater(2 * len(text), 1024 * 1024)
            for reply in (valid, None, dict(valid, titles=["X", "wrong"])):
                rows = [({"path": str(i), "title": "", "description": "X" if i % 2 else "", "score": i},
                         text.encode().decode()) for i in range(4)]
                with (patch.object(search, "_legacy_search_rows", return_value=rows),
                      patch.object(search.NativeProbe, "available", return_value=True),
                      patch.object(search.NativeProbe, "request", return_value={"selected": reply}) as probe,
                      patch.object(search, "_python_offline_fields", wraps=search._python_offline_fields) as local,
                      patch.object(search, "_rank_markdown", wraps=search._rank_markdown) as encode):
                    result = search._legacy_search_docs(Path("."), ["x", "hidden"], [], [], {}, -1)
                self.assertEqual([(r["path"], r["title"], r["score"]) for r in result],
                                 [("3", "X", 17), ("1", "X", 15), ("2", "X", 8)])
                self.assertEqual(local.call_count, 0 if reply is valid else 4)
                self.assertEqual(encode.call_count, 1)
                probe.assert_called_once()
                query = probe.call_args.args[2]["deferred"]
                self.assertEqual(len(query["document_pool"]), 1)
                self.assertEqual(query["field_pool"], ["", "x"])
                self.assertEqual(query["fields"], [(i, {"document": 0, "description": i % 2}) for i in range(4)])
                self.assertLess(len(json.dumps(query)), search._OFFLINE_BATCH_CHARS)
                self.assertTrue(all(call.args == (text,) for call in local.call_args_list))

    def test_indexed_copy_rechecks_text_and_charges_per_row_overhead(self):
        text = "## A\n" * 60000 + "# X\n"
        other = text[:-2] + "Y\n"
        doc, cost = search._rank_markdown(text, search._OFFLINE_BATCH_CHARS)
        for copy, terms, remaining, shared in [
                (text, ["x"], 33, True), (other, ["x"], 33, False),
                (text, ["x"], 32, False), (text, [""], 33, False)]:
            deferred = {}
            rows = [({"path": "a", "description": "", "score": 0}, text),
                    ({"path": "b", "description": "X", "score": 1}, copy)]
            with (patch.object(search, "hash", return_value=42, create=True),
                  patch.object(search, "_OFFLINE_BATCH_CHARS", cost + 32 + remaining),
                  patch.object(search.NativeProbe, "available", return_value=True),
                  patch.object(search.NativeProbe, "request", return_value=None)):
                list(search._scored_offline_rows(rows, terms, [], deferred))
            self.assertEqual(deferred[0], doc)
            self.assertEqual(1 in deferred, shared)
            if shared:
                self.assertIs(deferred[1]["shared"], deferred[0])
            else:
                self.assertEqual(rows[1][0]["title"], copy[-2])

    def test_distinct_chunks_recover_exact_lowered_fields_and_signed_order(self):
        # Each 64-character chunk is unique. A query spans the boundary.
        fields = [("", "ΟΣ", "A  B", "".join(
            f"시작{i:03}{j:02}" + chr(0xac00 + i) * 55 + "끝😀" for j in range(31)) + "İ")
                  for i in range(100)]
        self.assertLess(sum(sum(map(len, row)) + 32 for row in fields), search._OFFLINE_BATCH_CHARS)
        chunks = {row[3][j:j + 64] for row in fields for j in range(0, len(row[3]), 64)}
        self.assertGreater(len(json.dumps(list(chunks))), 1024 * 1024)
        raw, expanded = ["ος", "끝😀시작"], ["😀i̇", "a  b"]
        scores = [search._offline_field_score(row, raw, expanded) - 1 for row in fields]
        self.assertEqual(scores, [10] * len(fields))
        for deferred in (False, True):
            for mode in ("ok", "declined", "malformed"):
                rows = [({"path": f"{i:03}", "score": -1}, row) for i, row in enumerate(fields)]
                if deferred:
                    rows.append(({"path": "last", "score": 0}, None))

                def respond(_, operation, payload):
                    if not deferred and operation == "select-offline":
                        return None
                    self.assertLess(len(json.dumps(payload)), 1024 * 1024)
                    query = payload["deferred"] if deferred else payload
                    self.assertFalse({"field_words", "field_chunks"} & query.keys())
                    alphabet = query["field_alphabet"]
                    self.assertGreater(len(alphabet), 95)
                    decoded = []
                    for field in query["field_pool"]:
                        codes = field["order"]
                        self.assertEqual(len(codes) % 2, 0)
                        decoded.append("".join(alphabet[(ord(a)-32)*95 + ord(b)-32]
                                               for a, b in zip(codes[::2], codes[1::2])))
                    refs = query["fields" if deferred else "rows"]
                    self.assertEqual([[decoded[i] for i in slots] for _, slots in refs],
                                     [[s.lower() for s in row] for row in fields])
                    if mode == "declined":
                        return None
                    result = {"scores": scores if mode == "ok" else [1] * 99 + [False]}
                    if deferred:
                        result["ranked"] = [[0, []], [1, []]]
                        return {"selected": result}
                    return result

                with (patch.object(search, "_legacy_search_rows", return_value=rows),
                      patch.object(search.NativeProbe, "available", return_value=True),
                      patch.object(search.NativeProbe, "request", side_effect=respond) as probe,
                      patch.object(search, "_offline_field_score", wraps=search._offline_field_score) as local):
                    result = search._legacy_search_docs(Path("."), raw, expanded, [], {}, -98)
                self.assertEqual([(r["path"], r["score"]) for r in result], [("000", 10), ("001", 10)])
                self.assertEqual(local.call_count, 0 if mode == "ok" else len(fields))
                self.assertEqual(probe.call_count, 1 if deferred else 2)

    def test_continuous_fields_preserve_spanning_terms_and_recover_atomically(self):
        body = "한😀" * 950
        fields = [("", "ΟΣ", "A  B", f"{i:03}{body}İ") for i in range(80)]
        raw, expanded = ["ος", "한😀" * 40], ["😀i̇", "a  b"]
        self.assertLess(sum(sum(map(len, row)) + 32 for row in fields), search._OFFLINE_BATCH_CHARS)
        self.assertGreater(len(json.dumps([row[-1] for row in fields])), 1024 * 1024)

        def rows(*_):
            for i, row in enumerate(fields):
                yield {"path": f"{i:03}", "score": -1}, row
            if deferred:
                yield {"path": "last", "score": 10}, None

        def request(_, operation, payload):
            if operation == "select-offline" and not deferred:
                return None
            self.assertLessEqual(len(json.dumps(payload)), 1024 * 1024)
            query = payload["deferred"] if deferred else payload
            self.assertNotIn("field_words", query)
            chunks = query["field_chunks"]
            table = ["".join(chunks[i] for i in parts) for parts in query["field_pool"]]
            restored = [[table[i] for i in refs] for _, refs in query["fields" if deferred else "rows"]]
            self.assertEqual(restored, [[s.lower() for s in row] for row in fields])
            if mode == "declined":
                return None
            scores = [10] * 80 if mode == "ok" else [100] * 79 + [False]
            if deferred:
                return {"selected": {"ranked": [[0, []], [1, []]], "scores": scores}}
            return {"scores": scores}

        for deferred in (False, True):
            for mode in ("ok", "declined", "malformed"):
                with self.subTest(deferred=deferred, mode=mode), \
                        patch.object(search, "_legacy_search_rows", side_effect=rows), \
                        patch.object(search.NativeProbe, "available", return_value=True), \
                        patch.object(search.NativeProbe, "request", side_effect=request) as probe, \
                        patch.object(search, "_offline_field_score", wraps=search._offline_field_score) as local:
                    result = search._legacy_search_docs(Path("."), raw, expanded, [], {}, 2)
                    self.assertEqual([(r["path"], r["score"]) for r in result], [("000", 10), ("001", 10)])
                    self.assertEqual(local.call_count, 0 if mode == "ok" else 80)
                    self.assertEqual([c.args[1] for c in probe.call_args_list],
                                     ["select-offline"] if deferred else ["score-offline", "select-offline"])
