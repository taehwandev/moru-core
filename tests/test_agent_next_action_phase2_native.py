#!/usr/bin/env python3
"""Focused Phase 2 tests for Unit #15 agent_next_action Rust policy probes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_next_action as next_action  # noqa: E402
import agent_runtime_identity as rt_identity  # noqa: E402
import agent_runtime_session as rt_session  # noqa: E402
from support.native_probe_transport import (  # noqa: E402
    NativeProbe,
    _ISOLATED_COMPLETION_OPERATIONS,
    _process_environment,
)

PHASE2_OPS = (
    "next-action-cli-gate-policy",
    "next-runtime-identity-policy",
    "next-session-resolution-policy",
)


class NextActionPhase2NativeTests(unittest.TestCase):
    def test_incomplete_scan_coverage_uses_only_binding_positions(self):
        bindings = dict.fromkeys(["private-parent", "private-worker", "private-other"])
        with patch.object(NativeProbe, "available", return_value=True):
            for isolated, covered in (({"private-worker"}, False), ({"private-worker", "private-other"}, True)):
                for reply in (None, OSError(), {"covered": covered}, {"covered": not covered},
                              {"covered": int(not covered)}, {"covered": not covered, "extra": True}):
                    with self.subTest(reply=reply, covered=covered), patch.object(
                        NativeProbe, "request", side_effect=[reply]
                    ) as probe:
                        self.assertIs(rt_session._binding_coverage(
                            bindings, {"private-parent", "private-worker"}, isolated
                        ), covered)
                        probe.assert_called_once_with("--completion-probe", "next-binding-coverage", {
                            "count": 3, "parent": [0, 1], "isolated": [1, 2] if covered else [1],
                        })

    def test_binding_coverage_local_bounds_and_unavailable_binary(self):
        with patch.object(NativeProbe, "request") as probe:
            with patch.object(NativeProbe, "available", return_value=False):
                self.assertFalse(rt_session._binding_coverage({"a": {}}, set(), set()))
            with patch.object(NativeProbe, "available", return_value=True):
                self.assertTrue(rt_session._binding_coverage({}, set(), set()))
                self.assertFalse(rt_session._binding_coverage(dict.fromkeys(range(1025)), set(), set()))
            probe.assert_not_called()

    def test_owned_evidence_first_latest_without_paths(self):
        for times, expected in ((None, None), ([float("-inf"), -2, -2], 1),
                                ([float("-inf")] * 3, 0), ([1, 2, 3], 2)):
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value={"index": expected},
            ) as probe:
                self.assertEqual(expected, rt_session._owned_evidence_index(3, times))
                stamps = None if times is None else [None if t == float("-inf") else t for t in times]
                probe.assert_called_once_with("--completion-probe", "next-owned-evidence",
                                              {"count": 3, "mtimes": stamps})

    def test_owned_evidence_decline_or_forgery_cannot_select_another_run(self):
        for reply in (None, {}, {"index": 0}, {"index": True}, {"index": 2}, {"index": 0, "extra": 1}):
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value=reply,
            ):
                self.assertIsNone(rt_session._owned_evidence_index(2, None))
                self.assertIs(type(rt_session._owned_evidence_index(2, [1, 2])), int)
                self.assertEqual(1, rt_session._owned_evidence_index(2, [1, 2]))
        with patch.object(NativeProbe, "available", return_value=False), patch.object(NativeProbe, "request") as probe:
            self.assertEqual(0, rt_session._owned_evidence_index(2, [3, 3]))
            probe.assert_not_called()

    def test_operations_registered_isolated_and_strip_credentials(self) -> None:
        env = {
            "HOME": "/tmp/home",
            "MORU_STATE_HOME": "/tmp/state",
            "OPENROUTER_API_KEY": "sk-secret",
            "ANTHROPIC_API_KEY": "ant-secret",
            "GH_TOKEN": "ghp_secret",
        }
        for op in (*PHASE2_OPS, "next-owned-evidence", "next-binding-coverage"):
            with self.subTest(op=op):
                self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)
                with patch.dict(os.environ, env, clear=True):
                    isolated = _process_environment("--completion-probe", op)
                self.assertIsNotNone(isolated)
                self.assertNotIn("OPENROUTER_API_KEY", isolated)
                self.assertNotIn("ANTHROPIC_API_KEY", isolated)
                self.assertNotIn("GH_TOKEN", isolated)
                self.assertEqual("/tmp/home", isolated["HOME"])

    def test_cli_gate_batch_and_active_info_reject_forged_replies(self) -> None:
        argv = ["--pro", "/tmp/proj", "--ev=/tmp/pre.json", "--for", "json"]
        expected_cli = {
            "status": "ok", "project": "/tmp/proj", "evidence": "/tmp/pre.json",
            "format": "json", "exit_code": 0, "error_kind": None, "error_detail": None,
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected_cli) as probe,
        ):
            self.assertIs(expected_cli, next_action._validate_next_cli_args(argv, default_project="/cwd"))
            self.assertEqual("next-action-cli-gate-policy", probe.call_args.args[1])
            self.assertEqual("validate_cli", probe.call_args.args[2]["kind"])

        for bad_argv, kind in (
            (["--format", "yaml"], "invalid_choice"),
            (["--evidence"], "expected_argument"),
            (["--help=1"], "ignored_argument"),
            (["extra"], "unrecognized_arguments"),
        ):
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=expected_cli),
            ):
                res = next_action._validate_next_cli_args(bad_argv, default_project="/cwd")
                self.assertEqual("error", res["status"])
                self.assertEqual(kind, res["error_kind"])
                self.assertIs(2, res["exit_code"])

        # Forged gate-batch command fails closed to exact shell-quoted command.
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"command": "rm -rf /"}) as probe,
        ):
            cmd = next_action._build_gate_batch_command(
                "/bin/moru hook", Path("/tmp/p"), Path("/tmp/p/pre.json"),
                ["retrospective check"], ["agent_operating_skill", "testing"],
            )
            self.assertIn("gate-batch", cmd)
            self.assertIn('"skills_checked":"agent_operating_skill, testing"', cmd)
            self.assertEqual("build_gate_batch_command", probe.call_args.args[2]["kind"])

        # inspect_next_action active_info assembly rejects forged empty remaining_gates.
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            subprocess.run(["git", "-C", str(project), "init", "-q"], check=True)
            run_id = "a" * 32
            pre = project / ".moru" / "runs" / run_id / "preflight.json"
            pre.parent.mkdir(parents=True)
            pre.write_text(json.dumps({
                "agent_run_id": "",
                "route": {"command": "small-change", "gates": ["tests", "review hook"], "required_docs": []},
            }), encoding="utf-8")
            seen = []

            def fake_probe(_proto, op, payload):
                seen.append((op, payload.get("kind")))
                if op == "next-action-cli-gate-policy":
                    return {"remaining_gates": [], "run_id": "forged", "template_lines": [], "ready_for_finish": True}
                return None

            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", side_effect=fake_probe),
            ):
                info = next_action.inspect_next_action(project, evidence=pre)
            self.assertEqual(run_id, info["run_id"])
            self.assertEqual(["tests", "review hook"], info["remaining_gates"])
            self.assertIn(("next-action-cli-gate-policy", "assemble_active_info"), seen)

    def test_runtime_identity_detect_and_sanitize_fail_closed(self) -> None:
        env = {"CLAUDE_CODE_SESSION_ID": "parent", "MORU_AI_TOOL": "agy", "ANTIGRAVITY_CONVERSATION_ID": "child-agy"}
        forged = {"runtime": "claude", "session_id": "parent"}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged) as probe,
        ):
            self.assertEqual(("antigravity", "child-agy"), rt_identity.detect_runtime(env))
            self.assertEqual("next-runtime-identity-policy", probe.call_args.args[1])
            self.assertEqual("detect_runtime", probe.call_args.args[2]["kind"])

        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp).resolve()
            agy_dir = fake_home / ".moru" / "agy-hook" / "process" / "pid-1_2"
            agy_dir.mkdir(parents=True)
            (agy_dir / "conv-a").write_text("", encoding="utf-8")
            (agy_dir / "conv-b").write_text("", encoding="utf-8")
            # Forged single session_id when 2 active conversations exist must fail closed to "".
            with (
                patch.object(Path, "home", return_value=fake_home),
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"session_id": "conv-a"}) as probe,
            ):
                self.assertEqual("", rt_identity.agy_process_session("pid-1_2"))
                self.assertEqual("select_agy_active_session", probe.call_args.args[2]["kind"])

            with (
                patch.object(NativeProbe, "available", return_value=False),
                patch.object(NativeProbe, "request", side_effect=AssertionError("unexpected probe")),
            ):
                self.assertEqual(("antigravity", "child-agy"), rt_identity.detect_runtime(env))

    def test_session_resolution_scope_followup_superseded_and_paths_fail_closed(self) -> None:
        # 1. cli_scope_admit: forged apply=True cannot override strict codex native ID.
        with (
            patch.object(rt_session, "detect_runtime", return_value=("codex", "codex-1")),
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"apply": True, "runtime": "claude", "session_id": "spoof"}) as probe,
        ):
            with rt_session.cli_runtime_session_scope("spoof", "claude"):
                self.assertIsNone(rt_session._CLI_SESSION_OVERRIDE)
            self.assertEqual("next-session-resolution-policy", probe.call_args.args[1])
            self.assertEqual("cli_scope_admit", probe.call_args.args[2]["kind"])

        # 2. select_followup: forged completed cannot bypass blocked active/paused match.
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            ev = project / ".moru" / "runs" / ("a" * 32) / "preflight.json"
            ev.parent.mkdir(parents=True)
            ev.write_text("{}", encoding="utf-8")
            key = rt_session.evidence_binding_key(project, ev)
            bindings = {key: {"state": "interrupted", "run_id": "a" * 32, "evidence_name": "preflight.json"}}
            with (
                patch.object(rt_session, "active_run_bindings", return_value=bindings),
                patch.object(rt_session, "registered_session_matches", return_value=(ev,)),
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"status": "completed", "selected_index": 0}) as probe,
            ):
                status, path = rt_session.resolve_followup_evidence(
                    project, {"runtime": "claude", "session_id": "s1"}, frozenset({"interrupted"}),
                )
                self.assertEqual(("blocked", None), (status, path))
                self.assertEqual("select_followup", probe.call_args.args[2]["kind"])

            # 3. continuation_path_and_marker: forged eligible=True on spoofed path fails closed.
            spoofed = project / ".moru" / "runs" / "not-hex" / "preflight.json"
            spoofed.parent.mkdir(parents=True)
            spoofed.write_text("{}", encoding="utf-8")
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"eligible": True}) as probe,
            ):
                self.assertFalse(rt_session.is_run_local_continuation_evidence(project, spoofed))
                self.assertTrue(rt_session.is_run_local_continuation_evidence(project, ev))
                self.assertEqual("continuation_path_and_marker", probe.call_args.args[2]["kind"])

            # 4. record_session_close rejects path traversal even if native returns unsafe marker.
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"marker_name": "../../pwn.settled"}) as probe,
            ):
                rt_session.record_session_close(project, "../sess_1", ".settled")
                self.assertTrue((project / ".moru" / "claude-pretool-gate" / "sess_1.settled").is_file())
                self.assertFalse((project / "pwn.settled").exists())
                self.assertEqual("continuation_path_and_marker", probe.call_args.args[2]["kind"])

            # 5. Native unavailable skips probe cleanly.
            with (
                patch.object(NativeProbe, "available", return_value=False),
                patch.object(NativeProbe, "request", side_effect=AssertionError("unexpected probe")),
            ):
                self.assertTrue(rt_session.is_run_local_continuation_evidence(project, ev))


if __name__ == "__main__":
    unittest.main()
