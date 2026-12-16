"""Finish records the default retrospective only when the agent recorded none."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from agent_finish_gate_learning_validators import validate_retrospective_check
from agent_finish_retrospective_default import derive_retrospective_default
from support.native_probe_transport import NativeProbe
from agent_gate_evidence import (
    merge_gate_evidence_from_ledger,
    record_gate_evidence,
    reset_gate_evidence_ledger,
)

ROUTE = {
    "command": "bugfix",
    "gates": ["tests", "review hook", "retrospective check"],
    "required_docs": ["common/skills/agent-operating-skill/SKILL.md"],
}


class RetrospectiveDefaultTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.evidence = Path(self._tmp.name) / "runs" / "run-1" / "preflight.json"
        self.evidence.parent.mkdir(parents=True)
        self.preflight = {"route": ROUTE, "agent_run_id": "run-1"}
        self.evidence.write_text(json.dumps(self.preflight), encoding="utf-8")
        reset_gate_evidence_ledger(self.evidence, self.preflight)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _recorded(self) -> dict:
        return merge_gate_evidence_from_ledger(route=ROUTE, evidence_path=self.evidence)[0]

    def test_summary_counts_only_observed_events_in_this_run(self):
        from agent_finish_retrospective_default import friction_summary
        from support import stage_timing

        self.assertIn("unavailable", friction_summary(self.evidence))
        self.addCleanup(stage_timing.set_timing_sink, stage_timing.timing_sink())
        stage_timing.set_timing_sink(self.evidence.with_name("timings.jsonl"))
        stage_timing.append_recorded_stages("start", "SUCCESS")
        self.assertTrue(friction_summary(self.evidence).endswith("recorded hook failures=0"))
        stage_timing.append_recorded_stages("review", "FAIL")
        self.assertTrue(friction_summary(self.evidence).endswith("recorded hook failures=1"))
        self.assertNotIn("PreToolUse", friction_summary(self.evidence))

    def test_missing_retrospective_is_derived_and_passes_finish_validation(self) -> None:
        self.assertIn("derived at finish", derive_retrospective_default(self.evidence))
        recorded = self._recorded()
        self.assertIn("retrospective check", recorded)
        self.assertEqual([], validate_retrospective_check(
            recorded["retrospective check"], loaded_skill_ids={"agent_operating_skill"},
        ))

    def test_causal_contract_never_infers_a_retrospective_from_silence(self) -> None:
        for contract in ("causal_v1", "unknown_future_contract"):
            with self.subTest(contract=contract):
                route = {**ROUTE, "retrospective_contract": contract}
                self.evidence.write_text(json.dumps({**self.preflight, "route": route}), encoding="utf-8")
                self.assertEqual("", derive_retrospective_default(self.evidence))
                self.assertNotIn("retrospective check", self._recorded())

    def test_agent_record_wins(self) -> None:
        record_gate_evidence(
            evidence_path=self.evidence, preflight=self.preflight, gate="retrospective check",
            fields={"skills_checked": "agent_operating_skill", "outcome": "reusable_gap",
                    "observation": "recorded"},
        )
        self.assertEqual("", derive_retrospective_default(self.evidence))
        self.assertIn("reusable_gap", self._recorded()["retrospective check"])

    def test_failed_agent_record_is_not_replaced(self) -> None:
        record_gate_evidence(
            evidence_path=self.evidence, preflight=self.preflight, gate="retrospective check",
            fields={"skills_checked": "agent_operating_skill", "outcome": "reusable_gap",
                    "observation": "recorded"}, status="FAIL",
        )
        self.assertEqual("", derive_retrospective_default(self.evidence))
        self.assertNotIn("retrospective check", self._recorded())

    def test_route_without_the_gate_is_untouched(self) -> None:
        route = {**ROUTE, "gates": ["request intake", "review hook", "commit readiness"]}
        self.evidence.write_text(json.dumps({**self.preflight, "route": route}), encoding="utf-8")
        self.assertEqual("", derive_retrospective_default(self.evidence))

    def test_derive_plan_dispatches_native_and_rejects_malformed_replies(self) -> None:
        native_reply = {
            "action": "record",
            "gate": "retrospective check",
            "evidence": "skills checked: agent_operating_skill; outcome: no_reusable_gap; observation: not_needed; derived at finish",
            "fields": {"skills_checked": "agent_operating_skill", "outcome": "no_reusable_gap", "observation": "not_needed"},
            "message": "retrospective check: derived at finish (no reusable gap recorded by the agent)",
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"action": "skip"}) as probe,
        ):
            self.assertEqual("", derive_retrospective_default(self.evidence))
            self.assertEqual(("--completion-probe", "finish-retrospective-default-plan"), probe.call_args.args[:2])
            probe.return_value = native_reply
            self.assertIn("derived at finish", derive_retrospective_default(self.evidence))
            self.assertIn("retrospective check", self._recorded())

        reset_gate_evidence_ledger(self.evidence, self.preflight)
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"action": "record", "bad": True}),
        ):
            self.assertIn("derived at finish", derive_retrospective_default(self.evidence))


if __name__ == "__main__":
    unittest.main()
