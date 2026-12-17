"""Recover one stalled HQ request through Moru Control's isolated worker host.

Owner: unstick_request; allowed imports: stdlib, HQ request files and leader identity helpers;
forbidden imports: workflow mutators, provider runtimes;
callers/tests: agent_sub_run.py, tests/test_agent_sub_run_recovery.py;
verification: python3 -m unittest tests.test_agent_sub_run_recovery.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from moru_project_leader import leader_project


def unstick_request(project: Path, req_id: str) -> dict[str, Any]:
    from agent_sub_run import _hq, _pending_request, _queued_status, _read, _safe_dir

    if not re.fullmatch(r"subreq-[A-Za-z0-9-]{1,64}", req_id):
        raise ValueError("invalid sub-request id")
    if leader_project(os.environ, Path.cwd().resolve()) != project:
        raise ValueError("unstick is available only to this project's running HQ leader")
    folder = _hq(project) / "sub-requests"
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
    try:
        with os.fdopen(fd, "w+", encoding="utf-8") as fence, tempfile.TemporaryFile() as stderr:
            if processed.exists() or failed.exists():
                raise ValueError("request is no longer stalled; see status --req-id")
            status = _pending_request(folder, req_id)
            if status["state"] != "stalled":
                reason = status.get("reason") or status["state"]
                raise ValueError(f"request is no longer stalled ({reason}); see status --req-id")
            json.dump({"token": token}, fence)
            fence.flush()
            fence.seek(0)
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
            claim.unlink(missing_ok=True)
