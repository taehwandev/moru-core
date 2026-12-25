"""Grok Build hook and status-line setup.

Owner: Grok user-level setup. Allowed imports: support.native_probe_transport,
support.setup_config_files, support.stable_launcher and stdlib. Forbidden imports:
gate policy, lifecycle and registry modules. Callers/tests:
support.setup_agent_hooks_impl (`--runtime grok`, or every run when ~/.grok exists);
tests/test_grok_setup.py. Verification: python3 -m unittest tests.test_grok_setup.

What it writes, each preserving everything it does not own:
- ``~/.grok/hooks/moru-core.json``: Moru's own hook file (other files in the folder
  stay untouched) routing UserPromptSubmit, PreToolUse, Stop and StopFailure through
  ``moru-hook grok-hook <event>`` with explicit timeouts.
- ``~/.grok/config.toml``: ``[compat.claude] hooks = false`` so Moru's Claude hooks
  do not also run under Grok with the Claude runtime label, and a
  ``[ui.status_line]`` command row unless another status line already holds it.

Python 3.9 has no TOML parser, so the config edit is a bounded line edit of the
two tables it owns; a layout it cannot edit safely is reported as a conflict.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from support.native_probe_transport import NativeProbe
from support.setup_config_files import BACKUP_SUFFIX, _atomic_write_bytes, quote, read_json, write_json
from support.stable_launcher import stable_launcher_path

HOOK_FILE_NAME = "moru-core.json"
STATUSLINE_ALIAS = "grok-statusline"
STATUSLINE_REFRESH_SECONDS = 300
_DISABLED_STATUSLINE_KINDS = {"disabled", "off", "none", "hidden"}
# Grok's default hook timeout is 5 seconds; the gates spawn Python and git.
HOOK_TIMEOUTS = {"user-prompt-submit": 60, "pre-tool": 30, "stop": 600, "stop-failure": 10}


def grok_home(home: Path | None = None) -> Path:
    return (Path.home() if home is None else home) / ".grok"


def configure_grok(dry_run: bool, *, root: Path, launcher_path: Path | None = None,
                   home: Path | None = None) -> list[dict]:
    launcher = stable_launcher_path() if launcher_path is None else launcher_path
    base = grok_home(home)
    hooks_path = base / "hooks" / HOOK_FILE_NAME
    config_path = base / "config.toml"
    rows = [
        ("hooks.moru-core", hooks_path, merge_grok_hooks(hooks_path, grok_hooks_spec(launcher), dry_run)),
        ("config.compat.claude.hooks", config_path, merge_compat_claude_hooks(config_path, dry_run)),
        ("config.ui.status_line", config_path, merge_status_line(config_path, statusline_command(launcher), dry_run)),
    ]
    return [{"tool": "grok", "hook": hook, "status": status, "path": str(path)} for hook, path, status in rows]


def grok_hooks_spec(launcher_path: Path) -> dict:
    def handler(event: str) -> dict:
        return {"type": "command", "command": str(launcher_path), "args": ["grok-hook", event],
                "env": {"MORU_HOOK_SOFT_FAIL": "1"}, "timeout": HOOK_TIMEOUTS[event]}

    return {"hooks": {
        "UserPromptSubmit": [{"hooks": [handler("user-prompt-submit")]}],
        # No matcher: queued prompt guidance rides the turn's first tool call of any kind.
        "PreToolUse": [{"hooks": [handler("pre-tool")]}],
        "Stop": [{"hooks": [handler("stop")]}],
        # Grok's only plan-limit signal; 503/529 capacity errors also classify as rate_limit.
        "StopFailure": [{"matcher": "rate_limit", "hooks": [handler("stop-failure")]}],
    }}


def merge_grok_hooks(target: Path, spec: dict, dry_run: bool) -> str:
    current = read_json(target) if target.exists() else None
    if current == spec:
        return "ok"
    if dry_run:
        return "missing" if current is None else "would_update"
    write_json(target, spec)
    return "installed"


def statusline_command(launcher_path: Path) -> str:
    return f"{quote(str(launcher_path))} {STATUSLINE_ALIAS}"


def merge_compat_claude_hooks(target: Path, dry_run: bool) -> str:
    return _merge_table(target, "compat.claude", {"hooks": "false"}, dry_run)


def merge_status_line(target: Path, command: str, dry_run: bool) -> str:
    text = _read_text(target)
    table = _find_table(text.splitlines(), "ui.status_line")
    if table is not None:
        lines = text.splitlines()
        values = {key: value for key, (_, value) in _table_keys(lines, *table).items()}
        kind = values.get("type", '"disabled"').strip('"\' ').lower()
        has_moru_alias = STATUSLINE_ALIAS in values.get("command", "")
        result = NativeProbe.request("--completion-probe", "grok-setup-keep-statusline", {
            "kind": kind if kind in _DISABLED_STATUSLINE_KINDS else "other",
            "has_moru_alias": has_moru_alias,
        })
        if result is not None and set(result) == {"keep"} and type(result["keep"]) is bool:
            keep = result["keep"]
        else:
            keep = kind not in _DISABLED_STATUSLINE_KINDS and not has_moru_alias
        if keep:
            return "ok (kept: another status line holds [ui.status_line])"
    desired = {"type": '"command"', "command": json.dumps(command),
               "refresh_interval": str(STATUSLINE_REFRESH_SECONDS)}
    return _merge_table(target, "ui.status_line", desired, dry_run)


def _read_text(target: Path) -> str:
    try:
        return target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _header(line: str) -> str | None:
    match = re.match(r"^\s*\[\s*([A-Za-z0-9_.\- ]+?)\s*\]\s*(#.*)?$", line)
    return re.sub(r"\s*\.\s*", ".", match.group(1)) if match else None


def _find_table(lines: list[str], name: str) -> tuple[int, int] | None:
    for index, line in enumerate(lines):
        if _header(line) == name:
            end = index + 1
            while end < len(lines) and not re.match(r"^\s*\[", lines[end]):
                end += 1
            return index, end
    return None


def _table_keys(lines: list[str], start: int, end: int) -> dict[str, tuple[int, str]]:
    keys = {}
    for index in range(start + 1, end):
        match = re.match(r"^\s*([A-Za-z0-9_\-]+)\s*=\s*(.*?)\s*$", lines[index])
        if match:
            keys[match.group(1)] = (index, match.group(2))
    return keys


def _foreign_definition(lines: list[str], name: str) -> bool:
    """A dotted key or inline table for ``name`` outside its own header.

    Writing a ``[name]`` table beside one would define the table twice, which Grok
    rejects at startup, so such a layout is left for the user.
    """

    parent, child = name.split(".", 1)
    root_form = re.compile(rf"^\s*{re.escape(parent)}\s*(=|\.\s*{re.escape(child)}\s*[.=])")
    child_form = re.compile(rf"^\s*{re.escape(child)}\s*[.=]")
    if len(lines) <= 4096:
        layout = []
        for line in lines:
            if re.match(r"^\s*\[", line):
                layout.append("parent" if _header(line) == parent else "header")
            elif root_form.match(line):
                layout.append("root")
            elif child_form.match(line):
                layout.append("child")
        result = NativeProbe.request("--completion-probe", "grok-setup-table-conflict", {"layout": layout})
        if result is not None and set(result) == {"conflict"} and type(result["conflict"]) is bool:
            return result["conflict"]

    first_header = next((index for index, line in enumerate(lines) if re.match(r"^\s*\[", line)), len(lines))
    if any(root_form.match(line) for line in lines[:first_header]):
        return True
    parent_table = _find_table(lines, parent)
    if parent_table is None:
        return False
    return any(child_form.match(line) for line in lines[parent_table[0] + 1:parent_table[1]])


def _same_setup_json(left: object, right: object) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_setup_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_setup_json(a, b) for a, b in zip(left, right))
    return left == right


def _merge_table_policy_python(payload: dict) -> dict:
    original, name = payload["original"], payload["table"]
    entries, dry_run = payload["entries"], bool(payload["dry_run"])
    if payload["has_conflict"]:
        return {"status": "conflict", "should_write": False, "updated_text": None}
    lines = original.splitlines()
    table = _find_table(lines, name)
    if table is None:
        if dry_run:
            return {"status": "missing", "should_write": False, "updated_text": None}
        separator = "" if not original or original.endswith("\n\n") else ("\n" if original.endswith("\n") else "\n\n")
        body = "\n".join(f"{key} = {value}" for key, value in entries)
        return {"status": "installed", "should_write": True, "updated_text": f"{original}{separator}[{name}]\n{body}\n"}
    keys = _table_keys(lines, *table)
    if all(keys.get(key, (0, None))[1] == value for key, value in entries):
        return {"status": "ok", "should_write": False, "updated_text": None}
    if dry_run:
        return {"status": "would_update", "should_write": False, "updated_text": None}
    insert_at = table[1]
    while insert_at > table[0] + 1 and not lines[insert_at - 1].strip():
        insert_at -= 1
    added = []
    for key, value in entries:
        if key in keys:
            lines[keys[key][0]] = f"{key} = {value}"
        else:
            added.append(f"{key} = {value}")
    lines[insert_at:insert_at] = added
    return {"status": "installed", "should_write": True, "updated_text": "\n".join(lines) + "\n"}


def _merge_table_policy(payload: dict, *, native: bool = True) -> dict:
    fallback = _merge_table_policy_python(payload)
    if not native or not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", "grok-statusline-setup-plan", payload)
    return reply if isinstance(reply, dict) and _same_setup_json(reply, fallback) else fallback


def _merge_table(target: Path, name: str, desired: dict[str, str], dry_run: bool) -> str:
    text = _read_text(target)
    lines = text.splitlines()
    plan = _merge_table_policy({
        "original": text,
        "table": name,
        "entries": [[key, value] for key, value in desired.items()],
        "dry_run": bool(dry_run),
        "has_conflict": _foreign_definition(lines, name),
    }, native=False)
    if plan["should_write"] and isinstance(plan["updated_text"], str):
        _write_text(target, plan["updated_text"])
    return plan["status"]


def _write_text(target: Path, text: str) -> None:
    path = target.resolve() if target.is_symlink() else target
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        backup = path.with_name(path.name + BACKUP_SUFFIX)
        if not backup.exists():
            _atomic_write_bytes(backup, path.read_bytes(), path)
    _atomic_write_bytes(path, text.encode("utf-8"), path)
