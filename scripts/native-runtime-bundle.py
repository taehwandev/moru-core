#!/usr/bin/env python3
"""Pack or install an explicitly selected offline native runtime bundle.

Owner: portable artifact CLI. Allowed: stdlib and support.native_bundle.
Forbidden: network, compiler and global setup. Tests: test_native_bundle.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from support.native_bundle import bundle_cli_plan, install_bundle, pack_bundle


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("pack", "install"))
    parser.add_argument("--bundle", type=Path, required=True)
    default_root = Path(__file__).resolve().parents[1]
    parser.add_argument("--root", type=Path, default=default_root)
    args = parser.parse_args()
    plan = bundle_cli_plan(sys.argv[1:], default_root, {
        "command": args.command, "root": str(args.root), "bundle": str(args.bundle),
    })
    try:
        action = pack_bundle if plan["command"] == "pack" else install_bundle
        result = action(Path(plan["root"]), Path(plan["bundle"]))
    except (OSError, ValueError) as error:
        print(f"native bundle failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
