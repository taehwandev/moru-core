"""Observe the two offline metadata validators through stub transport."""

import unittest
from unittest.mock import patch

import agent_os_api
import workflow_parallel_validate
from support.native_probe_transport import NativeProbe


class WorkflowMetadataNativeCallersTest(unittest.TestCase):
    def test_runtime_adapter_probe_and_fallback(self):
        contract = agent_os_api.runtime_adapter_contract(
            "codex", capabilities={"read_only": True}, enforcement="bridge-contract")
        with patch.object(NativeProbe, "request", return_value={"failures": ["native diagnostic"]}) as probe:
            self.assertEqual(agent_os_api.validate_runtime_adapter_contract(contract), ["native diagnostic"])
            probe.assert_called_once_with("--completion-probe", "runtime-adapter-validate",
                                          {"contract": {**contract, "capabilities": [True]}})
            for reply in (None, {"failures": [False]}):
                probe.return_value = reply
                self.assertEqual(agent_os_api.validate_runtime_adapter_contract(contract), [])

    def test_parallel_plan_probe_and_fallback(self):
        plan = {
            "schema_version": 1,
            "strategy": "serial",
            "delegation_policy": {
                "mode": "serial", "default_execution": "same_session",
                "cross_runtime_policy": "optional_existing_access",
                "explicit_user_request_required": False,
                "minimum_independent_slices": 0, "maximum_workers": 0,
                "required_preconditions": ["scope"], "serial_fallbacks": ["local"],
            },
            "phases": [
                {"id": "scope", "mode": "serial", "after": [], "gates": ["review"],
                 "tasks": ["check"], "constraints": ["read-only"]},
            ],
        }
        with patch.object(NativeProbe, "request", return_value={"failures": ["native diagnostic"]}) as probe:
            validate = workflow_parallel_validate.validate_parallel_execution_plan
            self.assertEqual(validate(plan, ["tests"]), ["native diagnostic"])
            probe.assert_called_once_with("--completion-probe", "parallel-plan-validate",
                                          {"plan": plan, "gates": ["tests"]})
            probe.return_value = None
            self.assertEqual(validate(plan, ["tests"]), [
                "parallel_execution phase `scope` references unknown gate(s): review",
            ])
            probe.reset_mock()
            plan["phases"] = tuple(plan["phases"])
            self.assertEqual(validate(plan, ["tests"]), ["parallel_execution.phases must be a non-empty list"])
            probe.assert_not_called()
