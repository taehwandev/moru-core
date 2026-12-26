"""Run local Moru Core Python entrypoints without spawning Python again."""

from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import io
import os
import sys
import threading
import traceback
from contextvars import ContextVar
from functools import partial
from pathlib import Path
from typing import Callable, Any


_PROCESS_STATE_LOCK = threading.RLock()
_PROMPT_RECEIPTS = ContextVar("moru_prompt_receipts", default=None)


@contextlib.contextmanager
def capture_prompt_receipts():
    """Collect receipts while a unified prompt hook captures one producer's stdout."""
    receipts = []
    token = _PROMPT_RECEIPTS.set(receipts)
    try:
        yield receipts
    finally:
        _PROMPT_RECEIPTS.reset(token)


def prompt_receipt(callback, *args):
    """Standalone hooks already wrote to their output. Captured hooks have not."""
    receipts = _PROMPT_RECEIPTS.get()
    if receipts is None:
        callback(*args)
    else:
        receipts.append(partial(callback, *args))


def run_callable_as_command(
    *,
    command: list[str],
    cwd: Path,
    callback: Callable[[], int | None],
) -> dict[str, Any]:
    old_cwd = Path.cwd()
    stdout = io.StringIO()
    stderr = io.StringIO()
    returncode = 0
    with _PROCESS_STATE_LOCK:
        try:
            os.chdir(cwd)
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                try:
                    result = callback()
                    returncode = int(result or 0)
                except SystemExit as error:
                    returncode = _system_exit_code(error)
                except Exception:
                    returncode = 1
                    traceback.print_exc()
        finally:
            os.chdir(old_cwd)
    return {
        "command": command,
        "cwd": str(cwd),
        "returncode": returncode,
        "stdout": stdout.getvalue(),
        "stderr": stderr.getvalue(),
        "in_process": True,
    }


def run_script_main(script: Path, argv: list[str], cwd: Path) -> dict[str, Any]:
    command = [sys.executable, str(script), *argv]

    def _run() -> int | None:
        module = _load_script_module(script)
        old_argv = sys.argv
        try:
            sys.argv = [str(script), *argv]
            return module.main()
        finally:
            sys.argv = old_argv

    return run_callable_as_command(command=command, cwd=cwd, callback=_run)


def run_hook_script_inprocess(
    script: Path,
    args: list[str],
    stdin_text: str,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> str:
    """Run a Moru Core hook script in-process with isolated stdin, argv, cwd, and env."""
    import importlib

    scripts_dir = str(script.parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    target_cwd = cwd if (cwd is not None and cwd.is_dir()) else Path.cwd()
    saved_env: dict[str, str | None] = {}

    def _run() -> int | None:
        import inspect

        if script.stem.isidentifier():
            module = importlib.import_module(script.stem)
        else:
            module = _load_script_module(script)
        old_argv, old_stdin = sys.argv, sys.stdin
        if env:
            for key, value in env.items():
                saved_env[key] = os.environ.get(key)
                os.environ[key] = value
        try:
            sys.argv = [str(script), *args]
            sys.stdin = io.StringIO(stdin_text)
            main_fn = getattr(module, "main", None)
            if callable(main_fn):
                params = list(inspect.signature(main_fn).parameters.values())
                if not params:
                    return main_fn()
                return main_fn(list(args))
            return 0
        finally:
            sys.argv = old_argv
            sys.stdin = old_stdin
            for key, prev in saved_env.items():
                if prev is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = prev

    result = run_callable_as_command(command=[sys.executable, str(script), *args], cwd=target_cwd, callback=_run)
    return str(result.get("stdout") or "")


def _workflow_validate_fingerprint(moru_root: Path) -> str | None:
    """Fast fingerprint of every rules/workflow/doc file that workflow_validate inspects."""
    import hashlib
    import subprocess

    try:
        head = subprocess.run(
            ["git", "-C", str(moru_root), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if head.returncode != 0 or not head.stdout.strip():
            return None
        status = subprocess.run(
            [
                "git", "-C", str(moru_root), "status", "--porcelain", "--",
                "common", "workflows", "docs", "AGENTS.md", "index.md",
                "scripts/workflow*.py", "scripts/org_*.py",
            ],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if status.returncode != 0:
            return None
        h = hashlib.sha256()
        h.update(str(moru_root.resolve()).encode("utf-8"))
        h.update(b"\0")
        h.update(head.stdout.strip().encode("utf-8"))
        h.update(b"\0")
        for line in sorted(status.stdout.splitlines()):
            h.update(line.encode("utf-8"))
            rel = line[3:].split(" -> ")[-1].strip().strip('"')
            target = moru_root / rel
            try:
                st = target.stat()
                h.update(f":{st.st_mtime_ns}:{st.st_size}".encode("utf-8"))
            except OSError:
                h.update(b":missing")
            h.update(b"\n")
        return h.hexdigest()
    except (OSError, subprocess.SubprocessError):
        return None


def _validate_cache_path(moru_root: Path) -> Path:
    import hashlib
    from support.global_state import global_state_dir

    key = hashlib.sha256(str(moru_root.resolve()).encode("utf-8")).hexdigest()[:16]
    return global_state_dir() / "cache" / f"workflow-validate-{key}.json"


def run_workflow_validate(moru_root: Path) -> dict[str, Any]:
    import json

    use_cache = os.environ.get("MORU_NO_VALIDATE_CACHE", "").strip() != "1"
    fp = _workflow_validate_fingerprint(moru_root) if use_cache else None
    cache_file = _validate_cache_path(moru_root) if fp else None
    if fp and cache_file and cache_file.is_file():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if (
                isinstance(cached, dict)
                and cached.get("fingerprint") == fp
                and isinstance(cached.get("result"), dict)
                and cached["result"].get("returncode") == 0
            ):
                return dict(cached["result"])
        except (OSError, ValueError):
            pass

    from workflow_validate import validate
    from support.native_probe_transport import NativeProbe

    with NativeProbe.python_only():
        result = run_callable_as_command(
            command=[sys.executable, str(moru_root / "scripts" / "workflow.py"), "validate"],
            cwd=moru_root,
            callback=validate,
        )
    if fp and cache_file and result.get("returncode") == 0:
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(
                json.dumps({"fingerprint": fp, "result": result}, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:
            pass
    return result


def _load_script_module(script: Path) -> Any:
    module_name = f"_moru_{script.stem.replace('-', '_')}_{abs(hash(script))}"
    spec = importlib.util.spec_from_file_location(module_name, script)
    if spec is None or spec.loader is None:
        raise ImportError(f"unable to load script: {script}")
    module = importlib.util.module_from_spec(spec)
    # spec_from_file_location bypasses the launcher's checked path hook.
    # The adapters reach agent-entry.py here because the name has a dash.
    # Keep its isolated module name and only borrow code for the exact file.
    source = importlib.machinery.PathFinder.find_spec(script.stem, [str(script.parent)])
    if (source and source.origin == str(script)
            and isinstance(source.loader, importlib.machinery.SourceFileLoader)):
        exec(source.loader.get_code(source.name), module.__dict__)
    else:
        spec.loader.exec_module(module)
    return module


def _system_exit_code(error: SystemExit) -> int:
    if error.code is None:
        return 0
    if isinstance(error.code, int):
        return error.code
    return 1
