"""Pinned Wikimap adapter for Moru Core document discovery.

Only deterministic indexing and read-only search are exposed here.
Hook installation, migration, semantic notes, and source edits stay outside
this boundary.
"""

from __future__ import annotations

import hashlib
import json
import locale
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence
from support.project_tree import PRUNED_DIRECTORIES, iter_project_files
from support.stage_timing import stage
from support.global_state import project_state_dir_target
from support.native_probe_transport import NativeProbe
from workflow_gate_policy import READ_ONLY_LOOKUP


WIKIMAP_VERSION = "1.5.0"
WIKIMAP_COMMIT = "ede03cd8ddb545b6b538237509516948fdf00174"
WIKIMAP_SHA256 = "0322cd07037f33d8f7a42a84ced4ba8a10bc9d3829cc4b0faea4b1a566c4ea4d"
WIKIMAP_SCRIPT = Path(__file__).resolve().parent / "third_party" / "wikimap" / "wikimap.py"
WIKIMAP_TIMEOUT_SECONDS = 15
WIKIMAP_IGNORES = (
    ".moru",
    "scripts/.moru",
    "scripts/third_party",
)
_NATIVE_WIKIMAP_IGNORES = WIKIMAP_IGNORES
# These sets mirror the pinned vendor's ``INDEX_EXTS``, ``IGNORE_DIRS`` and
# generated ``MAP.md`` exclusion. They are part of the adapter's versioned
# contract: changing the pinned source already requires updating its checksum,
# and a changed parser input boundary must update these sets at the same time.
_WIKIMAP_INDEX_EXTENSIONS = frozenset(
    ".adoc .gif .htm .html .jpeg .jpg .md .org .pdf .png .rst .svg .txt .webp".split()
)
_WIKIMAP_BUILTIN_IGNORED_DIRECTORIES = frozenset(
    ".claude .github .obsidian .trash __pycache__ .venv node_modules venv".split()
)

# What the signature walks has to match what the index can read: the same CLI
# ignores the update is given, the vendor's built-in directory ignores, and
# `.git`/`.wikimap`, whose own churn is not a corpus change. The walk may still
# encounter other files, but `_corpus_signature` hashes only indexable types.
# Before that suffix check existed, editing Python or merely creating a `.pyc`
# invalidated the receipt and paid for an unnecessary update subprocess.
_PRUNED_FOR_INDEX = frozenset(
    {
        *PRUNED_DIRECTORIES,
        *_WIKIMAP_BUILTIN_IGNORED_DIRECTORIES,
        *WIKIMAP_IGNORES,
        ".wikimap",
    }
)


@dataclass(frozen=True)
class WikimapSearchResult:
    """Structured result of one pinned Wikimap query."""

    results: list[dict[str, object]]
    weak: bool = False
    partial: bool = False
    fused: bool = False
    error: str = ""

    @property
    def available(self) -> bool:
        return not self.error


class _ProjectedWikimapSearch(subprocess.CompletedProcess):
    def __init__(self, command: list[str], projection: dict):
        super().__init__(command, 0, stdout="", stderr="")
        self.projection = projection


def search_wikimap(
    root: Path, queries: Sequence[str], max_results: int, *, receipt: Path | None = None,
) -> WikimapSearchResult:
    """Refresh the local index once per process and search it as JSON.

    `receipt` places the refresh receipt for a corpus that has no run state of
    its own, such as an organization guide checkout, in the caller's state.
    """
    normalized_queries = [query.strip() for query in queries if query.strip()]
    if not normalized_queries or max_results <= 0:
        return WikimapSearchResult(results=[])

    root = root.resolve()
    error = _validate_vendor_source()
    if error:
        return WikimapSearchResult(results=[], error=error)

    if READ_ONLY_LOOKUP.get():
        signature = _corpus_signature(root)
        error = (
            "" if signature and _index_receipt(root, receipt) == signature else
            "read-only lookup requires an existing current index; using local fallback"
        )
    else:
        error = _ensure_index(str(root), str(receipt or ""))
    if error:
        return WikimapSearchResult(results=[], error=error)

    command = [
        sys.executable,
        str(WIKIMAP_SCRIPT),
        "--root",
        str(root),
        "search",
        "--json",
        "-n",
        str(max_results),
        *normalized_queries,
    ]
    # Reported apart from `wikimap_index`: refreshing the index and querying
    # it are two subprocesses with different reasons to be slow, and a single
    # number for the pair cannot say which one to look at.
    with stage("wikimap_search"):
        completed, error = _run(command, root)
    if error:
        return WikimapSearchResult(results=[], error=error)

    if isinstance(completed, _ProjectedWikimapSearch):
        result = completed.projection
        rows = [row for row in result["results"] if row["path"] and _is_within_root(root, row["path"])]
        return WikimapSearchResult(results=rows, weak=result["weak"],
                                   partial=result["partial"], fused=result["fused"])

    try:
        payload = json.loads(completed.stdout)
    except (json.JSONDecodeError, TypeError):
        return WikimapSearchResult(results=[], error="wikimap returned invalid JSON")
    if not isinstance(payload, dict):
        return WikimapSearchResult(results=[], error="wikimap returned an invalid result object")

    return WikimapSearchResult(
        results=_safe_results(root, payload.get("results")),
        weak=bool(payload.get("weak")),
        partial=bool(payload.get("partial")),
        fused=bool(payload.get("fused")),
    )


def clear_wikimap_cache() -> None:
    """Force the next search to refresh its index, primarily for tests."""
    _ensure_index.cache_clear()


@lru_cache(maxsize=8)
def _ensure_index(root_text: str, receipt_text: str = "") -> str:
    """Refresh the index unless nothing it reads has changed.

    Wikimap's own update is incremental, but reaching that conclusion costs a
    Python start and a walk in a second process -- 90 ms of a 921 ms `start` on
    the reference machine, and near 290 ms on a cold one. Every hook is its own
    process, so the in-process cache above never saved the next one anything.

    The corpus signature is the same shape the document-graph cache uses: size
    and modification time per file, which is cheap next to reading them. It
    also covers the pinned tool and the ignore list, because a graph built by
    other code is not the graph this one would build.

    Every failure path ends in the refresh running: an unreadable signature, an
    unwritable receipt, a missing index. The cost of a needless refresh is the
    90 ms this avoids; the cost of a wrongly skipped one is a search that
    cannot see a document that exists.
    """

    root = Path(root_text)
    receipt = Path(receipt_text) if receipt_text else None
    # The stage covers the decision as well as the refresh, and is recorded
    # even when nothing runs. A skipped refresh that reported no stage at all
    # would read as one that was never attempted, and the point of these
    # numbers is to say which half of a search to look at.
    with stage("wikimap_index"):
        signature = _corpus_signature(root)
        if signature and _index_receipt(root, receipt) == signature:
            return ""
        command = [
            sys.executable,
            str(WIKIMAP_SCRIPT),
            "--root",
            str(root),
            "update",
            "--no-map",
        ]
        for ignored in WIKIMAP_IGNORES:
            command.extend(("--ignore", ignored))
        _completed, error = _run(command, root)
        if not error and signature:
            _record_index_receipt(root, signature, receipt)
        return error


def _receipt_path(root: Path, override: Path | None = None) -> Path | None:
    """The run-state cache, only where run state already exists.

    The selected state directory carries its own ignore file. A project that
    has never run a hook has no state directory to write into.
    """

    if override is not None:
        return override
    state = project_state_dir_target(root)
    return state / "cache" / "wikimap-index.json" if state.is_dir() else None


def _corpus_signature(root: Path) -> str:
    """Digest every input the index is built from, or "" when it cannot be."""

    if NativeProbe.available() and root.is_absolute():
        try:
            result = NativeProbe.request("--workflow-query-probe", "wikimap-index-signature", {
                "root": str(root),
                "pin": WIKIMAP_SHA256,
                "ignores": list(WIKIMAP_IGNORES),
                "pruned": sorted(_PRUNED_FOR_INDEX),
                "extensions": sorted(_WIKIMAP_INDEX_EXTENSIONS),
            })
        except UnicodeError:
            result = None
        signature = result.get("signature") if result is not None and set(result) == {"signature"} else None
        if isinstance(signature, str) and (
            not signature or len(signature) == 64 and all(c in "0123456789abcdef" for c in signature)
        ):
            return signature

    digest = hashlib.sha256()
    digest.update(WIKIMAP_SHA256.encode("utf-8"))
    for ignored in WIKIMAP_IGNORES:
        digest.update(f"\0ignore:{ignored}".encode("utf-8"))
    # Deleting the index is how a person asks for a rebuild, so its absence
    # ends the signature and the refresh runs. Its size and time are
    # deliberately not in the digest: the refresh writes that file, so a
    # signature describing it would never match the state it just recorded, and
    # the receipt would invalidate itself on the way out.
    if not (root / ".wikimap" / "index.db").exists():
        return ""
    try:
        ignore_control = root / ".wikimapignore"
        if ignore_control.exists():
            stat = ignore_control.stat()
            digest.update(
                f"\0.wikimapignore:{stat.st_size}:{stat.st_mtime_ns}".encode("utf-8")
            )
        else:
            digest.update(b"\0.wikimapignore:absent")
        for path in sorted(iter_project_files(root, pruned=_PRUNED_FOR_INDEX)):
            if (
                path.name == "MAP.md"
                or path.suffix.lower() not in _WIKIMAP_INDEX_EXTENSIONS
            ):
                continue
            stat = path.stat()
            relative = path.relative_to(root).as_posix()
            digest.update(f"\0{relative}:{stat.st_size}:{stat.st_mtime_ns}".encode("utf-8"))
    except (OSError, ValueError):
        return ""
    return digest.hexdigest()


def _index_receipt(root: Path, override: Path | None = None) -> str:
    path = _receipt_path(root, override)
    if path is None:
        return ""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if not isinstance(payload, dict):
        return ""
    recorded = payload.get("corpus_signature")
    return recorded if isinstance(recorded, str) else ""


def _record_index_receipt(root: Path, signature: str, override: Path | None = None) -> None:
    path = _receipt_path(root, override)
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_text(
            json.dumps({"corpus_signature": signature}, sort_keys=True), encoding="utf-8"
        )
        temporary.replace(path)
    except OSError:
        # A receipt that cannot be written costs the next hook a refresh, which
        # is the outcome this exists to make rarer, not a failure.
        return


def _validate_vendor_source() -> str:
    try:
        digest = hashlib.sha256(WIKIMAP_SCRIPT.read_bytes()).hexdigest()
    except OSError:
        return "pinned wikimap source is unavailable"
    if digest != WIKIMAP_SHA256:
        return "pinned wikimap source checksum does not match"
    return ""


def _run(command: list[str], root: Path) -> tuple[subprocess.CompletedProcess[str], str]:
    try:
        completed = _native_run(command, root)
        if completed is None:
            completed = subprocess.run(
                command,
                cwd=root,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=WIKIMAP_TIMEOUT_SECONDS,
                check=False,
            )
    except (OSError, subprocess.TimeoutExpired):
        return _empty_process(command), "wikimap process could not complete"
    if completed.returncode != 0:
        return completed, f"wikimap exited with status {completed.returncode}"
    return completed, ""


def _native_run(command: list[str], root: Path) -> subprocess.CompletedProcess[str] | None:
    if (command[:4] != [sys.executable, str(WIKIMAP_SCRIPT), "--root", str(root)]
            or type(WIKIMAP_TIMEOUT_SECONDS) is not int or WIKIMAP_TIMEOUT_SECONDS != 15
            or READ_ONLY_LOOKUP.get()
            or not NativeProbe.available()):
        return None
    encoding = "utf-8" if sys.flags.utf8_mode else locale.getpreferredencoding(False)
    if not all(Path(entry).is_absolute() for entry in os.get_exec_path()):
        return None
    interpreter = shutil.which("python3")
    try:
        if (encoding.lower() != "utf-8" or not interpreter
                or Path(interpreter).parent != Path(sys.executable).parent
                or not os.path.samefile(interpreter, sys.executable)):
            return None
    except OSError:
        return None
    operation = command[4:]
    update_args = ["update", "--no-map"]
    for ignored in _NATIVE_WIKIMAP_IGNORES:
        update_args.extend(("--ignore", ignored))
    update = operation == update_args
    packet_fields = {"root": str(root)}
    if not update:
        if len(operation) < 5 or operation[:3] != ["search", "--json", "-n"]:
            return None
        limit_text = operation[3]
        if len(limit_text) > 19 or not limit_text.isascii() or not limit_text.isdecimal():
            return None
        packet_fields.update(limit=int(limit_text), queries=operation[4:])
    packet = json.dumps(packet_fields, ensure_ascii=True).encode()
    if len(packet) > 1024 * 1024:
        return None
    launcher = Path.home() / ".moru/bin/moru-hook"
    argv = [str(launcher.with_name("moru-hook-native")), str(launcher), "--wikimap-search-probe"]
    argv.append("update-v1" if update else "search-results-v1")
    try:
        reply = subprocess.run(
            argv,
            input=packet, capture_output=True, timeout=WIKIMAP_TIMEOUT_SECONDS + 2,
            env={**os.environ, "MORU_HOME": str(Path(__file__).resolve().parents[1])},
        )
    except OSError:
        return None
    # 125 is the probe's pre-launch decline. Older launcher parsers may reject
    # the private option with 2. The new probe never exits with the vendor's code.
    if reply.returncode in (2, 125):
        return None
    value = _decode_native_run(reply)
    if value == {"failed": True} or (value is None and update):
        raise OSError("native Wikimap subprocess could not complete")
    if value is None:
        return None
    if "projection" in value:
        if update:
            raise OSError("native Wikimap update returned a search result")
        return _ProjectedWikimapSearch(command, value["projection"])
    stdout, stderr = (value[key].replace("\r\n", "\n").replace("\r", "\n")
                      for key in ("stdout", "stderr"))
    return subprocess.CompletedProcess(command, value["code"], stdout, stderr)


def _decode_native_run(reply):
    if reply.returncode or reply.stderr:
        return None
    try:
        value = json.loads(reply.stdout)
    except (ValueError, TypeError):
        return None
    if type(value) is not dict:
        return None
    if set(value) == {"failed"} and value["failed"] is True:
        return value
    if set(value) == {"projection"} and _valid_native_projection(value["projection"]):
        return value
    if (set(value) == {"code", "stdout", "stderr"} and type(value["code"]) is int
            and all(type(value[key]) is str for key in ("stdout", "stderr"))):
        return value
    return None


def _valid_native_projection(value):
    return (type(value) is dict and set(value) == {"weak", "partial", "fused", "results"}
            and all(type(value[key]) is bool for key in ("weak", "partial", "fused"))
            and type(value["results"]) is list
            and all(type(row) is dict and type(row.get("path")) is str for row in value["results"]))


def _empty_process(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(command, returncode=1, stdout="", stderr="")


def _safe_results(root: Path, value: Any) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    results: list[dict[str, object]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "")
        if not path or not _is_within_root(root, path):
            continue
        results.append(
            {
                "path": path,
                "line": int(item.get("line") or 0),
                "heading": str(item.get("heading") or ""),
                "score": float(item.get("score") or 0.0),
                "matched": [str(line) for line in item.get("matched", []) if isinstance(line, str)],
                "sources": str(item.get("sources") or ""),
            }
        )
    return results


def _is_within_root(root: Path, relative_path: str) -> bool:
    candidate = (root / relative_path).resolve()
    return candidate == root or root in candidate.parents


__all__ = [
    "WIKIMAP_COMMIT",
    "WIKIMAP_SCRIPT",
    "WIKIMAP_SHA256",
    "WIKIMAP_VERSION",
    "WikimapSearchResult",
    "clear_wikimap_cache",
    "search_wikimap",
]
