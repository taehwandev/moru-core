"""Check the references in changed Markdown, instead of asking about them.

The docs route carried a `link/path check` gate whose evidence was the agent
writing that the links resolved. Nothing could refuse that sentence, and the one
failure it existed to catch -- a document moves and the references to it are left
behind -- is invisible from the moved file alone. These checks read the diff.

The link rules are repository-neutral. The frontmatter rule is not: it describes
Moru's own card convention and the review adapter enables it only for a Moru source
checkout. Target repositories keep their own documentation conventions.
"""

from __future__ import annotations

import re
from pathlib import Path

from support.native_probe_transport import NativeProbe
from support.path_inventory import ordered_paths


# `[text](path "title")` is valid Markdown, and a pattern that stops at the
# first whitespace does not merely mis-parse it, it ignores the link entirely --
# so a broken target wearing a title passed silently.
MARKDOWN_LINK = re.compile(r"\[[^\]]*\]\(\s*<?([^)>\s]+)>?(?:\s+[\"'(][^)]*)?\)")
BACKTICK_PATH = re.compile(r"`([A-Za-z0-9_][A-Za-z0-9_./-]*\.(?:md|json|py))`")
# A backtick path that climbs with `../` is relative to the file holding it, like
# a Markdown link. BACKTICK_PATH cannot see it -- its first character is `.` --
# and comparing only its tail with a repository path would pass a stale
# flat-layout spelling such as `../../common/skills/x/SKILL.md` written from
# `platforms/<p>/skills/<n>/references/`, which names no file at all.
RELATIVE_BACKTICK_PATH = re.compile(
    r"`((?:\.\./)+[A-Za-z0-9_][A-Za-z0-9_./-]*\.(?:md|json|py))`"
)
FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
FRONTMATTER_ENTRY = re.compile(r"^([A-Za-z0-9_]+)\s*:\s*(.*)$")
REQUIRED_FRONTMATTER_KEYS = ("keyflow_id", "status", "type")
# Measured across the 394 tracked documents rather than invented, so the rule
# describes the convention in force instead of one a reader would have to adopt.
FRONTMATTER_VALUES = {
    "status": frozenset({"review", "stable", "draft"}),
    "type": frozenset(
        {"ai-generated", "human-reviewed-needed", "human-reviewed", "planning"}
    ),
}
KEYFLOW_ID = re.compile(r"[a-z][a-z0-9_]*\Z")
# A bundled external skill is vendored, not owned: it carries its own header
# (`name`/`description` rather than Moru's keys) and its repository-rooted example
# paths describe whatever project the skill is pointed at. Those two rules skip
# it. Its relative links still resolve inside this tree, so they are checked.
VENDORED_TREES = (".moru/skills/",)
# A backtick path is a reference only when it is rooted in this repository. A
# bare `SKILL.md` names a sibling by filename, and `README.md` in a list of what
# a target repository holds is not about this tree at all.
REPOSITORY_ROOTS = (
    "common/", "workflows/", "platforms/", "product-patterns/", "docs/", "scripts/", "tests/"
)
EXTERNAL_LINK = ("http://", "https://", "mailto:", "#")
MAX_REPORTED = 8


def documentation_paths(metadata: dict) -> tuple[list[str], list[str]]:
    """Select review inputs from diff metadata without sending paths to Rust."""
    if not metadata:
        return [], []
    paths = list(metadata)
    previous = [str((metadata[path] or {}).get("previous_path") or "") for path in paths]
    rows = [
        [path.endswith(".md"), (metadata[path] or {}).get("status") == "D", old.endswith(".md")]
        for path, old in zip(paths, previous)
    ]
    reply = NativeProbe.request("--completion-probe", "review-doc-path-roles", {"rows": rows})
    roles = reply.get("roles") if reply else None
    if not (
        isinstance(roles, list) and len(roles) == len(rows)
        and all(type(role) is int and role in (0, 1, 2, 4, 5, 6) for role in roles)
    ):
        roles = [(2 if deleted else 1) * markdown + 4 * renamed for markdown, deleted, renamed in rows]
    changed = sorted(path for path, role in zip(paths, roles) if role & 1)
    removed = {path for path, role in zip(paths, roles) if role & 2}
    removed.update(path for path, role in zip(previous, roles) if role & 4)
    return changed, sorted(removed)


def _python_frontmatter_issues(values: dict[str, str]) -> dict[str, list[str]]:
    absent = [key for key in REQUIRED_FRONTMATTER_KEYS if not values.get(key)]
    if absent:
        return {"absent": absent}
    invalid = [key for key, allowed in FRONTMATTER_VALUES.items() if values[key] not in allowed]
    if not KEYFLOW_ID.match(values["keyflow_id"]):
        invalid.append("keyflow_id")
    return {"invalid": invalid}


def _frontmatter_issue_count(values, row, result, available):
    if values is None:
        return 1 if result is None else None
    absent = [key for key in REQUIRED_FRONTMATTER_KEYS if not values.get(key)]
    if absent:
        return 1 if result == {"absent": absent} else None
    invalid = []
    if row["status"] not in FRONTMATTER_VALUES["status"]:
        invalid.append("status")
    if row["kind"] not in FRONTMATTER_VALUES["type"]:
        invalid.append("type")
    if not row["identifier"]:
        invalid.append("keyflow_id")
    return len(invalid) if result == {"invalid": invalid[:available]} else None


def _frontmatter_issues(cards):
    """Only vocabulary tokens and validity bits leave this process."""
    def fallback():
        return [None if card is None else _python_frontmatter_issues(card) for card in cards], None

    if len(cards) > 4096 or not cards:
        return fallback()
    vocabulary = FRONTMATTER_VALUES["status"] | FRONTMATTER_VALUES["type"] | {""}
    rows = []
    for values in cards:
        if values is None:
            rows.append(None)
            continue
        status, kind = values.get("status", ""), values.get("type", "")
        identifier = values.get("keyflow_id")
        rows.append({
            "status": status if status in vocabulary else None,
            "kind": kind if kind in vocabulary else None,
            "identifier": bool(KEYFLOW_ID.match(identifier)) if identifier else None,
        })
    if len(rows) == 1:
        if cards[0] is None or not all(cards[0].get(key) for key in REQUIRED_FRONTMATTER_KEYS):
            return fallback()
        result = NativeProbe.request("--completion-probe", "review-doc-frontmatter", rows[0])
        count = _frontmatter_issue_count(cards[0], rows[0], result, MAX_REPORTED)
        return ([result], None) if count is not None else fallback()
    reply = NativeProbe.request("--completion-probe", "review-doc-frontmatter-batch", {
        "rows": rows, "report_limit": MAX_REPORTED,
    })
    if type(reply) is not dict or set(reply) != {"rows", "total"}:
        return fallback()
    results, total = reply["rows"], reply["total"]
    if type(results) is not list or len(results) != len(cards) or type(total) is not int:
        return fallback()
    expected = 0
    for card, row, result in zip(cards, rows, results):
        count = _frontmatter_issue_count(card, row, result, max(0, MAX_REPORTED - expected))
        if count is None:
            return fallback()
        expected += count
    if total != expected:
        return fallback()
    return results, total


def doc_reference_failures(
    project: Path,
    changed_markdown: list[str],
    removed_paths: list[str],
    tracked_markdown: list[str] | None = None,
    *,
    require_moru_frontmatter: bool = True,
) -> list[str]:
    """Return one failure line per broken reference rule, or an empty list.

    ``changed_markdown`` and ``removed_paths`` are repository-relative and come
    from the diff the review hook already computed. ``removed_paths`` must
    include a rename's previous path: a rename is a removal as far as every
    document that still points at the old name is concerned.

    ``tracked_markdown`` bounds the search for references to a removed document.
    The hook passes what git tracks, because generated output is regenerated and
    a stale reference inside it is not a break anyone should fix. Falling back to
    a filesystem walk keeps the function usable without the hook, at the cost of
    reading artifacts the repository does not track.

    ``require_moru_frontmatter`` is true only when the reviewed checkout owns
    Moru's card convention. Link and removal checks remain active everywhere.
    """

    failures = _changed_document_failures(project, changed_markdown, require_moru_frontmatter)
    failures.extend(
        _orphaned_reference_failures(project, removed_paths, tracked_markdown)
    )
    return failures


def _native_scan_changed_links(
    project: Path, loaded: list[tuple[str, str]]
) -> list[str] | None:
    if not loaded or len(loaded) > 64 or not NativeProbe.available():
        return None
    if sum(len(text.encode("utf-8")) for _, text in loaded) > 512 * 1024:
        return None
    reply = NativeProbe.request("--completion-probe", "review-doc-link-scan", {
        "root": str(project.absolute()),
        "items": [
            {"relative": relative, "text": text, "vendored": relative.startswith(VENDORED_TREES)}
            for relative, text in loaded
        ],
        "repository_roots": list(REPOSITORY_ROOTS),
    })
    if (
        type(reply) is dict
        and set(reply) == {"broken"}
        and type(reply["broken"]) is list
        and all(type(item) is str and " -> " in item for item in reply["broken"])
    ):
        return reply["broken"]
    return None


def _changed_document_failures(project: Path, changed: list[str], check_headers: bool) -> list[str]:
    broken: list[str] = []
    unreadable: list[str] = []
    header_errors: list[str] = []
    records: list[tuple[str, dict[str, str] | None]] = []
    loaded: list[tuple[str, str]] = []
    selected = [check_headers and not path.startswith(VENDORED_TREES) for path in changed]
    texts, headers = _native_documents(project, changed, selected)
    for relative, text, header, selected_header in zip(changed, texts, headers, selected):
        path = project / relative
        text, error = _read(path) if text is None else (text, None)
        if error is not None:
            unreadable.append(f"{relative} ({error})")
            if selected_header:
                header_errors.append(unreadable[-1])
            continue
        if selected_header:
            records.append((relative, _header_values(text, header)))
        loaded.append((relative, text))
    native_broken = _native_scan_changed_links(project, loaded)
    if native_broken is not None:
        broken = native_broken
    else:
        for relative, text in loaded:
            path = project / relative
            for target in MARKDOWN_LINK.findall(text):
                if target.startswith(EXTERNAL_LINK):
                    continue
                resolved = (path.parent / target.split("#", 1)[0]).resolve()
                if not resolved.exists():
                    broken.append(f"{relative} -> {target}")
            if relative.startswith(VENDORED_TREES):
                continue
            for target in RELATIVE_BACKTICK_PATH.findall(text):
                if "/..." in target:
                    continue
                if not (path.parent / target).resolve().exists():
                    broken.append(f"{relative} -> {target}")
            for target in BACKTICK_PATH.findall(text):
                if "..." in target or not target.startswith(REPOSITORY_ROOTS):
                    continue
                if not (project / target).exists():
                    broken.append(f"{relative} -> {target}")
    failures = _unreadable_failure(unreadable)
    if broken:
        failures.append(
            "changed documentation references paths that do not resolve: "
            + _summarize(broken)
            + ". Fix the reference or restore the target; a reference that "
            "resolved when it was written is how a reader learns it moved."
        )
    if check_headers:
        failures.extend(_frontmatter_failures(records, header_errors))
    return failures


def _native_documents(project: Path, paths: list[str], selected: list[bool]):
    fallback = [None] * len(paths)
    if not 1 <= len(paths) <= 64 or not NativeProbe.available():
        return fallback, fallback
    single = len(paths) == 1
    operation = "doc-reference-read" if single else "doc-reference-read-batch"
    payload = {"relative": paths[0]} if single else {"paths": paths}
    if any(selected):
        payload["headers"] = selected
    reply = NativeProbe.request("--review-packet-probe", operation, {"root": str(project.absolute()), **payload})
    if not isinstance(reply, dict):
        return fallback, fallback
    texts = [reply.get("text")] if single else reply.get("texts")
    if (type(texts) is not list or len(texts) != len(paths)
            or any(text is not None and type(text) is not str for text in texts)):
        return fallback, fallback
    headers = reply.get("headers")
    if type(headers) is not list or len(headers) != len(paths):
        headers = fallback
    return texts, [header if text is not None else None for text, header in zip(texts, headers)]


def _header_values(text: str, spans: object) -> dict[str, str] | None:
    # Validate character offsets against the last actual assignment in the same read.
    if type(spans) is list and len(spans) == len(REQUIRED_FRONTMATTER_KEYS) and text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end >= 4:
            # Preserve offsets while recognizing the same boundaries as str.splitlines().
            header = re.sub(r"[\v\f\r\x1c-\x1e\x85\u2028\u2029]", "\n", text[:end + 1])
            values = {}
            for key, span in zip(REQUIRED_FRONTMATTER_KEYS, spans):
                if (type(span) is not list or len(span) != 2 or any(type(n) is not int for n in span)
                        or not 4 <= span[0] <= span[1] <= end):
                    break
                start, stop = span
                # The final assignment wins. A missing slot or ambiguous key
                # prefix falls through to the parser on this same text.
                line = header.rfind("\n" + key, 3, end) + 1
                if not line:
                    break
                entry = FRONTMATTER_ENTRY.match(header[line:header.index("\n", line)])
                if not entry or entry.group(1) != key:
                    break
                raw = entry.group(2)
                value_start = line + entry.start(2) + len(raw) - len(raw.lstrip("\"'"))
                if start != value_start or raw.strip().strip("\"'") != text[start:stop]:
                    break
                values[key] = text[start:stop]
            else:
                return values
    match = FRONTMATTER.match(text)
    if match is None:
        return None
    values = {}
    for line in match.group(1).splitlines():
        entry = FRONTMATTER_ENTRY.match(line)
        if entry and entry.group(1) in REQUIRED_FRONTMATTER_KEYS:
            values[entry.group(1)] = entry.group(2).strip().strip("\"'")
    return values


def _frontmatter_failures(records, unreadable: list[str]) -> list[str]:
    missing: list[str] = []
    issues, total = _frontmatter_issues([values for _, values in records])
    for (relative, values), result in zip(records, issues):
        if total is not None and len(missing) >= MAX_REPORTED:
            break
        if values is None:
            missing.append(f"{relative} (no frontmatter block)")
            continue
        if "absent" in result:
            missing.append(f"{relative} (missing or empty {', '.join(result['absent'])})")
            continue
        for key in result["invalid"]:
            if key == "keyflow_id":
                missing.append(f"{relative} (keyflow_id: {values[key]!r} is not a lowercase identifier)")
            else:
                missing.append(
                    f"{relative} ({key}: {values[key]!r} is not one of "
                    f"{', '.join(sorted(FRONTMATTER_VALUES[key]))})"
                )
    failures = _unreadable_failure(unreadable)
    if missing:
        summary = _summarize(missing)
        if total is not None and total > MAX_REPORTED:
            summary = "; ".join(missing[:MAX_REPORTED]) + f"; ... (+{total - MAX_REPORTED} more)"
        failures.append(
            "changed documentation is missing required frontmatter: "
            + summary
            + f". Every card carries {', '.join(REQUIRED_FRONTMATTER_KEYS)}."
        )
    return failures


def _native_scan_orphans(
    project: Path, targets: list[str], relatives: list[str]
) -> tuple[list[str], list[str]] | None:
    if (
        not targets
        or len(targets) > 128
        or len(relatives) > 4096
        or not NativeProbe.available()
    ):
        return None
    reply = NativeProbe.request("--completion-probe", "review-doc-orphan-scan", {
        "root": str(project.absolute()),
        "removed": targets,
        "tracked": relatives,
    })
    if (
        type(reply) is dict
        and set(reply) == {"orphaned", "unreadable"}
        and type(reply["orphaned"]) is list
        and type(reply["unreadable"]) is list
        and all(type(item) is str and " still references " in item for item in reply["orphaned"])
        and all(type(item) is str for item in reply["unreadable"])
    ):
        return reply["orphaned"], reply["unreadable"]
    return None


def _orphaned_reference_failures(
    project: Path, removed: list[str], tracked: list[str] | None = None
) -> list[str]:
    """Find documents still pointing at something this change deleted or moved.

    This is the rule the other two cannot express: the evidence is not in the
    changed file, it is in every file that was not changed. It therefore scans
    the whole repository rather than a list of directories -- a reference from a
    top-level README is the same broken reference as one from a skill card.
    """

    targets = [path for path in removed if path.endswith(".md")]
    if not targets:
        return []
    orphaned: list[str] = []
    unreadable: list[str] = []
    sources = (
        [project / item for item in tracked]
        if tracked is not None
        else _markdown_files(project)
    )
    relatives = [source.relative_to(project).as_posix() for source in sources]
    native = _native_scan_orphans(project, targets, relatives)
    if native is not None:
        orphaned, unreadable = native
    else:
        for source, relative in zip(sources, relatives):
            if relative in targets:
                continue
            text, error = _read(source)
            if error is not None:
                unreadable.append(f"{relative} ({error})")
                continue
            for target in targets:
                if _references(text, source, project, target):
                    orphaned.append(f"{relative} still references {target}")
    failures = _unreadable_failure(unreadable)
    if orphaned:
        failures.append(
            "this change removed or moved documentation that other documents "
            "still reference: " + _summarize(orphaned)
            + ". Update each reference, or the reader follows it to nothing."
        )
    return failures


def _references(text: str, source: Path, project: Path, target: str) -> bool:
    """Whether this document points at ``target``, by any spelling it can use.

    A repository-relative mention is a substring, but a relative link such as
    `../a/old.md` shares no substring with `common/a/old.md` at all, so each
    link is resolved from the referring file before it is compared.
    """

    if target in text:
        return True
    absolute = (project / target).resolve()
    for link in MARKDOWN_LINK.findall(text):
        if link.startswith(EXTERNAL_LINK):
            continue
        if (source.parent / link.split("#", 1)[0]).resolve() == absolute:
            return True
    for link in RELATIVE_BACKTICK_PATH.findall(text):
        if (source.parent / link).resolve() == absolute:
            return True
    return False


def _markdown_files(project: Path) -> list[Path]:
    """Fallback for a caller with no tracked-file list; approximates it."""

    skip = {
        ".git", ".moru", "node_modules", "__pycache__", ".venv", "venv",
        "local",
    }
    return ordered_paths(project, "*.md", recursive=True, exclude=frozenset(skip))


def _read(path: Path) -> tuple[str, str | None]:
    """Return the text, or an empty string and the reason it could not be read.

    An unreadable file is reported rather than skipped. This runs as an
    automatic check, and a check that silently passes what it could not inspect
    is indistinguishable from one that found nothing wrong.
    """

    try:
        return path.read_text(encoding="utf-8", errors="replace"), None
    except OSError as error:
        return "", error.strerror or error.__class__.__name__


def _unreadable_failure(unreadable: list[str]) -> list[str]:
    if not unreadable:
        return []
    return [
        "documentation could not be read, so its references are unchecked: "
        + _summarize(unreadable)
        + ". Restore access or remove the file; an unreadable document is not a "
        "passing one."
    ]


def _summarize(items: list[str]) -> str:
    shown = "; ".join(items[:MAX_REPORTED])
    if len(items) > MAX_REPORTED:
        shown += f"; ... (+{len(items) - MAX_REPORTED} more)"
    return shown
