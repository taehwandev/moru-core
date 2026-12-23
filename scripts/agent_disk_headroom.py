"""Owner: local disk headroom policy; allowed imports: stdlib; forbidden imports: HQ and workflow;
callers/tests: agent_build_queue, agent-preflight, test_agent_build_queue;
verification: injected filesystem availability and real macOS statvfs.
"""

import os


GB = 10**9
THRESHOLDS = (
    ("disk_emergency", "MORU_DISK_EMERGENCY_FREE_GB", 8),
    ("disk_low", "MORU_DISK_BUILD_HOLD_FREE_GB", 15),
    ("disk_warning", "MORU_DISK_WARN_FREE_GB", 25),
)


def _threshold(env, default):
    try:
        value = int(os.getenv(env, str(default)))
        return value if value >= 0 else default
    except ValueError:
        return default


def disk_headroom(path, *, statvfs=None):
    """Report user-available bytes and the highest active tier on this volume."""
    try:
        stats = (os.statvfs if statvfs is None else statvfs)(path)
        free_bytes = stats.f_bavail * stats.f_frsize
    except OSError:
        return {"status": "unknown", "freeBytes": None, "cleanupRecommended": False}

    for status, env, default in THRESHOLDS:
        threshold = _threshold(env, default) * GB
        if free_bytes < threshold:
            return {"status": status, "freeBytes": free_bytes, "thresholdBytes": threshold,
                    "cleanupRecommended": True}
    return {"status": "ok", "freeBytes": free_bytes, "cleanupRecommended": False}
