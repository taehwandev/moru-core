"""Process-liveness evidence for the owner of a Moru Core run.

A run outlives every process that reports on it, so the registry cannot tell a
slow agent from a dead one by timestamps alone. This module answers the one
question that separates them -- is the process that owns this run still there?
-- and it deliberately knows nothing about how runs are stored.
"""

from __future__ import annotations

import functools
import os
import subprocess
import sys
from pathlib import Path
from typing import Any


# A living owner buys a run more silence, never unlimited silence. Letting
# liveness veto recovery outright would hand the shared evidence path back to
# the deadlock the sweep exists to break, because a crashed agent can leave an
# owner that outlives it. Past this multiple of the staleness window the run is
# failed whatever its owner looks like, so the path always frees itself.
LIVE_OWNER_GRACE_MULTIPLIER = 12


# Executable names that are an agent runtime itself, never something above one.
_RUNTIME_PROCESS_NAMES = {
    "agy": "antigravity", "agy-real": "antigravity", "codex": "codex",
    "claude": "claude", "grok": "grok", "muse": "muse",
}


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(
            k in right and _same_json(v, right[k]) for k, v in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_owner_policy(payload: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    from support.native_probe_transport import NativeProbe

    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", "watchdog-owner-policy", payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _runtime_of(name: str) -> str:
    # Grok installs a platform binary (grok-macos-aarch64) behind its `grok` link.
    runtime = _RUNTIME_PROCESS_NAMES.get(name) or (
        "grok" if name.startswith(("grok-macos", "grok-linux")) else "")
    return runtime or ("muse" if name.startswith("muse-bin-") else "")


def _classify_runtime_name_policy(name: str) -> str:
    return _exact_owner_policy({"kind": "runtime_name", "name": name}, {"runtime": _runtime_of(name)})["runtime"]


def _parse_proc_stat_policy(stat_text: str) -> dict[str, Any]:
    name, sep, tail = stat_text.partition("(")[2].rpartition(")")
    if not sep:
        fallback = {"valid": False, "name": "", "ppid": 0, "start_token": ""}
    else:
        fields = tail.split()
        try:
            ppid = int(fields[1]) if len(fields) > 1 else 0
            valid = len(fields) > 1
        except ValueError:
            ppid, valid = 0, False
        fallback = {
            "valid": valid, "name": name, "ppid": ppid,
            "start_token": fields[19] if len(fields) > 19 else "",
        }
    return _exact_owner_policy({"kind": "parse_proc_stat", "stat": stat_text}, fallback)


def _evaluate_owner_liveness_policy(
    owner: Any, *, is_posix: bool, pid_exists: bool, current_start_token: str,
) -> dict[str, Any]:
    pid: int | None = None
    if isinstance(owner, dict):
        try:
            parsed = int(owner.get("pid"))
            if parsed >= 1:
                pid = parsed
        except (TypeError, ValueError):
            pid = None
    recorded = pid is not None
    if not is_posix:
        fallback = {"recorded": recorded, "pid": pid, "gone": True, "death_proven": False, "reason": "non_posix"}
    elif not recorded:
        fallback = {"recorded": False, "pid": None, "gone": True, "death_proven": False, "reason": "unrecorded_owner"}
    elif not pid_exists:
        fallback = {"recorded": True, "pid": pid, "gone": True, "death_proven": True, "reason": "pid_absent"}
    else:
        rec_tok = str(owner.get("start_token") or "")
        reused = bool(rec_tok and current_start_token and rec_tok != current_start_token)
        reason = "pid_reused" if reused else ("pid_alive_unverified_token" if not rec_tok or not current_start_token else "pid_alive_matched")
        fallback = {"recorded": True, "pid": pid, "gone": reused, "death_proven": reused, "reason": reason}
    safe_owner = owner if isinstance(owner, dict) else None
    return _exact_owner_policy(
        {"kind": "evaluate_liveness", "is_posix": bool(is_posix), "owner": safe_owner,
         "pid_exists": bool(pid_exists), "current_start_token": str(current_start_token)},
        fallback,
    )


def process_owner(*, current_process: bool = False) -> dict[str, Any]:
    """Identify the runtime owner, or this hook process for a transient claim.

    Neither end of the process tree works as a liveness anchor. The hook and
    the shell that ran it exit within the same tool call, so they look dead
    while the agent is still working; the terminal above them survives the
    agent, so it looks alive after the agent is gone. Between them sits the
    launcher of the current job -- the parent of the session leader -- which
    for a real hook invocation resolves to the agent runtime itself: it spans
    every hook of the session and disappears when that session ends. A detached
    runtime may lead its session or run beneath a wrapper that records its exit.
    In either case the runtime in the hook's ancestry is the anchor.

    ``current_process`` is deliberately narrow. A preflight claim exists only
    while one start hook is executing, so that claim must die with the hook
    rather than inherit the much longer-lived runtime owner. Normal runs keep
    the launcher-anchored default described above.

    Only POSIX hosts can probe another process safely, so elsewhere the run
    records no owner and keeps the older timestamp-only recovery contract
    rather than an identity nothing can ever check.
    """

    if os.name != "posix":
        return {}
    if current_process:
        pid = os.getpid()
        start_token = _process_start_token(pid)
    else:
        pid, start_token = _owner_identity()
    if pid < 1:
        return {}
    return {"pid": pid, "start_token": start_token}


def owner_is_gone(owner: Any) -> bool:
    """Report only proof of death, never mere suspicion.

    Ambiguity on a host that can probe processes -- a missing start time, a
    permission error -- resolves to "still alive", because wrongly preserving a
    dead record costs one stale entry while wrongly failing a live run destroys
    an agent's in-flight work. Two cases carry no owner evidence at all and keep
    the older timestamp-only contract so they cannot hold the shared evidence
    path forever: records written before owners existed, and hosts where
    probing a pid would terminate it instead of testing it.
    """

    if os.name != "posix" or not isinstance(owner, dict):
        return True
    try:
        pid = int(owner.get("pid"))
    except (TypeError, ValueError):
        return True
    if pid < 1 or not _pid_exists(pid):
        return True
    recorded = str(owner.get("start_token") or "")
    current = _process_start_token(pid)
    return bool(recorded and current and recorded != current)


def owner_death_is_proven(owner: Any) -> bool:
    """Answer the stricter question: did we record an owner, and is it gone?

    ``owner_is_gone`` folds "no evidence" into "gone" so records that never
    carried an owner keep falling through to the timestamp contract. A caller
    that acts on death alone, with no waiting period behind it, needs evidence
    to have existed in the first place -- otherwise every run on a host that
    cannot identify an owner would be declared dead the moment it registered.
    """

    if os.name != "posix" or not _owner_is_recorded(owner):
        return False
    return owner_is_gone(owner)


def is_recorded_owner(owner: Any) -> bool:
    """True when the record actually names an owning process.

    Callers that gate a mutation on ownership need to tell "owned by someone
    else" apart from "never recorded", because only the first is a refusal.
    """

    if not isinstance(owner, dict):
        return False
    try:
        return int(owner.get("pid")) >= 1
    except (TypeError, ValueError):
        return False


def _owner_is_recorded(owner: Any) -> bool:
    return is_recorded_owner(owner)


@functools.lru_cache(maxsize=1)
def _owner_identity() -> tuple[int, str]:
    """Resolve the owner once; it cannot change while this process runs."""

    pid = _owner_pid()
    return pid, _process_start_token(pid) if pid > 0 else ""


def _owner_pid() -> int:
    getsid = getattr(os, "getsid", None)
    if getsid is None:
        return 0
    try:
        leader = int(getsid(0))
    except OSError:
        return 0
    leader_name = _process_name(leader) if leader > 1 else ""
    ancestors: list[dict[str, Any]] = []
    if not (leader > 1 and _runtime_of(leader_name)):
        pid = leader if os.getpid() == leader else os.getppid()
        for _ in range(32):
            if pid <= 1 or pid == leader:
                break
            pname = _process_name(pid)
            ancestors.append({"pid": pid, "name": pname})
            if _runtime_of(pname):
                break
            pid = _parent_pid(pid)
    launcher = 0 if (leader > 1 and _runtime_of(leader_name)) or (ancestors and _runtime_of(ancestors[-1]["name"])) else _parent_pid(leader)
    if leader > 1 and _runtime_of(leader_name):
        expected = {"anchor_pid": leader, "reason": "runtime_leader"}
    elif ancestors and _runtime_of(ancestors[-1]["name"]):
        expected = {"anchor_pid": ancestors[-1]["pid"], "reason": "runtime_ancestor"}
    elif launcher == 1:
        expected = {"anchor_pid": leader, "reason": "init_reparented_leader"}
    elif launcher > 1:
        expected = {"anchor_pid": launcher, "reason": "launcher"}
    else:
        expected = {"anchor_pid": 0, "reason": "unavailable"}
    return _exact_owner_policy(
        {"kind": "select_anchor", "session_leader": leader, "leader_name": leader_name,
         "ancestors": ancestors, "launcher_pid": launcher},
        expected,
    )["anchor_pid"]


def _parent_pid(pid: int) -> int:
    """Read one process's parent without /proc, which macOS does not have."""

    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        parsed = _parse_proc_stat_policy(stat)
        if parsed["valid"]:
            return parsed["ppid"]
    except OSError:
        pass
    parent = _darwin_parent_pid(pid)
    if parent:
        return parent
    try:
        result = subprocess.run(
            ["ps", "-o", "ppid=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return int(result.stdout.strip() or 0)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def _process_name(pid: int) -> str:
    """Executable name of one process, empty when it cannot be read."""

    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        return stat.partition("(")[2].rpartition(")")[0]
    except OSError:
        return _darwin_process_info(pid)[1]


def _darwin_parent_pid(pid: int) -> int:
    return _darwin_process_info(pid)[0]


def _darwin_process_info(pid: int) -> tuple[int, str, str]:
    """Read process metadata without invoking ps, which tool sandboxes can deny."""
    if sys.platform != "darwin" or pid < 1:
        return 0, "", ""

    import ctypes

    class ProcBsdInfo(ctypes.Structure):
        _fields_ = [
            ("pbi_flags", ctypes.c_uint32),
            ("pbi_status", ctypes.c_uint32),
            ("pbi_xstatus", ctypes.c_uint32),
            ("pbi_pid", ctypes.c_uint32),
            ("pbi_ppid", ctypes.c_uint32),
            ("pbi_uid", ctypes.c_uint32),
            ("pbi_gid", ctypes.c_uint32),
            ("pbi_ruid", ctypes.c_uint32),
            ("pbi_rgid", ctypes.c_uint32),
            ("pbi_svuid", ctypes.c_uint32),
            ("pbi_svgid", ctypes.c_uint32),
            ("rfu_1", ctypes.c_uint32),
            ("pbi_comm", ctypes.c_char * 16),
            ("pbi_name", ctypes.c_char * 32),
            ("pbi_nfiles", ctypes.c_uint32),
            ("pbi_pgid", ctypes.c_uint32),
            ("pbi_pjobc", ctypes.c_uint32),
            ("e_tdev", ctypes.c_uint32),
            ("e_tpgid", ctypes.c_uint32),
            ("pbi_nice", ctypes.c_int32),
            ("pbi_start_tvsec", ctypes.c_uint64),
            ("pbi_start_tvusec", ctypes.c_uint64),
        ]

    try:
        libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        proc_pidinfo = libproc.proc_pidinfo
        proc_pidinfo.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint64,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        proc_pidinfo.restype = ctypes.c_int
        info = ProcBsdInfo()
        size = ctypes.sizeof(info)
        written = proc_pidinfo(pid, 3, 0, ctypes.byref(info), size)
    except (AttributeError, OSError, TypeError, ValueError):
        return 0, "", ""
    if written != size:
        return 0, "", ""
    name = (info.pbi_name or info.pbi_comm).decode(errors="replace")
    birth = f"{info.pbi_start_tvsec}-{info.pbi_start_tvusec}"
    return int(info.pbi_ppid), name, birth


@functools.lru_cache(maxsize=1)
def runtime_ancestor() -> tuple[str, str]:
    """Nearest recognized runtime executable and a hook-independent process identity."""
    pid = os.getppid()
    for _ in range(32):
        if pid <= 1:
            break
        if sys.platform == "darwin":
            parent, name, birth = _darwin_process_info(pid)
        else:
            try:
                stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
                name, _, tail = stat.partition("(")[2].rpartition(")")
                fields = tail.split()
                parent, birth = int(fields[1]), fields[19]
            except (OSError, IndexError, ValueError):
                break
        runtime = _runtime_of(name)
        if runtime:
            return _classify_runtime_name_policy(name), f"pid-{pid}-{birth}"
        pid = parent
    return "", ""


def _pid_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (OSError, ValueError, OverflowError):
        return True
    return True


def _process_start_token(pid: int) -> str:
    """Bind a recorded pid to one process so pid reuse cannot fake liveness.

    Linux exposes the boot-relative start time in ``/proc/<pid>/stat``, and
    macOS exposes it through ``libproc.proc_pidinfo``. Where neither is
    available, the empty token drops the reuse check so live work is never
    failed on missing metadata.
    """

    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        fields = stat.rpartition(")")[2].split()
        if len(fields) > 19:
            return fields[19]
    except OSError:
        pass
    if sys.platform == "darwin":
        return _darwin_process_info(pid)[2]
    return ""
