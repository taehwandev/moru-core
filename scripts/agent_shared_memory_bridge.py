"""Frictionless shared project memory bridge: workspace_group sharing, Top-3 start recall,
and automatic doc-takeaway promotion on verified finish.

Owner: shared project-memory bridge under `~/.moru/project-memory/shared/`.
Allowed imports: Python standard library and guarded native probe transport.
Forbidden imports: network, provider SDKs, authorization/effect mutation.
Callers/tests: `agent-hook.py` (`start` recall, `finish` promotion), `tests/test_mailbox_memory_sharing.py`.
Verification: `python3 -m unittest tests.test_mailbox_memory_sharing`.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from support.native_probe_transport import NativeProbe

MAX_SHARED_ENTRIES = 40
MAX_RECALL_LINE_CHARS = 140


def _projects_json_path() -> Path:
    override = os.environ.get("MORU_PROJECTS_JSON", "").strip()
    return Path(override).expanduser() if override else Path.home() / ".moru" / "projects.json"


def _memory_root() -> Path:
    override = os.environ.get("MORU_SHARED_MEMORY_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".moru" / "project-memory"


def resolve_group_and_siblings(project: Path) -> tuple[str, list[Path]]:
    """Return `(bucket_key, sibling_repo_paths)` using `~/.moru/projects.json` `workspace_groups`."""
    resolved = project.expanduser().resolve()
    cfg = _projects_json_path()
    try:
        data = json.loads(cfg.read_text(encoding="utf-8")) if cfg.is_file() else {}
    except (OSError, ValueError):
        data = {}

    groups = data.get("workspace_groups") if isinstance(data, dict) else None
    projects_map = data.get("projects") if isinstance(data, dict) else None
    resolved_by_name: dict[str, Path] = {}
    if isinstance(projects_map, dict):
        for key, info in projects_map.items():
            if isinstance(info, dict) and isinstance(info.get("path"), str) and info["path"].strip():
                try:
                    resolved_by_name[key] = Path(info["path"]).expanduser().resolve()
                except OSError:
                    pass

    group_items: list[tuple[str, dict]] = []
    if isinstance(groups, dict):
        group_items = [(str(gid), spec) for gid, spec in groups.items() if isinstance(spec, dict)]
    elif isinstance(groups, list):
        for spec in groups:
            if isinstance(spec, dict):
                gid = str(spec.get("id") or spec.get("name") or "").strip()
                if gid:
                    group_items.append((gid, spec))

    for group_id, spec in group_items:
        members = spec.get("members")
        if not isinstance(members, list):
            continue
        member_paths: list[Path] = []
        for m in members:
            if not isinstance(m, dict):
                continue
            raw_path = m.get("root") or m.get("path")
            if isinstance(raw_path, str) and raw_path.strip():
                try:
                    member_paths.append(Path(raw_path).expanduser().resolve())
                except OSError:
                    pass
            elif isinstance(m.get("project"), str) and m["project"] in resolved_by_name:
                member_paths.append(resolved_by_name[m["project"]])
        if resolved in member_paths:
            siblings = [p for p in dict.fromkeys(member_paths) if p != resolved and p.is_dir()]
            return f"group-{group_id}", siblings

    slug = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in resolved.name.lower()).strip("_") or "project"
    return f"repo-{slug}", []


def _bucket_file(bucket_key: str) -> Path:
    return _memory_root() / "shared" / f"{bucket_key}.json"


def _normalize_takeaway(text: str) -> str:
    return " ".join(str(text or "").split()).strip()


def promote_doc_takeaway(
    project: Path,
    takeaway: str,
    *,
    run_id: str = "",
    source: str = "finish",
) -> dict | None:
    """Upsert a verified doc takeaway into the project's (or workspace_group's) shared memory."""
    cleaned = _normalize_takeaway(takeaway)
    if len(cleaned) < 12:
        return None
    bucket_key, _ = resolve_group_and_siblings(project)
    path = _bucket_file(bucket_key)
    digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16]
    now_iso = datetime.now(timezone.utc).isoformat()

    entries: list[dict] = []
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("entries"), list):
                entries = [e for e in loaded["entries"] if isinstance(e, dict)]
        except (OSError, ValueError):
            entries = []

    record = {
        "id": digest,
        "text": cleaned,
        "repo": project.expanduser().resolve().name,
        "run_id": run_id,
        "source": source,
        "status": "active",
        "updated_at": now_iso,
    }
    entries = [e for e in entries if e.get("id") != digest]
    entries.insert(0, record)
    entries = entries[:MAX_SHARED_ENTRIES]

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"schema_version": 1, "bucket": bucket_key, "entries": entries}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError:
        return None
    return record


def promote_finish_takeaway(project: Path, evidence: Path) -> str | None:
    """Read `doc-takeaway.json` beside `evidence` and promote it into shared group memory."""
    try:
        takeaway_file = evidence.with_name("doc-takeaway.json")
        if not takeaway_file.is_file():
            return None
        tk_data = json.loads(takeaway_file.read_text(encoding="utf-8"))
        tk_text = str(tk_data.get("takeaway") or "").strip() if isinstance(tk_data, dict) else ""
        if not tk_text:
            return None
        promoted = promote_doc_takeaway(project, tk_text, run_id=evidence.parent.name)
        return f"shared memory promoted: {promoted['id']} (workspace group shared)" if promoted else None
    except (OSError, ValueError, RuntimeError):
        return None


def recall_compact_memory(project: Path, *, limit: int = 3) -> list[str]:
    """Return up to `limit` 1-line active shared memories for `project` (reference-only, no authority)."""
    if limit <= 0:
        return []
    bucket_key, _ = resolve_group_and_siblings(project)
    path = _bucket_file(bucket_key)
    if not path.is_file():
        return []
    if type(limit) is int and limit <= MAX_SHARED_ENTRIES and NativeProbe.available():
        reply = NativeProbe.request("--memory-probe", "shared-bucket-recall", {
            "path": str(path), "bucket": bucket_key, "limit": limit,
            "max_line_chars": MAX_RECALL_LINE_CHARS,
        })
        if isinstance(reply, dict) and set(reply) == {"lines"}:
            native_lines = reply["lines"]
            if (type(native_lines) is list and len(native_lines) <= limit
                    and all(type(line) is str for line in native_lines)):
                return native_lines
    lines: list[str] = []
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        entries = loaded.get("entries") if isinstance(loaded, dict) else []
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict) or entry.get("status", "active") != "active":
                continue
            text = _normalize_takeaway(entry.get("text", ""))
            if not text:
                continue
            if len(text) > MAX_RECALL_LINE_CHARS:
                text = text[: MAX_RECALL_LINE_CHARS - 1].rstrip() + "…"
            repo = str(entry.get("repo") or bucket_key)
            lines.append(f"[{repo}] {text}")
            if len(lines) >= limit:
                break
    except (OSError, ValueError):
        pass
    return lines
