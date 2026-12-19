"""Exercise the route validator through both accepted and declined batches."""

import unittest
from unittest.mock import patch

import workflow_validate as validator


class RoutePoliciesTest(unittest.TestCase):
    def check_routes(self, reply):
        original = validator.resolve_docs
        received = []

        def resolve(command, *args, **kwargs):
            route = original(command, *args, **kwargs)
            route.update(repair_cycle_limit=0, repair_policy="", resume_scope="", stop_condition="")
            return route

        def request(protocol, operation, payload, *args, **kwargs):
            if operation == "route-policy-batch":
                self.assertEqual(protocol, "--completion-probe")
                received.append(payload)
                return reply
            return None

        with patch.object(validator, "COMMANDS", ["multi-agent", "product"]), patch.object(
            validator, "resolve_docs", side_effect=resolve
        ), patch.object(validator, "validate_spill_label_contracts", return_value=[]), patch.object(
            validator.NativeProbe, "request", side_effect=request
        ):
            failures = validator.validate_route_contracts()
        self.assertEqual(len(received), 1)
        rows = received[0]["routes"]
        self.assertEqual([r["command"] for r in rows], ["multi-agent", "product"])
        self.assertEqual(rows[0]["required_validators"], sorted(validator.MULTI_AGENT_VALIDATED_GATES))
        self.assertEqual(rows[1]["profile"], ["platform selection"])
        self.assertEqual(rows[0]["repair_cycle_limit"], 0)
        self.assertIn("phases", rows[0]["plan"])
        return failures

    def test_batch_replaces_individual_plan_probes_and_preserves_route_order(self):
        rows = [
            {"command": "multi-agent", "lifecycle": ["repair", "plan"], "automatic": ["auto"], "required": []},
            {"command": "product", "lifecycle": [], "automatic": [], "required": ["profile"]},
        ]
        with patch.object(validator, "validate_parallel_execution_plan", side_effect=AssertionError):
            self.assertEqual(self.check_routes({"routes": rows}), [
                "multi-agent: repair", "multi-agent: plan", "multi-agent: auto", "product: profile",
            ])

    def test_incomplete_misordered_and_bad_typed_rows_restore_all_diagnostics(self):
        expected = self.check_routes(None)
        self.assertEqual(expected[:4], [
            "multi-agent: repair_cycle_limit must be 1",
            "multi-agent: repair_policy must be retrospective_repair_verify_resume",
            "multi-agent: resume_scope must be first_failed_checkpoint",
            "multi-agent: stop_condition must be same_failure_after_repair_or_unsafe_repair",
        ])
        row = {"command": "multi-agent", "lifecycle": [], "automatic": [], "required": []}
        other = dict(row, command="product")
        for rows in ([row], [other, row], [row, dict(other, automatic=[True])]):
            with self.subTest(rows=rows):
                self.assertEqual(self.check_routes({"routes": rows}), expected)

    def test_mixed_declines_keep_valid_routes_batched(self):
        original = validator.resolve_docs
        commands = ["analysis", "multi-agent", "product", "test"]
        submitted = []

        def resolve(command, *args, **kwargs):
            route = original(command, *args, **kwargs)
            if command == "multi-agent":
                route["parallel_execution"] = None
            return route

        def request(protocol, operation, payload):
            if operation != "route-policy-batch":
                return None
            self.assertTrue(payload["allow_decline"])
            submitted.extend(row["command"] for row in payload["routes"])
            return {"routes": [None if command == "product" else {
                "command": command, "lifecycle": ["native"], "automatic": [], "required": []
            } for command in submitted]}

        with (patch.object(validator, "COMMANDS", commands),
              patch.object(validator, "resolve_docs", side_effect=resolve),
              patch.object(validator, "validate_spill_label_contracts", return_value=[]),
              patch.object(validator.NativeProbe, "request", side_effect=request),
              patch.object(validator, "validate_parallel_execution_plan", return_value=["local"]) as fallback):
            failures = validator.validate_route_contracts()
        self.assertEqual(["analysis", "product", "test"], submitted)
        self.assertEqual(2, fallback.call_count)
        self.assertEqual(["analysis: native", "multi-agent: local", "product: local", "test: native"], failures)
