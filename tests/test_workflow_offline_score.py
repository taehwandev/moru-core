"""Offline workflow score and rank requests with dense multilingual fields."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import workflow_search as search


class OfflineFieldPoolTests(unittest.TestCase):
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
