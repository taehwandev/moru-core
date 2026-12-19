"""Dispatch and finish use the same bounded delegation-plan validation batch."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import agent_delegation_plan as plans
from support.native_probe_transport import NativeProbe, _process_environment
from workflow_dispatch_cli import dispatch_isolation_required


def worker(name, *scopes, **fields):
    return {
        "id": name, "role": "private role", "owned_scope": list(scopes),
        "forbidden_scope": ["private forbidden scope"], "contract": {"private contract": True},
        "acceptance": ["private goal"], "verification": ["private command"], **fields,
    }


def plan(*rows):
    return {
        "schema_version": 1, "mode": "parallel", "workers": list(rows),
        "integration_review": {"integration_owner": "private owner",
                               "contract_drift_check": "private drift",
                               "final_verification": ["private command"]},
    }


class DispatchPlanBatch(unittest.TestCase):
    def test_dispatch_submits_one_sanitized_batch_and_preserves_isolation(self):
        from argparse import Namespace

        data = plan(worker("a", "docs/**"), worker("b", "src/app", isolation="worktree"))
        data["prompt"] = "private prompt"
        args = Namespace(worker_id="b", require_isolation=False)
        with patch("workflow_dispatch_cli.read_delegation_plan", return_value=data), patch.object(
            NativeProbe, "request", return_value={"failures": [], "worker_count": 2}
        ) as probe:
            self.assertTrue(dispatch_isolation_required(args, ROOT))
        probe.assert_called_once()
        protocol, op, payload = probe.call_args.args
        self.assertEqual(("--completion-probe", "dispatch-plan-validate"), (protocol, op))
        self.assertEqual(["docs/**"], payload["workers"][0]["owned_scope"])
        self.assertNotIn("private", json.dumps(payload))
        with patch.dict("os.environ", {"UNRELATED_PRIVATE_ENV": "private"}, clear=True):
            self.assertNotIn("UNRELATED_PRIVATE_ENV", _process_environment(protocol, op))

    def test_selected_worker_is_bound_to_normalized_unique_identity(self):
        from argparse import Namespace

        args = Namespace(worker_id=" b ", require_isolation=False)
        data = plan(worker("a", "docs"), worker(" b ", "src", isolation="worktree"))
        with patch("workflow_dispatch_cli.read_delegation_plan", return_value=data), patch.object(
                NativeProbe, "request") as request:
            for index, selected in enumerate(([1, True], [1, False], [0, False], [True, True], [1, 1], None)):
                request.return_value = {"failures": [], "worker_count": 2, "selected": selected}
                with patch("workflow_dispatch_cli.worker_declares_worktree_isolation",
                           wraps=plans.worker_declares_worktree_isolation) as local:
                    self.assertTrue(dispatch_isolation_required(args, ROOT))
                    self.assertEqual(request.call_args.args[2]["worker_id"], "b")
                    self.assertEqual(local.called, index != 0)
            data["workers"][0]["id"] = "b"
            request.return_value = {"failures": [], "worker_count": 2}
            with self.assertRaisesRegex(ValueError, "duplicate id"):
                dispatch_isolation_required(args, ROOT)
            self.assertNotIn("worker_id", request.call_args.args[2])

    def test_native_diagnostics_are_used_without_rewalking_scope_pairs(self):
        data = plan(worker("a", "src/*"), worker("b", "src/f"))
        with patch.object(NativeProbe, "request", return_value=None):
            expected = plans.validate_delegation_plan_structure(data)
        self.assertIn("overlapping owned_scope", expected[0])
        with patch.object(NativeProbe, "request", return_value={"failures": expected, "worker_count": 2}), \
                patch.object(plans, "_owned_scope_overlap_failures", side_effect=AssertionError):
            self.assertEqual(expected, plans.validate_delegation_plan_structure(data))

    def test_decline_and_malformed_replies_cannot_suppress_diagnostics(self):
        data = plan(worker(" a ", "src", role=" ", contract={}),
                    worker("a", "src/f", "../x", isolation="container", acceptance=[], verification=[None]))
        data.update(schema_version=True, mode="serial", integration_review={"final_verification": []})
        with patch.object(NativeProbe, "request", return_value=None) as probe:
            expected = plans.validate_delegation_plan_structure(data)
            for term in ("schema_version", "mode", "role", "contract", "duplicates id", "normalized",
                         "acceptance", "verification", "isolation", "overlapping", "integration_review"):
                self.assertIn(term, "\n".join(expected))
            for reply in ({"failures": []}, {"failures": [], "worker_count": True},
                          {"failures": [1], "worker_count": 2}, {"worker_count": 1, "failures": []},
                          {"worker_count": 2, "failures": [], "extra": True}):
                probe.return_value = reply
                self.assertEqual(expected, plans.validate_delegation_plan_structure(data))
            self.assertEqual(6, probe.call_count)

    def test_contract_alternatives_and_field_shapes_are_not_flattened(self):
        data = plan(worker(" a ", "x", role=" ", contract=" text ", forbidden_scope=[],
                           verification=["ok", 1, ""], isolation="unsupported"),
                    worker("a", "x", acceptance=[" "], isolation="worktree"))
        data["schema_version"] = True
        data["integration_review"].update(owner=" ", final_verification=["ok", None])
        with patch.object(NativeProbe, "request", return_value=None) as probe:
            failures = plans.validate_delegation_plan_structure(data)
        payload = probe.call_args.args[2]
        self.assertIsNone(payload["schema_version"])
        self.assertEqual({"id": " a ", "role": False, "owned_scope": ["x"],
                          "forbidden_scope": [], "verification": [True, False, False],
                          "contract_text": True, "contract_object": False,
                          "isolation": False, "acceptance": [True]}, payload["workers"][0])
        self.assertEqual([False], payload["workers"][1]["acceptance"])
        self.assertIs(True, payload["workers"][1]["contract_object"])
        self.assertEqual({"owner": False, "integration_owner": True, "contract_drift_check": True,
                          "final_verification": [True, False]}, payload["review"])
        self.assertIn("duplicates id a", "\n".join(failures))
        self.assertIn("overlapping owned_scope", "\n".join(failures))

    def test_python_only_or_unbounded_shapes_retain_reference(self):
        with patch.object(NativeProbe, "request") as probe:
            for data in ({"invalid_json": True}, plan(worker("a", "x", verification=("tuple",))),
                         plan(worker("a", *["x"] * 257), worker("b", "x"))):
                self.assertTrue(plans.validate_delegation_plan_structure(data))
            probe.assert_not_called()
