"""Deterministic exhaustive-scope manifest and 4-state ledger for all/every/to-the-end runs.

Owner: exhaustive-scope candidate enumeration and completion ledger (`exhaustive-manifest.json`).
Allowed imports: Python standard library, native transport and path inventory, checkout discard reconciliation, `agent_exhaustive_record` (lazily, for the command a failure names).
Forbidden imports: network, provider SDKs, prompt-based authorization inference.
Callers/tests: `agent_work_completion.work_completion_failures`, `agent_stop_continuation.continuation_reason`,
`agent_exhaustive_record.py` (its item-state command line),
`tests/test_agent_exhaustive_scope.py`, `tests/test_exhaustive_scope_native_callers.py`.
Verification: `python3 -m unittest tests.test_agent_exhaustive_scope tests.test_exhaustive_scope_native_callers`.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from support.native_probe_transport import NativeProbe
from support.path_inventory import ordered_paths

MANIFEST_FILENAME = "exhaustive-manifest.json"
VALID_STATUSES = ("unexamined", "verified_done", "preserved", "blocked")
_NATIVE_MAX_STDOUT_BYTES = 262_144
_NATIVE_MAX_ENTRIES = 4_096
_NATIVE_MAX_ITEM_ID_BYTES = 1_024
_NATIVE_MAX_STATUS_BYTES = 32
EXHAUSTIVE_KEYWORDS = (
    "전부",
    "모두",
    "싹다",
    "싹 다",
    "끝까지",
    "나머지",
    "전체",
    "all ",
    "every ",
    "to the end",
)


def _same_json(left: object, right: object) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same_json(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_exhaustive_policy(operation: str, payload: dict, expected: dict) -> dict:
    try:
        native = NativeProbe.request("--completion-probe", operation, payload)
    except OSError:
        return expected
    return native if isinstance(native, dict) and _same_json(native, expected) else expected


def _classify_request(text: str) -> dict:
    lower = (text or "").lower()
    normalized = " ".join(lower.split())
    is_exhaustive = bool(normalized) and any(keyword in normalized for keyword in EXHAUSTIVE_KEYWORDS)
    kind: str | None = None
    if is_exhaustive:
        if "워크트리" in lower or "worktree" in lower:
            kind = "worktrees"
        elif "브랜치" in lower or "branch" in lower:
            kind = "merged_branches"
        elif any(tok in lower for tok in ("페이지", "화면", "라우트", "page", "route", "screen")):
            kind = "route_pages"
    expected = {"is_exhaustive": is_exhaustive, "bootstrap_kind": kind}
    return _exact_exhaustive_policy("exhaustive-request-classify", {"text": text or ""}, expected)


def is_exhaustive_request(text: str) -> bool:
    """Return True when the user request explicitly asks for exhaustive/all-item completion."""
    return bool(_classify_request(text)["is_exhaustive"])


def _native_string_list(operation: str, payload: dict, key: str) -> list[str] | None:
    try:
        result = NativeProbe.request("--completion-probe", operation, payload)
    except OSError:
        return None
    if not isinstance(result, dict) or set(result) != {key}:
        return None
    items = result[key]
    if (
        not isinstance(items, list)
        or len(items) > _NATIVE_MAX_ENTRIES
        or any(not isinstance(item, str) for item in items)
    ):
        return None
    return items


def _native_worktrees(stdout: str) -> list[str] | None:
    if len(stdout.encode("utf-8")) > _NATIVE_MAX_STDOUT_BYTES:
        return None
    # Older readers must decline structured records before trimming paths.
    key = "porcelain_z" if "\0" in stdout else "porcelain_lf" if stdout.endswith("\n\n") else "stdout"
    return _native_string_list("exhaustive-worktree-porcelain", {key: stdout}, "worktrees")


def _native_merged_branches(stdout: str, *, marked: bool = False) -> list[str] | None:
    if len(stdout.encode("utf-8")) > _NATIVE_MAX_STDOUT_BYTES:
        return None
    # Older readers strip names and split on Unicode separators. Let them
    # decline both exact Git formats instead of returning incomplete lists.
    key = "branch_lines" if marked else "merged_z" if "\0" in stdout else "stdout"
    return _native_string_list("exhaustive-merged-branches", {key: stdout}, "branches")


def _native_manifest_batch(items: dict, cap: int) -> list[str] | None:
    if cap < 1 or cap > _NATIVE_MAX_ENTRIES or len(items) > _NATIVE_MAX_ENTRIES:
        return None
    entries: list[list[str]] = []
    expected: list[str] = []
    for item_id, entry in items.items():
        if not isinstance(item_id, str) or len(item_id.encode("utf-8")) > _NATIVE_MAX_ITEM_ID_BYTES:
            return None
        if isinstance(entry, dict):
            status = entry.get("status")
            if isinstance(status, str):
                if len(status.encode("utf-8")) > _NATIVE_MAX_STATUS_BYTES:
                    return None
                entries.append([item_id, status])
                if status == "unexamined" and len(expected) < cap:
                    expected.append(item_id)
    batch = _native_string_list(
        "exhaustive-manifest-batch",
        {"entries": entries, "limit": cap},
        "batch",
    )
    return batch if batch == expected else None


def enumerate_worktrees(project: Path) -> list[str]:
    """Deterministically list linked (non-primary) worktrees for a git repository."""
    command = ["git", "-C", str(project), "worktree", "list", "--porcelain"]
    # Binary capture avoids universal newline conversion inside a path.
    proc = subprocess.run([*command, "-z"], capture_output=True, check=False, timeout=10)
    if proc.returncode == 129:  # Older Git without worktree list -z.
        proc = subprocess.run(command, capture_output=True, check=False, timeout=10)
    if proc.returncode != 0:
        return []
    stdout = proc.stdout.decode("utf-8")
    native = _native_worktrees(stdout)
    if native is not None:
        return native
    if "\0" in stdout:
        # Each record starts with one worktree field. A locked reason may
        # contain arbitrary lines, including text starting with "worktree ".
        records = (record for record in stdout.split("\0\0") if record.startswith("worktree "))
        next(records, None)  # Primary checkout.
        return sorted({record.partition("\0")[0].removeprefix("worktree ") for record in records})
    if stdout.endswith("\n\n"):
        # Legacy Git writes blank-line-delimited blocks. The HEAD field
        # ends a path, not Unicode whitespace or an embedded single LF.
        records = stdout[:-2].split("\n\n")
        linked = set()
        for record in records[1:]:
            path, head, _ = record.rpartition("\nHEAD ")
            if not head or not path.startswith("worktree ") or path == "worktree ":
                break
            linked.add(path.removeprefix("worktree "))
        else:
            return sorted(linked)
    paths: list[str] = []
    for line in stdout.splitlines():
        if line.startswith("worktree "):
            paths.append(line.split(" ", 1)[1].strip())
    if len(paths) <= 1:
        return []
    # First entry in git worktree list is the primary checkout; linked worktrees follow.
    return sorted(dict.fromkeys(paths[1:]))


def enumerate_merged_branches(project: Path) -> list[str]:
    """Deterministically list merged local branches excluding current and protected main/master."""
    # Ask Git to omit names for HEAD and every linked checkout. A leading +
    # is legal in a branch name, and display columns/colors are user settings.
    layout = "%(if)%(HEAD)%(worktreepath)%(then)%(else)%(refname:lstrip=2)%(end)%00"
    proc = subprocess.run(
        ["git", "-C", str(project), "for-each-ref", "--merged=HEAD", f"--format={layout}", "refs/heads/"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    marked = proc.returncode in (128, 129)  # Older Git without the worktreepath atom.
    if marked:
        proc = subprocess.run(
            ["git", "-C", str(project), "branch", "--no-column", "--no-color", "--merged"],
            capture_output=True, text=True, check=False, timeout=10,
        )
    if proc.returncode != 0:
        return []
    protected = {"main", "master"}
    native = _native_merged_branches(proc.stdout, marked=marked)
    if native is not None:
        return [branch for branch in native if branch not in protected]
    if marked:
        # Only the first two columns identify an inactive branch. A plus
        # anywhere after those columns is part of its name.
        names = (line[2:] for line in proc.stdout.split("\n") if line.startswith("  "))
        return sorted(set(names) - protected - {""})
    if "\0" in proc.stdout:
        return sorted(set(proc.stdout.split("\0\n")) - protected - {""})
    # Compatibility for unmarked text from legacy ref providers.
    names = (line.strip() for line in proc.stdout.splitlines())
    return sorted({name for name in names if name and not name.startswith(("*", "+"))} - protected)


def enumerate_route_pages(project: Path) -> list[str]:
    """Deterministically list web/app route page files for exhaustive UI redesign requests."""
    root = project.resolve()
    candidates: list[str] = []
    skip = frozenset({"node_modules", ".next", "dist", ".git"})
    if skip.intersection(root.parts):
        return []
    for base_rel in ("src/app", "app"):
        base = root / base_rel
        if not base.is_dir():
            continue
        pages = ordered_paths(base, "page.tsx", "page.jsx", "page.ts", "page.js",
                              recursive=True, exclude=skip)
        candidates.extend(page.relative_to(root).as_posix() for page in pages)
    return sorted(dict.fromkeys(candidates))


def enumerate_candidates(
    kind: str,
    project: Path,
    *,
    explicit_items: list[str] | None = None,
) -> list[str]:
    """Enumerate stable candidate IDs for an exhaustive run."""
    if kind == "worktrees":
        return enumerate_worktrees(project)
    if kind == "merged_branches":
        return enumerate_merged_branches(project)
    if kind == "route_pages":
        return enumerate_route_pages(project)
    if explicit_items is not None:
        return list(dict.fromkeys(str(item).strip() for item in explicit_items if str(item).strip()))
    return []


@dataclass(frozen=True)
class ReconcileReport:
    total: int
    verified_done: int
    preserved: int
    blocked: int
    unexamined: int
    new_candidates: tuple[str, ...]
    unexamined_ids: tuple[str, ...]
    blocked_ids: tuple[str, ...]

    @property
    def is_complete(self) -> bool:
        return self.unexamined == 0 and self.blocked == 0

    @property
    def has_actionable_remaining(self) -> bool:
        return self.unexamined > 0

    @property
    def summary_line(self) -> str:
        return (
            f"열거 {self.total} / 완료 {self.verified_done} / 보존 {self.preserved} "
            f"/ 차단 {self.blocked} / 미조사 {self.unexamined}"
        )


def manifest_path(evidence: Path) -> Path:
    return evidence.parent / MANIFEST_FILENAME


def create_manifest(
    evidence: Path,
    *,
    kind: str,
    items: list[str],
    batch_size: int = 4,
) -> dict:
    """Create and persist a machine-enumerated exhaustive manifest beside preflight.json."""
    exact = kind in {"worktrees", "merged_branches"}
    names = (str(item) if exact else str(item).strip() for item in items)
    unique_items = list(dict.fromkeys(name for name in names if name))
    payload = {
        "schema_version": 1,
        "kind": kind,
        "batch_size": max(1, int(batch_size)),
        "items": {
            item_id: {"status": "unexamined", "reason": ""}
            for item_id in unique_items
        },
    }
    path = manifest_path(evidence)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload


def load_manifest(evidence: Path) -> dict | None:
    path = manifest_path(evidence)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and isinstance(data.get("items"), dict) else None
    except (OSError, ValueError):
        return None


def record_item_status(evidence: Path, item_id: str, status: str, reason: str = "") -> dict:
    """Record a verified state transition for one manifest item."""
    if status not in VALID_STATUSES:
        raise ValueError(f"invalid manifest status: {status}")
    if status in {"preserved", "blocked"} and not reason.strip():
        raise ValueError(f"status '{status}' requires a non-empty reason")
    data = load_manifest(evidence)
    if data is None:
        raise FileNotFoundError(f"manifest not found: {manifest_path(evidence)}")
    if item_id not in data["items"]:
        raise KeyError(f"unknown manifest item: {item_id}")
    data["items"][item_id] = {"status": status, "reason": reason.strip()}
    manifest_path(evidence).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return data


def next_batch(evidence: Path, limit: int | None = None) -> list[str]:
    """Return the next unexamined batch, skipping blocked items so independent work continues."""
    data = load_manifest(evidence)
    if data is None:
        return []
    cap = max(1, int(limit or data.get("batch_size") or 4))
    return unexamined_batch(data["items"], cap)


def unexamined_batch(items: dict, limit: int | None = None) -> list[str]:
    """Select from an already loaded manifest. Without a limit, include every pending item."""
    cap = len(items) if limit is None else limit
    # Avoid launching a new process for --remaining within one default four-item batch.
    if limit is not None or len(items) > 4:
        try:
            native = _native_manifest_batch(items, cap)
        except UnicodeEncodeError:
            native = None
        if native is not None:
            return native
    return [
        item_id
        for item_id, entry in items.items()
        if isinstance(entry, dict) and entry.get("status") == "unexamined"
    ][:cap]


def reconcile_manifest(
    evidence: Path,
    *,
    current_items: list[str] | None = None,
) -> ReconcileReport | None:
    """Reconcile recorded ledger against fresh machine enumeration."""
    data = load_manifest(evidence)
    if data is None:
        return None
    items: dict = data["items"]
    current_set = set(current_items) if current_items is not None else None
    new_candidates = tuple(
        item for item in (current_items or []) if item not in items
    )

    verified_done = preserved = blocked = unexamined = 0
    unexamined_ids: list[str] = []
    blocked_ids: list[str] = []

    for item_id, entry in items.items():
        status = entry.get("status") if isinstance(entry, dict) else "unexamined"
        # If an item claimed verified_done still exists in fresh re-enumeration (for removal kinds),
        # treat it as unexamined so finish rejects incomplete cleanup.
        if (
            status == "verified_done"
            and current_set is not None
            and data.get("kind") in {"worktrees", "merged_branches"}
            and item_id in current_set
        ):
            status = "unexamined"
        if status == "verified_done":
            verified_done += 1
        elif status == "preserved":
            preserved += 1
        elif status == "blocked":
            blocked += 1
            blocked_ids.append(item_id)
        else:
            unexamined += 1
            unexamined_ids.append(item_id)

    summary_line = (
        f"열거 {len(items)} / 완료 {verified_done} / 보존 {preserved} "
        f"/ 차단 {blocked} / 미조사 {unexamined}"
    )
    expected = {
        "total": len(items), "verified_done": verified_done, "preserved": preserved,
        "blocked": blocked, "unexamined": unexamined, "new_candidates": list(new_candidates),
        "unexamined_ids": unexamined_ids, "blocked_ids": blocked_ids, "summary_line": summary_line,
    }
    if len(items) <= _NATIVE_MAX_ENTRIES and (current_items is None or len(current_items) <= _NATIVE_MAX_ENTRIES):
        entries = [
            [item_id, entry.get("status") if isinstance(entry, dict) and isinstance(entry.get("status"), str) else None]
            for item_id, entry in items.items()
        ]
        payload = {
            "kind": str(data.get("kind") or ""),
            "entries": entries,
            "current_items": list(current_items) if current_items is not None else None,
        }
        expected = _exact_exhaustive_policy("exhaustive-reconcile-manifest", payload, expected)

    return ReconcileReport(
        total=expected["total"],
        verified_done=expected["verified_done"],
        preserved=expected["preserved"],
        blocked=expected["blocked"],
        unexamined=expected["unexamined"],
        new_candidates=tuple(expected["new_candidates"]),
        unexamined_ids=tuple(expected["unexamined_ids"]),
        blocked_ids=tuple(expected["blocked_ids"]),
    )


def _record_command(evidence: Path) -> str:
    from agent_exhaustive_record import record_command

    return record_command(evidence)


def exhaustive_completion_failures(project: Path, evidence: Path) -> list[str]:
    """Return finish-blocking failures if an exhaustive manifest has unexamined or blocked items."""
    data = load_manifest(evidence)
    if evidence.with_name("sub-run-binding.json").exists():
        from agent_checkout_discard import reconcile
        items = data["items"] if data and data.get("kind") == "worktrees" else {}
        if errors := reconcile(project, evidence, items):
            return errors
    if data is None:
        return []
    kind = str(data.get("kind") or "")
    fresh = enumerate_candidates(kind, project) if kind in {"worktrees", "merged_branches"} else None
    report = reconcile_manifest(evidence, current_items=fresh)
    if report is None:
        return []
    command = _record_command(evidence)
    failures: list[str] = []
    if report.unexamined > 0:
        sample = ", ".join(report.unexamined_ids[:4])
        failures.append(
            f"exhaustive manifest has {report.unexamined} unexamined item(s) ({report.summary_line}); "
            f"continue the next batch now: {sample}; record each result with {command}"
        )
    if report.blocked > 0:
        sample = ", ".join(report.blocked_ids[:4])
        failures.append(
            f"exhaustive manifest has {report.blocked} blocked item(s) ({report.summary_line}); "
            f"report partial progress with per-item blockers: {sample}; change a resolved item with "
            f"{command}"
        )
    payload = {
        "kind": "failures", "unexamined": report.unexamined, "blocked": report.blocked,
        "summary_line": report.summary_line, "unexamined_ids": list(report.unexamined_ids),
        "blocked_ids": list(report.blocked_ids), "command": command,
    }
    return _exact_exhaustive_policy("exhaustive-completion-report", payload, {"failures": failures})["failures"]


def exhaustive_stop_continuation_note(evidence: Path) -> str | None:
    """Return a concise Stop-hook batch prompt when actionable exhaustive items remain."""
    batch = next_batch(evidence)
    if not batch:
        return None
    report = reconcile_manifest(evidence)
    if report is None or not report.has_actionable_remaining:
        return None
    note = (
        f"Exhaustive manifest remaining ({report.summary_line}). "
        f"Continue the next batch now (do not stop early): {', '.join(batch)}"
    )
    payload = {
        "kind": "stop_note", "has_actionable_remaining": report.has_actionable_remaining,
        "summary_line": report.summary_line, "batch": list(batch),
    }
    return _exact_exhaustive_policy("exhaustive-completion-report", payload, {"note": note})["note"]


def maybe_bootstrap_exhaustive_manifest(project: Path, evidence: Path, request_text: str) -> str | None:
    """Auto-create an exhaustive manifest at `start` when the request asks for all worktrees or branches."""
    if manifest_path(evidence).exists():
        return None
    classified = _classify_request(request_text)
    kind = classified["bootstrap_kind"]
    if not classified["is_exhaustive"] or not kind:
        return None
    items = enumerate_candidates(kind, project)
    if not items:
        return None
    create_manifest(evidence, kind=kind, items=items)
    return f"Exhaustive manifest: {kind} ({len(items)} items locked; finish requires all items resolved)"
