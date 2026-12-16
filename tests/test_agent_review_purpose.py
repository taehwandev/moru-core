from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from agent_review_purpose import (
    purpose_failures,
    top_level_declaration_failures,
    top_level_type_declarations,
)


def declarations(source: str, path: Path = Path("src/model/contracts.ts")):
    return top_level_type_declarations(path, source.strip().splitlines())


class AgentReviewPurposeTests(unittest.TestCase):
    def test_type_only_aggregate_owns_referenced_shapes(self) -> None:
        source = """
export interface TextSearchHighlight { frameId: string; startOffset: number; endOffset: number }
export interface SelectionState { highlight: TextSearchHighlight | null }
"""
        self.assertEqual([], top_level_declaration_failures(Path("src/selectionState.ts"), declarations(source)))
        for extra in ("export interface Other { id: string }", "export interface Other { highlight: TextSearchHighlight }"):
            self.assertTrue(top_level_declaration_failures(Path("src/selectionState.ts"), declarations(source + extra)))

    def test_type_only_cycles_do_not_create_an_owner(self) -> None:
        source = "export interface A { b: B }\nexport interface B { a: A }"
        self.assertTrue(top_level_declaration_failures(Path("src/contracts.ts"), declarations(source)))

    def test_typescript_slice_and_its_transitive_types_form_one_owner(self) -> None:
        source = """
export interface PanPoint { x: number; y: number }
export interface FitRequest { key: number }
export interface ViewState { pan: PanPoint; fit: FitRequest }
export interface ViewActions { setPan: (pan: PanPoint) => void }
type SliceSet = (state: ViewState) => void;
export const createViewSlice = (
    set: SliceSet,
): ViewState & ViewActions => ({ pan: { x: 0, y: 0 }, fit: { key: 0 }, setPan: set });
"""
        for extension in ("ts", "tsx"):
            with self.subTest(extension=extension):
                path = Path(f"src/state/viewSlice.{extension}")
                self.assertEqual([], top_level_declaration_failures(path, declarations(source, path)))

    def test_support_types_do_not_hide_unrelated_exports_or_runtime_owners(self) -> None:
        base = """
export interface Options { enabled: boolean }
export function build(options: Options) { return options.enabled; }
"""
        for extra in (
            "export interface Unrelated { id: string }",
            "export function other(options: Options) { return options; }",
            "export class Other { options?: Options }",
            "export enum Mode { First, Second }",
            "export const unrelated = 42;",
        ):
            with self.subTest(extra=extra):
                self.assertTrue(top_level_declaration_failures(Path("src/model/contracts.ts"), declarations(base + extra)))

    def test_type_names_in_comments_and_strings_do_not_establish_support(self) -> None:
        source = """
export interface Unrelated { id: string }
export function build() {
    // Unrelated is not part of this function.
    return 'Unrelated';
}
"""
        self.assertTrue(top_level_declaration_failures(Path("src/model/contracts.ts"), declarations(source)))

    def test_typescript_regex_literal_quotes_do_not_hide_following_owners(self) -> None:
        source = r"""
export interface Before { id: string }
const IMAGE_DATA_PATTERN = /data:image\/[^"')\s<>]+/g;
export interface After { id: string }
const LABEL = "value";
export interface Tail { id: string }
"""
        path = Path("src/model/contracts.ts")

        self.assertEqual(
            ["Before", "After", "Tail"],
            [declaration["name"] for declaration in declarations(source, path)],
        )
        without_pattern = "\n".join(
            line for line in source.splitlines() if "IMAGE_DATA_PATTERN" not in line
        )
        self.assertEqual(
            [],
            top_level_declaration_failures(
                path,
                declarations(without_pattern, path),
                declarations(source, path),
            ),
        )

    def test_private_compose_helpers_and_preview_do_not_force_file_splitting(self) -> None:
        current = declarations(
            """
            @Composable
            fun UploadFeedbackStack() {}

            private fun Modifier.uploadFeedbackPadding(): Modifier = this

            @Composable
            private fun UploadRetrySnackbar() {}

            @Composable
            private fun UploadFailureIcon() {}

            @Preview
            @Composable
            private fun UploadFeedbackStackPreview() {}

            private class UploadFeedbackPreviewProvider
            """,
            Path("src/UploadFeedbackStack.kt"),
        )

        self.assertEqual(
            [
                "UploadFeedbackStack",
                "UploadRetrySnackbar",
                "UploadFailureIcon",
                "UploadFeedbackStackPreview",
                "UploadFeedbackPreviewProvider",
            ],
            [declaration["name"] for declaration in current],
        )
        self.assertEqual(
            [],
            top_level_declaration_failures(Path("src/UploadFeedbackStack.kt"), current),
        )

    def test_existing_broad_contract_file_can_change_without_new_owner_failure(self) -> None:
        previous = declarations(
            """
            export type Alpha = { value: string };
            export type Beta = { count: number };
            """
        )
        current = declarations(
            """
            export type Alpha = { value: string; label?: string };
            export type Beta = { count: number };
            """
        )

        self.assertEqual([], top_level_declaration_failures(Path("src/model/contracts.ts"), current, previous))

    def test_existing_broad_contract_file_still_fails_when_new_owner_is_added(self) -> None:
        previous = declarations(
            """
            export type Alpha = { value: string };
            export type Beta = { count: number };
            """
        )
        current = declarations(
            """
            export type Alpha = { value: string };
            export type Beta = { count: number };
            export type Gamma = { enabled: boolean };
            """
        )

        failures = top_level_declaration_failures(Path("src/model/contracts.ts"), current, previous)

        self.assertTrue(any("public/exported top-level owners" in failure for failure in failures))
        self.assertTrue(any("keep existing exports and place the new helper" in failure for failure in failures))

    def test_existing_broad_contract_file_can_rename_owner_without_growth_failure(self) -> None:
        previous = declarations(
            """
            export type ProposalResult = { value: string };
            export type Notice = { message: string };
            """
        )
        current = declarations(
            """
            export type ChatStartResult = { value: string };
            export type Notice = { message: string };
            """
        )

        self.assertEqual([], top_level_declaration_failures(Path("src/model/contracts.ts"), current, previous))

    def test_extraction_keeps_retained_typescript_support_inside_legacy_owner_family(self) -> None:
        path = Path("src/documentStore.ts")
        shared = """
            interface LegacyOne { one: number }
            interface LegacyTwo { two: number }
            interface LegacyThree { three: number }
            const pruneAssets = () => undefined;
        """
        previous = declarations(
            shared + """
            export const useStore = () => {
                pruneAssets();
                return {};
            };
            """,
            path,
        )
        current = declarations(
            shared + """
            const controller = createController({ pruneAssets });
            export const useStore = () => controller.read();
            """,
            path,
        )

        self.assertTrue(top_level_declaration_failures(path, current))
        self.assertEqual([], top_level_declaration_failures(path, current, previous))

    def test_kotlin_four_owner_file_requires_new_helper_extraction(self) -> None:
        path = Path("src/InputSurface.kt")
        source = """
internal fun InputSurface() = Unit
internal fun resolveSurfaceTint() = Unit
internal fun resolveEditorPadding() = Unit
internal fun shouldCollapseInput() = Unit
"""
        previous = declarations(source, path)
        helper = "internal fun resolveReplyInset() = Unit"
        current = declarations(source + helper, path)
        self.assertEqual([], top_level_declaration_failures(path, previous))
        self.assertTrue(top_level_declaration_failures(path, current, previous))
        # Extracting the added helper preserves the established surface owners.
        self.assertEqual([], top_level_declaration_failures(path, previous, previous))
        helper_path = Path("src/InputLayoutPolicy.kt")
        self.assertEqual([], top_level_declaration_failures(helper_path, declarations(helper, helper_path)))

    def test_kotlin_internal_type_and_factory_are_not_public_owners(self) -> None:
        current = declarations(
            """
            internal class ClickThrottle

            internal fun rememberClickThrottle(): ClickThrottle = ClickThrottle()
            """,
            Path("src/ClickThrottle.kt"),
        )

        self.assertEqual(
            [],
            top_level_declaration_failures(Path("src/ClickThrottle.kt"), current),
        )

    def test_kotlin_state_helpers_with_request_verb_do_not_mix_data_role(self) -> None:
        current = declarations(
            """
            internal class PinnedTabsState

            internal fun rememberPinnedTabsState() = PinnedTabsState()

            internal fun resolvePinnedTabsVisibilityRequest() = true

            internal fun areOriginalTabsVisible() = false
            """,
            Path("src/PinnedTabsState.kt"),
        )

        self.assertEqual(
            ["state", "state", None, None],
            [declaration["role"] for declaration in current],
        )
        self.assertEqual(
            [],
            top_level_declaration_failures(Path("src/PinnedTabsState.kt"), current),
        )

    def test_kotlin_extensions_on_one_receiver_form_one_owner_family(self) -> None:
        current = declarations(
            """
            internal fun UploadActionHandler.start() = Unit
            internal fun UploadActionHandler.cancel() = Unit
            internal fun UploadActionHandler.retry() = Unit
            internal fun UploadActionHandler.finish() = Unit
            internal fun UploadActionHandler.removeMedia() = Unit
            internal fun UploadActionHandler.selectMedia() = Unit
            internal fun UploadActionHandler.openEditor() = Unit
            internal fun UploadActionHandler.closeEditor() = Unit
            """,
            Path("src/UploadTransitions.kt"),
        )

        self.assertEqual(
            [],
            top_level_declaration_failures(Path("src/UploadTransitions.kt"), current),
        )

    def test_kotlin_extensions_on_different_receivers_remain_separate_owners(self) -> None:
        current = declarations(
            """
            internal fun UploadActionHandler.start() = Unit
            internal fun UploadRetryHandler.retry() = Unit
            internal fun UploadCancelHandler.cancel() = Unit
            internal fun UploadEditorHandler.open() = Unit
            internal fun UploadResultHandler.finish() = Unit
            """,
            Path("src/UploadTransitions.kt"),
        )

        failures = top_level_declaration_failures(Path("src/UploadTransitions.kt"), current)

        self.assertTrue(any("non-private top-level owners" in failure for failure in failures))

    def test_unrelated_kotlin_free_functions_remain_separate_owners(self) -> None:
        current = declarations(
            """
            internal fun parseUpload() = Unit
            internal fun validateUpload() = Unit
            internal fun startUpload() = Unit
            internal fun retryUpload() = Unit
            internal fun finishUpload() = Unit
            """,
            Path("src/UploadFunctions.kt"),
        )

        failures = top_level_declaration_failures(Path("src/UploadFunctions.kt"), current)

        self.assertTrue(any("non-private top-level owners" in failure for failure in failures))

    def test_legacy_mixed_package_growth_is_not_a_hard_failure_by_itself(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            project = Path(temp_dir)
            package = project / "src" / "model"
            package.mkdir(parents=True)
            (package / "dashboardView.ts").write_text(
                "export function DashboardView() { return null; }\n",
                encoding="utf-8",
            )
            (package / "userClient.ts").write_text(
                "export function createUserClient() { return {}; }\n",
                encoding="utf-8",
            )

            failures = purpose_failures(
                project,
                [Path("src/model/userClient.ts")],
                {"src/model/userClient.ts": {"status": "M", "additions": 1}},
                lambda root, path: (root / path).suffix == ".ts" and (root / path).exists(),
                lambda path: False,
            )

        self.assertFalse(any("package mixes runtime roles" in failure for failure in failures))

    def test_new_runtime_source_in_generic_package_still_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            project = Path(temp_dir)
            package = project / "src" / "utils"
            package.mkdir(parents=True)
            (package / "userClient.ts").write_text(
                "export function createUserClient() { return {}; }\n",
                encoding="utf-8",
            )

            failures = purpose_failures(
                project,
                [Path("src/utils/userClient.ts")],
                {"src/utils/userClient.ts": {"status": "A", "additions": 1}},
                lambda root, path: (root / path).suffix == ".ts" and (root / path).exists(),
                lambda path: False,
            )

        self.assertTrue(any("grab-bag package" in failure for failure in failures))

    def test_agent_tooling_namespace_is_not_a_runtime_package(self) -> None:
        for directory, should_block in (
            (".agents/shared/checks", False),
            (".agents/shared/checks/utils", True),
            ("src/shared/checks", True),
            ("src/.agents/shared/checks", True),
        ):
            with self.subTest(directory=directory), tempfile.TemporaryDirectory() as temp_dir:
                project = Path(temp_dir)
                path = Path(directory) / "audit.py"
                (project / path).parent.mkdir(parents=True)
                (project / path).write_text("def audit():\n    return []\n", encoding="utf-8")
                failures = purpose_failures(
                    project, [path], {str(path): {"status": "A", "additions": 2}},
                    lambda root, item: (root / item).is_file(), lambda item: False,
                )
                self.assertEqual(should_block, any("grab-bag package" in item for item in failures))

    def test_gradle_module_directories_are_not_package_segments(self) -> None:
        for directory, should_block in (
            ("shared/feature/viewer/impl/src/commonMain/kotlin/tech/app/viewer/reading", False),
            ("shared/core/src/main/java/tech/app/checkout", False),
            ("shared/core/src/commonMain/kotlin/tech/app/utils", True),
        ):
            with self.subTest(directory=directory), tempfile.TemporaryDirectory() as temp_dir:
                project = Path(temp_dir)
                path = Path(directory) / "ReadingStore.kt"
                (project / path).parent.mkdir(parents=True)
                (project / path).write_text("internal object ReadingStore\n", encoding="utf-8")
                failures = purpose_failures(
                    project, [path], {str(path): {"status": "A", "additions": 1}},
                    lambda root, item: (root / item).is_file(), lambda item: False,
                )
                self.assertEqual(should_block, any("grab-bag package" in item for item in failures))

    def test_dart_package_lib_and_src_roots_are_not_package_segments(self) -> None:
        # Dart requires lib/ as the package root and uses lib/src/ for private code.
        for path, should_block in (
            (Path("packages/tw_core/lib/src/clock.dart"), False),
            (Path("app/lib/main.dart"), False),
            (Path("packages/tw_design/lib/src/components/card.dart"), False),
            (Path("packages/tw_core/lib/src/utils/clock.dart"), True),
            (Path("src/lib/clock.ts"), True),
        ):
            with self.subTest(path=path), tempfile.TemporaryDirectory() as temp_dir:
                project = Path(temp_dir)
                (project / path).parent.mkdir(parents=True)
                (project / path).write_text("// source\n", encoding="utf-8")
                failures = purpose_failures(
                    project, [path], {str(path): {"status": "A", "additions": 1}},
                    lambda root, item: (root / item).is_file(), lambda item: False,
                )
                self.assertEqual(should_block, any("grab-bag package" in item for item in failures))


class KotlinDefaultPublicOwnerTests(unittest.TestCase):
    """Kotlin top-level functions are public with no modifier to match on.

    Scenario: a reviewer runs the structure gate over a Kotlin file that owns
    several unrelated top-level functions. Before the fix the token-driven owner
    test found no `public` keyword, counted zero owners, and let the file pass
    both the four-owner and one-public-owner budgets.
    """

    KOTLIN_FILE = """
package sample

fun buildAlpha() = 1

fun buildBravo() = 2

fun buildCharlie() = 3

fun buildDelta() = 4

fun buildEcho() = 5
"""

    def test_bare_top_level_functions_count_as_public_owners(self) -> None:
        path = Path("app/src/main/kotlin/sample/Builders.kt")
        found = top_level_type_declarations(path, self.KOTLIN_FILE.strip().splitlines())

        self.assertEqual(
            ["buildAlpha", "buildBravo", "buildCharlie", "buildDelta", "buildEcho"],
            [declaration["name"] for declaration in found],
        )

        failures = top_level_declaration_failures(path, found)
        self.assertTrue(any("public/exported top-level owners" in item for item in failures))
        self.assertTrue(any("non-private top-level owners" in item for item in failures))

    def test_negative_control_same_source_as_go_stays_unowned(self) -> None:
        """Go encodes export in the identifier, so lowercase funcs must not count.

        This is the control for the fix: if `default_public` leaked to every
        language whose members are exported by default, this Go file would start
        failing and the assertion below would break.
        """

        path = Path("internal/sample/builders.go")
        source = "package sample\n\n" + "\n\n".join(
            f"func build{name}() int {{ return 1 }}"
            for name in ("Alpha", "Bravo", "Charlie", "Delta", "Echo")
        )
        found = top_level_type_declarations(path, source.splitlines())

        self.assertEqual([], found)
        self.assertEqual([], top_level_declaration_failures(path, found))

    def test_private_kotlin_top_level_functions_stay_unowned(self) -> None:
        path = Path("app/src/main/kotlin/sample/Helpers.kt")
        source = "package sample\n\n" + "\n\n".join(
            f"private fun helper{index}() = {index}" for index in range(6)
        )
        found = top_level_type_declarations(path, source.splitlines())

        self.assertEqual([], found)
        self.assertEqual([], top_level_declaration_failures(path, found))

    def test_internal_kotlin_functions_are_owners_but_not_public(self) -> None:
        path = Path("app/src/main/kotlin/sample/Internals.kt")
        source = "package sample\n\ninternal fun buildAlpha() = 1\n"
        found = top_level_type_declarations(path, source.splitlines())

        self.assertEqual(["buildAlpha"], [item["name"] for item in found])
        self.assertTrue(found[0]["internal"])
        self.assertEqual([], top_level_declaration_failures(path, found))

    def test_expect_and_actual_kotlin_functions_count_as_public_owners(self) -> None:
        for modifier in ("expect", "actual"):
            with self.subTest(modifier=modifier):
                path = Path(f"app/src/{modifier}Main/kotlin/sample/Builders.kt")
                source = "\n".join(
                    f"{modifier} fun build{name}(): Unit"
                    for name in ("Alpha", "Bravo", "Charlie", "Delta", "Echo")
                )
                found = top_level_type_declarations(path, source.splitlines())

                self.assertEqual(
                    ["buildAlpha", "buildBravo", "buildCharlie", "buildDelta", "buildEcho"],
                    [item["name"] for item in found],
                )
                failures = top_level_declaration_failures(path, found)
                self.assertTrue(any("public/exported top-level owners" in item for item in failures))
                self.assertTrue(any("non-private top-level owners" in item for item in failures))


class KotlinMultiplatformOwnerTests(unittest.TestCase):
    """`expect`/`actual` are declaration modifiers, not a separate construct.

    The function pattern already listed them, so `expect fun` counted while
    `expect class` did not: a multiplatform file could declare any number of
    top-level classes and report zero owners, bypassing both budgets.
    """

    def _declare(self, keyword: str, name: str = "Widgets.kt"):
        source = "package a\n\n" + "\n\n".join(
            f"{keyword} class Widget{index}" for index in range(5)
        )
        path = Path(f"app/src/commonMain/kotlin/{name}")
        return path, top_level_type_declarations(path, source.splitlines())

    def test_expect_classes_count_as_owners(self) -> None:
        path, found = self._declare("expect")

        self.assertEqual(5, len(found))
        self.assertTrue(top_level_declaration_failures(path, found))

    def test_actual_classes_count_as_owners(self) -> None:
        path, found = self._declare("actual")

        self.assertEqual(5, len(found))
        self.assertTrue(top_level_declaration_failures(path, found))

    def test_expect_and_actual_functions_still_count(self) -> None:
        path = Path("app/src/commonMain/kotlin/Builders.kt")
        source = "package a\n\nexpect fun buildAlpha(): Int\n\nactual fun buildBravo(): Int = 2\n"
        found = top_level_type_declarations(path, source.splitlines())

        self.assertEqual(["buildAlpha", "buildBravo"], [item["name"] for item in found])

    def test_negative_control_private_multiplatform_classes_stay_unowned(self) -> None:
        """The control: widening the modifier list must not swallow `private`."""

        path = Path("app/src/commonMain/kotlin/Internals.kt")
        source = "package a\n\n" + "\n\n".join(
            f"private class Helper{index}" for index in range(5)
        )
        found = top_level_type_declarations(path, source.splitlines())

        self.assertEqual([], top_level_declaration_failures(path, found))

    def test_dart_sealed_family_in_one_library_is_one_owner(self) -> None:
        # Dart requires every subtype of a sealed class in the same library.
        path = Path("lib/src/result.dart")
        source = """
sealed class Result<T> {
  const Result();
}

final class Ok<T> extends Result<T> {
  const Ok(this.value);
  final T value;
}

final class Err<T> extends Result<T> {
  const Err(this.failure);
  final Object failure;
}
"""
        self.assertEqual([], top_level_declaration_failures(path, declarations(source, path)))

    def test_dart_sealed_family_does_not_absorb_unrelated_owners(self) -> None:
        path = Path("lib/src/step_card.dart")
        source = """
sealed class StepCardState {
  const StepCardState();
}

final class StepCardLoading extends StepCardState {
  const StepCardLoading();
}

class StepCountCard extends StatelessWidget {
  const StepCountCard();
}
"""
        failures = top_level_declaration_failures(path, declarations(source, path))
        self.assertTrue(any("2 public/exported top-level owners" in failure for failure in failures))

    def test_non_sealed_dart_subclasses_stay_separate_owners(self) -> None:
        path = Path("lib/src/clock.dart")
        source = """
abstract class Clock {
  DateTime now();
}

final class SystemClock extends Clock {
  DateTime now() => DateTime.now();
}
"""
        self.assertTrue(top_level_declaration_failures(path, declarations(source, path)))

    def test_content_and_container_names_do_not_false_positive_as_ui_roles(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            parser_file = project / "src/data/ContentParser.kt"
            parser_file.parent.mkdir(parents=True)
            parser_file.write_text("class ContentParser\n", encoding="utf-8")
            dto_file = project / "src/data/ArticleDto.kt"
            dto_file.write_text("data class ArticleDto(val id: String)\n", encoding="utf-8")

            container_file = project / "src/runtime/ServiceContainer.kt"
            container_file.parent.mkdir(parents=True)
            container_file.write_text("class ServiceContainer\n", encoding="utf-8")
            worker_file = project / "src/runtime/SyncWorker.kt"
            worker_file.write_text("class SyncWorker\n", encoding="utf-8")

            failures = purpose_failures(
                project,
                [
                    Path("src/data/ContentParser.kt"),
                    Path("src/data/ArticleDto.kt"),
                    Path("src/runtime/ServiceContainer.kt"),
                    Path("src/runtime/SyncWorker.kt"),
                ],
                {},
                lambda _: True,
                lambda _: False,
            )
            self.assertEqual([], failures)

    def test_swift_public_screen_and_content_visibility_boundary(self) -> None:
        path = Path("Sources/FeatureProfile/ProfileScreen.swift")
        both_public = """
public struct ProfileScreen {}
public struct ProfileContent {}
"""
        explicit_internal_or_private_content = """
public struct ProfileScreen {}
internal struct ProfileContent {}
private struct ProfileRow {}
"""
        self.assertTrue(top_level_declaration_failures(path, declarations(both_public, path)))
        self.assertEqual(
            [],
            top_level_declaration_failures(path, declarations(explicit_internal_or_private_content, path)),
        )

    def test_native_purpose_owner_and_package_batches_and_fallback(self) -> None:
        from unittest.mock import patch
        from agent_review_purpose import package_role_failures
        from support.native_probe_transport import NativeProbe

        path = Path("src/utils/Feature.kt")
        decls = declarations("class First\nclass Second\n", path)
        with patch.object(NativeProbe, "available", return_value=True):
            with patch.object(NativeProbe, "request", return_value={"failures": ["native-owner"]}) as request:
                self.assertEqual(["native-owner"], top_level_declaration_failures(path, decls))
                self.assertEqual(
                    ("--completion-probe", "review-purpose-owner-findings"),
                    request.call_args.args[:2],
                )
            with patch.object(NativeProbe, "request", return_value={"failures": [123]}):
                self.assertTrue(top_level_declaration_failures(path, decls))
            with patch.object(NativeProbe, "request", return_value={"failures": ["native-pkg"]}) as request:
                result = package_role_failures(
                    Path("."), [path], {str(path): {"status": "A"}}, lambda *_: True, lambda _: False,
                )
                self.assertEqual(["native-pkg"], result)
                self.assertEqual(
                    ("--completion-probe", "review-purpose-package-roles"),
                    request.call_args.args[:2],
                )
            with patch.object(NativeProbe, "request", return_value={"failures": "bad"}):
                self.assertTrue(
                    package_role_failures(
                        Path("."), [path], {str(path): {"status": "A"}}, lambda *_: True, lambda _: False,
                    )
                )


if __name__ == "__main__":
    unittest.main()
