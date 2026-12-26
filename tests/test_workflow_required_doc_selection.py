"""Required-doc selection: resolve entrypoints to content, then narrow.

These cover the two halves of the routing change together, because they only
make sense as a pair: resolution decides *which document* represents a guidance
area, and narrowing decides *how many* of them a route may mandate.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import workflow_doc_resolution  # noqa: E402
from agent_finish_gate_validators import validate_source_docs_evidence  # noqa: E402
from workflow_doc_resolution import (  # noqa: E402
    doc_size,
    is_pointer_entrypoint,
    resolve_guidance_docs,
)
from workflow_catalog import PLATFORM_CONCERNS, PLATFORMS  # noqa: E402
from workflow_route import (  # noqa: E402
    COMMAND_REQUIRED_DOCS,
    COMMANDS,
    CORE_REQUIRED_DOCS,
    MAX_REQUIRED_DOCS,
    resolve_docs,
    route_required_docs,
)

REVIEW_AND_COMMIT_REFERENCE = (
    "workflows/skills/review-and-commit/references/current-guidance.md"
)
REVIEW_AND_COMMIT_ENTRYPOINT = "workflows/skills/review-and-commit/SKILL.md"
MULTI_AGENT_ENTRYPOINT = "workflows/skills/multi-agent-collaboration/SKILL.md"
MULTI_AGENT_REFERENCE = (
    "workflows/skills/multi-agent-collaboration/references/current-guidance.md"
)
OPERATING_SKILL = "common/skills/agent-operating-skill/SKILL.md"
SOURCE_DRIVEN_REFERENCE = (
    "common/skills/source-driven-development/references/current-guidance.md"
)
BRANCH_CLEANUP_REFERENCE = (
    "common/skills/branch-cleanup/references/current-guidance.md"
)


class EntrypointResolutionTests(unittest.TestCase):
    def test_normal_routes_never_require_the_full_navigation_catalog(self) -> None:
        for command in ("analysis", "cleanup", "commit", "docs", "task", "bugfix"):
            with self.subTest(command=command):
                route = resolve_docs(command, None, [])
                self.assertEqual([], route["missing"])
                self.assertNotIn("index.md", route["required_docs"])
                self.assertIn(OPERATING_SKILL, route["required_docs"])

    def test_entry_navigation_does_not_recommend_duplicate_catalog_reading(self) -> None:
        entry = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        catalog = (ROOT / "index.md").read_text(encoding="utf-8")
        self.assertNotIn("Use `index.md` or the workflow router", entry)
        self.assertIn("bounded direct search first, `index.md` fallback", entry)
        self.assertIn("not an additional startup requirement", catalog)

    def test_pointer_vote_excludes_project_runtime_skill_copies(self) -> None:
        """Generated runtime state cannot outvote repository-owned guidance."""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            canonical = []
            for index in range(20):
                path = root / "common" / "skills" / f"skill-{index}" / "SKILL.md"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(f"# Canonical {index}\n\nRepository pointer body.\n", encoding="utf-8")
                canonical.append(path.relative_to(root).as_posix())
            for index in range(21):
                path = root / ".moru" / "runtime" / "skills" / f"copy-{index}" / "SKILL.md"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(f"# Runtime {index}\n\nRuntime copy body.\n", encoding="utf-8")

            self.assertTrue(is_pointer_entrypoint(root, canonical[0]))

    def test_pointer_entrypoint_resolves_to_its_reference(self) -> None:
        """A generated pointer is replaced by the document holding the rules."""
        # review-and-commit used to be the fixture here, but its entrypoint now
        # carries the review-hook evidence labels itself and is substantive.
        entrypoint = "common/skills/commit-workflow/SKILL.md"
        self.assertTrue(is_pointer_entrypoint(ROOT, entrypoint))

        self.assertEqual(
            ["common/skills/commit-workflow/references/current-guidance.md"],
            resolve_guidance_docs(ROOT, [entrypoint]),
        )

    def test_entrypoint_without_a_reference_is_kept_as_is(self) -> None:
        """The no-reference fallback: there is nothing else to route."""
        entrypoint = "platforms/android/skills/source-coverage/SKILL.md"
        self.assertFalse((ROOT / entrypoint).parent.joinpath(
            "references", "current-guidance.md"
        ).exists())

        self.assertEqual([entrypoint], resolve_guidance_docs(ROOT, [entrypoint]))

    def test_substantive_entrypoint_is_kept_alongside_its_reference(self) -> None:
        """An entrypoint with content of its own must not be dropped for it."""
        entrypoint = "workflows/skills/multi-agent-collaboration/SKILL.md"
        self.assertFalse(is_pointer_entrypoint(ROOT, entrypoint))

        self.assertEqual(
            [
                entrypoint,
                "workflows/skills/multi-agent-collaboration/references/current-guidance.md",
            ],
            resolve_guidance_docs(ROOT, [entrypoint]),
        )

    def test_core_contract_entrypoint_leaves_its_reference_on_demand(self) -> None:
        """`required_contract: core` makes the entrypoint the whole requirement."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            entrypoint = "platforms/android/skills/sample/SKILL.md"
            reference = "platforms/android/skills/sample/references/current-guidance.md"
            (root / reference).parent.mkdir(parents=True)
            (root / reference).write_text("# Detail\n\n" + "rule\n" * 4000, encoding="utf-8")
            (root / entrypoint).write_text(
                "---\nkeyflow_id: sys_sample\nstatus: review\ntype: ai-generated\n"
                "required_contract: core\n---\n\n# Sample\n\n## Must\n\n- Keep the rule.\n",
                encoding="utf-8",
            )

            self.assertEqual([entrypoint], resolve_guidance_docs(root, [entrypoint]))
            self.assertEqual([entrypoint, reference],
                             resolve_guidance_docs(root, [entrypoint, reference]))

    def test_non_skill_documents_pass_through_untouched(self) -> None:
        self.assertEqual(["AGENTS.md"], resolve_guidance_docs(ROOT, ["AGENTS.md"]))

    def test_a_corpus_entrypoint_is_not_read_a_second_time_to_classify_it(self) -> None:
        """The vote already digested it; asking about it must not re-read it.

        Validation resolves every route, which asked this question 285 times for
        36 documents the corpus scan had already digested.
        """
        entrypoint = "common/skills/commit-workflow/SKILL.md"
        is_pointer_entrypoint(ROOT, entrypoint)  # warm the corpus vote

        reads: list[str] = []
        original = workflow_doc_resolution._normalised_body

        def recording(root: Path, path: str) -> str:
            reads.append(path)
            return original(root, path)

        workflow_doc_resolution._normalised_body = recording
        try:
            self.assertTrue(is_pointer_entrypoint(ROOT, entrypoint))
        finally:
            workflow_doc_resolution._normalised_body = original

        self.assertEqual([], reads)

    def test_an_entrypoint_outside_the_corpus_is_still_classified(self) -> None:
        """The vote walks `<area>/skills/<name>/`; a document elsewhere is read."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for index in range(20):
                path = root / "common" / "skills" / f"skill-{index}" / "SKILL.md"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(f"# Canonical {index}\n\nShared body.\n", encoding="utf-8")
            outside = root / "vendor" / "SKILL.md"
            outside.parent.mkdir(parents=True, exist_ok=True)
            outside.write_text("# Vendor\n\nShared body.\n", encoding="utf-8")

            self.assertTrue(is_pointer_entrypoint(root, "vendor/SKILL.md"))


class RequiredDocMembershipTests(unittest.TestCase):
    def test_surface_group_selection_is_atomic_and_matches_required_docs(self):
        import workflow_doc_surfaces as surfaces
        from copy import deepcopy

        matches = [
            {"type": "request_intent", "name": "ui", "request_clauses": [1]},
            {"type": "request_intent", "name": "edit", "required_priority": 1,
             "narrows": ["ui", "owner"], "request_clauses": [0]},
            {"type": "path_surface", "name": "owner", "paths": ["src/App.kt"]},
            {"type": "path_surface", "name": "ref", "paths": ["src/Foo.kt"], "reference_only": True},
        ]
        rules = [{"docs": [row["name"]]} for row in matches]
        expected = deepcopy(matches)
        surfaces.required_surface_docs(expected)
        selection = [[0, "independent_change", True], [1, "explicit_required_priority", False],
                     [2, "verified_owner_path", False], [3, "reference_only_surface", False]]
        invalid = [*selection[:2], [2, "narrowed_by_a_more_specific_rule", False], selection[3]]
        for rows in (selection, invalid, selection[:-1], selection[:-1] + [[3, "verified_owner_path", False]], None):
            target = deepcopy(matches)
            reply = {"state": "valid", "groups": [[[0, 0]]] * 4, "selection": rows}
            with patch.object(surfaces.NativeProbe, "request", return_value=reply) as probe:
                groups = surfaces._surface_groups(ROOT, {"schema_version": 1}, rules, matches=target)
            self.assertEqual([[m["name"]] for m in matches], groups)
            self.assertEqual(expected if rows == selection else matches, target)
            self.assertEqual(1, probe.call_count)
            self.assertNotIn("paths", probe.call_args.args[2]["selection"][2])

    def test_application_prompts_preserve_lookup_exception(self) -> None:
        for name in ("use-moru-prompt.md", "apply-moru-request.md"):
            text = (ROOT / "templates" / name).read_text(encoding="utf-8")
            self.assertIn("checks of a supplied diagnosis", text)
            self.assertIn("Explicit change/PR reviews", text)
            self.assertNotIn("For multi-step tasks", text)
            self.assertNotIn("For any multi-step setup or follow-up task", text)
            self.assertNotIn("answer-only lookup or an explicitly accepted", text)

    def test_code_routes_do_not_fill_spare_budget_with_generic_details(self) -> None:
        from workflow_route import CODE_WORK_COMMANDS_REQUIRING_DISCIPLINE
        detail = "workflows/skills/ambiguity-gate/references/current-guidance.md"
        for command in CODE_WORK_COMMANDS_REQUIRING_DISCIPLINE:
            with self.subTest(command=command), patch("workflow_route.MAX_REQUIRED_DOCS", 100), \
                    patch("workflow_route.REQUIRED_DOC_BUDGET_BYTES", 1000000):
                required = route_required_docs(command, None, [], ())
                self.assertNotIn(detail, required)
                self.assertIn(REVIEW_AND_COMMIT_ENTRYPOINT, required)
                explicit = route_required_docs(command, None, [], (), surface_docs=[detail])
                self.assertIn(detail, explicit)

    def test_detail_filter_preserves_platform_and_explicit_risk_contracts(self) -> None:
        from workflow_route import _named_concern_docs, _select_within_budget
        entry = "platforms/android/skills/android-compose-ui/SKILL.md"
        detail = entry.replace("/SKILL.md", "/references/current-guidance.md")
        selected = _select_within_budget("feature", [[entry]], [])
        # A core-contract entrypoint is the platform requirement on its own.
        self.assertIn(entry, selected)
        self.assertNotIn(detail, selected)
        for command in ("feature", "build", "bugfix", "refactor"):
            required = route_required_docs(command, "web", ["security"], ())
            self.assertTrue(set(_named_concern_docs("web", ["security"])).issubset(required))

    def test_verified_owner_lookup_skips_catalog_search_and_optional_queue(self) -> None:
        with patch("workflow_route.search_docs_outcome") as search:
            route = resolve_docs(
                "analysis", None, [],
                request_text="Explain the return value of classify_request in scripts/workflow_request.py",
                surface_paths=["scripts/workflow_request.py"],
            )
        search.assert_not_called()
        self.assertEqual([OPERATING_SKILL], route["required_docs"])
        self.assertEqual([], route["reference_docs"])
        self.assertEqual("owner-lookup", route["document_search"]["backend"])
        self.assertEqual("resolved", route["document_search"]["status"])
        self.assertFalse(route["missing"])

    def test_only_unresolved_analysis_runs_natural_language_search(self) -> None:
        from workflow_search import SearchOutcome
        for command, paths, expected_calls in (
            ("analysis", [], 1),
            ("analysis", ["scripts/workflow_request.py"], 0),
            ("feature", [], 0),
            ("feature", ["scripts/workflow_request.py"], 0),
        ):
            with self.subTest(command=command, paths=paths), patch(
                "workflow_route.search_docs_outcome",
                return_value=SearchOutcome(results=[], backend="fixture"),
            ) as search:
                resolve_docs(command, None, [], request_text="Inspect scripts/workflow_request.py",
                             surface_paths=paths)
                self.assertEqual(expected_calls, search.call_count)

    def test_lookup_does_not_expand_incidental_implementation_candidates(self) -> None:
        from workflow_search import SearchOutcome
        candidate = "common/skills/code-conventions/SKILL.md"
        cases = (("android", "Does the API response have a default image?"),
                 ("web", "Where is the retry setting defined?"),
                 (None, "Explain what this function returns."))
        for platform, request in cases:
            with self.subTest(request=request):
                matches = [{"type": "path_surface", "paths": ["src/owner.py"],
                            "docs": [candidate]}]
                with patch("workflow_route.infer_surface_docs", return_value=([candidate], matches)), \
                     patch("workflow_route.search_docs_outcome", return_value=SearchOutcome(
                         results=[{"path": candidate}], backend="fixture")), \
                     patch("workflow_route.expand_required_doc_matches", return_value=[]) as graph:
                    route = resolve_docs("analysis", platform, [], request_text=request)
                self.assertEqual([OPERATING_SKILL], route["required_docs"])
                self.assertEqual([OPERATING_SKILL], graph.call_args.args[1])
                self.assertIn(candidate, route["reference_docs"])
                self.assertFalse(matches[0]["required_eligible"])
                self.assertEqual("lookup", route["reading_scope"]["mode"])

    def test_lookup_preserves_explicit_required_rule_and_its_dependency(self) -> None:
        required = "common/skills/secure-development-baseline/SKILL.md"
        dependency = "common/skills/api-contract-compatibility/SKILL.md"
        matches = [{"type": "request_intent", "docs": [required], "required_priority": 100}]
        edges = [{"path": dependency, "source": required, "relation": "frontmatter:requires"}]
        with patch("workflow_route.infer_surface_docs", return_value=([required], matches)), \
             patch("workflow_route.expand_required_doc_matches", return_value=edges):
            route = resolve_docs("analysis", None, [], surface_paths=["scripts/workflow_request.py"])
        self.assertTrue(set(resolve_guidance_docs(ROOT, [required])).issubset(route["required_docs"]))
        self.assertIn(dependency, route["required_docs"])
        self.assertTrue(matches[0]["required_eligible"])

    def test_implementation_still_expands_owner_candidates(self) -> None:
        owner = "common/skills/asset-lifecycle/SKILL.md"
        matches = [{"type": "path_surface", "paths": ["src/assets.py"], "docs": [owner]}]
        with patch("workflow_route.infer_surface_docs", return_value=([owner], matches)), \
             patch("workflow_route.expand_required_doc_matches", return_value=[]) as graph:
            route = resolve_docs("feature", None, [])
        self.assertIn(resolve_guidance_docs(ROOT, [owner])[-1], graph.call_args.args[1])
        self.assertTrue(set(resolve_guidance_docs(ROOT, [owner])).issubset(route["required_docs"]))
        self.assertNotIn("reading_scope", route)

    def test_keyword_neighbor_does_not_join_verified_owner_reading(self) -> None:
        owner = "common/skills/asset-lifecycle/SKILL.md"
        neighbor = "common/skills/branch-cleanup/SKILL.md"
        matches = [
            {"type": "request_intent", "docs": [neighbor], "required_priority": 0},
            {"type": "path_surface", "paths": ["src/assets.py"], "docs": [owner]},
        ]
        with patch("workflow_route.infer_surface_docs", return_value=([neighbor, owner], matches)), \
             patch("workflow_route.expand_required_doc_matches", return_value=[]):
            route = resolve_docs("prd", None, [], request_classified=True)
        self.assertTrue(set(resolve_guidance_docs(ROOT, [owner])).issubset(route["required_docs"]))
        self.assertTrue(set(resolve_guidance_docs(ROOT, [neighbor])).isdisjoint(route["required_docs"]))
        self.assertNotIn(neighbor, route["reference_docs"])
        self.assertFalse(matches[0]["required_eligible"])
        self.assertEqual("verified_owner_path", matches[1]["selection_reason"])

    def test_search_hit_cannot_seed_required_dependencies(self) -> None:
        from workflow_search import SearchOutcome
        source = "common/skills/branch-cleanup/SKILL.md"
        neighbor = "common/skills/asset-lifecycle/SKILL.md"
        required_dependency = "common/skills/secure-development-baseline/SKILL.md"
        edges = [{"path": required_dependency, "source": OPERATING_SKILL,
                  "relation": "frontmatter:requires"}]
        with patch("workflow_route.infer_surface_docs", return_value=([], [])), \
             patch("workflow_route.search_docs_outcome", return_value=SearchOutcome(
                 results=[{"path": source}], backend="fixture")), \
             patch("workflow_route.expand_required_doc_matches", return_value=edges) as required:
            route = resolve_docs("analysis", None, [], request_classified=True,
                                 request_text="Clarify the existing requirement")
        self.assertNotIn(source, required.call_args.args[1])
        self.assertNotIn(neighbor, route["required_docs"])
        self.assertIn(source, route["reference_docs"])
        self.assertIn(required_dependency, route["required_docs"])

    def test_explicit_surface_priority_is_not_demoted_with_keyword_candidates(self) -> None:
        from workflow_doc_surfaces import required_surface_docs
        matches = [{"type": "request_intent", "docs": ["required.md"],
                    "required_priority": 100}]
        self.assertEqual(["required.md"], required_surface_docs(matches))
        self.assertEqual("explicit_required_priority", matches[0]["selection_reason"])

    def test_focused_routes_do_not_fill_spare_slots_with_generic_intake(self) -> None:
        # The operating card now includes the shared shell queue and wait rules.
        limits = {"docs": 30000, "prd": 16_500, "task": 31000}
        for command, budget in limits.items():
            with self.subTest(command=command):
                route = resolve_docs(command, None, [], request_classified=True)
                self.assertLess(sum(doc_size(ROOT, p) for p in route["required_docs"]), budget)
                if command == "prd":
                    self.assertEqual([
                        OPERATING_SKILL, REVIEW_AND_COMMIT_ENTRYPOINT,
                        "workflows/skills/prd-creation/SKILL.md",
                        "workflows/skills/prd-creation/references/current-guidance.md",
                        "common/skills/product-spec-to-implementation/SKILL.md",
                        "common/skills/product-spec-to-implementation/references/current-guidance.md",
                        "workflows/skills/ambiguity-gate/SKILL.md",
                    ], route["required_docs"])
                self.assertIn("workflows/skills/ambiguity-gate/SKILL.md", route["required_docs"])
                for detail in (
                    "common/skills/task-intake-effort-routing/references/current-guidance.md",
                    "workflows/skills/ambiguity-gate/references/current-guidance.md",
                ):
                    self.assertNotIn(detail, route["required_docs"])
                    reachable = resolve_guidance_docs(
                        ROOT, [*route["reference_docs"], *route["required_docs"]]
                    )
                    if command == "task" and detail.startswith(
                        "common/skills/task-intake-effort-routing/"
                    ):
                        self.assertNotIn(detail, reachable)
                    else:
                        self.assertIn(detail, reachable)

    def test_focused_routes_still_require_explicit_risk_guidance(self) -> None:
        from workflow_route import _named_concern_docs
        expected = _named_concern_docs(None, ["security"])
        self.assertTrue(expected)
        for command in ("docs", "prd", "task"):
            with self.subTest(command=command):
                route = resolve_docs(command, None, ["security"], request_classified=True)
                self.assertTrue(set(expected).issubset(route["required_docs"]))

    def test_focused_route_preserves_a_directly_matched_detail(self) -> None:
        detail = "workflows/skills/ambiguity-gate/references/current-guidance.md"
        required = route_required_docs("prd", None, [], (), surface_docs=[detail])
        self.assertIn(detail, required)

    def test_every_route_delivers_the_shared_reading_contract_without_extra_reads(self) -> None:
        for command in COMMANDS:
            with self.subTest(command=command):
                required = route_required_docs(command, None, [], ())
                self.assertIn(OPERATING_SKILL, required)
                self.assertEqual(1, required.count(OPERATING_SKILL))
                self.assertNotIn(
                    "common/skills/agent-operating-skill/references/current-guidance.md",
                    required,
                )

    def test_analysis_short_circuits_to_operating_entrypoint_only(self) -> None:
        """A bounded investigation must not pay the full document-read cost."""
        self.assertEqual(
            [OPERATING_SKILL], route_required_docs("analysis", None, [], ())
        )

    def test_cleanup_uses_its_fixed_contract_without_document_search(self) -> None:
        with (
            patch("workflow_route.infer_surface_docs") as infer_surfaces,
            patch("workflow_route.search_docs_outcome") as search,
            patch("workflow_route.expand_required_doc_matches") as expand_graph,
        ):
            route = resolve_docs(
                "cleanup",
                None,
                ["worktree"],
                request_classified=True,
                request_text="remove the merged linked worktree",
            )

        infer_surfaces.assert_not_called()
        search.assert_not_called()
        expand_graph.assert_not_called()
        self.assertEqual(
            [OPERATING_SKILL, BRANCH_CLEANUP_REFERENCE],
            route["required_docs"],
        )
        self.assertEqual("fixed-route", route["document_search"]["backend"])
        self.assertEqual("resolved", route["document_search"]["status"])
        # Bound each owner as well as the pair, including the settled-worktree
        # and archive safeguards now in the cleanup reference.
        self.assertLess(doc_size(ROOT, OPERATING_SKILL), 5_300)
        self.assertLess(doc_size(ROOT, BRANCH_CLEANUP_REFERENCE), 15_200)
        self.assertLess(
            sum(doc_size(ROOT, doc) for doc in route["required_docs"]),
            20_500,
        )

    def test_cleanup_with_a_separate_risk_keeps_full_document_selection(self) -> None:
        route = resolve_docs(
            "cleanup",
            None,
            ["security"],
            request_classified=True,
        )

        # Not the fixed cleanup contract, but still deterministic.
        self.assertEqual("deterministic-route", route["document_search"]["backend"])
        self.assertEqual("resolved", route["document_search"]["status"])
        self.assertTrue(
            any("security" in doc for doc in route["required_docs"]),
            route["required_docs"],
        )

    def test_commit_push_pr_follow_up_keeps_only_the_lightweight_contract(self) -> None:
        """Publishing an already-reviewed change is not a release lifecycle."""
        request = "커밋하고 푸시한 뒤 develop 대상 PR까지 생성해줘"
        route = resolve_docs(
            "commit",
            None,
            ["commit", "branch", "push", "pull-request"],
            request_classified=True,
            request_text=request,
        )

        self.assertEqual(
            [
                OPERATING_SKILL,
                REVIEW_AND_COMMIT_ENTRYPOINT,
            ],
            route["required_docs"],
        )
        self.assertIn(
            "common/skills/commit-workflow/references/current-guidance.md",
            route["reference_docs"],
        )
        self.assertNotIn(
            "common/skills/commit-workflow/SKILL.md", route["reference_docs"]
        )
        self.assertLess(sum((ROOT / doc).stat().st_size for doc in route["required_docs"]), 12000)
        self.assertNotIn(REVIEW_AND_COMMIT_REFERENCE, route["required_docs"])
        self.assertFalse(
            any("release-" in doc for doc in route["required_docs"]),
            route["required_docs"],
        )

    def test_an_outside_concern_adds_its_own_docs_and_not_the_tier_walk(self) -> None:
        """Naming a risk is answered with that risk, not with the whole policy.

        A concern outside the publication family used to drop the compact route
        and fall through to the budgeted tier walk. One `--concern verification`
        then returned 11 documents where three were needed, and six of the eight it
        added came from the walk rather than the concern: branch-strategy twice,
        worktree-hygiene, the review-and-commit reference. The caller asked
        about verification and was handed branch strategy.
        """

        base = resolve_docs(
            "commit", None, ["commit", "pull-request"],
            request_classified=True, request_text="커밋하고 PR 만들어줘",
        )["required_docs"]
        with_concern = resolve_docs(
            "commit", None, ["commit", "pull-request", "verification"],
            request_classified=True, request_text="커밋하고 PR 만들어줘",
        )["required_docs"]

        added = [doc for doc in with_concern if doc not in base]
        self.assertEqual(base, with_concern[: len(base)])
        # Exactly what the `verification` concern names, resolved to references.
        self.assertEqual(
            [
                "common/skills/verification-policy/references/current-guidance.md",
                "common/skills/testing/SKILL.md",
                "common/skills/scenario-driven-testing/references/current-guidance.md",
                "common/skills/definition-of-done/references/current-guidance.md",
            ],
            added,
        )
        for unrelated in ("branch-strategy", "worktree-hygiene"):
            with self.subTest(unrelated=unrelated):
                self.assertFalse(
                    any(unrelated in doc for doc in with_concern), with_concern
                )

    def test_a_publication_concern_still_adds_nothing(self) -> None:
        """The compact review card already covers branch, push and PR checks."""

        docs = resolve_docs(
            "commit", None, ["commit", "branch", "push", "pull-request"],
            request_classified=True, request_text="커밋하고 푸시하고 PR",
        )["required_docs"]

        self.assertEqual(
            [
                OPERATING_SKILL,
                REVIEW_AND_COMMIT_ENTRYPOINT,
            ],
            docs,
        )

    def test_commit_route_keeps_release_guidance_for_a_tag_concern(self) -> None:
        route = resolve_docs(
            "commit",
            None,
            ["commit", "tag"],
            request_classified=True,
            request_text="commit then publish the release tag",
        )

        for area in (
            "workflows/skills/release-readiness/",
            "common/skills/release-deployment/",
            "common/skills/release-versioning/",
        ):
            with self.subTest(area=area):
                self.assertTrue(
                    any(area in doc for doc in route["required_docs"]),
                    route["required_docs"],
                )

    def test_every_route_enforcing_the_review_hook_delivers_its_contract(self) -> None:
        """The defect that motivated this change: the hook rejected work for a
        labelled structure contract the route never put in front of the agent."""
        checked = 0
        for command in [
            "task",
            "feature",
            "bugfix",
            "refactor",
            "release",
            "review",
            "commit",
            "docs",
            "product",
        ]:
            route = resolve_docs(command, None, [], request_classified=True)
            if "review hook" not in route["gates"]:
                continue
            checked += 1
            with self.subTest(command=command):
                self.assertIn(REVIEW_AND_COMMIT_ENTRYPOINT, route["required_docs"])
        self.assertTrue(checked, "expected at least one review-hook route")

    def test_review_hook_contract_survives_a_crowded_route(self) -> None:
        """Guaranteed gate docs are exempt from the byte budget, so a route
        with many surface matches cannot squeeze the contract out."""
        route = resolve_docs(
            "task",
            "android",
            [],
            request_classified=True,
            request_text="add a compose screen and update the release notes",
            surface_paths=["scripts/workflow_route.py", "app/src/main/Home.kt"],
        )

        self.assertIn("review hook", route["gates"])
        self.assertIn(REVIEW_AND_COMMIT_ENTRYPOINT, route["required_docs"])

    def test_standard_code_routes_load_only_final_gate_contracts(self) -> None:
        """Compact code routes load the final review contract, while removed
        intermediate gates no longer pull their documents into every task."""

        for command in ("task", "feature", "bugfix", "refactor"):
            with self.subTest(command=command):
                route = resolve_docs(command, None, [], request_classified=True)
                required = set(route["required_docs"])
                references = set(route["reference_docs"])

                self.assertIn(OPERATING_SKILL, required)
                self.assertIn(REVIEW_AND_COMMIT_ENTRYPOINT, required)
                self.assertNotIn(MULTI_AGENT_ENTRYPOINT, required)
                self.assertNotIn(SOURCE_DRIVEN_REFERENCE, required)
                self.assertNotIn("AGENTS.md", required)
                self.assertNotIn(REVIEW_AND_COMMIT_REFERENCE, required)
                self.assertNotIn(MULTI_AGENT_REFERENCE, required)
                self.assertNotIn("AGENTS.md", references)
                self.assertNotIn("index.md", references)
                self.assertIn(REVIEW_AND_COMMIT_REFERENCE, references)
                self.assertNotIn(MULTI_AGENT_REFERENCE, references)

                required_bytes = sum(doc_size(ROOT, doc) for doc in required)
                self.assertLessEqual(required_bytes, 40_000)

    def test_concise_gate_entrypoints_keep_the_machine_checked_contracts(self) -> None:
        review_text = (ROOT / REVIEW_AND_COMMIT_ENTRYPOINT).read_text(encoding="utf-8")
        multi_text = (ROOT / MULTI_AGENT_ENTRYPOINT).read_text(encoding="utf-8")

        for label in (
            "owner:",
            "allowed imports:",
            "forbidden imports:",
            "callers/tests:",
            "verification:",
        ):
            with self.subTest(review_label=label):
                self.assertIn(label, review_text)
        for contract in ("parallel_execution", "on demand", "serial reason"):
            with self.subTest(multi_agent_contract=contract):
                self.assertIn(contract, multi_text)

    def test_gate_specific_routes_keep_their_detailed_guidance(self) -> None:
        review_route = resolve_docs("review", None, [], request_classified=True)
        multi_route = resolve_docs("multi-agent", None, [], request_classified=True)

        self.assertIn(REVIEW_AND_COMMIT_REFERENCE, review_route["required_docs"])
        self.assertIn(MULTI_AGENT_REFERENCE, multi_route["required_docs"])

    def test_explicit_figma_routes_require_common_and_platform_cards(self) -> None:
        cases = (
            (
                "android",
                "Implement this Figma handoff with Jetpack Compose.",
                "platforms/android/skills/figma-to-android/SKILL.md",
            ),
            (
                "ios",
                "Implement this Figma handoff with UIKit.",
                "platforms/ios/skills/figma-to-ios/SKILL.md",
            ),
            (
                "web",
                "Implement this Figma handoff in the Web application.",
                "platforms/web/skills/figma-to-web/SKILL.md",
            ),
        )
        common_guidance = (
            "common/skills/figma-handoff/references/current-guidance.md"
        )

        for platform, request_text, platform_card in cases:
            with self.subTest(platform=platform):
                route = resolve_docs(
                    "feature",
                    platform,
                    [],
                    request_classified=True,
                    request_text=request_text,
                )

                self.assertIn(common_guidance, route["required_docs"])
                self.assertIn(platform_card, route["required_docs"])

    def test_named_concern_docs_are_never_budget_dropped(self) -> None:
        """An explicitly named concern is the strongest signal available."""
        route = resolve_docs("docs", None, ["branch"], request_classified=True)

        for area in ("branch-strategy", "worktree-hygiene"):
            with self.subTest(area=area):
                self.assertTrue(
                    any(
                        f"common/skills/{area}/" in doc
                        for doc in route["required_docs"]
                    ),
                    f"{area} was dropped from required_docs",
                )

    def test_required_docs_stay_within_the_selection_cap(self) -> None:
        for command in ("triage", "task", "bugfix", "release", "review", "feature",
                        "build", "refactor", "code-simplify"):
            with self.subTest(command=command):
                route = resolve_docs(
                    command, None, [], request_classified=True,
                    request_text="update the router and verify it",
                )
                self.assertLessEqual(len(route["required_docs"]), MAX_REQUIRED_DOCS)

    def test_shared_build_feature_workflow_has_the_same_reading_contract(self) -> None:
        for concerns in ([], ["testing"]):
            build = resolve_docs("build", None, concerns)
            feature = resolve_docs("feature", None, concerns)
            self.assertEqual(build["required_docs"], feature["required_docs"])

    def test_deferring_one_detail_does_not_discard_later_explicit_guidance(self) -> None:
        from workflow_route import _select_within_budget
        detail = "workflows/skills/ambiguity-gate/references/current-guidance.md"
        needed = "common/skills/task-intake-effort-routing/SKILL.md"
        selected = _select_within_budget("bugfix", [[detail, needed]], [],
                                       explicit_docs=[needed])
        self.assertNotIn(detail, selected)
        self.assertIn(needed, selected)

    def test_exhausted_budget_does_not_resolve_any_optional_docs(self) -> None:
        from workflow_route import REQUIRED_DOC_BUDGET_BYTES, _select_within_budget

        for selected, spent in (([], REQUIRED_DOC_BUDGET_BYTES),
                                (["selected"] * MAX_REQUIRED_DOCS, 0)):
            with self.subTest(spent=spent), patch("workflow_route.resolve_guidance_docs") as resolve:
                self.assertIs(
                    _select_within_budget("bugfix", [["optional.md"]], selected, prespent_bytes=spent),
                    selected,
                )
                resolve.assert_not_called()

    def test_budget_crossing_keeps_the_document_and_skips_later_tiers(self) -> None:
        from workflow_route import REQUIRED_DOC_BUDGET_BYTES, _select_within_budget

        with patch("workflow_route.resolve_guidance_docs", side_effect=[[], ["first.md"]]) as resolve:
            with patch("workflow_route.doc_size", return_value=2):
                self.assertEqual(
                    _select_within_budget(
                        "bugfix", [["first.md"], ["later.md"]], [],
                        prespent_bytes=REQUIRED_DOC_BUDGET_BYTES - 1,
                    ),
                    ["first.md"],
                )
            self.assertEqual(resolve.call_count, 2)

    def test_required_docs_carry_content_not_pointers(self) -> None:
        """The point of the change: mandatory reading must not be boilerplate."""
        route = resolve_docs("release", None, [], request_classified=True)
        core = {doc for doc in CORE_REQUIRED_DOCS}

        pointers = [
            doc
            for doc in route["required_docs"]
            if doc not in core and is_pointer_entrypoint(ROOT, doc)
        ]
        self.assertEqual([], pointers)

    def test_reading_manifest_contains_only_required_or_reference_docs(self) -> None:
        """Routing provenance is not itself a second reading queue."""
        route = resolve_docs(
            "task", None, [], request_classified=True,
            request_text="update the workflow router",
        )
        self.assertFalse(set(route["required_docs"]) & set(route["reference_docs"]))
        self.assertNotIn("AGENTS.md", route["required_docs"] + route["reference_docs"])
        self.assertNotIn("index.md", route["required_docs"] + route["reference_docs"])

    def test_required_docs_exist_on_disk(self) -> None:
        for command in ("task", "release", "review", "triage"):
            with self.subTest(command=command):
                route = resolve_docs(command, None, [], request_classified=True)
                for doc in route["required_docs"]:
                    self.assertTrue((ROOT / doc).exists(), doc)

    def test_no_route_has_an_empty_required_manifest(self) -> None:
        """`source docs` would be vacuous, and the gate has a separate branch."""
        for command in ("task", "release", "review", "triage", "analysis"):
            with self.subTest(command=command):
                route = resolve_docs(command, None, [], request_classified=True)
                self.assertTrue(route["required_docs"])


TRIAGE_GATE_DOCS = (
    "common/skills/product-spec-to-implementation/references/current-guidance.md",
    "workflows/skills/retrospective-learning/SKILL.md",
)


class AdvisoryRequiredDocsTests(unittest.TestCase):
    """An advisory route satisfies no gate, so it does not require gate contracts.

    The prompt hook's triage listing required both documents above only because
    the route lists `alignment brief` and `retrospective check`. Those gates run
    under `moru-hook start`, whose non-advisory route still requires them.
    """

    def test_advisory_triage_demotes_gate_driven_docs_to_reference(self) -> None:
        route = resolve_docs("triage", None, [], advisory=True)

        self.assertEqual([OPERATING_SKILL], route["required_docs"])
        self.assertIn(
            "workflows/skills/request-triage/references/current-guidance.md",
            route["reference_docs"],
        )
        for doc in TRIAGE_GATE_DOCS:
            with self.subTest(doc=doc):
                self.assertNotIn(doc, route["required_docs"])
                self.assertIn(doc, route["reference_docs"])

    def test_non_advisory_triage_still_requires_gate_driven_docs(self) -> None:
        full = resolve_docs("triage", None, [], request_classified=True)
        advisory = resolve_docs("triage", None, [], advisory=True)

        for doc in TRIAGE_GATE_DOCS:
            self.assertIn(doc, full["required_docs"])
        self.assertIn("workflows/skills/request-triage/references/current-guidance.md",
                      full["required_docs"])
        self.assertEqual(full["docs"], advisory["docs"])
        self.assertEqual(full["gates"], advisory["gates"])

    def test_advisory_split_covers_every_document_the_full_route_covers(self) -> None:
        for command in ("triage", "task", "release", "bugfix", "prd", "analysis"):
            with self.subTest(command=command):
                full = resolve_docs(command, None, [], request_classified=True)
                advisory = resolve_docs(command, None, [], advisory=True)
                required = set(advisory["required_docs"])
                reference = set(advisory["reference_docs"])

                self.assertFalse(required & reference)
                self.assertEqual(
                    set(full["required_docs"]) | set(full["reference_docs"]),
                    required | reference,
                )
                self.assertEqual(full["missing"], advisory["missing"])

    def test_advisory_keeps_caller_named_concern_docs(self) -> None:
        from workflow_route import _named_concern_docs

        expected = _named_concern_docs(None, ["security"])
        route = resolve_docs("task", None, ["security"], advisory=True)

        self.assertTrue(set(expected).issubset(route["required_docs"]))

    def test_advisory_does_not_require_the_platform_card_set(self) -> None:
        """The platform cards are identical for every route on that platform.

        An advisory route has no request text, so it cannot say which of them
        this request needs. Naming `--platform android` before a field lookup
        required 28.5 KB of Android architecture the lookup never opened.
        """

        for platform in ("android", "web", "ios"):
            with self.subTest(platform=platform):
                route = resolve_docs("task", platform, [], advisory=True)

                self.assertEqual([OPERATING_SKILL], route["required_docs"])
                for doc in PLATFORMS[platform]:
                    self.assertNotIn(doc, route["required_docs"])
                    self.assertIn(doc, route["docs"])

    def test_advisory_still_requires_the_platform_cards_a_concern_names(self) -> None:
        route = resolve_docs("task", "android", ["compose"], advisory=True)
        expected = resolve_guidance_docs(
            ROOT, list(PLATFORM_CONCERNS[("android", "compose")])
        )

        self.assertTrue(set(expected).issubset(route["required_docs"]))

    def test_a_demoted_gate_doc_takes_its_required_dependency_with_it(self) -> None:
        core_dependency = "common/skills/secure-development-baseline/SKILL.md"
        gate_dependency = "common/skills/asset-lifecycle/SKILL.md"
        edges = [
            {"path": core_dependency, "source": OPERATING_SKILL,
             "relation": "frontmatter:requires"},
            {"path": gate_dependency, "source": TRIAGE_GATE_DOCS[1],
             "relation": "frontmatter:requires"},
        ]
        with patch(
            "workflow_route.expand_required_doc_matches",
            side_effect=[edges, edges, [edges[0]]],
        ):
            full = resolve_docs("triage", None, [], request_classified=True)
            advisory = resolve_docs("triage", None, [], advisory=True)

        self.assertIn(gate_dependency, full["required_docs"])
        self.assertIn(core_dependency, advisory["required_docs"])
        self.assertNotIn(gate_dependency, advisory["required_docs"])
        self.assertIn(gate_dependency, advisory["reference_docs"])

    def test_advisory_never_requires_what_the_real_route_does_not(self) -> None:
        # Withholding gate docs freed budget that lower tiers used to refill, so
        # code-simplify and refactor advisory routes required two references the
        # real routes leave on demand.
        for command in sorted(COMMANDS):
            with self.subTest(command=command):
                full = resolve_docs(command, None, [], request_classified=True)
                advisory = resolve_docs(command, None, [], advisory=True)

                self.assertLessEqual(
                    set(advisory["required_docs"]), set(full["required_docs"])
                )
                self.assertFalse(
                    set(advisory["required_docs"]) & set(advisory["reference_docs"])
                )
                self.assertEqual(
                    set(full["required_docs"]) | set(full["reference_docs"]),
                    set(advisory["required_docs"]) | set(advisory["reference_docs"]),
                )


class CommandDocumentsSurviveTheSelectionCapTests(unittest.TestCase):
    """The route's own procedure is not the budget's to spend.

    Risk concerns became requirable on inference, and they are selected before
    the tier walk. Counting them against the cap let one keyword evict the
    command's own reference: "log in the error to the console" infers `auth`,
    and the bugfix route lost its debugging procedure. The repair that fixed
    this reproduced it on its own start hook -- nine required documents, four of
    them auth and security cards, and no bugfix card at all.
    """

    FALSE_POSITIVES = (
        "permissions.md 오타 수정",
        "add a login screen and rename the button",
    )

    def test_an_inferred_concern_cannot_evict_the_command_workflow(self) -> None:
        from workflow_request import infer_concerns_from_request

        expected = resolve_guidance_docs(
            ROOT, list(COMMAND_REQUIRED_DOCS["bugfix"])
        )
        for text in self.FALSE_POSITIVES:
            with self.subTest(text=text):
                inferred = infer_concerns_from_request(text)
                route = resolve_docs(
                    "bugfix", None, inferred, request_classified=True,
                    inferred_concerns=inferred, request_text=text,
                )

                self.assertTrue(inferred, "the case no longer infers a concern")
                self.assertTrue(set(expected).issubset(route["required_docs"]))

    def test_a_named_concern_cannot_evict_it_either(self) -> None:
        expected = resolve_guidance_docs(ROOT, list(COMMAND_REQUIRED_DOCS["bugfix"]))
        route = resolve_docs(
            "bugfix", None, ["security", "auth", "billing", "testing"],
            request_classified=True,
        )

        self.assertTrue(set(expected).issubset(route["required_docs"]))

    def test_a_tiny_cap_still_keeps_the_command_workflow(self) -> None:
        with patch("workflow_route.MAX_REQUIRED_DOCS", 1):
            route = resolve_docs("bugfix", None, ["security"], request_classified=True)

        self.assertIn("workflows/skills/bugfix-debugging/SKILL.md", route["required_docs"])


class RequiredDocumentReasonTests(unittest.TestCase):
    """Every required document names the rule that made it mandatory.

    The reasons are derived from the same registries the selection walked, so
    they cannot drift from it, and they exist to make one thing visible: a
    document required only because the caller named a platform.
    """

    def test_every_required_doc_has_a_reason(self) -> None:
        for command in ("bugfix", "feature", "task", "docs", "review", "analysis"):
            for platform in (None, "android", "web"):
                with self.subTest(command=command, platform=platform):
                    route = resolve_docs(
                        command, platform, [], request_classified=True,
                        request_text="update the retry handler",
                    )
                    reasons = route["required_doc_reasons"]

                    self.assertEqual(
                        route["required_docs"], [item["doc"] for item in reasons]
                    )
                    for item in reasons:
                        self.assertTrue(item["reason"], item["doc"])

    def test_the_core_command_and_platform_rules_are_named_apart(self) -> None:
        route = resolve_docs("bugfix", "android", [], request_classified=True)
        reasons = {item["doc"]: item["reason"] for item in route["required_doc_reasons"]}

        self.assertEqual(
            "core_reading_contract", reasons[OPERATING_SKILL]
        )
        self.assertEqual(
            "command_workflow:bugfix",
            reasons["workflows/skills/bugfix-debugging/SKILL.md"],
        )
        self.assertEqual(
            "platform_default:android",
            reasons["platforms/android/skills/android-architecture/references/current-guidance.md"],
        )

    def test_a_named_concern_outranks_the_platform_default(self) -> None:
        route = resolve_docs("task", "android", ["compose"], request_classified=True)
        reasons = {item["doc"]: item["reason"] for item in route["required_doc_reasons"]}

        compose = [doc for doc in reasons if "android-compose-ui" in doc]
        self.assertTrue(compose)
        for doc in compose:
            self.assertEqual("concern_named:compose", reasons[doc])

    def test_plain_android_compose_concern_does_not_require_specialized_source_or_entry_docs(self) -> None:
        route = resolve_docs(
            "feature",
            "android",
            ["compose"],
            request_classified=True,
            request_text="입력창 활성 상태를 바꿔줘",
        )

        for doc in (
            "platforms/android/skills/android-external-skill-source-coverage/references/current-guidance.md",
            "platforms/android/skills/source-coverage/SKILL.md",
            "platforms/android/skills/android-compose-ui/references/official-source-surfaces.md",
            "platforms/android/skills/android-module-structure/references/compose-entry-contracts.md",
        ):
            self.assertNotIn(doc, route["required_docs"])
        self.assertLessEqual(len(route["required_docs"]), 10)

    def test_plain_android_navigation_concern_does_not_assume_deep_links(self) -> None:
        route = resolve_docs(
            "feature",
            "android",
            ["navigation"],
            request_classified=True,
            request_text="사용자를 누르면 화면 안의 작성 상태로 전환돼",
        )

        self.assertNotIn(
            "platforms/android/skills/android-architecture/references/navigation-deep-links.md",
            route["required_docs"],
        )

    def test_chatty_screen_state_followup_stays_off_specialized_android_cards(self) -> None:
        route = resolve_docs(
            "feature",
            "android",
            ["compose", "navigation"],
            request_classified=True,
            request_text=(
                "아 그리고 사용자 누르면 화면 전환되니깐 하단에 입력창 + "
                "입력 전송 버튼 셋다 비활성화야."
            ),
            surface_paths=[
                "feature/chatty/ui/src/main/kotlin/example/ChattyNewMessageScreen.kt",
                "feature/chatty/ui/src/main/kotlin/example/ChattyNewMessageRoute.kt",
            ],
        )

        for doc in (
            "platforms/android/skills/android-external-skill-source-coverage/references/current-guidance.md",
            "platforms/android/skills/source-coverage/SKILL.md",
            "platforms/android/skills/android-compose-ui/references/official-source-surfaces.md",
            "platforms/android/skills/android-module-structure/references/compose-entry-contracts.md",
            "platforms/android/skills/android-architecture/references/navigation-deep-links.md",
        ):
            self.assertNotIn(doc, route["required_docs"])
        self.assertLessEqual(len(route["required_docs"]), 10)

    def test_an_inferred_non_risk_concern_is_never_credited(self) -> None:
        """It cannot require a document, so it cannot be why one is required."""

        route = resolve_docs(
            "feature", "ios", ["swift"], request_classified=True,
            inferred_concerns=["swift"],
            request_text="다크모드 토글을 SwiftUI로 추가해줘",
        )

        for item in route["required_doc_reasons"]:
            self.assertNotIn("concern_inferred:", item["reason"])
            self.assertNotIn("concern_named:swift", item["reason"])


class InferredRiskConcernTests(unittest.TestCase):
    """The exception: inference alone requires the cards a miss cannot undo.

    A false positive here costs one or two cards. A miss costs a permission, a
    charge, a secret, a migration, or a release being changed without the card
    that says how not to break it.
    """

    RISK_CARDS = (
        ("security", "common/skills/secure-development-baseline/SKILL.md"),
        ("auth", "product-patterns/skills/auth-rbac-permissions/SKILL.md"),
        ("billing", "product-patterns/skills/billing-entitlements/SKILL.md"),
        ("credential-broker",
         "product-patterns/skills/agent-credential-broker-ideation/SKILL.md"),
    )

    def test_an_inferred_risk_concern_is_still_required(self) -> None:
        for concern, doc in self.RISK_CARDS:
            with self.subTest(concern=concern):
                route = resolve_docs(
                    "feature", None, [concern], request_classified=True,
                    inferred_concerns=[concern],
                )
                expected = resolve_guidance_docs(ROOT, [doc])

                self.assertTrue(set(expected).issubset(route["required_docs"]))

    def test_a_request_reaches_the_auth_cards_without_the_design_card(self) -> None:
        from workflow_request import infer_concerns_from_request

        text = "로그인 API에 JWT 토큰 검증 추가해줘"
        inferred = infer_concerns_from_request(text)
        route = resolve_docs(
            "feature", None, inferred, request_classified=True,
            inferred_concerns=inferred, request_text=text,
        )
        auth_docs = resolve_guidance_docs(
            ROOT, ["product-patterns/skills/auth-rbac-permissions/SKILL.md"]
        )

        self.assertIn("auth", inferred)
        self.assertNotIn("design-system", inferred)
        self.assertTrue(set(auth_docs).issubset(route["required_docs"]))
        self.assertNotIn(
            "common/skills/design-system/SKILL.md", route["required_docs"]
        )

    def test_the_note_says_which_inferred_concerns_became_required(self) -> None:
        from workflow_request import inferred_concern_note

        note = inferred_concern_note(["performance", "security"])

        self.assertIn("`performance`", note)
        self.assertIn("on-demand references", note)
        self.assertIn("`security`", note)
        self.assertIn("required on inference alone", note)


class InferredConcernTests(unittest.TestCase):
    """Keyword inference routes a concern's documents, but never requires them."""

    PERFORMANCE_DOCS = (
        "common/skills/performance-verification/SKILL.md",
        "common/skills/performance-verification/references/current-guidance.md",
    )

    def test_an_inferred_concern_changes_no_required_doc(self) -> None:
        plain = resolve_docs("bugfix", None, [], request_classified=True)
        inferred = resolve_docs(
            "bugfix", None, ["performance"], request_classified=True,
            inferred_concerns=["performance"],
        )

        self.assertEqual(plain["required_docs"], inferred["required_docs"])
        # On demand, the entrypoint is listed; it links its own reference.
        self.assertIn(self.PERFORMANCE_DOCS[0], inferred["reference_docs"])

    def test_a_named_concern_is_still_required(self) -> None:
        named = resolve_docs("bugfix", None, ["performance"], request_classified=True)

        for doc in self.PERFORMANCE_DOCS:
            with self.subTest(doc=doc):
                self.assertIn(doc, named["required_docs"])

    def test_a_negated_request_only_infers_a_reference(self) -> None:
        from workflow_request import infer_concerns_from_request

        text = "this is not a performance change"
        inferred = infer_concerns_from_request(text)
        route = resolve_docs(
            "bugfix", None, inferred, request_classified=True,
            inferred_concerns=inferred, request_text=text,
        )

        self.assertIn("performance", inferred)
        for doc in self.PERFORMANCE_DOCS:
            with self.subTest(doc=doc):
                self.assertNotIn(doc, route["required_docs"])

    def test_request_path_preserves_explicit_concern_over_negated_hint(self) -> None:
        import contextlib
        import io
        import json
        import workflow

        for text in ("this is not a performance change", "성능 최적화가 아니라 문구만 수정해줘"):
            for explicit in (False, True):
                with self.subTest(text=text, explicit=explicit):
                    argv = ["route", "bugfix", "--request", text, "--format", "json"]
                    if explicit:
                        argv += ["--concern", "performance"]
                    output = io.StringIO()
                    # Intake authorization is tested separately; exercise the
                    # real CLI parsing, inference, search and selection here.
                    with patch.object(workflow, "route_intake_decision",
                                      return_value=({"clarity": "clear-exact"}, [])), \
                         contextlib.redirect_stdout(output):
                        self.assertEqual(0, workflow.print_route(workflow.build_parser().parse_args(argv)))
                    route = json.loads(output.getvalue())
                    for doc in self.PERFORMANCE_DOCS:
                        self.assertEqual(explicit, doc in route["required_docs"])


class ConcernReferenceDocTests(unittest.TestCase):
    """A named concern requires its primary card; its companions stay on demand."""

    # The testing card is a core contract; its reference is on demand.
    TESTING = "common/skills/testing/SKILL.md"
    COMPANIONS = (
        "common/skills/scenario-driven-testing/references/current-guidance.md",
        "common/skills/verification-policy/references/current-guidance.md",
    )

    def test_ambiguity_contract_is_not_exchanged_for_testing_docs(self) -> None:
        entry = "workflows/skills/ambiguity-gate/SKILL.md"
        detail = "workflows/skills/ambiguity-gate/references/current-guidance.md"
        for concerns in ([], ["testing"]):
            route = resolve_docs("bugfix", None, concerns)
            self.assertIn(entry, route["required_docs"])
            self.assertNotIn(detail, route["required_docs"])
            self.assertNotIn(detail, route["reference_docs"])
        self.assertIn(detail, resolve_docs("ambiguity", None, [])["required_docs"])
        self.assertIn(detail, route_required_docs("bugfix", None, [], (), surface_docs=[detail]))

    def test_explicit_dependency_survives_compact_ambiguity_selection(self) -> None:
        detail = "workflows/skills/ambiguity-gate/references/current-guidance.md"
        edges = [{"path": detail, "source": OPERATING_SKILL,
                  "relation": "frontmatter:requires"}]
        with patch("workflow_route.expand_required_doc_matches", return_value=edges):
            self.assertIn(detail, resolve_docs("bugfix", None, ["testing"])["required_docs"])

    def test_gate_contract_survives_a_full_optional_budget(self) -> None:
        from workflow_route import _named_concern_docs
        named = _named_concern_docs(None, ["testing", "security"])
        with patch("workflow_route.MAX_REQUIRED_DOCS", 1):
            route = resolve_docs("bugfix", None, ["testing", "security"])
        self.assertIn("workflows/skills/ambiguity-gate/SKILL.md", route["required_docs"])
        self.assertTrue(set(named).issubset(route["required_docs"]))

    def test_empty_advisory_required_list_does_not_read_all_candidates(self) -> None:
        from workflow_output import render_advisory_markdown
        route = resolve_docs("triage", None, [], advisory=True)
        route["required_docs"] = []
        route["docs"] = ["unrelated-candidate.md"]
        self.assertNotIn("unrelated-candidate.md", render_advisory_markdown(route))

    def test_testing_concern_requires_the_testing_card_only(self) -> None:
        route = resolve_docs("bugfix", None, ["testing"], request_classified=True)

        self.assertIn(self.TESTING, route["required_docs"])
        for doc in self.COMPANIONS:
            with self.subTest(doc=doc):
                self.assertNotIn(doc, route["required_docs"])
                self.assertTrue(
                    doc in route["reference_docs"]
                    or doc.replace("references/current-guidance.md", "SKILL.md")
                    in route["reference_docs"]
                )

    def test_verification_concern_still_requires_verification_policy(self) -> None:
        route = resolve_docs("bugfix", None, ["verification"], request_classified=True)

        self.assertIn(self.COMPANIONS[1], route["required_docs"])


class SearchNoteTests(unittest.TestCase):
    """Normal work routes must stay on deterministic document selection."""

    def test_no_request_text_reports_deterministic_selection(self) -> None:
        route = resolve_docs("task", None, [], request_classified=True)
        notes = " ".join(route["notes"])

        self.assertEqual("deterministic-route", route["document_search"]["backend"])
        self.assertEqual("resolved", route["document_search"]["status"])
        self.assertNotIn("search completed", notes)


class GraphNoteTests(unittest.TestCase):
    """Only explicit required-document dependencies may expand selection."""

    PROMOTED = "Followed explicit `requires_docs` frontmatter"

    def test_a_requires_edge_that_promoted_a_doc_is_named(self) -> None:
        dependency = "common/skills/secure-development-baseline/SKILL.md"
        edges = [{"path": dependency, "source": OPERATING_SKILL,
                  "relation": "frontmatter:requires"}]
        with patch("workflow_route.expand_required_doc_matches", return_value=edges):
            route = resolve_docs("prd", None, [], request_classified=True)
        notes = " ".join(route["notes"])

        self.assertIn(dependency, route["required_docs"])
        self.assertIn(self.PROMOTED, notes)
        self.assertIn("no general document-graph neighbors", notes)

    def test_general_graph_neighbors_are_not_exposed(self) -> None:
        route = resolve_docs("prd", None, [], request_classified=True)
        notes = " ".join(route["notes"])

        self.assertNotIn("index.md", route["reference_docs"])
        self.assertNotIn("local document graph", notes)

    def test_no_graph_match_adds_no_graph_note(self) -> None:
        with patch("workflow_route.expand_required_doc_matches", return_value=[]):
            route = resolve_docs("prd", None, [], request_classified=True)
        notes = " ".join(route["notes"])

        self.assertNotIn("local document graph", notes)


class EmptyManifestBranchTests(unittest.TestCase):
    """A route that legitimately requires nothing must still be satisfiable."""

    def test_empty_manifest_is_satisfied_by_recording_the_empty_state(self) -> None:
        self.assertEqual(
            [],
            validate_source_docs_evidence(
                "route required_docs was empty; searched before implementation "
                "and found no source docs, so no takeaway was applied",
                required_docs=[],
            ),
        )

    def test_empty_manifest_rejects_evidence_that_omits_the_empty_state(self) -> None:
        self.assertTrue(
            validate_source_docs_evidence(
                "read the docs before implementation and applied the takeaway",
                required_docs=[],
            )
        )

    def test_asserted_empty_state_cannot_mask_a_populated_manifest(self) -> None:
        self.assertTrue(
            validate_source_docs_evidence(
                "route required_docs was empty; searched before implementation "
                "and applied nothing",
                required_docs=["AGENTS.md"],
            )
        )

    def test_populated_manifest_requires_the_docs_to_be_read(self) -> None:
        missing = validate_source_docs_evidence(
            "I started implementing right away",
            required_docs=["AGENTS.md"],
        )
        self.assertTrue(missing)


class ResolutionNeverRepeatsADocumentTests(unittest.TestCase):
    """One file, one read.

    Selection reaches a card by one rule and that same card's reference by
    another, which is ordinary: a work surface names the card, a concern names
    the reference. Resolving the card then appends the reference a second time,
    so the brief listed one file twice and the reading budget was charged twice
    for it. Measured on the router before this: two repeats on a DTO-parsing
    bugfix route, and a 16KB repeat on the docs route.
    """

    def _substantive_card(self) -> str:
        """A card kept alongside its reference, which is where repeats arise.

        A pointer entrypoint is replaced by its reference and can never
        duplicate; only a substantive one emits two paths.
        """

        for card in (
            "workflows/skills/bugfix-debugging/SKILL.md",
            "workflows/skills/documentation-update/SKILL.md",
            "common/skills/agent-operating-skill/SKILL.md",
        ):
            resolved = resolve_guidance_docs(ROOT, [card])
            if len(resolved) == 2:
                return card
        self.skipTest("no substantive entrypoint available to exercise the repeat")

    def test_a_card_and_its_own_reference_resolve_to_each_file_once(self):
        card = self._substantive_card()
        reference = resolve_guidance_docs(ROOT, [card])[1]

        resolved = resolve_guidance_docs(ROOT, [card, reference])

        self.assertEqual(len(resolved), len(set(resolved)),
                         f"a document was handed to the reader twice: {resolved}")
        self.assertEqual([card, reference], resolved)

    def test_the_same_document_named_twice_is_read_once(self):
        doc = "common/skills/agent-operating-skill/references/current-guidance.md"

        self.assertEqual([doc], resolve_guidance_docs(ROOT, [doc, doc]))

    def test_first_seen_order_survives(self):
        """Order is the priority the tier walk spent its budget in."""

        docs = [
            "common/skills/agent-operating-skill/references/current-guidance.md",
            "workflows/skills/bugfix-debugging/references/current-guidance.md",
            "common/skills/agent-operating-skill/references/current-guidance.md",
        ]

        self.assertEqual(docs[:2], resolve_guidance_docs(ROOT, docs))

    def test_no_route_hands_a_reader_the_same_document_twice(self):
        """The property that matters, asserted where it is consumed."""

        from workflow_request import infer_concerns_from_request
        from workflow_route import resolve_docs

        for command, platform, request in (
            ("bugfix", "android",
             "응답 DTO 파싱에서 null 처리가 빠져 크래시가 납니다. 고쳐주세요."),
            ("docs", "web", "README의 설치 절차를 최신으로 고쳐줘"),
            ("bugfix", "web", "API 응답 파싱에서 undefined 접근 오류가 납니다"),
        ):
            with self.subTest(request=request):
                concerns = infer_concerns_from_request(request)
                route = resolve_docs(
                    command, platform, concerns, request_classified=True,
                    inferred_concerns=concerns, request_text=request,
                    surface_paths=[],
                )
                docs = resolve_guidance_docs(
                    ROOT, list(route.get("required_docs") or [])
                )
                repeated = [d for d in set(docs) if docs.count(d) > 1]
                self.assertEqual([], repeated)


class ReferenceOnlyMeansTheSameOnBothRuleKindsTests(unittest.TestCase):
    """A flag a rule carries and nobody reads is worse than no flag at all.

    `_append_path_match` copied `reference_only` into the match it built;
    `_append_request_match` did not. So on a `request_intents` rule the key was
    accepted, read by nobody, and the rule's documents became required through
    the ordinary intent fallback -- the opposite of what it asks for, with
    nothing reporting the mismatch. Found when a backstop rule written as
    reference_only required the first card in its own doc_set, so a UIKit
    networking bug was required to read the SwiftUI card.
    """

    def _match(self, **extra):
        from workflow_doc_surfaces import _append_request_match

        matches: list = []
        rule = {"name": "probe", "docs": ["common/skills/testing/SKILL.md"], **extra}
        _append_request_match(rule, "feature", matches)
        matches[0]["docs"] = rule["docs"]
        return matches[0]

    def test_a_request_rule_carries_the_flag_into_its_match(self):
        self.assertTrue(self._match(reference_only=True)["reference_only"])

    def test_a_request_rule_without_the_flag_is_not_reference_only(self):
        self.assertFalse(self._match()["reference_only"])

    def test_a_reference_only_request_rule_selects_no_required_document(self):
        from workflow_doc_surfaces import required_surface_docs

        self.assertEqual([], required_surface_docs([self._match(reference_only=True)]))

    def test_the_same_rule_without_the_flag_does_select_it(self):
        """The control: without the flag the intent fallback still requires it,
        so the test above is measuring the flag and not something else."""

        from workflow_doc_surfaces import required_surface_docs

        self.assertEqual(
            ["common/skills/testing/SKILL.md"],
            required_surface_docs([self._match()]),
        )


if __name__ == "__main__":
    unittest.main()
