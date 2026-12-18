#!/usr/bin/env python3
"""Run the whole unittest suite one module per process, several at a time.

Owner: full-suite test execution; allowed imports: stdlib. Forbidden imports:
project runtime modules. Callers/tests: README verification; test_run_parallel.
Verification: `python3 tests/run_parallel.py` exits non-zero on any failure.

A single `discover` process takes most of an hour and outlives the 600 second
verification limit. Modules are independent processes here, so every module
still runs and any failure, timeout or import error still fails the run.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run_module(directory: Path, module: str, timeout: int) -> tuple[str, int, int, float, str]:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1",
           "PYTHONPATH": os.pathsep.join((str(directory), str(ROOT / "scripts")))}
    started = time.monotonic()
    try:
        done = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", str(directory), "-p", f"{module}.py"],
            cwd=ROOT, env=env, capture_output=True, text=True, errors="replace",
            stdin=subprocess.DEVNULL, timeout=timeout,
        )
        code, output = done.returncode, done.stderr
    except subprocess.TimeoutExpired:
        code, output = 124, f"TIMEOUT after {timeout}s"
    counts = re.findall(r"^Ran (\d+) tests?", output, re.M)
    return module, code, int(counts[-1]) if counts else 0, time.monotonic() - started, output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--directory", type=Path, default=ROOT / "tests")
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    parser.add_argument("--timeout", type=int, default=900, help="seconds per module")
    args = parser.parse_args(argv)
    directory = args.directory.resolve()
    modules = sorted(path.stem for path in directory.glob("test_*.py"))
    if not modules:
        print(f"FAIL: no test modules in {directory}", file=sys.stderr)
        return 1
    started = time.monotonic()
    with ThreadPoolExecutor(max(1, args.jobs)) as pool:
        results = list(pool.map(lambda name: run_module(directory, name, args.timeout), modules))
    failed = [result for result in results if result[1]]
    for module, code, _, _, output in failed:
        print(f"--- FAIL {module} (exit {code})\n{output[-4000:]}")
    for module, _, count, seconds, _ in sorted(results, key=lambda item: -item[3])[:5]:
        print(f"slow {seconds:.0f}s {module} ({count} tests)")
    print(f"{'FAIL' if failed else 'OK'}: {sum(item[2] for item in results)} tests, "
          f"{len(modules)} modules, {len(failed)} failed modules, {time.monotonic() - started:.0f}s")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
