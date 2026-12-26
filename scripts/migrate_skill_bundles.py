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
import sys
from pathlib import Path
from typing import Any

from support.native_probe_transport import NativeProbe
from workflow_skill_paths import canonical_doc_path, guidance_reference_path


ROOT = Path(__file__).resolve().parents[1]
MARKDOWN_LINK_RE = re.compile(r"(\[[^\]]+\]\()([^)]+)(\))")
STUB_MARKER = "moru_skill_bundle_stub: true"
_CLI_FLAGS = ("--help", "--keep-stubs", "--dry-run")


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_skill_bundle_policy(operation: str, payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    if not NativeProbe.available():
        return fallback
    try:
        json.dumps(payload, allow_nan=False)
    except (TypeError, ValueError):
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _cli_reply(status: str, *, keep_stubs: bool = False, dry_run: bool = False, exit_code: int = 0,
               error_kind: str | None = None, error_detail: str | None = None) -> dict[str, Any]:
    mode = None if status != "ok" else ("dry_run" if dry_run else ("keep_stubs" if keep_stubs else "remove_sources"))
    return {"status": status, "keep_stubs": keep_stubs, "dry_run": dry_run, "mode": mode,
            "exit_code": exit_code, "error_kind": error_kind, "error_detail": error_detail}


def _parse_cli_args_python(argv: list[str]) -> dict[str, Any] | None:
    keep_stubs = dry_run = after_dd = False
    extras: list[str] = []
    for tok in argv:
        if after_dd:
            extras.append(tok)
            continue
        if tok == "--":
            after_dd = True
            continue
        if tok == "-h":
            return _cli_reply("help")
        if tok.startswith("-h"):
            return None
        name, has_eq, _ = tok.partition("=")
        if len(name) >= 3 and name.startswith("--"):
            matches = [name] if name in _CLI_FLAGS else [f for f in _CLI_FLAGS if f.startswith(name)]
        else:
            matches = []
        if len(matches) > 1:
            return _cli_reply("error", exit_code=2, error_kind="ambiguous_option", error_detail=name)
        if not matches:
            extras.append(tok)
            continue
        matched = matches[0]
        if matched == "--help":
            return _cli_reply("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help") if has_eq else _cli_reply("help")
        if has_eq:
            return _cli_reply("error", exit_code=2, error_kind="ignored_argument", error_detail=matched)
        if matched == "--keep-stubs":
            keep_stubs = True
        else:
            dry_run = True
    if extras:
        return _cli_reply("error", exit_code=2, error_kind="unrecognized_arguments", error_detail=" ".join(extras))
    return _cli_reply("ok", keep_stubs=keep_stubs, dry_run=dry_run)


def _parse_cli_args(argv: list[str]) -> dict[str, Any] | None:
    fallback = _parse_cli_args_python(argv)
    return None if fallback is None else _exact_skill_bundle_policy("skill-bundle-cli-parse", {"argv": list(argv)}, fallback)


def _validate_plan_policy_python(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    if mode == "source_paths":
        rejected: list[str] = []
        for item in payload["sources"]:
            if not isinstance(item, str):
                rejected.append("<non-string>")
                continue
            ok = (item.endswith(".md") and not any(ord(c) < 32 or ord(c) == 127 for c in item)
                  and all(part not in ("", ".", "..", "skills") for part in item.split("/"))
                  and is_migrated_source(item) and Path(item).stem != "")
            if not ok:
                rejected.append(item)
        return {"valid": not rejected, "rejected": rejected}
    if mode == "plan":
        plan = payload.get("plan")
        identity, current, preserved, keep_stub = payload["identity"], payload["current"], payload.get("preserved"), payload["keep_stub"]
        if type(plan) is not dict:
            return {"valid": False, "reason": "not_a_dict"}
        if plan.keys() != identity.keys() | {"skill_text", "stub_text", "reference_text"}:
            return {"valid": False, "reason": "missing_or_extra_keys"}
        if any(plan[k] != v for k, v in identity.items()):
            return {"valid": False, "reason": "identity_mismatch"}
        skill_t, stub_t, ref_t = plan["skill_text"], plan["stub_text"], plan["reference_text"]
        if (type(skill_t) is not str or type(stub_t) is not (str if keep_stub else type(None))
                or type(ref_t) is not (str if preserved is None else type(None))):
            return {"valid": False, "reason": "invalid_text_types"}
        original = current if preserved is None else preserved
        heading = "# " + extract_title(original, Path(identity["source"]).stem) + "\n"
        if heading not in skill_t:
            return {"valid": False, "reason": "missing_skill_heading"}
        if keep_stub:
            if STUB_MARKER not in stub_t:
                return {"valid": False, "reason": "missing_stub_marker"}
            if heading not in stub_t:
                return {"valid": False, "reason": "missing_stub_heading"}
        if preserved is None and not _preserves_body(current, ref_t):
            return {"valid": False, "reason": "body_not_preserved"}
        return {"valid": True, "reason": None}
    if mode == "frontmatter_check":
        rel, is_stub, text = payload["relative_path"], bool(payload["is_stub"]), payload["text"]
        expected_key = keyflow_id(rel, "compat" if is_stub else "skill")
        lines = text.splitlines()
        issues: list[str] = []
        found_key: str | None = None
        has_marker = False
        if not lines or lines[0] != "---":
            issues.append("missing_frontmatter_open")
        elif "---" not in lines[1:]:
            issues.append("missing_frontmatter_close")
        else:
            end = lines[1:].index("---") + 1
            for line in lines[1:end]:
                if line.startswith("keyflow_id:"):
                    found_key = line.split(":", 1)[1].strip()
                if line.strip() == STUB_MARKER:
                    has_marker = True
            if found_key != expected_key:
                issues.append("keyflow_id_mismatch")
            if is_stub and not has_marker:
                issues.append("missing_stub_marker")
            if not is_stub and has_marker:
                issues.append("unexpected_stub_marker")
        return {"valid": not issues, "expected_keyflow_id": expected_key, "found_keyflow_id": found_key,
                "has_stub_marker": has_marker, "issues": issues}
    raise ValueError(f"unsupported validate-plan mode: {mode}")


def _validate_plan_policy(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    return _exact_skill_bundle_policy("skill-bundle-validate-plan", {"mode": mode, **payload},
                                      _validate_plan_policy_python(mode, payload))


def _evaluate_report_policy_python(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    if mode == "write_order":
        ops = []
        if payload["has_reference_text"]:
            ops.append({"action": "write", "path": payload["reference"]})
        ops.append({"action": "write", "path": payload["skill"]})
        ops.append({"action": "write" if payload["keep_stub"] else "unlink", "path": payload["source"]})
        return {"operations": ops}
    if mode == "summary":
        migrated, keep_stubs = int(payload["migrated"]), bool(payload["keep_stubs"])
        mode_text = "kept temporary stubs" if keep_stubs else "removed flat sources"
        return {"migrated": migrated, "keep_stubs": keep_stubs, "mode_text": mode_text,
                "summary_line": f"migrated {migrated} flat guidance docs into skill bundles; {mode_text}"}
    raise ValueError(f"unsupported report mode: {mode}")


def _evaluate_report_policy(mode: str, payload: dict[str, Any]) -> dict[str, Any]:
    return _exact_skill_bundle_policy("skill-bundle-report-policy", {"mode": mode, **payload},
                                      _evaluate_report_policy_python(mode, payload))


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parsed = _parse_cli_args(raw_argv) if not any(tok.startswith("--d") for tok in raw_argv) else None
    if parsed is not None and parsed["status"] == "ok":
        args = argparse.Namespace(keep_stubs=parsed["keep_stubs"], dry_run=parsed["dry_run"])
    else:
        args = parse_args(argv)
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
    print(_evaluate_report_policy("summary", {"migrated": migrated, "keep_stubs": args.keep_stubs})["summary_line"])
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--keep-stubs",
        action="store_true",
        help="keep temporary flat compatibility stubs instead of deleting migrated source files",
    )
    parser.add_argument("--dry-run", action="store_true", help="print one JSON plan per source without writing files")
    return parser.parse_args(argv)


def source_docs() -> list[Path]:
    result = NativeProbe.request("--completion-probe", "skill-bundle-sources", {"root": str(ROOT)})
    if result is not None and type(result.get("sources")) is list:
        sources = result["sources"]
        valid = all(
            type(name) is str and name.endswith(".md") and "\0" not in name
            and all(part not in ("", ".", "..", "skills") for part in name.split("/"))
            and is_migrated_source(name) for name in sources
        )
        verdict = _exact_skill_bundle_policy(
            "skill-bundle-manifest", {"sources": sources}, {"valid": valid},
        )
        if verdict["valid"]:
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


def _link_candidates(text: str) -> dict[str, list[str] | None]:
    candidates = {}
    for match in MARKDOWN_LINK_RE.finditer(text):
        raw = match[2]
        if raw in candidates:
            continue
        target, rest = split_target(raw.strip())
        local = target and not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target)
        candidates[raw] = [target, rest] if local else None
    # Avoid another probe for a single destination or an oversized batch.
    if len(candidates) > 4096 or sum(value is not None for value in candidates.values()) < 2:
        return candidates
    expected = {"candidates": list(candidates.values())}
    try:
        result = _exact_skill_bundle_policy(
            "skill-bundle-candidates", {"links": list(candidates)}, expected)
    except (OSError, ValueError, RuntimeError):
        return candidates
    return candidates if result is expected else dict(zip(candidates, result["candidates"]))


def _rewrite_links_reference(text: str, old_path: Path, new_path: Path) -> str:
    old_parent = old_path.parent
    new_parent = new_path.parent
    candidates = _link_candidates(text)

    def replace(match: re.Match[str]) -> str:
        prefix, raw_link, suffix = match.groups()
        candidate = candidates[raw_link]
        if candidate is None:
            return match.group(0)
        target, rest = candidate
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
