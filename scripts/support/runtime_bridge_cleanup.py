"""Removal of the legacy Moru runtime bridge blocks from global agent instruction files.

owner: RuntimeBridgeCleanup; allowed imports: support.runtime_bridge markers and stdlib;
forbidden imports: gate policy, lifecycle, registry and other setup writers;
callers/tests: support.setup_agent_hooks_impl (`--cleanup-runtime-bridges`, legacy notice),
tests/test_runtime_bridge_cleanup.py; verification: python3 -m unittest tests.test_runtime_bridge_cleanup.

Moru instructions now arrive through the `moru` launcher at launch, so setup no longer writes these blocks. Earlier
setups left one in each runtime's global instruction file; this module finds and removes only those managed blocks
(the current moru-runtime-bridge markers, the older BEGIN/END MANAGED RUNTIME BRIDGE markers and any
`<!-- <name>-runtime-bridge:start/end -->` pair) and leaves every other byte of the file as it was.
"""

from __future__ import annotations

import re
from pathlib import Path

from support.native_probe_transport import NativeProbe
from support.runtime_bridge import LEGACY_RUNTIME_BRIDGE_BEGIN, LEGACY_RUNTIME_BRIDGE_END

# Renaming a marker once orphaned every block written under the old name, so match the
# `<!-- <name>-runtime-bridge:start/end -->` shape, not a list of past names. One alternation scans a file holding
# several shapes once, in order, and matches nothing twice.
_BRIDGE_BLOCK_PATTERN = re.compile(
    r"<!-- (?P<name>[a-z0-9-]+)-runtime-bridge:start -->[\s\S]*?<!-- (?P=name)-runtime-bridge:end -->(?:\r?\n)?"
    "|" + re.escape(LEGACY_RUNTIME_BRIDGE_BEGIN) + r"[\s\S]*?" + re.escape(LEGACY_RUNTIME_BRIDGE_END) + r"(?:\r?\n)?"
)
# Grok's rule file is Moru's own: setup created it to hold only the bridge block.
_MORU_OWNED_FILES = (Path(".grok") / "rules" / "moru-core.md",)


def runtime_bridge_files(home: Path | None = None) -> tuple[Path, ...]:
    """Every global file an earlier Moru setup wrote a bridge block into."""

    base = Path.home() if home is None else home
    return (
        base / ".claude" / "CLAUDE.md",
        base / ".codex" / "AGENTS.md",
        base / ".gemini" / "GEMINI.md",
        base / ".antigravity" / "AGENTS.md",
        base / ".grok" / "rules" / "moru-core.md",
    )


def bridge_blocks(text: str) -> list[str]:
    return [match.group(0) for match in _BRIDGE_BLOCK_PATTERN.finditer(text)]


def without_bridge_blocks(text: str) -> str:
    return _BRIDGE_BLOCK_PATTERN.sub("", text)


def files_with_bridge_blocks(home: Path | None = None) -> list[Path]:
    found = []
    for path in runtime_bridge_files(home):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if bridge_blocks(text):
            found.append(path)
    return found


def _plan_bridge_cleanup(text: str, *, is_moru_owned: bool, dry_run: bool) -> dict:
    blocks = bridge_blocks(text)
    remaining = without_bridge_blocks(text)
    delete_file = is_moru_owned and not remaining.strip()
    status = "" if not blocks else (
        ("would_delete" if dry_run else "deleted") if delete_file
        else ("would_remove" if dry_run else "removed")
    )
    if len(text.encode("utf-8")) <= 512 * 1024:
        reply = NativeProbe.request("--completion-probe", "setup-bridge-cleanup-plan", {
            "text": text, "is_moru_owned": is_moru_owned, "dry_run": dry_run,
        })
        if (
            isinstance(reply, dict)
            and set(reply) == {"removed", "remaining", "delete_file", "status"}
            and reply["removed"] == blocks and reply["remaining"] == remaining
            and reply["delete_file"] is delete_file and reply["status"] == status
        ):
            return reply
    return {"removed": blocks, "remaining": remaining, "delete_file": delete_file, "status": status}


def cleanup_runtime_bridges(dry_run: bool, home: Path | None = None) -> list[dict]:
    """Remove the managed bridge blocks; with `dry_run`, only report each block it would remove."""

    base = Path.home() if home is None else home
    owned = {base / relative for relative in _MORU_OWNED_FILES}
    results = []
    for path in runtime_bridge_files(base):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            # Bytes, not read_text: newline translation would rewrite \r\n outside the blocks.
            text = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            results.append({"path": str(path), "status": "unreadable", "removed": []})
            continue
        plan = _plan_bridge_cleanup(text, is_moru_owned=path in owned, dry_run=dry_run)
        if not plan["removed"]:
            continue
        if not dry_run:
            if plan["delete_file"]:
                path.unlink()
            else:
                path.write_bytes(plan["remaining"].encode("utf-8"))
        results.append({"path": str(path), "status": plan["status"], "removed": plan["removed"]})
    return results


def print_cleanup(results: list[dict], dry_run: bool) -> None:
    if not results:
        print("No Moru runtime bridge blocks found; nothing to remove.")
        return
    for result in results:
        print(f"{result['status']}: {result['path']}")
        if dry_run:
            for block in result["removed"]:
                print("".join(f"  - {line}\n" for line in block.splitlines()), end="")
    if dry_run:
        print("Dry run: nothing changed. Run again without --dry-run to remove these blocks.")
