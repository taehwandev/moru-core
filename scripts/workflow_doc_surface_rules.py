"""Helpers for workflow document surface rule matching."""

from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path
from typing import Any, Iterable
from support.native_probe_transport import NativeProbe

from workflow_common import ROOT, unique

# A Latin keyword glued to a Korean particle leaves `\b` nothing to find:
# in "jank\uB97C" Python sees `k` and `\uB97C` as two word characters, so a
# request pattern like `\b(jank|stutter)\b` silently misses the request.
# Splitting that one junction before matching repairs every such pattern at
# once; `workflow_request` normalizes concern hints with the same regex.
from workflow_request import _LATIN_HANGUL_JUNCTION


REQUEST_PATH_PATTERNS = (
    r"`([^`]+)`",
    r"(?:^|\s)((?:~/|\.{1,2}/|/)[^\s`'\",)]+)",
    r"\b([A-Za-z0-9_./-]+\.(?:py|md|json|ya?ml|toml|js|jsx|ts|tsx|go|rs|java|kt|swift|sh))(?::\d+)?\b",
)


def extract_request_surface_paths(text: str) -> list[str]:
    """Extract path-like references from a user request."""
    if not text:
        return []
    paths: list[str] = []
    for pattern in REQUEST_PATH_PATTERNS:
        for match in re.finditer(pattern, text):
            path = normalize_path(match.group(1))
            if path:
                paths.append(path)
    return unique(paths)


def git_status_surface_paths(output: str) -> list[str]:
    """Parse path names from `git status --short --untracked-files=all`."""
    paths: list[str] = []
    for raw_line in output.splitlines():
        line = raw_line.strip("\n")
        if not line or len(line) < 4:
            continue
        payload = line[3:].strip()
        candidates = payload.split(" -> ") if " -> " in payload else [payload]
        for candidate in candidates:
            path = normalize_path(candidate.strip('"'))
            if path:
                paths.append(path)
    return unique(paths)


def rule_list(rules: dict[str, Any], key: str) -> list[dict[str, Any]]:
    value = rules.get(key)
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if isinstance(item, str) and item.strip()]


def surface_rule_doc_refs(rules: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Return all document references and invalid doc-set references."""
    docs: list[str] = []
    doc_sets = _doc_sets(rules)
    references: list[tuple[Any, str]] = []
    # Every defined set is already included before individual rule documents.
    for items in doc_sets.values():
        docs.extend(items)
    for key in ("request_intents", "path_surfaces", "project_signals"):
        for rule in rule_list(rules, key):
            docs.extend(string_list(rule.get("docs")))
            label = rule.get("name") or key
            references.extend((label, name) for name in string_list(rule.get("doc_sets")))
    unknown = _unknown_doc_sets(doc_sets, references)
    invalid_refs = [
        f"{references[i][0]} references unknown doc_set `{references[i][1]}`"
        for i in unknown
    ]
    return unique(docs), invalid_refs


def _unknown_doc_sets(doc_sets, references):
    names = [name for _, name in references]
    if not NativeProbe.suppressed() and names and len(names) <= 2048 and len(doc_sets) <= 1024:
        reply = NativeProbe.request("--workflow-query-probe", "surface-doc-set-refs", {
            "defined": list(doc_sets), "references": names,
        })
        if reply is not None and set(reply) == {"unknown"}:
            indices = reply["unknown"]
            if (
                isinstance(indices, list)
                and all(type(i) is int and 0 <= i < len(names) for i in indices)
                and indices == sorted(set(indices))
            ):
                return indices
    return [i for i, name in enumerate(names) if name not in doc_sets]


def rule_docs(rules: dict[str, Any], rule: dict[str, Any]) -> list[str]:
    docs: list[str] = []
    doc_sets = _doc_sets(rules)
    for name in string_list(rule.get("doc_sets")):
        docs.extend(doc_sets.get(name, []))
    docs.extend(string_list(rule.get("docs")))
    return unique(docs)


def rule_matches_command(rule: dict[str, Any], command: str) -> bool:
    commands = string_list(rule.get("commands"))
    return not commands or command in set(commands)


def rule_matches_platform(rule: dict[str, Any], platform: str | None) -> bool:
    # Fills only the gap where no platform is known yet (a new workspace);
    # a resolved platform keeps its own routing.
    if rule.get("platform_unresolved_only"):
        return platform is None
    platforms = string_list(rule.get("platforms"))
    return not platforms or bool(platform and platform in set(platforms))


def rule_matches_request(rule: dict[str, Any], request_text: str) -> bool:
    any_patterns = string_list(rule.get("request_any"))
    all_groups = _pattern_groups(rule.get("request_all"))
    if not any_patterns and not all_groups:
        return True
    if not request_text:
        return False
    if any_patterns and not any(request_pattern_matches(pattern, request_text) for pattern in any_patterns):
        return False
    return all(any(request_pattern_matches(pattern, request_text) for pattern in group) for group in all_groups)


def path_matches(path: str, patterns: Iterable[str]) -> bool:
    normalized = normalize_path(path)
    for pattern in patterns:
        if fnmatch.fnmatch(normalized, pattern) or Path(normalized).match(pattern):
            return True
    return False


PROJECT_SIGNAL_SKIP_DIRS = frozenset({
    ".git", ".moru", "node_modules", "dist", "build", ".next", "vendor", "coverage",
})
PROJECT_SIGNAL_MAX_FILES = 80
PROJECT_SIGNAL_MAX_DEPTH = 4
PROJECT_SIGNAL_MAX_BYTES = 262144


def project_signal_files(project_root: Path | None, rule: dict[str, Any]) -> list[str]:
    """Return project files whose bytes carry this rule's signal.

    A follow-up request names the change, not the technology: "the rocket is no
    longer centered" never says 3D. The project already shows it. The scan stays
    inside the target repo, skips build output and dependencies, and is bounded
    in depth, file count and bytes, so a large tree costs a fixed amount. A
    nested repository (a git submodule or a checked-out clone, marked by its own
    `.git`) is another project, so files vendored through it are not evidence.
    """
    patterns = string_list(rule.get("files"))
    signals = string_list(rule.get("content_any"))
    if project_root is None or not patterns or not signals:
        return []
    try:
        root = project_root.resolve()
    except (OSError, RuntimeError):
        return []
    native = _native_project_signal_candidates(root, patterns)
    candidates = _project_signal_candidates(root, patterns) if native is None else native
    found: list[str] = []
    for relative in candidates:
        path = root / relative
        try:
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                continue
            with path.open("rb") as stream:
                raw = stream.read(PROJECT_SIGNAL_MAX_BYTES)
            source = raw.decode("utf-8", errors="ignore")
        except (OSError, RuntimeError):
            continue
        if any(re.search(signal, source) for signal in signals):
            found.append(relative.as_posix())
    return found


def _native_project_signal_candidates(root: Path, patterns: list[str]) -> list[Path] | None:
    reply = NativeProbe.request("--workflow-query-probe", "project-signal-candidates", {
        "root": str(root),
        "patterns": patterns,
        "skip_dirs": sorted(PROJECT_SIGNAL_SKIP_DIRS),
        "max_depth": PROJECT_SIGNAL_MAX_DEPTH,
        "max_files": PROJECT_SIGNAL_MAX_FILES,
    })
    if reply is None or set(reply) != {"paths"}:
        return None
    rows = reply["paths"]
    if type(rows) is not list or len(rows) > PROJECT_SIGNAL_MAX_FILES:
        return None
    paths: list[Path] = []
    for row in rows:
        if type(row) is not str or not row or "\0" in row:
            return None
        path = Path(row)
        if (path.is_absolute() or path.as_posix() != row or ".." in path.parts
                or not 1 <= len(path.parts) <= PROJECT_SIGNAL_MAX_DEPTH + 1):
            return None
        paths.append(path)
    return paths if len(set(paths)) == len(paths) else None


def _project_signal_candidates(root: Path, patterns: list[str]) -> Iterable[Path]:
    seen = 0
    for current, dirs, names in os.walk(root):
        depth = len(Path(current).relative_to(root).parts)
        dirs[:] = sorted(d for d in dirs if d not in PROJECT_SIGNAL_SKIP_DIRS and not d.startswith(".")
                         and not os.path.lexists(os.path.join(current, d, ".git")))
        if depth >= PROJECT_SIGNAL_MAX_DEPTH:
            dirs[:] = []
        for name in sorted(names):
            if not any(fnmatch.fnmatch(name, pattern) for pattern in patterns):
                continue
            seen += 1
            if seen > PROJECT_SIGNAL_MAX_FILES:
                return
            yield (Path(current) / name).relative_to(root)


def normalize_path(path: str) -> str:
    normalized = path.strip().strip("'\"`.,;:!?)]}")
    normalized = re.sub(r":\d+(?:-\d+)?$", "", normalized)
    if not normalized or "://" in normalized:
        return ""
    if normalized.startswith("./"):
        normalized = normalized[2:]
    if normalized.startswith(ROOT.as_posix() + "/"):
        normalized = normalized[len(ROOT.as_posix()) + 1 :]
    return normalized


def _doc_sets(rules: dict[str, Any]) -> dict[str, list[str]]:
    raw_sets = rules.get("doc_sets")
    if not isinstance(raw_sets, dict):
        return {}
    return {
        str(name): string_list(value)
        for name, value in raw_sets.items()
        if isinstance(name, str)
    }


def _pattern_groups(value: Any) -> list[list[str]]:
    if not isinstance(value, list):
        return []
    groups: list[list[str]] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            groups.append([item])
        elif isinstance(item, list):
            group = [str(pattern) for pattern in item if isinstance(pattern, str) and pattern.strip()]
            if group:
                groups.append(group)
    return groups


def request_pattern_matches(pattern: str, text: str) -> bool:
    normalized = _LATIN_HANGUL_JUNCTION.sub(" ", text)
    return re.search(pattern, normalized, re.IGNORECASE) is not None


def _selection_inputs(matches):
    return [{
        "name": match["name"], "intent": match["type"] == "request_intent",
        "owner": match["type"] == "path_surface" and bool(match.get("paths")),
        "explicit": match.get("required_priority", 0) > 0, "reference": bool(match.get("reference_only")),
        "clauses": match.get("request_clauses", []), "narrows": match.get("narrows", []),
    } for match in matches]


def _apply_selection(matches, rows, inputs):
    if type(rows) is not list or len(rows) != len(matches):
        return
    eligible = {"verified_owner_path", "explicit_required_priority", "independent_change",
                "request_intent_without_resolved_owner"}
    has_owner = any(row["owner"] and not row["reference"] for row in inputs)
    intents = {}
    for i, source in enumerate(inputs):
        if source["intent"]:
            intents.setdefault(source["name"], []).append(i)
    narrowed, separate = set(), set()
    for source in inputs:
        clauses = set(source["clauses"])
        siblings = set(source["narrows"])
        others = {i for name in siblings for i in intents.get(name, ())
                  if not clauses.issuperset(inputs[i]["clauses"])}
        if others:
            separate.update(others)
        else:
            narrowed.update(siblings)
    for i, (row, source) in enumerate(zip(rows, inputs)):
        if (type(row) is not list or len(row) != 3 or type(row[0]) is not int or row[0] != i
                or type(row[1]) is not str or type(row[2]) is not bool):
            return
        _, reason, independent = row
        if independent != (i in separate):
            return
        expected = (
            "reference_only_surface" if source["reference"] else
            "narrowed_by_a_more_specific_rule" if source["name"] in narrowed else
            "verified_owner_path" if source["owner"] else
            "explicit_required_priority" if source["explicit"] else
            "independent_change" if independent else
            "request_intent_without_resolved_owner" if source["intent"] and not has_owner else
            "keyword_candidate_without_owner_evidence"
        )
        if reason != expected:
            return
    for match, (_, reason, independent) in zip(matches, rows):
        if independent:
            match["independent_change"] = True
        match["selection_reason"] = reason
        match["required_eligible"] = reason in eligible
