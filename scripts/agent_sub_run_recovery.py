"""Recover a stalled request through Control or settle a lost headless run.

Owner: HQ recovery; allowed imports: stdlib, HQ request files and leader identity helpers;
forbidden imports: workflow mutators, provider runtimes;
callers/tests: agent_sub_run.py, tests/test_agent_sub_run_recovery.py;
verification: python3 -m unittest tests.test_agent_sub_run_recovery.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from moru_project_leader import recovery_allowed


def _authorize(project: Path, folder: Path) -> None:
    if not recovery_allowed(project, Path.cwd()):
        raise ValueError("unstick requires a running HQ leader for this project or its group")
    if folder.resolve(strict=True) != folder or not folder.is_dir():
        raise ValueError("expected canonical HQ directory")


def _instant(value: Any) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", value):
        raise ValueError("unknown process timestamp")
    return datetime.fromisoformat(value[:-1]).replace(tzinfo=timezone.utc)


def _gone(status: dict, key: str) -> bool:
    pid = status.get(key)
    if type(pid) is not int or not 0 < pid <= 0x7fffffff:
        return False
    try:
        os.getpgid(pid)  # ESRCH proves absence without signaling even a reused PID.
    except ProcessLookupError:
        return True
    result = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "lstart="], capture_output=True,
                            text=True, timeout=1, env={"LC_ALL": "C", "TZ": "UTC"})
    if result.returncode:
        return False
    birth = datetime.strptime(result.stdout.strip(), "%a %b %d %H:%M:%S %Y").replace(tzinfo=timezone.utc)
    field = key + "StartedAt"
    if field in status:
        return birth > _instant(status[field])
    # Legacy running snapshots postdate spawn. Account for ps second precision.
    return birth > _instant(status["updatedAt"]) + timedelta(seconds=1)


def unstick_run(project: Path, run_id: str) -> dict[str, Any]:
    from agent_sub_run import _hq, _read

    if not re.fullmatch(r"hqrun-[A-Za-z0-9-]{1,64}", run_id):
        raise ValueError("invalid HQ run id")
    folder = _hq(project) / "runs" / run_id
    _authorize(project, folder)
    path = folder / "status.json"
    lock = folder / ".recover"  # Shared with Control's adoption and stale recovery.
    lock.mkdir(mode=0o700)
    held = lock.lstat()
    try:
        initial = path.lstat()
        if not stat.S_ISREG(initial.st_mode) or initial.st_nlink != 1:
            raise ValueError("unsafe run status")
        status = _read(path)
        if (not status or status.get("runId") != run_id or status.get("cwd") != str(project)
                or status.get("origin") != "lead_sub" or status.get("host", "headless") != "headless"
                or status.get("schema", 1) != 1):
            raise ValueError("expected a matching headless sub run")
        if status.get("state") in ("done", "failed"):
            return {"runId": run_id, "state": status["state"], "changed": False}
        if status.get("state") != "running" or status.get("finishedAt") is not None:
            raise ValueError("expected an unfinished running sub run")
        now = datetime.now(timezone.utc)
        if not _instant(status.get("startedAt")) <= _instant(status.get("updatedAt")) <= now:
            raise ValueError("inconsistent run timestamps")
        if not all(_gone(status, key) for key in ("ownerPid", "pid")):
            raise ValueError("process still alive or identity uncertain")
        finished = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        summary = "HQ leader confirmed both original sub run processes are gone."
        final = dict(status, state="failed", finishedAt=finished, updatedAt=finished,
                     lastStep=summary, summary=summary, interruptedByRestart=True)
        _authorize(project, folder)
        with tempfile.NamedTemporaryFile(dir=folder, mode="w", delete=False) as stream:
            temp = Path(stream.name)
            try:
                json.dump(final, stream)
                stream.flush()
                os.fsync(stream.fileno())
                _authorize(project, folder)
                if (not os.path.samestat(held, lock.lstat()) or _read(path) != status
                        or not os.path.samestat(initial, path.lstat()) or initial.st_mtime_ns != path.stat().st_mtime_ns):
                    raise ValueError("run changed during recovery")
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
        return {"runId": run_id, "state": "failed", "changed": True}
    finally:
        if lock.exists() and os.path.samestat(held, lock.lstat()):
            lock.rmdir()


def unstick_request(project: Path, req_id: str) -> dict[str, Any]:
    from agent_sub_run import _hq, _pending_request, _queued_status, _read, _safe_dir

    if not re.fullmatch(r"subreq-[A-Za-z0-9-]{1,64}", req_id):
        raise ValueError("invalid sub-request id")
    folder = _hq(project) / "sub-requests"
    _authorize(project, folder)
    request = folder / f"{req_id}.json"
    waiting = folder / f"{req_id}.waiting.json"
    if request.is_symlink() or waiting.is_symlink():
        raise ValueError("unsafe request path")
    snapshot = _read(request), _read(waiting)
    status = _queued_status(folder, req_id)
    if status["state"] != "stalled":
        raise ValueError(f"request is not stalled ({status.get('reason') or status['state']}); see status --req-id")

    control = shutil.which("moru-control")
    if not control:
        raise RuntimeError("moru-control is required to recover a stalled request")
    home = Path(os.environ.get("MORU_CONTROL_HOME") or Path.home() / ".moru-control").expanduser().resolve()
    claim = _safe_dir(folder) / f".{req_id}.claim"
    token = uuid.uuid4().hex
    try:
        fd = os.open(claim, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise ValueError("request is already claimed; see status --req-id") from None

    processed = folder / f"{req_id}.processed.json"
    failed = folder / f"{req_id}.failed.json"
    worker = None
    held = os.fstat(fd)
    try:
        with os.fdopen(fd, "w+", encoding="utf-8") as fence, tempfile.TemporaryFile() as stderr:
            if os.path.lexists(processed) or os.path.lexists(failed):
                raise ValueError("request is no longer stalled; see status --req-id")
            status = _pending_request(folder, req_id)
            if status["state"] != "stalled":
                reason = status.get("reason") or status["state"]
                raise ValueError(f"request is no longer stalled ({reason}); see status --req-id")
            json.dump({"token": token}, fence)
            fence.flush()
            fence.seek(0)
            _authorize(project, folder)
            if (snapshot != (_read(request), _read(waiting)) or waiting.is_symlink()
                    or os.path.lexists(processed) or os.path.lexists(failed)
                    or not os.path.samestat(held, claim.lstat())):
                raise ValueError("request changed during recovery")
            worker = subprocess.Popen(
                [control, "--home", str(home), "hq-unstick", "--project", str(project), "--req-id", req_id],
                cwd=project, stdin=fence, stdout=subprocess.DEVNULL, stderr=stderr, start_new_session=True,
            )
            deadline = time.monotonic() + 10
            while True:
                exit_code = worker.poll()
                if done := _read(processed):
                    return {"reqId": req_id, "runId": done["runId"], "state": "accepted"}
                if failure := _read(failed):
                    raise RuntimeError(str(failure.get("error") or "request refused")[:300])
                if exit_code is not None:
                    stderr.seek(0)
                    for line in reversed(stderr.read(16 * 1024).splitlines()):
                        try:
                            message = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(message, dict) and message.get("code") == "CONTROL_ERROR":
                            raise RuntimeError(str(message.get("error") or "recovery refused")[:300])
                    state = _pending_request(folder, req_id)
                    raise RuntimeError(f"request did not start ({state.get('reason') or state['state']}); see status --req-id")
                if time.monotonic() >= deadline:
                    return {"reqId": req_id, "runId": None, "state": "claimed"}
                time.sleep(0.1)
    finally:
        # Once spawned, the host owns release. Only remove our marker if it exited before releasing it.
        if worker is None or (worker.poll() is not None and (_read(claim) or {}).get("token") == token):
            if claim.exists() and os.path.samestat(held, claim.lstat()):
                claim.unlink(missing_ok=True)
