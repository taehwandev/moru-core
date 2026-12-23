"""Owner: macOS build footprint sampling; allowed imports: stdlib; forbidden imports: HQ, workflow;
callers/tests: agent_shell_run, test_agent_build_queue; verification: isolated process groups.

macOS checks each heavy group's footprint including compressed memory every 10s.
MORU_BUILD_MEMORY_MIB overrides 75% of RAM per job (0 disables). Only measured
excess triggers TERM then KILL and exit 137. See output.log and status.json for largest PID.
"""

import ctypes
import os
import subprocess
import sys

MIB = 1 << 20
SAMPLE_SECONDS = 10
PROC_PGRP_ONLY = 2
RUSAGE_INFO_V0 = 0


class Usage(ctypes.Structure):
    # Darwin sys/resource.h, rusage_info_v0. Footprint includes compressed
    # private pages that disappear from the resident set under pressure.
    _fields_ = [("uuid", ctypes.c_ubyte * 16),
                ("through_resident", ctypes.c_uint64 * 7),
                ("phys_footprint", ctypes.c_uint64),
                ("start", ctypes.c_uint64), ("exit", ctypes.c_uint64)]


def limit_bytes():
    if sys.platform != "darwin":
        return 0
    try:
        override = os.getenv("MORU_BUILD_MEMORY_MIB")
        if override is not None:
            return max(0, int(override)) * MIB
        memory = subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.memsize"], timeout=3)
        # Allow build peaks up to 18 GiB on a 24 GiB Mac, leaving 6 GiB
        # for the OS with one active job. Concurrent jobs have separate limits.
        return int(memory) * 3 // 4
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def sample_group(leader):
    """Only sample the private group created by Popen(start_new_session=True)."""
    try:
        lib = ctypes.CDLL("/usr/lib/libproc.dylib")
        pids = (ctypes.c_int * 4096)()
        size = lib.proc_listpids(PROC_PGRP_ONLY, leader, pids, ctypes.sizeof(pids))
        if not 0 < size < ctypes.sizeof(pids):
            return None
        members = set(pids[:size // ctypes.sizeof(ctypes.c_int)])
        if leader not in members:
            return None
        usage = Usage()
        footprints = {}
        for pid in members:
            if pid <= 0 or lib.proc_pid_rusage(pid, RUSAGE_INFO_V0, ctypes.byref(usage)):
                return None
            if os.getpgid(pid) != leader or usage.exit:
                return None
            footprints[pid] = usage.phys_footprint
        largest = max(footprints, key=footprints.get)
        return {"footprintBytes": sum(footprints.values()), "largestPid": largest,
                "largestBytes": footprints[largest]}
    except (AttributeError, OSError, ValueError):
        return None
