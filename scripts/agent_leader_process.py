"""Verify and signal local HQ work by process identity and session ownership.

owner: HQ process signaling; allowed imports: Python stdlib;
forbidden imports: provider runtimes, workflow gates, network;
callers/tests: agent_sub_run.py and tests/test_moru_project_leader.py;
verification: python3 -m unittest tests.test_moru_project_leader.
"""

from __future__ import annotations

import ctypes
import os
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

_SESSION_KEY = b"MORU_SESSION_ID="
_CONTROL_NAMES = {b"moru-control", b"moru-control.mjs", b"moru control", b"hq-dispatch"}
_RUNTIME_NAMES = {b"claude", b"codex", b"agy", b"agy-real", b"grok"}


@dataclass(frozen=True)
class _Process:
    parent: int
    group: int
    uid: int
    real_uid: int
    started: str
    name: str


def _processes(pid: int | None = None) -> dict[int, _Process]:
    selection = ["-ax"] if pid is None else ["-p", str(pid)]
    result = subprocess.run(
        ["/bin/ps", *selection, "-o", "pid=,ppid=,pgid=,uid=,ruid=,lstart=,ucomm="],
        env={"LC_ALL": "C"}, capture_output=True, text=True, errors="replace", timeout=5,
    )
    if result.returncode and not (pid is not None and result.returncode == 1):
        raise ValueError("could not inspect local processes")
    processes = {}
    for line in result.stdout.splitlines():
        number, parent, group, uid, real_uid, *description = line.split(maxsplit=10)
        processes[int(number)] = _Process(int(parent), int(group), int(uid), int(real_uid),
                                          " ".join(description[:5]), description[5].rstrip())
    return processes


def _parse_darwin_args(data: bytes) -> tuple[list[bytes], list[bytes]]:
    # KERN_PROCARGS2 returns argc, the executable path, NUL padding, argv, then envp.
    count = int.from_bytes(data[:4], sys.byteorder, signed=True)
    executable, separator, rest = data[4:].partition(b"\0")
    args = rest.lstrip(b"\0").split(b"\0")
    if not executable or not separator or not 0 < count < len(args):
        raise ValueError("could not identify process arguments")
    return [executable, *args[:count]], args[count:]


def _process_arguments(pid: int) -> tuple[list[bytes], list[bytes]]:
    if sys.platform == "darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
        buffer = ctypes.create_string_buffer(os.sysconf("SC_ARG_MAX"))
        size = ctypes.c_size_t(len(buffer))
        if libc.sysctl(mib, 3, buffer, ctypes.byref(size), None, 0):
            raise OSError("could not read process arguments")
        return _parse_darwin_args(buffer.raw[:size.value])
    if sys.platform == "linux":
        proc = Path("/proc") / str(pid)
        return ((proc / "cmdline").read_bytes().split(b"\0"),
                (proc / "environ").read_bytes().split(b"\0"))
    raise ValueError("process ownership lookup is unavailable on this platform")


def _owned(pid: int, process: _Process | None, sessions: set[bytes], leader: bytes) -> bool:
    if pid <= 1 or process is None or process.uid != os.geteuid() or process.real_uid != os.getuid():
        return False
    try:
        argv, environ = _process_arguments(pid)
    except (OSError, ValueError):
        return False
    tags = [entry[len(_SESSION_KEY):] for entry in environ if entry.startswith(_SESSION_KEY)]
    if len(tags) != 1 or tags[0] not in sessions:
        return False
    # Moru Control is commonly a Node script, so the executable alone is insufficient.
    names = {os.path.basename(arg).lower() for arg in argv if arg}
    names.add(os.fsencode(process.name).lower())
    if names & _CONTROL_NAMES:
        return False
    return tags[0] != leader or not names & _RUNTIME_NAMES


def _ancestors(processes: dict[int, _Process]) -> set[int]:
    protected = {0, 1}
    pid = os.getpid()
    if pid not in processes:
        raise ValueError("could not identify the process running the HQ command")
    while pid not in protected and pid in processes:
        protected.add(pid)
        pid = processes[pid].parent
    return protected


def signal_owned_processes(pids: list[int], leader_session: str, child_sessions: set[str],
                           signum: signal.Signals) -> dict:
    """Signal verified members individually, including eligible group peers and descendants."""
    if any(not 1 < pid <= 2**31 - 1 for pid in pids):
        raise ValueError("each PID must be a positive process ID greater than 1")
    leader = leader_session.encode()
    sessions = {leader, *(session.encode() for session in child_sessions)}
    processes = _processes()
    protected = _ancestors(processes)
    protected_groups = {processes[pid].group for pid in protected if pid in processes and pid > 1}
    for pid in pids:
        if pid in protected or not _owned(pid, processes.get(pid), sessions, leader):
            raise ValueError(f"PID {pid} is not stoppable by this HQ leader")

    group_ids = {processes[pid].group for pid in pids} - protected_groups - {0, 1}
    candidates = set(pids)
    candidates.update(pid for pid, process in processes.items() if process.group in group_ids)
    children: dict[int, list[int]] = {}
    for pid, process in processes.items():
        children.setdefault(process.parent, []).append(pid)
    pending = list(candidates)
    while pending:
        for child in children.get(pending.pop(), ()):
            if child not in candidates:
                candidates.add(child)
                pending.append(child)

    signaled = []
    # Signal requested roots last so a worker does not exit before its children receive the signal.
    for pid in sorted(candidates - protected, key=lambda pid: (pid in pids, pid)):
        current = _processes(pid).get(pid)
        if current != processes[pid] or not _owned(pid, current, sessions, leader):
            continue
        try:
            os.kill(pid, signum)
        except ProcessLookupError:
            continue
        signaled.append(pid)
    return {"signaledPids": signaled, "skippedPids": sorted(set(pids) - set(signaled))}
