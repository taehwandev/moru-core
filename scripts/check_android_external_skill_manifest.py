#!/usr/bin/env python3
"""Check Android external skill source manifest coverage."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from support.bounded_git import run_git
from support.path_inventory import ordered_paths


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "platforms/android/skills/android-external-skill-source-coverage/references/current-guidance.md"
SOURCES = {
    "android": Path("/private/tmp/notmid-moru-source-android-skills"),
    "compose": Path("/private/tmp/notmid-moru-source-compose-performance-skills"),
    "chrisbanes": Path("/private/tmp/notmid-moru-source-chrisbanes-skills"),
}
NATIVE_ATTEMPT = "_MORU_ANDROID_MANIFEST_NATIVE_ATTEMPT"


def try_native() -> int | None:
    """Reuse the installed alias only for the checkout that owns this script."""
    if os.environ.get("MORU_LAUNCHER_BACKEND") == "python":
        return None
    state = Path.home() / ".moru"
    launcher = state / "bin/moru-hook"
    native = launcher.with_name("moru-hook-native")
    try:
        pointer = (state / "moru-root").read_text(encoding="utf-8").strip()
        if not pointer or Path(pointer).resolve() != ROOT or not native.is_file():
            return None
        result = subprocess.run(
            [native, launcher, "check-android-skill-manifest", *sys.argv[1:]],
            env={**os.environ, "MORU_HOME": str(ROOT), "MORU_HOOK_SOFT_FAIL": "0", NATIVE_ATTEMPT: "1"},
            capture_output=True,
            check=False,
        )
    except (OSError, ValueError, RuntimeError):
        return None
    if result.returncode not in (0, 1):
        return None
    sys.stdout.buffer.write(result.stdout)
    sys.stderr.buffer.write(result.stderr)
    return result.returncode


def main() -> int:
    if os.environ.get(NATIVE_ATTEMPT) == "1":
        # Tell the outer direct invocation to run its own Python fallback.
        return 125
    if not MANIFEST.exists():
        print(f"missing manifest: {MANIFEST}", file=sys.stderr)
        return 1
    text = MANIFEST.read_text(encoding="utf-8")
    failed = False
    for name, source_root in SOURCES.items():
        if not source_root.exists():
            print(f"[{name}] missing source snapshot: {source_root}", file=sys.stderr)
            failed = True
            continue
        actual = actual_files(source_root)
        listed = listed_files(text, source_root)
        missing = sorted(actual - listed)
        stale = sorted(listed - actual)
        head = git_head(source_root)
        print(
            f"[{name}] commit={head} actual={len(actual)} listed={len(listed)} "
            f"missing={len(missing)} stale={len(stale)}"
        )
        if missing:
            failed = True
            print("missing:")
            for item in missing:
                print(f"- {item}")
        if stale:
            failed = True
            print("stale:")
            for item in stale:
                print(f"- {item}")
    return 1 if failed else 0


def actual_files(source_root: Path) -> set[str]:
    return {
        str(path.relative_to(source_root))
        for path in ordered_paths(source_root, "*", recursive=True)
        if is_manifest_relevant(source_root, path)
    }


def is_manifest_relevant(source_root: Path, path: Path) -> bool:
    if not path.is_file():
        return False
    relative = str(path.relative_to(source_root))
    return (
        path.name in {"SKILL.md", "README.md", "INDEX.md", "CONTRIBUTING.md", "AGENTS.md", "CLAUDE.md", "skills.schema.json"}
        or "/references/" in relative
        or relative.startswith("docs/")
    )


def listed_files(text: str, source_root: Path) -> set[str]:
    listed: set[str] = set()
    for match in re.finditer(r"`([^`]+)`", text):
        candidate = match.group(1)
        if candidate.startswith("/") or not (candidate.endswith(".md") or candidate.endswith(".json")):
            continue
        if (source_root / candidate).is_file():
            listed.add(candidate)
    return listed


def git_head(source_root: Path) -> str:
    result = run_git(
        ["git", "-C", str(source_root), "rev-parse", "HEAD"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else "unknown"


if __name__ == "__main__":
    native_code = try_native() if __package__ is None else None
    raise SystemExit(main() if native_code is None else native_code)
