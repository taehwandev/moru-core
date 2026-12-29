"""Compare generated pretool callbacks on a local frozen sample, counts only.

The JSON rows are [runtime index, form, command text, background, cwd].
The command is inert hook input. Never print input or callback output.
"""
from __future__ import annotations

import argparse
from collections import Counter
import contextlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_native_pretool_nonread import checkout, gate
from native_pretool_support import environment, request
from support.native_probe_transport import callback_scope


def snapshot(g):
    result = g.snapshot()
    for directory in (g.project, g.base / "home"):
        for child in directory.iterdir():
            if child.name == ".moru" or child == g.calls:
                continue
            for path in (child, *child.rglob("*")):
                name = str(path.relative_to(g.base))
                if path.is_symlink():
                    result[name] = ("link", os.readlink(path))
                else:
                    result[name] = path.read_bytes() if path.is_file() else None
    for directory in (g.state, g.base / "state", g.base / "home/.moru"):
        for path in directory.rglob("*"):
            if path.is_symlink():
                result[str(path.relative_to(g.base))] = ("link", os.readlink(path))
    return result


def restore(g, before, after):
    if before == after:
        return
    for key in sorted(after.keys() - before.keys(), key=len):
        target = g.base / key
        if target.exists():
            target.rename(Path(tempfile.mkdtemp(dir=g.base)) / "stored")
    for key, value in before.items():
        if key not in after or value != after[key]:
            if not isinstance(value, bytes):
                raise ValueError("unexpected structural change")
            (g.base / key).write_bytes(value)
    if snapshot(g) != before:
        raise ValueError("fixture restoration failed")


def invoke(g, flags, event, stats, python_first):
    raw = b"\t" + json.dumps(event, ensure_ascii=False).encode() + b"\n"
    g.calls.write_bytes(b"")
    before = snapshot(g)

    def marker():
        return g.edited.stat().st_mtime_ns if g.edited.exists() else 0

    def observe(backend="auto", **options):
        last = marker()
        output = g.call(raw, backend=backend, **options, **flags)
        return output, snapshot(g), marker() != last

    trap = observe(PATH=str(g.base))
    replayed = g.calls.read_bytes()
    if replayed:
        if replayed != b"x" or trap != ((73, raw, b""), before, False):
            stats["trap_diff"] += 1
    else:
        restore(g, before, trap[1])

    order = ("python", "auto") if python_first else ("auto", "python")
    first = observe(order[0])
    if first[0] != (0, b"", b"") and first[1] != before:
        # Prime timestamped denial lessons before comparing stable bytes.
        before = first[1]
        first = observe(order[0])
    restore(g, before, first[1])
    second = observe(order[1])
    if not replayed and trap != first:
        stats["native_diff"] += 1
    if first != second:
        stats["pair_diff"] += 1
    reference = first if python_first else second
    return reference[0] == (0, b"", b""), reference[2], not replayed


def compare(rows, args):
    stats = Counter()
    for index, runtime in enumerate(("claude", "codex")):
        case = unittest.TestCase()
        with contextlib.ExitStack() as stack:
            stack.callback(case.doCleanups)
            g, flags = checkout(case, runtime, args.layout)
            flags["PWD"] = str(g.project)
            env = {**environment(g.base), **flags, "MORU_LAUNCHER_BACKEND": "python"}
            stack.enter_context(patch.dict(os.environ, env, clear=True))
            stack.callback(os.chdir, Path.cwd())
            os.chdir(g.project)
            for i in range(args.part, len(rows), args.parts):
                source, _, raw, background, _ = rows[i]
                if source != index:
                    continue
                text = re.sub(r"/Users/[^/\s]+", str(g.base / "home"), raw)
                event = request(g.project, text, hook_event_name="PreToolUse")
                event["tool_input"]["run_in_background"] = background
                with callback_scope():
                    cwd, tokens, simple = gate.bash_invocation(event, g.project)
                    kind = gate.bash_command_kind(tokens, simple, cwd)
                silent, touched, native = invoke(g, flags, event, stats, i % 2)
                stats["pairs"] += 1
                stats["native"] += int(native)
                stats["native_reads"] += int(native and kind == "read_only")
                if kind != "read_only" and silent:
                    stats[runtime] += 1
                    stats["rust_" + runtime] += int(native)
                    stats["compound"] += int(native and not simple)
                    stats["touch"] += int(touched)
    return stats


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("sample", type=Path)
    parser.add_argument("layout", choices=("linked", "active"))
    parser.add_argument("--part", type=int, default=0)
    parser.add_argument("--parts", type=int, default=1)
    args = parser.parse_args()
    if not 0 <= args.part < args.parts:
        parser.error("invalid part")
    rows = json.loads(args.sample.read_bytes())[:1774]
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        stats = compare(rows, args)
    print(json.dumps({"part": args.part, **stats}, sort_keys=True))
    return int(not stats["pairs"] or stats["pairs"] != len(rows[args.part::args.parts])
               or any(value for key, value in stats.items() if key.endswith("_diff")))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        print(type(error).__name__)
        sys.exit(1)
