"""Setup's check that the `moru` launcher, which now carries Moru's instructions, is installed.

owner: MoruLauncherCheck; allowed imports: support.bg_worker_protocol (launcher resolution),
support.runtime_bridge_cleanup (legacy block lookup) and stdlib;
forbidden imports: setup writers, gate policy, lifecycle and registry modules;
callers/tests: support.setup_agent_hooks_impl, tests/test_runtime_bridge_cleanup.py;
verification: python3 -m unittest tests.test_runtime_bridge_cleanup.
"""

from __future__ import annotations

import os
import sys

from support.bg_worker_protocol import moru_launcher
from support.runtime_bridge_cleanup import files_with_bridge_blocks

MORU_INSTALL_GUIDE = (
    "`moru` is not installed. Moru Core instructions now reach Claude, Codex, AGY, Gemini and Grok only through the "
    "`moru` launcher. Install it from https://github.com/taehwandev/moru-cli (README, Quick Start: "
    "`./scripts/install.sh --from-source`), run `moru setup` once, then start agents with `moru` or "
    "`moru <claude|codex|agy|gemini|grok>`."
)


def moru_launcher_result(environ: dict[str, str] | None = None) -> dict:
    """A setup result row: `ok` with the launcher path, else `not_installed` with the install guide. Advisory only:
    hooks and permissions still install, and `--check` does not fail on it."""

    path = moru_launcher(os.environ if environ is None else environ)
    if path:
        return {"tool": "moru", "hook": "launcher", "status": "ok", "path": path}
    return {"tool": "moru", "hook": "launcher", "status": "not_installed", "path": "moru", "hint": MORU_INSTALL_GUIDE}


def print_launcher_notices(results: list[dict]) -> None:
    """Point at the `moru` install when it is missing and at the cleanup when an old bridge block remains."""

    launcher = next((r for r in results if r.get("tool") == "moru" and r.get("hook") == "launcher"), None)
    if launcher and launcher["status"] != "ok":
        print(f"\n{launcher['hint']}", file=sys.stderr)
    legacy = files_with_bridge_blocks()
    if legacy:
        print(
            "\nLegacy Moru runtime bridge blocks remain in: " + ", ".join(str(path) for path in legacy)
            + ". `moru` now brings these instructions at launch, so they arrive twice. Preview with "
            "`python3 scripts/setup-agent-hooks.py --cleanup-runtime-bridges --dry-run`, then run it without "
            "--dry-run to remove only those blocks.",
            file=sys.stderr,
        )
