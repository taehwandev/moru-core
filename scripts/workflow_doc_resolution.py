"""Resolve thin skill entrypoints to the documents that hold the actual rules.

Most `<skill>/SKILL.md` files in this repo are generated pointers: once
frontmatter, the H1 title, and the skill's own path are normalised away they are
byte-identical to one another and say only "the detailed guidance is in
`references/current-guidance.md`".  Routing those as `required_docs` spends the
agent's startup budget on text that carries no decision content, while the rules
the finish gates actually enforce sit one hop away in the reference.

This module answers one question per document: *is this entrypoint a pointer, or
does it carry guidance of its own?*  Pointers are replaced by their reference.
Entrypoints with real content are kept and the reference is added alongside.

The pointer test is deliberately corpus-derived rather than hard-coded.  The
shared template is generated, so any wording change would invalidate a literal
copy embedded here; instead we take the *modal* normalised body across the skill
corpus and treat exact matches as pointers.  If the template is ever
regenerated, all pointers move together and the modal body follows them.  If the
corpus genuinely diversifies, the modal group shrinks and fewer documents are
classified as pointers -- which keeps entrypoints in the route.  That is the
safe direction to fail: a misclassified pointer costs about a kilobyte, while a
misclassified substantive entrypoint would silently drop guidance.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe
from support.project_tree import iter_project_files
from workflow_skill_paths import guidance_reference_path


_FRONTMATTER = re.compile(r"^---\n.*?\n---\n", re.S)
_H1 = re.compile(r"^#\s+.*$", re.M)
_WHITESPACE = re.compile(r"\s+")

# A modal group smaller than this means the corpus no longer has one dominant
# generated template.  Rather than guess, we stop classifying anything as a
# pointer and let every entrypoint stay in the route.
_MIN_TEMPLATE_GROUP = 20
_POINTER_CACHE_FILE = "pointer-entrypoints.json"


def _normalised_body(root: Path, path: str) -> str:
    """Strip the parts of an entrypoint that vary purely by which skill it is."""

    try:
        text = (root / path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    text = _FRONTMATTER.sub("", text)
    text = _H1.sub("", text, count=1)
    # The template names its own path in the "Use when routed to ..." line.
    text = text.replace(path, "@SKILL_PATH@")
    return _WHITESPACE.sub(" ", text).strip().lower()


def _digest(root: Path, path: str) -> str:
    return hashlib.sha256(_normalised_body(root, path).encode("utf-8")).hexdigest()


def _pointer_cache_path(root: Path) -> Path | None:
    try:
        state_dir = project_state_dir_target(root)
    except OSError:
        return None
    if not state_dir.is_dir():
        return None
    return state_dir / "cache" / _POINTER_CACHE_FILE


def _read_pointer_cache(
    cache_path: Path | None, signature: list[list[object]]
) -> tuple[str, Mapping[str, str]] | None:
    if cache_path is None or not cache_path.is_file():
        return None
    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("signature") != signature:
        return None
    winner = payload.get("winner")
    digests = payload.get("digests")
    if not isinstance(winner, str) or not isinstance(digests, dict):
        return None
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in digests.items()):
        return None
    return winner, MappingProxyType(dict(digests))


def _write_pointer_cache(
    cache_path: Path | None,
    signature: list[list[object]],
    winner: str,
    digests: dict[str, str],
) -> None:
    if cache_path is None:
        return
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = cache_path.with_name(f".{cache_path.name}.{os.getpid()}.tmp")
        tmp_path.write_text(
            json.dumps(
                {"signature": signature, "winner": winner, "digests": digests},
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        os.replace(tmp_path, cache_path)
    except OSError:
        return


_MAX_PROBE_ROWS = 4096
_SHA256 = re.compile(r"[0-9a-f]{64}")


def _modal_digest(digests: list[str]) -> str:
    if 0 < len(digests) <= _MAX_PROBE_ROWS:
        reply = NativeProbe.request("--workflow-query-probe", "doc-modal-digest", {
            "digests": digests,
            "minimum": _MIN_TEMPLATE_GROUP,
        })
        if reply is not None and set(reply) == {"winner"}:
            winner = reply["winner"]
            if type(winner) is str and (winner == "" or winner in digests):
                return winner
    return _python_modal_digest(digests)


def _python_modal_digest(digests: list[str]) -> str:
    groups: dict[str, int] = defaultdict(int)
    for digest in digests:
        groups[digest] += 1
    winner = max(groups, key=groups.__getitem__, default="")
    return winner if groups.get(winner, 0) >= _MIN_TEMPLATE_GROUP else ""


def _first_seen_docs(docs: list[str]) -> list[str]:
    if len(docs) <= 1:
        return list(docs)
    paths = sorted(set(docs))
    if len(paths) == len(docs):
        return list(docs)
    if len(docs) <= _MAX_PROBE_ROWS:
        # IDs are assigned without disclosing paths or encoding their order.
        ids = {path: index for index, path in enumerate(paths)}
        reply = NativeProbe.request("--workflow-query-probe", "doc-first-seen", {
            "ids": [ids[path] for path in docs],
        })
        if reply is not None and set(reply) == {"ids"}:
            selected = reply["ids"]
            if (type(selected) is list and len(selected) == len(paths)
                    and all(type(index) is int and 0 <= index < len(paths) for index in selected)
                    and selected == list(dict.fromkeys(ids[path] for path in docs))):
                return [paths[index] for index in selected]
    return list(dict.fromkeys(docs))


def _read_native_corpus(root: Path, candidates: list[str]) -> tuple[list[str | bool | None], str | None] | None:
    if not root.is_absolute() or not 0 < len(candidates) <= _MAX_PROBE_ROWS:
        return None
    reply = NativeProbe.request("--workflow-query-probe", "doc-entrypoint-corpus", {
        "root": str(root), "paths": candidates, "minimum": _MIN_TEMPLATE_GROUP,
    })
    if reply is None or set(reply) != {"digests", "winner"}:
        return None
    rows = reply["digests"]
    winner = reply["winner"]
    if type(rows) is not list or len(rows) != len(candidates):
        return None
    if any(row is not None and row is not False and
           (type(row) is not str or not _SHA256.fullmatch(row)) for row in rows):
        return None
    if False in rows:
        return (rows, None) if winner is None else None
    if type(winner) is not str or (winner and winner not in rows):
        return None
    return rows, winner


@lru_cache(maxsize=8)
def _corpus_vote(root_key: str) -> tuple[str, Mapping[str, str]]:
    """Digest the entrypoint corpus once: the modal body, and every document's.

    The vote has to read every entrypoint to count it, so by the time it has a
    winner it also holds the per-document answer `is_pointer_entrypoint` asks
    for.  Returning both means a route looks a document up instead of re-reading
    and re-normalising the same handful of entrypoints once per query, and it
    keeps the winner and the documents it was counted from in one cache entry,
    so neither can be refreshed without the other.
    """

    root = Path(root_key)
    candidates: list[str] = []
    signature: list[list[object]] = []
    for skill in iter_project_files(root, "SKILL.md"):
        relative = skill.relative_to(root)
        if len(relative.parts) < 3 or relative.parts[-3] != "skills":
            continue
        rel = relative.as_posix()
        try:
            stat = skill.stat()
        except OSError:
            continue
        candidates.append(rel)
        signature.append([rel, stat.st_size, stat.st_mtime_ns])

    cache_path = _pointer_cache_path(root)
    cached = _read_pointer_cache(cache_path, signature)
    if cached is not None:
        return cached

    native = _read_native_corpus(root, candidates)
    rows, winner = native if native is not None else ([False] * len(candidates), None)
    digests: dict[str, str] = {}
    for rel, row in zip(candidates, rows):
        if type(row) is str:
            digests[rel] = row
        elif row is False:
            body = _normalised_body(root, rel)
            if body:
                digests[rel] = hashlib.sha256(body.encode("utf-8")).hexdigest()
    if native is None:
        winner = _modal_digest(list(digests.values()))
    elif winner is None:
        winner = _python_modal_digest(list(digests.values()))
    corpus = MappingProxyType(digests)
    _write_pointer_cache(cache_path, signature, winner, digests)
    return winner, corpus


def is_pointer_entrypoint(root: Path, path: str) -> bool:
    """True when `path` is a generated entrypoint with no guidance of its own."""

    if not path.endswith("/SKILL.md"):
        return False
    pointer, corpus = _corpus_vote(str(root))
    if not pointer:
        return False
    # A document the vote skipped -- unreadable, empty once normalised, or outside
    # the `<area>/skills/<name>/` shape it walks -- is absent from the map and is
    # digested here, so the answer does not depend on where the document lives.
    digest = corpus.get(path)
    if digest is None:
        digest = _digest(root, path)
    return digest == pointer


_CORE_CONTRACT = re.compile(r"^required_contract:\s*core\s*$", re.M)


def is_core_contract_entrypoint(root: Path, path: str) -> bool:
    """True when an entrypoint declares itself the whole required contract.

    A large reference behind such an entrypoint is detail to open for an
    unresolved question, not required reading. Four Android references of
    16-40 KB made one Codex bugfix route require 144 KB per run.
    """

    try:
        text = (root / path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    frontmatter = _FRONTMATTER.match(text)
    return bool(frontmatter and _CORE_CONTRACT.search(frontmatter.group(0)))


def _skill_order(
    root: Path, skills: dict[str, bool], prepared: list[tuple[str, str | None]],
) -> tuple[list[int], list[int]] | None:
    # Only repeated all-skill selections need this projection. A mixed list or
    # shared reference needs the ordinary path-level deduplication instead.
    if (not root.is_absolute() or not 2 <= len(skills) < len(prepared) <= _MAX_PROBE_ROWS // 2
            or len(skills) - sum(skills.values()) < 2):
        return None
    ids = {doc: i for i, doc in enumerate(skills)}
    references = {}
    first = []
    order = []
    for i, (doc, reference) in enumerate(prepared):
        if reference is None or reference in skills:
            return None
        if reference not in references:
            first.append(i)
            references[reference] = doc
        elif references[reference] != doc:
            return None
        order.append(ids[doc])
    return (order, first) if len(first) == len(skills) else None


def _checked_slots(plan, actions, slots) -> list[int] | None:
    # Slot 2*i is the original entrypoint, 2*i+1 its admitted reference.
    # Strict order, eligibility and cardinality together prove completeness.
    if type(slots) is not list or len(slots) != len(actions) + actions.count("both"):
        return None
    order, first = plan
    previous = -1
    for slot in slots:
        if type(slot) is not int or not previous < slot < 2 * len(order):
            return None
        row, side = divmod(slot, 2)
        skill = order[row]
        required = "reference" if side else "entrypoint"
        if first[skill] != row or actions[skill] not in (required, "both"):
            return None
        previous = slot
    return slots


def _mixed_order(skills, prepared):
    if (not 2 <= len(skills) <= len(prepared) <= _MAX_PROBE_ROWS // 2
            or len(skills) - sum(skills.values()) < 2):
        return None
    indices = {name: i for i, name in enumerate(skills)}
    paths = {}
    rows = []
    for doc, reference in prepared:
        rows.append([indices.get(doc) if reference is not None else None, paths.setdefault(doc, len(paths)),
                     paths.setdefault(reference, len(paths)) if reference is not None else None])
    return rows if len(paths) < len(rows) + sum(row[2] is not None for row in rows) else None


def _checked_mixed_slots(rows, actions, slots):
    if type(slots) is not list or any(type(slot) is not int for slot in slots):
        return None
    first = {}
    for i, (skill, doc, reference) in enumerate(rows):
        action = "entrypoint" if skill is None else actions[skill]
        if action != "reference":
            first.setdefault(doc, 2 * i)
        if action != "entrypoint":
            first.setdefault(reference, 2 * i + 1)
    return slots if slots == list(first.values()) else None


def _guidance_actions(root: Path, skills: dict[str, bool], plan=None, mixed=None) -> dict[str, str] | list[int]:
    # Keep reference admission and the corpus vote local. Only non-pointers
    # need a contract read, and one read alone does not warrant a batch.
    if not 2 <= len(skills) <= _MAX_PROBE_ROWS or not root.is_absolute():
        return {}
    paths = [None if pointer else doc for doc, pointer in skills.items()]
    if len(paths) - paths.count(None) < 2:
        return {}
    payload = {"root": str(root), "paths": paths}
    if plan is not None:
        payload["order"] = plan[0]
    elif mixed is not None:
        payload["mixed"] = mixed
    reply = NativeProbe.request("--workflow-query-probe", "doc-guidance-batch", payload)
    extended = (plan is not None or mixed is not None) and type(reply) is dict and set(reply) == {"actions", "slots"}
    if not extended and (type(reply) is not dict or set(reply) != {"actions"}):
        return {}
    actions = reply["actions"]
    if type(actions) is not list or len(actions) != len(paths):
        return {}
    for path, action in zip(paths, actions):
        allowed = ("reference",) if path is None else ("entrypoint", "both")
        if action not in allowed:
            return {}
    if extended:
        if mixed is not None:
            slots = _checked_mixed_slots(mixed, actions, reply["slots"])
        else:
            slots = _checked_slots(plan, actions, reply["slots"])
        return slots if slots is not None else {}
    return dict(zip(skills, actions))


def resolve_guidance_docs(root: Path, docs: list[str]) -> list[str]:
    """Replace pointer entrypoints with the reference that holds the real rules.

    * pointer entrypoint with a reference -> the reference replaces it
    * core-contract entrypoint (`required_contract: core`) -> the entrypoint
      alone; its reference stays on demand unless a route names it directly
    * substantive entrypoint with a reference -> both are kept, entrypoint first
    * entrypoint with no reference on disk -> the entrypoint is kept unchanged
    * anything that is not a `SKILL.md` -> passed through untouched

    The result keeps first-seen order and never repeats a path. Expansion is
    what makes that necessary: a selection can name a card by one rule and that
    same card's reference by another, and resolving the card appends the
    reference a second time. The reader was then told to read one file twice
    and the reading budget was charged for it twice -- measured at two repeats
    on a DTO-parsing bugfix route and a 16KB repeat on the docs route.
    """

    prepared: list[tuple[str, str | None]] = []
    pointers: dict[str, bool] = {}
    for doc in docs:
        reference = guidance_reference_path(doc) if doc.endswith("/SKILL.md") else doc
        if reference == doc or not (root / reference).exists():
            prepared.append((doc, None))
        else:
            prepared.append((doc, reference))
            pointers[doc] = is_pointer_entrypoint(root, doc)

    plan = _skill_order(root, pointers, prepared)
    mixed = _mixed_order(pointers, prepared) if plan is None else None
    actions = _guidance_actions(root, pointers, plan, mixed)
    if isinstance(actions, list):
        return [prepared[slot // 2][slot % 2] for slot in actions]
    resolved: list[str] = []
    for doc, reference in prepared:
        if reference is None:
            resolved.append(doc)
            continue
        action = actions.get(doc)
        if action is None:
            if pointers[doc]:
                action = "reference"
            else:
                action = "entrypoint" if is_core_contract_entrypoint(root, doc) else "both"
        if action != "reference":
            resolved.append(doc)
        if action != "entrypoint":
            resolved.append(reference)
    # An older launcher can return actions alone. Never replay a fused request.
    return list(dict.fromkeys(resolved)) if plan is not None or mixed is not None else _first_seen_docs(resolved)


def doc_size(root: Path, path: str) -> int:
    try:
        return (root / path).stat().st_size
    except OSError:
        return 0


# Only the backend class and two presence flags leave the caller. These pairs
# also pin the exact public reason strings when a launcher is old or declines.
_MANIFEST_BACKENDS = {
    "fixed-route": ("resolved", "The fixed cleanup route uses its deterministic safety contract."),
    "owner-lookup": ("resolved", "A verified lookup owner makes broad document search unnecessary; "
                     "required guidance is preserved."),
    "not-run": ("not_searched", "No request text was given, so natural-language document search did not run."),
    "deterministic-route": ("resolved", "Deterministic command, concern, and owner/action surface rules "
                            "selected documents without natural-language search."),
}


def manifest_resolution(backend: str, seeded: bool, missing: bool) -> dict[str, object]:
    """Project the terminal search result without conflating an empty search and missing guidance."""
    if missing:
        expected = ("invalid_manifest", "Route references missing document paths.")
    elif backend in _MANIFEST_BACKENDS:
        expected = _MANIFEST_BACKENDS[backend]
    elif seeded:
        expected = ("resolved", "Natural-language document discovery returned candidate documents.")
    else:
        source = "Wikimap" if backend == "wikimap" else "local recovery search"
        expected = ("no_matches", f"{source} completed without matching project documents.")

    if backend in _MANIFEST_BACKENDS or backend in ("wikimap", "legacy"):
        try:
            reply = NativeProbe.request("--workflow-query-probe", "doc-manifest-resolution", {
                "backend": backend, "seeded": seeded, "missing": missing})
        except Exception:  # noqa: BLE001 - discovery already ran, never retry it on transport failure
            reply = None
        if (type(reply) is dict and set(reply) == {"status", "terminal", "reason"}
                and reply["terminal"] is True and (reply["status"], reply["reason"]) == expected):
            # The transport may order JSON keys differently from the CLI.
            return {key: reply[key] for key in ("status", "terminal", "reason")}
    return {"status": expected[0], "terminal": True, "reason": expected[1]}
