"""Process-level locks for Moru Core read-modify-write state updates."""

from __future__ import annotations

try:
    import fcntl
except ImportError:  # pragma: no cover - exercised on Windows hosts
    fcntl = None
try:
    import msvcrt
except ImportError:  # pragma: no cover - exercised on Unix hosts
    msvcrt = None
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Iterator

from support.global_state import project_state_dir_target


_try_only = ContextVar("try_state_locks", default=False)


@contextmanager
def nonblocking_state_locks() -> Iterator[None]:
    """Let best-effort recovery give up on contention without skipping any lock."""
    token = _try_only.set(True)
    try:
        yield
    finally:
        _try_only.reset(token)


@contextmanager
def state_lock(path: Path, *, create_parent: bool = True) -> Iterator[None]:
    """Serialize one state file's complete read-modify-write transaction."""

    if create_parent:
        path = path.resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
    elif path.resolve(strict=True) != path:
        raise ValueError("expected canonical existing state path")
    lock_name = f"{path.name}.lock" if path.name.startswith(".") else f".{path.name}.lock"
    lock_path = path.with_name(lock_name)
    with lock_path.open("a+b") as lock_file:
        if fcntl is not None:
            flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if _try_only.get() else 0)
            fcntl.flock(lock_file.fileno(), flags)
        elif msvcrt is not None:
            lock_file.seek(0)
            lock_file.write(b"0")
            lock_file.flush()
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK if _try_only.get() else msvcrt.LK_LOCK, 1)
        else:  # pragma: no cover - unsupported platform
            raise OSError("no supported process lock backend")
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            else:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)


def project_state_lock(project: Path) -> Iterator[None]:
    """Serialize a multi-file runtime state snapshot or mutation."""

    return state_lock(project_state_dir_target(project.resolve()) / ".state.lock")
