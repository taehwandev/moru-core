"""Install bounded Moru Core maintenance as a macOS LaunchAgent."""

from __future__ import annotations

import os
import plistlib
import pwd
import subprocess
import sys
from pathlib import Path


LAUNCH_AGENT_LABEL = "com.taehwandev.moru-core.maintenance"
MAINTENANCE_INTERVAL_SECONDS = 24 * 60 * 60


def _same_json(left, right) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(
            k in right and _same_json(v, right[k]) for k, v in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_scheduler_policy(payload: dict, fallback: dict) -> dict:
    from support.native_probe_transport import NativeProbe

    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", "maintenance-scheduler-policy", payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _plan_scheduler_action(
    *, platform: str, dry_run: bool, matches: bool, loaded: bool,
    isolated_home: bool, health_status: str,
) -> dict:
    if platform != "darwin":
        expected = {
            "supported": False, "write_plist": False, "bootout": False,
            "bootstrap": False, "final_status": "unsupported",
        }
    elif isolated_home:
        expected = {
            "supported": True, "write_plist": not dry_run and not matches,
            "bootout": False, "bootstrap": False, "final_status": health_status,
        }
    elif not dry_run and health_status == "missing":
        expected = {
            "supported": True, "write_plist": not matches, "bootout": loaded,
            "bootstrap": True, "final_status": "installed",
        }
    else:
        expected = {
            "supported": True, "write_plist": False, "bootout": False,
            "bootstrap": False, "final_status": health_status,
        }
    return _exact_scheduler_policy(
        {
            "kind": "action_plan", "platform": platform, "dry_run": bool(dry_run),
            "matches": bool(matches), "loaded": bool(loaded),
            "isolated_home": bool(isolated_home), "health_status": health_status,
        },
        expected,
    )


def _scheduler_health(matches: bool, loaded: bool, isolated_home: bool) -> str:
    from support.native_probe_transport import NativeProbe

    result = NativeProbe.request("--setup-probe", "scheduler-health", {
        "matches": matches,
        "loaded": loaded,
        "isolated_home": isolated_home,
    })
    if result is not None and set(result) == {"decision"}:
        decision = result["decision"]
        if decision in ("ok", "missing", "skipped_isolated_home"):
            return decision
    if isolated_home:
        return "skipped_isolated_home"
    return "ok" if matches and loaded else "missing"


def configure_maintenance_scheduler(root: Path, dry_run: bool) -> list[dict]:
    """Ensure one daily, bounded maintenance pass for the active Moru root."""
    if sys.platform != "darwin":
        return []

    resolved_root = root.resolve()
    target = (
        Path.home()
        / "Library"
        / "LaunchAgents"
        / f"{LAUNCH_AGENT_LABEL}.plist"
    )
    expected = _launch_agent_plist(resolved_root)
    current = target.read_bytes() if target.is_file() else b""
    domain = f"gui/{os.getuid()}"
    service = f"{domain}/{LAUNCH_AGENT_LABEL}"
    matches = current == expected
    isolated_home = Path.home().resolve() != _account_home().resolve()
    loaded = False if isolated_home else (_launchctl(["print", service]).returncode == 0)
    health_status = _scheduler_health(matches, loaded, isolated_home)
    plan = _plan_scheduler_action(
        platform=sys.platform, dry_run=dry_run, matches=matches,
        loaded=loaded, isolated_home=isolated_home, health_status=health_status,
    )
    if plan["write_plist"]:
        _write_atomic(target, expected)
    if plan["bootout"]:
        stopped = _launchctl(["bootout", service])
        if stopped.returncode != 0:
            raise RuntimeError("could not unload the stale Moru maintenance LaunchAgent")
    if plan["bootstrap"]:
        started = _launchctl(["bootstrap", domain, str(target)])
        if started.returncode != 0:
            raise RuntimeError("could not load the Moru maintenance LaunchAgent")
    status = plan["final_status"]

    return [
        {
            "tool": "moru",
            "hook": "maintenance.launchd",
            "status": status,
            "path": str(target),
        }
    ]


def _launch_agent_plist(root: Path) -> bytes:
    script_path = str(root / "scripts" / "agent-os-maintenance.py")
    expected = {
        "Label": LAUNCH_AGENT_LABEL,
        "ProgramArguments": [
            sys.executable,
            script_path,
            "--all-projects",
            "--project",
            str(root),
            "--max-records",
            "100",
        ],
        "WorkingDirectory": str(root),
        "RunAtLoad": True,
        "StartInterval": MAINTENANCE_INTERVAL_SECONDS,
        "ProcessType": "Background",
        "Nice": 10,
    }
    payload = _exact_scheduler_policy(
        {
            "kind": "plist_spec",
            "label": LAUNCH_AGENT_LABEL,
            "python_executable": sys.executable,
            "root": str(root),
            "script_path": script_path,
            "interval_seconds": MAINTENANCE_INTERVAL_SECONDS,
            "max_records": 100,
        },
        expected,
    )
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=False)


def _account_home() -> Path:
    """The account's own home directory, whatever HOME says."""

    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def _launchctl(arguments: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["launchctl", *arguments],
        text=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def _write_atomic(target: Path, content: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".plist.tmp")
    temporary.write_bytes(content)
    temporary.chmod(0o644)
    temporary.replace(target)
