from __future__ import annotations

import json
import io
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from agent_finish_common import requires_retrospective
from agent_finish_gate_policy import (
    PLATFORM_SELECTION_GATE,
    PRD_DRAFT_GATE,
    REVIEW_READINESS_GATE,
    VALIDATED_GATES,
)
from agent_finish_check_steps import (
    check_request_intake,
    check_required_gates,
    validate_grill_me_skill_evidence,
)
from agent_gate_evidence import (
    gate_evidence_path_for_preflight,
    merge_gate_evidence_from_ledger,
    record_gate_evidence,
    record_many_gate_evidence,
    reset_gate_evidence_ledger,
)
from agent_worker_evidence import worker_reservation_matches
from agent_delegation_plan import validate_delegation_plan_evidence
from agent_global_lessons import (
    lesson_summary,
    retrospective_candidate,
    write_retrospective_candidate,
)
from agent_lesson_store import upsert_retrospective_candidate
from agent_hook_runtime import hook_failure_policy, repair_context_failures
import agent_skill_hooks
from agent_preflight_runtime import (
    _claude_spill_warnings,
)
from agent_review_hook import review_hook, review_vibeguard_command, workflow_validate_failure_detail
from agent_review_structure import structure_review
from agent_vibeguard_cache import cached_vibeguard
from support.claude_setup import _merge_claude_user_prompt_submit
from support.permission_entries import agy_permission_entries, claude_permission_entries, codex_prefix_rule_entries
from support.runtime_bridge import (
    CODEX_DISPATCH_BRIDGE_PHRASE,
    RUNTIME_BRIDGE_GRAPH_PHRASES,
    runtime_bridge_block,
)
from support.stable_launcher import stable_launcher_path
from workflow_catalog import COMMANDS, CONCERNS, SPILL_ACTION_LABELS
from workflow_doc_resolution import resolve_guidance_docs
from workflow_route import CORE_REQUIRED_DOCS
from workflow_gate_policy import (
    AGENTIC_RUN_STATE_GATE,
    AMBIGUITY_GATE,
    ALIGNMENT_BRIEF_GATE,
    BOUNDARY_PLAN_GATE,
    CYCLE_CONTRACT_GATE,
    DOCUMENTATION_IMPACT_GATE,
    DOCUMENTATION_GATE,
    MULTI_AGENT_GATE,
    PRODUCT_REENTRY_GATE,
    PRODUCT_REENTRY_COMMANDS,
    SKILL_FEEDBACK_HOOK,
    SIDE_EFFECT_AUDIT_GATE,
    SOURCE_DOCS_GATE,
    SOURCE_DOCS_COMMANDS,
    TEST_GATE,
    ALIGNMENT_BRIEF_COMMANDS,
    WORK_PRODUCING_COMMANDS,
)
from workflow_request import infer_concerns_from_request
from workflow_request import classify_request
from workflow_request import classified_route_block_reason
from workflow_request import route_block_reason
from agent_route_state import request_fingerprint
from workflow_dispatch import (
    build_dispatch_manifest,
    execute_dispatch_manifest,
    print_dispatch_manifest,
)
from workflow_dispatch_profiles import profile_for_work_kind, select_work_kind
from workflow_doc_surfaces import (
    extract_request_surface_paths,
    git_status_surface_paths,
    infer_surface_docs,
    load_doc_surface_rules,
    rule_list,
    rule_matches_request,
    surface_rule_doc_refs,
)
from workflow_doc_graph import (
    clear_doc_graph_cache,
    expand_doc_matches,
    graph_required_docs,
)
from workflow_parallel_validate import validate_parallel_execution_plan
from workflow_route import resolve_docs, route_hooks
from workflow_search import SearchOutcome, search_docs, search_docs_outcome
from workflow_skill_paths import canonical_doc_path
from workflow_spill import spill_tool_label, validate_spill_label_contracts
from workflow import build_parser, print_dispatch
from workflow_validate import (
    STRICT_CARD_REQUIRED_HEADINGS,
    markdown_files_to_validate,
    removed_cli_option_failures,
)


_PREFLIGHT_SPEC = importlib.util.spec_from_file_location(
    "agent_preflight_under_test", ROOT / "scripts" / "agent-preflight.py"
)
assert _PREFLIGHT_SPEC and _PREFLIGHT_SPEC.loader
agent_preflight = importlib.util.module_from_spec(_PREFLIGHT_SPEC)
_PREFLIGHT_SPEC.loader.exec_module(agent_preflight)

_FINISH_CHECK_SPEC = importlib.util.spec_from_file_location(
    "agent_finish_check_under_test", ROOT / "scripts" / "agent-finish-check.py"
)
assert _FINISH_CHECK_SPEC and _FINISH_CHECK_SPEC.loader
agent_finish_check = importlib.util.module_from_spec(_FINISH_CHECK_SPEC)
_FINISH_CHECK_SPEC.loader.exec_module(agent_finish_check)

_AGENT_HOOK_SPEC = importlib.util.spec_from_file_location(
    "agent_hook_under_test", ROOT / "scripts" / "agent-hook.py"
)
assert _AGENT_HOOK_SPEC and _AGENT_HOOK_SPEC.loader
agent_hook = importlib.util.module_from_spec(_AGENT_HOOK_SPEC)
_AGENT_HOOK_SPEC.loader.exec_module(agent_hook)


def route_doc(path: str) -> str:
    return canonical_doc_path(path)
def required_doc(path: str) -> str:
    """The document a route actually requires for a guidance area.

    Thin `SKILL.md` entrypoints resolve to `references/current-guidance.md`,
    which is where the rules live; entrypoints with content of their own, and
    skills with no reference, stay as they are. Core docs are exempt from
    resolution in the router, so they are exempt here too.
    """
    canonical = canonical_doc_path(path)
    if canonical in {canonical_doc_path(doc) for doc in CORE_REQUIRED_DOCS}:
        return canonical
    return resolve_guidance_docs(ROOT, [canonical])[-1]


def guidance_area(path: str) -> str:
    """The skill bundle a document belongs to, entrypoint or reference alike."""
    canonical = canonical_doc_path(path)
    for suffix in ("/references/current-guidance.md", "/SKILL.md"):
        if canonical.endswith(suffix):
            return canonical[: -len(suffix)]
    return canonical


def routed_areas(route: dict) -> set[str]:
    """Guidance areas the route puts in front of the agent, required or not.

    Required-doc membership is budget-bounded, so a surface match that fires
    may leave its lower-ranked areas in `reference_docs` rather than
    `required_docs`. Both are routed; only the first is mandatory reading.
    """
    return {
        guidance_area(doc)
        for doc in [*route["required_docs"], *route["reference_docs"]]
    }


def required_areas(route: dict) -> set[str]:
    """Guidance areas the route makes mandatory reading.

    A substantive entrypoint and its reference are two documents for one
    area; the byte budget may admit only the entrypoint. Either document
    form delivers the area as required reading.
    """
    return {guidance_area(doc) for doc in route["required_docs"]}


def _scripted_workflow_guidance() -> str:
    """Every reference in the scripted-agent-workflow bundle, read as one.

    These assertions are about the skill's guidance, not about which file holds
    it. The bundle was split when its single reference passed the route's
    oversized-document guard, and a test that pins a filename would have made
    that split look like a loss.
    """

    directory = ROOT / "workflows" / "skills" / "scripted-agent-workflow" / "references"
    return "\n".join(
        path.read_text(encoding="utf-8") for path in sorted(directory.glob("*.md"))
    )

class WorkflowDocSurfacesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._old_state_home = os.environ.get("MORU_STATE_HOME")

    def tearDown(self) -> None:
        if self._old_state_home is None:
            os.environ.pop("MORU_STATE_HOME", None)
        else:
            os.environ["MORU_STATE_HOME"] = self._old_state_home

    def test_android_screen_request_routes_to_feature(self) -> None:
        classification = classify_request(
            "안드로이드 작업에서 첫 화면에서는 전체 목록이, 두번째 화면에서는 즐겨찾기가 있는 화면을 구성해줘"
        )

        self.assertEqual("vague-action", classification["clarity"])
        self.assertEqual("triage", classification["recommended_route"])
        self.assertTrue(classification["grill_me"])

    def test_commit_dirty_surfaces_stay_reference_only(self) -> None:
        surface_paths = [
            "scripts/agent_preflight_runtime.py",
            "tests/test_agent_preflight_runtime.py",
            "docs/skills/agent-runtime-integration/references/current-guidance.md",
        ]

        route = resolve_docs(
            "git_commit",
            None,
            [],
            request_classified=True,
            request_text="현재 변경사항을 분리해서 커밋해줘",
            surface_paths=surface_paths,
            project_root=ROOT,
        )

        # The contract under test is that dirty-path surfaces stay optional on a
        # commit route -- not the exact required-doc list, which is now bounded
        # by budget and so no longer a fixed set.
        for doc in (
            "common/skills/agent-operating-skill/SKILL.md",
            "workflows/skills/review-and-commit/SKILL.md",
        ):
            self.assertIn(guidance_area(doc), required_areas(route))
        self.assertIn(
            "common/skills/commit-workflow/references/current-guidance.md",
            route["reference_docs"],
        )
        self.assertNotIn(
            "common/skills/commit-workflow/SKILL.md", route["reference_docs"]
        )

        self.assertNotIn("AGENTS.md", route["reference_docs"])
        self.assertNotIn("index.md", route["reference_docs"])

        for surface_path in surface_paths:
            self.assertNotIn(required_doc(surface_path), route["required_docs"])
        self.assertIn(
            route_doc("workflows/skills/scripted-agent-workflow/SKILL.md"),
            route["reference_docs"],
        )
        self.assertIn(
            route_doc("common/skills/testing/SKILL.md"),
            route["reference_docs"],
        )
        self.assertTrue(
            any("surface-inferred docs" in note for note in route["notes"])
        )

    def test_android_performance_route_loads_external_skill_manifest(self) -> None:
        route = resolve_docs(
            "workflow-setup",
            "android",
            ["performance"],
            request_classified=True,
        )

        self.assertIn(route_doc("common/skills/performance-verification/SKILL.md"), route["docs"])
        self.assertIn(route_doc("platforms/android/skills/android-compose-ui/SKILL.md"), route["docs"])
        self.assertIn(route_doc("platforms/android/skills/android-review/SKILL.md"), route["docs"])
        self.assertIn(route_doc("platforms/android/skills/android-external-skill-source-coverage/SKILL.md"), route["docs"])

    def test_android_platform_surfaces_load_external_skill_manifest(self) -> None:
        # `security` left this list when the bundle came off that concern:
        # 29,694B of "where is the official source" against 20,934B of
        # security guidance, on a route a keystore change now reaches.
        # Module/DI placement keeps its boundary contracts; source audits have
        # their own skill concern instead of riding on every structural edit.
        for concern in ("testing", "migration", "devtools", "skills", "skill"):
            with self.subTest(concern=concern):
                route = resolve_docs(
                    "workflow-setup",
                    "android",
                    [concern],
                    request_classified=True,
                )

                self.assertIn(route_doc("platforms/android/skills/android-external-skill-source-coverage/SKILL.md"), route["docs"])
                self.assertIn(route_doc("platforms/android/skills/source-coverage/SKILL.md"), route["docs"])

    def test_the_android_security_concern_carries_security_guidance_only(self) -> None:
        """The counterpart to the list above, so the removal is asserted rather
        than merely absent: a security route reads the security cards and not
        the source-coverage manifest."""

        route = resolve_docs(
            "workflow-setup",
            "android",
            ["security"],
            request_classified=True,
        )

        self.assertIn(route_doc("platforms/android/skills/android-security/SKILL.md"), route["docs"])
        self.assertIn(route_doc("platforms/android/skills/android-review/SKILL.md"), route["docs"])
        self.assertNotIn(route_doc("platforms/android/skills/android-external-skill-source-coverage/SKILL.md"), route["docs"])

    def test_android_persistence_route_loads_datastore_reference(self) -> None:
        for concern in ("persistence", "cache"):
            with self.subTest(concern=concern):
                route = resolve_docs(
                    "feature",
                    "android",
                    [concern],
                    request_classified=True,
                )

                self.assertIn(route_doc("platforms/android/skills/android-state-data/SKILL.md"), route["docs"])
                self.assertIn("platforms/android/skills/android-state-data/references/android-datastore.md", route["docs"])

    def test_path_surface_promotes_workflow_docs_to_required_docs(self) -> None:
        route = resolve_docs(
            "task",
            None,
            [],
            request_classified=True,
            surface_paths=["scripts/workflow_route.py"],
        )

        self.assertIn(guidance_area("workflows/skills/scripted-agent-workflow/SKILL.md"), routed_areas(route))
        self.assertIn(guidance_area("common/skills/ci-cd-automation/SKILL.md"), routed_areas(route))
        self.assertIn("doc_surface_matches", route)
        self.assertTrue(any(match["name"] == "workflow_router" for match in route["doc_surface_matches"]))

    def test_document_context_owners_keep_lifecycle_without_ci_guidance(self) -> None:
        for owner in ("scripts/agent_required_doc_delivery.py", "scripts/agent_required_doc_reuse.py"):
            with self.subTest(owner=owner):
                route = resolve_docs("small-change", None, [], surface_paths=[owner])
                required = required_areas(route)
                for doc in (
                    "workflows/skills/scripted-agent-workflow/SKILL.md",
                    "workflows/skills/agent-task-lifecycle/SKILL.md",
                    "common/skills/tool-failure-recovery/SKILL.md",
                ):
                    self.assertIn(guidance_area(doc), required)
                self.assertNotIn(guidance_area("common/skills/ci-cd-automation/SKILL.md"), required)
                self.assertEqual([], route["missing"])

    def test_mixed_document_context_and_workflow_changes_keep_ci_guidance(self) -> None:
        route = resolve_docs(
            "small-change", None, [],
            surface_paths=["scripts/agent_required_doc_delivery.py", "scripts/workflow_route.py"],
        )
        self.assertIn(
            guidance_area("common/skills/ci-cd-automation/SKILL.md"), required_areas(route)
        )

    def test_agent_mailbox_path_surface_promotes_runtime_integration_docs(self) -> None:
        route = resolve_docs(
            "feature",
            None,
            [],
            request_classified=True,
            surface_paths=["scripts/agent_mailbox.py"],
        )

        self.assertIn(
            guidance_area("docs/skills/agent-runtime-integration/SKILL.md"),
            routed_areas(route),
        )
        self.assertTrue(
            any(match["name"] == "runtime_model_dispatch" for match in route["doc_surface_matches"])
        )


    def test_removed_graphify_request_does_not_add_readiness_or_guidance(self) -> None:
        route = resolve_docs(
            "workflow-setup", None, [], request_classified=True,
            request_text="Install Graphify and build the project graph.",
        )
        self.assertNotIn("graphify", route["concerns"])
        self.assertNotIn("graphify readiness", route["gates"])
        self.assertNotIn("target_project_graphify", route)
        self.assertFalse(any(
            "graphify" in str(doc).lower() for doc in route["required_docs"]
        ))

    def test_codex_permission_setup_path_does_not_load_unrelated_guidance(self) -> None:
        route = resolve_docs(
            "workflow-setup",
            None,
            [],
            request_classified=True,
            request_text="Add the shared Moru root to the Codex workspace profile.",
            surface_paths=["scripts/support/setup_agent_hooks_impl.py"],
        )

        names = {match["name"] for match in route["doc_surface_matches"]}
        self.assertIn("runtime_setup", names)
        # runtime-setup.md was split; each piece stays required for setup paths.
        for piece in (
            "runtime-setup.md",
            "runtime-hook-install.md",
            "runtime-write-isolation.md",
        ):
            self.assertIn(
                f"docs/skills/agent-runtime-integration/references/{piece}",
                route["required_docs"],
            )
        self.assertNotIn("graphify_integration", names)
        self.assertNotIn("workflow_router", names)
        self.assertNotIn("graphify readiness", route["gates"])
        self.assertNotIn(
            guidance_area("docs/skills/graphify-project-integration/SKILL.md"),
            required_areas(route),
        )


    def test_scripted_workflow_guidance_separates_claim_refusal_from_repair(self) -> None:
        guidance = _scripted_workflow_guidance()

        self.assertIn("`fix_invocation_and_rerun`", guidance)
        self.assertRegex(guidance, r"no\s+checkpoint failed")
        self.assertIn("must not enter `repair-verify`", guidance)

    def test_review_guidance_makes_hook_provenance_executable(self) -> None:
        scripted = _scripted_workflow_guidance()
        review = (
            ROOT
            / "workflows"
            / "skills"
            / "review-and-commit"
            / "references"
            / "current-guidance.md"
        ).read_text(encoding="utf-8")

        for guidance in (scripted, review):
            self.assertIn("hook-owned", guidance)
            self.assertIn("review attestation", guidance)
            self.assertIn("gate-batch", guidance)
            self.assertIn("pathspec", guidance)
        self.assertIn("each changed class", review)
        self.assertIn("owner block exceeds the function", review)

    def test_structure_contract_covers_files_added_to_existing_packages(self) -> None:
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        review = (
            ROOT
            / "workflows"
            / "skills"
            / "review-and-commit"
            / "references"
            / "current-guidance.md"
        ).read_text(encoding="utf-8")

        for guidance in (agents, review):
            normalized = " ".join(guidance.split())
            self.assertIn("added runtime file", normalized)
            self.assertIn("existing multi-role package", normalized)
            self.assertIn("allowed imports", normalized)
            self.assertIn("forbidden imports", normalized)
            self.assertIn("callers/tests", normalized)
            self.assertIn("verification", normalized)

    def test_review_attestation_is_rechecked_after_final_checks(self) -> None:
        scripted = _scripted_workflow_guidance()
        review = (
            ROOT
            / "workflows"
            / "skills"
            / "review-and-commit"
            / "references"
            / "current-guidance.md"
        ).read_text(encoding="utf-8")

        for guidance in (scripted, review):
            self.assertIn("after all final checks", guidance)
            self.assertIn("immediately before", guidance)

    def test_scripted_guidance_requires_atomic_claim_and_ledger_mutation(self) -> None:
        guidance = _scripted_workflow_guidance()

        self.assertIn("one atomic transaction", guidance)
        self.assertIn("project-state -> run-registry -> gate-ledger", guidance)
        self.assertIn("second unlocked claim check", guidance)

    def test_request_path_surface_requires_explicit_owner_verification(self) -> None:
        route = resolve_docs(
            "task",
            None,
            [],
            request_classified=True,
            request_text="`scripts/workflow_route.py` 수정해줘",
        )

        self.assertFalse(
            any(
                match["type"] == "path_surface"
                for match in route.get("doc_surface_matches", [])
            )
        )

    def test_test_path_surface_promotes_testing_docs_to_required_docs(self) -> None:
        route = resolve_docs(
            "task",
            None,
            [],
            request_classified=True,
            surface_paths=["tests/test_workflow_routing.py"],
        )

        self.assertIn(required_doc("common/skills/testing/SKILL.md"), route["required_docs"])
        self.assertIn(guidance_area("common/skills/verification-policy/SKILL.md"), routed_areas(route))

    def test_surface_helpers_extract_request_and_git_status_paths(self) -> None:
        self.assertIn(
            "scripts/workflow_request.py",
            extract_request_surface_paths("`scripts/workflow_request.py` 수정해줘"),
        )
        self.assertIn(
            "scripts/workflow_request.py",
            extract_request_surface_paths("`scripts/workflow_request.py:10` 확인해줘"),
        )
        self.assertIn(
            "scripts/workflow_route.py",
            git_status_surface_paths(" M scripts/workflow_route.py\n?? tests/new_test.py\n"),
        )
        self.assertIn(
            "tests/new_test.py",
            git_status_surface_paths(" M scripts/workflow_route.py\n?? tests/new_test.py\n"),
        )

    def test_surface_rule_docs_are_loaded_from_root_map(self) -> None:
        docs, matches = infer_surface_docs(
            command="task",
            surface_paths=["common/skills/code-conventions/SKILL.md"],
        )

        self.assertIn("common/skills/agent-skill-card-anatomy/SKILL.md", docs)
        self.assertIn("docs/skills/moru-skill-bundle-migration/SKILL.md", docs)
        self.assertTrue(any(match["name"] == "skill_docs" for match in matches))

    def test_skill_bundle_structure_request_promotes_migration_docs(self) -> None:
        route = resolve_docs(
            "docs",
            None,
            [],
            request_classified=True,
            request_text=(
                "skills 폴더와 references 구조를 정리하고 중복 source-of-truth를 줄여줘"
            ),
        )

        self.assertIn(
            guidance_area("docs/skills/moru-skill-bundle-migration/SKILL.md"),
            routed_areas(route),
        )
        self.assertIn(guidance_area("common/skills/agent-skill-card-anatomy/SKILL.md"), required_areas(route))
        self.assertTrue(
            any(match["name"] == "skill_bundle_structure_cleanup" for match in route["doc_surface_matches"])
        )

    def test_surface_doc_sets_are_loaded_from_root_map(self) -> None:
        rules = load_doc_surface_rules()
        docs, invalid_refs = surface_rule_doc_refs(rules)

        self.assertEqual([], invalid_refs)
        self.assertIn("platforms/web/skills/web-react-ui/SKILL.md", docs)
        self.assertIn("platforms/ios/skills/ios-swiftui-ui/SKILL.md", docs)
        self.assertIn("platforms/flutter/skills/flutter-widget-ui/SKILL.md", docs)
        self.assertIn("common/skills/web-service-rn-python/SKILL.md", docs)
        self.assertIn("common/skills/react-rn-external-skill-source-coverage/SKILL.md", docs)
        self.assertIn("platforms/react-native/skills/react-native-app/SKILL.md", docs)
        self.assertIn("platforms/python/skills/python-web-service/SKILL.md", docs)
        self.assertIn("common/skills/figma-handoff/SKILL.md", docs)
        self.assertIn("platforms/android/skills/figma-to-android/SKILL.md", docs)
        self.assertIn("platforms/ios/skills/figma-to-ios/SKILL.md", docs)
        self.assertIn("platforms/web/skills/figma-to-web/SKILL.md", docs)
        self.assertEqual(
            ["common/nodes/ui-state-render-boundary.md",
             "common/skills/minimal-visual-design/SKILL.md",
             "platforms/web/skills/web-react-ui/SKILL.md"],
            rules["doc_sets"]["web_react_ui"],
        )

    def test_figma_guidance_links_toolkit_neutral_platform_cards(self) -> None:
        common = (
            ROOT
            / "common"
            / "skills"
            / "figma-handoff"
            / "references"
            / "current-guidance.md"
        ).read_text(encoding="utf-8")
        android = (
            ROOT / "platforms" / "android" / "skills" / "figma-to-android" / "SKILL.md"
        ).read_text(encoding="utf-8")
        ios = (
            ROOT / "platforms" / "ios" / "skills" / "figma-to-ios" / "SKILL.md"
        ).read_text(encoding="utf-8")
        web = (
            ROOT / "platforms" / "web" / "skills" / "figma-to-web" / "SKILL.md"
        ).read_text(encoding="utf-8")

        for card in (
            "platforms/android/skills/figma-to-android/SKILL.md",
            "platforms/ios/skills/figma-to-ios/SKILL.md",
            "platforms/web/skills/figma-to-web/SKILL.md",
        ):
            self.assertIn(card, common)
        self.assertNotIn("figma-to-compose", common)
        self.assertNotIn("figma-to-swiftui", common)
        self.assertIn("Compose, Views/XML", android)
        self.assertIn("Do not infer Compose", android)
        self.assertIn("SwiftUI, UIKit", ios)
        self.assertIn("Do not create a separate `figma-to-react` skill", web)
        self.assertIn("Do not route `web-react-ui` from the Web platform name alone", web)
        for product_specific_rule in (
            "media-editing flow",
            "polling-then-advance",
            "expand/collapse animation",
        ):
            self.assertNotIn(product_specific_rule, android)

    def test_react_rn_external_skill_snapshot_request_promotes_complete_coverage(self) -> None:
        route = resolve_docs(
            "docs",
            None,
            [],
            request_classified=True,
            request_text="React와 React Native 외부 스킬 문서 최신 source coverage를 검증해줘",
        )

        coverage = "common/skills/react-rn-external-skill-source-coverage/SKILL.md"
        self.assertIn(guidance_area(coverage), required_areas(route))
        self.assertIn(guidance_area(coverage), routed_areas(route))
        self.assertFalse(any(doc.startswith("platforms/python/") for doc in route["docs"]))
        self.assertFalse(any(doc.startswith("platforms/android/") for doc in route["docs"]))
        self.assertTrue(
            any(
                match["name"] == "react_rn_external_skill_source_coverage"
                for match in route["doc_surface_matches"]
            )
        )

    def test_web_service_rn_python_request_promotes_non_android_pack(self) -> None:
        route = resolve_docs(
            "feature",
            None,
            [],
            request_classified=True,
            request_text="web service React Native Python 스킬 pack 추가",
        )

        self.assertIn(required_doc("common/skills/web-service-rn-python/SKILL.md"), route["required_docs"])
        self.assertIn(required_doc("platforms/react-native/skills/react-native-app/SKILL.md"), route["required_docs"])
        self.assertIn(required_doc("platforms/python/skills/python-web-service/SKILL.md"), route["required_docs"])
        self.assertIn(guidance_area("platforms/react-native/skills/react-native-app/SKILL.md"), routed_areas(route))
        self.assertIn(guidance_area("platforms/python/skills/python-web-service/SKILL.md"), routed_areas(route))
        self.assertFalse(any(doc.startswith("platforms/android/") for doc in route["docs"]))
        self.assertTrue(any(match["name"] == "web_service_rn_python_pack" for match in route["doc_surface_matches"]))

        route = resolve_docs(
            "feature",
            None,
            [],
            request_classified=True,
            request_text="크리스밴 스킬처럼 활용해서 rn react python 스킬 추가해줘",
        )

        self.assertIn(required_doc("common/skills/web-service-rn-python/SKILL.md"), route["required_docs"])
        self.assertIn(required_doc("platforms/react-native/skills/react-native-app/SKILL.md"), route["required_docs"])
        self.assertIn(required_doc("platforms/python/skills/python-web-service/SKILL.md"), route["required_docs"])
        self.assertIn(guidance_area("platforms/react-native/skills/react-native-app/SKILL.md"), routed_areas(route))
        self.assertIn(guidance_area("platforms/python/skills/python-web-service/SKILL.md"), routed_areas(route))
        self.assertFalse(any(doc.startswith("platforms/android/") for doc in route["docs"]))
        self.assertTrue(any(match["name"] == "web_service_rn_python_skill_pack" for match in route["doc_surface_matches"]))

    def test_combined_pack_requires_react_native_python_and_stack_intent(self) -> None:
        cases = (
            "React API endpoint를 추가해줘",
            "FastAPI endpoint를 추가해줘",
            "React Native screen을 추가해줘",
            "React Native client for existing Go web service를 추가해줘",
            "export API schema",
        )

        for request_text in cases:
            with self.subTest(request_text=request_text):
                _, matches = infer_surface_docs(
                    command="feature",
                    request_text=request_text,
                )
                names = {match["name"] for match in matches}
                self.assertNotIn("web_service_rn_python_pack", names)
                self.assertNotIn("web_service_rn_python_skill_pack", names)

    def test_react_native_and_python_framework_phrases_do_not_select_branch_cards(self) -> None:
        cases = (
            ("React Native Expo로 만들어줘", "platforms/react-native/"),
            ("Python FastAPI endpoint를 만들어줘", "platforms/python/"),
        )

        for request_text, forbidden_prefix in cases:
            with self.subTest(request_text=request_text):
                docs, matches = infer_surface_docs(
                    command="feature",
                    request_text=request_text,
                )

                self.assertFalse(
                    any(str(match["name"]).endswith("_self_selected") for match in matches)
                )
                self.assertFalse(any(doc.startswith(forbidden_prefix) for doc in docs))

    def test_semantic_multi_signal_intent_and_verified_path_surfaces_remain_active(self) -> None:
        semantic_docs, semantic_matches = infer_surface_docs(
            command="feature",
            request_text="React Native Python web service endpoint를 추가해줘",
        )
        verified_docs, verified_matches = infer_surface_docs(
            command="feature",
            surface_paths=["packages/mobile/src/screens/HomeScreen.tsx"],
        )

        self.assertIn("platforms/react-native/skills/react-native-app/SKILL.md", semantic_docs)
        self.assertIn("platforms/python/skills/python-web-service/SKILL.md", semantic_docs)
        self.assertTrue(
            any(match["name"] == "web_service_rn_python_pack" for match in semantic_matches)
        )
        self.assertIn("platforms/react-native/skills/react-native-app/SKILL.md", verified_docs)
        self.assertTrue(any(match["name"] == "react_native_paths" for match in verified_matches))

    def test_react_native_android_native_work_combines_platform_cards(self) -> None:
        mixed_docs, mixed_matches = infer_surface_docs(
            command="feature",
            request_text="React Native Android native module을 수정해줘",
        )

        self.assertIn("platforms/react-native/skills/react-native-app/SKILL.md", mixed_docs)
        self.assertIn("platforms/android/skills/android-architecture/SKILL.md", mixed_docs)
        self.assertIn("platforms/android/skills/android-module-structure/SKILL.md", mixed_docs)
        self.assertIn("platforms/android/skills/android-security/SKILL.md", mixed_docs)
        self.assertIn("platforms/android/skills/android-review/SKILL.md", mixed_docs)
        self.assertTrue(
            any(match["name"] == "react_native_android_native_implementation" for match in mixed_matches)
        )

        pure_docs, pure_matches = infer_surface_docs(
            command="feature",
            request_text="React Native Expo screen을 추가해줘",
        )

        self.assertNotIn("platforms/react-native/skills/react-native-app/SKILL.md", pure_docs)
        self.assertFalse(any(doc.startswith("platforms/android/") for doc in pure_docs))
        self.assertFalse(
            any(match["name"] == "react_native_android_native_implementation" for match in pure_matches)
        )

        android_screen_docs, android_screen_matches = infer_surface_docs(
            command="feature",
            request_text="React Native Android screen을 추가해줘",
        )

        self.assertNotIn(
            "platforms/react-native/skills/react-native-app/SKILL.md",
            android_screen_docs,
        )
        self.assertFalse(any(doc.startswith("platforms/android/") for doc in android_screen_docs))
        self.assertFalse(
            any(
                match["name"] == "react_native_android_native_implementation"
                for match in android_screen_matches
            )
        )

        ambiguous_native_docs, ambiguous_native_matches = infer_surface_docs(
            command="feature",
            request_text="React Native native module을 수정해줘",
        )

        self.assertNotIn(
            "platforms/react-native/skills/react-native-app/SKILL.md",
            ambiguous_native_docs,
        )
        self.assertFalse(any(doc.startswith("platforms/android/") for doc in ambiguous_native_docs))
        self.assertFalse(
            any(
                match["name"] == "react_native_android_native_implementation"
                for match in ambiguous_native_matches
            )
        )

    def test_react_native_paths_do_not_fall_through_to_web_only_guidance(self) -> None:
        docs, matches = infer_surface_docs(
            command="feature",
            surface_paths=["packages/mobile/src/screens/HomeScreen.tsx"],
        )

        self.assertIn("platforms/react-native/skills/react-native-app/SKILL.md", docs)
        self.assertTrue(any(match["name"] == "react_native_paths" for match in matches))
        self.assertFalse(any(match["name"] == "web_react_paths" for match in matches))

        platform_docs, platform_matches = infer_surface_docs(
            command="feature",
            surface_paths=["packages/ui/src/Button.android.tsx"],
        )

        self.assertIn("platforms/react-native/skills/react-native-app/SKILL.md", platform_docs)
        self.assertTrue(any(match["name"] == "react_native_paths" for match in platform_matches))

    def test_document_graph_expands_markdown_and_required_frontmatter_refs(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            docs_dir = root / "docs"
            docs_dir.mkdir()
            (docs_dir / "a.md").write_text(
                "---\nrequires_docs:\n  - docs/c.md\n---\n# A\n\nRead [B](b.md).\n",
                encoding="utf-8",
            )
            (docs_dir / "b.md").write_text("# B\n", encoding="utf-8")
            (docs_dir / "c.md").write_text("# C\n", encoding="utf-8")

            clear_doc_graph_cache()
            matches = expand_doc_matches(root, ["docs/a.md"], max_depth=1)
            paths = [str(match["path"]) for match in matches]

            self.assertIn("docs/b.md", paths)
            self.assertIn("docs/c.md", paths)
            self.assertEqual(["docs/c.md"], graph_required_docs(matches))

    def test_document_graph_expands_surface_rule_neighbors(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            docs_dir = root / "docs"
            docs_dir.mkdir()
            (docs_dir / "a.md").write_text("# A\n", encoding="utf-8")
            (docs_dir / "b.md").write_text("# B\n", encoding="utf-8")
            (root / "workflow-doc-surfaces.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "doc_sets": {"pair": ["docs/a.md", "docs/b.md"]},
                        "request_intents": [],
                        "path_surfaces": [
                            {"name": "pair_paths", "paths": ["src/**"], "doc_sets": ["pair"]}
                        ],
                    }
                ),
                encoding="utf-8",
            )

            clear_doc_graph_cache()
            matches = expand_doc_matches(
                root,
                ["docs/a.md"],
                max_depth=1,
                relation_prefixes=("surface:",),
            )

            self.assertIn("docs/b.md", [str(match["path"]) for match in matches])
            relations = {match["relation"] for match in matches}
            self.assertIn("surface:path_surface:pair_paths", relations)
            self.assertNotIn("surface:doc_set:pair", relations)

    def test_android_ui_request_promotes_compose_docs_to_required_docs(self) -> None:
        route = resolve_docs(
            "feature",
            "android",
            [],
            request_classified=True,
            request_text=(
                "안드로이드 작업에서 첫 화면에서는 전체 목록이, "
                "두번째 화면에서는 즐겨찾기가 있는 화면을 구성해줘"
            ),
        )

        self.assertIn(required_doc("platforms/android/skills/android-compose-ui/SKILL.md"), route["required_docs"])
        self.assertIn(guidance_area("platforms/android/skills/android-viewmodel-state/SKILL.md"), routed_areas(route))
        self.assertIn(guidance_area("platforms/android/skills/android-state-data/SKILL.md"), routed_areas(route))
        self.assertIn(guidance_area("common/skills/ui-visual-verification/SKILL.md"), routed_areas(route))
        self.assertNotIn(
            guidance_area("platforms/android/skills/source-coverage/references/compose-performance-source-map.md"),
            routed_areas(route),
        )
        self.assertTrue(any(match["name"] == "android_compose_ui_feature" for match in route["doc_surface_matches"]))

    def test_android_compose_self_selection_keeps_source_maps_on_demand(self) -> None:
        route = resolve_docs(
            "feature",
            "android",
            [],
            request_classified=True,
            request_text="Compose로 작성하겠다고 정했으면 목록 화면을 구현해줘",
        )

        self.assertIn(required_doc("platforms/android/skills/android-compose-ui/SKILL.md"), route["required_docs"])
        self.assertIn(guidance_area("platforms/android/skills/android-external-skill-source-coverage/SKILL.md"), routed_areas(route))
        self.assertIn(guidance_area("platforms/android/skills/source-coverage/SKILL.md"), routed_areas(route))
        self.assertNotIn(
            guidance_area("platforms/android/skills/source-coverage/references/compose-performance-source-map.md"),
            routed_areas(route),
        )
        self.assertNotIn(
            guidance_area("platforms/android/skills/source-coverage/references/chrisbanes-source-map.md"),
            routed_areas(route),
        )

    def test_android_compose_path_promotes_compose_docs_without_request_keyword(self) -> None:
        route = resolve_docs(
            "task",
            None,
            [],
            request_classified=True,
            surface_paths=["app/src/main/java/com/example/home/HomeScreen.kt"],
        )

        self.assertIn(required_doc("platforms/android/skills/android-compose-ui/SKILL.md"), route["required_docs"])
        self.assertIn(guidance_area("platforms/android/skills/android-review/SKILL.md"), routed_areas(route))
        self.assertNotIn(
            guidance_area("platforms/android/skills/source-coverage/references/compose-performance-source-map.md"),
            routed_areas(route),
        )
        self.assertTrue(any(match["name"] == "android_compose_paths" for match in route["doc_surface_matches"]))

    def test_figma_requests_route_common_and_matching_platform_cards(self) -> None:
        cases = (
            (
                "android",
                "Implement this Figma handoff in the existing Android Views screen.",
                "figma_handoff_android",
                "platforms/android/skills/figma-to-android/SKILL.md",
            ),
            (
                "ios",
                "Implement this Figma handoff in the existing UIKit screen.",
                "figma_handoff_ios",
                "platforms/ios/skills/figma-to-ios/SKILL.md",
            ),
            (
                "web",
                "Implement this Figma handoff in the existing Web application.",
                "figma_handoff_web",
                "platforms/web/skills/figma-to-web/SKILL.md",
            ),
        )
        all_platform_cards = {
            "platforms/android/skills/figma-to-android/SKILL.md",
            "platforms/ios/skills/figma-to-ios/SKILL.md",
            "platforms/web/skills/figma-to-web/SKILL.md",
        }

        for platform, request_text, match_name, expected_card in cases:
            with self.subTest(platform=platform):
                docs, matches = infer_surface_docs(
                    command="feature",
                    platform=platform,
                    request_text=request_text,
                )

                self.assertIn("common/skills/figma-handoff/SKILL.md", docs)
                self.assertIn(expected_card, docs)
                self.assertTrue(any(match["name"] == "figma_handoff" for match in matches))
                self.assertTrue(any(match["name"] == match_name for match in matches))
                self.assertEqual(
                    set(),
                    (all_platform_cards - {expected_card}).intersection(docs),
                )

    def test_web_figma_does_not_treat_framework_phrase_as_owner_evidence(self) -> None:
        cases = (
            (
                "Implement this Figma handoff as a Vue page.",
                False,
            ),
            (
                "Implement this Figma handoff as a React page.",
                False,
            ),
        )

        for request_text, expects_react in cases:
            with self.subTest(request_text=request_text):
                docs, matches = infer_surface_docs(
                    command="feature",
                    platform="web",
                    request_text=request_text,
                )

                self.assertIn("common/skills/figma-handoff/SKILL.md", docs)
                self.assertIn("platforms/web/skills/figma-to-web/SKILL.md", docs)
                self.assertEqual(
                    expects_react,
                    "platforms/web/skills/web-react-ui/SKILL.md" in docs,
                )
                self.assertTrue(
                    any(match["name"] == "figma_handoff_web" for match in matches)
                )

    def test_generic_ui_requests_do_not_match_figma_handoff_rules(self) -> None:
        for platform in ("android", "ios", "web"):
            with self.subTest(platform=platform):
                docs, matches = infer_surface_docs(
                    command="feature",
                    platform=platform,
                    request_text="Implement the account settings design system update.",
                )

                self.assertFalse(
                    any(str(match["name"]).startswith("figma_handoff") for match in matches)
                )
                self.assertFalse(any("/figma-to-" in doc for doc in docs))

    def test_android_views_figma_request_never_routes_compose_only_card(self) -> None:
        docs, matches = infer_surface_docs(
            command="feature",
            platform="android",
            request_text="Implement the Figma handoff in Android Views and XML.",
        )

        self.assertIn("platforms/android/skills/figma-to-android/SKILL.md", docs)
        self.assertNotIn("platforms/android/skills/figma-to-compose/SKILL.md", docs)
        self.assertTrue(any(match["name"] == "figma_handoff_android" for match in matches))

    def test_query_expands_code_cleanup_natural_language_to_refactor_docs(self) -> None:
        results = search_docs(ROOT, "코드 정리해줘", max_results=8)
        paths = [str(item["path"]) for item in results]

        self.assertIn("workflows/skills/refactor-cleanup/SKILL.md", paths)
        self.assertIn("common/skills/refactoring/SKILL.md", paths)
        self.assertIn("common/skills/verification-policy/SKILL.md", paths)
        self.assertTrue(
            any("code_cleanup" in item.get("matched_facets", []) for item in results),
            results,
        )

    def test_query_uses_wikimap_section_results_behind_existing_api(self) -> None:
        outcome = search_docs_outcome(
            ROOT,
            "When may documentation be skipped with user approval?",
            max_results=8,
        )

        self.assertEqual("wikimap", outcome.backend)
        self.assertEqual("1.5.0", outcome.backend_version)
        self.assertTrue(outcome.results)
        self.assertTrue(
            any(item.get("line") and item.get("heading") for item in outcome.results),
            outcome.results,
        )

    def test_query_expands_android_ui_natural_language_to_compose_docs(self) -> None:
        results = search_docs(
            ROOT,
            "안드로이드 첫 화면에서는 전체 목록이, 두번째 화면에서는 즐겨찾기가 있는 화면을 구성해줘",
            max_results=16,
        )
        paths = [str(item["path"]) for item in results]

        self.assertIn("platforms/android/skills/android-compose-ui/SKILL.md", paths)
        self.assertIn("platforms/android/skills/android-viewmodel-state/SKILL.md", paths)
        self.assertIn("platforms/android/skills/source-coverage/references/compose-performance-source-map.md", paths)
        self.assertTrue(
            any("android_compose_ui" in item.get("matched_facets", []) for item in results),
            results,
        )

    def test_natural_language_doc_routing_request_promotes_workflow_docs(self) -> None:
        route = resolve_docs(
            "workflow-setup",
            None,
            [],
            request_classified=True,
            request_text="훅은 보완이고 자연어 검색 가능한 문서 라우팅을 강화해줘",
        )

        self.assertIn(guidance_area("workflows/skills/scripted-agent-workflow/SKILL.md"), routed_areas(route))
        # The workflow-setup command tier plus the guaranteed gate contracts now
        # fill the bounded required-doc selection, so this surface match lands
        # in reference_docs rather than being promoted to mandatory reading.
        self.assertIn(guidance_area("common/skills/task-intake-effort-routing/SKILL.md"), routed_areas(route))
        self.assertIn(guidance_area("common/skills/source-driven-development/SKILL.md"), routed_areas(route))
        self.assertTrue(any(match["name"] == "natural_language_doc_routing" for match in route["doc_surface_matches"]))
        self.assertEqual("deterministic-route", route["document_search"]["backend"])
        self.assertEqual([], route["document_search"]["candidates"])

    def test_code_route_does_not_run_document_search(self) -> None:
        outcome = SearchOutcome(
            results=[],
            backend="wikimap",
            backend_version="1.5.0",
        )
        with patch("workflow_route.search_docs_outcome", return_value=outcome) as search:
            route = resolve_docs(
                "workflow-setup",
                None,
                [],
                request_classified=True,
                request_text="no matching project document should be found",
            )

        search.assert_not_called()
        self.assertEqual("resolved", route["document_search"]["status"])
        self.assertEqual("deterministic-route", route["document_search"]["backend"])
        self.assertTrue(route["document_search"]["terminal"])
        self.assertEqual([], route["missing"])
        self.assertTrue(route["required_docs"])

    def test_missing_required_document_is_invalid_manifest_not_search_retry(self) -> None:
        with patch(
            "workflow_route.route_required_docs",
            return_value=["missing-required-document.md"],
        ):
            route = resolve_docs("review", None, [], request_classified=True)

        self.assertEqual(["missing-required-document.md"], route["missing"])
        self.assertEqual("invalid_manifest", route["document_search"]["status"])
        self.assertTrue(route["document_search"]["terminal"])
        self.assertTrue(any("Stop once" in note for note in route["notes"]))

    def test_planning_change_request_promotes_documentation_impact_docs(self) -> None:
        route = resolve_docs(
            "task",
            None,
            [],
            request_classified=True,
            request_text="기획변경인데 예상 문서 정리가 누락되는 경우를 막아줘",
        )

        self.assertIn(guidance_area("common/skills/doc-conventions/SKILL.md"), required_areas(route))
        self.assertIn(guidance_area("workflows/skills/documentation-update/SKILL.md"), routed_areas(route))
        self.assertIn(guidance_area("common/skills/product-spec-to-implementation/SKILL.md"), routed_areas(route))
        self.assertIn(guidance_area("common/skills/source-driven-development/SKILL.md"), routed_areas(route))
        self.assertIn(guidance_area("common/skills/definition-of-done/SKILL.md"), routed_areas(route))
        self.assertIn(guidance_area("workflows/skills/scripted-agent-workflow/SKILL.md"), routed_areas(route))
        self.assertTrue(any(match["name"] == "planning_change_documentation" for match in route["doc_surface_matches"]))

    def test_route_does_not_expose_general_document_graph_neighbors(self) -> None:
        route = resolve_docs(
            "workflow-setup",
            None,
            [],
            request_classified=True,
            request_text="훅은 보완이고 자연어 검색 가능한 문서 라우팅을 강화해줘",
        )

        neighbours = {match["path"] for match in route.get("doc_graph_matches", [])}
        self.assertNotIn("common/skills/local-tools/SKILL.md", neighbours)
        self.assertNotIn("common/skills/local-tools/SKILL.md", route["reference_docs"])

    def test_query_uses_policy_facets_without_graph_expansion(self) -> None:
        results = search_docs(ROOT, "훅으로 문서 검색하고 읽도록", max_results=12)
        matching = [
            item
            for item in results
            if item["path"] == "workflows/skills/scripted-agent-workflow/SKILL.md"
        ]

        self.assertTrue(matching, results)
        self.assertTrue(
            "natural_language_doc_routing" in matching[0].get("matched_facets", []),
            matching[0],
        )
        self.assertNotIn("graph_reasons", matching[0])

    def test_query_promotes_skill_bundle_migration_for_structure_cleanup(self) -> None:
        results = search_docs(
            ROOT,
            "스킬 references 구조와 중복 source-of-truth 정리",
            max_results=12,
        )

        self.assertTrue(
            any(
                item["path"] == "docs/skills/moru-skill-bundle-migration/SKILL.md"
                for item in results
            ),
            results,
        )

    def test_ui_feature_request_promotes_docs_for_all_ui_platforms(self) -> None:
        request = "첫 화면에서는 전체 목록이, 두번째 화면에서는 즐겨찾기가 있는 화면을 구성해줘"
        expected_docs = {
            "android": [
                "platforms/android/skills/android-compose-ui/SKILL.md",
                "platforms/android/skills/android-viewmodel-state/SKILL.md",
            ],
            "application": [
                "platforms/application/skills/application-command-ui/SKILL.md",
                "platforms/application/skills/application-system-integration/SKILL.md",
            ],
            "flutter": [
                "platforms/flutter/skills/flutter-widget-ui/SKILL.md",
                "platforms/flutter/skills/flutter-state-data/SKILL.md",
            ],
            "ios": [
                "platforms/ios/skills/ios-swiftui-ui/SKILL.md",
                "platforms/ios/skills/ios-uikit-ui/SKILL.md",
                "platforms/ios/skills/ios-state-concurrency/SKILL.md",
            ],
            "kmp": [
                "platforms/kmp/skills/kmp-compose-ui/SKILL.md",
                "platforms/kmp/skills/kmp-state-data/SKILL.md",
            ],
            "swift": [
                "platforms/swift/skills/swift-design-system/SKILL.md",
                "platforms/swift/skills/swift-code-structure/SKILL.md",
            ],
            "web": [
                "platforms/web/skills/web-state-data/SKILL.md",
                "platforms/web/skills/web-design-system/SKILL.md",
            ],
        }

        for platform, docs in expected_docs.items():
            with self.subTest(platform=platform):
                route = resolve_docs(
                    "feature",
                    platform,
                    [],
                    request_classified=True,
                    request_text=request,
                )

                for doc in docs:
                    self.assertIn(guidance_area(doc), routed_areas(route))
                if platform == "web":
                    self.assertNotIn(
                        required_doc("platforms/web/skills/web-react-ui/SKILL.md"),
                        route["required_docs"],
                    )
                self.assertIn(guidance_area("common/skills/ui-visual-verification/SKILL.md"), routed_areas(route))
                self.assertIn(guidance_area("common/skills/performance-verification/SKILL.md"), routed_areas(route))

    def test_server_platform_does_not_receive_ui_surface_docs(self) -> None:
        route = resolve_docs(
            "feature",
            "server",
            [],
            request_classified=True,
            request_text="첫 화면에서는 전체 목록이, 두번째 화면에서는 즐겨찾기가 있는 화면을 구성해줘",
        )

        self.assertNotIn("doc_surface_matches", route)
        self.assertNotIn(required_doc("common/skills/ui-visual-verification/SKILL.md"), route["required_docs"])
        self.assertNotIn(required_doc("platforms/web/skills/web-react-ui/SKILL.md"), route["required_docs"])

    def test_framework_phrases_do_not_use_self_selected_policy_rules(self) -> None:
        cases = [
            (
                "android",
                "Compose로 목록 화면을 구현해줘",
                "android_compose_self_selected",
            ),
            (
                "application",
                "Tauri React renderer로 목록 화면을 구현해줘",
                "application_react_self_selected",
            ),
            (
                "flutter",
                "Flutter Widget으로 목록 화면을 구현해줘",
                "flutter_widget_self_selected",
            ),
            (
                "ios",
                "SwiftUI로 목록 화면을 구현해줘",
                "ios_swiftui_self_selected",
            ),
            (
                "ios",
                "UIKit ViewController로 목록 화면을 구현해줘",
                "ios_uikit_self_selected",
            ),
            (
                "kmp",
                "Compose Multiplatform으로 목록 화면을 구현해줘",
                "kmp_compose_self_selected",
            ),
            (
                "web",
                "React TSX로 목록 화면을 구현해줘",
                "web_react_self_selected",
            ),
            (
                None,
                "React Native Expo로 만들어줘",
                "react_native_self_selected",
            ),
            (
                None,
                "Python FastAPI endpoint를 만들어줘",
                "python_web_service_self_selected",
            ),
        ]

        for platform, request, match_name in cases:
            with self.subTest(platform=platform, match_name=match_name):
                route = resolve_docs(
                    "feature",
                    platform,
                    [],
                    request_classified=True,
                    request_text=request,
                )

                self.assertFalse(
                    any(
                        match["name"] == match_name
                        for match in route.get("doc_surface_matches", [])
                    )
                )

    def test_ui_path_surfaces_promote_platform_docs_without_cross_platform_leak(self) -> None:
        cases = [
            (
                "app/src/main/java/com/example/home/HomeScreen.kt",
                "android_compose_paths",
                "platforms/android/skills/android-compose-ui/SKILL.md",
                "platforms/kmp/skills/kmp-compose-ui/SKILL.md",
            ),
            (
                "shared/src/commonMain/kotlin/com/example/home/HomeScreen.kt",
                "kmp_compose_paths",
                "platforms/kmp/skills/kmp-compose-ui/SKILL.md",
                "platforms/android/skills/android-compose-ui/SKILL.md",
            ),
            (
                "src/features/home/HomeScreen.tsx",
                "web_react_paths",
                "platforms/web/skills/web-react-ui/SKILL.md",
                "platforms/application/skills/application-command-ui/SKILL.md",
            ),
            (
                "App/Features/Home/HomeView.swift",
                "ios_swiftui_paths",
                "platforms/ios/skills/ios-swiftui-ui/SKILL.md",
                "platforms/ios/skills/ios-uikit-ui/SKILL.md",
            ),
            (
                "App/Features/Home/HomeViewController.swift",
                "ios_uikit_paths",
                "platforms/ios/skills/ios-uikit-ui/SKILL.md",
                "platforms/kmp/skills/kmp-compose-ui/SKILL.md",
            ),
            (
                "lib/features/home/screens/home_screen.dart",
                "flutter_widget_paths",
                "platforms/flutter/skills/flutter-widget-ui/SKILL.md",
                "platforms/web/skills/web-react-ui/SKILL.md",
            ),
            (
                "Sources/AppDesignSystem/Components/ButtonStyle.swift",
                "swift_design_paths",
                "platforms/swift/skills/swift-design-system/SKILL.md",
                "platforms/ios/skills/ios-uikit-ui/SKILL.md",
            ),
            (
                "src-tauri/src/main.rs",
                "application_desktop_paths",
                "platforms/application/skills/application-command-ui/SKILL.md",
                "platforms/web/skills/web-react-ui/SKILL.md",
            ),
        ]

        for path, match_name, expected_doc, absent_doc in cases:
            with self.subTest(path=path), tempfile.TemporaryDirectory() as directory:
                project = Path(directory)
                if path.endswith(".swift"):
                    owner = project / path
                    owner.parent.mkdir(parents=True)
                    owner.write_text("import UIKit\nimport SwiftUI\n", encoding="utf-8")
                route = resolve_docs(
                    "task",
                    None,
                    [],
                    request_classified=True,
                    surface_paths=[path],
                    project_root=project,
                )

                self.assertIn(required_doc(expected_doc), route["required_docs"])
                self.assertNotIn(required_doc(absent_doc), route["required_docs"])
                self.assertTrue(any(match["name"] == match_name for match in route["doc_surface_matches"]))


class SwiftFrameworkOwnerRoutingTests(unittest.TestCase):
    def test_coordinator_name_and_ios_hint_do_not_override_appkit_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            owner = root / "Sources/StatusCoordinator.swift"
            owner.parent.mkdir()
            owner.write_text("import AppKit\nfinal class StatusCoordinator {}\n", encoding="utf-8")
            route = resolve_docs("refactor", "ios", [], request_text="iOS 앱 리팩토링",
                                 surface_paths=[str(owner.relative_to(root))], project_root=root)
            self.assertEqual(route["platform"], "ios")
            self.assertIn(required_doc("platforms/swift/skills/swift-code-structure/SKILL.md"), route["required_docs"])
            self.assertFalse(any("ios-uikit-ui" in doc for doc in route["required_docs"]))
            self.assertFalse(any(match["name"] == "ios_uikit_paths" for match in route["doc_surface_matches"]))

    def test_framework_evidence_not_filename_selects_uikit_or_shared_swift(self):
        cases = (
            ("import UIKit\n", True),
            ("import Foundation\n", False),
            ("import SwiftUI\n", False),
            ("import AppKit\n", False),
            ("#if os(iOS)\nimport UIKit\n#else\nimport AppKit\n#endif\n", False),
            ('// import UIKit\nlet example = "import UIKit"\nimport AppKit\n', False),
            ('/* example\nimport UIKit\n*/\nimport Foundation\n', False),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            owner = root / "StatusCoordinator.swift"
            for source, expect_uikit in cases:
                with self.subTest(source=source):
                    owner.write_text(source, encoding="utf-8")
                    docs, matches = infer_surface_docs(command="refactor", surface_paths=[owner.name], project_root=root)
                    self.assertEqual(any(match["name"] == "ios_uikit_paths" for match in matches), expect_uikit)
                    self.assertIn("platforms/swift/skills/swift-code-structure/SKILL.md", docs)

    def test_swiftui_is_cross_platform_unless_ios_is_established(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            owner = root / "HomeView.swift"
            for source, platform, expected in (
                ("import SwiftUI\n", None, False),
                ("import SwiftUI\n", "swift", False),
                ("import SwiftUI\n", "ios", True),
                ("import SwiftUI\nimport AppKit\n", "ios", False),
                ("import SwiftUI\n#if os(macOS)\n#endif\n", "ios", False),
                ("import SwiftUI\n#if os(macOS)\nimport AppKit\n#elseif os(iOS)\n#endif\n", "ios", True),
            ):
                with self.subTest(source=source, platform=platform):
                    owner.write_text(source, encoding="utf-8")
                    _, matches = infer_surface_docs(command="refactor", platform=platform,
                                                   surface_paths=[owner.name], project_root=root)
                    self.assertEqual(any(match["name"] == "ios_swiftui_paths" for match in matches), expected)

    def test_explicit_ios_keeps_real_uikit_branch_of_shared_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            owner = root / "SharedCoordinator.swift"
            owner.write_text("#if os(macOS)\nimport AppKit\n#else\nimport UIKit\n#endif\n", encoding="utf-8")
            _, matches = infer_surface_docs(command="refactor", platform="ios",
                                           surface_paths=[owner.name], project_root=root)
            self.assertTrue(any(match["name"] == "ios_uikit_paths" for match in matches))

    def test_swift_field_lookup_does_not_expand_to_ui_implementation_guidance(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            owner = root / "Record.swift"
            owner.write_text("import Foundation\nstruct Record { let count: Int }\n", encoding="utf-8")
            route = resolve_docs("analysis", "swift", [], request_text="Explain the count field",
                                 surface_paths=[owner.name], project_root=root)
            self.assertEqual(route["command"], "analysis")
            for topic in ("ios-", "design-system", "performance", "visual-verification"):
                self.assertFalse(any(topic in doc for doc in route["required_docs"]))

    def test_unverified_missing_escaped_and_oversize_sources_cannot_supply_framework(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as outside:
            root = Path(directory)
            external = Path(outside) / "OutsideCoordinator.swift"
            external.write_text("import UIKit\n", encoding="utf-8")
            (root / "LinkCoordinator.swift").symlink_to(external)
            huge = root / "HugeCoordinator.swift"
            huge.write_text("import UIKit\n" + " " * 131072, encoding="utf-8")
            for paths, project in ((["MissingCoordinator.swift"], root),
                                   (["LinkCoordinator.swift"], root), ([str(external)], root),
                                   ([huge.name], root), (["StatusCoordinator.swift"], None), ([], root)):
                _, matches = infer_surface_docs(command="refactor", surface_paths=paths,
                                               request_text=str(external), project_root=project)
                self.assertFalse(any(match["name"] in {"ios_uikit_paths", "swift_native_paths"} for match in matches))


class AndroidSiblingReferenceRoutingTests(unittest.TestCase):
    """A sibling reference card is earned by the request, not carried by default.

    Splitting the two large Android cards produced narrow siblings -- deep
    links, WebView, Wear, previews. Each only helps the request that asks for
    it, and the required-doc budget is eight documents, so a card that rides
    along on every Compose screen request costs the request its own guidance.
    """

    def test_deep_link_feature_requires_the_navigation_card(self) -> None:
        route = resolve_docs(
            "feature",
            "android",
            [],
            request_classified=True,
            request_text="딥링크로 상세 화면 여는 기능 추가해줘",
        )

        self.assertIn(required_doc("platforms/android/skills/android-architecture/references/navigation-deep-links.md"), route["required_docs"])

    def test_webview_screen_feature_requires_the_webview_card(self) -> None:
        route = resolve_docs(
            "feature",
            "android",
            [],
            request_classified=True,
            request_text="WebView로 약관 페이지 보여주는 화면 추가",
        )

        self.assertIn(required_doc("platforms/android/skills/android-architecture/references/webview-surface.md"), route["required_docs"])

    def test_wear_os_feature_requires_the_wear_card(self) -> None:
        route = resolve_docs(
            "feature",
            "android",
            [],
            request_classified=True,
            request_text="Wear OS 타일에 걸음수 표시 추가",
        )

        self.assertIn(required_doc("platforms/android/skills/android-compose-ui/references/wear-compose.md"), route["required_docs"])

    def test_broken_preview_bugfix_requires_the_preview_card(self) -> None:
        route = resolve_docs(
            "bugfix",
            "android",
            [],
            request_classified=True,
            request_text="스크린샷 프리뷰가 깨져서 고쳐줘",
        )

        self.assertIn(required_doc("platforms/android/skills/android-compose-ui/references/compose-previews.md"), route["required_docs"])

    def test_plain_compose_screen_feature_keeps_structure_and_drops_previews(self) -> None:
        route = resolve_docs(
            "feature",
            "android",
            [],
            request_classified=True,
            request_text="홈 화면에 즐겨찾기 탭을 Compose로 추가해줘",
        )

        self.assertNotIn(required_doc("platforms/android/skills/android-compose-ui/references/compose-previews.md"), route["required_docs"])
        self.assertIn(required_doc("platforms/android/skills/android-compose-ui/references/screen-structure.md"), route["required_docs"])


class KoreanParticleRequestMatchingTests(unittest.TestCase):
    """A Latin keyword carrying a Korean particle still has to match its rule.

    Korean requests glue the particle onto the keyword -- "jank를",
    "ViewModel에", "uiState가" -- and a trailing word-boundary anchor finds no
    boundary between `k` and `를`, so the request patterns that end a Latin
    keyword that way used to miss the request in silence. The matcher splits
    that one junction instead of loosening every pattern.
    """

    def _request_rule(self, name: str) -> dict:
        for rule in rule_list(load_doc_surface_rules(), "request_intents"):
            if rule.get("name") == name:
                return rule
        self.fail(f"no request intent rule named {name}")

    def test_android_di_composition_and_service_boundary_select_focused_rules(self) -> None:
        request = "스킬 문서대로 앱 서비스 분리, 앱 모듈의 DI 조립과 서비스 구현 경계 점검 및 수정"
        route = resolve_docs("refactor", "android", [], request_text=request)
        prefix = "platforms/android/skills/android-module-structure/references/"
        for filename in ("di-build-logic.md", "module-boundaries.md"):
            self.assertIn(prefix + filename, route["required_docs"])
        for unrelated in ("compose", "webview", "external-skill", "performance"):
            self.assertFalse(any(unrelated in doc for doc in route["required_docs"]))

    def test_android_di_patterns_do_not_match_unrelated_text_or_platforms(self) -> None:
        for platform, request in (
            ("android", "앱 문구만 수정해줘"),
            ("android", "diagnostic 메시지 표시 수정"),
            ("android", "DI 조립은 건드리지 말고 문구만 수정해줘"),
            ("android", "Do not change dependency injection; fix the label"),
            ("web", "DI 조립과 모듈 경계 분리"),
        ):
            with self.subTest(platform=platform, request=request):
                route = resolve_docs("refactor", platform, [], request_text=request)
                self.assertNotIn(
                    "platforms/android/skills/android-module-structure/references/di-build-logic.md",
                    route["required_docs"],
                )

    def test_negated_android_module_boundary_does_not_promote_boundary_card(self) -> None:
        route = resolve_docs("refactor", "android", [], request_text="모듈 경계는 변경하지 말고 문구만 수정해줘")
        self.assertNotIn(
            "platforms/android/skills/android-module-structure/references/module-boundaries.md",
            route["required_docs"],
        )

    def test_keyword_with_attached_particle_matches_its_rule(self) -> None:
        cases = (
            ("jank를 줄여줘", "android_ui_performance"),
            ("ViewModel에 상태 추가", "android_ui_state_change"),
            ("uiState가 회전하면 초기화됨", "android_ui_state_change"),
            ("WebView로 약관 페이지", "android_webview_surface"),
        )

        for request_text, rule_name in cases:
            with self.subTest(request=request_text):
                self.assertTrue(rule_matches_request(self._request_rule(rule_name), request_text))

        self.assertIsNone(re.search(r"\b(jank|stutter)\b", "jank를 줄여줘", re.IGNORECASE))

    def test_jank_bugfix_request_requires_the_compose_performance_card(self) -> None:
        route = resolve_docs(
            "bugfix",
            "android",
            [],
            request_classified=True,
            request_text="LazyColumn이 jank를 일으켜서 고쳐줘",
        )

        self.assertIn(required_doc("platforms/android/skills/android-compose-ui/references/compose-performance.md"), route["required_docs"])

    def test_ui_surface_and_explicit_concern_select_visual_craft_without_keyword_regex(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            temp_root = Path(directory)
            (temp_root / "HomeView.swift").write_text("import SwiftUI\n", encoding="utf-8")
            for platform, surface_path, request_text, proj_root in (
                ("web", "src/screens/DashboardScreen.tsx", "우리 앱 전체적으로 퀄리티 좀 올려줘", ROOT),
                ("ios", "HomeView.swift", "Polish the dashboard", temp_root),
                ("android", "app/src/main/java/com/example/ui/HomeScreen.kt", "UI 품질 개선해줘", ROOT),
            ):
                with self.subTest(platform=platform, surface_path=surface_path):
                    inferred = infer_concerns_from_request(request_text)
                    self.assertNotIn("visual-polish", inferred)
                    surface_route = resolve_docs(
                        "feature",
                        platform,
                        [],
                        request_classified=True,
                        request_text=request_text,
                        surface_paths=[surface_path],
                        project_root=proj_root,
                    )
                    self.assertIn(
                        "common/skills/ui-visual-verification/SKILL.md",
                        surface_route["required_docs"],
                    )
                    # The visual baseline is mandatory for every UI surface.
                    self.assertIn(
                        "common/skills/minimal-visual-design/SKILL.md",
                        surface_route["required_docs"],
                    )

                    ui_concern_route = resolve_docs(
                        "feature",
                        platform,
                        ["ui"],
                        request_classified=True,
                        request_text=request_text,
                    )
                    self.assertIn(
                        "common/skills/minimal-visual-design/SKILL.md",
                        ui_concern_route["required_docs"],
                    )

                    concern_route = resolve_docs(
                        "feature",
                        platform,
                        ["visual-polish"],
                        request_classified=True,
                        request_text=request_text,
                    )
                    self.assertIn(
                        "common/skills/minimal-visual-design/SKILL.md",
                        concern_route["required_docs"],
                    )
                    self.assertNotIn(
                        "common/skills/minimal-visual-design/references/current-guidance.md",
                        concern_route["required_docs"],
                    )
                    self.assertIn(
                        "common/skills/minimal-visual-design/references/platform-craft-matrix.md",
                        concern_route["required_docs"],
                    )
                    self.assertIn(
                        "common/skills/ui-visual-verification/SKILL.md",
                        concern_route["required_docs"],
                    )

    def test_plain_ui_requests_require_the_visual_baseline_and_backend_does_not(self) -> None:
        design = "common/skills/minimal-visual-design/SKILL.md"
        for command, platform, request_text, paths in (
            ("feature", "web", "설정 페이지 만들어줘", ["src/pages/Settings.tsx"]),
            ("feature", "web", "Build a pricing page", ["src/app/pricing/page.tsx"]),
            ("bugfix", "web", "버튼 패딩 고쳐줘", ["src/components/Button.tsx"]),
            ("feature", "android", "홈 화면 리디자인", ["app/src/main/java/x/ui/HomeScreen.kt"]),
        ):
            with self.subTest(request=request_text):
                route = resolve_docs(
                    command,
                    platform,
                    infer_concerns_from_request(request_text),
                    request_classified=True,
                    request_text=request_text,
                    surface_paths=paths,
                    project_root=ROOT,
                )
                self.assertIn(design, route["required_docs"])

        for request_text in ("팀 설정 페이지를 HTML/CSS로 만들어줘", "카드 패딩 맞춰줘"):
            with self.subTest(unresolved_platform=request_text):
                route = resolve_docs(
                    "feature",
                    None,
                    infer_concerns_from_request(request_text),
                    request_classified=True,
                    request_text=request_text,
                    project_root=ROOT,
                )
                self.assertIn(design, route["required_docs"])

        for platform, request_text, paths in (
            ("web", "API 타임아웃 고쳐줘", ["src/server/api.ts"]),
            (None, "API 페이지네이션 추가해줘", []),
        ):
            with self.subTest(backend=request_text):
                backend = resolve_docs(
                    "bugfix",
                    platform,
                    [],
                    request_classified=True,
                    request_text=request_text,
                    surface_paths=paths,
                    project_root=ROOT,
                )
                self.assertNotIn(design, backend["required_docs"])

    def test_backend_or_negated_quality_requests_never_infer_visual_polish_from_words(self) -> None:
        for request_text in (
            "Improve database query quality and add API pagination",
            "OrderDTO 파싱 에러 상세(detail) 필드 추가해줘",
            "결제 로그 코드 퀄리티 리팩토링해줘",
            "서버 코드 퀄리티 개선해줘",
            "API 응답 디테일 강화해줘",
            "인터뷰 화면 녹화 버그 디테일 확인해줘",
            "Refine the dependency injection component",
            "UI polish 하지 말고 API pagination 수정해줘",
            "refine the Django view for orders",
        ):
            with self.subTest(request=request_text):
                inferred = infer_concerns_from_request(request_text)
                self.assertNotIn("visual-polish", inferred)
                self.assertNotIn("ui", inferred)
                self.assertNotIn("design", inferred)
                route = resolve_docs(
                    "feature",
                    "server",
                    inferred,
                    request_classified=True,
                    request_text=request_text,
                    inferred_concerns=inferred,
                )
                self.assertNotIn(
                    "common/skills/minimal-visual-design/SKILL.md",
                    route["required_docs"],
                )
                self.assertNotIn(
                    "common/skills/minimal-visual-design/SKILL.md",
                    route["reference_docs"],
                )

    def test_small_change_ui_alignment_clipping_and_polish_require_visual_skills(self) -> None:
        for request_text in (
            "이런 뱃지 정렬도 안맞고 잘려 보여",
            "Fix badge vertical centering and descender clipping",
            "툴팁 라벨이 테두리에 겹쳐서 정렬 수정해줘",
        ):
            with self.subTest(kind="alignment", request=request_text):
                route = resolve_docs(
                    "small-change",
                    None,
                    [],
                    request_classified=True,
                    request_text=request_text,
                )
                self.assertIn(
                    required_doc("common/skills/ui-visual-verification/SKILL.md"),
                    route["required_docs"],
                )

        for request_text in (
            "여기 뜨는 팝오버 UI 조정좀 해줘 뭔가 디테일이 없다",
            "Polish the status popover visual hierarchy and detail",
        ):
            with self.subTest(kind="polish", request=request_text):
                route = resolve_docs(
                    "small-change",
                    None,
                    [],
                    request_classified=True,
                    request_text=request_text,
                )
                self.assertIn(
                    required_doc("common/skills/ui-visual-verification/SKILL.md"),
                    route["required_docs"],
                )
                self.assertIn(
                    required_doc("common/skills/minimal-visual-design/SKILL.md"),
                    route["required_docs"],
                )

        non_ui_route = resolve_docs(
            "small-change",
            None,
            [],
            request_classified=True,
            request_text="Fix retry timeout in HTTP client",
        )
        self.assertNotIn(
            required_doc("common/skills/ui-visual-verification/SKILL.md"),
            non_ui_route["required_docs"],
        )
        self.assertNotIn(
            required_doc("common/skills/minimal-visual-design/SKILL.md"),
            non_ui_route["required_docs"],
        )


if __name__ == "__main__":
    unittest.main()
