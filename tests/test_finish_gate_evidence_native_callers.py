"""Focused native-probe caller tests for boundary, collaboration, and cycle gate validators."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from agent_finish_gate_boundary_validators import (
    validate_agentic_run_state,
    validate_boundary_plan,
    validate_side_effect_audit,
)
from agent_finish_gate_collaboration_validators import (
    validate_multi_agent,
    validate_multi_agent_briefs,
    validate_multi_agent_integration_review,
    validate_multi_agent_roles,
    validate_multi_agent_write_scopes,
    validate_workspace_scope_checkpoint,
)
from agent_finish_gate_cycle_validators import validate_cycle_contract
from support.native_probe_transport import NativeProbe, _process_environment


VALIDATORS = (
    ("boundary_plan", validate_boundary_plan),
    ("side_effect_audit", validate_side_effect_audit),
    ("agentic_run_state", validate_agentic_run_state),
    ("multi_agent", validate_multi_agent),
    ("multi_agent_roles", validate_multi_agent_roles),
    ("multi_agent_write_scopes", validate_multi_agent_write_scopes),
    ("multi_agent_briefs", validate_multi_agent_briefs),
    ("multi_agent_integration_review", validate_multi_agent_integration_review),
    ("workspace_scope_checkpoint", validate_workspace_scope_checkpoint),
    ("cycle_contract", validate_cycle_contract),
)


class FinishGateEvidenceNativeCallersTest(unittest.TestCase):
    def test_policy_reuses_ordered_boundary_checks_without_losing_extra_checkpoints(self):
        from agent_finish_gate_policy import validate_gate_evidence

        evidence = {"roles": "bad", "cycle contract": "bad", "write scopes": ""}
        reply = {"failures": ["policy"], "memory_store_check": None, "evidence_rows": {
            "gates": ["cycle contract", "roles"], "results": [["first"], ["second"]],
        }}
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value=reply) as probe:
            required = list(evidence)
            self.assertEqual(["policy", "first", "second"], validate_gate_evidence(evidence, required))
            self.assertTrue(probe.call_args.args[2]["include_evidence"])
            self.assertEqual(1, probe.call_count)
            for invalid in ({"gates": ["roles", "cycle contract"], "results": [[], []]},
                            {"gates": ["cycle contract", "roles"], "results": [[], [False]]}, None):
                probe.side_effect = [dict(reply, evidence_rows=invalid), {"results": [["legacy"], []]}]
                self.assertEqual(["policy", "legacy"], validate_gate_evidence(evidence, required))
            evidence["workspace scope checkpoint"] = "extra"
            probe.side_effect = [reply, {"results": [[], [], ["extra failure"]]}]
            self.assertEqual(["policy", "extra failure"], validate_gate_evidence(evidence, required))

    def test_batch_preserves_gate_and_checkpoint_order_and_rejects_partial_results(self):
        from agent_finish_gate_policy import _remaining_gate_failures

        evidence = {"roles": "incomplete", "cycle contract": "partial", "agent briefs": "",
                    "workspace scope checkpoint": "unknown", "write scopes": "unclear"}
        with patch.object(NativeProbe, "request", return_value=None) as probe:
            expected = _remaining_gate_failures(evidence, set(evidence) - {"workspace scope checkpoint"})
            self.assertTrue(expected)
            probe.reset_mock()
            probe.return_value = {"results": [["first"], ["second", "third"], [], ["last"]]}
            self.assertEqual(["first", "second", "third", "last"],
                             _remaining_gate_failures(evidence, set(evidence)))
            self.assertEqual(1, probe.call_count)
            self.assertEqual(["cycle_contract", "multi_agent_roles", "multi_agent_write_scopes",
                              "workspace_scope_checkpoint"],
                             [entry["validator"] for entry in probe.call_args.args[2]["entries"]])
            for malformed in ([[]], [[], [], [], [False]], [[], [], [], None]):
                probe.return_value = {"results": malformed}
                self.assertEqual(expected, _remaining_gate_failures(evidence, set(evidence)))

    def test_transport_isolates_finish_gate_evidence_probe(self) -> None:
        with patch.dict("os.environ", {"HOME": "/tmp", "OPENROUTER_API_KEY": "secret"}, clear=True):
            env = _process_environment("--completion-probe", "finish-gate-evidence")
        self.assertIsNotNone(env)
        self.assertNotIn("OPENROUTER_API_KEY", env or {})

    def test_empty_evidence_skips_probe_and_passes(self) -> None:
        with patch.object(NativeProbe, "request") as probe:
            for _, fn in VALIDATORS:
                self.assertEqual([], fn(""))
        probe.assert_not_called()

    def test_each_validator_uses_native_reply_and_falls_back_on_malformed(self) -> None:
        for name, fn in VALIDATORS:
            with self.subTest(validator=name):
                with patch.object(NativeProbe, "request", return_value={"failures": ["native failure"]}) as probe:
                    self.assertEqual(["native failure"], fn("incomplete"))
                    probe.assert_called_once_with(
                        "--completion-probe",
                        "finish-gate-evidence",
                        {"validator": name, "evidence": "incomplete"},
                    )
                with patch.object(NativeProbe, "request", return_value={"failures": []}):
                    self.assertEqual([], fn("incomplete"))
                for malformed in (None, {}, {"failures": "bad"}, {"failures": [1]}, {"failures": [], "extra": 1}):
                    with patch.object(NativeProbe, "request", return_value=malformed):
                        failures = fn("incomplete")
                        self.assertTrue(failures, f"expected fail-closed fallback for {name} on {malformed!r}")


if __name__ == "__main__":
    unittest.main()
