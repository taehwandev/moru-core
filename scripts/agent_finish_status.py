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
NEGATIVE_NUM_RE = re.compile(r"^-\d+$|^-\d*\.\d+$")
MAX_EVIDENCE_BYTES = 512 * 1024


def _same_json(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return len(left) == len(right) and all(k in right and _same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right))
    return left == right


def _exact_finish_status_policy(
    operation: str, payload: dict[str, Any], fallback: dict[str, Any],
) -> dict[str, Any]:
    if not NativeProbe.available():
        return fallback
    reply = NativeProbe.request("--completion-probe", operation, payload)
    return reply if isinstance(reply, dict) and _same_json(reply, fallback) else fallback


def _cli_result(
    status: str, project: str | None = None, run_id: str | None = None,
    exit_code: int = 0, error_kind: str | None = None, error_detail: str | None = None,
) -> dict[str, Any]:
    return {"status": status, "project": project, "run_id": run_id,
            "exit_code": exit_code, "error_kind": error_kind, "error_detail": error_detail}


def _match_long_option(name: str) -> str | None:
    if len(name) < 3 or not name.startswith("--"):
        return None
    for candidate in ("--help", "--project", "--run-id"):
        if candidate.startswith(name):
            return candidate
    return None


def _parse_cli_args_python(argv: list[str]) -> dict[str, Any]:
    project: str | None = None
    run_id: str | None = None
    extras: list[str] = []
    after_dd = False
    idx = 0
    while idx < len(argv):
        token = argv[idx]
        idx += 1
        if after_dd:
            extras.append(token)
            continue
        if token == "--":
            after_dd = True
            extras.append(token)
            continue
        if token == "-h":
            return _cli_result("help")
        if token.startswith("-h"):
            return _cli_result("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
        opt_name, sep, inline = token.partition("=")
        matched = _match_long_option(opt_name)
        if matched == "--help":
            if sep:
                return _cli_result("error", exit_code=2, error_kind="ignored_argument", error_detail="-h/--help")
            return _cli_result("help")
        if matched in ("--project", "--run-id"):
            if sep:
                val = inline
            elif idx < len(argv) and not (len(argv[idx]) > 1 and argv[idx].startswith("-") and not NEGATIVE_NUM_RE.match(argv[idx])):
                val = argv[idx]
                idx += 1
            else:
                return _cli_result("error", exit_code=2, error_kind="expected_argument", error_detail=matched)
            if matched == "--project":
                project = val
            else:
                run_id = val
        else:
            extras.append(token)
    if project is None:
        return _cli_result("error", exit_code=2, error_kind="missing_required", error_detail="--project")
    if extras:
        return _cli_result("error", exit_code=2, error_kind="unrecognized_arguments", error_detail=" ".join(extras))
    return _cli_result("ok", project=project, run_id=run_id)


def _parse_cli_args(argv: list[str]) -> dict[str, Any]:
    fallback = _parse_cli_args_python(argv)
    if not all(type(item) is str for item in argv):
        return fallback
    return _exact_finish_status_policy("finish-status-cli-parse", {"argv": list(argv)}, fallback)


def _select_run_policy(
    moru_dir_exists: bool, requested_run_id: str | None, preflight_evidence: Any,
) -> dict[str, Any]:
    preflight_str = preflight_evidence if type(preflight_evidence) is str else None
    if not moru_dir_exists:
        fallback = {
            "proceed": False, "target_run_id": requested_run_id, "finish_run_id": None,
            "finish_matches_target": False, "early_status": "unavailable",
        }
    else:
        finish_run_id = FinishStatusReader._run_id_from_preflight(preflight_str)
        target_run_id = requested_run_id or finish_run_id
        if not target_run_id:
            fallback = {
                "proceed": False, "target_run_id": None, "finish_run_id": None,
                "finish_matches_target": False, "early_status": "unverified",
            }
        elif not RUN_ID_RE.match(target_run_id):
            fallback = {
                "proceed": False, "target_run_id": target_run_id, "finish_run_id": finish_run_id,
                "finish_matches_target": False, "early_status": "invalid_run_id",
            }
        else:
            fallback = {
                "proceed": True, "target_run_id": target_run_id, "finish_run_id": finish_run_id,
                "finish_matches_target": finish_run_id == target_run_id, "early_status": None,
            }
    payload = {"moru_dir_exists": moru_dir_exists, "requested_run_id": requested_run_id,
               "preflight_evidence": preflight_str}
    supported = requested_run_id is None or type(requested_run_id) is str
    if fallback["proceed"]:
        return _exact_finish_status_policy("finish-status-select-run", payload, fallback) if supported else fallback
    expected = {
        "run_id": fallback["target_run_id"],
        "finish_verified": False,
        "finish_status": fallback["early_status"],
        "vibeguard_overall": None,
        "remaining_gates": [],
        "recorded_at": None,
        "evidence_path": None,
    }
    try:
        reply = _exact_finish_status_policy("finish-status-early", payload, expected) if supported else expected
    except (OSError, ValueError, RuntimeError):
        reply = expected
    return {"proceed": False, "result": {key: reply[key] for key in expected}}


def _classify_evidence_policy(
    target_run_id: str, finish: dict[str, Any] | None, finish_matches_target: bool,
    raw_runs: list[Any], finish_path: str, registry_path: str,
) -> dict[str, Any]:
    normalized_runs: list[dict[str, Any]] = []
    matched_idx: int | None = None
    matched_completed = False
    matched_display = "unverified"
    for idx, entry in enumerate(raw_runs):
        if not isinstance(entry, dict):
            continue
        raw_id = entry.get("run_id")
        entry_id = raw_id if type(raw_id) is str else None
        state = entry.get("state")
        is_completed = state == "completed"
        display = str(state) if state else "unverified"
        normalized_runs.append({
            "index": idx, "run_id": entry_id,
            "state_is_completed": is_completed, "state_display": display,
        })
        if entry_id == target_run_id:
            matched_idx = idx
            matched_completed = is_completed
            matched_display = display
    finish_present = finish is not None
    failures = finish.get("failures") if finish_present and isinstance(finish.get("failures"), list) else []
    missed = [str(g) for g in finish.get("missed_gates")] if finish_present and isinstance(finish.get("missed_gates"), list) else []
    vg = finish.get("vibeguard") if finish_present else None
    vg_status = vg.get("overall", {}).get("status") if isinstance(vg, dict) and isinstance(vg.get("overall"), dict) else None
    vg_overall = str(vg_status) if vg_status is not None else None
    has_ts = bool(finish.get("timestamp")) if finish_present else False
    if finish_present and finish_matches_target:
        verified = len(failures) == 0 and len(missed) == 0 and (matched_idx is None or matched_completed)
        rec_source = "finish" if has_ts else ("registry" if matched_idx is not None else "none")
        fallback = {
            "matched_registry_index": matched_idx, "finish_verified": bool(verified),
            "finish_status": "completed" if verified else "failed", "vibeguard_overall": vg_overall,
            "remaining_gates": missed, "recorded_at_source": rec_source, "evidence_path": finish_path,
        }
    elif matched_idx is not None:
        fallback = {
            "matched_registry_index": matched_idx, "finish_verified": False,
            "finish_status": matched_display, "vibeguard_overall": None,
            "remaining_gates": [], "recorded_at_source": "registry", "evidence_path": registry_path,
        }
    else:
        fallback = {
            "matched_registry_index": None, "finish_verified": False,
            "finish_status": "missing", "vibeguard_overall": None,
            "remaining_gates": [], "recorded_at_source": "none", "evidence_path": finish_path,
        }
    return _exact_finish_status_policy(
        "finish-status-classify",
        {
            "target_run_id": target_run_id, "finish_present": finish_present,
            "finish_matches_target": finish_matches_target, "failure_count": len(failures),
            "missed_gates": missed, "vibeguard_overall": vg_overall,
            "has_finish_timestamp": has_ts, "registry_runs": normalized_runs,
            "finish_path": finish_path, "registry_path": registry_path,
        },
        fallback,
    )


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
        moru_exists = moru_dir.is_dir()
        finish_path = moru_dir / "finish.json"
        finish = cls._load_json(finish_path) if moru_exists else None
        selection = _select_run_policy(
            moru_exists, run_id, finish.get("preflight_evidence") if finish else None,
        )
        if not selection["proceed"]:
            return selection["result"]
        registry_path = moru_dir / "run-registry.json"
        registry = cls._load_json(registry_path)
        raw_runs = registry.get("runs") if isinstance(registry, dict) and isinstance(registry.get("runs"), list) else []
        classified = _classify_evidence_policy(
            selection["target_run_id"], finish, selection["finish_matches_target"],
            raw_runs, str(finish_path), str(registry_path),
        )
        matched_idx = classified["matched_registry_index"]
        reg = raw_runs[matched_idx] if matched_idx is not None else None
        rec_source = classified["recorded_at_source"]
        timestamp = finish.get("timestamp") if selection["finish_matches_target"] and finish else None
        updated_at = reg.get("updated_at") if isinstance(reg, dict) else None
        recorded_at = {"finish": timestamp, "registry": updated_at}.get(rec_source)
        fallback = {
            "run_id": selection["target_run_id"],
            "finish_verified": classified["finish_verified"],
            "finish_status": classified["finish_status"],
            "vibeguard_overall": classified["vibeguard_overall"],
            "remaining_gates": classified["remaining_gates"],
            "recorded_at": recorded_at,
            "evidence_path": classified["evidence_path"],
        }
        # Keep arbitrary JSON timestamps local, including ordered mappings and large integers.
        if any(v is not None and type(v) is not str for v in (timestamp, updated_at)):
            return fallback
        try:
            reply = _exact_finish_status_policy("finish-status-project", {
                "run_id": selection["target_run_id"], "classified": classified,
                "timestamp": timestamp,
                "updated_at": updated_at,
            }, fallback)
        except (OSError, ValueError, RuntimeError):
            return fallback
        # Native object key order is independent of the CLI's JSON field order.
        return {key: reply[key] for key in fallback}


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parsed = _parse_cli_args(raw_argv)
    if parsed["status"] == "ok":
        result = FinishStatusReader.read(Path(parsed["project"]), run_id=parsed["run_id"])
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    parser = argparse.ArgumentParser(description="Read-only Moru Core finish evidence lookup")
    parser.add_argument("--project", required=True, help="Target project root")
    parser.add_argument("--run-id", default=None, help="Specific Moru Core run id")
    args = parser.parse_args(raw_argv)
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
