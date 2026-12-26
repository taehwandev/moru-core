#!/usr/bin/env python3
"""Agent-written, source-attributed project memory for explicit recall.

A capture is active at once and available through explicit recall. Task start
does not scan or inject these records. Memory is reference, never authority:
the current request, repository rules and source evidence prevail. Wrong records
are corrected by replacing (`capture --replaces`) or retiring them, and each
record expires on its
`--review-on` date.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import secrets
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from types import FunctionType

from agent_execution_capsule_state import atomic_write_json
from agent_evidence_inputs import EvidenceInputs
from support.global_state import global_state_dir, user_store_write_error
from support.path_inventory import ordered_paths
from agent_repository_key import repository_key, _repository_key


SCHEMA_VERSION = 1
ID_RE = re.compile(r"[0-9a-f]{16}\Z")
SCOPE_RE = re.compile(r"[a-z][a-z0-9_-]{1,40}\Z")
STORE_NAME = "project-memory"
MAX_RECALL_ITEMS = 3
MAX_RECALL_CHARS = 1200
MAX_SOURCE_FILES = 4
MAX_PREVIOUS_CHARS = 160
MAX_HISTORY_ITEMS = 20
_RECALL_HEADER = ("Project memory (agent-written reference; the current request, repo rules "
                  "and source evidence prevail; check applicability before use; "
                  "previously is superseded history, never current advice):")
APPLICABILITY_FIELDS = ("applies_when", "not_when")
MAX_CONDITION_CHARS = 160
_ANALYSIS_BINDING_ERROR = "analysis question and context must both be one line of 1–300 characters"
BLOB_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
PATH_RE = re.compile(r"[\w.-]+(?:/[\w.-]+)+|[\w-]+\.[a-zA-Z0-9]+")
STOP_WORDS = frozenset("a an and are be before for in is it of on or the to use with src tests scripts".split())
HANGUL_RE = re.compile(r"[가-힣]")
# Longest first, so `에서는` is removed whole rather than as `는`.
KOREAN_PARTICLES = ("에서는", "으로는", "에게서", "에서", "에게", "으로", "까지", "부터", "처럼",
                    "보다", "이랑", "은", "는", "이", "가", "을", "를", "의", "에", "도", "로",
                    "와", "과", "만", "랑")
# `pending` and `approved` are the former review states; both are recallable.
RECALLABLE_STATUSES = frozenset({"active", "pending", "approved"})
STATUSES = RECALLABLE_STATUSES | {"retired"}


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _digest(record: dict[str, Any]) -> str:
    content = {key: record[key] for key in ("body", "source", "scope", "review_on")}
    for key in ("source_files", "analysis", *APPLICABILITY_FIELDS):
        if key in record:
            content[key] = record[key]
    return hashlib.sha256(
        json.dumps(content, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _analysis_binding(question: str, context: str) -> dict[str, str] | None:
    if type(question) is str and type(context) is str and not question and not context:
        return None
    from support.native_memory_analysis import NativeMemoryAnalysis
    native = NativeMemoryAnalysis.binding(question, context)
    if native is not None:
        if "invalid" in native:
            raise ValueError(_ANALYSIS_BINDING_ERROR)
        return native["binding"]
    return _analysis_binding_reference(question, context)


def _analysis_binding_reference(question: str, context: str) -> dict[str, str] | None:
    if not question and not context:
        return None
    values = {"question": question, "context": context}
    if any(not isinstance(value, str) or not value.strip() or len(value) > 300
           or not value.isprintable() for value in values.values()):
        raise ValueError(_ANALYSIS_BINDING_ERROR)
    # Preserve case, identifiers and negation. Semantic similarity is not identity.
    return {key: value.strip() for key, value in values.items()}


def _valid_analysis(record: dict[str, Any]) -> bool:
    binding = record.get("analysis")
    return (isinstance(binding, dict) and set(binding) == {"question", "context", "inputs"}
            and _analysis_binding(binding["question"], binding["context"]) ==
            {key: binding[key] for key in ("question", "context")}
            and isinstance(binding["inputs"], str)
            and re.fullmatch(r"[0-9a-f]{64}", binding["inputs"]) is not None
            and bool(record.get("source_files")))


def _valid_source_path(value: Any) -> bool:
    if not isinstance(value, str) or not (1 <= len(value) <= 300) or not value.isprintable():
        return False
    path = Path(value)
    return (not path.is_absolute() and path.as_posix() == value and "\\" not in value
            and not any(part in {"..", ".git"} for part in path.parts) and value != ".")


def _valid_source_files(files: Any) -> bool:
    return (isinstance(files, list) and 1 <= len(files) <= MAX_SOURCE_FILES
            and all(isinstance(item, dict) and set(item) == {"path", "blob"}
                    and _valid_source_path(item["path"]) and isinstance(item["blob"], str)
                    and BLOB_RE.fullmatch(item["blob"]) for item in files)
            and len({item["path"] for item in files}) == len(files))


def _source_blob(project: Path, path: str, *, tracked: bool = False) -> str:
    """Hash exact worktree bytes without filters or writing a Git object."""
    if not _valid_source_path(path):
        return ""
    root = project.resolve()
    from support.native_memory import NativeMemory
    native = NativeMemory.blob(root, path, tracked)
    if native is not None:
        return native["blob"]
    candidate = root / path
    try:
        # Reject symlinks, including parent symlinks, before reading any bytes.
        if candidate.resolve(strict=True) != candidate or not candidate.is_file():
            return ""
        if tracked:
            checked = subprocess.run(
                ["git", "--literal-pathspecs", "-C", str(root), "ls-files", "--error-unmatch", "--", path],
                capture_output=True, check=False, timeout=2,
            )
            if checked.returncode:
                return ""
        result = subprocess.run(
            ["git", "-C", str(root), "hash-object", "--no-filters", "--", path],
            capture_output=True, text=True, check=False, timeout=2,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    blob = result.stdout.strip()
    return blob if result.returncode == 0 and BLOB_RE.fullmatch(blob) else ""


def _source_status(project: Path, record: dict[str, Any],
                   blobs: dict[str, str] | None = None) -> dict[str, Any]:
    """`blobs` caches one recall's hashes, so records sharing a file hash it once."""
    files = record.get("source_files", [])
    if not files:
        return {}
    blobs = {} if blobs is None else blobs
    from support.native_memory_status import NativeMemoryStatus
    native = NativeMemoryStatus.evaluate(project, files, blobs)
    if native is not None:
        return native
    return _source_checks(project, files, blobs)


def _source_checks(project, files, blobs):
    """Continue at the first uncached source after a declined status request."""
    statuses = []
    for item in files:
        if item["path"] not in blobs:
            blobs[item["path"]] = _source_blob(project, item["path"])
        blob = blobs[item["path"]]
        statuses.append("unavailable" if not blob else "unchanged" if blob == item["blob"] else "changed")
    status = "changed" if "changed" in statuses else "unavailable" if "unavailable" in statuses else "unchanged"
    result: dict[str, Any] = {"source_status": status}
    if status != "unchanged":
        result["unverified_sources"] = [item["path"] for item, state in zip(files, statuses) if state != "unchanged"]
        result["warning"] = f"Source evidence {status} — verify before use"
    return result


def _particle_variants(words: set[str]) -> set[str]:
    """Add each Hangul word with a trailing particle removed (`프로필을` -> `프로필`).

    The original token stays; the stem must keep at least two syllables, so a
    two-syllable word such as `아이` is never cut down to one.
    """

    variants = set()
    for word in words:
        if HANGUL_RE.search(word):
            particle = next((p for p in KOREAN_PARTICLES
                             if word.endswith(p) and len(word) - len(p) >= 2), "")
            if particle:
                variants.add(word[: -len(particle)])
    return words | variants


def _terms(text: str) -> tuple[set[str], set[str], set[str]]:
    paths = {path.casefold().removeprefix("./").rstrip(".") for path in PATH_RE.findall(text)}
    # Only a path's file stem and its two nearest directories name what it is
    # about. Leading directories (`app/src/main/java/com/<org>/<app>`) and the
    # extension are shared by most files of a repository, so counting them let
    # any record with a path outrank the record that matches the work. Even the
    # nearest directories (`src/main/kotlin`) are often shared, so they count
    # as plain words; the module weight is kept for stems and identifiers.
    stems = {Path(path).stem for path in paths}
    near = {part for path in paths for part in Path(path).parts[:-1][-2:]} | stems
    rest = PATH_RE.sub(" ", text)
    words = _particle_variants({word.casefold() for word in TOKEN_RE.findall(" ".join((rest, *near)))
                                if len(word) > 1}) - STOP_WORDS
    modules = stems | {word.casefold() for word in re.findall(r"\b[\w-]+\b", rest)
                       if "_" in word or "-" in word or re.search(r"[a-z][A-Z]", word)}
    return words, paths, modules - STOP_WORDS


def _relevance(record: dict[str, Any], query: tuple[set[str], set[str], set[str]]) -> int:
    return _term_overlap(_positive_terms(record), query)


def _positive_terms(record):
    # A known exception must be visible to the agent without making that
    # exception a positive retrieval match. Superseded bodies are not indexed.
    text = " ".join([record["body"], record["source"], record.get("applies_when", ""),
                     *(item["path"] for item in record.get("source_files", []))])
    return _terms(text)


def _term_overlap(terms, query):
    words, paths, modules = terms
    query_words, query_paths, query_modules = query
    # Absolute query paths may name the same repository-relative evidence file.
    matches = sum(any(other == path or other.endswith("/" + path) for other in query_paths) for path in paths)
    module_matches = (modules & (query_words | query_modules)) | (query_modules & words)
    return len(words & query_words) + 12 * matches + 8 * len(module_matches)


def _applicability_scores(eligible, query):
    """Batch conditional lessons when full native ranking was unavailable."""
    from support.native_memory import NativeMemory
    from support.native_probe_transport import NativeProbe

    if (not any(query) or not 1 <= len(eligible) <= 256
            or not all(_context_bound(globals()[name], _ANALYSIS_SELECTION_BINDINGS[name])
                       for name in ("_terms", "_relevance"))
            or not NativeMemory._ordinary(eligible)
            or not any(row.get("applies_when") for row in eligible)):
        return None
    try:
        if not NativeProbe.available():
            return None
        terms = [_positive_terms(row) for row in eligible]
        reply = NativeProbe.request("--memory-probe", "applicability-scores", {
            "query": list(map(sorted, query)),
            "rows": [list(map(sorted, row)) for row in terms],
        })
    except (OSError, RuntimeError, ValueError):
        return None
    if type(reply) is not dict or reply.keys() != {"scores"}:
        return None
    scores = reply["scores"]
    if (type(scores) is not list or len(scores) != len(terms)
            or any(type(score) is not int or score != _term_overlap(row, query)
                   for score, row in zip(scores, terms))):
        return None
    # Duplicate ids take the last eligible score, just like the reference mapping.
    return {item["id"]: score for item, score in zip(eligible, scores)}


def store_dir(project: Path) -> Path:
    """Use one local store across every worktree of the same Git repository."""
    root = global_state_dir() / STORE_NAME
    directory = root / repository_key(project)
    if root.is_symlink() or directory.is_symlink():
        raise ValueError("memory directory must not be a symlink")
    return directory


def _writable_store(project: Path) -> Path:
    refusal = user_store_write_error()
    if refusal:
        raise ValueError(refusal)
    return store_dir(project)


def _record_path(project: Path, record_id: str) -> Path:
    if not ID_RE.fullmatch(record_id):
        raise ValueError("invalid memory id")
    return store_dir(project) / f"{record_id}.json"


def read_record(path: Path) -> dict[str, Any] | None:
    """Return one validated record, or None for anything that fails validation."""
    from support.native_memory import NativeMemory
    native = NativeMemory.files("record", path)
    if native is not None:
        return native["record"]
    if path.is_symlink():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("schema_version") != SCHEMA_VERSION:
        return None
    try:
        valid = (
            ID_RE.fullmatch(record["id"]) is not None
            and path.name == f'{record["id"]}.json'
            and record["status"] in STATUSES
            and SCOPE_RE.fullmatch(record["scope"]) is not None
            and isinstance(record["body"], str)
            and 1 <= len(record["body"]) <= 500
            and record["body"].isprintable()
            and isinstance(record["source"], str)
            and 1 <= len(record["source"]) <= 200
            and record["source"].isprintable()
            and date.fromisoformat(record["review_on"]) >= date(2000, 1, 1)
            and record["digest"] == _digest(record)
            and ID_RE.fullmatch(record.get("replaces") or "0" * 16) is not None
            and ("source_files" not in record or _valid_source_files(record["source_files"]))
            and ("analysis" not in record or _valid_analysis(record))
            and all(key not in record or (isinstance(record[key], str)
                    and 1 <= len(record[key]) <= MAX_CONDITION_CHARS
                    and record[key].isprintable()) for key in APPLICABILITY_FIELDS)
        )
    except (KeyError, TypeError, ValueError):
        return None
    return record if valid else None


def _existing(project: Path, record_id: str) -> tuple[Path, dict[str, Any]]:
    path = _record_path(project, record_id)
    record = read_record(path)
    if record is None:
        raise ValueError("memory record is missing or invalid")
    return path, record


def _exact_policy_reply(reply: object, expected: dict[str, Any]) -> dict[str, Any]:
    if (
        isinstance(reply, dict) and reply == expected
        and all(type(reply[k]) is type(expected[k]) for k in expected)
    ):
        return reply
    return expected


def _retire(project: Path, record_id: str, *, replaced_by: str = "") -> dict[str, Any]:
    path, record = _existing(project, record_id)
    now_ts = _timestamp()
    already = record["status"] == "retired"
    expected = {
        "already_retired": already,
        "write_needed": not already,
        "next_status": "retired",
        "set_retired_at": None if already else now_ts,
        "set_replaced_by": None if (already or not replaced_by) else replaced_by,
    }
    from support.native_probe_transport import NativeProbe

    reply = NativeProbe.request("--completion-probe", "memory-retire-policy", {
        "record_id": record["id"], "status": record["status"],
        "replaced_by": replaced_by if isinstance(replaced_by, str) else "",
        "retired_at": now_ts,
    })
    decision = _exact_policy_reply(reply, expected)
    if not decision["write_needed"]:
        return record
    record["status"] = decision["next_status"]
    record["retired_at"] = decision["set_retired_at"]
    if decision["set_replaced_by"]:
        record["replaced_by"] = decision["set_replaced_by"]
    _writable_store(project)
    atomic_write_json(path, record)
    return record


def _capture_sources(project, source_paths, content):
    if len(source_paths) > MAX_SOURCE_FILES:
        raise ValueError(f"at most {MAX_SOURCE_FILES} source paths are allowed")
    paths = tuple(dict.fromkeys(source_paths))
    files = []
    error = "source path must name a readable tracked repository-relative file without symlinks"
    if (type(source_paths) is tuple and 1 <= len(paths) <= 4
            and all(type(path) is str for path in source_paths)):
        from support.native_memory import NativeMemory, _BLOB_BINDING, _tracked_batch
        for start in range(0, len(paths), 2):
            batch = paths[start:start + 2]
            final = content is not None and start + len(batch) == len(paths)
            if (not _context_bound(NativeMemory.blob, _BLOB_BINDING)
                    or not all(_context_bound(globals().get(k), v) for k, v in _CAPTURE_SOURCE_BINDINGS.items())
                    or (len(batch) == 1 and not final) or not all(map(_valid_source_path, batch))):
                break
            fields = dict(content, source_files=files.copy()) if final else None
            result = _tracked_batch(project, batch, fields)
            if result is None:
                break
            if "invalid" in result:
                raise ValueError(error)
            files.extend(result["sources"])
            if len(result["sources"]) < len(batch):
                break
            if final:
                return files, result.get("digest")
    for path in paths[len(files):]:
        blob = _source_blob(project, path, tracked=True)
        if not blob:
            raise ValueError(error)
        files.append({"path": path, "blob": blob})
    return files, None


def _capture(project: Path, *, body: str, source: str, scope: str, review_on: str,
             replaces: str = "", source_paths: tuple[str, ...] = (),
             applies_when: str = "", not_when: str = "",
             analysis_question: str = "", analysis_context: str = "") -> dict[str, Any]:
    if re.search(r"\bauto[ _-]*memory\b|[.]claude[/\\]projects[/\\]", source, re.I):
        raise ValueError("cite independent project evidence instead of provider auto-memory")
    plain = (type(source_paths) is tuple
        and type(analysis_question) is str and not analysis_question
        and type(analysis_context) is str and not analysis_context and _capture_digest_profile())
    native_digest = None
    analysis_packet = None
    fused_analysis = (type(analysis_question) is str and type(analysis_context) is str
        and bool(analysis_question or analysis_context) and _capture_analysis_profile())
    if plain and not source_paths:
        body, source, conditions, native_digest = _capture_inputs(
            body,source,scope,review_on,applies_when,not_when,digest=True)
    elif fused_analysis:
        body, source, conditions, analysis_packet = _capture_inputs(
            body,source,scope,review_on,applies_when,not_when,analysis=(analysis_question,analysis_context))
    else:
        body, source, conditions = _capture_inputs(body,source,scope,review_on,applies_when,not_when)
    if replaces:
        _existing(project, replaces)
    content = None
    if (plain and source_paths and _capture_digest_profile()
            and all(type(value) is str for value in (body, source, scope, review_on, *conditions.values()))):
        content = dict(body=body, source=source, scope=scope, review_on=review_on, **conditions)
    source_files, source_digest = _capture_sources(project, source_paths, content)
    if source_files:
        native_digest = source_digest
    if fused_analysis and _capture_analysis_profile():
        if analysis_packet is None:
            analysis = _analysis_binding_reference(analysis_question,analysis_context)
        elif "invalid" in analysis_packet:
            raise ValueError(_ANALYSIS_BINDING_ERROR)
        else:
            analysis = analysis_packet["binding"]
    else:
        analysis = _analysis_binding(analysis_question, analysis_context)
    if analysis is not None:
        if not source_files:
            raise ValueError("analysis capture requires tracked source evidence")
        analysis["inputs"] = EvidenceInputs.capture(project.resolve(), [])
    _writable_store(project).mkdir(parents=True, exist_ok=True, mode=0o700)
    record_id = secrets.token_hex(8)
    record = {
        "schema_version": SCHEMA_VERSION,
        "id": record_id,
        "status": "active",
        "scope": scope,
        "body": body,
        "source": source,
        "review_on": review_on,
        "created_at": _timestamp(),
        **conditions,
    }
    if replaces:
        record["replaces"] = replaces
    if source_files:
        record["source_files"] = source_files
    if analysis is not None:
        record["analysis"] = analysis
    record["digest"] = (native_digest if native_digest is not None
        and analysis is None and _capture_digest_profile() else _digest(record))
    if not replaces and scope.startswith("rd_") and source.startswith("project: "):
        for existing in _recall(project, scope):
            if existing["status"] in {"active", "approved"} and existing["digest"] == record["digest"]:
                return existing
    # The new record is the commit point: recall already hides the record it
    # replaces, so an interrupted retire below never shows both.
    atomic_write_json(_record_path(project, record_id), record)
    if replaces:
        _retire(project, replaces, replaced_by=record_id)
    return record


def _capture_digest_profile():
    from support.native_memory_capture import NativeMemoryCapture, _INPUTS_BINDING
    encoder = getattr(json,"JSONEncoder",None)
    return (APPLICABILITY_FIELDS is _CONTEXT_APPLICABILITY
        and hashlib.sha256 is _CAPTURE_SHA256 and _context_bound(json.dumps,_CONTEXT_DUMPS)
        and encoder is _CONTEXT_ENCODER
        and getattr(encoder,"item_separator",None) is _CONTEXT_SEPARATORS[0]
        and getattr(encoder,"key_separator",None) is _CONTEXT_SEPARATORS[1]
        and all(_context_bound(getattr(encoder,name,None),mark) for name,mark in _CONTEXT_ENCODER_BINDINGS.items())
        and all(_context_bound(globals().get(name),mark) for name,mark in _CAPTURE_DIGEST_BINDINGS.items())
        and _context_bound(NativeMemoryCapture.inputs,_INPUTS_BINDING))


def _capture_analysis_profile():
    from support.native_memory_capture import NativeMemoryCapture, _INPUTS_BINDING
    from support import native_memory_analysis as owner
    return (all(_context_bound(globals().get(name),mark) for name,mark in _CAPTURE_ANALYSIS_BINDINGS.items())
        and _context_bound(NativeMemoryCapture.inputs,_INPUTS_BINDING)
        and all(getattr(owner,name,None) is value for name,value in owner._CAPTURE_GLOBALS.items())
        and all(_context_bound(getattr(owner.NativeMemoryAnalysis,name,None),mark)
                for name,mark in owner._CAPTURE_BINDINGS.items()))


def _capture_inputs(body, source, scope, review_on, applies_when, not_when, *, digest=False, analysis=None):
    if (date is _CONTEXT_DATE and SCOPE_RE is _CONTEXT_SCOPE
            and APPLICABILITY_FIELDS is _CONTEXT_APPLICABILITY
            and type(MAX_CONDITION_CHARS) is int and MAX_CONDITION_CHARS == 160
            and _context_bound(_capture_inputs_reference,_CAPTURE_INPUTS_BINDING)):
        from support.native_memory_capture import NativeMemoryCapture
        result = (NativeMemoryCapture.inputs(body,source,scope,review_on,applies_when,not_when,digest=True)
                  if digest else NativeMemoryCapture.inputs(body,source,scope,review_on,applies_when,not_when,analysis=analysis)
                  if analysis is not None else NativeMemoryCapture.inputs(body,source,scope,review_on,applies_when,not_when))
        if result is not None:
            if "invalid" in result:
                raise ValueError(_CAPTURE_INPUT_ERRORS[result["invalid"]])
            values = result["body"],result["source"],result["conditions"]
            return (*values,result["digest"]) if digest else (*values,result["analysis"]) if analysis is not None else values
    values = _capture_inputs_reference(body,source,scope,review_on,applies_when,not_when)
    return (*values,None) if digest or analysis is not None else values


_CAPTURE_INPUT_ERRORS = {
    "body":"memory body must be one line of 1–500 characters",
    "source":"source must be one line of 1–200 characters",
    "scope":"scope must be a reusable workflow slug",
    "review":"review date must be in the future",
    "conditions":"applicability conditions must be one line of 1–160 characters",
}


def _capture_inputs_reference(body, source, scope, review_on, applies_when, not_when):
    body, source = body.strip(), source.strip()
    if not (1 <= len(body) <= 500 and body.isprintable()):
        raise ValueError("memory body must be one line of 1–500 characters")
    if not (1 <= len(source) <= 200 and source.isprintable()):
        raise ValueError("source must be one line of 1–200 characters")
    if not SCOPE_RE.fullmatch(scope):
        raise ValueError("scope must be a reusable workflow slug")
    if date.fromisoformat(review_on) <= date.today():
        raise ValueError("review date must be in the future")
    conditions = {key: value.strip() for key, value in
                  zip(APPLICABILITY_FIELDS, (applies_when, not_when)) if value.strip()}
    if any(len(value) > MAX_CONDITION_CHARS or not value.isprintable()
           for value in conditions.values()):
        raise ValueError(f"applicability conditions must be one line of 1–{MAX_CONDITION_CHARS} characters")
    return body, source, conditions


def scan_records(project: Path) -> tuple[list[dict[str, Any]], int]:
    """Read the store once: every validated record and the count of rejected files."""
    directory = store_dir(project)
    from support.native_memory import NativeMemory
    native = NativeMemory.files("scan", directory)
    if native is not None:
        return native["records"], native["unreadable"]
    if not directory.is_dir() or directory.is_symlink():
        return [], 0
    records, unreadable = [], 0
    for path in ordered_paths(directory, "*.json"):
        record = read_record(path)
        if record is None:
            unreadable += 1
        else:
            records.append(record)
    return records, unreadable


def _recall(project: Path, scope: str, *, today: date | None = None,
            records: list[dict[str, Any]] | None = None, request: str = "",
            target_summary: str = "", target_paths: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    if not SCOPE_RE.fullmatch(scope):
        raise ValueError("invalid recall scope")
    today = today or date.today()
    if records is None:
        if (type(scope) is str and type(today) is date and type(request) is str
                and type(target_summary) is str and type(target_paths) in (tuple, list)
                and all(type(path) is str for path in target_paths)
                and _context_bound(scan_records, _STORE_SCAN_BINDING)):
            from support.native_memory import store_items
            selected = store_items("recall", store_dir(project), raw=True, scope=scope,
                today=today.isoformat(), context=[request, target_summary, *target_paths])
            if selected is not None:
                return selected
        records = scan_records(project)[0]
    from support.native_memory import NativeMemory
    selected = NativeMemory.recall(scope, today, records, request, target_summary, target_paths)
    if selected is not None:
        return selected
    return _recall_reference(scope, today, records, request, target_summary, target_paths)


def _recall_reference(scope, today, records, request="", target_summary="", target_paths=()):
    live = [record for record in records if record["status"] in RECALLABLE_STATUSES]
    # Replacement is durable even if retiring its predecessor was interrupted.
    # Retiring or replacing the successor must never resurrect invalidated advice.
    replaced = {record.get("replaces") for record in records}
    eligible = [
        record for record in live
        if record["id"] not in replaced
        and record["scope"] in {scope, "all"}
        and date.fromisoformat(record["review_on"]) > today
    ]
    context = " ".join((request, target_summary, *map(str, target_paths)))
    query = _terms(context)
    scores = _applicability_scores(eligible, query)
    if scores is None:
        scores = {item["id"]: _relevance(item, query) for item in eligible}
    # Empty slots are preferable to unrelated advice. Context-free inspection
    # still lists every eligible record; lexical matching is not a truth check.
    if context.strip():
        eligible = [item for item in eligible if scores[item["id"]] > 0]
    # Relevance comes first; ties and context-free calls retain the old order.
    eligible.sort(key=lambda item: (-scores[item["id"]], item["scope"] != scope,
                                    item["review_on"], item["id"]))
    return eligible


def _analysis_candidates(scope: str, binding: dict[str, str], records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if type(records) is list and not records:
        return []
    from support.native_memory_analysis import NativeMemoryAnalysis
    selected = NativeMemoryAnalysis.candidates(scope, binding, records)
    return selected if selected is not None else _analysis_candidates_reference(scope, binding, records)


def _analysis_candidates_reference(scope: str, binding: dict[str, str], records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [record for record in records if record["scope"] == scope and "analysis" in record
            and all(record["analysis"].get(key) == value for key, value in binding.items())]


def _analysis_lookup(project, scope, question, context):
    from support import native_memory_analysis as owner
    from support.native_memory import store_items
    output = (_context_bound(_analysis_selection, _ANALYSIS_SELECTION_BINDING)
            and _context_bound(store_items, owner._STORE_ITEMS_BINDING)
            and _context_bound(owner.project_output, owner._OUTPUT_BINDING)
            and _context_bound(owner.NativeMemoryAnalysis._request, owner._CAPTURE_BINDINGS["_request"])
            and APPLICABILITY_FIELDS is _CONTEXT_APPLICABILITY and _default_context_encoder())
    attempted = False
    if (output and _analysis_profile(scope) and _context_bound(scan_records, _STORE_SCAN_BINDING)
            and _capture_analysis_profile() and all(type(v) is str and 0 < len(v) <= 300
                and v.isprintable() and v.strip() for v in (question, context))):
        query = {"question": question, "context": context}
        compact = (_context_bound(_source_status, _CONTEXT_BINDINGS["_source_status"])
                   and _context_bound(owner.store_output, owner._STORE_OUTPUT_BINDING))
        selected, rows = owner.store_output(store_dir(project), scope, date.today(), query, query=True,
                                            **({"recall_only":True} if compact else {}))
        if selected is not None and (not compact or all(_valid_source_files(row.get("source_files"))
                                                        for row in selected)):
            return selected, rows
        attempted = True
    binding = _analysis_binding(question, context)
    if binding is None:
        raise ValueError("analysis recall requires a question and context")
    if output:
        return _analysis_read(project, scope, binding, output=True, store_attempted=attempted)
    return _analysis_selection(project, scope, binding), None


def _analysis_recall(project: Path, scope: str, question: str, context: str) -> list[dict[str, Any]]:
    from support import native_memory_analysis as owner
    candidates, projected = _analysis_lookup(project, scope, question, context)
    if not candidates:
        return []
    try:
        inputs = EvidenceInputs.capture(project.resolve(), [])
    except (OSError, ValueError, RuntimeError):
        return []  # Unavailable inputs never mean unchanged inputs.
    if type(projected) is dict:
        positions = None
        if type(inputs) is str:
            positions = projected["groups"].get(inputs)
            if not positions:
                return []
        if "plans" in projected:
            rows = owner._restore_plans(projected["plans"], candidates, positions=positions)
        else:
            rows = projected["rows"]
            if positions is not None:
                rows = [rows[i] for i in positions]
        if positions is not None:
            candidates = [candidates[i] for i in positions]
        projected = owner._matching_rows({"rows":rows}, candidates)
    elif _context_bound(_source_status, _CONTEXT_BINDINGS["_source_status"]):
        from support.native_memory_status import filter_analysis_snapshots
        candidates, projected = filter_analysis_snapshots(candidates, projected, inputs)
        if not candidates:
            return []
    if APPLICABILITY_FIELDS is not _CONTEXT_APPLICABILITY or not _default_context_encoder():
        projected = None
    elif projected is None:
        projected = owner.project_output(candidates)
    from support.native_memory_status import analysis_charge, fresh_analysis
    result, used = [], 2
    batch = (projected is not None and type(MAX_RECALL_ITEMS) is int
             and _context_bound(_source_status, _CONTEXT_BINDINGS["_source_status"]))
    budget = (lambda: (MAX_RECALL_ITEMS - len(result), used, MAX_RECALL_CHARS)) if batch else None
    for record, index, charge in fresh_analysis(project, candidates, inputs, _source_status, budget, projected,
                                                resume=_source_checks if batch else None):
        if projected is None:
            item, size = _analysis_output_reference(record)
        else:
            item, size = projected[index]["item"], projected[index]["size"]
        if charge is None:
            charge = analysis_charge(size, used, MAX_RECALL_CHARS)
            if charge is None:
                continue
        result.append(item)
        used += charge
        if len(result) == MAX_RECALL_ITEMS:
            break
    return result


def _analysis_output_reference(record):
    item = {key: record[key] for key in ("id", "digest", "body", "source", *APPLICABILITY_FIELDS)
            if key in record}
    item["analysis_status"] = "candidate_only"
    return item, len(json.dumps(item, ensure_ascii=False))


def _analysis_selection(project, scope, binding):
    return _analysis_read(project, scope, binding, output=False)[0]


def _analysis_profile(scope):
    trusted = (date is _CONTEXT_DATE and SCOPE_RE is _CONTEXT_SCOPE
               and RECALLABLE_STATUSES is _ANALYSIS_SELECTION_STATUSES
               and all(_context_bound(globals().get(name), mark)
                       for name, mark in _ANALYSIS_SELECTION_BINDINGS.items()))
    return trusted and type(scope) is str and SCOPE_RE.fullmatch(scope)


def _analysis_read(project, scope, binding, *, output, store_attempted=False):
    if _analysis_profile(scope):
        from support.native_memory import store_items
        if not store_attempted and _context_bound(scan_records, _STORE_SCAN_BINDING):
            if output:
                from support.native_memory_analysis import store_output
                selected, rows = store_output(store_dir(project), scope, date.today(), binding)
            else:
                selected = store_items("analysis", store_dir(project),
                    scope=scope, today=date.today().isoformat(), binding=binding)
                rows = None
            if selected is not None:
                return selected, rows
        from support.native_memory_analysis import NativeMemoryAnalysis
        today = date.today()
        records = scan_records(project)[0]
        rows = [] if output else None
        selected, attempted = NativeMemoryAnalysis.shortlist(scope, today, records, binding, output_rows=rows)
        if selected is not None:
            return selected, rows or None
        if attempted:
            ranked = _recall_reference(scope, today, records)
            return _analysis_candidates_reference(scope, binding, ranked), None
        return _analysis_candidates(scope, binding, _recall(project, scope, today=today, records=records)), None
    return _analysis_candidates(scope, binding, _recall(project, scope)), None


def _previously(record: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> dict[str, str]:
    """The body this record replaced, cut to one bounded line, or nothing."""
    previous = by_id.get(record.get("replaces") or "")
    if previous is None:
        return {}
    body = previous["body"]
    if len(body) > MAX_PREVIOUS_CHARS:
        body = body[: MAX_PREVIOUS_CHARS - 1] + "…"
    return {"previously": body}


def _history_member(packet, record_id):
    """Accept a checked older member only on a full, connected newest-first window."""
    from support.native_memory import _history_rows
    if type(packet) is not dict or set(packet) not in ({"items"}, {"items", "member"}):
        return False
    rows = packet["items"]
    if not _history_rows(rows, _HISTORY_FIELDS) or len(rows) > MAX_HISTORY_ITEMS:
        return False
    ids = {row["id"] for row in rows}
    if "member" not in packet:
        return record_id in ids
    member = packet["member"]
    prior = rows[-1].get("replaces")
    return (type(member) is dict and set(member) == {"id", "offset"} and member["id"] == record_id
            and type(member["offset"]) is int and member["offset"] >= MAX_HISTORY_ITEMS
            and len(ids) == MAX_HISTORY_ITEMS and record_id not in ids and all(map(ID_RE.fullmatch, ids))
            and type(prior) is str and ID_RE.fullmatch(prior) and prior not in ids
            and (member["offset"] == MAX_HISTORY_ITEMS) == (prior == record_id)
            and all(row.get("replaces") == older["id"] for row, older in zip(rows, rows[1:])))


def _history(project: Path, record_id: str, *, store_attempted: bool = False) -> list[dict[str, Any]]:
    """The replacement chain through `record_id`, newest first; read-only.

    Any id in the chain names the whole chain. A missing or unreadable link,
    or a cycle, ends the walk instead of failing it.
    """

    from support.native_memory_history import NativeMemoryHistory, _SELECT_BINDING
    projected = (APPLICABILITY_FIELDS is _HISTORY_APPLICABILITY
                 and _context_bound(_history_fields, _HISTORY_PROJECTION_BINDING)
                 and _context_bound(NativeMemoryHistory.select, _SELECT_BINDING))
    if (not store_attempted and projected and type(record_id) is str
            and _context_bound(scan_records, _STORE_SCAN_BINDING)
            and all(_context_bound(globals().get(name), mark) for name, mark in _HISTORY_READ_BINDINGS.items())):
        from support.native_memory import store_profile
        path = _record_path(project, record_id)
        packet = store_profile("history", path.parent, record_id=record_id, fields=_HISTORY_FIELDS, require_record=True)
        if _history_member(packet, record_id):
            return packet["items"]
    _existing(project, record_id)
    records = scan_records(project)[0]
    selected = (NativeMemoryHistory.select(record_id, records, fields=_HISTORY_FIELDS) if projected
                else NativeMemoryHistory.select(record_id, records))
    if selected is not None:
        return selected if projected else [_history_fields(record) for record in selected]
    return _history_reference(record_id, records)


def _history_fields(record: dict[str, Any]) -> dict[str, Any]:
    return {key: record[key] for key in
            ("id", "status", "body", "source", "created_at", "retired_at", "replaces", *APPLICABILITY_FIELDS)
            if key in record}


def _history_reference(record_id: str, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {record["id"]: record for record in records}
    # The replacement is durable before retiring its predecessor writes replaced_by.
    following = {record["replaces"]: record["id"] for record in by_id.values()
                 if record.get("replaces")}
    newest, seen = record_id, {record_id}
    while ((later := by_id[newest].get("replaced_by") or following.get(newest)) in by_id
           and later not in seen):
        newest = later
        seen.add(later)
    chain, current, seen = [], newest, set()
    while current in by_id and current not in seen and len(chain) < MAX_HISTORY_ITEMS:
        seen.add(current)
        record = by_id[current]
        chain.append(_history_fields(record))
        current = record.get("replaces") or ""
    return chain


def _context_fields(record, by_id):
    return {**{key: record[key] for key in ("id", "body", "source", "review_on")},
            **{key: record[key] for key in APPLICABILITY_FIELDS if key in record},
            **_previously(record, by_id)}


def _prepare_ranked_window(selection):
    start, costs = selection["window"]
    parents = {row["id"]:row for row in selection["parents"]}
    selected = selection["selected"]
    bases = [json.dumps(_context_fields(record, parents), ensure_ascii=False)
             for record in selected[:len(costs)]]
    # A mismatched width cannot authorize reading ahead. Keep the ordinary
    # lazy renderer with its original ranked rows and predecessor lookup.
    widths = list(map(len, bases))
    valid = widths == costs and sum(costs[:start]) <= MAX_RECALL_CHARS
    expected = {"prefix": start if valid else None}
    from support.native_probe_transport import NativeProbe

    if NativeProbe.available():
        reply = NativeProbe.request("--completion-probe", "memory-recall-window", {
            "start": start, "costs": costs, "widths": widths, "budget": MAX_RECALL_CHARS,
        })
        start = _exact_policy_reply(reply, expected)["prefix"]
    else:
        start = expected["prefix"]
    if start is None:
        return selection
    return dict(selection, selected=selected[start:], prefix=["- "+base for base in bases[:start]],
                bases=bases[start:])


def _recall_lines_reference(project: Path, scope: str, *,
                 records: list[dict[str, Any]] | None = None, request: str = "",
                 target_summary: str = "", target_paths: tuple[str, ...] = (),
                 _selected=None, _prefix=(), _bases=None) -> list[str]:
    """Render bounded, explicitly non-authoritative context for a start result.

    `records` lets a caller that already scanned the store reuse that read.
    """
    lines = list(_prefix)
    size = sum(len(line) - 2 for line in lines)
    blobs: dict[str, str] = {}
    if records is None:
        records = scan_records(project)[0]
    by_id = {record["id"]: record for record in records}
    selected = (_recall(project, scope, records=records, request=request,
                        target_summary=target_summary, target_paths=target_paths)
                if _selected is None else _selected)
    # A multi-line request may have only one slot left after a prepared
    # prefix. Keep the original single-item path for an explicit limit of one.
    if _bases and MAX_RECALL_ITEMS > 1:
        from support.native_memory_status import NativeMemoryStatus
        consumed, rendered = NativeMemoryStatus.context(
            project, selected, _bases, MAX_RECALL_ITEMS - len(lines), MAX_RECALL_CHARS - size, blobs)
        if consumed:
            selected, _bases = selected[consumed:], _bases[consumed:]
            lines.extend(rendered)
            size += sum(len(line) - 2 for line in rendered)
    for index, record in enumerate(selected):
        if len(lines) >= MAX_RECALL_ITEMS:
            break
        prepared = _bases is not None and index < len(_bases)
        if not prepared:
            fields = _context_fields(record, by_id)
            payload = json.dumps(fields, ensure_ascii=False)
        else:
            payload = _bases[index]
        # Charge the base before reading files, then include the workspace suffix.
        if size + len(payload) > MAX_RECALL_CHARS:
            continue
        status = _source_status(project, record, blobs)
        if not prepared:
            payload = json.dumps({**fields, **status}, ensure_ascii=False)
        elif status:
            payload = payload[:-1] + ", " + json.dumps(status, ensure_ascii=False)[1:]
        if size + len(payload) > MAX_RECALL_CHARS:
            # Skip the oversized record so a shorter one after it still fits.
            continue
        lines.append(f"- {payload}")
        size += len(payload)
    if not lines:
        return []
    return [_RECALL_HEADER, *lines]


def recall_lines(project: Path, scope: str, *,
                 records: list[dict[str, Any]] | None = None, request: str = "",
                 target_summary: str = "", target_paths: tuple[str, ...] = ()) -> list[str]:
    """Recall bounded reference context in one native selection/projection pass."""
    trusted = (date is _CONTEXT_DATE and SCOPE_RE is _CONTEXT_SCOPE
               and _default_context_encoder()
               and APPLICABILITY_FIELDS is _CONTEXT_APPLICABILITY
               and all(_context_bound(globals().get(name), mark)
                       for name, mark in _CONTEXT_BINDINGS.items()))
    selected = None
    if trusted and type(scope) is str and SCOPE_RE.fullmatch(scope):
        from support.native_memory_context import NativeMemoryContext
        today = date.today()
        limits = {"items":MAX_RECALL_ITEMS, "chars":MAX_RECALL_CHARS, "previous":MAX_PREVIOUS_CHARS}
        if records is None:
            if _context_bound(scan_records, _STORE_SCAN_BINDING):
                lines = NativeMemoryContext.store_lines(store_dir(project), scope, today, request,
                                                        target_summary, target_paths, limits)
                if type(lines) is dict:
                    rows = lines["selected"]
                    if all("source_files" not in row or _valid_source_files(row["source_files"])
                           for row in rows):
                        previous = [{"id":key, "body":body} for key, body in lines["previous"].items()]
                        return _recall_lines_reference(project, scope, records=previous, _selected=rows,
                                                       _prefix=lines.get("prefix", ()), _bases=lines.get("bases"))
                elif lines is not None:
                    return [_RECALL_HEADER, *lines] if lines else []
            records = scan_records(project)[0]
        lines, attempted = NativeMemoryContext.render(scope, today, records, request,
            target_summary, target_paths, limits, valid_files=_valid_source_files)
        if type(lines) is dict:
            if "window" in lines:
                lines = _prepare_ranked_window(lines)
            return _recall_lines_reference(project, scope, records=lines.get("parents", records),
                                           _selected=lines["selected"], _prefix=lines.get("prefix", ()),
                                           _bases=lines.get("bases"))
        if lines is not None:
            return [_RECALL_HEADER, *lines] if lines else []
        if attempted:
            # A declined fused request must not start a second ranking process.
            selected = _recall_reference(scope, today, records, request, target_summary, target_paths)
    return _recall_lines_reference(project, scope, records=records, request=request,
        target_summary=target_summary, target_paths=target_paths, _selected=selected)


def _default_context_encoder():
    return (_context_bound(json.dumps, _CONTEXT_DUMPS)
            and json.JSONEncoder is _CONTEXT_ENCODER
            and json.JSONEncoder.item_separator is _CONTEXT_SEPARATORS[0]
            and json.JSONEncoder.key_separator is _CONTEXT_SEPARATORS[1]
            and all(_context_bound(getattr(json.JSONEncoder, name), mark)
                    for name, mark in _CONTEXT_ENCODER_BINDINGS.items()))


def _context_binding(func):
    if type(func) is not FunctionType:
        return None, None, None, {}
    return func, func.__code__, func.__defaults__, dict(func.__kwdefaults__ or {})


def _context_bound(func, mark):
    original, code, defaults, keywords = mark
    if original is None or func is not original or func.__code__ is not code or func.__defaults__ is not defaults:
        return False
    current = func.__kwdefaults__ or {}
    return (type(current) is dict and all(type(key) is str for key in current)
            and set(current) == set(keywords)
            and all(current[key] is value for key, value in keywords.items()))


_STORE_SCAN_BINDING = _context_binding(scan_records)
_CONTEXT_DATE = date
_CAPTURE_INPUTS_BINDING = _context_binding(_capture_inputs_reference)
_CAPTURE_SHA256 = hashlib.sha256
_CAPTURE_SOURCE_BINDINGS = {name: _context_binding(globals()[name]) for name in
                            ("_source_blob", "_valid_source_path")}
_CAPTURE_DIGEST_BINDINGS = {name:_context_binding(globals()[name]) for name in
    ("_digest","_capture_inputs","_capture_inputs_reference","_analysis_binding")}
_CAPTURE_ANALYSIS_BINDINGS = {name:_context_binding(globals()[name]) for name in
    ("_capture_inputs","_capture_inputs_reference","_analysis_binding","_analysis_binding_reference")}
_HISTORY_APPLICABILITY = APPLICABILITY_FIELDS
_HISTORY_FIELDS = ("id", "status", "body", "source", "created_at", "retired_at", "replaces", *APPLICABILITY_FIELDS)
_HISTORY_PROJECTION_BINDING = _context_binding(_history_fields)
_HISTORY_READ_BINDINGS = {name:_context_binding(globals()[name]) for name in
                          ("_record_path", "_existing", "read_record")}
_CONTEXT_SCOPE = SCOPE_RE
_CONTEXT_APPLICABILITY = APPLICABILITY_FIELDS
_CONTEXT_DUMPS = _context_binding(json.dumps)
_CONTEXT_ENCODER = json.encoder.JSONEncoder
_CONTEXT_SEPARATORS = (_CONTEXT_ENCODER.item_separator, _CONTEXT_ENCODER.key_separator)
_CONTEXT_ENCODER_BINDINGS = {name:_context_binding(getattr(_CONTEXT_ENCODER, name))
                             for name in ("__init__", "encode", "iterencode")}
_CONTEXT_BINDINGS = {name:_context_binding(globals()[name])
                     for name in ("_recall", "_previously", "_source_status")}
_ANALYSIS_SELECTION_STATUSES = RECALLABLE_STATUSES
_ANALYSIS_SELECTION_BINDING = _context_binding(_analysis_selection)
_ANALYSIS_SELECTION_BINDINGS = {name:_context_binding(globals()[name]) for name in
    ("_recall", "_recall_reference", "_analysis_candidates", "_analysis_candidates_reference", "_terms", "_relevance")}


def _cli_sorted_object(pairs):
    if any(a[0] >= b[0] for a,b in zip(pairs, pairs[1:])):
        raise ValueError("unsorted or duplicate memory fields")
    return dict(pairs)


def _cli_source_groups(groups):
    if type(groups) is not list or not groups:
        return False
    seen = set()
    for files in groups:
        if not _valid_source_files(files):
            return False
        seen.add(tuple((item["path"], item["blob"]) for item in files))
    return len(seen) == len(groups)


def _cli_source_text(project, packet):
    from support.native_memory_status import NativeMemoryStatus

    rows = packet["source_rows"]
    if type(rows) is not list or not rows:
        return None
    slots = packet.get("source_slots",range(len(rows)))
    if "source_slots" in packet and (type(slots) is not list or len(slots) != len(rows)):
        return None
    groups = packet.get("source_groups")
    if "source_groups" in packet and ("source_slots" not in packet or not _cli_source_groups(groups)):
        return None
    boundary = "source_files" if groups is not None else "source_status"
    checks = []
    for row, slot in zip(rows,slots):
        if type(row) is not list or len(row) != 2:
            return None
        text, state = row
        if (type(text) is not str or not text.startswith("{") or not text.endswith("}")
                or "\n" in text or "\r" in text):
            return None
        try:
            item = json.loads(text, object_pairs_hook=_cli_sorted_object)
        except (ValueError, RecursionError):
            return None
        if type(item.get("id")) is not str:
            return None
        if state is None:
            if "source_files" in item or "source_slots" in packet and slot is not None:
                return None
            if "source_slots" not in packet:
                checks.append(({}, {}))
        else:
            if (type(state) is not str or state not in RECALLABLE_STATUSES
                    or any(key >= boundary for key in item)
                    or type(slot) is not int or not 0 <= slot <= len(checks)):
                return None
            if groups is not None:
                if slot >= len(groups):
                    return None
                files = groups[slot]
            else:
                files = item.get("source_files")
                if not _valid_source_files(files):
                    return None
            if slot == len(checks):
                checks.append(({"source_files":files}, {}))
            elif groups is None and checks[slot][0].get("source_files") != files:
                return None
    if (not any(record for record, _ in checks)
            or groups is not None and len(groups) != len(checks)):
        return None
    # All rows must be valid before the first workspace read. The existing
    # callback only needs the source list, never the body or predecessor.
    statuses = NativeMemoryStatus.attach_sources(project, checks, _source_status, True)
    output, suffixes = [], {}
    for (text,state), slot in zip(rows,slots):
        if state is not None:
            key = (slot,state)
            if key not in suffixes:
                evidence = statuses[slot].copy()
                if groups is None:
                    del evidence["source_files"]
                evidence["status"] = state
                suffixes[key] = json.dumps(evidence, ensure_ascii=False, sort_keys=True)[1:]
            text = text[:-1] + ", " + suffixes[key]
        output.append(text)
    return "[" + ", ".join(output) + "]"


def _cli_recall(project, args):
    from support.native_memory import store_profile
    selected = None
    if SCOPE_RE.fullmatch(args.scope):
        render = (_default_context_encoder()
                  and _context_bound(_source_status, _CONTEXT_BINDINGS["_source_status"]))
        selected = store_profile("recall", store_dir(project),
            scope=args.scope, today=date.today().isoformat(),
            context=[args.request, args.target_summary, *args.target_path],
            **({"render": True, "prepare_sources": True} if render else {}))
        if render and type(selected) is str:
            return selected
        if (render and type(selected) is dict
                and set(selected) in ({"source_rows"},{"source_rows","source_slots"},
                                      {"source_rows","source_slots","source_groups"})):
            text = _cli_source_text(project, selected)
            if text is not None:
                return text
    if (type(selected) is dict and set(selected) == {"items"} and type(selected["items"]) is list
            and all(type(item) is list and len(item) == 2 and all(type(part) is dict for part in item)
                    and type(item[0].get("id")) is str
                    and (not item[1] or (set(item[1]) == {"previously"}
                         and type(item[1]["previously"]) is str
                         and len(item[1]["previously"]) <= MAX_PREVIOUS_CHARS))
                    for item in selected["items"])):
        from support.native_memory_status import NativeMemoryStatus
        return NativeMemoryStatus.attach_sources(project, selected["items"], _source_status,
            _context_bound(_source_status, _CONTEXT_BINDINGS["_source_status"]))
    records, blobs = scan_records(project)[0], {}
    from support.native_memory import NativeMemory, _RECALL_BINDING
    ranked = None
    parents = records
    today = None
    if (date is _CONTEXT_DATE and SCOPE_RE is _CONTEXT_SCOPE and type(args.scope) is str
            and SCOPE_RE.fullmatch(args.scope) and type(records) is list and type(args.target_path) in (list, tuple)
            and _context_bound(NativeMemory.recall, _RECALL_BINDING)
            and all(_context_bound(globals().get(name), mark) for name, mark in _CONTEXT_BINDINGS.items())):
        today = date.today()
        selected_parents, previous = [], {}
        ranked = NativeMemory.recall(args.scope, today, records, args.request, args.target_summary,
                                     tuple(args.target_path), parent_rows=selected_parents, previous=previous)
        if ranked is not None:
            parents = selected_parents
            has_sources = any(row.get("source_files") for row in ranked)
            if type(MAX_PREVIOUS_CHARS) is int and MAX_PREVIOUS_CHARS == 160 and (previous or has_sources):
                from support.native_memory_status import NativeMemoryStatus
                if previous:
                    fields = {key:{"previously":body} for key, body in previous.items()}
                    if not has_sources:
                        return [{**row, **fields.get(row.get("replaces"), {})} for row in ranked]
                    pairs = [(row, fields.get(row.get("replaces"), {})) for row in ranked]
                else:
                    by_id = {row["id"]:row for row in parents}
                    pairs = [(row, _previously(row, by_id)) for row in ranked]
                return NativeMemoryStatus.attach_sources(project, pairs, _source_status, True)
    by_id = {record["id"]: record for record in parents}
    if today is None:
        ranked = _recall(project, args.scope, records=records, request=args.request,
                         target_summary=args.target_summary, target_paths=tuple(args.target_path))
    elif ranked is None:
        ranked = _recall_reference(args.scope, today, records, args.request,
                                   args.target_summary, tuple(args.target_path))
    return [{**record, **_previously(record, by_id), **_source_status(project, record, blobs)}
            for record in ranked]


def _scoped_candidates(scope, ranked):
    from support.native_probe_transport import NativeProbe

    expected = {"mask": "".join(
        "1" if (row["scope"] == scope and row["status"] != "pending" and "analysis" not in row
                and row["source"].startswith("project: ") and row.get("source_files")) else "0"
        for row in ranked
    )}
    reply = None
    try:
        if ranked and NativeProbe.available():
            rows = [{
                "scope": row["scope"], "status": row.get("status", ""), "analysis": "analysis" in row,
                "project_source": row.get("source", "").startswith("project: "),
                "backed": bool(row.get("source_files")),
            } for row in ranked]
            reply = NativeProbe.request("--completion-probe", "memory-scoped-recall", {
                "scope": scope, "rows": rows,
            })
    except (OSError, RuntimeError, ValueError):
        pass
    mask = _exact_policy_reply(reply, expected)["mask"]
    return [row for row, flag in zip(ranked, mask) if flag == "1"]


def _scope_admission(args):
    from support.native_probe_transport import NativeProbe

    errors = {
        "conflict": "role/domain cannot be combined with --scope or analysis",
        "slug": "provide both --role and --domain as lowercase slugs of up to 18 characters",
        "source": "scoped memory requires a project source and tracked --source-path",
    }
    conflict = bool(args.scope is not None or args.analysis_question or args.analysis_context)
    role, domain = args.role or "", args.domain or ""
    capture = args.command == "capture"
    path = capture and bool(args.source_path)
    source = path and bool(args.source.strip())
    error = None
    if conflict:
        error = "conflict"
    elif not all(re.fullmatch(r"[a-z][a-z0-9-]{0,17}", name) for name in (role, domain)):
        error = "slug"
    elif capture and not source:
        error = "source"
    expected = {"scope": None if error else f"rd_{role}_{domain}", "error": error}
    reply = None
    try:
        if NativeProbe.available():
            reply = NativeProbe.request("--completion-probe", "memory-scope-admission", {
                "role": role, "domain": domain, "conflict": conflict, "capture": capture,
                "has_path": path, "has_source": source,
            })
    except (OSError, RuntimeError, TypeError, ValueError):
        pass
    plan = _exact_policy_reply(reply, expected)
    if plan["error"]:
        raise ValueError(errors[plan["error"]])
    return plan["scope"]


def _scoped_memory(project, args):
    scope = _scope_admission(args)
    if args.command == "capture":
        if args.replaces and _existing(project, args.replaces)[1]["scope"] != scope:
            raise ValueError("replacement must stay in the same role/domain")
        args.scope = scope
        args.source = "project: " + args.source.strip()
        return

    ranked = _recall(project, scope, request=args.request, target_summary=args.target_summary,
                     target_paths=tuple(args.target_path))
    items, blobs = [], {}
    for row in _scoped_candidates(scope, ranked):
        item = {key: row[key] for key in ("id", "body", "source", *APPLICABILITY_FIELDS) if key in row}
        if len(json.dumps([*items, item], ensure_ascii=False)) > MAX_RECALL_CHARS:
            continue
        if _source_status(project, row, blobs).get("source_status") == "unchanged":
            items.append(item)
            if len(items) == MAX_RECALL_ITEMS:
                break
    return items


def _memory_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    capture_parser = commands.add_parser("capture")
    capture_parser.add_argument("--source", required=True)
    capture_parser.add_argument("--scope")
    capture_parser.add_argument("--role")
    capture_parser.add_argument("--domain")
    capture_parser.add_argument("--review-on", required=True)
    capture_parser.add_argument("--replaces", default="")
    capture_parser.add_argument("--applies-when", default="", help="verified applicability condition, at most 160 characters")
    capture_parser.add_argument("--not-when", default="", help="known exception, at most 160 characters; not used for ranking")
    capture_parser.add_argument("--source-path", action="append", default=[],
                                help="tracked repository-relative evidence file; repeat up to four times")
    capture_parser.add_argument("--analysis-question", default="")
    capture_parser.add_argument("--analysis-context", default="", help="explicit assumptions and external/toolchain inputs")
    # Former review step, kept so older instructions still run; it changes nothing.
    approve_parser = commands.add_parser("approve")
    approve_parser.add_argument("id")
    approve_parser.add_argument("--digest", default="")
    retire_parser = commands.add_parser("retire")
    retire_parser.add_argument("id")
    recall_parser = commands.add_parser("recall")
    recall_parser.add_argument("--scope")
    recall_parser.add_argument("--role")
    recall_parser.add_argument("--domain")
    recall_parser.add_argument("--request", default="")
    recall_parser.add_argument("--target-summary", default="")
    recall_parser.add_argument("--target-path", action="append", default=[])
    recall_parser.add_argument("--analysis-question", default="")
    recall_parser.add_argument("--analysis-context", default="")
    # Read-only replacement chain through one record, newest first.
    history_parser = commands.add_parser("history")
    history_parser.add_argument("id")
    # Read-only review of the whole store; decisions go through capture and retire.
    consolidate_parser = commands.add_parser("consolidate")
    consolidate_parser.add_argument("--within-days", type=int, default=14)
    return parser


def _main(argv: list[str] | None = None) -> int:
    parser = _memory_parser()
    args = parser.parse_args(argv)
    project = args.project.resolve()
    try:
        if args.command in {"capture", "recall"}:
            if args.role is not None or args.domain is not None:
                scoped = _scoped_memory(project, args)
                if args.command == "recall":
                    print(json.dumps(scoped, ensure_ascii=False, sort_keys=True))
                    return 0
            elif args.scope is None:
                args.scope = "all"
        if args.command == "capture":
            result = _capture(project, body=sys.stdin.read(), source=args.source,
                              scope=args.scope, review_on=args.review_on,
                              replaces=args.replaces, source_paths=tuple(args.source_path),
                              applies_when=args.applies_when, not_when=args.not_when,
                              analysis_question=args.analysis_question, analysis_context=args.analysis_context)
        elif args.command == "approve":
            from support.native_memory import store_profile
            native = store_profile("approve", _record_path(project, args.id))
            if type(native) is dict and set(native) == {"text"} and type(native["text"]) is str:
                print(native["text"])
                return 0
            if type(native) is dict and set(native) == {"missing"} and native["missing"] is True:
                raise ValueError("memory record is missing or invalid")
            result = _existing(project, args.id)[1]
        elif args.command == "retire":
            from support.native_probe_transport import NativeProbe

            valid_id = ID_RE.fullmatch(args.id) is not None
            expected = {"valid": valid_id, "mode": "retire", "mutating": True,
                        "error": None if valid_id else "invalid memory id"}
            verdict = _exact_policy_reply(
                NativeProbe.request("--completion-probe", "memory-cli-guard", {"command": "retire", "record_id": args.id}),
                expected,
            )
            if not verdict["valid"]:
                raise ValueError(verdict["error"])
            result = _retire(project, args.id)
        elif args.command == "history":
            from support.native_memory import store_items
            result = store_items("history", _record_path(project, args.id).parent,
                record_id=args.id, fields=_HISTORY_FIELDS,
                **({"render": True} if _default_context_encoder() else {}))
            if result is None:
                result = _history(project, args.id, store_attempted=True)
        elif args.command == "consolidate":
            # Imported here: the rules module imports this one.
            from agent_project_memory_consolidate import _read_report

            result = _read_report(project, None, args.within_days, render=_default_context_encoder())
        elif args.analysis_question or args.analysis_context:
            from support.native_probe_transport import NativeProbe

            mixed = bool(args.request or args.target_summary or args.target_path)
            expected = {
                "valid": not mixed, "mode": "analysis", "mutating": False,
                "error": "analysis lookup cannot be mixed with lexical recall options" if mixed else None,
            }
            verdict = _exact_policy_reply(
                NativeProbe.request("--completion-probe", "memory-cli-guard", {
                    "command": "recall",
                    "has_analysis_question": bool(args.analysis_question),
                    "has_analysis_context": bool(args.analysis_context),
                    "has_request": bool(args.request),
                    "has_target_summary": bool(args.target_summary),
                    "has_target_paths": bool(args.target_path),
                }),
                expected,
            )
            if not verdict["valid"]:
                raise ValueError(verdict["error"])
            result = _analysis_recall(project, args.scope, args.analysis_question, args.analysis_context)
        else:
            result = _cli_recall(project, args)
    except (OSError, ValueError) as error:
        parser.exit(2, f"project memory: {error}\n")
    if args.command in {"history", "recall", "consolidate"} and type(result) is str:
        print(result)
    else:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
