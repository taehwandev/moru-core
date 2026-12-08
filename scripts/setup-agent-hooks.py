#!/usr/bin/env python3
"""Configure AI runtime hooks and permissions for Moru Core.

Run once after `moru setup` to install the stable `moru-hook` launcher, the
runtime hooks and the Moru Core entrypoint permissions in local agent runtimes.
Moru's instructions arrive through the `moru` launcher at launch, so this writes
no instruction bridge into global agent files; it reports whether `moru` is
installed. When the optional local Spill helper is installed, this also wires
Moru Core's workflow label bridge. Re-running is safe; existing hooks and
permissions are deduplicated.

Usage:
    python3 scripts/setup-agent-hooks.py
    python3 scripts/setup-agent-hooks.py --dry-run
    python3 scripts/setup-agent-hooks.py --check
    python3 scripts/setup-agent-hooks.py --cleanup-runtime-bridges [--dry-run]
"""

from __future__ import annotations

from support.setup_agent_hooks_impl import main


if __name__ == "__main__":
    main()
