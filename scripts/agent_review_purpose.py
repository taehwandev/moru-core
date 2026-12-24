"""Purpose-based file and package checks for the Moru Core review hook."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Literal

from support.native_probe_transport import NativeProbe


PathPredicate = Callable[[Path, Path], bool]
TestPredicate = Callable[[Path], bool]
CommandRunner = Callable[[list[str], Path], dict[str, Any]]

PYTHON_TOP_LEVEL_TYPE_RE = re.compile(r"^class\s+([A-Za-z_]\w*)\b")
INLINE_ATTRIBUTE_PREFIX = r"@[A-Za-z_][A-Za-z0-9_.]*(?:\([^)]*\))?\s+"
BRACE_TOP_LEVEL_TYPE_RE = re.compile(
    r"^\s*"
    rf"(?:(?:{INLINE_ATTRIBUTE_PREFIX}|export\s+default\s+|export\s+|public\s+|package\s+|"
    r"private\s+|fileprivate\s+|protected\s+|internal\s+|open\s+|final\s+|sealed\s+|"
    r"abstract\s+|data\s+|value\s+|inline\s+|indirect\s+|nonisolated(?:\([^)]*\))?\s+|"
    r"distributed\s+|static\s+|readonly\s+|expect\s+|actual\s+|pub\s+|"
    r"pub\((?:crate|self|super|in\s+[A-Za-z_][A-Za-z0-9_:]*)\)\s+)*)"
    r"(?:(?:enum\s+class|annotation\s+class|sealed\s+class|sealed\s+interface|data\s+class|"
    r"value\s+class)\s+|"
    r"(?P<kind>class|interface|enum|struct|record|object|protocol|actor|typealias|type|trait)\s+)"
    r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)\b"
)
GO_TOP_LEVEL_TYPE_RE = re.compile(r"^\s*type\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s+(?P<kind>struct|interface)\b")
TS_TYPE_ALIAS_RE = re.compile(r"^\s*(?:export\s+)?type\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*=")
TS_EXPORTED_VALUE_RE = re.compile(
    r"^\s*export\s+(?P<kind>const|let|var)\s+(?P<name>[A-Za-z_]\w*)\b"
)
BRACE_TOP_LEVEL_FUNCTION_RE = re.compile(
    r"^\s*"
    rf"(?:(?:{INLINE_ATTRIBUTE_PREFIX}|export\s+default\s+|export\s+|public\s+|package\s+|"
    r"private\s+|fileprivate\s+|protected\s+|internal\s+|open\s+|final\s+|"
    r"nonisolated(?:\([^)]*\))?\s+|static\s+|pub\s+|"
    r"pub\((?:crate|self|super|in\s+[A-Za-z_][A-Za-z0-9_:]*)\)\s+)*)"
    r"(?:async\s+)?(?P<kind>function|func|fun|fn)\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\b"
)
KOTLIN_TOP_LEVEL_FUNCTION_RE = re.compile(
    r"^\s*"
    rf"(?:(?:{INLINE_ATTRIBUTE_PREFIX}|public\s+|private\s+|protected\s+|internal\s+|open\s+|final\s+|"
    r"expect\s+|actual\s+|inline\s+|tailrec\s+|operator\s+|infix\s+|external\s+|suspend\s+)*)"
    r"(?P<kind>fun)\s+(?:<[^>]+>\s*)?"
    r"(?:(?P<receiver>(?:[A-Za-z_][A-Za-z0-9_?.<>]*\.)+))?"
    r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)\b"
)
BRACE_TOP_LEVEL_CONST_FUNCTION_RE = re.compile(
    r"^\s*(?:export\s+)?(?:const|let|var)\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*="
    r"\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_][A-Za-z0-9_]*)\s*=>"
)
NATIVE_DECLARATION_SUFFIXES = {
    ".py", ".go", ".kt", ".kts", ".rs", ".swift", ".dart", ".java", ".cs", ".mjs", ".cjs",
}
TYPE_OWNER_KINDS = {"actor", "class", "enum", "interface", "object", "protocol", "record", "struct", "trait", "type", "typealias"}
MAX_TOP_LEVEL_OWNERS = 4
MAX_PUBLIC_TOP_LEVEL_OWNERS = 1
GENERIC_PACKAGE_PARTS = {"common", "commons", "helper", "helpers", "lib", "manager", "managers", "misc", "service", "services", "shared", "util", "utils"}
MIXED_ROLE_BLOCKS = (
    ("ui", "data"),
    ("ui", "domain"),
    ("ui", "platform"),
    ("state", "data"),
    ("state", "platform"),
    ("contract", "impl"),
    ("testing", "impl"),
)
ROLE_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("state", ("viewmodel", "state", "uistate", "store", "reducer", "action", "effect", "presenter", "controller")),
    ("ui", ("screen", "view", "component", "widget", "page", "fragment", "activity", "cell", "row", "panel", "dialog", "sheet")),
    ("data", ("repository", "repo", "client", "datasource", "dao", "mapper", "serializer", "parser", "dto", "response", "request")),
    ("domain", ("usecase", "interactor", "policy", "rule", "entity", "aggregate", "valueobject", "domain")),
    ("platform", ("adapter", "bridge", "provider", "driver", "launcher", "notification", "webview", "intent", "filesystem", "keychain")),
    ("contract", ("contract", "api", "port", "protocol", "interface", "event", "command", "route", "spec")),
    ("testing", ("fixture", "fake", "spy", "mock", "stub", "assertion", "assertions", "subject", "matcher")),
    ("impl", ("impl", "implementation", "service", "manager", "handler", "worker", "job")),
)
FUNCTION_ROLE_EXCLUDED_PATTERNS = {"request", "response"}


def purpose_failures(
    project: Path,
    paths: list[Path],
    path_metadata: dict[str, dict[str, Any]],
    review_source_path: PathPredicate,
    test_exempt_path: TestPredicate,
    run_command: CommandRunner | None = None,
    *,
    package_findings: list[str] | None = None,
    owner_findings: list[str] | None = None,
) -> list[str]:
    failures = list(owner_findings or [])
    if owner_findings is None:
        batch: list[tuple[Path, list[dict[str, Any]], list[dict[str, Any]]]] = []
        for path in paths:
            if test_exempt_path(path):
                continue
            try:
                lines = (project / path).read_text(encoding="utf-8").splitlines()
            except UnicodeDecodeError:
                continue
            batch.append((
                path,
                top_level_type_declarations(path, lines),
                previous_top_level_type_declarations(project, path, path_metadata, run_command),
            ))
        if batch:
            native = _native_owner_findings_batch(
                [_owner_review_input(p, cur, prev) for p, cur, prev in batch],
                public_limit=MAX_PUBLIC_TOP_LEVEL_OWNERS,
                visible_limit=MAX_TOP_LEVEL_OWNERS,
            )
            if native is not None:
                failures.extend(native)
            else:
                for path, cur, prev in batch:
                    failures.extend(top_level_declaration_failures(path, cur, prev))
    if package_findings is None:
        package_findings = package_role_failures(project, paths, path_metadata, review_source_path, test_exempt_path)
    failures.extend(package_findings)
    return failures


def previous_top_level_type_declarations(
    project: Path,
    path: Path,
    path_metadata: dict[str, dict[str, Any]],
    run_command: CommandRunner | None,
    *,
    baseline_text: str | Literal[False] | None = None,
) -> list[dict[str, Any]]:
    metadata = path_metadata.get(str(path), {})
    if run_command is None or metadata.get("status") == "A" or baseline_text is False:
        return []
    if baseline_text is not None:
        return top_level_type_declarations(path, baseline_text.splitlines())

    previous_path = _owner_baseline_path(path, metadata)
    previous = run_command(["git", "show", f"HEAD:{previous_path}"], project)
    if previous["returncode"] != 0:
        return []

    return top_level_type_declarations(path, previous["stdout"].splitlines())


def _owner_baseline_path(path: Path, metadata: dict[str, Any]) -> str:
    return str(metadata.get("previous_path") or path.as_posix())


def native_review_baselines(
    project: Path, revision: str, paths: list[Path], path_metadata: dict[str, dict[str, Any]],
) -> dict[Path, str | Literal[False]]:
    existing = [path for path in paths if path_metadata.get(str(path), {}).get("status") != "A"]
    if not existing:
        return {}
    result = NativeProbe.request("--completion-probe", "structure-review-baseline", {
        "project": str(project.resolve()), "revision": revision,
        "paths": [_owner_baseline_path(path, path_metadata.get(str(path), {})) for path in existing],
    })
    rows = result.get("rows") if result is not None else None
    if not isinstance(rows, list) or len(rows) != len(existing):
        return {}
    # False is a confirmed missing object; an absent key requires the reference runner.
    return {path: text for path, text in zip(existing, rows) if isinstance(text, str) or text is False}


def _declaration_options() -> dict[str, Any]:
    return {
        "mode": "declarations", "unicode": unicodedata.unidata_version, "rules": ROLE_PATTERNS,
        "function_excluded": sorted(FUNCTION_ROLE_EXCLUDED_PATTERNS),
    }


def _native_declaration_scan(suffix: str, lines: list[str]) -> dict[str, Any] | None:
    return NativeProbe.request("--completion-probe", "structure-declaration-records", {
        **_declaration_options(), "suffix": suffix, "lines": lines,
    })


def _declaration_batch(
    sources: Iterable[tuple[Path, list[str], str | Literal[False] | None]],
) -> dict[tuple[Path, bool], list[dict[str, Any]]]:
    """Scan available versions together. Missing keys retain the single-source route."""
    files = {}
    for path, lines, baseline in sources:
        suffix = path.suffix.lower()
        suffix = {".jsx": ".js", ".tsx": ".ts"}.get(suffix, suffix)
        if suffix not in NATIVE_DECLARATION_SUFFIXES and suffix not in {".js", ".ts"}:
            continue
        files[path, False] = {"suffix": suffix, "lines": lines}
        if isinstance(baseline, str):
            files[path, True] = {"suffix": suffix, "lines": baseline.splitlines()}
    if len(files) < 2:
        return {}
    reply = NativeProbe.request("--completion-probe", "structure-declaration-batch", {
        **_declaration_options(), "files": list(files.values()), "compact_typescript": True,
    })
    rows = reply.get("rows") if isinstance(reply, dict) else None
    if not isinstance(rows, list) or len(rows) != len(files):
        return {}
    scanned = {}
    for (key, file), row in zip(files.items(), rows):
        if not isinstance(row, dict):
            continue
        typescript = file["suffix"] == ".ts"
        line_count = len(file["lines"])
        compact = "line_count" in row
        if compact:
            # Masking keeps newlines. splitlines can drop the final empty
            # line when a trailing comment or string was removed.
            count = row["line_count"]
            if (not typescript or "lines" in row or type(count) is not int
                    or not max(0, line_count - 1) <= count <= line_count):
                continue
            line_count = count
        elif typescript:
            lines = row.get("lines")
            if (not isinstance(lines, list) or len(lines) > line_count
                    or not all(isinstance(line, str) for line in lines)):
                continue
            line_count = len(lines)
        records = _native_declaration_records(row, line_count)
        if records is None:
            continue
        if typescript and (compact or records) and not _store_typescript_references(row, records):
            continue
        scanned[key] = records
    return scanned


def _javascript_scan(lines: list[str], *, typescript: bool) -> tuple[list[str], list[dict[str, Any]] | None]:
    native = _native_declaration_scan(".ts" if typescript else ".js", lines)
    if typescript:
        masked = native.get("lines") if native is not None else None
        if not isinstance(masked, list) or not all(isinstance(line, str) for line in masked):
            return _python_typescript_lines(lines), None
        lines = masked
    records = _native_declaration_records(native, len(lines))
    if typescript and records and not _store_typescript_references(native, records):
        _attach_typescript_references(lines, records)
    return lines, records


def _native_declaration_records(native: dict[str, Any] | None, line_count: int) -> list[dict[str, Any]] | None:
    records = native.get("records") if native is not None else None
    if not isinstance(records, list):
        return None
    owners = []
    last = 0
    for record in records:
        if not isinstance(record, dict) or set(record) != {
            "kind", "name", "line", "receiver", "role", "private", "internal", "exported", "owner", "source",
        }:
            return None
        line = record["line"]
        role = record["role"]
        if (type(line) is not int or not last < line <= line_count
                or not all(isinstance(record[key], str) for key in ("kind", "name", "source"))
                or not all(type(record[key]) is bool for key in ("private", "internal", "exported", "owner"))
                or record["receiver"] is not None and not isinstance(record["receiver"], str)
                or role is not None and role is not False and not isinstance(role, str)):
            return None
        last = line
        if role is False:
            record["role"] = role_for_declaration(record["kind"], record["name"])
            record["owner"] = record["owner"] or record["role"] is not None
        if record["owner"]:
            owners.append(record)
    return owners


def _python_typescript_lines(lines: list[str]) -> list[str]:
    # Mask assignment/arrow regex literals before their quotes can be mistaken for strings.
    # Preserve line numbers for diagnostics while ignoring prose and literals.
    source = re.sub(
        r"(?<=[=>])[ \t]*/(?![/*])(?:\\.|[^/\\\n])+/[a-z]*"
        r"|//[^\n]*|/\*[\s\S]*?\*/|'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|`(?:\\.|[^`\\])*`",
        lambda match: "\n" * match.group().count("\n"),
        "\n".join(lines),
    )
    return source.splitlines()


def top_level_type_declarations(path: Path, lines: list[str]) -> list[dict[str, Any]]:
    declarations: list[dict[str, Any]] = []
    suffix = path.suffix.lower()
    if suffix in NATIVE_DECLARATION_SUFFIXES:
        native = _native_declaration_records(_native_declaration_scan(suffix, lines), len(lines))
        if native is not None:
            return native
    is_typescript = suffix in {".ts", ".tsx"}
    if is_typescript or suffix in {".js", ".jsx"}:
        lines, native = _javascript_scan(lines, typescript=is_typescript)
        if native is not None:
            return native
    brace_depth = 0
    matches = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if suffix == ".py":
            if line == line.lstrip(" "):
                match = PYTHON_TOP_LEVEL_TYPE_RE.match(line)
            else:
                match = None
        elif brace_depth == 0 and stripped and not stripped.startswith(("//", "/*", "*")):
            match = (
                BRACE_TOP_LEVEL_TYPE_RE.match(line)
                or GO_TOP_LEVEL_TYPE_RE.match(line)
                or TS_TYPE_ALIAS_RE.match(line)
                or (TS_EXPORTED_VALUE_RE.match(line) if is_typescript else None)
                or (
                    KOTLIN_TOP_LEVEL_FUNCTION_RE.match(line)
                    if path.suffix.lower() in {".kt", ".kts"}
                    else None
                )
                or BRACE_TOP_LEVEL_FUNCTION_RE.match(line)
                or BRACE_TOP_LEVEL_CONST_FUNCTION_RE.match(line)
            )
        else:
            match = None
        if match:
            matches.append((index, match, match_kind(match), match_name(match)))
        brace_depth = max(0, brace_depth + line.count("{") - line.count("}"))
    roles = _native_declaration_roles([(kind, name) for _, _, kind, name in matches])
    for index, match, kind, name in matches:
        line = lines[index]
        declaration = type_declaration(
            kind, name, line, index,
            receiver=match_receiver(match),
            default_public=default_public_top_level(path),
            is_swift=suffix == ".swift",
            modifiers=declaration_modifiers(match, line),
            roles=roles,
        )
        if suffix == ".rs":
            # Rust items are private unless their own declaration has pub;
            # a public field on the same line does not export its struct.
            exported = bool(re.match(r"^\s*pub(?:\([^)]*\))?\s", line))
            declaration.update(private=not exported, exported=exported)
        if declaration["owner"]:
            declarations.append(declaration)
    if is_typescript and declarations:
        _attach_typescript_references(lines, declarations)
    return declarations


def _attach_typescript_references(lines: list[str], declarations: list[dict[str, Any]]) -> None:
    native = NativeProbe.request("--completion-probe", "structure-ts-text", {
        "mode": "references", "lines": lines, "unicode": unicodedata.unidata_version,
        "owners": [[row["line"], row["name"]] for row in declarations],
    })
    if _store_typescript_references(native, declarations):
        return
    for index, declaration in enumerate(declarations):
        end = declarations[index + 1]["line"] - 1 if index + 1 < len(declarations) else len(lines)
        declaration["references"] = set(re.findall(
            r"\b[A-Za-z_]\w*\b", "\n".join(lines[declaration["line"] - 1:end]),
        )) - {declaration["name"]}


def _store_typescript_references(native: dict[str, Any] | None, declarations: list[dict[str, Any]]) -> bool:
    references = native.get("references") if native is not None else None
    if not (isinstance(references, list) and len(references) == len(declarations) and all(
        isinstance(names, list) and all(isinstance(name, str) for name in names)
        for names in references
    )):
        return False
    for declaration, names in zip(declarations, references):
        declaration["references"] = set(names)
    return True


def match_kind(match: re.Match[str]) -> str:
    return match.groupdict().get("kind") or "type"


def match_name(match: re.Match[str]) -> str:
    return match.groupdict().get("name") or match.group(1)


def match_receiver(match: re.Match[str]) -> str | None:
    receiver = match.groupdict().get("receiver")
    return receiver.rstrip(".") if receiver else None


def declaration_modifiers(match: re.Match[str], line: str) -> str:
    group_names = match.groupdict()
    name_start = match.start("name") if "name" in group_names else match.start(1)
    header_end = name_start
    if "kind" in group_names and match.group("kind") is not None:
        header_end = min(header_end, match.start("kind"))
    prefix = line[:header_end]
    return re.sub(r"@[A-Za-z_][A-Za-z0-9_.]*(?:\([^)]*\))?", " ", prefix)


def type_declaration(
    kind: str,
    name: str,
    line: str,
    index: int,
    receiver: str | None = None,
    default_public: bool = False,
    is_swift: bool = False,
    modifiers: str | None = None,
    *,
    roles: dict[tuple[str, str], str | None] | None = None,
) -> dict[str, Any]:
    role = roles[(kind, name)] if roles is not None else role_for_declaration(kind, name)
    mod_text = line if modifiers is None else modifiers
    internal_re = r"\b(?:internal|package)\b" if is_swift else r"\binternal\b"
    return {
        "kind": kind,
        "name": name,
        "receiver": receiver,
        "line": index + 1,
        "private": bool(re.search(r"\b(?:file)?private\b", mod_text)) or name.startswith("_"),
        "internal": bool(re.search(internal_re, mod_text)),
        "exported": bool(re.search(r"\b(?:export|public|pub|open)\b", mod_text)),
        "role": role,
        "owner": top_level_owner(
            kind,
            name,
            mod_text,
            role=role,
            default_public=default_public,
            is_swift=is_swift,
        ),
        "source": line.strip(),
    }


def default_public_top_level(path: Path) -> bool:
    """True where an unqualified top-level declaration is already public.

    Kotlin needs this because a bare ``fun name()`` at file scope is public with
    no modifier to match on, so a purely token-driven owner test counts zero
    owners for a file that in fact exports every function in it. Languages whose
    visibility is encoded in the name instead -- Go, where only a capitalized
    identifier is exported -- must stay off this path; ``component_or_hook_name``
    already covers them.
    """

    return path.suffix.lower() in {".kt", ".kts"}


def top_level_owner(
    kind: str,
    name: str,
    modifiers: str,
    role: str | None = None,
    default_public: bool = False,
    is_swift: bool = False,
) -> bool:
    if default_public and not re.search(r"\b(?:file)?private\b", modifiers):
        return True
    visible_re = (
        r"\b(?:export|public|pub|open|internal|package)\b"
        if is_swift
        else r"\b(?:export|public|pub|open|internal)\b"
    )
    return (
        kind in TYPE_OWNER_KINDS
        or bool(re.search(visible_re, modifiers))
        or role is not None
        or component_or_hook_name(name)
    )


def component_or_hook_name(name: str) -> bool:
    return bool(name[:1].isupper() or re.match(r"^use[A-Z]", name))


def _native_owner_findings_batch(
    rows: list[dict[str, Any]],
    *,
    public_limit: int,
    visible_limit: int,
) -> list[str] | None:
    if not rows or public_limit < 0 or visible_limit < 0 or not NativeProbe.available():
        return None
    reply = NativeProbe.request("--completion-probe", "review-purpose-owner-findings", {
        "files": rows,
        "public_limit": public_limit,
        "visible_limit": visible_limit,
        "role_pairs": [list(pair) for pair in MIXED_ROLE_BLOCKS],
    })
    findings = reply.get("failures") if isinstance(reply, dict) else None
    if isinstance(findings, list) and all(isinstance(item, str) for item in findings):
        return findings
    return None


def top_level_declaration_failures(
    path: Path,
    declarations: list[dict[str, Any]],
    previous_declarations: list[dict[str, Any]] | None = None,
    *,
    public_limit: int = MAX_PUBLIC_TOP_LEVEL_OWNERS,
    visible_limit: int = MAX_TOP_LEVEL_OWNERS,
) -> list[str]:
    if NativeProbe.available():
        try:
            row = _owner_review_input(path, declarations, previous_declarations or [])
        except (KeyError, TypeError, ValueError):
            row = None
        if row is not None:
            native = _native_owner_findings_batch(
                [row], public_limit=public_limit, visible_limit=visible_limit,
            )
            if native is not None:
                return native
    return _owner_findings(
        _owner_review_facts(path, declarations, previous_declarations),
        public_limit=public_limit,
        visible_limit=visible_limit,
    )


def _owner_review_input(
    path: Path, declarations: list[dict[str, Any]], previous_declarations: list[dict[str, Any]],
) -> dict[str, Any]:
    suffix = path.suffix.lower()
    fields = ("kind", "name", "line", "receiver", "role", "private", "internal", "exported")
    dart = suffix == ".dart"
    javascript = suffix in NEXT_ENTRY_SUFFIXES
    if dart or javascript:
        fields += ("source",)

    def project(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {**{key: row[key] for key in fields},
             **({"references": sorted(row.get("references", ()))} if javascript else {})}
            for row in rows
        ]

    result: dict[str, Any] = {
        "path": str(path), "group_extensions": suffix in {".kt", ".kts"},
        "default_export": exported_by_default(path), "group_sealed": dart,
        "unicode": unicodedata.unidata_version,
        "declarations": project(declarations),
        "previous_declarations": project(previous_declarations),
    }
    if javascript:
        result["javascript"] = {
            "typescript": suffix in {".ts", ".tsx"}, "mode": _next_adapter_mode(path),
            "methods": sorted(NEXT_ROUTE_METHODS), "segment": sorted(NEXT_SEGMENT_CONFIG),
            "hooks": sorted(NEXT_PAGE_HOOKS),
        }
    return result


def _owner_input_findings(
    row: dict[str, Any],
    *,
    public_limit: int = MAX_PUBLIC_TOP_LEVEL_OWNERS,
    visible_limit: int = MAX_TOP_LEVEL_OWNERS,
) -> list[str]:
    if "declarations" in row:
        row = _owner_review_facts(Path(row["path"]), row["declarations"], row["previous_declarations"])
    return _owner_findings(row, public_limit=public_limit, visible_limit=visible_limit)


def _owner_review_facts(
    path: Path,
    declarations: list[dict[str, Any]],
    previous_declarations: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    raw_declarations = coalesce_next_route_adapter(path, declarations)
    raw_previous_declarations = coalesce_next_route_adapter(path, previous_declarations or [])
    declarations = coalesce_typescript_support_types(path, raw_declarations)
    previous_declarations = coalesce_typescript_support_types(
        path,
        raw_previous_declarations,
    )
    declarations = retain_legacy_typescript_support_types(
        path,
        declarations,
        raw_previous_declarations,
        previous_declarations,
    )
    visible = [declaration for declaration in declarations if not declaration["private"]]
    public = [
        declaration
        for declaration in visible
        if declaration["internal"] is False and (declaration["exported"] or exported_by_default(path))
    ]
    previous_visible = [declaration for declaration in previous_declarations if not declaration["private"]]
    previous_public = [
        declaration
        for declaration in previous_visible
        if declaration["internal"] is False
        and (declaration["exported"] or exported_by_default(path))
    ]
    visible_owners = coalesce_kotlin_extension_families(path, coalesce_dart_sealed_families(path, visible))
    public_owners = coalesce_kotlin_extension_families(path, coalesce_dart_sealed_families(path, public))
    previous_visible_owners = coalesce_kotlin_extension_families(
        path, coalesce_dart_sealed_families(path, previous_visible)
    )
    previous_public_owners = coalesce_kotlin_extension_families(
        path, coalesce_dart_sealed_families(path, previous_public)
    )
    return {
        "path": str(path),
        "public_count": len(public_owners),
        "previous_public_count": len(previous_public_owners),
        "public_labels": format_declarations(public_owners),
        "visible_count": len(visible_owners),
        "previous_visible_count": len(previous_visible_owners),
        "visible_labels": format_declarations(visible_owners[:8]),
        "roles": sorted({declaration["role"] for declaration in visible if declaration["role"]}),
        "previous_roles": sorted({declaration["role"] for declaration in previous_visible if declaration["role"]}),
        "role_labels": format_declarations(visible),
    }


def _owner_findings(
    facts: dict[str, Any],
    *,
    public_limit: int = MAX_PUBLIC_TOP_LEVEL_OWNERS,
    visible_limit: int = MAX_TOP_LEVEL_OWNERS,
) -> list[str]:
    failures: list[str] = []
    path = facts["path"]
    public = facts["public_count"]
    visible = facts["visible_count"]
    if public > max(public_limit, facts["previous_public_count"]):
        failures.append(
            f"{path} declares {public} public/exported top-level owners "
            f"({facts['public_labels']}); "
            f"limit is {public_limit}; split runtime files so one file owns one "
            "public contract, component, handler, service, or implementation; "
            "for a legacy multi-owner file, keep existing exports and place the new helper "
            "in a purpose-named module"
        )
    if visible > max(visible_limit, facts["previous_visible_count"]):
        failures.append(
            f"{path} declares {visible} non-private top-level owners "
            f"({facts['visible_labels']}); "
            f"limit is {visible_limit}; move separate contracts, state, data, platform, and helpers "
            "into purpose-named files"
        )
    roles, previous_roles = facts["roles"], facts["previous_roles"]
    if mixed_roles_blocked(roles) and role_mix_expanded(roles, previous_roles):
        failures.append(
            f"{path} mixes top-level owner roles {', '.join(roles)} ({facts['role_labels']}); "
            "split by purpose before approval"
        )
    return failures


def _next_adapter_mode(path: Path) -> str:
    in_app_router = path.parts[:2] == ("src", "app") or path.parts[:1] == ("app",)
    if in_app_router and path.suffix in NEXT_ENTRY_SUFFIXES:
        if path.stem in NEXT_PAGE_FILE_STEMS:
            return "page"
        if path.stem == "route":
            return "route"
    return "none"


def coalesce_next_route_adapter(path: Path, declarations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep App Router method/config exports in their framework entrypoint family.

    This does not admit an additional public helper or relax block/import checks.
    Class and type declarations remain ordinary owners even with reserved names.
    """
    mode = _next_adapter_mode(path)
    if mode == "page":
        # A page/layout must export its segment config and metadata hooks beside the default component.
        page = [item for item in declarations if item["source"].startswith("export default ")
                and item["kind"] in {"function", "const"}]
        reserved = [item for item in declarations if item["exported"] and item["kind"] in {"function", "const"}
                    and item["name"] in NEXT_SEGMENT_CONFIG | NEXT_PAGE_HOOKS]
        return next_adapter_family(declarations, page + reserved, "NextPageAdapter") if page and reserved else declarations
    if mode != "route":
        return declarations
    adapter = [item for item in declarations if item["exported"] and item["kind"] in {"function", "const"}
               and item["name"] in NEXT_ROUTE_METHODS | NEXT_SEGMENT_CONFIG]
    if len(adapter) < 2 or not any(item["name"] in NEXT_ROUTE_METHODS for item in adapter):
        return declarations
    return next_adapter_family(declarations, adapter, "NextRouteAdapter")


NEXT_ENTRY_SUFFIXES = {".ts", ".tsx", ".js", ".jsx"}
NEXT_ROUTE_METHODS = {"GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"}
NEXT_PAGE_FILE_STEMS = {"page", "layout", "template", "default"}
NEXT_SEGMENT_CONFIG = {"dynamic", "dynamicParams", "revalidate", "fetchCache", "runtime", "preferredRegion", "maxDuration"}
NEXT_PAGE_HOOKS = {"generateMetadata", "generateStaticParams", "generateViewport", "metadata", "viewport"}


def next_adapter_family(
    declarations: list[dict[str, Any]], adapter: list[dict[str, Any]], name: str,
) -> list[dict[str, Any]]:
    first = min(adapter, key=lambda item: item["line"])
    family = {**first, "kind": "framework_adapter", "name": name, "role": "contract",
              "references": set().union(*(item.get("references", set()) for item in adapter))}
    return [item for item in declarations if item not in adapter] + [family]


def retain_legacy_typescript_support_types(
    path: Path,
    declarations: list[dict[str, Any]],
    raw_previous_declarations: list[dict[str, Any]],
    previous_declarations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Keep unchanged legacy support declarations inside their prior owner family.

    Extracting runtime behavior can move the reference to a private controller
    without adding any top-level declaration. Reclassifying the retained helper
    or type as a new owner would make a responsibility-reducing extraction look
    like owner growth. Visibility or declaration-kind changes still produce a
    different identity and remain subject to the ordinary owner limit.
    """

    if path.suffix.lower() not in {".ts", ".tsx"} or not raw_previous_declarations:
        return declarations

    previous_owner_identities = {
        declaration_identity(declaration)
        for declaration in previous_declarations
    }
    previous_support_identities = {
        declaration_identity(declaration)
        for declaration in raw_previous_declarations
        if declaration_identity(declaration) not in previous_owner_identities
    }
    return [
        declaration
        for declaration in declarations
        if declaration_identity(declaration) not in previous_support_identities
    ]


def declaration_identity(declaration: dict[str, Any]) -> tuple[Any, ...]:
    return (
        declaration["kind"],
        declaration["name"],
        declaration["private"],
        declaration["internal"],
        declaration["exported"],
    )


def coalesce_typescript_support_types(
    path: Path,
    declarations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Keep a single runtime owner and the type shapes it uses together.

    This is a syntactic family, not proof of semantic cohesion. Unreferenced
    types and files with multiple runtime owners retain the
    ordinary budgets; classes and enums are never erased as support types.
    """
    if path.suffix.lower() not in {".ts", ".tsx"}:
        return declarations
    runtime = [item for item in declarations if item["kind"] not in {"type", "interface"} and not item["private"]]
    types = {item["name"]: item for item in declarations if item["kind"] in {"type", "interface"}}
    if not runtime and len(types) == len(declarations):
        # A type-only aggregate may own its transitively referenced shapes.
        # Require a unique root; shared leaves and cycles alone prove no owner.
        referenced = {name for item in declarations for name in item.get("references", ()) if name != item["name"]}
        roots = [item for item in declarations if item["name"] not in referenced]
        if len(roots) == 1:
            runtime = roots
    if len(runtime) != 1:
        return declarations
    pending = set(runtime[0].get("references", ()))
    support: set[str] = set()
    while pending:
        name = pending.pop()
        if name in types and name != runtime[0]["name"] and name not in support:
            support.add(name)
            pending.update(set(types[name].get("references", ())) - support)
    return [item for item in declarations if item["name"] not in support]


def coalesce_kotlin_extension_families(
    path: Path,
    declarations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if path.suffix.lower() not in {".kt", ".kts"}:
        return declarations

    owners: list[dict[str, Any]] = []
    extension_families: dict[str, dict[str, Any]] = {}
    for declaration in declarations:
        receiver = declaration.get("receiver")
        if declaration["kind"] != "fun" or not receiver:
            owners.append(declaration)
            continue

        family = extension_families.get(receiver)
        if family is None:
            family = dict(declaration)
            family["kind"] = "extension-family"
            family["name"] = f"{receiver} extension family"
            family["family_size"] = 1
            extension_families[receiver] = family
            owners.append(family)
        else:
            family["family_size"] += 1
    return owners


DART_SEALED_CLASS_RE = re.compile(r"^(?:abstract\s+)?sealed\s+class\s+([A-Za-z_]\w*)")


def coalesce_dart_sealed_families(
    path: Path,
    declarations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Count a Dart sealed class and its same-file subtypes as one owner.

    Dart requires every direct subtype of a sealed class to be declared in the
    same library, so the family cannot be split into one file per type. Only a
    declaration whose own header extends or implements the sealed type joins
    the family; any other type stays a separate owner.
    """
    if path.suffix.lower() != ".dart":
        return declarations

    families: dict[str, dict[str, Any]] = {}
    for declaration in declarations:
        match = DART_SEALED_CLASS_RE.match(declaration.get("source", ""))
        if match:
            families[match.group(1)] = declaration
    if not families:
        return declarations

    owners: list[dict[str, Any]] = []
    for declaration in declarations:
        if declaration["name"] in families:
            family = dict(declaration)
            family["kind"] = "sealed-family"
            family["name"] = f"{declaration['name']} sealed family"
            families[declaration["name"]] = family
            owners.append(family)
            continue
        header = declaration.get("source", "").split("{", 1)[0]
        parent = next(
            (
                name
                for name in families
                if re.search(rf"\b(?:extends|implements)\b.*\b{re.escape(name)}\b", header)
            ),
            None,
        )
        if parent is None:
            owners.append(declaration)
    return owners


def role_mix_expanded(roles: list[str], previous_roles: list[str]) -> bool:
    if not mixed_roles_blocked(previous_roles):
        return True
    return not set(roles).issubset(set(previous_roles))


def package_role_failures(
    project: Path,
    paths: list[Path],
    path_metadata: dict[str, dict[str, Any]],
    review_source_path: PathPredicate,
    test_exempt_path: TestPredicate,
) -> list[str]:
    """Reject generic packages; only the root .agents/shared is administrative.
    Lower segments remain signals. Inspect names and added file status,
    never scan unchanged siblings to infer mixed roles.
    """

    if NativeProbe.available():
        rows = [
            [path.as_posix(), str(path_metadata.get(str(path), {}).get("status") or "")]
            for path in paths
            if not test_exempt_path(path)
        ]
        if rows:
            reply = NativeProbe.request("--completion-probe", "review-purpose-package-roles", {
                "paths": rows,
                "generic": sorted(GENERIC_PACKAGE_PARTS),
            })
            native = reply.get("failures") if isinstance(reply, dict) else None
            if isinstance(native, list) and all(isinstance(item, str) for item in native):
                return native

    failures: list[str] = []
    for parent in sorted({path.parent for path in paths if not test_exempt_path(path)}):
        changed = [path for path in paths if path.parent == parent and not test_exempt_path(path)]
        package_parts = source_root_package_parts(
            parent.parts,
            dart=any(path.suffix.lower() == ".dart" for path in changed),
            swift=any(path.suffix.lower() == ".swift" for path in changed),
        )
        if package_parts[:2] == (".agents", "shared"):
            package_parts = package_parts[2:]
        generic = [part for part in package_parts if part.lower() in GENERIC_PACKAGE_PARTS]
        if generic and any(path_metadata.get(str(path), {}).get("status") == "A" for path in changed):
            failures.append(
                f"{parent} contains grab-bag package segment(s) {', '.join(sorted(set(generic)))} for new "
                "runtime source; choose a package name that states the purpose, owner, or contract"
            )
    return failures


JVM_SOURCE_LANGUAGE_DIRS = {"kotlin", "java"}


def source_root_package_parts(
    parts: tuple[str, ...],
    *,
    dart: bool = False,
    swift: bool = False,
) -> tuple[str, ...]:
    """Drop Gradle module directories before `src/<sourceSet>/kotlin|java/`.
    A module named `shared` (the KMP convention) is a build unit, not a package.
    For Dart sources, drop the package directory and its mandatory `lib/` root,
    plus the conventional private `src/` directory directly under it.
    For Swift packages, drop container directories through `Sources/`.
    """

    if dart and "lib" in parts:
        below = parts[len(parts) - 1 - parts[::-1].index("lib") + 1:]
        return below[1:] if below[:1] == ("src",) else below
    if swift and "Sources" in parts:
        return parts[len(parts) - 1 - parts[::-1].index("Sources") + 1:]
    for index in range(len(parts) - 2):
        if parts[index] == "src" and parts[index + 2] in JVM_SOURCE_LANGUAGE_DIRS:
            return parts[index + 3:]
    return parts


def exported_by_default(path: Path) -> bool:
    return path.suffix.lower() in {".java", ".kt", ".kts", ".swift", ".dart", ".cs", ".go"}


def mixed_roles_blocked(roles: list[str]) -> bool:
    return any(left in set(roles) and right in set(roles) for left, right in MIXED_ROLE_BLOCKS)


def _native_declaration_roles(
    declarations: list[tuple[str, str]],
) -> dict[tuple[str, str], str | None] | None:
    if not declarations:
        return {}
    unique = list(dict.fromkeys(declarations))
    native = NativeProbe.request("--completion-probe", "structure-declaration-roles", {
        "declarations": unique, "rules": ROLE_PATTERNS,
        "function_excluded": sorted(FUNCTION_ROLE_EXCLUDED_PATTERNS),
    })
    roles = native.get("roles") if native is not None else None
    valid_roles = {role for role, _ in ROLE_PATTERNS}
    if not isinstance(roles, list) or len(roles) != len(unique) or not all(
        role is None or role is False or (isinstance(role, str) and role in valid_roles)
        for role in roles
    ):
        return None
    return {entry: role_for_declaration(*entry) if role is False else role
            for entry, role in zip(unique, roles)}


def role_for_declaration(kind: str, name: str) -> str | None:
    excluded_patterns = (
        FUNCTION_ROLE_EXCLUDED_PATTERNS
        if kind in {"fn", "fun", "func", "function"}
        else set()
    )
    return role_for_name(name, excluded_patterns=excluded_patterns)


def role_for_name(name: str, excluded_patterns: set[str] | None = None) -> str | None:
    excluded_patterns = excluded_patterns or set()
    normalized = re.sub(r"[^a-z0-9]", "", name.lower())
    tokens = set(re.findall(r"[a-z0-9]+", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name).replace("_", " ").replace("-", " ").lower()))
    return next(
        (
            role
            for role, patterns in ROLE_PATTERNS
            if any(
                pattern not in excluded_patterns
                and (pattern in tokens or (len(pattern) > 4 and pattern in normalized))
                for pattern in patterns
            )
        ),
        None,
    )


def format_declarations(declarations: list[dict[str, Any]]) -> str:
    return ", ".join(format_declaration(declaration) for declaration in declarations)


def format_declaration(declaration: dict[str, Any]) -> str:
    family_size = declaration.get("family_size")
    family_suffix = f"[{family_size}]" if family_size else ""
    return f"{declaration['name']}{family_suffix}@{declaration['line']}"
