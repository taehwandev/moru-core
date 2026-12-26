"""The directory probe may select paths but never expand a caller's scope."""
import sys
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agent_exhaustive_scope import enumerate_route_pages
from agent_review_doc_references import _markdown_files
from check_android_external_skill_manifest import actual_files
from check_react_rn_external_skill_manifest import _source_paths
from support.native_probe_transport import NativeProbe
from support.path_inventory import ordered_paths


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

    def test_manifests_keep_local_file_and_content_checks(self):
        for name in ("a/SKILL.md", "a/references/r.txt", "other"):
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.touch()
        replies = [{"count": 3, "paths": ["a/SKILL.md", "a/references/r.txt", "other"]},
                   {"count": 1, "paths": ["a/SKILL.md"]}]
        with patch.object(NativeProbe, "request", side_effect=replies) as probe:
            self.assertEqual(actual_files(self.root), {"a/SKILL.md", "a/references/r.txt"})
            self.assertEqual(_source_paths(self.root), {
                "a/SKILL.md": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"})
        self.assertEqual([call.args[2]["patterns"] for call in probe.call_args_list], [["*"], ["SKILL.md"]])

    def test_flat_reader_rejects_nested_rows_and_preserves_missing_directory_errors(self):
        (self.root / "real.json").touch()
        with patch("support.path_inventory._eligible", return_value=True), patch.object(
            NativeProbe, "request", return_value={"paths": ["a/fake.json"], "count": 1}
        ):
            self.assertEqual(ordered_paths(self.root, "*.json"), [self.root / "real.json"])
            self.assertEqual(ordered_paths(self.root / "missing", "*.json"), [])
            with self.assertRaises(FileNotFoundError):
                ordered_paths(self.root / "missing")

    def test_large_mailbox_still_rejects_oversized_and_symlinked_entries(self):
        from agent_mailbox_store import _json_files

        link = self.root / "item.json"
        link.symlink_to(self.root / "missing")
        with patch("support.path_inventory._eligible", return_value=True), patch.object(
            NativeProbe, "request", side_effect=[
                {"paths": ["item.json"], "count": 1},
                {"paths": [f"{i:03}.json" for i in range(129)], "count": 129},
            ]
        ):
            with self.assertRaises(OSError):
                _json_files(self.root)
            with self.assertRaises(RuntimeError):
                _json_files(self.root)

    def test_hq_stems_are_bounded_to_the_requested_queue(self):
        from support.path_inventory import request_stems

        for name in ("subreq-a.json", "subreq-a.processed.json", "delreq-b.json"):
            (self.root / name).touch()
        with patch.object(Path, "stat", return_value=SimpleNamespace(st_size=8192, st_mode=0o40700)), patch.object(
            NativeProbe, "request", side_effect=[
                {"stems": ["subreq-c"], "count": 1},
                {"stems": ["delreq-b"], "count": 1},
                {"stems": ["subreq-c/escape"], "count": 1},
            ]
        ):
            self.assertEqual(request_stems(self.root, "subreq-"), ["subreq-c"])
            self.assertEqual(request_stems(self.root, "subreq-"), ["subreq-a"])
            self.assertEqual(request_stems(self.root, "subreq-"), ["subreq-a"])

    def test_staged_count_accepts_only_bounded_integer_and_falls_back_on_links(self):
        from agent_skill_state import json_count

        (self.root / "real.json").touch()
        (self.root / "folder.json").mkdir()
        (self.root / "link.json").symlink_to("real.json")
        with patch("support.path_inventory._eligible", return_value=True), patch.object(
            NativeProbe, "request", side_effect=[
                {"count": 7}, {"count": True}, {"count": -1}, {"count": 32769}, None,
            ]
        ) as query:
            self.assertEqual(json_count(self.root), 7)
            self.assertEqual(query.call_args.args[2]["projection"], "json_file_count")
            for _ in range(4):
                self.assertEqual(json_count(self.root), 2)

    def test_review_files_fall_back_to_is_file_for_linked_siblings(self):
        from support.path_inventory import regular_files

        (self.root / "one.rs").touch()
        (self.root / "dir.rs").mkdir()
        (self.root / "two.rs").symlink_to("one.rs")
        with patch("support.path_inventory._eligible", return_value=True), patch.object(
            NativeProbe, "request", side_effect=[{"paths": ["sample.rs"], "count": 1}, None]
        ):
            self.assertEqual(regular_files(self.root), [self.root / "sample.rs"])
            self.assertEqual(sorted(p.name for p in regular_files(self.root)), ["one.rs", "two.rs"])

    def test_static_page_fingerprint_keeps_the_root_and_source_passes(self):
        from page_verify.verify_evidence import project_fingerprint

        (self.root / "index.html").write_bytes(b"page")
        (self.root / "src").mkdir()
        (self.root / "src/a.js").write_bytes(b"script")
        with patch.object(NativeProbe, "available", return_value=False):
            expected = project_fingerprint(self.root)
        with patch.object(NativeProbe, "request", side_effect=[
            None,  # Decline the fused fingerprint so both inventory passes run.
            {"paths": ["index.html", "src/a.js"], "count": 2}, {"paths": ["a.js"], "count": 1},
        ]) as query:
            self.assertEqual(project_fingerprint(self.root), expected)
            fingerprint, *inventory = query.call_args_list
            self.assertEqual(fingerprint.args, ("--completion-probe", "page-verify-project-fingerprint",
                                                {"project": str(self.root), "build_root": "auto"}))
            self.assertEqual([call.args[1] for call in inventory], ["path-inventory"] * 2)
            self.assertEqual([call.args[2]["root"] for call in inventory],
                             [str(self.root), str(self.root / "src")])

    def test_relative_path_and_small_flat_directory_do_not_spawn(self):
        with patch.object(NativeProbe, "request") as probe:
            self.assertEqual(ordered_paths(Path("no-such-folder"), "*.json"), [])
            mode = self.root.stat().st_mode
            with patch.object(Path, "stat") as stat:
                stat.return_value.st_mode = mode
                stat.return_value.st_size = 128
                self.assertEqual(ordered_paths(self.root, "*.json"), [])
        probe.assert_not_called()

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
