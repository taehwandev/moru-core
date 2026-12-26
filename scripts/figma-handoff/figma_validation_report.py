"""Human-readable report rendering for Figma handoff validation."""

from __future__ import annotations

from typing import Any

from figma_cli_arguments import _exact_figma_policy
from figma_native_probe import bundle_projection


def _problem_bucket(problem: str) -> str:
    if (
        problem.startswith("implementationInventory")
        or " includes excluded " in problem
        or ".effectiveVisible" in problem
        or ".visibilityReasons" in problem
        or ".visible " in problem
        or ".instanceNodeIds" in problem
    ):
        return "visibility"
    if (
        problem == "summary is not an object"
        or problem.startswith("schemaVersion ")
        or problem.startswith("missing top-level key: ")
        or (
            problem.endswith((" is not a list", " is not an object"))
            and "[" not in problem
            and "." not in problem
        )
    ):
        return "root"
    if problem.startswith(("meta.", "designTokens.")):
        return "metadata"
    if problem.startswith(("layoutNodes[", "screens[", "colors[", "gradients[", "textStyles[")):
        return "layout"
    if problem.startswith(("components[", "componentBlueprints[", "assetCandidates[", "assetInventory[")):
        return "components_assets"
    return "other"


def _classify_problems_policy_python(problems: list[str]) -> dict[str, Any]:
    counts = {
        "root": 0, "metadata": 0, "visibility": 0,
        "layout": 0, "components_assets": 0, "other": 0,
    }
    for problem in problems:
        counts[_problem_bucket(problem)] += 1
    count = len(problems)
    valid = count == 0
    return {
        "valid": valid,
        "exit_code": 0 if valid else 1,
        "problem_count": count,
        "has_visibility_violation": counts["visibility"] > 0,
        "counts": counts,
        "section_header": "## ✅ No Schema Violations" if valid else f"## ❌ Schema Violations ({count})",
        "bullet_lines": [f"- {problem}" for problem in problems],
    }


def _classify_problems_policy(problems: list[str], *, native: bool = True) -> dict[str, Any]:
    return _exact_figma_policy(
        "figma-validate-classify-problems",
        {"problems": list(problems)},
        _classify_problems_policy_python(problems),
        native=native,
    )


def _coverage_metrics_policy_python(payload: dict[str, Any]) -> dict[str, Any]:
    image_total = int(payload["image_fill_total"])
    asset_total = int(payload["assets_total"])
    return {
        "image_percent": int(payload["image_fill_with_path"]) * 100 // image_total if image_total else 100,
        "asset_percent": int(payload["assets_with_path"]) * 100 // asset_total if asset_total else 0,
        "variables_status": "available" if payload["variables_metadata_available"] else "unavailable",
        "has_overlapping_warnings": int(payload["warnings_other"]) < 0,
        "has_empty_layout_for_screens": int(payload["screens"]) > 0 and int(payload["layout_total"]) == 0,
    }


def _coverage_metrics_policy(payload: dict[str, Any], *, native: bool = True) -> dict[str, Any]:
    return _exact_figma_policy(
        "figma-validate-coverage-metrics",
        payload,
        _coverage_metrics_policy_python(payload),
        native=native,
    )


def format_report(problems: list[str], coverage: dict[str, Any]) -> str:
    return validation_output(problems, coverage, native=False)[0]


def validation_output(problems: list[str], coverage: dict[str, Any], *, native: bool = True) -> tuple[str, int]:
    if type(problems) is list and type(coverage) is dict:
        rows = bundle_projection("validation-report", [problems, coverage], __file__)
        if (
            type(rows) is list
            and len(rows) == 1
            and type(rows[0]) is str
            and rows[0].startswith("# Figma Handoff Validation Report\n\n## ")
            and "\n\n## Fidelity Coverage\n" in rows[0]
            and rows[0].endswith("\n")
        ):
            return rows[0], int(bool(problems))
    classified = _classify_problems_policy(problems, native=False)
    lines = ["# Figma Handoff Validation Report", "", classified["section_header"], *classified["bullet_lines"]]
    assets = coverage["assets"]
    layout = coverage["layoutNodes"]
    warnings = coverage["warnings"]
    components = coverage["components"]
    metrics = _coverage_metrics_policy({
        "screens": int(coverage["screens"]),
        "layout_total": int(layout["total"]),
        "image_fill_with_path": int(assets["imageFillWithPath"]),
        "image_fill_total": int(assets["imageFillTotal"]),
        "assets_with_path": int(assets["withPath"]),
        "assets_total": int(assets["total"]),
        "variables_metadata_available": bool(coverage["variables"]["metadataAvailable"]),
        "warnings_other": int(warnings["other"]),
    }, native=False)
    coverage_lines = [
        f"- Screens: {coverage['screens']}",
        f"- Components: {components['total']} (instances {components['instances']} / variants {components['withVariant']} / blueprints {components['blueprints']})",
        f"- layoutNodes: {layout['total']} (opacity {layout['withOpacity']} / stroke {layout['withStrokeWeight']} / rotation {layout['withRotation']} / renderBounds {layout['withRenderBounds']})",
        f"- Colors {coverage['colors']} / gradients {coverage['gradients']} / text styles {coverage['textStyles']} / text runs {coverage['textRuns']} / effects {coverage['effects']}",
        f"- Image-fill recovery: {assets['imageFillWithPath']}/{assets['imageFillTotal']} ({metrics['image_percent']}%)",
        f"- Overall asset recovery: {assets['withPath']}/{assets['total']} ({metrics['asset_percent']}%), fallback chains {assets['withFallbackChain']}",
        f"- Unique icons: {coverage['iconInventory']['unique']} (name unclear {coverage['iconInventory']['nameUnclear']} / named by component {coverage['iconInventory']['namedByComponent']}), assets linked to components {assets['withNearestComponent']}",
        f"- Variables: {coverage['variables']['count']} (metadata {metrics['variables_status']})",
        f"- Warnings: {warnings['total']} (asset not renderable {warnings['assetNotRenderable']} / variables {warnings['variables']} / other {warnings['other']})",
    ]
    lines.extend(["", "## Fidelity Coverage", *coverage_lines])
    recovery = [assets[key] for key in ("imageFillWithPath", "imageFillTotal", "withPath", "total", "withFallbackChain")]
    operation = "figma-validation-output"
    payload = {"problems": problems, "coverage_lines": coverage_lines}
    if all(type(count) is int and 0 <= count < 2**64 for count in recovery):
        operation = "figma-recovery-report"
        payload = {"problems": problems, "coverage_lines": coverage_lines[:4] + coverage_lines[6:],
                   "recovery": recovery}
    output = _exact_figma_policy(
        operation, payload,
        {"report": "\n".join(lines) + "\n", "exit_code": classified["exit_code"]},
        native=native,
    )
    return output["report"], output["exit_code"]
