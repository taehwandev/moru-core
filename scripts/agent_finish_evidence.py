"""Owner: finish evidence and release identity; allowed imports: stdlib, state and HQ;
forbidden imports: providers; callers/tests: agent-hook, agent-finish-check, test_hq_contract;
verification: unittest test_hq_contract.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def core_version() -> str:
    try:
        tags = subprocess.check_output(
            ["git", "tag", "--merged", "HEAD"], cwd=Path(__file__).resolve().parents[1],
            text=True, stderr=subprocess.DEVNULL,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        )
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    versions = re.findall(r"^v?([0-9]{2}\.[0-9]{2}\.[0-9]+)$", tags, re.M)
    return max(versions, key=lambda v: tuple(map(int, v.split("."))), default="unknown")


def registered_hq_run_id(project, run):
    """The HQ run id `start` recorded for exactly this run in the registry.

    A runtime may not hand the dispatch environment to a later `finish`; HQ then
    rejects a passing finish.json whose `hq_run_id` is null.
    """
    from agent_hq_report import finish_hq_run_id
    from support.global_state import project_state_dir_target

    try:
        registry = json.loads(
            (project_state_dir_target(project) / "run-registry.json").read_text(encoding="utf-8"))
        entry = next((item for item in reversed(registry["runs"]) if item.get("run_id") == run), None)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return finish_hq_run_id({"hq_run_id": entry.get("hq_run_id")}, {}) if entry else None


def write_run_finish(write_shared, output_path, project, preflight, result, failures):
    from agent_execution_capsule_state import atomic_write_json
    from agent_hq_report import finish_hq_run_id, emit_hq_finish_report
    from support.global_state import project_state_dir_target

    write_shared(output_path, result)
    run = preflight.get("agent_run_id")
    if isinstance(run, str) and re.fullmatch("[a-f0-9-]{8,64}", run):
        runs = project_state_dir_target(project) / "runs"
        if runs.is_symlink():
            raise OSError("Symbolic link detected in runs directory")
        atomic_write_json(runs / run / "finish.json", {
            **result, "schema_version": 1, "run_id": run,
            "hq_run_id": finish_hq_run_id(preflight, os.environ) or registered_hq_run_id(project, run),
            "verdict": "failed" if failures else "passed", "core_version": core_version(),
        })
    if failures:
        try:
            emit_hq_finish_report(project=project, preflight=preflight, passed_gates=[],
                                  failure="finish checks failed (see finish.json)")
        except OSError as error:
            print(f"HQ finish report skipped: {error}", file=sys.stderr)
