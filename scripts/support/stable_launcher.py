"""Install a stable Moru Core launcher for user-level runtime hooks."""

from __future__ import annotations

import os
from pathlib import Path


LAUNCHER_NAME = "moru-hook"
STATE_DIR_NAME = ".moru"
ROOT_POINTER_NAME = "moru-root"


def stable_launcher_path() -> Path:
    return Path.home() / STATE_DIR_NAME / "bin" / LAUNCHER_NAME


def stable_root_pointer_path() -> Path:
    return Path.home() / STATE_DIR_NAME / ROOT_POINTER_NAME


def _same_json(left: object, right: object) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_launcher_policy(operation: str, payload: dict, fallback: dict, *, native: bool = True) -> dict:
    if not native:
        return fallback
    from support.native_probe_transport import NativeProbe

    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _root_guard_policy(root: Path, pointer_path: Path, *, native: bool = True) -> dict:
    target_resolved = Path(root).resolve(strict=False)
    current = _read_text(pointer_path).strip()
    current_path = Path(current) if current else None
    current_norm = str(current_path) if current_path is not None else ""
    current_parts = list(current_path.resolve(strict=False).parts) if current_path is not None else []
    target_parts = list(target_resolved.parts)
    target_disposable = _parts_disposable(target_parts)
    current_disposable = bool(current) and _parts_disposable(current_parts)
    current_exists_dir = bool(current_path is not None and current_path.is_dir())
    downgrades = (
        target_disposable and bool(current) and current_norm != str(target_resolved)
        and not current_disposable and current_exists_dir
    )
    detail = (
        f"refusing to repoint the shared root from {current} "
        f"to the task worktree {target_resolved}; run the installer from the main checkout"
    ) if downgrades else None
    fallback = {
        "target_disposable": target_disposable,
        "current_disposable": current_disposable,
        "downgrades": downgrades,
        "detail": detail,
    }
    return _exact_launcher_policy("stable-launcher-root-guard", {
        "target_root_parts": target_parts, "target_root": str(target_resolved),
        "current_pointer": current, "current_norm": current_norm,
        "current_pointer_parts": current_parts, "current_exists_dir": current_exists_dir,
    }, fallback, native=native)


def _parts_disposable(parts: list[str] | tuple[str, ...]) -> bool:
    return any(parts[index] == STATE_DIR_NAME and parts[index + 1] == "worktrees" for index in range(len(parts) - 1))


def _install_plan_policy(mode: str, payload: dict, *, native: bool = True) -> dict:
    if mode == "install_plan":
        lp, pp = payload["launcher_path"], payload["pointer_path"]
        if payload["downgrades"]:
            blocked = {"status": "blocked", "detail": payload["detail"]}
            fallback = {
                "install_native": False, "write_launcher": False, "write_pointer": False,
                "rows": [
                    {"tool": "moru", "hook": "stable_launcher", "path": lp, **blocked},
                    {"tool": "moru", "hook": "root_pointer", "path": pp, **blocked},
                ],
            }
        elif payload["dry_run"]:
            fallback = {
                "install_native": False, "write_launcher": False, "write_pointer": False,
                "rows": [
                    {"tool": "moru", "hook": "stable_launcher", "status": "ok" if payload["launcher_ok"] else "missing", "path": lp},
                    {"tool": "moru", "hook": "root_pointer", "status": "ok" if payload["pointer_ok"] else "missing", "path": pp},
                ],
            }
        else:
            fallback = {
                "install_native": bool(payload["has_native"] and not payload["native_ok"]),
                "write_launcher": not payload["launcher_ok"],
                "write_pointer": not payload["pointer_ok"],
                "rows": [
                    {"tool": "moru", "hook": "stable_launcher", "status": "ok" if payload["launcher_ok"] else "installed", "path": lp},
                    {"tool": "moru", "hook": "root_pointer", "status": "ok" if payload["pointer_ok"] else "installed", "path": pp},
                ],
            }
    elif mode == "issue_classify":
        issue = "launcher" if not payload["launcher_ok"] else ("pointer" if not payload["pointer_ok"] else "")
        label = "stable launcher" if issue == "launcher" else "root pointer"
        msg = f"Moru Core {label} is missing or stale. Run: python3 {payload['setup_script_path']}" if issue else ""
        fallback = {"issue": issue, "message": msg}
    else:
        raise ValueError(f"unsupported stable launcher install mode: {mode}")
    return _exact_launcher_policy("stable-launcher-install-plan", {"mode": mode, **payload}, fallback, native=native)


def is_disposable_root(root: Path) -> bool:
    """Whether this checkout is a task worktree, which outlives its task."""

    return _parts_disposable(Path(root).resolve(strict=False).parts)


def downgrades_the_shared_root(root: Path, pointer_path: Path) -> bool:
    """Whether this would repoint a durable shared root at a disposable one.

    Every runtime on the machine reads this pointer, so aiming it at a task
    worktree leaves the bridge dangling the moment that task is cleaned up --
    and the repair then needs the tooling the pointer no longer finds. It
    happens by accident: running the installer from a worktree is how you test
    it, and the side effect is machine-wide and silent.

    Installing *from* a worktree is not itself the problem, which is why the
    first attempt at this guard was wrong: it refused outright and broke
    developing Moru in a worktree against a throwaway home. The loss is specific
    -- replacing a durable root that still exists with a disposable one -- so
    that is what this asks. A first install, a repeat of the same target, and a
    pointer that is already a worktree all lose nothing and are left alone.
    """

    return bool(_root_guard_policy(root, pointer_path, native=False)["downgrades"])


def _preview_rows(facts: dict, launcher_path: Path, pointer_path: Path) -> list[dict]:
    # Keep home paths local and accept only a complete, read-only plan.
    expected = _install_plan_policy("install_plan", {
        "downgrades": False, "detail": None, "dry_run": True,
        "launcher_ok": facts["exists"] and facts["text_matches"] and facts["executable"] and facts["native_ok"],
        "pointer_ok": facts["pointer_exists"] and facts["pointer_matches"],
        "has_native": facts["has_native"], "native_ok": facts["native_ok"],
        "launcher_path": "launcher", "pointer_path": "pointer",
    }, native=False)
    try:
        plan = _exact_launcher_policy("stable-launcher-preview", facts, expected)
    except (ImportError, OSError, RuntimeError, ValueError):
        plan = expected
    paths = {"launcher": str(launcher_path), "pointer": str(pointer_path)}
    return [{"tool": row["tool"], "hook": row["hook"], "status": row["status"], "path": paths[row["path"]]}
            for row in plan["rows"]]


def ensure_stable_launcher(root: Path, dry_run: bool) -> list[dict]:
    """Install or verify the home-stable launcher and root pointer."""
    from support.native_launcher_install import artifact_plan, install_native, installed_matches

    launcher_path = stable_launcher_path()
    pointer_path = stable_root_pointer_path()
    guard = _root_guard_policy(root, pointer_path, native=False)
    if guard["downgrades"]:
        return _install_plan_policy("install_plan", {
            "downgrades": True, "detail": guard["detail"], "dry_run": bool(dry_run),
            "launcher_ok": False, "pointer_ok": False, "has_native": False, "native_ok": True,
            "launcher_path": str(launcher_path), "pointer_path": str(pointer_path),
        }, native=False)["rows"]
    root_text = f"{root.resolve()}\n"
    native = artifact_plan(root, launcher_path)
    native_ok = native is None or installed_matches(native)
    launcher_text = _launcher_script_text(native=native is not None)
    exists = launcher_path.exists()
    text_matches = exists and _read_text(launcher_path) == launcher_text
    executable = text_matches and _is_executable(launcher_path)
    pointer_exists = pointer_path.exists()
    pointer_ok = pointer_exists and _read_text(pointer_path) == root_text
    if dry_run:
        return _preview_rows({
            "exists": exists, "text_matches": text_matches, "executable": executable,
            "has_native": native is not None, "native_ok": native_ok,
            "pointer_exists": pointer_exists, "pointer_matches": pointer_ok,
        }, launcher_path, pointer_path)
    launcher_ok = executable and native_ok
    plan = _install_plan_policy("install_plan", {
        "downgrades": False, "detail": None, "dry_run": bool(dry_run),
        "launcher_ok": launcher_ok, "pointer_ok": pointer_ok,
        "has_native": native is not None, "native_ok": native_ok,
        "launcher_path": str(launcher_path), "pointer_path": str(pointer_path),
    }, native=False)
    if plan["install_native"] and native is not None:
        install_native(native)
    if plan["write_launcher"]:
        launcher_path.parent.mkdir(parents=True, exist_ok=True)
        launcher_path.write_text(launcher_text)
        launcher_path.chmod(0o755)
    if plan["write_pointer"]:
        pointer_path.parent.mkdir(parents=True, exist_ok=True)
        pointer_path.write_text(root_text)
    return plan["rows"]


def stable_launcher_issue(root: Path, *, native_check: bool = False) -> str:
    """Return a preflight warning when the stable launcher is absent or stale."""
    from support.native_launcher_install import artifact_plan, installed_matches

    launcher_path = stable_launcher_path()
    pointer_path = stable_root_pointer_path()
    native = artifact_plan(root, launcher_path)
    expected = _launcher_script_text(native=native is not None)
    issue = _native_launcher_issue(root, expected, native) if native_check and native else None
    setup_script = str(root / "scripts" / "setup-agent-hooks.py")
    if issue is not None:
        return _install_plan_policy("issue_classify", {
            "launcher_ok": issue != "launcher", "pointer_ok": issue != "pointer",
            "setup_script_path": setup_script,
        }, native=False)["message"]
    exists = launcher_path.exists()
    text_matches = exists and _read_text(launcher_path) == expected
    executable = text_matches and _is_executable(launcher_path)
    artifact_ok = native is None or (executable and installed_matches(native))
    pointer_ok = _read_text(pointer_path) == f"{root.resolve()}\n"
    fallback = _install_plan_policy("issue_classify", {
        "launcher_ok": executable and artifact_ok, "pointer_ok": pointer_ok, "setup_script_path": setup_script,
    }, native=False)
    return _exact_launcher_policy("stable-launcher-status", {
        "exists": exists, "text_matches": text_matches, "executable": executable,
        "artifact_ok": artifact_ok, "pointer_ok": pointer_ok, "setup_script_path": setup_script,
    }, fallback, native=native_check)["message"]


def _native_launcher_issue(root: Path, launcher_text: str, plan: dict) -> str | None:
    import locale
    from support.native_probe_transport import NativeProbe

    if locale.getpreferredencoding(False).lower() != "utf-8":
        return None
    try:
        pointer_text = f"{root.resolve()}\n"
    except (OSError, RuntimeError):
        return None
    result = NativeProbe.request("--completion-probe", "doctor-launcher", {
        "launcher_text": launcher_text,
        "pointer_text": pointer_text,
        "binary_sha256": plan["sha256"],
    }, verified_launcher=plan["source"])
    if result is not None and set(result) == {"issue"} and result["issue"] in ("", "launcher", "pointer"):
        return result["issue"]
    return None


def _read_text(path: Path) -> str:
    try:
        return path.read_text()
    except OSError:
        return ""


def _is_executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _launcher_script_text(native: bool = False) -> str:
    from support.launcher_python import LAUNCHER_SCRIPT

    if native:
        from support.native_launcher_install import native_launcher_header

        return native_launcher_header() + LAUNCHER_SCRIPT.split("\n", 1)[1]
    return LAUNCHER_SCRIPT
