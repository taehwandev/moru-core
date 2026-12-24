#!/usr/bin/env python3
"""Convert flat Moru Core guidance docs into skill bundles.

The migration is intentionally mechanical: each flat guidance card moves into a
small SKILL.md entrypoint plus references/current-guidance.md. Flat source
files are removed by default so agents do not retrieve duplicate guidance.
Use --keep-stubs only for a named temporary downstream/runtime compatibility
need. Use --dry-run to print JSON Lines with planned file contents. A null
reference_text means preserve the existing reference, and a null stub_text
means the flat source would be removed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

from support.native_probe_transport import NativeProbe
from workflow_skill_paths import canonical_doc_path, guidance_reference_path


ROOT = Path(__file__).resolve().parents[1]
MARKDOWN_LINK_RE = re.compile(r"(\[[^\]]+\]\()([^)]+)(\))")
STUB_MARKER = "moru_skill_bundle_stub: true"


def main() -> int:
    args = parse_args()
    if args.dry_run:
        result = NativeProbe.request("--completion-probe", "skill-bundle-render", {
            "mode": "dry-run", "root": str(ROOT), "keep_stub": args.keep_stubs,
        })
        plans = result.get("plans") if result is not None else None
        if type(plans) is list and all(type(plan) is dict for plan in plans):
            for plan in plans:
                print(json.dumps(plan))
        else:
            for source in source_docs():
                print(json.dumps(preview_doc(source, keep_stub=args.keep_stubs)))
        return 0
    migrated = 0
    for source in source_docs():
        migrate_doc(source, keep_stub=args.keep_stubs)
        migrated += 1
    mode = "kept temporary stubs" if args.keep_stubs else "removed flat sources"
    print(f"migrated {migrated} flat guidance docs into skill bundles; {mode}")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--keep-stubs",
        action="store_true",
        help="keep temporary flat compatibility stubs instead of deleting migrated source files",
    )
    parser.add_argument("--dry-run", action="store_true", help="print one JSON plan per source without writing files")
    return parser.parse_args()


def source_docs() -> list[Path]:
    result = NativeProbe.request("--completion-probe", "skill-bundle-sources", {"root": str(ROOT)})
    if result is not None and type(result.get("sources")) is list:
        sources = result["sources"]
        if all(type(name) is str and name.endswith(".md") and "\0" not in name
               and all(part not in ("", ".", "..", "skills") for part in name.split("/"))
               and is_migrated_source(name) for name in sources):
            return [ROOT / name for name in sources]
    return _source_docs_reference()


def _source_docs_reference() -> list[Path]:
    docs: list[Path] = []
    docs.extend(sorted((ROOT / "common").glob("*.md")))
    docs.extend(path for path in sorted((ROOT / "workflows").glob("*.md")) if path.name != "README.md")
    docs.extend(sorted((ROOT / "product-patterns").glob("*.md")))
    for platform_dir in sorted((ROOT / "platforms").iterdir()):
        if platform_dir.is_dir():
            docs.extend(sorted(platform_dir.glob("*.md")))
    docs.extend(sorted((ROOT / "docs").glob("*.md")))
    return [path for path in docs if "/skills/" not in path.as_posix()]


def bundle_paths(relative: str) -> tuple[str, str]:
    result = NativeProbe.request("--completion-probe", "skill-bundle-render", {
        "mode": "layout", "source": relative,
    })
    if result is not None and set(result) == {"skill", "reference"}:
        prefix = Path(relative).parent / "skills" / Path(relative).stem
        skill = (prefix / "SKILL.md").as_posix()
        reference = (prefix / "references/current-guidance.md").as_posix()
        if result["skill"] == skill and result["reference"] == reference:
            return result["skill"], result["reference"]
    return canonical_doc_path(relative), guidance_reference_path(relative)


def preview_doc(source: Path, *, keep_stub: bool = False) -> dict:
    relative = source.relative_to(ROOT).as_posix()
    skill, reference = bundle_paths(relative)
    return _document_plan(source, relative, skill, reference, keep_stub)


def _document_plan(source: Path, relative: str, skill: str, reference: str, keep_stub: bool) -> dict:
    current = source.read_text(encoding="utf-8")
    target = ROOT / reference
    preserved = target.read_text(encoding="utf-8") if STUB_MARKER in current and target.exists() else None
    result = NativeProbe.request("--completion-probe", "skill-bundle-render", {
        "mode": "preview", "root": str(ROOT), "source": relative,
        "text": current, "preserved": preserved, "keep_stub": keep_stub,
    })
    identity = {"source": relative, "skill": skill, "reference": reference}
    if _valid_plan(result, identity, current, preserved, keep_stub):
        return result
    original = current if preserved is None else preserved
    rendered = _render_reference(relative, skill, reference, original, keep_stub)
    return {
        **identity, "skill_text": rendered["skill"], "stub_text": rendered["stub"],
        "reference_text": _rewrite_links_reference(current, source, target) if preserved is None else None,
    }


def _valid_plan(plan: dict | None, identity: dict, current: str, preserved: str | None, keep_stub: bool) -> bool:
    if (type(plan) is not dict or plan.keys() != identity.keys() | {"skill_text", "stub_text", "reference_text"}
            or any(plan[key] != value for key, value in identity.items())):
        return False
    skill, stub, reference = plan["skill_text"], plan["stub_text"], plan["reference_text"]
    if (type(skill) is not str or type(stub) is not (str if keep_stub else type(None))
            or type(reference) is not (str if preserved is None else type(None))):
        return False
    # Reject unpaired JSON surrogates before opening any destination for writing.
    try:
        for text in (skill, stub, reference):
            if text is not None:
                text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    original = current if preserved is None else preserved
    heading = "# " + extract_title(original, Path(identity["source"]).stem) + "\n"
    if heading not in skill or (keep_stub and (STUB_MARKER not in stub or heading not in stub)):
        return False
    return preserved is not None or _preserves_body(current, reference)


def _preserves_body(current: str, rewritten: str) -> bool:
    """Only local Markdown destinations may change. Never resolve the same files twice."""
    if current == rewritten:
        return True
    start = cursor = 0
    for match in MARKDOWN_LINK_RE.finditer(current):
        prefix = current[start:match.start(2)]
        if not rewritten.startswith(prefix, cursor):
            return False
        cursor += len(prefix)
        end = rewritten.find(")", cursor)
        if end <= cursor:
            return False
        raw, changed = match[2], rewritten[cursor:end]
        if raw != changed:
            target, anchor = split_target(raw.strip())
            replacement, suffix = split_target(changed)
            if (suffix != anchor or replacement.startswith(("/", "<", "\\")) or replacement != replacement.strip()
                    or any(char in replacement for char in "\r\n\t\0")
                    or any(not path or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", path)
                           for path in (target, replacement))):
                return False
        start, cursor = match.end(), end + 1
    return current[start:] == rewritten[cursor:]


def migrate_doc(source: Path, *, keep_stub: bool = False) -> None:
    relative = source.relative_to(ROOT).as_posix()
    skill_relative = canonical_doc_path(relative)
    reference_relative = guidance_reference_path(relative)
    skill = ROOT / skill_relative
    reference = ROOT / reference_relative
    skill.parent.mkdir(parents=True, exist_ok=True)
    reference.parent.mkdir(parents=True, exist_ok=True)

    plan = _document_plan(source, relative, skill_relative, reference_relative, keep_stub)
    if plan["reference_text"] is not None:
        reference.write_text(plan["reference_text"], encoding="utf-8")
    skill.write_text(plan["skill_text"], encoding="utf-8")
    if keep_stub:
        source.write_text(plan["stub_text"], encoding="utf-8")
    else:
        source.unlink()


def _render_reference(relative, skill_relative, reference_relative, text, keep_stub):
    title = extract_title(text, Path(relative).stem)
    return {"skill": skill_text(skill_relative, title),
            "stub": stub_text(relative, skill_relative, reference_relative, title) if keep_stub else None}


def rewrite_links(text: str, old_path: Path, new_path: Path) -> str:
    result = NativeProbe.request("--completion-probe", "skill-bundle-links", {
        "root": str(ROOT), "old_path": str(old_path), "new_path": str(new_path), "text": text,
    })
    if result is not None and type(result.get("text")) is str:
        return result["text"]
    return _rewrite_links_reference(text, old_path, new_path)


def _rewrite_links_reference(text: str, old_path: Path, new_path: Path) -> str:
    old_parent = old_path.parent
    new_parent = new_path.parent

    def replace(match: re.Match[str]) -> str:
        prefix, raw_link, suffix = match.groups()
        link = raw_link.strip()
        target, rest = split_target(link)
        if not target or target.startswith("#") or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target):
            return match.group(0)
        target_path = (old_parent / target.strip("<>")).resolve()
        if not target_path.exists():
            return match.group(0)
        if target_path.is_file() and target_path.suffix == ".md":
            try:
                target_relative = target_path.relative_to(ROOT).as_posix()
            except ValueError:
                target_relative = ""
            if target_relative and is_migrated_source(target_relative):
                target_path = ROOT / guidance_reference_path(target_relative)
        rewritten = os.path.relpath(target_path, new_parent).replace(os.sep, "/")
        return f"{prefix}{rewritten}{rest}{suffix}"

    return MARKDOWN_LINK_RE.sub(replace, text)


def split_target(link: str) -> tuple[str, str]:
    if "#" in link:
        target, anchor = link.split("#", 1)
        return target, "#" + anchor
    return link, ""


def is_migrated_source(relative: str) -> bool:
    return canonical_doc_path(relative) != relative


def extract_title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback.replace("-", " ").title()


def skill_text(skill_relative: str, title: str) -> str:
    key = keyflow_id(skill_relative, "skill")
    return (
        f"---\n"
        f"keyflow_id: {key}\n"
        f"status: review\n"
        f"type: ai-generated\n"
        f"---\n\n"
        f"# {title}\n\n"
        "Use when the active route selects this skill or its topic applies.\n\n"
        "Read `references/current-guidance.md` for applicable decision rules, stop\n"
        "conditions and verification before acting. Open related cards only for\n"
        "in-scope work, starting with their `SKILL.md`. Use this canonical bundle,\n"
        "not legacy flat paths.\n\n"
        "When changing routing, confirm it selects this entrypoint. When changing\n"
        "guidance, validate the reference's links and frontmatter.\n"
    )


def stub_text(source_relative: str, skill_relative: str, reference_relative: str, title: str) -> str:
    key = keyflow_id(source_relative, "compat")
    source_parent = (ROOT / source_relative).parent
    skill_link = os.path.relpath(ROOT / skill_relative, source_parent).replace(os.sep, "/")
    reference_link = os.path.relpath(ROOT / reference_relative, source_parent).replace(os.sep, "/")
    return (
        f"---\n"
        f"keyflow_id: {key}\n"
        f"status: review\n"
        f"type: compatibility-entrypoint\n"
        f"moru_skill_bundle_stub: true\n"
        f"---\n\n"
        f"# {title}\n\n"
        f"This compatibility path has moved to the Moru Core skill-bundle layout.\n\n"
        f"## Read\n\n"
        f"- `{skill_link}` for the canonical lightweight entrypoint.\n"
        f"- `{reference_link}` for the full detailed guidance that previously lived here.\n\n"
        f"## Verification\n\n"
        f"Routes should load `{skill_relative}` instead of this compatibility stub.\n"
    )


def keyflow_id(source_relative: str, suffix: str) -> str:
    safe = re.sub(r"[^a-z0-9]+", "_", source_relative.lower()).strip("_")
    return f"sys_{safe}_{suffix}"


if __name__ == "__main__":
    raise SystemExit(main())
