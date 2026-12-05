"""The document graph is rebuilt only when the documents change.

Every hook that validates a workflow builds this graph, and each hook is its
own process, so the per-process ``lru_cache`` never helped the next one: a
lifecycle paid the build once in ``start`` and again in ``review``.

The key is the documents themselves -- their paths, identities, sizes and
modification/change times -- and deliberately not a worktree signature.
Between a start and the review that follows it an agent has edited source,
so a worktree key would miss every time it mattered.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import workflow_doc_graph_build as build
import workflow_doc_graph_cache as cache
import workflow_doc_graph as route_graph


class DocGraphCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        build.clear_doc_graph_cache()
        self.addCleanup(build.clear_doc_graph_cache)

    def _project(self, directory: str, *, state: bool = True) -> Path:
        project = Path(directory)
        project.mkdir(exist_ok=True)
        (project / ".moru").mkdir() if state else None
        (project / "AGENTS.md").write_text("# guide\n\nsee [other](other.md)\n", encoding="utf-8")
        (project / "other.md").write_text("# other\n", encoding="utf-8")
        return project

    def _cache(self, project: Path) -> Path:
        return project / ".moru" / "cache" / "doc-graph"

    def test_native_graph_tokens_share_the_normal_edge_resolution(self) -> None:
        import workflow_doc_graph_refs as refs

        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)
            (project / "AGENTS.md").write_text(
                "---\nrequires: other.md\n---\nSee [other](other.md) and `other.md`.\n",
                encoding="utf-8",
            )
            docs = {"AGENTS.md", "other.md"}
            with patch.object(refs.NativeProbe, "available", return_value=False):
                expected = build._graph_for(project, docs)
            rows = [
                {"links": ["other.md"], "inline": ["other.md"],
                 "relations": [["frontmatter:requires", "other.md"]]},
                {"links": [], "inline": [], "relations": []},
            ]
            with patch.object(refs.NativeProbe, "available", return_value=True), patch.object(
                refs.NativeProbe, "request", return_value={"rows": rows},
            ) as request:
                self.assertEqual(expected, build._graph_for(project, docs))
                request.assert_called_once()
                self.assertEqual("raw-document-refs", request.call_args.args[1])
                self.assertEqual(request.call_args.args[2], {
                    "root": directory, "paths": ["AGENTS.md", "other.md"],
                })
                rows[0] = {"links": [None], "inline": [], "relations": []}
                self.assertEqual(expected, build._graph_for(project, docs))

    def test_native_cache_key_uses_the_ordered_document_and_rules_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._project(directory)
            files = {"other.md", "AGENTS.md"}
            with patch.object(cache.NativeProbe, "available", return_value=False):
                expected = cache.document_key(root, files)
            with patch.object(cache.NativeProbe, "available", return_value=True), patch.object(
                cache.NativeProbe, "request", return_value={"key": expected},
            ) as request:
                self.assertEqual(expected, cache.document_key(root, files))
                request.assert_called_once_with("--workflow-query-probe", "doc-graph-cache-key", {
                    "root": directory, "paths": [*sorted(files), cache.RULES_FILE],
                    "builder": cache._builder_digest(),
                })
                request.return_value = {"key": "invalid"}
                self.assertEqual(expected, cache.document_key(root, files))

    def test_a_second_build_of_unchanged_documents_does_not_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)

            first = build.build_doc_graph(project)
            build.clear_doc_graph_cache()
            with patch.object(build, "_graph_for", side_effect=AssertionError("rebuilt")):
                second = build.build_doc_graph(project)

        self.assertEqual(first, second)

    def test_a_changed_document_is_rebuilt(self) -> None:
        """A document's metadata changes when new graph input is written."""

        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)
            build.build_doc_graph(project)
            build.clear_doc_graph_cache()
            (project / "other.md").write_text(
                "# other\n\nsee [guide](AGENTS.md)\n", encoding="utf-8"
            )

            rebuilt = build.build_doc_graph(project)

        self.assertTrue(rebuilt["other.md"], "the new link should be an edge")


    def test_an_edit_that_keeps_the_size_is_still_a_change(self) -> None:
        """Size alone would serve a stale graph for a same-length edit.

        `alpha.md` and `omega.md` are the same length, so the two versions of
        the document are byte-for-byte the same size and differ only in where
        the link points.
        """

        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)
            (project / "alpha.md").write_text("# alpha\n", encoding="utf-8")
            (project / "omega.md").write_text("# omega\n", encoding="utf-8")
            (project / "other.md").write_text("[x](alpha.md)\n", encoding="utf-8")
            first = build.build_doc_graph(project)
            build.clear_doc_graph_cache()

            rewritten = "[x](omega.md)\n"
            self.assertEqual(
                len(rewritten.encode()), (project / "other.md").stat().st_size
            )
            (project / "other.md").write_text(rewritten, encoding="utf-8")
            second = build.build_doc_graph(project)

        self.assertEqual({"alpha.md"}, {edge["target"] for edge in first["other.md"]})
        self.assertEqual({"omega.md"}, {edge["target"] for edge in second["other.md"]})

    def test_a_same_size_edit_with_restored_mtime_rebuilds_the_stored_graph(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)
            (project / "alpha.md").write_text("# alpha\n", encoding="utf-8")
            (project / "omega.md").write_text("# omega\n", encoding="utf-8")
            document = project / "other.md"
            document.write_text("[x](alpha.md)\n", encoding="utf-8")
            first = build.build_doc_graph(project)
            self.assertTrue(list(self._cache(project).glob("*.json")))
            build.clear_doc_graph_cache()
            before = document.stat()

            # Some filesystems expose ctime at whole-second precision. Wait
            # across that boundary so this is a real metadata change there too.
            while time.time_ns() // 1_000_000_000 <= before.st_ctime_ns // 1_000_000_000:
                time.sleep(0.01)
            document.write_text("[x](omega.md)\n", encoding="utf-8")
            os.utime(document, ns=(before.st_atime_ns, before.st_mtime_ns))
            after = document.stat()
            self.assertEqual(before.st_size, after.st_size)
            self.assertEqual(before.st_mtime_ns, after.st_mtime_ns)
            self.assertEqual(before.st_ino, after.st_ino)
            self.assertNotEqual(before.st_ctime_ns, after.st_ctime_ns)
            second = build.build_doc_graph(project)

        self.assertEqual({"alpha.md"}, {edge["target"] for edge in first["other.md"]})
        self.assertEqual({"omega.md"}, {edge["target"] for edge in second["other.md"]})

    def test_an_atomic_replacement_with_matching_size_and_mtime_rebuilds(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)
            (project / "alpha.md").write_text("# alpha\n", encoding="utf-8")
            (project / "omega.md").write_text("# omega\n", encoding="utf-8")
            document = project / "other.md"
            document.write_text("[x](alpha.md)\n", encoding="utf-8")
            first = build.build_doc_graph(project)
            self.assertTrue(list(self._cache(project).glob("*.json")))
            build.clear_doc_graph_cache()
            before = document.stat()

            replacement = project / "other.tmp"
            replacement.write_text("[x](omega.md)\n", encoding="utf-8")
            os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
            replacement.replace(document)
            after = document.stat()
            self.assertEqual(before.st_size, after.st_size)
            self.assertEqual(before.st_mtime_ns, after.st_mtime_ns)
            self.assertNotEqual(before.st_ino, after.st_ino)
            second = build.build_doc_graph(project)

        self.assertEqual({"alpha.md"}, {edge["target"] for edge in first["other.md"]})
        self.assertEqual({"omega.md"}, {edge["target"] for edge in second["other.md"]})

    def test_a_different_device_or_inode_invalidates_matching_timestamps(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)
            document = project / "other.md"
            before = document.stat()
            first = cache.document_key(project, {"other.md"})
            original_stat = Path.stat
            for identity in ("st_dev", "st_ino"):
                with self.subTest(identity=identity):
                    metadata = SimpleNamespace(
                        st_size=before.st_size,
                        st_mtime_ns=before.st_mtime_ns,
                        st_ctime_ns=before.st_ctime_ns,
                        st_dev=before.st_dev,
                        st_ino=before.st_ino,
                        st_mode=before.st_mode,
                    )
                    setattr(metadata, identity, getattr(metadata, identity) + 1)

                    def stat(path: Path, *args: object, **kwargs: object) -> object:
                        if path == document:
                            return metadata
                        return original_stat(path, *args, **kwargs)

                    with patch.object(Path, "stat", stat):
                        changed = cache.document_key(project, {"other.md"})
                    self.assertNotEqual(first, changed)

    def test_keying_unchanged_documents_does_not_open_their_contents(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)
            docs = build._markdown_docs(project)
            # Versioning builder code is independent of corpus metadata.
            cache._builder_digest()
            with patch.object(Path, "open", side_effect=AssertionError("opened content")):
                first = cache.document_key(project, docs)
                second = cache.document_key(project, docs)

        self.assertTrue(first)
        self.assertEqual(first, second)

    def test_a_new_document_is_rebuilt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)
            build.build_doc_graph(project)
            build.clear_doc_graph_cache()
            (project / "third.md").write_text("# third\n", encoding="utf-8")

            rebuilt = build.build_doc_graph(project)

        self.assertIn("third.md", rebuilt)


    def test_a_changed_surface_rule_is_rebuilt(self) -> None:
        """The graph is built from the rules file too, not only the documents.

        `doc_set`, request-intent and path-surface rules all add edges. Keying
        on the documents alone served a stale graph: the rules changed, the
        graph changed, and the key did not.
        """

        from workflow_doc_surfaces import RULES_FILE

        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)
            (project / "alpha.md").write_text("# alpha\n", encoding="utf-8")
            (project / "omega.md").write_text("# omega\n", encoding="utf-8")
            rules = project / RULES_FILE
            rules.write_text(
                json.dumps({"schema_version": 1, "doc_sets": {}}), encoding="utf-8"
            )
            before = build.build_doc_graph(project)
            build.clear_doc_graph_cache()

            rules.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "doc_sets": {},
                        "path_surfaces": [
                            {"name": "pair", "paths": ["src/**"], "docs": ["alpha.md", "omega.md"]}
                        ],
                    }
                ),
                encoding="utf-8",
            )
            after = build.build_doc_graph(project)

        # The pair rule adds an edge in each direction, on top of whatever the
        # fixture's own document links contribute.
        self.assertEqual(
            sum(len(edges) for edges in before.values()) + 2,
            sum(len(edges) for edges in after.values()),
        )
        self.assertEqual({"omega.md"}, {edge["target"] for edge in after["alpha.md"]})

    def test_a_project_with_no_surface_rules_still_caches(self) -> None:
        """Having none is a state, not a reason to stop caching."""

        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)

            first = build.build_doc_graph(project)
            build.clear_doc_graph_cache()
            with patch.object(build, "_graph_for", side_effect=AssertionError("rebuilt")):
                second = build.build_doc_graph(project)

        self.assertEqual(first, second)


    def test_a_symlinked_document_tracks_what_it_points_at(self) -> None:
        """The build reads through the link, so the key must too.

        Two tracked documents in this repository are symlinks into a pruned
        directory, whose targets a walk never visits. With the link's own
        `lstat` as the key, editing one of those targets changed the graph and
        not the key.
        """

        with tempfile.TemporaryDirectory() as directory:
            outside = Path(directory) / "outside"
            outside.mkdir()
            shared = outside / "shared.md"
            shared.write_text("[x](AGENTS.md)\n", encoding="utf-8")
            project = self._project(str(Path(directory) / "proj"))
            (project / "link.md").symlink_to(shared)

            before = build.build_doc_graph(project)
            build.clear_doc_graph_cache()
            shared.write_text("[x](other.md)\n", encoding="utf-8")
            after = build.build_doc_graph(project)

        self.assertEqual({"AGENTS.md"}, {edge["target"] for edge in before["link.md"]})
        self.assertEqual({"other.md"}, {edge["target"] for edge in after["link.md"]})

    def test_a_retargeted_link_is_a_change(self) -> None:
        """Where it points is the only thing that differs here.

        The two targets are given the same size and the same modification
        time, so following the link produces identical stats and only the
        link's own target distinguishes the two graphs.
        """

        import os

        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)
            alpha = project / "alpha.md"
            omega = project / "omega.md"
            alpha.write_text("[a](AGENTS.md)\n", encoding="utf-8")
            omega.write_text("[o](AGENTS.md)\n", encoding="utf-8")
            stat = alpha.stat()
            os.utime(omega, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            self.assertEqual(alpha.stat().st_size, omega.stat().st_size)
            self.assertEqual(alpha.stat().st_mtime_ns, omega.stat().st_mtime_ns)

            link = project / "link.md"
            link.symlink_to("alpha.md")
            first = cache.document_key(project, build._markdown_docs(project))

            link.unlink()
            link.symlink_to("omega.md")
            second = cache.document_key(project, build._markdown_docs(project))

        self.assertNotEqual(first, second)

    def test_a_broken_link_does_not_disable_the_cache(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)
            (project / "link.md").symlink_to("nowhere.md")

            first = build.build_doc_graph(project)
            build.clear_doc_graph_cache()
            with patch.object(build, "_graph_for", side_effect=AssertionError("rebuilt")):
                second = build.build_doc_graph(project)

        self.assertEqual(first, second)


    def test_a_link_that_vanishes_mid_key_does_not_fail_the_build(self) -> None:
        """Reading the key is two filesystem calls, and a link can go between.

        Every other failure in this module falls back to building. An
        unguarded `readlink` would have made the cache the one thing able to
        fail a hook.
        """

        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)
            (project / "link.md").symlink_to("AGENTS.md")

            with patch.object(cache.os, "readlink", side_effect=OSError("vanished")):
                key = cache.document_key(project, build._markdown_docs(project))
                build.clear_doc_graph_cache()
                graph = build.build_doc_graph(project)

            # Asserted inside the temporary directory: outside it, the path is
            # gone and `exists()` is False whatever the code did.
            #
            # An empty key names no generation, so nothing may be stored under
            # it. Checked by listing rather than globbing, because a `""` key
            # writes a file literally named `.json`, which `*.json` does not
            # match and the retention would therefore never remove.
            self.assertFalse(self._cache(project).exists())

        self.assertEqual("", key)
        self.assertIn("AGENTS.md", graph)

    def test_a_changed_builder_invalidates_every_generation(self) -> None:
        """A graph built by older code must not be served after it changes."""

        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)
            docs = build._markdown_docs(project)
            first = cache.document_key(project, docs)

            with patch.object(cache, "_builder_digest", return_value="a-later-builder"):
                second = cache.document_key(project, docs)

        self.assertNotEqual(first, second)

    def test_required_dependency_walk_does_not_build_the_corpus_graph(self) -> None:
        """Routing follows explicit dependencies without scanning all documents."""

        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / "source.md").write_text(
                "---\nrequires_docs:\n  - child.md\n---\n\n"
                "[optional neighbor](unrelated.md)\n",
                encoding="utf-8",
            )
            (project / "child.md").write_text(
                "---\nrequires: [nested.md]\n---\n",
                encoding="utf-8",
            )
            (project / "nested.md").write_text("# nested\n", encoding="utf-8")
            (project / "unrelated.md").write_text("# unrelated\n", encoding="utf-8")

            with patch.object(
                route_graph,
                "build_doc_graph",
                side_effect=AssertionError("corpus graph was built"),
            ):
                matches = route_graph.expand_required_doc_matches(
                    project, ["source.md"]
                )

        self.assertEqual(["child.md", "nested.md"], [item["path"] for item in matches])
        self.assertNotIn("unrelated.md", {item["path"] for item in matches})
        self.assertTrue(
            all(item["relation"] == "frontmatter:requires" for item in matches)
        )

    def _module_copy(self, directory: str) -> Path:
        """A directory shaped like `scripts/`, so no tracked file is touched."""

        import shutil

        root = Path(directory)
        for name in cache._builder_modules():
            source = SCRIPTS / (name.replace(".", "/") + ".py")
            target = root / (name.replace(".", "/") + ".py")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        return root

    def test_the_builder_version_is_its_source_not_its_timestamp(self) -> None:
        """A checkout that rewrites the builder unchanged must still hit.

        Run against a copy of the module tree: a test that rewrites the mtime
        of a tracked source leaves the checkout dirtier than it found it, and
        this one only needs a directory shaped like `scripts/`.
        """

        import os

        self.addCleanup(cache._builder_digest.cache_clear)
        with tempfile.TemporaryDirectory() as directory:
            root = self._module_copy(directory)
            touched = root / "workflow_doc_graph_refs.py"

            with patch.object(cache, "SCRIPTS_ROOT", root):
                cache._builder_digest.cache_clear()
                before = cache._builder_digest()

                stat = touched.stat()
                os.utime(touched, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
                cache._builder_digest.cache_clear()
                after = cache._builder_digest()

                touched.write_text(
                    touched.read_text(encoding="utf-8") + "\n# changed\n",
                    encoding="utf-8",
                )
                cache._builder_digest.cache_clear()
                changed = cache._builder_digest()

        self.assertEqual(before, after)
        self.assertNotEqual(before, changed)

    def test_every_module_the_builder_imports_is_versioned(self) -> None:
        """The list is read, not written; a written one drifted past four of nine.

        Asserted against the modules that actually matter rather than against
        the same walk, so restating the algorithm here could not make this
        pass.
        """

        modules = cache._builder_modules()

        for name in (
            "workflow_doc_graph_build",
            "workflow_doc_graph_refs",
            "workflow_doc_surface_rules",
            "workflow_doc_surfaces",
            "workflow_skill_paths",
            "workflow_common",
            "support.project_tree",
            "support.bounded_git",
        ):
            with self.subTest(module=name):
                self.assertIn(name, modules)

    def test_a_new_import_in_a_builder_module_is_versioned(self) -> None:
        """Nobody has to remember: the import itself is what adds it."""

        with tempfile.TemporaryDirectory() as directory:
            root = self._module_copy(directory)
            (root / "brand_new_helper.py").write_text("VALUE = 1\n", encoding="utf-8")
            refs = root / "workflow_doc_graph_refs.py"
            refs.write_text(
                "from brand_new_helper import VALUE\n" + refs.read_text(encoding="utf-8"),
                encoding="utf-8",
            )

            with patch.object(cache, "SCRIPTS_ROOT", root):
                self.assertIn("brand_new_helper", cache._builder_modules())

    def test_a_project_with_no_run_state_stores_nothing(self) -> None:
        """`.moru` carries the ignore file; creating one here could be committed."""

        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory, state=False)

            graph = build.build_doc_graph(project)

            self.assertIn("AGENTS.md", graph)
            self.assertFalse((project / ".moru").exists())

    def test_an_unreadable_generation_is_built_instead(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)
            expected = build.build_doc_graph(project)
            build.clear_doc_graph_cache()
            for stored in self._cache(project).glob("*.json"):
                stored.write_text("{not json", encoding="utf-8")

            self.assertEqual(expected, build.build_doc_graph(project))

    def test_the_stored_graph_is_the_graph_that_was_built(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)

            graph = build.build_doc_graph(project)
            stored = json.loads(
                next(self._cache(project).glob("*.json")).read_text(encoding="utf-8")
            )

        self.assertEqual(graph, stored)

    def test_the_cache_does_not_grow_without_bound(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)
            for generation in range(cache.CACHE_GENERATIONS + 3):
                (project / "other.md").write_text(f"# {generation}\n", encoding="utf-8")
                build.clear_doc_graph_cache()
                build.build_doc_graph(project)

            kept = list(self._cache(project).glob("*.json"))

        self.assertEqual(cache.CACHE_GENERATIONS, len(kept))

    def test_no_temporary_file_is_left_behind(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = self._project(directory)

            build.build_doc_graph(project)

            self.assertEqual([], list(self._cache(project).glob("*.tmp")))


if __name__ == "__main__":
    unittest.main()
