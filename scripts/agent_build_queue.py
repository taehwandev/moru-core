"""Owner: local build admission; allowed imports: stdlib; forbidden imports: HQ and workflow;
callers/tests: agent_shell_run, test_agent_build_queue; verification: concurrent CLI runs.
"""

import fcntl
import os
import re
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


def heavy(command):
    if not command:
        return False
    tool = Path(command[0]).name
    args = command[1:]
    if tool == "env":
        return heavy(next((args[i:] for i, arg in enumerate(args)
                           if "=" not in arg and not arg.startswith("-")), []))
    if tool in {"swift-build", "swift-test", "xcodebuild", "pytest", "jest", "vitest", "make", "ninja"}:
        return True
    if tool in {"gradle", "gradlew"}:
        return any(re.search(r"build|assemble|bundle|check|test|compile", a, re.I)
                   for a in args if not a.startswith("-"))
    if tool in {"python", "python3"}:
        return args[:2] in (["-m", "pytest"], ["-m", "unittest"])
    if tool in {"npm", "pnpm", "yarn", "bun", "npx", "next", "node", "swift", "cargo", "go"}:
        return any(a.split(":")[0] in {"build", "test", "check", "clippy", "vitest", "jest"} for a in args)
    return False


def capacity():
    with_value = os.getenv("MORU_BUILD_SLOTS", "")
    if re.fullmatch("[1-9][0-9]{0,2}", with_value):
        return int(with_value)
    try:
        if sys.platform == "darwin":
            cores, memory = map(int, subprocess.check_output(
                ["sysctl", "-n", "hw.physicalcpu", "hw.memsize"], timeout=3).split())
        else:
            cores = os.cpu_count() or 1
            memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        return max(1, min(cores // 6, memory // (12 << 30)))
    except (OSError, ValueError, subprocess.SubprocessError):
        return 1


def live_tickets(root):
    # Called under the short admission lock. A dead supervisor leaves only
    # an unlocked file. Never infer ownership from a PID or a timestamp.
    live = []
    for path in sorted(root.glob("*.ticket")):
        with path.open("rb") as probe:
            try:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                live.append(path)
            else:
                path.unlink()
    return live


@contextmanager
def admission(waiting):
    root = Path.home() / ".moru/build-queue"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    limit = capacity()
    inherited = os.getenv("MORU_BUILD_TICKET")
    ticket = None
    try:
        while True:
            with (root / "mutex").open("a") as mutex:
                fcntl.flock(mutex, fcntl.LOCK_EX)
                live = live_tickets(root)
                if ticket is None:
                    if any(p.name == inherited for p in live):
                        break
                    number = int(live[-1].name.split("-")[0]) + 1 if live else 1
                    path = root / f"{number:020d}-{uuid.uuid4().hex}.ticket"
                    ticket = path.open("xb")
                    fcntl.flock(ticket, fcntl.LOCK_EX)
                    live.append(path)
                position = live.index(path)
                if position < limit:
                    inherited = path.name
                    break
            if not waiting(position + 1, limit):
                yield None
                return
            time.sleep(0.25)
        yield inherited
    finally:
        if ticket is not None:
            with (root / "mutex").open("a") as mutex:
                fcntl.flock(mutex, fcntl.LOCK_EX)
                ticket.close()
                path.unlink(missing_ok=True)
