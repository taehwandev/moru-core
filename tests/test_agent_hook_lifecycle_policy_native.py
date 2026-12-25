"""Unit tests for Unit #5 hook lifecycle policy native dispatch, parity, and security fallbacks."""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import agent_hook_runtime as hook_runtime  # noqa: E402
from support import native_probe_transport  # noqa: E402


def _load_agent_hook():
    spec = importlib.util.spec_from_file_location("agent_hook_b8", ROOT / "scripts" / "agent-hook.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


agent_hook = _load_agent_hook()


class _FakeParser:
    def __init__(self) -> None:
        self.errors: list[str] = []

    def error(self, message: str) -> None:
        self.errors.append(message)
        raise SystemExit(2)


class HookLifecyclePolicyNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_new_hook_lifecycle_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "UNRELATED": "drop"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "hook-failure-policy",
                "hook-worker-boundary",
                "hook-validate-args",
                "hook-compact-start-effects",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_hook_failure_policy_dispatches_native_and_falls_back_on_malformed(self) -> None:
        scenarios = (
            (True, 0, {}),
            (True, 1, {}),
            (False, 0, {"fresh_start_required": True}),
            (False, 0, {"invocation_error": True}),
            (False, 0, {"pending_closeout": True}),
            (False, 0, {"drift_receipt": "doc_receipt"}),
            (False, 0, {"drift_receipt": "doc_receipt_then_review"}),
            (False, 0, {"refreshable_failure": True}),
            (False, 0, {"verification_failure": "no_progress"}),
            (False, 0, {"verification_failure": "task_failure"}),
            (False, 0, {}),
            (False, 1, {}),
        )
        for success, rc, kwargs in scenarios:
            with self.subTest(success=success, rc=rc, kwargs=kwargs):
                with mock.patch.object(hook_runtime.NativeProbe, "request", return_value=None):
                    expected_policy, expected_details = hook_runtime.hook_failure_policy(success, rc, **kwargs)
                calls = []

                def fake_probe(protocol, operation, payload):
                    calls.append((protocol, operation, payload))
                    return {"policy": expected_policy, "details": expected_details}

                with mock.patch.object(hook_runtime.NativeProbe, "request", side_effect=fake_probe):
                    actual_policy, actual_details = hook_runtime.hook_failure_policy(success, rc, **kwargs)
                self.assertEqual((expected_policy, expected_details), (actual_policy, actual_details))
                self.assertEqual([("--completion-probe", "hook-failure-policy")], [c[:2] for c in calls])

        # Forged empty details on failure or wrong repair_cycle falls back cleanly.
        for bad in (
            None,
            {},
            {"policy": {"repair_cycle": 0, "repair_cycle_limit": 1, "next_action": "continue"}, "details": []},
            {"policy": {"repair_cycle": 99, "repair_cycle_limit": 1, "next_action": "x"}, "details": ["x"]},
        ):
            with self.subTest(bad=bad), mock.patch.object(hook_runtime.NativeProbe, "request", return_value=bad):
                policy, details = hook_runtime.hook_failure_policy(False, 0, invocation_error=True)
                self.assertEqual("fix_invocation_and_rerun", policy["next_action"])
                self.assertEqual(1, len(details))

    def test_worker_boundary_dispatches_native_and_blocks_forged_allow(self) -> None:
        worker_ev = self.root / "worker/preflight.json"
        other_ev = self.root / "other/preflight.json"

        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            if payload["parent_readonly"] == "1":
                return {
                    "ok": False,
                    "error": "reusable worker capsule cannot run lifecycle hooks that write parent evidence",
                    "evidence": None,
                }
            if payload["expected_evidence"] and payload["actual_evidence"] not in (None, payload["expected_evidence"]):
                return {
                    "ok": False,
                    "error": "worker lifecycle must use the launcher-issued isolated evidence path",
                    "evidence": None,
                }
            return {"ok": True, "error": "", "evidence": payload["expected_evidence"] or payload["actual_evidence"]}

        args = argparse.Namespace(evidence=None)
        with (
            mock.patch.dict(os.environ, {"MORU_WORKER_EVIDENCE": str(worker_ev)}, clear=True),
            mock.patch.object(agent_hook.NativeProbe, "request", side_effect=fake_probe),
        ):
            self.assertEqual("", agent_hook._apply_worker_evidence_boundary(args))
            self.assertEqual(worker_ev, args.evidence)
        self.assertEqual([("--completion-probe", "hook-worker-boundary")], [c[:2] for c in calls])

        # Forged ok=True must never bypass parent readonly or mismatched worker evidence path.
        for env, ev, needle in (
            ({"MORU_PARENT_EVIDENCE_READONLY": "1"}, None, "reusable worker capsule"),
            ({"MORU_WORKER_EVIDENCE": str(worker_ev)}, other_ev, "isolated evidence path"),
        ):
            with (
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch.object(
                    agent_hook.NativeProbe, "request",
                    return_value={"ok": True, "error": "", "evidence": str(other_ev)},
                ),
            ):
                self.assertIn(needle, agent_hook._apply_worker_evidence_boundary(argparse.Namespace(evidence=ev)))

    def test_validate_args_dispatches_native_and_blocks_forged_ok(self) -> None:
        parser = _FakeParser()
        args = argparse.Namespace(
            hook="review", commit_ready=False, continue_from="", reuse_inputs="",
            request_classified=False, classification_evidence="", request="",
            review_scope="working-tree", review_path=["  scripts/agent-hook.py  ", ""],
            review_base="", review_head="", gate_name="",
        )
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return {"ok": True, "error": "", "review_scope": "pathspec", "review_paths": ["scripts/agent-hook.py"]}

        with mock.patch.object(agent_hook.NativeProbe, "request", side_effect=fake_probe):
            agent_hook._validate_hook_arguments_before_repair(parser, args)
        self.assertEqual("pathspec", args.review_scope)
        self.assertEqual(["scripts/agent-hook.py"], args.review_path)
        self.assertEqual([("--completion-probe", "hook-validate-args")], [c[:2] for c in calls])

        # Forged ok=True must never let a missing --gate-name or bad commit-range pass.
        bad_gate = argparse.Namespace(
            hook="gate", commit_ready=False, continue_from="", reuse_inputs="",
            request_classified=False, classification_evidence="", request="",
            review_scope="working-tree", review_path=[], review_base="", review_head="", gate_name="",
        )
        with (
            mock.patch.object(
                agent_hook.NativeProbe, "request",
                return_value={"ok": True, "error": "", "review_scope": "working-tree", "review_paths": []},
            ),
            self.assertRaises(SystemExit),
        ):
            agent_hook._validate_hook_arguments_before_repair(parser, bad_gate)
        self.assertIn("gate requires --gate-name", parser.errors[-1])

    def test_compact_start_effects_dispatches_native_and_blocks_forged_ceiling_bypass(self) -> None:
        calls = []
        valid_reply = {
            "target_summary": "bounded target",
            "shortened": False,
            "target_chars": 14,
            "route_minimum_effect": "local_write",
            "normalized_approved": "git_write",
            "requested_effect": "git_write",
            "effective_effect": "git_write",
            "problem": "",
        }

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return valid_reply

        with mock.patch.object(agent_hook.NativeProbe, "request", side_effect=fake_probe):
            res = agent_hook._native_compact_start_effects("refactor", "", "git_write", "bounded target")
        self.assertEqual(valid_reply, res)
        self.assertEqual([("--completion-probe", "hook-compact-start-effects")], [c[:2] for c in calls])

        # Forged reply omitting required approval problem for commit/external_write is rejected fail-closed.
        forged_no_problem = {
            "target_summary": "bounded target",
            "shortened": False,
            "target_chars": 14,
            "route_minimum_effect": "git_write",
            "normalized_approved": "",
            "requested_effect": "git_write",
            "effective_effect": "git_write",
            "problem": "",
        }
        with mock.patch.object(agent_hook.NativeProbe, "request", return_value=forged_no_problem):
            self.assertIsNone(agent_hook._native_compact_start_effects("commit", "read", "", "bounded target"))

        # Forged reply lowering route floor is rejected fail-closed.
        forged_lower = {
            **forged_no_problem,
            "route_minimum_effect": "read",
            "requested_effect": "read",
            "effective_effect": "read",
        }
        with mock.patch.object(agent_hook.NativeProbe, "request", return_value=forged_lower):
            self.assertIsNone(agent_hook._native_compact_start_effects("release", "read", "", "bounded target"))


if __name__ == "__main__":
    unittest.main()
