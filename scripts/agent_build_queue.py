"""Owner: local build admission; allowed imports: stdlib and disk headroom; forbidden imports: HQ and workflow;
callers/tests: agent_shell_run, test_agent_build_queue; verification: concurrent CLI runs.
"""

import fcntl
import os
import re
import shlex
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from agent_disk_headroom import disk_headroom


# A job that never ends must not hold everyone else back: after this long it keeps running but frees its slot.
LEASE_SECONDS = 3600


def heavy_shell(args):
    """A build script by name (`sh macos/scripts/build.sh test`), or any heavy command of a `-c` string."""
    for index, arg in enumerate(args):
        if not arg.startswith("-"):
            return bool(re.match(r"(build|test|package)s?\b", Path(arg).name))
        if not arg.startswith("--") and "c" in arg:
            text = (args[index + 1:] or [""])[0].replace("\n", ";")
            parts = [[]]
            try:
                lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
                lexer.whitespace_split = True
                for word in lexer:
                    if set(word) <= set(";&|()"):
                        parts.append([])
                    else:
                        parts[-1].append(word)
            except ValueError:
                return False
            return any(heavy(["env", *part]) for part in parts if part)
    return False


def heavy(command):
    if not command:
        return False
    tool = Path(command[0]).name
    args = command[1:]
    if tool.lower() in {"unity", "unity.exe"}:
        return any(arg.lower() == "-batchmode" for arg in args)
    if tool.lower() in {"il2cpp", "il2cpp.exe"}:
        return args not in ([], ["--help"], ["--version"])
    if tool == "env":
        return heavy(next((args[i:] for i, arg in enumerate(args)
                           if "=" not in arg and not arg.startswith("-")), []))
    if tool in {"sh", "bash", "zsh"}:
        return heavy_shell(args)
    if tool in {"swift-build", "swift-test", "xcodebuild", "pytest", "jest", "vitest", "make", "ninja"}:
        return True
    if tool in {"gradle", "gradlew"}:
        return any(re.search(r"build|assemble|bundle|check|test|compile", a, re.I)
                   for a in args if not a.startswith("-"))
    if re.fullmatch(r"python(?:3(?:\.\d+)?)?", tool):
        script = next((a for a in args if not a.startswith("-")), "")
        return (args[:2] in (["-m", "pytest"], ["-m", "unittest"])
                or bool(re.match(r"(build|package)-.*\.py$", Path(script).name)))
    if tool in {"node", "tsx"}:
        options = iter(args)
        for arg in options:
            if arg in {"--", "-e", "--eval", "-p", "--print"}:
                return False
            if arg in {"--import", "--loader", "--require", "-r", "--conditions", "--tsconfig"}:
                next(options, None)
            elif arg == "--test" or arg.startswith("--test-"):
                return True
            elif not arg.startswith("-"):
                return Path(arg).name in {"tsc", "jest", "vitest"} or (
                    Path(arg).name == "next" and next(options, None) == "build")
        return False
    if tool == "tsc":
        return not any(a in {"--version", "-v", "--help", "-h", "--showConfig"} for a in args)
    if tool in {"npm", "pnpm", "yarn", "bun", "npx"}:
        if args[:1] in (["tsc"], ["tsx"]):
            return heavy(args)
        if args[:2] == ["run", "typecheck"] or args[:1] == ["typecheck"]:
            return True
    if tool in {"npm", "pnpm", "yarn", "bun", "npx", "next", "swift", "cargo", "go"}:
        return any(a.split(":")[0] in {"build", "test", "check", "clippy", "vitest", "jest"} for a in args)
    return False


def lane(command, requested):
    """Keep auto-detection for unflagged runs. A flag alone says nothing about cost."""
    tool, args = Path(command[0]).name, command[1:]
    if tool in {"sh", "bash", "zsh"} and len(args) == 2 and args[0] in {"-c", "-lc"}:
        if not any(c in args[1] for c in ";&|()<>$`\n"):
            try:
                parts = shlex.split(args[1])
            except ValueError:
                parts = []
            if parts:
                return lane(parts, requested)
    if tool == "env":
        for i, arg in enumerate(args):
            if "=" not in arg and not arg.startswith("-"):
                return lane(args[i:], requested)
    if (tool in {"diff", "cmp"} or args == ["--version"]
            or (tool in {"make", "ninja", "xcodebuild"} and args == ["clean"])
            or (args == ["-v"] and tool in {"node", "npm", "tsc", "pnpm", "yarn"})
            or (args == ["-V"] and tool.startswith("python"))
            or (tool == "node" and args[:1] in (["--check"], ["-c"]))
            or (tool in {"sh", "bash", "zsh"} and args[:1] == ["-n"])
            or (tool.startswith("python") and args[:2] == ["-m", "py_compile"])):
        return None
    if tool in {"node", "tsx"} and "--test" in args and heavy(command):
        targets = [a for a in args[args.index("--test")+1:] if not a.startswith("-")]
        if len(targets) == 1 and re.fullmatch(r"[^*?\[\]{}]+\.[cm]?[jt]sx?", targets[0]):
            return "check"
    if tool.startswith("python") and args[:2] == ["-m", "unittest"]:
        targets = [a for a in args[2:] if not a.startswith("-")]
        return "check" if len(targets) == 1 and targets != ["discover"] else "build"
    if tool in {"swiftc", "swift-frontend"} or heavy(command) or re.match(r"(build|test|package)s?\b", tool):
        return "build"
    return "check" if requested else None


def memory_low():
    """Reserve the last 10% for the OS and running jobs. Unknown means slots alone."""
    try:
        if sys.platform == "darwin":
            result = subprocess.run(["/usr/bin/memory_pressure", "-Q"], capture_output=True,
                                    timeout=1, text=True)
            match = re.search(r"System-wide memory free percentage:\s*(\d+)%", result.stdout)
            return bool(match and int(match[1]) < 10)
        if sys.platform.startswith("linux"):
            info = dict(re.findall(r"^(MemTotal|MemAvailable):\s*(\d+)", Path("/proc/meminfo").read_text(), re.M))
            return int(info["MemAvailable"]) * 10 < int(info["MemTotal"])
    except (KeyError, OSError, ValueError, subprocess.SubprocessError):
        pass
    return False


def capacity(check=False):
    with_value = os.getenv("MORU_BUILD_SLOTS", "")
    if not check and re.fullmatch("[1-9][0-9]{0,2}", with_value):
        return int(with_value)
    try:
        if sys.platform == "darwin":
            cores, memory = map(int, subprocess.check_output(
                ["sysctl", "-n", "hw.physicalcpu", "hw.memsize"], timeout=3).split())
        else:
            cores = os.cpu_count() or 1
            memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        if check:
            return max(1, min(cores // 2, memory // (2 << 30)))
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
            # Leave unlocked legacy files to their original owner.
            else:
                if root.name == "checks":
                    path.unlink()
    return live


def overdue(ticket):
    """An admitted ticket has a byte in it, written on admission, so its mtime is the start of the job."""
    status = ticket.stat()
    return status.st_size > 0 and time.time() - status.st_mtime > LEASE_SECONDS


@contextmanager
def admission(waiting, check=False):
    builds = Path.home() / ".moru/build-queue"
    root = builds / "checks" if check else builds
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    limit = capacity(check)
    inherited = os.getenv("MORU_CHECK_TICKET" if check else "MORU_BUILD_TICKET")
    ticket = None
    try:
        while True:
            with (builds / "mutex").open("a") as mutex:
                fcntl.flock(mutex, fcntl.LOCK_EX)
                # A nested check under a build must never wait for a check
                # that is itself waiting for a build. Keep both tokens in env.
                parent = os.getenv("MORU_BUILD_TICKET")
                if check and parent and any(p.name == parent for p in live_tickets(builds)):
                    inherited = parent
                    break
                live = live_tickets(root)
                if ticket is None:
                    if any(p.name == inherited for p in live):
                        break
                    number = int(live[-1].name.split("-")[0]) + 1 if live else 1
                    path = root / f"{number:020d}-{uuid.uuid4().hex}.ticket"
                    ticket = path.open("xb")
                    fcntl.flock(ticket, fcntl.LOCK_EX)
                    live.append(path)
                position = sum(not overdue(other) for other in live[:live.index(path)])
                disk = None if check else disk_headroom(".")
                if disk and disk["status"] in {"disk_low", "disk_emergency"}:
                    reason = "disk_low"
                elif position >= limit:
                    reason = "queue"
                elif memory_low():
                    reason = "memory_low"
                else:
                    ticket.write(b"1")
                    ticket.flush()
                    inherited = path.name
                    break
            if not waiting(position + 1, limit, reason, disk):
                yield None
                return
            time.sleep(0.25)
        yield inherited
    finally:
        if ticket is not None:
            with (builds / "mutex").open("a") as mutex:
                fcntl.flock(mutex, fcntl.LOCK_EX)
                ticket.close()
                path.unlink(missing_ok=True)
