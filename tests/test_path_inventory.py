"""The directory probe may select paths but never expand a caller's scope."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agent_exhaustive_scope import enumerate_route_pages
from agent_review_doc_references import _markdown_files
from support.native_probe_transport import NativeProbe


class RecursiveInventoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        available = patch.object(NativeProbe, "available", return_value=True)
        available.start()
        self.addCleanup(available.stop)

    def test_route_extensions_share_one_read_and_exclusions(self):
        base = self.root / "src/app"
        base.mkdir(parents=True)
        with patch.object(NativeProbe, "request", return_value={
            "paths": ["a/page.js", "page.tsx"], "count": 2,
        }) as query:
            self.assertEqual(enumerate_route_pages(self.root), ["src/app/a/page.js", "src/app/page.tsx"])
        query.assert_called_once_with("--workflow-query-probe", "path-inventory", {
            "root": str(base), "recursive": True, "patterns": ["page.tsx", "page.jsx", "page.ts", "page.js"],
            "exclude": [".git", ".next", "dist", "node_modules"],
        })

    def test_document_scan_accepts_component_order_and_hidden_names(self):
        names = [".hidden.md", "a/z.md", "a.md"]
        with patch.object(NativeProbe, "request", return_value={"paths": names, "count": 3}):
            self.assertEqual(_markdown_files(self.root), [self.root / name for name in names])

    def test_bad_batch_discards_all_rows_before_scanning_locally(self):
        (self.root / "actual.md").touch()
        (self.root / ".moru").mkdir()
        (self.root / ".moru/hidden.md").touch()
        for reply in (None, {}, {"count": 2, "paths": ["missing.md"]},
                      {"count": True, "paths": ["wrong.md"]},
                      *({"count": len(rows), "paths": rows} for rows in (
                          ["../x.md"], ["/a.md"], ["a/./b.md"], ["a//b.md"], [4],
                          [".moru/hidden.md"], ["a.py"], ["a.md", "a.md"], ["z.md", "a.md"]))):
            with self.subTest(reply=reply), patch.object(NativeProbe, "request", return_value=reply):
                self.assertEqual(_markdown_files(self.root), [self.root / "actual.md"])
