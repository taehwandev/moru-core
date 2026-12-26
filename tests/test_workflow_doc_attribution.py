"""Required document reason precedence and isolated completion transport."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import workflow_route as route


class AttributionTests(unittest.TestCase):
    def test_all_combinations_and_decline(self):
        rows = [[bool(mask & (1 << i)) for i in range(8)] for mask in range(256)]
        expected = [(mask & -mask).bit_length() - 1 if mask else 8 for mask in range(256)]
        with patch.object(route.NativeProbe, "request", return_value={"slots": expected}):
            self.assertIs(route._doc_reason_slots(rows), expected)
        with patch.object(route.NativeProbe, "request", return_value=None):
            self.assertEqual(route._doc_reason_slots(rows), expected)

    def test_rejects_wrong_precedence_and_malformed_batches(self):
        rows = [[True, True] + [False] * 6, [False] * 8]
        for reply in ([], {}, {"slots": [0, 8], "extra": True},
                      *({"slots": slots} for slots in ([True, 8], [False, 8], [0.0, 8],
                          [1, 8], [8, 8], [0, 0], [0, -1], [0, 9], [0], [0, 8, 8], None))):
            with self.subTest(reply=reply), patch.object(route.NativeProbe, "request", return_value=reply):
                result = route._doc_reason_slots(rows)
                self.assertEqual(result, [0, 8])
                if isinstance(reply, dict):
                    self.assertIsNot(result, reply.get("slots"))

    def test_missing_binary_and_batch_bounds(self):
        with patch.object(route.NativeProbe, "available", return_value=False), patch("subprocess.run") as run:
            self.assertEqual(route._doc_reason_slots([[False] * 8]), [8])
            run.assert_not_called()
        with patch.object(route.NativeProbe, "request") as request:
            self.assertEqual(route._doc_reason_slots([]), [])
            self.assertEqual(route._doc_reason_slots([[True] * 8] * 257), [0] * 257)
            request.assert_not_called()

    def test_transport_strips_ambient_environment(self):
        rows = [[False] * 7 + [True]]
        data = json.dumps({"schema_version": 1, "result": {"slots": [7]}}).encode()
        with patch.dict(os.environ, {"AMBIENT_CANARY": "test"}, clear=True), patch.object(
            route.NativeProbe, "available", return_value=True
        ), patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, data, b"")) as run:
            self.assertEqual(route._doc_reason_slots(rows), [7])
        self.assertEqual(run.call_args.args[0][-2:], ["--completion-probe", "workflow-doc-attribution"])
        self.assertNotIn("AMBIENT_CANARY", run.call_args.kwargs["env"])
        self.assertEqual(json.loads(run.call_args.kwargs["input"]), {"memberships": rows})

    def test_route_reasons_match_fallback_without_sending_labels(self):
        calls = []

        def probe(protocol, operation, payload, **kwargs):
            if operation == "workflow-doc-attribution":
                rows = payload["memberships"]
                calls.append(rows)
                self.assertEqual(set(payload), {"memberships"})
                self.assertTrue(all(len(row) == 8 and all(type(v) is bool for v in row) for row in rows))
                return {"slots": [next((i for i, v in enumerate(row) if v), 8) for row in rows]}
            return None

        with patch.object(route.NativeProbe, "request", return_value=None):
            expected = route.resolve_docs("feature", "android", [], request_classified=True)
        with patch.object(route.NativeProbe, "request", side_effect=probe):
            actual = route.resolve_docs("feature", "android", [], request_classified=True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(actual["required_doc_reasons"], expected["required_doc_reasons"])
