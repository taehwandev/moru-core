from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock


TOOL_DIR = Path(__file__).resolve().parents[1] / "scripts" / "figma-handoff"
sys.path.insert(0, str(TOOL_DIR))

from figma_cli import FigmaHandoffCli


class FigmaCliFailureTests(unittest.TestCase):
    def test_failed_authenticated_fetch_reports_safe_cause(self) -> None:
        cases = (
            (
                urllib.error.HTTPError(
                    "https://api.figma.com/v1/files/FILE/nodes",
                    403,
                    "Forbidden",
                    {},
                    io.BytesIO(b"private-response-body"),
                ),
                "Figma API failed (403).",
            ),
            (
                urllib.error.URLError("private-network-detail"),
                "Figma API request failed (network error).",
            ),
        )
        for error, expected_cause in cases:
            with self.subTest(cause=expected_cause), tempfile.TemporaryDirectory() as temporary:
                stderr = io.StringIO()
                opener = mock.Mock()
                opener.open.side_effect = error
                with mock.patch.dict(os.environ, {"FIGMA_TOKEN": "synthetic-token"}), mock.patch(
                    "figma_api.urllib.request.build_opener", return_value=opener
                ), mock.patch("figma_api.time.sleep"), contextlib.redirect_stderr(stderr):
                    exit_code = FigmaHandoffCli().run([
                        "--url", "https://www.figma.com/design/FILE/Example?node-id=1-2",
                        "--out", temporary,
                        "--name", "failed-node",
                        "--max-flow-depth", "0",
                    ])

                self.assertEqual(exit_code, 1)
                self.assertIn(expected_cause, stderr.getvalue())
                self.assertIn("Figma start node 1:2 was not fetched", stderr.getvalue())
                for private_value in ("synthetic-token", "private-response-body", "private-network-detail"):
                    self.assertNotIn(private_value, stderr.getvalue())
                request = opener.open.call_args.args[0]
                self.assertEqual(request.full_url, "https://api.figma.com/v1/files/FILE/nodes?ids=1%3A2")
                self.assertEqual(request.get_header("X-figma-token"), "synthetic-token")
                raw_nodes = Path(temporary) / "failed-node" / "raw" / "nodes.json"
                self.assertEqual(json.loads(raw_nodes.read_text()), [])
                self.assertFalse((raw_nodes.parent.parent / "manifest.json").exists())


class PreparedCliSelectionTests(unittest.TestCase):
    def test_frame_eligibility_is_exact_and_preserves_document_order(self):
        from figma_cli import _frame_render_ids

        documents = {
            "a": {"type": "FRAME"},
            "b": {"type": "frame"},
            "c": {"type": "TEXT"},
            "d": {"type": "RECTANGLE"},
            "e": {},
        }
        for receipt in (None, [0, 3], [3, 0]):
            with self.subTest(receipt=receipt), mock.patch(
                "figma_native_probe.extraction_rows", return_value=receipt
            ) as probe:
                self.assertEqual(_frame_render_ids(documents), ["a", "d"])
                self.assertEqual(probe.call_args.args[:2],
                                 ("figma-frame-eligibility", ["FRAME", None, "TEXT", "RECTANGLE", None]))

    def test_style_plan_reuses_loaded_documents_and_preserves_missing_duplicates(self):
        from figma_cli import _style_details

        named = {"meta": {"styles": [{"node_id": key} for key in ("1-1", "1:2", "1-2", "1:1")]}}
        documents = {"1:1": {"name": "existing"}}
        for receipt in (None, [1, 2], [1, 1]):
            metadata = mock.Mock()
            metadata.style_node_details.return_value = {"1:2": {"name": "fetched"}}
            warnings = []
            with self.subTest(receipt=receipt), mock.patch(
                "figma_native_probe.extraction_rows", return_value=receipt
            ) as probe:
                result = _style_details(metadata, "file", named, documents, warnings)
                self.assertEqual(list(result.items()), [
                    ("1:1", {"name": "existing"}), ("1:2", {"name": "fetched"}),
                ])
                metadata.style_node_details.assert_called_once_with("file", ["1:2", "1:2"], warnings)
                self.assertEqual(probe.call_args.args[:2],
                                 ("figma-style-missing", [False, True, True, False]))

if __name__ == "__main__":
    unittest.main()
