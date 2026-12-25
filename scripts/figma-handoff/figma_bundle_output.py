from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from figma_cli_arguments import _exact_figma_policy
from figma_manifest import _probe_manifest, build_manifest
from figma_markdown import _render_sections
from figma_util import write_json
from figma_summary_validate import validate_summary


def _bundle_output_policy_python(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    if mode == "portable_paths":
        root = Path(payload["bundle_root"])
        result: dict[str, str] = {}
        for node_id, raw_path in payload["entries"]:
            try:
                result[node_id] = Path(raw_path).relative_to(root).as_posix()
            except ValueError:
                return {"valid": False, "paths": {},
                        "error": f"Generated file escaped the bundle root for node {node_id}."}
        return {"valid": True, "paths": result, "error": None}
    if mode == "report_lines":
        root = Path(payload["root"])
        stderr = ([f"WARNING: design-summary.json failed {payload['problem_count']} schema check(s)."]
                  if payload["problem_count"] else [])
        summary_dir = root / "summary"
        stdout = [
            f"Created Figma handoff bundle: {root}",
            f"- {summary_dir / 'design-handoff.md'}",
            f"- {summary_dir / 'design-summary.json'}",
        ]
        if payload["image_count"]:
            stdout.append(f"- {root / 'frames'} ({payload['image_count']} rendered frame files)")
        if payload["asset_count"]:
            stdout.append(f"- {root / 'assets'} ({payload['asset_count']} rendered asset files)")
        if payload["warning_count"]:
            stdout.append(f"Warnings: {payload['warning_count']}. See design-handoff.md.")
        return {"stderr_lines": stderr, "stdout_lines": stdout}
    raise ValueError(f"unsupported bundle output mode: {mode}")


def _bundle_output_policy(mode: str, payload: dict[str, Any], *, native: bool = True) -> dict[str, Any]:
    return _exact_figma_policy(
        "figma-bundle-output-policy", {"mode": mode, **payload},
        _bundle_output_policy_python(mode, payload), native=native,
    )


class FigmaBundleOutput:
    """Persist portable bundle output and report its local artifacts."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def create_directories(self) -> tuple[Path, Path, Path]:
        directories = self.root / "raw", self.root / "frames", self.root / "summary"
        for directory in directories:
            directory.mkdir(parents=True, exist_ok=True)
        return directories

    def portable_paths(self, paths: dict[str, str]) -> dict[str, str]:
        root = str(self.root.resolve())
        entries = [[node_id, str(Path(raw_path).resolve())] for node_id, raw_path in paths.items()]
        checked = _bundle_output_policy("portable_paths", {"bundle_root": root, "entries": entries}, native=False)
        if not checked["valid"]:
            raise RuntimeError(checked["error"])
        return checked["paths"]

    def persist(
        self,
        summary: dict[str, Any],
        warnings: list[str],
        args: Any,
    ) -> list[str]:
        prepared = None
        if type(warnings) is list and all(type(warning) is str for warning in warnings):
            prepared = _probe_manifest(summary, args, prepare=True, warnings=warnings)
        problems = validate_summary(summary) if prepared is None else prepared["problems"]
        summary["warnings"] = warnings + [f"schema: {problem}" for problem in problems]
        summary_dir = self.root / "summary"
        native_json = prepared is not None and "summary_json" in prepared
        if native_json:
            (summary_dir / "design-summary.json").write_text(prepared["summary_json"], encoding="utf-8")
        else:
            write_json(summary_dir / "design-summary.json", summary)
        sections = {name: prepared[f"markdown_{name}"] for name in ("overview", "tokens", "candidates", "layout")
                    if prepared is not None and f"markdown_{name}" in prepared}
        markdown = _render_sections(summary, **sections)
        (summary_dir / "design-handoff.md").write_text(markdown, encoding="utf-8")
        if native_json:
            (self.root / "manifest.json").write_text(prepared["manifest_json"], encoding="utf-8")
        else:
            manifest = build_manifest(summary, args) if prepared is None else prepared["manifest"]
            write_json(self.root / "manifest.json", manifest)
        return problems

    def report(
        self,
        image_paths: dict[str, str],
        asset_paths: dict[str, str],
        warnings: list[str],
        problems: list[str],
    ) -> None:
        lines = _bundle_output_policy("report_lines", {
            "root": str(self.root), "image_count": len(image_paths),
            "asset_count": len(asset_paths), "warning_count": len(warnings), "problem_count": len(problems),
        }, native=False)
        for line in lines["stderr_lines"]:
            print(line, file=sys.stderr)
        for line in lines["stdout_lines"]:
            print(line)
