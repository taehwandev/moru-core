"""Read, merge, and report runtime setup configuration files."""

from __future__ import annotations

import json
import os
import re
import stat
import uuid
from collections.abc import Callable
from pathlib import Path

from support.native_probe_transport import NativeProbe


def _retained_indexes(managed: list[list[bool] | None]) -> list[list[int] | None]:
    expected = [None if row is None else [i for i, flag in enumerate(row) if not flag]
                for row in managed]
    if not managed or len(managed) > 1024 or sum(len(row or []) for row in managed) > 4096:
        return expected
    try:
        reply = NativeProbe.request("--completion-probe", "setup-hook-retention", {"managed": managed})
    except (OSError, ValueError, RuntimeError):
        return expected
    if (type(reply) is dict and reply == {"keep": expected}
            and all(type(i) is int for row in reply["keep"] if row is not None for i in row)):
        return reply["keep"]
    return expected


def retain_user_hooks(groups: list, is_managed: Callable[[dict], bool]) -> list:
    """Keep opaque groups intact and drop list groups left with no hooks."""
    managed = []
    for group in groups:
        hooks = group.get("hooks") if isinstance(group, dict) else None
        if isinstance(hooks, list):
            managed.append([isinstance(hook, dict) and bool(is_managed(hook)) for hook in hooks])
        else:
            managed.append(None)
    cleaned = []
    for group, indexes in zip(groups, _retained_indexes(managed)):
        if indexes is None:
            cleaned.append(group)
        elif indexes:
            cleaned.append({**group, "hooks": [group["hooks"][i] for i in indexes]})
    return cleaned


def merge_codex_prefix_rules(
    target: Path,
    entries: list[str],
    dry_run: bool,
    *,
    cleanup_entries: list[str] | None = None,
) -> str:
    original = target.read_text() if target.exists() else ""
    cleanup_list = list(cleanup_entries or [])
    if len(original.encode("utf-8")) <= 512 * 1024 and all(type(e) is str for e in (*entries, *cleanup_list)):
        reply = NativeProbe.request("--completion-probe", "setup-codex-rules-plan", {
            "original": original, "entries": list(entries),
            "cleanup_entries": cleanup_list, "dry_run": bool(dry_run),
        })
        if (
            isinstance(reply, dict) and set(reply) == {"status", "updated"}
            and reply["status"] in {"ok", "missing", "installed"}
        ):
            if reply["status"] == "ok" and reply["updated"] is None:
                if "# moru-hooks:begin" in original and all(e in original for e in entries):
                    return "ok"
            elif reply["status"] == "missing" and dry_run and reply["updated"] is None:
                return "missing"
            elif (
                reply["status"] == "installed" and not dry_run
                and type(reply["updated"]) is str
                and "# moru-hooks:begin" in reply["updated"]
                and "# moru-hooks:end" in reply["updated"]
                and all(e in reply["updated"] for e in entries)
            ):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(reply["updated"])
                return "installed"
    block = "\n".join([
        "# moru-hooks:begin",
        "# Managed by Moru Core setup. Keep narrow; do not replace with broad python3 rules.",
        *entries,
        "# moru-hooks:end",
        "",
    ])
    pattern = re.compile(
        r"# moru-hooks:begin[\s\S]*?# moru-hooks:end\n?",
        re.MULTILINE,
    )
    generated_entries = set(entries) | set(cleanup_entries or [])
    # Codex appends approvals after this block. Keep the first block in place
    # so a valid file stays ready without moving unrelated user rules.
    unmanaged_parts = [
        "".join(
            line for line in part.splitlines(keepends=True)
            if line.strip() not in generated_entries
        )
        for part in pattern.split(original)
    ]
    before = unmanaged_parts[0]
    if before and not before.endswith("\n"):
        before += "\n"
    updated = before + block + "".join(unmanaged_parts[1:])
    if updated == original:
        return "ok"
    if dry_run:
        return "missing"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(updated)
    return "installed"


def merge_permissions_allow(
    target: Path,
    entries: list[str],
    dry_run: bool,
    *,
    cleanup_entries: list[str] | None = None,
) -> str:
    config = read_json(target)
    permissions = config.get("permissions")
    if not isinstance(permissions, dict):
        permissions = {}
    allow = permissions.get("allow")
    if not isinstance(allow, list):
        allow = []

    entry_set = set(entries)
    cleanup_set = set(cleanup_entries or [])
    stale = [
        entry for entry in allow
        if isinstance(entry, str)
        if entry not in entry_set
        and entry in cleanup_set
    ]
    missing = [entry for entry in entries if entry not in allow]
    duplicated = len(allow) != len({entry for entry in allow})
    exp_status = (
        "ok" if (not missing and not stale and not duplicated)
        else ("would_remove" if (stale and not missing) else ("would_update" if (stale or duplicated) else "missing"))
        if dry_run else "installed"
    )
    if all(type(e) is str for e in allow) and all(type(e) is str for e in entries):
        reply = NativeProbe.request("--completion-probe", "setup-permissions-allow-plan", {
            "allow": list(allow), "entries": list(entries),
            "cleanup_entries": list(cleanup_entries or []), "dry_run": bool(dry_run),
        })
        if isinstance(reply, dict) and set(reply) == {"status", "updated_allow"} and reply["status"] == exp_status:
            if exp_status != "installed" and reply["updated_allow"] is None:
                return exp_status
            updated_allow = reply["updated_allow"]
            stale_set = set(stale)
            kept_foreign = {e for e in allow if e not in stale_set}
            if (
                exp_status == "installed" and isinstance(updated_allow, list)
                and all(type(e) is str for e in updated_allow)
                and kept_foreign.issubset(updated_allow) and entry_set.issubset(updated_allow)
            ):
                permissions["allow"] = updated_allow
                config["permissions"] = permissions
                write_json(target, config)
                return "installed"
    if not missing and not stale and not duplicated:
        return "ok"
    if dry_run:
        return exp_status

    cleaned = _first_of_each(entry for entry in allow if entry not in stale)
    permissions["allow"] = cleaned + missing
    config["permissions"] = permissions
    write_json(target, config)
    return "installed"


def _first_of_each(entries) -> list:
    """Drop later copies, because position is how a reader finds an entry."""
    seen = set()
    kept = []
    for entry in entries:
        if entry in seen:
            continue
        seen.add(entry)
        kept.append(entry)
    return kept


class SetupConfigError(RuntimeError):
    """A runtime config file exists but cannot be merged without losing its content."""


BACKUP_SUFFIX = ".moru-backup"
_backed_up: set[Path] = set()


def read_json(path: Path) -> dict:
    """Return a config object; only a missing file means an empty config.

    A malformed or unreadable file is the user's data, not an empty config:
    merging into {} and writing back would wipe it, so setup stops instead.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError) as error:
        raise SetupConfigError(f"cannot read {path}: {error}; setup left it unchanged") from error
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise SetupConfigError(
            f"{path} is not valid JSON ({error}); fix or move it, then rerun setup. "
            "Setup left it unchanged."
        ) from error
    if not isinstance(data, dict):
        raise SetupConfigError(
            f"{path} does not contain a JSON object; fix or move it, then rerun setup. "
            "Setup left it unchanged."
        )
    return data


def write_json(path: Path, data: dict) -> None:
    """Replace a config atomically, keeping the pre-run content as one backup."""
    # A dotfile manager may link the config; replace the file it points at,
    # never the link itself.
    path = path.resolve() if path.is_symlink() else path
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    key = path.absolute()
    if key not in _backed_up and path.is_file():
        _atomic_write_bytes(path.with_name(path.name + BACKUP_SUFFIX), path.read_bytes(), path)
    _backed_up.add(key)
    _atomic_write_bytes(path, encoded, path)


def _atomic_write_bytes(path: Path, payload: bytes, mode_source: Path) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_bytes(payload)
        try:
            os.chmod(temporary, stat.S_IMODE(mode_source.stat().st_mode))
        except OSError:
            pass
        os.replace(temporary, path)
    except BaseException:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise


def quote(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def print_results(results: list[dict], dry_run: bool) -> None:
    for line in _setup_report_lines(results, dry_run):
        print(line)


def _setup_report_lines(results: list[dict], dry_run: bool) -> list[str]:
    prefix = "[dry-run] " if dry_run else ""
    expected = [
        f"{prefix}{_status_marker(row['status'])} {row['tool']} / {row['hook']}: {row['status']} ({row['path']})"
        for row in results
    ]
    if not 1 <= len(results) <= 2048:
        return expected
    # Only the four displayed columns may cross the probe boundary.
    rows = [{key: str(row[key]) for key in ("tool", "hook", "status", "path")} for row in results]
    reply = NativeProbe.request("--completion-probe", "setup-result-report", {
        "dry_run": dry_run, "rows": rows,
    })
    if isinstance(reply, dict) and reply == {"lines": expected}:
        return reply["lines"]
    return expected


def _status_marker(status: str) -> str:
    if status.startswith("ok"):
        return "OK"
    if status == "installed":
        return "INSTALLED"
    if status == "removed":
        return "REMOVED"
    if status == "would_remove":
        return "WOULD REMOVE"
    if status == "would_update":
        return "WOULD UPDATE"
    return "MISSING"
