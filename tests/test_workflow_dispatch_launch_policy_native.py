"""Unit tests for Unit #30 dispatch launch policy probes, parity, and fail-closed fallbacks."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import workflow_dispatch_cli as dispatch_cli  # noqa: E402
import workflow_dispatch_launch as launch  # noqa: E402
from support import native_probe_transport  # noqa: E402


class DispatchLaunchPolicyNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_new_dispatch_launch_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "UNRELATED": "drop"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "dispatch-launch-evidence",
                "dispatch-launch-admit",
                "dispatch-launch-outputs",
                "dispatch-worker-env",
                "dispatch-retry-decision",
                "dispatch-cli-isolation",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_evidence_action_exact_reply_and_fallback(self) -> None:
        with mock.patch.object(launch.NativeProbe, "request") as probe:
            for reusable, reserved, token, expected in (
                (True, True, False, "reuse"), (False, False, True, "reserve"),
                (False, True, True, "verify"), (False, True, False, "reject"),
            ):
                facts = dict(reusable=reusable, reserved=reserved, has_token=token)
                for reply in ({"action": expected}, None, [], {"action": False},
                              {"action": "reuse"}, {"action": "reserve", "extra": True}):
                    with self.subTest(facts=facts, reply=reply):
                        probe.return_value = reply
                        self.assertEqual(launch._launch_evidence_action(**facts), expected)
                        probe.assert_called_with("--completion-probe", "dispatch-launch-evidence", facts)
            probe.side_effect = FileNotFoundError
            self.assertEqual(launch._launch_evidence_action(**facts), "reject")

    def test_forged_reuse_cannot_skip_reserved_token_check(self) -> None:
        handoff = {
            "rules": self.root, "preflight_evidence": self.root / "parent.json",
            "route_manifest": {}, "worker_evidence_reserved": True,
            "worker_preflight_evidence": self.root / "worker.json",
        }
        reserve = mock.Mock()
        with (
            mock.patch.object(launch.NativeProbe, "request", return_value={"action": "reuse"}) as probe,
            mock.patch.object(launch, "worker_reservation_matches", return_value=False) as matches,
        ):
            for token in ("", "foreign"):
                with self.assertRaisesRegex(ValueError, "reservation token"):
                    launch.prepare_launch_handoff(
                        {"project": self.root}, dict(handoff, worker_reservation_token=token),
                        execution_capsule_state=lambda *a, **kw: {"reusable": False},
                        isolated_worker_evidence=reserve,
                    )
                probe.assert_called_with("--completion-probe", "dispatch-launch-evidence", {
                    "reusable": False, "reserved": True, "has_token": bool(token),
                })
            matches.assert_called_once_with(self.root, "foreign")
            reserve.assert_not_called()


    def test_launch_outputs_match_reference_and_send_only_raw_slot(self):
        for raw, slot in (("task: A-1_", "taskA-1_"), ("...", "default"), ("", "default")):
            prepared = {
                "preflight_evidence": self.root / "run name" / "preflight.json",
                "worker_reservation_token": "private",
                "worker_preflight_evidence": f"/other/{raw}/preflight.json" if raw else None,
            }
            directory = f"worker-outputs/{slot}"
            reply = {
                "details_path": f"{directory}/worker-details.md",
                "stream_log_path": f"{directory}/worker-stream.log",
                "result_path": f"{directory}/worker-result.json",
                "last_message_path": f"{directory}/worker-last-message.txt",
            }
            with (self.subTest(raw=raw), mock.patch.object(launch.NativeProbe, "available", return_value=True),
                  mock.patch.object(launch.NativeProbe, "request", return_value=reply) as probe):
                actual = launch._launch_output_paths(prepared)
            probe.assert_called_once_with("--completion-probe", "dispatch-launch-outputs",
                                          {"slot": raw or "default"})
            self.assertEqual(list(launch.worker_output_paths(prepared).items()), list(actual.items()))
            self.assertEqual({k: str(self.root / "run name" / v) for k, v in reply.items()}, actual)

    def test_launch_outputs_reject_wrong_slot_escape_extra_and_partial_replies(self):
        prepared = {"worker_preflight_evidence": "/workers/a/preflight.json"}
        expected = launch.worker_output_paths(prepared)
        layout = launch.worker_output_layout("a")
        for reply in (None, {}, [], launch.worker_output_layout("b"), dict(layout, extra="x"),
                      dict(layout, stream_log_path="/elsewhere"), dict(layout, result_path="../result"),
                      dict(layout, details_path=False), {"last_message_path": layout["last_message_path"]}):
            with (self.subTest(reply=reply), mock.patch.object(launch.NativeProbe, "available", return_value=True),
                  mock.patch.object(launch.NativeProbe, "request", return_value=reply) as probe):
                self.assertEqual(expected, launch._launch_output_paths(prepared))
                probe.assert_called_once()

    def test_launch_outputs_absent_binary_and_unicode_use_python(self):
        for available, slot in ((False, "worker"), (True, "한 글"), (True, "x" * 4097)):
            prepared = {"worker_preflight_evidence": f"/workers/{slot}/preflight.json"}
            with (mock.patch.object(launch.NativeProbe, "available", return_value=available),
                  mock.patch.object(launch.NativeProbe, "request", side_effect=AssertionError("unexpected probe"))):
                self.assertEqual(launch.worker_output_paths(prepared), launch._launch_output_paths(prepared))

    def test_launch_admit_dispatches_native_and_blocks_forged_allow(self) -> None:
        manifest = {
            "execution_mode": "child",
            "capability_profile": {"working_dir_kind": "workspace"},
            "isolation_required": False,
            "handoff_state": {"preflight_evidence": "/p"},
            "work_profile": {"work_kind": "review"},
            "worker_owned_verification": False,
            "work_kind": "review",
            "command": "review",
        }
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return {"ok": True, "error": "", "isolated": False, "allow_findings": True}

        with mock.patch.object(launch.NativeProbe, "request", side_effect=fake_probe):
            handoff, profile, allow_findings = launch._admit_dispatch_launch(manifest, has_runner=False)
        self.assertEqual(manifest["handoff_state"], handoff)
        self.assertEqual(manifest["work_profile"], profile)
        self.assertTrue(allow_findings)
        self.assertEqual([("--completion-probe", "dispatch-launch-admit")], [c[:2] for c in calls])

        # Forged ok=True must never bypass native/inline, runner+isolated, missing handoff, or unisolated verification.
        for overrides, has_runner, needle in (
            ({"execution_mode": "native"}, False, "spawn tool"),
            ({"execution_mode": "inline"}, False, "decision only"),
            ({"isolation_required": True}, True, "injected-runner"),
            ({"handoff_state": None}, False, "missing handoff"),
            ({"worker_owned_verification": True}, False, "isolated checkout"),
        ):
            bad_manifest = {**manifest, **overrides}
            with (
                self.subTest(overrides=overrides),
                mock.patch.object(
                    launch.NativeProbe, "request",
                    return_value={"ok": True, "error": "", "isolated": bool(overrides.get("isolation_required")), "allow_findings": True},
                ),
            ):
                with self.assertRaisesRegex(ValueError, needle):
                    launch._admit_dispatch_launch(bad_manifest, has_runner=has_runner)

    def test_worker_env_dispatches_native_and_rejects_forged_overlay(self) -> None:
        ro_handoff = {"execution_capsule": {"reusable": True}}
        iso_handoff = {
            "execution_capsule": {"reusable": False},
            "worker_preflight_evidence": "/w/preflight.json",
            "worker_reservation_token": "tok-1",
        }
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            if payload["capsule_reusable"]:
                return {"env": {
                    "MORU_WORKER_WORKTREE": "/wt",
                    "MORU_PARENT_EVIDENCE_READONLY": "1",
                    "MORU_CAPABILITY_ENFORCEMENT": "parent-evidence-readonly",
                }}
            return {"env": {
                "MORU_WORKER_EVIDENCE": "/w/preflight.json",
                "MORU_WORKER_RESERVATION_TOKEN": "tok-1",
                "MORU_CAPABILITY_ENFORCEMENT": "worker-evidence-and-state",
                "MORU_TASK_ID": "t1",
            }}

        with mock.patch.dict(os.environ, {"KEEP": "yes"}, clear=True):
            with mock.patch.object(launch.NativeProbe, "request", side_effect=fake_probe):
                env_ro = launch.worker_environment(ro_handoff, {"task_id": "ignored"}, worktree_path="/wt")
                env_iso = launch.worker_environment(iso_handoff, {"task_id": "t1"})
        self.assertEqual("1", env_ro["MORU_PARENT_EVIDENCE_READONLY"])
        self.assertNotIn("MORU_TASK_ID", env_ro)
        self.assertEqual("/w/preflight.json", env_iso["MORU_WORKER_EVIDENCE"])
        self.assertEqual("t1", env_iso["MORU_TASK_ID"])
        self.assertEqual([("--completion-probe", "dispatch-worker-env")] * 2, [c[:2] for c in calls])

        # Forged overlay omitting readonly guard or injecting PATH is ignored fail-closed.
        forged = {"env": {"PATH": "/evil", "MORU_CAPABILITY_ENFORCEMENT": "none"}}
        with (
            mock.patch.dict(os.environ, {"KEEP": "yes"}, clear=True),
            mock.patch.object(launch.NativeProbe, "request", return_value=forged),
        ):
            safe_ro = launch.worker_environment(ro_handoff)
        self.assertEqual("1", safe_ro["MORU_PARENT_EVIDENCE_READONLY"])
        self.assertEqual("parent-evidence-readonly", safe_ro["MORU_CAPABILITY_ENFORCEMENT"])
        self.assertNotIn("PATH", safe_ro)

    def test_retry_decision_dispatches_native_and_blocks_forged_retry(self) -> None:
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return {
                "retry": True, "shown_action": "retry_transient", "terminal_state": "failed",
                "emit_failure_event": True, "requeue_mode": "resume",
                "log_line": "Worker recovery: retry_transient; attempt=1; retry=yes",
            }

        with mock.patch.object(launch.NativeProbe, "request", side_effect=fake_probe):
            dec = launch._retry_decision("retry_transient", 1, 3, True)
        self.assertTrue(dec["retry"])
        self.assertEqual("resume", dec["requeue_mode"])
        self.assertEqual([("--completion-probe", "dispatch-retry-decision")], [c[:2] for c in calls])

        # Forged retry=True on exhausted budget or cancellation falls back cleanly.
        forged = {
            "retry": True, "shown_action": "retry_transient", "terminal_state": "failed",
            "emit_failure_event": True, "requeue_mode": "retry",
            "log_line": "Worker recovery: retry_transient; attempt=3; retry=yes",
        }
        with mock.patch.object(launch.NativeProbe, "request", return_value=forged):
            exhausted = launch._retry_decision("retry_transient", 3, 3, False)
            cancelled = launch._retry_decision("honor_cancellation", 1, 3, False)
        self.assertFalse(exhausted["retry"])
        self.assertEqual("retry_budget_exhausted", exhausted["shown_action"])
        self.assertEqual("cancelled", cancelled["terminal_state"])
        self.assertFalse(cancelled["emit_failure_event"])

    def test_cli_isolation_dispatches_native_and_blocks_forged_downgrade(self) -> None:
        plan_path = self.root / "plan.json"
        plan = {
            "schema_version": 1,
            "workers": [{"worker_id": "w1", "working_dir_kind": "worktree", "owned_paths": ["a.py"]}],
        }
        plan_path.write_text('{"schema_version": 1, "workers": [{"worker_id": "w1", "working_dir_kind": "worktree", "owned_paths": ["a.py"]}]}', encoding="utf-8")
        args = argparse.Namespace(worker_id="w1", require_isolation=False, delegation_plan=str(plan_path))
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return {"ok": True, "error": "", "isolated": True, "needs_worker_lookup": False}

        with (
            mock.patch.object(dispatch_cli, "_resolve_delegation_plan", return_value=plan),
            mock.patch.object(dispatch_cli, "validate_delegation_plan_structure", side_effect=lambda p, worker_id="", isolation_result=None: (isolation_result.append(True), [])[1]),
            mock.patch.object(dispatch_cli.NativeProbe, "request", side_effect=fake_probe),
        ):
            self.assertTrue(dispatch_cli.dispatch_isolation_required(args, self.root))
        self.assertEqual([("--completion-probe", "dispatch-cli-isolation")], [c[:2] for c in calls])

        # Forged ok=True / isolated=False must never bypass invalid plan, missing worker_id, or declared worktree isolation.
        forged_downgrade = {"ok": True, "error": "", "isolated": False, "needs_worker_lookup": False}
        with (
            mock.patch.object(dispatch_cli, "_resolve_delegation_plan", return_value=plan),
            mock.patch.object(dispatch_cli, "validate_delegation_plan_structure", return_value=["broken plan"]),
            mock.patch.object(dispatch_cli.NativeProbe, "request", return_value=forged_downgrade),
        ):
            with self.assertRaisesRegex(ValueError, "structurally invalid"):
                dispatch_cli.dispatch_isolation_required(args, self.root)

        with (
            mock.patch.object(dispatch_cli, "_resolve_delegation_plan", return_value=plan),
            mock.patch.object(dispatch_cli, "validate_delegation_plan_structure", side_effect=lambda p, worker_id="", isolation_result=None: (isolation_result.append(True), [])[1]),
            mock.patch.object(dispatch_cli.NativeProbe, "request", return_value=forged_downgrade),
        ):
            self.assertTrue(dispatch_cli.dispatch_isolation_required(args, self.root))


if __name__ == "__main__":
    unittest.main()
