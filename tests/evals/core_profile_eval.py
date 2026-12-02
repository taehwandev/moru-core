#!/usr/bin/env python3
"""Deterministic small-model Core vs Standard profile evaluation harness.

Owner: reproducible evaluation of `docs/minimal-workflow/prd.md` scenarios
comparing `standard` vs `core` profiles without paid LLM calls.
Allowed imports: stdlib + Moru Core policy modules under `scripts/`.
Forbidden imports: network calls, paid model APIs, or mutations outside tmpdir.
Callers/tests: CLI (`python3 tests/evals/core_profile_eval.py`),
tests/test_core_profile_eval.py.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from agent_observed_tests import (  # noqa: E402
    enforce_observed_test_execution,
    record_observed_shell_result,
    validate_observed_test_execution,
)
from agent_review_hook import record_review_prerequisite_readiness  # noqa: E402
from workflow_core_profile import (  # noqa: E402
    compact_hook_lines,
    compact_pretool_reason,
)
from workflow_route import route_gates  # noqa: E402


def _init_repo(root: Path) -> Path:
    subprocess.run(["git", "init"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "eval@example.com"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Eval"], cwd=str(root), check=True, capture_output=True)
    (root / "app.py").write_text("value = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(root), check=True, capture_output=True)
    evidence = root / ".moru" / "runs" / "eval-run" / "preflight.json"
    evidence.parent.mkdir(parents=True)
    evidence.write_text('{"route":{"command":"feature","gates":["tests","review hook"]}}', encoding="utf-8")
    return evidence


def _eval_profile(profile: str) -> dict[str, Any]:
    with patch.dict(os.environ, {"MORU_WORKFLOW_PROFILE": profile}, clear=False):
        lookup_gates = route_gates("analysis")
        change_gates = route_gates("feature")
        publish_gates = route_gates("commit")

        # Real workflow.py validate under this profile
        val_env = {**os.environ, "MORU_WORKFLOW_PROFILE": profile}
        validate_ok = (
            subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "workflow.py"), "validate"],
                cwd=str(REPO_ROOT),
                env=val_env,
                capture_output=True,
                check=False,
            ).returncode
            == 0
        )

        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "repo"
            project.mkdir()
            evidence = _init_repo(project)
            evidence.write_text(
                json.dumps({"rules": str(REPO_ROOT), "route": {"command": "feature", "gates": change_gates}}),
                encoding="utf-8",
            )

            # Scenario 2: local change -> observed test -> real review prereq + finish (no manual gate-batch)
            (project / "app.py").write_text("value = 2\n", encoding="utf-8")
            record_observed_shell_result(evidence, "pytest tests/test_app.py", 0, project=project)
            review_args = SimpleNamespace(
                project=project,
                rules=REPO_ROOT,
                evidence=evidence,
                max_changed_paths=10,
            )
            review_prereq_failures: list[str] = []
            record_review_prerequisite_readiness(review_args, {}, review_prereq_failures)

            gate_ev: dict[str, str] = {}
            ledger: dict[str, Any] = {"sources": {}}
            finish_failures: list[str] = []
            enforce_observed_test_execution(
                route={"gates": change_gates},
                project=project,
                evidence_path=evidence,
                gate_evidence=gate_ev,
                gate_evidence_ledger=ledger,
                failures=finish_failures,
            )
            first_pass_change_ok = (
                validate_ok
                and not review_prereq_failures
                and not finish_failures
                and "tests" in gate_ev
                and "retrospective check" not in change_gates
            )

            # Scenario 3: stale test after post-test edit MUST be rejected in every profile
            (project / "app.py").write_text("value = 3\n", encoding="utf-8")
            stale_failures = validate_observed_test_execution(
                evidence, project, "pytest: 5 passed, 0 failures"
            )
            stale_blocked = bool(stale_failures)

        # Scenario 4: PreToolUse hard guard reason formatting
        deny_msg = (
            compact_pretool_reason("deny", "Start a Moru run before editing", "workflow_entry_missing")
            if profile == "core"
            else "Start a Moru run before editing"
        )
        has_status_next = "STATUS: BLOCK" in deny_msg and "NEXT:" in deny_msg

        # Scenario 5: prompt & hook output budget
        routing_bytes = (REPO_ROOT / "templates" / "repo-agents-routing.md").stat().st_size
        checklist_bytes = (REPO_ROOT / "templates" / "core-agents-checklist.md").stat().st_size
        sample_start = [
            "Route: build gates=['tests', 'review hook']",
            "VibeGuard overall: Ready",
            "Global lessons: accepted=10 promoted=6 candidates=345",
            "Recurring block: agent_hook_start/start_preflight_failed x36",
            "run id: eval123",
            "Open work cards in this repository: 5",
            "copyable checkpoint command: moru-hook checkpoint ...",
            "Loop efficiency notice: ...",
            "Scope reconciliation: ...",
        ]
        rendered_start = compact_hook_lines("start", True, sample_start) if profile == "core" else sample_start
        return {
            "profile": profile,
            "workflow_validate_ok": validate_ok,
            "lookup_ceremony_gates": len(lookup_gates),
            "change_ceremony_gates": len(change_gates),
            "publish_extra_gates": len(publish_gates),
            "first_pass_local_change_no_manual_ledger": first_pass_change_ok,
            "review_prereq_blockers_without_gate_batch": len(review_prereq_failures),
            "stale_test_blocked": stale_blocked,
            "deterministic_status_next": has_status_next,
            "guidance_bytes": checklist_bytes if profile == "core" else routing_bytes,
            "start_output_lines": len(rendered_start),
        }


def run_eval() -> dict[str, Any]:
    std = _eval_profile("standard")
    core = _eval_profile("core")
    reduction_pct = round((1 - core["guidance_bytes"] / std["guidance_bytes"]) * 100, 1)
    return {
        "standard": std,
        "core": core,
        "guidance_byte_reduction_pct": reduction_pct,
        "safety_invariants_preserved": bool(std["stale_test_blocked"] and core["stale_test_blocked"]),
    }


def format_markdown(report: dict[str, Any]) -> str:
    s, c = report["standard"], report["core"]
    rows = [
        ("Lookup ceremony gates", s["lookup_ceremony_gates"], c["lookup_ceremony_gates"]),
        ("Change automatic gates", s["change_ceremony_gates"], c["change_ceremony_gates"]),
        ("First-pass local change (no manual gate-batch/prose)", s["first_pass_local_change_no_manual_ledger"], c["first_pass_local_change_no_manual_ledger"]),
        ("Stale test after edit blocked (safety invariant)", s["stale_test_blocked"], c["stale_test_blocked"]),
        ("Deterministic STATUS/NEXT output", s["deterministic_status_next"], c["deterministic_status_next"]),
        ("Guidance template size (bytes)", s["guidance_bytes"], c["guidance_bytes"]),
        ("Start hook output lines (sample)", s["start_output_lines"], c["start_output_lines"]),
    ]
    lines = [
        "| Metric | standard | core |",
        "| --- | ---: | ---: |",
        *(f"| {label} | {sv} | {cv} |" for label, sv, cv in rows),
        "",
        f"Guidance byte reduction: **{report['guidance_byte_reduction_pct']}%** | "
        f"Safety invariants preserved: **{report['safety_invariants_preserved']}**",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare standard vs core Moru Core profiles.")
    parser.add_argument("--json", action="store_true", help="Emit raw JSON report.")
    args = parser.parse_args()
    report = run_eval()
    print(json.dumps(report, indent=2) if args.json else format_markdown(report))
    return 0 if report["safety_invariants_preserved"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
