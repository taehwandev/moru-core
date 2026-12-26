#!/usr/bin/env python3
"""Read-only Moru Core finish evidence lookup for external coordinators (e.g. Moru Control).

owner: FinishStatusReader; allowed imports: Python stdlib and guarded local NativeProbe;
forbidden imports: workflow mutators, hook writers, network;
callers/tests: CLI, tests/test_agent_finish_status.py;
verification: python3 -m unittest tests/test_agent_finish_status.py.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

try:
    from support.native_probe_transport import NativeProbe
except ImportError:
    from scripts.support.native_probe_transport import NativeProbe

_FINISH_STATUS_KEYS = frozenset({
    "run_id",
    "finish_verified",
    "finish_status",
    "vibeguard_overall",
    "remaining_gates",
    "recorded_at",
    "evidence_path",
})


def _native_finish_status_read(project_root: Path, run_id: str | None) -> dict[str, Any] | None:
    if not NativeProbe.available() or (run_id is not None and type(run_id) is not str):
        return None
    reply = NativeProbe.request("--completion-probe", "finish-status-read", {
        "project": str(project_root),
        "run_id": run_id,
    })
    if (isinstance(reply, dict) and set(reply) == _FINISH_STATUS_KEYS
            and type(reply["finish_verified"]) is bool
            and type(reply["finish_status"]) is str
            and (reply["run_id"] is None or type(reply["run_id"]) is str)
            and (reply["vibeguard_overall"] is None or type(reply["vibeguard_overall"]) is str)
            and isinstance(reply["remaining_gates"], list)
            and all(type(g) is str for g in reply["remaining_gates"])
            and (reply["evidence_path"] is None or type(reply["evidence_path"]) is str)):
        if run_id and reply["run_id"] != run_id:
            return None
        directory = project_root.resolve() / ".moru"
        finish_path = str(directory / "finish.json")
        if reply["evidence_path"] not in (None, finish_path, str(directory / "run-registry.json")):
            return None
        # The registry can report "completed" on its own, but only finish.json
        # can verify completion for a specific run with no outstanding gates.
        if reply["finish_verified"] and (
            reply["evidence_path"] != finish_path
            or not RUN_ID_RE.fullmatch(reply["run_id"] or "")
            or reply["finish_status"] != "completed"
            or reply["remaining_gates"]
        ):
            return None
        return reply
    return None

RUN_ID_RE = re.compile(r"^[a-f0-9-]{8,64}$", re.IGNORECASE)
PREFLIGHT_RUN_RE = re.compile(r"/\.moru/runs/([a-f0-9-]{8,64})/preflight\.json$", re.IGNORECASE)
MAX_EVIDENCE_BYTES = 512 * 1024


class FinishStatusReader:
    """Inspects `.moru/finish.json` and `.moru/run-registry.json` without mutating state."""

    @staticmethod
    def _load_json(path: Path) -> dict[str, Any] | None:
        try:
            stat = path.stat()
            if not path.is_file() or stat.st_size > MAX_EVIDENCE_BYTES:
                return None
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None

    @staticmethod
    def _run_id_from_preflight(preflight_path: Any) -> str | None:
        if not isinstance(preflight_path, str):
            return None
        match = PREFLIGHT_RUN_RE.search(preflight_path.replace("\\", "/"))
        return match.group(1) if match else None

    @classmethod
    def _registry_entry(cls, moru_dir: Path, run_id: str) -> dict[str, Any] | None:
        registry = cls._load_json(moru_dir / "run-registry.json")
        runs = registry.get("runs") if isinstance(registry, dict) else None
        if not isinstance(runs, list):
            return None
        for entry in reversed(runs):
            if isinstance(entry, dict) and entry.get("run_id") == run_id:
                return entry
        return None

    @classmethod
    def read(cls, project_root: Path, run_id: str | None = None) -> dict[str, Any]:
        native = _native_finish_status_read(project_root, run_id)
        if native is not None:
            return native
        moru_dir = project_root.resolve() / ".moru"
        if not moru_dir.is_dir():
            return {
                "run_id": run_id,
                "finish_verified": False,
                "finish_status": "unavailable",
                "vibeguard_overall": None,
                "remaining_gates": [],
                "recorded_at": None,
                "evidence_path": None,
            }

        finish_path = moru_dir / "finish.json"
        finish = cls._load_json(finish_path)
        finish_run_id = cls._run_id_from_preflight(finish.get("preflight_evidence")) if finish else None

        target_run_id = run_id or finish_run_id
        if not target_run_id:
            return {
                "run_id": None,
                "finish_verified": False,
                "finish_status": "unverified",
                "vibeguard_overall": None,
                "remaining_gates": [],
                "recorded_at": None,
                "evidence_path": None,
            }
        if not RUN_ID_RE.match(target_run_id):
            return {
                "run_id": target_run_id,
                "finish_verified": False,
                "finish_status": "invalid_run_id",
                "vibeguard_overall": None,
                "remaining_gates": [],
                "recorded_at": None,
                "evidence_path": None,
            }

        reg = cls._registry_entry(moru_dir, target_run_id)
        if finish and finish_run_id == target_run_id:
            failures = finish.get("failures") if isinstance(finish.get("failures"), list) else []
            missed = finish.get("missed_gates") if isinstance(finish.get("missed_gates"), list) else []
            vg = finish.get("vibeguard")
            vg_status = (
                vg.get("overall", {}).get("status")
                if isinstance(vg, dict) and isinstance(vg.get("overall"), dict)
                else None
            )
            reg_ok = reg is None or reg.get("state") == "completed"
            verified = len(failures) == 0 and len(missed) == 0 and reg_ok
            return {
                "run_id": target_run_id,
                "finish_verified": bool(verified),
                "finish_status": "completed" if verified else "failed",
                "vibeguard_overall": str(vg_status) if vg_status is not None else None,
                "remaining_gates": [str(g) for g in missed],
                "recorded_at": finish.get("timestamp") or (reg.get("updated_at") if reg else None),
                "evidence_path": str(finish_path),
            }

        if reg:
            return {
                "run_id": target_run_id,
                "finish_verified": False,
                "finish_status": str(reg.get("state") or "unverified"),
                "vibeguard_overall": None,
                "remaining_gates": [],
                "recorded_at": reg.get("updated_at"),
                "evidence_path": str(moru_dir / "run-registry.json"),
            }

        return {
            "run_id": target_run_id,
            "finish_verified": False,
            "finish_status": "missing",
            "vibeguard_overall": None,
            "remaining_gates": [],
            "recorded_at": None,
            "evidence_path": str(finish_path),
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only Moru Core finish evidence lookup")
    parser.add_argument("--project", required=True, help="Target project root")
    parser.add_argument("--run-id", default=None, help="Specific Moru Core run id")
    args = parser.parse_args(argv)
    result = FinishStatusReader.read(Path(args.project), run_id=args.run_id)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _native_exit(argv: list[str]) -> int | None:
    if (sys.stdout.encoding != "utf-8"
            or os.environ.get("MORU_LAUNCHER_BACKEND", "auto") not in ("auto", "rust")):
        return None
    try:
        entry = Path.home() / ".moru/bin/moru-hook"
        root = Path(__file__).resolve().parents[1]
        done = subprocess.run(
            [entry.with_name("moru-hook-native"), entry, "--completion-probe", "finish-status-cli", *argv],
            env={**os.environ, "MORU_HOME": str(root)},
            stdin=subprocess.DEVNULL,
        )
    except (OSError, RuntimeError):
        return None
    if done.returncode == 125:
        return None
    return done.returncode if done.returncode >= 0 else 1


if __name__ == "__main__":
    # The installed Python alias uses runpy and has already selected its backend.
    native_code = _native_exit(sys.argv[1:]) if __loader__ is not None else None
    sys.exit(main() if native_code is None else native_code)
