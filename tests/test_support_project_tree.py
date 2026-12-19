"""What a repository-wide walk may enter, and what it must skip."""

from __future__ import annotations

import contextlib
import io
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import agent_skill_catalog
from agent_skill_catalog import canonical_skill_ids
from support.project_tree import (
    PRUNED_DIRECTORIES,
    PRUNED_RUN_STATE,
    iter_project_files,
)
import workflow_doc_graph_build
from workflow_doc_graph_build import _markdown_docs, clear_doc_graph_cache
from workflow_route import resolve_docs
from workflow_search import _searchable_markdown_paths, search_docs_outcome
import workflow_validate
from workflow_validate import MARKDOWN_VALIDATE_IGNORED_DIRS, markdown_files_to_validate


def build(base: Path, *relatives: str) -> None:
    for relative in relatives:
        path = base / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# doc\n", encoding="utf-8")


class PrunedWalkTests(unittest.TestCase):
    def test_native_paths_preserve_unicode_and_literal_json_escapes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            paths = ['한글/가"나.md', "line\nbreak.md"]
            with patch("support.project_tree.NativeProbe.available", return_value=True), patch(
                "support.project_tree.NativeProbe.request", return_value={"paths": paths},
            ):
                self.assertEqual([base / name for name in paths], list(iter_project_files(base, "*.md")))

    def test_guarded_native_walk_returns_paths_in_reported_order(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            with patch("support.project_tree.NativeProbe.available", return_value=True), patch(
                "support.project_tree.NativeProbe.request",
                return_value={"paths": ["z.md", "nested/a.md"]},
            ) as request:
                self.assertEqual([base / "z.md", base / "nested/a.md"], list(iter_project_files(base, "*.md")))
            request.assert_called_once_with(
                "--workflow-query-probe", "project-walk-paths",
                {"root": directory, "name": "*.md", "pruned": sorted(PRUNED_DIRECTORIES)},
            )

    def test_escaping_or_malformed_native_paths_force_the_python_walk(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            build(base, "guide.md", ".moru/debug/ignored.md")
            for paths in (["../escape.md"], ["/absolute.md"], ["ok.md", None], ["한글.md", "가/../escape.md"]):
                with self.subTest(paths=paths), patch(
                    "support.project_tree.NativeProbe.available", return_value=True
                ), patch("support.project_tree.NativeProbe.request", return_value={"paths": paths}):
                    self.assertEqual([base / "guide.md"], list(iter_project_files(base, "*.md")))

    def test_a_pruned_directory_is_not_entered_at_any_depth(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            build(
                base,
                "guide.md",
                "nested/guide.md",
                ".moru/runs/abc/guide.md",
                "nested/.moru/guide.md",
                ".git/guide.md",
            )

            found = {
                path.relative_to(base).as_posix()
                for path in iter_project_files(base, "*.md")
            }

            self.assertEqual({"guide.md", "nested/guide.md"}, found)

    def test_moru_cleanup_archives_are_pruned(self) -> None:
        """Runtime-state migration moved cleanup archives under `.moru`.

        Their archived skill copies have no runtime frontmatter, so walking
        them failed `workflow validate` and every review hook with it.
        """

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            build(
                base,
                "guide.md",
                ".moru/cleanup-archives/old/skills/example-tool/SKILL.md",
                "nested/.moru/runs/abc/guide.md",
            )

            walked = {
                path.relative_to(base).as_posix()
                for path in iter_project_files(base, "*.md")
            }
            validated = {
                path.relative_to(base).as_posix()
                for path in markdown_files_to_validate(base)
            }

            self.assertEqual({"guide.md"}, walked)
            self.assertEqual({"guide.md"}, validated)

    def test_a_path_entry_prunes_only_that_place(self) -> None:
        """`.moru` is not uniformly disposable; its skills are tracked content."""

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            build(
                base,
                ".moru/skills/example-tool/SKILL.md",
                ".moru/runs/abc/integration/skills/other/SKILL.md",
                "runs/keep/SKILL.md",
            )

            found = {
                path.relative_to(base).as_posix()
                for path in iter_project_files(base, "SKILL.md", pruned=PRUNED_RUN_STATE)
            }

            self.assertEqual(
                {".moru/skills/example-tool/SKILL.md", "runs/keep/SKILL.md"},
                found,
                "a bare `runs` directory elsewhere is not project state",
            )

    def test_a_symlinked_directory_is_not_followed(self) -> None:
        """Matching rglob: a link must not walk a caller out of its tree."""

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / "project"
            outside = Path(directory) / "outside"
            build(base, "guide.md")
            build(outside, "elsewhere.md")
            (base / "link").symlink_to(outside, target_is_directory=True)

            found = {
                path.relative_to(base).as_posix()
                for path in iter_project_files(base, "*.md")
            }

            self.assertEqual({"guide.md"}, found)

    def test_a_directory_named_like_a_document_is_not_yielded(self) -> None:
        """The one deliberate difference from rglob, pinned so it stays one.

        `rglob("*.md")` also returns a directory whose name matches, so a
        directory called `notes.md` entered the document graph as a node whose
        contents could never be read. Callers here want documents.
        """

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            build(base, "notes.md/inside.md", "real.md")

            found = {
                path.relative_to(base).as_posix()
                for path in iter_project_files(base, "*.md")
            }

            self.assertEqual({"notes.md/inside.md", "real.md"}, found)
            self.assertIn(
                "notes.md",
                {path.relative_to(base).as_posix() for path in base.rglob("*.md")},
                "rglob returns the directory itself; this walk deliberately does not",
            )

    def test_an_unreadable_directory_is_skipped_by_both_walks(self) -> None:
        """Neither walk may turn a permission wall into a raised error."""

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            build(base, "open.md", "locked/hidden.md")
            locked = base / "locked"
            os.chmod(locked, 0o000)
            try:
                if os.access(locked, os.R_OK):
                    self.skipTest("this filesystem still reads a 0o000 directory")
                found = {
                    path.relative_to(base).as_posix()
                    for path in iter_project_files(base, "*.md")
                }
                rglobbed = {
                    path.relative_to(base).as_posix() for path in base.rglob("*.md")
                }
            finally:
                os.chmod(locked, 0o755)

        self.assertEqual({"open.md"}, found)
        self.assertEqual(rglobbed, found)

    def test_an_empty_name_yields_every_file_outside_the_pruned_set(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            build(base, "guide.md", "code.py", ".moru/runs/abc/state.json")

            found = {path.relative_to(base).as_posix() for path in iter_project_files(base)}

            self.assertEqual({"guide.md", "code.py"}, found)

    def test_a_macos_sidecar_is_not_a_document(self) -> None:
        # macOS tar and archive tools add `._<name>` beside every file when a
        # tree is copied from a Mac. The sidecar holds binary metadata and
        # carries the real file's suffix, so it used to enter the markdown
        # validator as a document that cannot be decoded.
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            build(base, "AGENTS.md", "docs/guide.md")
            (base / "._AGENTS.md").write_bytes(b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X \xa3")
            (base / "docs" / "._guide.md").write_bytes(b"\x00\x05\x16\x07\xa3")

            found = {path.relative_to(base).as_posix() for path in iter_project_files(base, "*.md")}
            everything = {path.relative_to(base).as_posix() for path in iter_project_files(base)}

            self.assertEqual({"AGENTS.md", "docs/guide.md"}, found)
            self.assertEqual({"AGENTS.md", "docs/guide.md"}, everything)

    def test_a_document_that_is_not_utf8_is_named_instead_of_crashing_validation(self) -> None:
        # The validator reads from the repository root, so the broken document
        # has to live under it for the length of the call.
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            base = Path(directory)
            (base / "broken.md").write_bytes(b"---\nname: x\n---\n\xa3 not text\n")
            captured = io.StringIO()

            with contextlib.redirect_stderr(captured):
                status = workflow_validate.validate()

            relative = (base / "broken.md").relative_to(ROOT).as_posix()
            self.assertNotEqual(0, status)
            self.assertIn(f"{relative}: not valid UTF-8", captured.getvalue())


def scanned_directories(walk) -> list[str]:
    """Record every directory a walk actually reads, through either layer.

    Results alone cannot tell pruning from filtering: a walk that enters the
    state directory and discards what it finds returns exactly the same files
    as one that never enters it, so the whole saving could be undone with
    every test still passing. `os.walk` reaches `os.scandir` at call time,
    while `pathlib` binds its own reference on older interpreters, so both are
    recorded and a reimplementation through either is visible.
    """

    visited: list[str] = []
    real = os.scandir

    def recorder(path="."):
        visited.append(str(path))
        return real(path)

    accessor = getattr(pathlib, "_NormalAccessor", None)
    patches = [patch("os.scandir", recorder)]
    if accessor is not None and hasattr(accessor, "scandir"):
        patches.append(patch.object(accessor, "scandir", staticmethod(recorder)))
    for item in patches:
        item.start()
    try:
        walk()
    finally:
        for item in patches:
            item.stop()
    return visited


class PrunedTraversalTests(unittest.TestCase):
    """The saving is in what is never entered, so that is what is pinned."""

    def _tree(self, base: Path) -> None:
        build(
            base,
            "guide.md",
            ".moru/runs/one/copy.md",
            ".moru/runs/one/deeper/copy.md",
            ".moru/runs/two/copy.md",
        )

    def test_a_pruned_directory_is_never_scanned(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            self._tree(base)

            visited = scanned_directories(
                lambda: list(iter_project_files(base, "*.md"))
            )

            self.assertEqual(
                [], [path for path in visited if ".moru" in path], visited
            )

    def test_the_recorder_does_see_a_walk_that_enters_it(self) -> None:
        """A control: without it, an instrument that sees nothing proves nothing."""

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            self._tree(base)

            visited = scanned_directories(lambda: list(base.rglob("*.md")))

            self.assertTrue([path for path in visited if ".moru" in path])

    def test_no_caller_walks_the_state_it_excludes(self) -> None:
        """Pinned per caller, because each one can regress on its own.

        Reverting a single caller to walk-then-filter returns exactly the
        files it returned before, so only what it entered can tell.
        """

        callers = (
            ("document graph", _markdown_docs, ".moru"),
            ("document search", _searchable_markdown_paths, ".moru"),
            ("markdown validator", markdown_files_to_validate, ".moru"),
            ("skill catalogue", agent_skill_catalog._skill_ids_under, ".moru/runs"),
        )
        for name, caller, excluded in callers:
            with self.subTest(caller=name), tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                self._tree(base)
                build(base, ".moru/skills/example-tool/SKILL.md", "skills/local/SKILL.md")

                visited = scanned_directories(lambda: caller(base))

                entered = [
                    path
                    for path in visited
                    if f"/{excluded}/" in path or path.endswith(f"/{excluded}")
                ]
                self.assertEqual([], entered, f"{name} entered {excluded}: {entered}")

    def test_the_skill_catalogue_still_enters_the_state_it_needs(self) -> None:
        """Its exclusion is narrower, and a wider one would lose a real skill."""

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            build(base, ".moru/skills/example-tool/SKILL.md", ".moru/runs/one/copy/SKILL.md")

            visited = scanned_directories(
                lambda: agent_skill_catalog._skill_ids_under(base)
            )

            self.assertTrue([path for path in visited if "/.moru/skills" in path])


class DocumentGraphCostTests(unittest.TestCase):
    """Normal route contracts never pay for the document corpus graph.

    General graph neighbours do not decide required reading. Building even one
    cached graph still walks the corpus before the first small task can start.
    """

    @staticmethod
    def _clear_cache() -> None:
        """Clear it if there is a cache, so the count is what fails without one."""

        try:
            clear_doc_graph_cache()
        except AttributeError:
            pass

    def test_normal_routes_do_not_build_the_graph(self) -> None:
        self._clear_cache()
        self.addCleanup(self._clear_cache)
        builds: list[int] = []
        real = workflow_doc_graph_build._markdown_docs

        def counted(root):
            builds.append(1)
            return real(root)

        with patch.object(workflow_doc_graph_build, "_markdown_docs", counted):
            for command in ("task", "bugfix", "review", "ship"):
                resolve_docs(command, None, [], ())

        self.assertEqual(0, len(builds))


class CallerResultsAreUnchangedTests(unittest.TestCase):
    """Pruning is only a saving while it is also the same answer.

    Each caller previously discarded these directories after walking them, so
    the check is against this repository, where the state directory holds one
    directory per recorded run and a second copy of the tree.
    """

    def test_the_document_graph_keeps_exactly_the_documents_it_kept(self) -> None:
        """Pruning is still a filter computed once, now over two rules.

        The second rule is new: generated output is not a guidance document.
        Stating it here as a filter over `rglob` keeps this test what it was --
        proof that walking less finds the same set as walking everything and
        discarding -- rather than a restatement of the walk.
        """

        from support.project_tree import git_ignored

        walked = {
            path.relative_to(ROOT).as_posix()
            for path in ROOT.rglob("*.md")
            if not (
                path.relative_to(ROOT).as_posix().startswith(".moru/")
                or "/.moru/" in path.relative_to(ROOT).as_posix()
                or path.relative_to(ROOT).as_posix().startswith(".moru/")
                or "/.moru/" in path.relative_to(ROOT).as_posix()
            )
        }
        expected = walked - git_ignored(ROOT, walked)

        self.assertEqual(expected, _markdown_docs(ROOT))

        # A fresh linked worktree has no ignored build output. Exercise that
        # boundary in an owned fixture instead of depending on developer state.
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            subprocess.run(["git", "init", str(base)], check=True, capture_output=True)
            (base / ".gitignore").write_text("generated/\n", encoding="utf-8")
            build(base, "guide.md", "nested/guide.md", "generated/copy.md", ".moru/run.md")
            self.assertEqual({"guide.md", "nested/guide.md"}, _markdown_docs(base))

    def test_the_validator_keeps_exactly_the_files_it_kept(self) -> None:
        expected = sorted(
            path
            for path in ROOT.rglob("*.md")
            if not MARKDOWN_VALIDATE_IGNORED_DIRS.intersection(
                path.relative_to(ROOT).parts
            )
        )

        self.assertEqual(expected, markdown_files_to_validate(ROOT))

    def test_the_skill_catalogue_keeps_the_skills_stored_under_project_state(self) -> None:
        """Pruning all of `.moru` would have dropped a tracked skill id."""

        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            build(project, ".moru/skills/example-tool/SKILL.md")
            self.assertIn("example_tool", canonical_skill_ids(project, project))
        self.assertIn(".moru", PRUNED_DIRECTORIES)
        self.assertNotIn(".moru", PRUNED_RUN_STATE)


class GitIgnoredTests(unittest.TestCase):
    """Generated output is ignored by construction, so Git is the list.

    The document graph walked 140 generated reports -- 6.09 MB of the 8.08 MB
    it read, contributing 5 of 3105 edges -- while the wikimap search excluded
    them by name. That name list had also drifted: it missed 47 of the 140,
    every one of them under a directory it did not know about.
    """

    def _repo(self, directory: str) -> Path:
        import subprocess

        project = Path(directory)
        subprocess.run(["git", "init", "-q", "."], cwd=project, check=True)
        (project / ".gitignore").write_text("generated/\n", encoding="utf-8")
        (project / "generated").mkdir()
        (project / "generated" / "report.md").write_text("#\n", encoding="utf-8")
        (project / "guide.md").write_text("#\n", encoding="utf-8")
        return project

    def test_ignored_paths_are_named_and_others_are_not(self) -> None:
        from support.project_tree import git_ignored

        with tempfile.TemporaryDirectory() as directory:
            project = self._repo(directory)

            ignored = git_ignored(project, ["guide.md", "generated/report.md"])

        self.assertEqual({"generated/report.md"}, ignored)

    def test_a_checkout_without_git_keeps_everything(self) -> None:
        """Losing documents to a missing tool is worse than reading extra ones."""

        from support.project_tree import git_ignored

        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(
                set(), git_ignored(Path(directory), ["guide.md", "generated/report.md"])
            )

    def test_nothing_asked_runs_no_command(self) -> None:
        from support.project_tree import git_ignored

        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(set(), git_ignored(Path(directory), []))


class GraphDocumentSelectionTests(unittest.TestCase):
    """What the routing graph is allowed to be built from."""

    def test_generated_output_is_not_a_document_the_graph_routes(self) -> None:
        import subprocess

        from workflow_doc_graph_build import _markdown_docs

        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            subprocess.run(["git", "init", "-q", "."], cwd=project, check=True)
            (project / ".gitignore").write_text("local/\n", encoding="utf-8")
            (project / "local").mkdir()
            (project / "local" / "GENERATED_REPORT.md").write_text("#\n", encoding="utf-8")
            (project / "AGENTS.md").write_text("#\n", encoding="utf-8")
            (project / "draft.md").write_text("#\n", encoding="utf-8")

            docs = _markdown_docs(project)

        self.assertEqual({"AGENTS.md", "draft.md"}, docs)

    def test_an_uncommitted_document_still_routes(self) -> None:
        """Ignored is the test, not untracked: a doc being written must route."""

        import subprocess

        from workflow_doc_graph_build import _markdown_docs

        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            subprocess.run(["git", "init", "-q", "."], cwd=project, check=True)
            (project / "brand-new-card.md").write_text("#\n", encoding="utf-8")

            self.assertIn("brand-new-card.md", _markdown_docs(project))


class SearchDocumentSelectionTests(unittest.TestCase):
    """Manual `workflow.py query` search must exclude `.moru/` and ignored copies."""

    def test_legacy_search_excludes_moru_worktrees_backups_and_git_ignored_docs(self) -> None:
        unavailable = type(
            "Unavailable",
            (),
            {"available": False, "error": "read-only lookup fallback"},
        )()
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            subprocess.run(["git", "init", "-q", "."], cwd=project, check=True)
            (project / ".gitignore").write_text("generated/\n", encoding="utf-8")
            entries = {
                "common/nodes/ui-state-render-boundary.md": "# UI State And Render Boundary\nstateless stateful boundary\n",
                ".moru/cleanup-backups/old/ui-state-render-boundary.md": "# UI State And Render Boundary\nstateless stateful boundary\n",
                ".moru/worktrees/feature-a/ui-state-render-boundary.md": "# UI State And Render Boundary\nstateless stateful boundary\n",
                "scripts/internal-note.md": "# Internal\nstateless stateful boundary\n",
                "generated/report.md": "# Report\nstateless stateful boundary\n",
            }
            for rel, body in entries.items():
                target = project / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(body, encoding="utf-8")

            with patch("workflow_search.search_wikimap", return_value=unavailable):
                outcome = search_docs_outcome(project, "stateless stateful boundary", max_results=8)

        self.assertEqual("legacy", outcome.backend)
        self.assertEqual(
            ["common/nodes/ui-state-render-boundary.md"],
            [item["path"] for item in outcome.results],
        )

    def test_wikimap_results_drop_moru_and_scripts_paths(self) -> None:
        available = type(
            "Available",
            (),
            {
                "available": True,
                "error": "",
                "weak": False,
                "partial": False,
                "fused": False,
                "results": [
                    {"path": ".moru/worktrees/old/guide.md", "line": 1, "heading": "Old"},
                    {"path": "scripts/note.md", "line": 1, "heading": "Internal"},
                    {"path": "common/guide.md", "line": 2, "heading": "Canonical"},
                ],
            },
        )()
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            build(
                project,
                ".moru/worktrees/old/guide.md",
                "scripts/note.md",
                "common/guide.md",
            )
            with patch("workflow_search.search_wikimap", return_value=available):
                outcome = search_docs_outcome(project, "canonical guide", max_results=8)

        self.assertEqual("wikimap", outcome.backend)
        self.assertEqual(["common/guide.md"], [item["path"] for item in outcome.results])


if __name__ == "__main__":
    unittest.main()
