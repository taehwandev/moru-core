#!/usr/bin/env python3
"""Focused tests for WorkflowDispatchPolicy native dispatch, parity, negative controls, and fallback."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_capability_policy as cap_policy
import workflow_dispatch as wd
import workflow_dispatch_cli as wd_cli
import workflow_dispatch_handoff as handoff
from support.native_probe_transport import _process_environment
import workflow_dispatch_profiles as wd_profiles
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS


class WorkflowDispatchPolicyNativeTests(unittest.TestCase):
    def test_packet_decision_preserves_precedence_without_sending_text(self):
        with patch.object(NativeProbe, "request", return_value={
            "status": "needs_inspection", "action": "recovery",
        }) as probe:
            result = handoff._packet_decision("ok", True, True, True, "retry locally", "private")
            self.assertEqual(result, ("needs_inspection", "retry locally"))
            probe.assert_called_once_with("--completion-probe", "dispatch-packet-decision", {
                "status": "ok", "failed": True, "malformed": True, "blocked": True,
                "recovery": True, "supplied": True,
            })
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "fixture"}, clear=True):
            env = _process_environment("--completion-probe", "dispatch-packet-decision")
        self.assertEqual(set(env), {"HOME", "MORU_HOME"})

    def test_forged_success_cannot_erase_blockers_or_replace_action(self):
        with patch.object(NativeProbe, "request") as probe:
            for reply in (None, [], {"status": "ok"}, {"status": "ok", "action": "integrate"},
                          {"status": "blocked", "action": "integrate"},
                          {"status": "blocked", "action": False, "extra": True}):
                with self.subTest(reply=reply):
                    probe.return_value = reply
                    result = handoff._packet_decision("ok", False, False, True, None, None)
                    self.assertEqual(result, ("blocked", "inspect worker stream log and blockers"))
            probe.side_effect = FileNotFoundError
            self.assertEqual(handoff._packet_decision("findings", False, False, True, "", "review"),
                             ("findings", "review"))

    def test_operations_are_registered_as_isolated_completion_probes(self) -> None:
        for op in (
            "dispatch-select-work-kind",
            "dispatch-capability-validate",
            "dispatch-parent-route-reuse",
            "dispatch-manifest-validate",
            "dispatch-manifest-argv",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_manifest_argv_binds_paths_without_sending_prompt(self):
        project = Path("/project space")
        worktree = Path("/isolated 한글")
        profile = {"codex_model": "model", "reasoning_effort": "medium"}
        for isolated, sandbox, output in (
            (False, "read-only", None),
            (True, "workspace-write", Path("~/result file")),
        ):
            cd = worktree if isolated else project
            expected = wd._codex_argv(project, profile, sandbox, "private", cd, output_last_message=output)
            with (
                self.subTest(isolated=isolated),
                patch.object(wd, "build_handoff_prompt", return_value="private"),
                patch.object(wd, "_new_worktree_path", return_value=worktree),
                patch.object(wd, "_codex_argv", side_effect=AssertionError("unexpected fallback")),
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"argv": expected[:-1]}) as probe,
            ):
                actual = wd._worker_invocation(
                    command="feature", request="private request", selected_kind="review",
                    handoff_state={"worker_output_paths": {"last_message_path": output}},
                    continuation_scope="", project=project, profile=profile, sandbox_mode=sandbox,
                    capability={"working_dir_kind": "worktree" if isolated else "project"},
                )
            self.assertEqual((str(worktree) if isolated else "", expected), actual)
            probe.assert_called_once_with("--completion-probe", "dispatch-manifest-argv", {
                "project": str(project), "worktree": str(worktree) if isolated else None,
                "model": "model", "effort": "medium", "sandbox": sandbox,
                "output": str(output.expanduser()) if output else None,
            })

    def test_decline_or_forged_arguments_rebuild_from_local_authority(self):
        profile = {"codex_model": "model", "reasoning_effort": "low"}
        expected = wd._codex_argv(ROOT, profile, "read-only", "private")
        prefix = expected[:-1]
        for available, reply in (
            (False, None), (True, None), (True, {}),
            (True, {"argv": prefix + ["--config", "extra"]}),
            (True, {"argv": prefix[:-1] + ["/elsewhere"]}),
            (True, {"argv": prefix[:7] + ["workspace-write"] + prefix[8:]}),
            (True, {"argv": prefix + ["-o", "/other"]}),
        ):
            with (
                self.subTest(reply=reply, available=available),
                patch.object(wd, "build_handoff_prompt", return_value="private"),
                patch.object(NativeProbe, "available", return_value=available),
                patch.object(NativeProbe, "request", return_value=reply) as probe,
                patch.object(wd, "_codex_argv", wraps=wd._codex_argv) as fallback,
            ):
                result = wd._worker_invocation(
                    command="review", request="request", selected_kind="review", handoff_state={},
                    continuation_scope="", capability={}, project=ROOT, profile=profile,
                    sandbox_mode="read-only",
                )
                self.assertEqual(("", expected), result)
                fallback.assert_called_once()
                self.assertEqual(int(available), probe.call_count)

    def test_work_kind_selection_dispatches_and_rejects_forged_luna_authoring(self) -> None:
        ok_reply = {
            "ok": True,
            "work_kind": "complex_implementation",
            "selection_reason": "deep effort is explicit complexity evidence",
            "profile": wd_profiles.profile_for_work_kind("complex_implementation"),
            "error": None,
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=ok_reply) as probe,
        ):
            kind, reason = wd_profiles.select_work_kind("refactor", {"effort": "deep"}, "auto")
            self.assertEqual("complex_implementation", kind)
            self.assertIn("deep effort", reason)
            self.assertEqual("dispatch-select-work-kind", probe.call_args.args[1])

            # Forged ok cannot let Luna write code or bypass complex_implementation evidence.
            with self.assertRaisesRegex(ValueError, "Luna cannot write or modify code"):
                wd_profiles.select_work_kind("feature", {"effort": "quick"}, "repetitive")
            with self.assertRaisesRegex(ValueError, "Complex implementation requires"):
                wd_profiles.select_work_kind("feature", {"effort": "standard"}, "complex_implementation")

    def test_capability_profile_and_validation_reject_forged_downgrades(self) -> None:
        iso_profile = {
            "work_kind": "implementation", "authoring_policy": "code authoring allowed",
            "sandbox_mode": "workspace-write", "isolation_mode": "isolated-write",
            "working_dir_kind": "worktree", "enforcement": "filesystem-boundary",
            "enforcement_scope": "worker-evidence-and-state", "filesystem": "isolated-write",
            "network": "runtime-policy", "child_process": "explicit-isolation-only",
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"profile": iso_profile}) as probe,
        ):
            self.assertIs(iso_profile, cap_policy.capability_profile("implementation", isolation_required=True))
            self.assertEqual("dispatch-capability-validate", probe.call_args.args[1])

        forged_valid = {"valid": True, "failures": []}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_valid),
        ):
            fails = cap_policy.validate_capability_profile({
                "sandbox_mode": "read-only", "authoring_policy": "code authoring allowed",
                "enforcement": "runtime-workspace-write", "enforcement_scope": "project-workspace",
                "working_dir_kind": "worktree",
            })
            self.assertIn("read-only sandbox requires non-authoring policy", fails)
            self.assertIn("worktree working_dir requires isolated-write isolation", fails)

    def test_parent_route_reuse_and_manifest_validate_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            proj, rules = root / "proj", root / "rules"
            (proj / ".moru/runs/r1").mkdir(parents=True)
            rules.mkdir()
            ev = proj / ".moru/runs/r1/preflight.json"
            ev.write_text(json.dumps({
                "project": str(proj), "rules": str(rules),
                "route": {"command": "feature", "platform": "web", "concerns": ["testing"]},
                "request_intake": {"request": "different", "request_classified": True,
                                   "classification_evidence": "ok", "continuation_scope": ""},
            }), encoding="utf-8")
            # Forged reusable=True cannot reuse a parent route for a different request.
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"reusable": True, "reason": None}) as probe,
            ):
                reused = wd_cli.parent_dispatch_route(
                    ev, command="feature", request="current", continuation_scope="",
                    request_classified=True, classification_evidence="ok",
                    platform="web", concerns=["testing"], project=proj, rules=rules,
                )
                self.assertIsNone(reused)
                self.assertEqual("dispatch-parent-route-reuse", probe.call_args.args[1])

        downgraded = {
            "schema_version": 1, "execution_mode": "inline",
            "sandbox_mode": "workspace-write", "isolation_required": True,
            "worktree_path": None, "heartbeat_interval_seconds": 0.0,
            "max_retries": 1, "codex_exec_argv": ["codex"],
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"valid": True, "failures": []}) as probe,
        ):
            verdict = wd.validate_dispatch_manifest(downgraded)
            self.assertFalse(verdict["valid"])
            self.assertIn("isolated dispatch requires child execution_mode", verdict["failures"])
            self.assertIn("isolated writable dispatch requires a worktree_path", verdict["failures"])
            self.assertEqual("dispatch-manifest-validate", probe.call_args.args[1])

        with (
            patch.object(NativeProbe, "available", return_value=False),
            patch.object(NativeProbe, "request", side_effect=AssertionError("should not invoke native")),
        ):
            self.assertEqual("worktree", cap_policy.capability_profile("implementation", isolation_required=True)["working_dir_kind"])
            self.assertFalse(wd.validate_dispatch_manifest(downgraded)["valid"])


if __name__ == "__main__":
    unittest.main()
