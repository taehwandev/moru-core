from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from workflow_search import search_docs_outcome
from workflow_wikimap import (
    WIKIMAP_COMMIT,
    WIKIMAP_SCRIPT,
    WIKIMAP_SHA256,
    WIKIMAP_VERSION,
    _WIKIMAP_INDEX_EXTENSIONS,
    _ensure_index,
    clear_wikimap_cache,
    search_wikimap,
)


class WorkflowWikimapTests(unittest.TestCase):
    def tearDown(self) -> None:
        clear_wikimap_cache()

    def test_vendor_source_is_pinned_with_license(self) -> None:
        digest = hashlib.sha256(WIKIMAP_SCRIPT.read_bytes()).hexdigest()
        license_text = (WIKIMAP_SCRIPT.parent / "LICENSE").read_text(encoding="utf-8")

        self.assertEqual("1.5.0", WIKIMAP_VERSION)
        self.assertEqual("ede03cd8ddb545b6b538237509516948fdf00174", WIKIMAP_COMMIT)
        self.assertEqual(WIKIMAP_SHA256, digest)
        self.assertIn("MIT License", license_text)
        self.assertIn("Copyright (c) 2026 Donghyun Ha", license_text)
        self.assertEqual(
            frozenset(
                ".adoc .gif .htm .html .jpeg .jpg .md .org .pdf .png .rst .svg .txt .webp".split()
            ),
            _WIKIMAP_INDEX_EXTENSIONS,
        )

    @unittest.skipUnless(os.environ.get("MORU_TEST_WIKIMAP_NATIVE") == "1", "requires native debug fixture")
    def test_real_native_refresh_and_search_match_python(self) -> None:
        import workflow_wikimap as adapter
        from native_pretool_support import environment, prepare
        from native_launcher_support import NATIVE

        self.assertTrue(NATIVE.is_file(), "test-only native fixture must be built first")
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            launcher, root = prepare(base)
            self.assertTrue(launcher.with_name("moru-hook-native").is_file())
            (root / "guide.md").write_text("# Guide\n\nretrieval 한글 rule\n", encoding="utf-8")
            env = environment(base)
            env["PATH"] = os.pathsep.join([str(Path(sys.executable).parent), *os.defpath.split(os.pathsep)])
            with patch.dict(os.environ, {**env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
                expected = search_wikimap(root, ["retrieval 한글"], 4)
            self.assertTrue(expected.results)
            # Keep the same corpus for both backends while forcing a cold refresh.
            (root / ".wikimap").rename(base / "python-reference-index")
            clear_wikimap_cache()
            original = adapter._native_run
            calls = []
            def observe(command, cwd):
                result = original(command, cwd)
                calls.append((command, result))
                return result
            with patch.dict(os.environ, env, clear=True), \
                    patch.object(adapter, "_native_run", side_effect=observe), \
                    patch.object(adapter, "_safe_results", side_effect=AssertionError("Python result shaping replay")):
                actual = search_wikimap(root, ["retrieval 한글"], 4)
                self.assertTrue((root / ".wikimap/index.db").is_file())
                self.assertFalse((root / "MAP.md").exists())
                _, completed = calls[-1]
                (root / ".wikimap/index.db").write_bytes(b"invalid database")
                failure = original(calls[0][0], root)
            self.assertEqual(["update", "search"], [argv[4] for argv, _ in calls])
            self.assertIsNotNone(completed, "normal search must execute through Rust")
            self.assertIsNotNone(calls[0][1], "cold refresh must execute through Rust")
            self.assertEqual(expected, actual)
            self.assertIsNotNone(failure, "native update must return the vendor failure")
            self.assertEqual(1, failure.returncode)

    def test_native_projection_still_checks_absolute_and_symlink_escape_paths(self) -> None:
        import workflow_wikimap as adapter

        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            root = base / "corpus"
            root.mkdir()
            (base / "outside.md").touch()
            (root / "escape.md").symlink_to(base / "outside.md")
            paths = ["guide.md", "escape.md", "../outside.md", str(base / "outside.md"), ""]
            rows = [{"path": path, "line": 3, "heading": "Guide", "score": 1.0,
                     "matched": [], "sources": ""} for path in paths]
            reply = {"projection": {"results": rows, "weak": True, "partial": False, "fused": True}}
            wrapped = subprocess.CompletedProcess([], 0, stdout=json.dumps(reply), stderr="")
            decoded = adapter._decode_native_run(wrapped)
            completed = adapter._ProjectedWikimapSearch([], decoded["projection"])
            with patch.object(adapter, "_ensure_index", return_value=""), \
                    patch.object(adapter, "_run", return_value=(completed, "")):
                actual = adapter.search_wikimap(root, ["guide"], 4)
            self.assertEqual([rows[0]], actual.results)
            self.assertTrue(actual.weak and actual.fused)
            self.assertFalse(actual.partial)

    def test_native_update_replays_only_after_prelaunch_decline(self) -> None:
        import workflow_wikimap as adapter

        root = ROOT
        command = [sys.executable, str(WIKIMAP_SCRIPT), "--root", str(root), "update", "--no-map"]
        for ignored in adapter.WIKIMAP_IGNORES:
            command.extend(("--ignore", ignored))
        normal = subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        completed = lambda code, stdout=b"": subprocess.CompletedProcess([], code, stdout=stdout, stderr=b"")
        cases = [
            (completed(125), 2, ""),
            (completed(2), 2, ""),
            (completed(1), 1, "wikimap process could not complete"),
            (completed(0, b"broken reply"), 1, "wikimap process could not complete"),
            (completed(0, b'{"code":2,"stdout":"","stderr":""}'), 1, "wikimap exited with status 2"),
            (subprocess.TimeoutExpired([], 17), 1, "wikimap process could not complete"),
        ]
        with patch.object(adapter.NativeProbe, "available", return_value=True), \
                patch.object(adapter.shutil, "which", return_value=sys.executable), \
                patch.object(adapter.os, "get_exec_path", return_value=["/usr/bin"]), \
                patch.object(adapter.locale, "getpreferredencoding", return_value="UTF-8"):
            for first, count, expected in cases:
                with self.subTest(first=first), patch.object(adapter.subprocess, "run", side_effect=[first, normal]) as ran:
                    _, error = adapter._run(command, root)
                    self.assertEqual(expected, error)
                    self.assertEqual(count, ran.call_count)
                    self.assertEqual("update-v1", ran.call_args_list[0].args[0][-1])
                    if count == 2:
                        self.assertEqual(command, ran.call_args.args[0])
            token = adapter.READ_ONLY_LOOKUP.set(True)
            try:
                with patch.object(adapter.subprocess, "run", side_effect=AssertionError("unexpected probe")):
                    self.assertIsNone(adapter._native_run(command, root))
            finally:
                adapter.READ_ONLY_LOOKUP.reset(token)

    def test_adapter_invokes_only_update_and_search_commands(self) -> None:
        payload = {
            "results": [
                {
                    "path": "guide.md",
                    "line": 3,
                    "heading": "Guide",
                    "score": 1.0,
                    "matched": ["retrieval rule"],
                    "sources": "1/1",
                }
            ]
        }
        completed_update = subprocess.CompletedProcess([], 0, stdout="updated", stderr="")
        completed_search = subprocess.CompletedProcess([], 0, stdout=json.dumps(payload), stderr="")

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "guide.md").write_text("# Guide\n\nretrieval rule\n", encoding="utf-8")
            with patch(
                "workflow_wikimap._run",
                side_effect=[(completed_update, ""), (completed_search, "")],
            ) as run:
                outcome = search_wikimap(root, ["retrieval rule"], max_results=4)

        commands = [call.args[0] for call in run.call_args_list]
        self.assertTrue(outcome.available)
        self.assertEqual(["update", "search"], [command[4] for command in commands])
        flattened = " ".join(part for command in commands for part in command)
        for forbidden in ("install", "migrate", "--hook", "import-graphify", "note"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, flattened)

    def test_checksum_failure_uses_legacy_recovery_scorer(self) -> None:
        with patch(
            "workflow_search.search_wikimap",
            return_value=type(
                "Unavailable",
                (),
                {
                    "available": False,
                    "error": "pinned wikimap source checksum does not match",
                },
            )(),
        ):
            outcome = search_docs_outcome(ROOT, "documentation update", max_results=4)

        self.assertEqual("legacy", outcome.backend)
        self.assertIn("checksum", outcome.fallback_reason)
        self.assertTrue(outcome.results)
        self.assertTrue(all(item["search_backend"] == "legacy" for item in outcome.results))


class IndexRefreshIsSkippedOnlyWhenNothingChangedTests(unittest.TestCase):
    """Every hook is its own process, so the in-process cache saved the next
    one nothing: each `start` spent about 90 ms deciding that an incremental
    index had nothing to do.

    Skipping that is only safe while a skipped refresh is indistinguishable
    from a run one, so each test here is a way the corpus can change.
    """

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / ".moru").mkdir()
        (self.root / ".wikimap").mkdir()
        (self.root / ".wikimap" / "index.db").write_bytes(b"index")
        (self.root / "docs").mkdir()
        (self.root / "docs" / "one.md").write_text("# one\n", encoding="utf-8")
        clear_wikimap_cache()

    def tearDown(self) -> None:
        clear_wikimap_cache()

    def _refresh(self) -> bool:
        """Run the refresh and report whether it reached the subprocess."""

        clear_wikimap_cache()
        with patch("workflow_wikimap._run", return_value=(None, "")) as ran:
            error = _ensure_index(str(self.root))
        self.assertEqual("", error)
        return bool(ran.call_count)

    def test_the_first_refresh_runs(self) -> None:
        self.assertTrue(self._refresh())

    def test_a_second_hook_skips_it(self) -> None:
        self._refresh()

        self.assertFalse(self._refresh())

    def test_native_signature_is_used_and_invalid_reply_keeps_index_check(self) -> None:
        signature = "a" * 64
        with patch("workflow_wikimap.NativeProbe.available", return_value=True), patch(
            "workflow_wikimap.NativeProbe.request", return_value={"signature": signature}
        ) as request:
            self.assertTrue(self._refresh())
            self.assertFalse(self._refresh())
        self.assertEqual(
            ["wikimap-index-signature", "wikimap-index-signature"],
            [call.args[1] for call in request.call_args_list],
        )
        (self.root / ".wikimap" / "index.db").unlink()
        with patch("workflow_wikimap.NativeProbe.available", return_value=True), patch(
            "workflow_wikimap.NativeProbe.request", return_value={"signature": "invalid"}
        ):
            self.assertTrue(self._refresh())

    def test_a_changed_document_refreshes(self) -> None:
        self._refresh()
        (self.root / "docs" / "one.md").write_text("# one, edited\n", encoding="utf-8")

        self.assertTrue(self._refresh())

    def test_a_new_document_refreshes(self) -> None:
        self._refresh()
        (self.root / "docs" / "two.md").write_text("# two\n", encoding="utf-8")

        self.assertTrue(self._refresh())

    def test_a_removed_document_refreshes(self) -> None:
        (self.root / "docs" / "two.md").write_text("# two\n", encoding="utf-8")
        self._refresh()
        (self.root / "docs" / "two.md").unlink()

        self.assertTrue(self._refresh())

    def test_a_changed_non_indexable_file_does_not_refresh(self) -> None:
        source = self.root / "module.py"
        source.write_text("VALUE = 1\n", encoding="utf-8")
        self._refresh()

        source.write_text("VALUE = 2\n", encoding="utf-8")

        self.assertFalse(self._refresh())

    def test_a_generated_map_does_not_refresh(self) -> None:
        self._refresh()

        (self.root / "MAP.md").write_text("# Generated map\n", encoding="utf-8")

        self.assertFalse(self._refresh())

    def test_a_document_in_a_vendor_ignored_directory_does_not_refresh(self) -> None:
        self._refresh()
        ignored = self.root / "node_modules" / "package"
        ignored.mkdir(parents=True)

        (ignored / "README.md").write_text("# Dependency docs\n", encoding="utf-8")

        self.assertFalse(self._refresh())

    def test_a_changed_ignore_control_refreshes(self) -> None:
        ignore_control = self.root / ".wikimapignore"
        ignore_control.write_text("drafts\n", encoding="utf-8")
        self._refresh()

        ignore_control.write_text("archive\n", encoding="utf-8")

        self.assertTrue(self._refresh())

    def test_deleting_the_index_refreshes(self) -> None:
        """Removing it is how a person asks for a rebuild."""

        self._refresh()
        (self.root / ".wikimap" / "index.db").unlink()

        self.assertTrue(self._refresh())

    def test_the_receipt_does_not_invalidate_itself(self) -> None:
        """The refresh writes the index, so the signature must not describe it.

        Digesting the index file's own size and time made every receipt stale
        the moment it was written, and the skip never once happened.
        """

        self._refresh()
        (self.root / ".wikimap" / "index.db").write_bytes(b"index, rewritten by the update")

        self.assertFalse(self._refresh())

    def test_a_project_with_no_run_state_always_refreshes(self) -> None:
        """No `.moru` means nowhere to write a receipt, so nothing is skipped."""

        with tempfile.TemporaryDirectory() as bare:
            root = Path(bare)
            (root / ".wikimap").mkdir()
            (root / ".wikimap" / "index.db").write_bytes(b"index")
            for _ in range(2):
                clear_wikimap_cache()
                with patch("workflow_wikimap._run", return_value=(None, "")) as ran:
                    _ensure_index(str(root))
                self.assertTrue(ran.call_count)

    def test_a_failed_refresh_records_nothing(self) -> None:
        """A receipt for a refresh that failed would skip the retry."""

        clear_wikimap_cache()
        with patch("workflow_wikimap._run", return_value=(None, "wikimap exited with status 1")):
            self.assertNotEqual("", _ensure_index(str(self.root)))

        self.assertTrue(self._refresh())


class WikimapCorpusIgnoreTests(unittest.TestCase):
    """`.wikimapignore` must hide publications without hiding guidance.

    Wikimap ranks by information content, so a term rare in the corpus carries
    the weight. The guidance library is English, which left the two Korean
    publications as the entire Korean corpus: every Korean request ranked them
    first and pulled their markdown neighbours in behind them.
    """

    @staticmethod
    def _vendor():
        spec = importlib.util.spec_from_file_location(
            "vendor_wikimap_for_tests", WIKIMAP_SCRIPT
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def setUp(self) -> None:
        vendor = self._vendor()
        self.is_ignored = vendor.is_ignored
        self.patterns = vendor.load_ignore_patterns(ROOT)

    def _ignored(self, relative: str) -> bool:
        return self.is_ignored(
            tuple(Path(relative).parts), Path(relative).as_posix(), self.patterns
        )

    def test_publications_samples_and_scaffolds_are_excluded(self) -> None:
        for relative in (
            "README.ko.md",
            "docs/ko/update-moru.md",
            "docs/ko/moru-core-roadmap.md",
            "docs/minimal-workflow/prd.md",
            "docs/work-surface-resolution/spec.md",
            "templates/use-moru-prompt.md",
        ):
            with self.subTest(relative=relative):
                self.assertTrue(self._ignored(relative))

    def test_no_routable_document_is_excluded(self) -> None:
        """An ignore entry that hid a routed card would break retrieval silently."""

        from workflow_catalog import (
            CONCERNS,
            CORE_DOCS,
            PLATFORM_CONCERNS,
            PLATFORMS,
        )

        routable = {
            *CORE_DOCS,
            *(doc for docs in CONCERNS.values() for doc in docs),
            *(doc for docs in PLATFORMS.values() for doc in docs),
            *(doc for docs in PLATFORM_CONCERNS.values() for doc in docs),
        }
        for doc in sorted(routable):
            with self.subTest(doc=doc):
                self.assertFalse(self._ignored(doc))

    def test_korean_concern_query_expands_to_concern_docs_and_deduplicates_sections(self) -> None:
        from workflow_search import _wikimap_results, search_docs

        results = search_docs(ROOT, "릴리스 버전 태그 규칙", max_results=5)
        paths = [str(item["path"]) for item in results]
        self.assertIn("common/skills/release-versioning/SKILL.md", paths)
        self.assertNotIn("README.ko.md", paths)

        deduped = _wikimap_results(
            ROOT,
            [
                {"path": "AGENTS.md", "line": 10, "heading": "Priority And Scope"},
                {"path": "AGENTS.md", "line": 40, "heading": "Required Work Lifecycle"},
            ],
            matched_facets=[],
            doc_boosts={},
            max_results=5,
        )
        self.assertEqual(1, len(deduped))
        self.assertEqual(10, deduped[0]["line"])

    def test_pointer_entrypoint_corpus_vote_persists_across_cache_clear(self) -> None:
        import workflow_doc_resolution

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".moru").mkdir()
            for idx in range(22):
                skill = root / "common" / "skills" / f"skill-{idx}" / "SKILL.md"
                skill.parent.mkdir(parents=True)
                rel = skill.relative_to(root).as_posix()
                skill.write_text(
                    f"---\nname: skill-{idx}\n---\n# Skill {idx}\nUse when routed to {rel}. Detailed in references/current-guidance.md.\n",
                    encoding="utf-8",
                )
            workflow_doc_resolution._corpus_vote.cache_clear()
            winner1, corpus1 = workflow_doc_resolution._corpus_vote(str(root))
            self.assertTrue(winner1)
            cache_file = root / ".moru" / "cache" / "pointer-entrypoints.json"
            self.assertTrue(cache_file.is_file())

            workflow_doc_resolution._corpus_vote.cache_clear()
            with patch("workflow_doc_resolution._normalised_body", side_effect=AssertionError("should use disk cache")):
                winner2, corpus2 = workflow_doc_resolution._corpus_vote(str(root))
            self.assertEqual(winner1, winner2)
            self.assertEqual(dict(corpus1), dict(corpus2))


if __name__ == "__main__":
    unittest.main()
