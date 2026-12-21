from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import agent_review_doc_references as references
from agent_review_doc_references import doc_reference_failures
from agent_review_hook import documentation_reference_failures
from agent_review_structure import changed_source_paths

FRONTMATTER = "---\nkeyflow_id: sys_x\nstatus: stable\ntype: human-reviewed-needed\n---\n\n"


class DocReferenceCheckTests(unittest.TestCase):
    """The check the `link/path check` gate used to take on trust."""

    def setUp(self) -> None:
        self.project = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.project, ignore_errors=True)
        (self.project / "common" / "skills" / "a").mkdir(parents=True)
        (self.project / "workflows" / "skills").mkdir(parents=True)

    def write(self, relative: str, body: str, *, frontmatter: bool = True) -> str:
        path = self.project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text((FRONTMATTER if frontmatter else "") + body, encoding="utf-8")
        return relative

    def test_a_resolving_document_passes(self) -> None:
        self.write("common/skills/a/SKILL.md", "# A\n")
        changed = self.write(
            "workflows/skills/b.md",
            "See `common/skills/a/SKILL.md` and [A](../../common/skills/a/SKILL.md).\n",
        )

        self.assertEqual([], doc_reference_failures(self.project, [changed], []))

    def test_changed_link_reads_batch_with_per_file_fallback(self) -> None:
        first = self.write("docs/first.md", "[ignored](not-used.md)\n")
        second = self.write("docs/second.md", "[kept](python-only.md)\n")
        missing = "docs/missing.md"
        paths = [first, second, missing, first]
        with (
            patch("agent_review_doc_references.NativeProbe.available", return_value=True),
            patch("agent_review_doc_references.NativeProbe.request", return_value={
                "texts": ["[detected](native-only.md)\n", None, None, ""],
            }) as request,
        ):
            failures = doc_reference_failures(
                self.project, paths, [], require_moru_frontmatter=False,
            )
        request.assert_any_call(
            "--review-packet-probe", "doc-reference-read-batch",
            {"root": str(self.project.absolute()), "paths": paths},
        )
        self.assertEqual(2, len(failures))
        self.assertIn("docs/missing.md", failures[0])
        self.assertIn("docs/first.md -> native-only.md", failures[1])
        self.assertIn("docs/second.md -> python-only.md", failures[1])
        self.assertNotIn("not-used.md", failures[1])

    def test_malformed_changed_link_batch_falls_back_as_a_unit(self) -> None:
        paths = [
            self.write("docs/first.md", "[kept](first-only.md)\n"),
            self.write("docs/second.md", "[kept](second-only.md)\n"),
        ]
        with (
            patch("agent_review_doc_references.NativeProbe.available", return_value=True),
            patch("agent_review_doc_references.NativeProbe.request", return_value={
                "texts": ["", False],
            }),
        ):
            failures = doc_reference_failures(
                self.project, paths, [], require_moru_frontmatter=False,
            )
        self.assertEqual(1, len(failures))
        self.assertIn("docs/first.md -> first-only.md", failures[0])
        self.assertIn("docs/second.md -> second-only.md", failures[0])

    def _header_report(self, text, status_span, *, fallback=None):
        def position(value):
            start = text.index(value)
            return [start, start + len(value)]

        spans = [position("sys_x"), status_span, position("human-reviewed-needed")]
        reply = {"text": text, "headers": [spans]}
        with (
            patch.object(references.NativeProbe, "available", return_value=True),
            patch.object(
                references.NativeProbe,
                "request",
                side_effect=lambda _proto, op, _payload: reply if op == "doc-reference-read" else None,
            ),
            patch.object(references, "_read", side_effect=AssertionError("unexpected reread")),
            patch.object(references, "FRONTMATTER", wraps=references.FRONTMATTER) as parser,
        ):
            failures = doc_reference_failures(self.project, ["card.md"], [])
        if fallback:
            parser.match.assert_called_once_with(text)
        elif fallback is False:
            parser.match.assert_not_called()
        return failures

    def test_null_span_does_not_erase_a_valid_status(self):
        self.assertEqual(self._header_report(FRONTMATTER, None), [])

    def test_malformed_bytes_keep_header_errors_and_broken_targets_without_rereading(self):
        raw = FRONTMATTER.replace("\n", "\r\n").encode().replace(b"stable", b"bad\xe2\x82")
        raw += b"[broken](missing-\xed\xa0\x80.md)\r\xf0\x9f"
        (self.project / "card.md").write_bytes(raw)
        with patch.object(references.NativeProbe, "request", return_value=None):
            expected = doc_reference_failures(self.project, ["card.md"], [])
        self.assertEqual(len(expected), 2)
        self.assertIn("missing-���.md", expected[0])
        self.assertIn("status: 'bad�'", expected[1])
        decoded = raw.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
        start = decoded.index("bad�")
        self.assertEqual(self._header_report(decoded, [start, start + 4], fallback=False), expected)

    def test_earlier_duplicate_cannot_hide_a_later_invalid_status(self):
        for prefix in ("", "notes: other\x1c"):
            with self.subTest(prefix=prefix):
                text = FRONTMATTER.replace("type:", prefix + "status \t: invalid\ntype:")
                start = text.index("stable")
                failures = self._header_report(text, [start, start + 6])
                self.assertEqual(len(failures), 1)
                self.assertIn("card.md (status: 'invalid'", failures[0])

    def test_misplaced_equal_text_is_not_the_value_span(self):
        text = FRONTMATTER.replace("stable", "status")
        start = text.index("status")
        failures = self._header_report(text, [start, start + 6], fallback=True)
        self.assertEqual(len(failures), 1)
        self.assertIn("card.md (status: 'status'", failures[0])

    def test_only_last_matching_header_line_supplies_the_value(self):
        text = FRONTMATTER.replace("stable", "unknown\nstatus:  'stable' ") + "status: invalid\n"
        start = text.index("stable")
        self.assertEqual(self._header_report(text, [start, start + 6], fallback=False), [])

    def test_unicode_header_offsets_count_characters_and_honor_splitlines(self):
        for separator in ("\n", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"):
            with self.subTest(separator=repr(separator)):
                text = FRONTMATTER.replace("keyflow_id", "title: 🧪한글e\u0301\nkeyflow_id").replace(
                    "stable", f"invalid{separator}status\u2003:\x1f'stable'\xa0")
                start = text.index("stable")
                self.assertEqual(self._header_report(text, [start, start + 6], fallback=False), [])
                # A stale byte offset must not pass as a character span.
                offset = len(text[:start].encode())
                self.assertEqual(self._header_report(text, [offset, offset + 6], fallback=True), [])

    def test_later_unicode_assignment_cannot_be_hidden_by_a_valid_earlier_span(self):
        text = FRONTMATTER.replace("stable", "stable\u2028status:\u2003'검토중'")
        earlier = text.index("stable")
        later = text.index("검토중")
        failures = self._header_report(text, [earlier, earlier + 6], fallback=True)
        self.assertIn("card.md (status: '검토중'", failures[0])
        self.assertEqual(self._header_report(text, [later, later + 3], fallback=False), failures)

    def test_a_backtick_path_that_resolves_nowhere_fails(self) -> None:
        changed = self.write("workflows/skills/b.md", "See `common/skills/gone/SKILL.md`.\n")

        failures = doc_reference_failures(self.project, [changed], [])

        self.assertEqual(1, len(failures))
        self.assertIn("common/skills/gone/SKILL.md", failures[0])

    def test_a_broken_relative_markdown_link_fails(self) -> None:
        changed = self.write("workflows/skills/b.md", "[A](../../common/skills/gone.md)\n")

        failures = doc_reference_failures(self.project, [changed], [])

        self.assertEqual(1, len(failures))
        self.assertIn("gone.md", failures[0])

    def test_a_missing_product_pattern_reference_fails(self) -> None:
        changed = self.write(
            "workflows/skills/b.md", "See `product-patterns/skills/gone/SKILL.md`.\n"
        )
        failures = doc_reference_failures(self.project, [changed], [])
        self.assertEqual(1, len(failures))
        self.assertIn("product-patterns/skills/gone/SKILL.md", failures[0])

    def test_a_resolving_backtick_relative_path_passes(self) -> None:
        self.write("common/skills/a/SKILL.md", "# A\n")
        changed = self.write(
            "common/skills/b/references/guide.md", "See `../../a/SKILL.md`.\n"
        )

        self.assertEqual([], doc_reference_failures(self.project, [changed], []))

    def test_a_stale_backtick_relative_path_fails_although_its_tail_exists(
        self,
    ) -> None:
        """The legacy flat-layout spelling the old rules never looked at.

        From a bundle's `references/` directory `../../common/skills/a/SKILL.md`
        names `common/skills/common/skills/a/SKILL.md`. The real card exists, so
        matching the path's tail against repository files would pass it; only
        resolving it from the referring file shows that it names nothing.
        """
        self.write("common/skills/a/SKILL.md", "# A\n")
        changed = self.write(
            "common/skills/b/references/guide.md",
            "See `../../common/skills/a/SKILL.md`.\n",
        )

        failures = doc_reference_failures(self.project, [changed], [])

        self.assertEqual(1, len(failures))
        self.assertIn("guide.md -> ../../common/skills/a/SKILL.md", failures[0])

    def test_a_vendored_skill_is_not_held_to_this_repositorys_paths(self) -> None:
        """Its example paths name the repository the skill is pointed at."""
        changed = self.write(
            ".moru/skills/example-tool/references/extraction-spec.md",
            "A node id looks like `docs/v1/api/README.md`.\n",
            frontmatter=False,
        )

        self.assertEqual([], doc_reference_failures(self.project, [changed], []))

    def test_a_vendored_skill_still_has_its_own_links_checked(self) -> None:
        """Exempting its foreign example paths exempted its real links too."""
        changed = self.write(
            ".moru/skills/vendor/guide.md", "[gone](missing.md)\n", frontmatter=False
        )

        failures = doc_reference_failures(self.project, [changed], [])

        self.assertTrue(any("missing.md" in failure for failure in failures))

    def test_a_mention_is_not_a_reference(self) -> None:
        """Only repository-rooted paths are references; `...` is a pattern.

        Measured on the real tree before these rules were chosen: every
        backtick path that resolved nowhere was one of these two shapes.
        """
        changed = self.write(
            "workflows/skills/b.md",
            "Each card has a `SKILL.md`; a target repo may hold `README.md`.\n"
            "Entrypoints such as `common/skills/.../SKILL.md` are patterns.\n",
        )

        self.assertEqual([], doc_reference_failures(self.project, [changed], []))

    def test_missing_frontmatter_fails(self) -> None:
        changed = self.write("workflows/skills/b.md", "# B\n", frontmatter=False)

        failures = doc_reference_failures(self.project, [changed], [])

        self.assertEqual(1, len(failures))
        self.assertIn("no frontmatter block", failures[0])

    def test_an_incomplete_frontmatter_names_the_absent_keys(self) -> None:
        path = self.project / "workflows" / "skills" / "b.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("---\nkeyflow_id: sys_x\n---\n\n# B\n", encoding="utf-8")

        failures = doc_reference_failures(self.project, ["workflows/skills/b.md"], [])

        self.assertEqual(1, len(failures))
        self.assertIn("status", failures[0])
        self.assertIn("type", failures[0])

    def test_a_removed_document_that_others_still_reference_fails(self) -> None:
        """The rule the changed file cannot show: the evidence is elsewhere."""
        self.write("workflows/skills/keeper.md", "Follow `common/skills/a/moved.md`.\n")

        failures = doc_reference_failures(
            self.project, [], ["common/skills/a/moved.md"]
        )

        self.assertEqual(1, len(failures))
        self.assertIn("keeper.md still references", failures[0])

    def test_a_relative_link_to_a_removed_document_fails(self) -> None:
        """A sibling link shares no substring with the repository-relative path.

        `../alpha/old.md` and `common/skills/alpha/old.md` have no substring in
        common, so matching the repository-relative string alone missed the
        reference; resolving the link from the referring file finds it. Written
        with a sibling link rather than `../../common/...`, which happens to
        contain the target string and would have passed either way -- the first
        version of this test proved nothing for that reason.
        """
        keeper = self.write(
            "common/skills/beta/keeper.md", "See [old](../alpha/old.md).\n"
        )
        target = "common/skills/alpha/old.md"
        self.assertNotIn(target, (self.project / keeper).read_text(encoding="utf-8"))

        failures = doc_reference_failures(self.project, [], [target])

        self.assertEqual(1, len(failures))
        self.assertIn("keeper.md still references", failures[0])

    def test_a_backtick_relative_path_to_a_removed_document_fails(self) -> None:
        keeper = self.write(
            "common/skills/beta/keeper.md", "Follow `../alpha/old.md`.\n"
        )
        target = "common/skills/alpha/old.md"
        self.assertNotIn(target, (self.project / keeper).read_text(encoding="utf-8"))

        failures = doc_reference_failures(self.project, [], [target])

        self.assertEqual(1, len(failures))
        self.assertIn("keeper.md still references", failures[0])

    def test_a_top_level_document_is_scanned(self) -> None:
        """A reference from README.md breaks exactly like one from a skill card."""
        self.write("README.md", "Start at `common/a/old.md`.\n")

        failures = doc_reference_failures(self.project, [], ["common/a/old.md"])

        self.assertEqual(1, len(failures))
        self.assertIn("README.md still references", failures[0])

    def test_a_link_carrying_a_title_is_still_parsed(self) -> None:
        """`[doc](missing.md "title")` is valid Markdown, and was ignored."""
        changed = self.write(
            "workflows/skills/b.md", '[doc](../../common/skills/gone.md "Title")\n'
        )

        failures = doc_reference_failures(self.project, [changed], [])

        self.assertEqual(1, len(failures))
        self.assertIn("gone.md", failures[0])

    def test_an_empty_frontmatter_value_fails(self) -> None:
        """Presence of the key told the reader nothing; the value has to be there."""
        path = self.project / "workflows" / "skills" / "b.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "---\nkeyflow_id: sys_x\nstatus:\ntype: \n---\n\n# B\n", encoding="utf-8"
        )

        failures = doc_reference_failures(self.project, ["workflows/skills/b.md"], [])

        self.assertEqual(1, len(failures))
        self.assertIn("status", failures[0])
        self.assertIn("type", failures[0])

    def test_an_unreadable_document_fails_rather_than_passing(self) -> None:
        """An automatic check that skips what it cannot read reports a false pass."""
        changed = self.write("workflows/skills/b.md", "# B\n")
        (self.project / changed).chmod(0o000)
        self.addCleanup((self.project / changed).chmod, 0o600)

        failures = doc_reference_failures(self.project, [changed], [])

        self.assertTrue(failures)
        self.assertTrue(any("could not be read" in failure for failure in failures))

    def test_removing_a_document_nobody_references_passes(self) -> None:
        self.write("workflows/skills/keeper.md", "Unrelated.\n")

        self.assertEqual(
            [], doc_reference_failures(self.project, [], ["common/skills/a/moved.md"])
        )

    def test_review_metadata_probes_receive_only_prepared_facts(self) -> None:
        for marker in (
            "index.md",
            "scripts/workflow.py",
            "common/skills/agent-operating-skill/SKILL.md",
        ):
            self.write(marker, "", frontmatter=False)

        changed = self.write("common/skills/a/new.md", "See [missing](missing.md).\n")
        path = self.project / changed
        path.write_text(
            path.read_text().replace("sys_x", "Private Identifier").replace("stable", "planning")
        )
        self.write("keeper.md", "See `common/skills/a/old.md`.\n")
        structure = {"discovery": {"path_metadata": {
            changed: {"status": "R", "previous_path": "common/skills/a/old.md"},
            "other.py": {"status": "M"},
        }}}
        responses = {
            "review-doc-path-roles": {"roles": [5, 0]},
            "review-doc-frontmatter": {"invalid": ["status", "keyflow_id"]},
        }

        def review():
            return documentation_reference_failures(self.project, structure, _tracked("keeper.md"))

        with patch("agent_review_doc_references.NativeProbe.request", return_value=None):
            expected = review()
        with patch(
            "agent_review_doc_references.NativeProbe.request",
            side_effect=lambda _, operation, payload: responses.get(operation),
        ) as request:
            self.assertEqual(expected, review())
            request.assert_any_call("--completion-probe", "review-doc-path-roles", {
                "rows": [[True, False, True], [False, False, False]],
            })
            request.assert_any_call("--completion-probe", "review-doc-frontmatter", {
                "status": "planning", "kind": "human-reviewed-needed", "identifier": False,
            })
        self.assertTrue(any("still references" in item for item in expected))
        self.assertTrue(any("lowercase identifier" in item for item in expected))
        with patch(
            "agent_review_doc_references.NativeProbe.request",
            return_value={"roles": [True, 0], "invalid": ["type", "status"]},
        ):
            self.assertEqual(expected, review())

    def test_frontmatter_batch_keeps_order_precedence_and_private_values(self) -> None:
        valid = self.write("docs/ok.md", "")
        invalid = self.write(
            "docs/invalid.md", "---\nkeyflow_id: Private Name\nstatus: planning\ntype: Private\n---\n",
            frontmatter=False,
        )
        absent = self.write(
            "docs/missing.md", "---\nkeyflow_id: ''\nstatus: Private\ntype:\n---\n",
            frontmatter=False,
        )
        paths = [
            valid, invalid, self.write("docs/plain.md", "", frontmatter=False), absent,
            ".moru/skills/example.md", "docs/unreadable.md", valid,
        ]

        def check():
            return doc_reference_failures(self.project, paths, [])

        ok = {"invalid": []}
        wrong = {"invalid": ["status", "type", "keyflow_id"]}
        missing = {"absent": ["keyflow_id", "type"]}
        with patch("agent_review_doc_references.NativeProbe.available", return_value=False):
            with patch("agent_review_doc_references.NativeProbe.request", return_value=None):
                expected = check()
            self.assertIn("docs/unreadable.md", expected[0])
            self.assertIn("missing or empty keyflow_id, type", expected[-1])
            self.assertLess(expected[-1].index("Private Name"), expected[-1].index("no frontmatter"))
            self.assertLess(expected[-1].index("no frontmatter"), expected[-1].index("missing or empty"))
            with (
                patch("agent_review_doc_references.NativeProbe.request", return_value={
                    "rows": [ok, wrong, None, missing, ok], "total": 5,
                }) as request,
                patch("agent_review_doc_references._python_frontmatter_issues",
                      side_effect=AssertionError("discarded valid native result")),
            ):
                self.assertEqual(expected, check())
            complete = {"status": "stable", "kind": "human-reviewed-needed", "identifier": True}
            request.assert_called_once_with("--completion-probe", "review-doc-frontmatter-batch", {
                "rows": [
                    complete, {"status": "planning", "kind": None, "identifier": False},
                    None, {"status": None, "kind": "", "identifier": None}, complete,
                ], "report_limit": 8,
            })
            malformed = (
                [ok, ok], [ok, ok, ok, ok], [ok, ok, missing, False],
                [ok, ok, missing, {"invalid": ["type", "status"]}],
                [ok, ok, {"absent": ["type"]}, ok],
            )
            replies = [{"rows": rows} for rows in malformed]
            replies.extend([["not a dict"], {"rows": [ok, ok, missing, ok], "extra": True}])
            for reply in replies:
                with self.subTest(reply=reply), patch(
                    "agent_review_doc_references.NativeProbe.request", return_value=reply,
                ):
                    self.assertEqual(expected, check())

    def test_report_limit_splits_invalid_fields_and_keeps_total(self):
        from agent_review_doc_references import _frontmatter_failures

        bad = {"status": "x", "type": "x", "keyflow_id": "X"}
        records = [("missing", None)] + [(str(i), bad) for i in range(4)]
        invalid = {"invalid": ["status", "type", "keyflow_id"]}
        rows = [None, invalid, invalid, {"invalid": ["status"]}, {"invalid": []}]
        with patch("agent_review_doc_references.NativeProbe.request") as probe:
            probe.return_value = None
            expected = _frontmatter_failures(records, [])
            self.assertIn("(+5 more)", expected[0])
            probe.return_value = {"rows": rows, "total": 13}
            with patch("agent_review_doc_references._python_frontmatter_issues",
                       side_effect=AssertionError("unexpected fallback")):
                self.assertEqual(expected, _frontmatter_failures(records, []))
            for total in (True, 7, 8, 12, 14, 16):
                probe.return_value = {"rows": rows, "total": total}
                self.assertEqual(expected, _frontmatter_failures(records, []))

            probe.return_value = {"rows": [None] + [{"invalid": []}] * 4, "total": 1}
            self.assertEqual(expected, _frontmatter_failures(records, []))
            probe.return_value = {"rows": [None] * 8, "total": 24}
            self.assertNotIn("more)", _frontmatter_failures([("missing", None)] * 8, [])[0])

    def test_oversize_frontmatter_uses_python_without_per_file_calls(self) -> None:
        with (
            patch("agent_review_doc_references.NativeProbe.available", return_value=False),
            patch("agent_review_doc_references.NativeProbe.request") as request,
            patch("agent_review_doc_references._read", return_value=(
                FRONTMATTER.replace("stable", "invalid"), None,
            )),
        ):
            failures = doc_reference_failures(self.project, ["doc.md"] * 4097, [])
        request.assert_not_called()
        self.assertEqual(1, len(failures))
        self.assertIn("status: 'invalid'", failures[0])
        self.assertIn("(+4089 more)", failures[0])


def _tracked(*paths: str):
    """Stand in for the hook's tracked Markdown discovery command."""

    def run(command, project):  # noqa: ANN001 - mirrors CommandRunner
        return {"returncode": 0, "stdout": "\0".join(paths)}

    return run


class HookPassesTheRightPathsTests(unittest.TestCase):
    """The adapter between the diff and the checker, which the rules never see.

    Both defects here were invisible to the rule tests: the rules were correct
    and were handed the wrong input.
    """

    def test_a_renamed_document_is_reported_as_removed(self) -> None:
        """Git reports a move as R with previous_path, not as D.

        Reading `D` alone meant the most common way a document moves -- renaming
        it -- left every reference to the old name unchecked.
        """
        structure = {
            "discovery": {
                "path_metadata": {
                    "common/skills/a/new.md": {
                        "status": "R",
                        "previous_path": "common/skills/a/old.md",
                    }
                }
            }
        }

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "common" / "skills" / "a").mkdir(parents=True)
            (project / "common" / "skills" / "a" / "new.md").write_text(
                FRONTMATTER + "# New\n", encoding="utf-8"
            )
            (project / "keeper.md").write_text(
                FRONTMATTER + "See `common/skills/a/old.md`.\n", encoding="utf-8"
            )

            failures = documentation_reference_failures(
                project, structure, _tracked("keeper.md")
            )

        self.assertTrue(failures)
        self.assertTrue(
            any("still references common/skills/a/old.md" in f for f in failures)
        )

    def test_a_plain_deletion_is_still_reported(self) -> None:
        structure = {
            "discovery": {"path_metadata": {"common/skills/a/old.md": {"status": "D"}}}
        }

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "common").mkdir()
            (project / "keeper.md").write_text(
                FRONTMATTER + "See `common/skills/a/old.md`.\n", encoding="utf-8"
            )

            failures = documentation_reference_failures(
                project, structure, _tracked("keeper.md")
            )

        self.assertTrue(failures)

    def test_the_checker_reads_the_project_it_is_given(self) -> None:
        """A commit-range review reads a snapshot, not the working tree.

        The hook builds that snapshot and must hand it to this check; passing
        the live checkout would pass or fail on documents the review is not
        about. This pins that the project argument is what is read.
        """
        structure = {
            "discovery": {
                "path_metadata": {"workflows/skills/b.md": {"status": "M"}}
            }
        }

        with tempfile.TemporaryDirectory() as snapshot_dir:
            snapshot = Path(snapshot_dir)
            (snapshot / "workflows" / "skills").mkdir(parents=True)
            (snapshot / "workflows" / "skills" / "b.md").write_text(
                FRONTMATTER + "See `common/skills/gone/SKILL.md`.\n", encoding="utf-8"
            )

            failures = documentation_reference_failures(
                snapshot, structure, _tracked()
            )

        self.assertTrue(failures)
        self.assertTrue(any("gone/SKILL.md" in failure for failure in failures))

    def test_generated_output_is_not_searched_for_references(self) -> None:
        """A reference inside a regenerated artifact is not a break to fix.

        Widening the scan to reach a top-level README also reached
        `.agents/local/generated/` and `local/`, which are gitignored
        and rebuilt. Failing review on one would be a check that starts red.
        """
        structure = {
            "discovery": {"path_metadata": {"common/a/old.md": {"status": "D"}}}
        }

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "local").mkdir(parents=True)
            (project / "local" / "GENERATED_REPORT.md").write_text(
                FRONTMATTER + "See `common/a/old.md`.\n", encoding="utf-8"
            )
            (project / "keeper.md").write_text(
                FRONTMATTER + "Unrelated.\n", encoding="utf-8"
            )

            failures = documentation_reference_failures(
                project, structure, _tracked("keeper.md")
            )

        self.assertEqual([], failures)

    def test_external_repository_does_not_require_moru_frontmatter(self) -> None:
        structure = {
            "discovery": {"path_metadata": {"README.md": {"status": "M"}}}
        }

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("# Project\n", encoding="utf-8")

            failures = documentation_reference_failures(
                project, structure, _tracked("README.md")
            )

        self.assertEqual([], failures)

    def test_external_repository_still_checks_broken_links(self) -> None:
        structure = {
            "discovery": {"path_metadata": {"README.md": {"status": "M"}}}
        }

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "README.md").write_text("[missing](missing.md)\n", encoding="utf-8")

            failures = documentation_reference_failures(
                project, structure, _tracked("README.md")
            )

        self.assertTrue(any("missing.md" in failure for failure in failures))

    def test_moru_repository_keeps_its_frontmatter_contract(self) -> None:
        structure = {
            "discovery": {"path_metadata": {"README.md": {"status": "M"}}}
        }

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            for marker in (
                "index.md",
                "scripts/workflow.py",
                "common/skills/agent-operating-skill/SKILL.md",
            ):
                path = project / marker
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("marker\n", encoding="utf-8")
            (project / "README.md").write_text("# Moru\n", encoding="utf-8")

            failures = documentation_reference_failures(
                project, structure, _tracked("README.md")
            )

        self.assertTrue(any("frontmatter" in failure for failure in failures))


class RealRepositoryTests(unittest.TestCase):
    """Drive the adapter through git, not through a constructed metadata dict.

    The stubbed deletion test in this file passed while the check was blind to
    deletions because it supplied deleted metadata by hand. These tests build a
    real repository so the shared discovery must produce that metadata itself.
    """

    def setUp(self) -> None:
        self.project = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.project, ignore_errors=True)
        self.git("init", "-q")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")

    def git(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-C", str(self.project), *args],
            capture_output=True, text=True, check=False,
        )

    def run_command(self, command, project):  # noqa: ANN001 - mirrors CommandRunner
        result = subprocess.run(
            command, cwd=str(project), capture_output=True, text=True, check=False
        )
        return {
            "returncode": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
        }

    def write(self, relative: str, body: str) -> None:
        path = self.project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(FRONTMATTER + body, encoding="utf-8")

    def commit_initial(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-qm", "initial")

    def check(self) -> list[str]:
        discovery, _checked = changed_source_paths(self.project, self.run_command)
        return documentation_reference_failures(
            self.project, {"discovery": discovery}, self.run_command
        )

    def test_nested_workspace_paths_and_image_links_are_checked(self) -> None:
        self.write("writing/drafts/article.md", "# Article\n")
        self.write("README.md", "# Parent\n")
        self.commit_initial()
        workspace = self.project / "writing"
        image = workspace / "drafts" / "assets" / "cat.png"
        image.parent.mkdir()
        image.write_bytes(b"image")
        self.write("writing/drafts/article.md", "# Article\n![cat](assets/cat.png)\n")

        discovery, _checked = changed_source_paths(
            workspace, self.run_command, ["drafts/article.md"]
        )
        self.assertEqual(["drafts/article.md"], list(discovery["path_metadata"]))
        self.assertEqual(1, discovery["path_metadata"]["drafts/article.md"]["additions"])
        self.assertEqual([], documentation_reference_failures(
            workspace, {"discovery": discovery}, self.run_command
        ))

        image.unlink()
        failures = documentation_reference_failures(
            workspace, {"discovery": discovery}, self.run_command
        )
        self.assertTrue(any("drafts/article.md -> assets/cat.png" in x for x in failures))

    def test_deleting_a_tracked_document_is_discovered_from_git(self) -> None:
        self.write("common/a/old.md", "# Old\n")
        self.write("keeper.md", "See `common/a/old.md`.\n")
        self.commit_initial()
        self.git("rm", "-q", "common/a/old.md")

        failures = self.check()

        self.assertTrue(failures)
        self.assertTrue(any("keeper.md still references" in f for f in failures))

    def test_deleting_a_document_nobody_references_passes(self) -> None:
        self.write("common/a/old.md", "# Old\n")
        self.write("keeper.md", "Unrelated.\n")
        self.commit_initial()
        self.git("rm", "-q", "common/a/old.md")

        self.assertEqual([], self.check())

    def test_a_renamed_document_is_discovered_from_git(self) -> None:
        self.write("common/a/old.md", "# Old\n")
        self.write("keeper.md", "See `common/a/old.md`.\n")
        self.commit_initial()
        self.git("mv", "common/a/old.md", "common/a/new.md")

        failures = self.check()

        self.assertTrue(failures)
        self.assertTrue(any("keeper.md still references" in f for f in failures))

    def test_an_ignored_artifact_is_not_searched(self) -> None:
        """A regenerated report holding a stale path is not a break to fix."""
        self.write("common/a/old.md", "# Old\n")
        self.write("keeper.md", "Unrelated.\n")
        (self.project / ".gitignore").write_text("local/\n", encoding="utf-8")
        self.write("local/GENERATED_REPORT.md", "See `common/a/old.md`.\n")
        self.commit_initial()
        self.git("rm", "-q", "common/a/old.md")

        self.assertEqual([], self.check())


if __name__ == "__main__":
    unittest.main()
