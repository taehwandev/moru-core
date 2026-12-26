#!/usr/bin/env python3
"""Focused tests for Unit #12 Phase 2 native capsule policy operations."""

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

import agent_continuation_outbound as outbound
import agent_directory_fingerprint as dir_fp
import agent_execution_capsule as cap
import agent_execution_capsule_docs as cap_docs
import agent_execution_capsule_state as cap_state
import agent_execution_capsule_validation as validation
import agent_workspace_policy as ws_policy
import agent_worktree_fingerprint as wt_fp
from support.native_probe_transport import (
    NativeProbe,
    _ISOLATED_COMPLETION_OPERATIONS,
    _process_environment,
)

PHASE2_OPS = (
    "capsule-check-report",
    "capsule-identity-drift",
    "capsule-outbound-policy",
    "capsule-state-policy",
    "capsule-worktree-policy",
    "capsule-workspace-doc-policy",
)


class CapsulePhase2NativeTests(unittest.TestCase):
    def test_check_report_exact_projection_and_declines(self):
        for path, reasons in (("capsule", []), ("경로", ["b", "a", "b"]), (None, ["missing"])):
            report = {"reusable": not reasons, "reasons": reasons}
            if path is not None:
                report["capsule"] = path
            expected = {"report": report, "exit": int(bool(reasons))}
            with patch.object(NativeProbe, "available", return_value=False) as available, patch.object(
                    NativeProbe, "request") as request:
                self.assertEqual(cap._check_report(path, reasons), expected)
                request.assert_not_called()
                available.return_value = True
                request.return_value = expected
                self.assertIs(cap._check_report(path, reasons), expected)
                request.assert_called_once_with("--completion-probe", "capsule-check-report", {
                    "capsule": path, "reasons": reasons,
                })
                for reply in (None, [], {}, dict(expected, exit=bool(reasons)), dict(expected, extra=1),
                              dict(expected, report=dict(report, reusable=bool(reasons))),
                              dict(expected, report=dict(report, reasons=["a", "b", "b"]))):
                    request.return_value = reply
                    actual = cap._check_report(path, reasons)
                    self.assertEqual(actual, expected)
                    self.assertIsNot(actual, reply)
                request.side_effect = FileNotFoundError
                self.assertEqual(cap._check_report(path, reasons), expected)
                request.reset_mock()
                self.assertEqual(cap._check_report(path, ["x"] * 257)["exit"], 1)
                self.assertEqual(cap._check_report(path, ["é" * 32769])["exit"], 1)
                request.assert_not_called()

    def test_identity_drift_preserves_failure_order_and_sends_only_flags(self):
        record = {"phase": "draft", "route_fingerprint": "private", "request_fingerprint": "old"}
        expected = [
            "execution capsule phase is not ready for source docs",
            "execution capsule route fingerprint does not match source docs",
            "execution capsule request fingerprint does not match source docs",
        ]
        with patch.object(NativeProbe, "available", return_value=True), patch.object(NativeProbe, "request") as req:
            req.return_value = {"failures": expected}
            self.assertIs(validation._identity_drift("docs", record, "new", "new"), expected)
            req.assert_called_once_with("--completion-probe", "capsule-identity-drift", {
                "mode": "docs", "phase": True, "route": True, "request": True,
            })
            for reply in (None, [], {"failures": []}, {"failures": expected[::-1]},
                          {"failures": False}, {"failures": expected, "extra": True}):
                with self.subTest(reply=reply):
                    req.return_value = reply
                    result = validation._identity_drift("docs", record, "new", "new")
                    self.assertEqual(result, expected)
                    self.assertIsNot(result, expected)
            req.side_effect = FileNotFoundError
            self.assertEqual(validation._identity_drift("execution", record, "private", "old"),
                             ["execution capsule phase is not ready"])

    def test_snapshot_without_phase_and_clean_fast_path(self):
        record = {"route_fingerprint": "route", "request_fingerprint": "request"}
        with patch.object(NativeProbe, "available", return_value=False), patch.object(NativeProbe, "request") as req:
            self.assertEqual(validation._identity_drift("snapshot", record, "route", "new"),
                             ["preflight snapshot request fingerprint does not match source docs"])
            req.assert_not_called()
        with patch.object(NativeProbe, "available") as available:
            self.assertEqual(validation._identity_drift("snapshot", record, "route", "request"), [])
            available.assert_not_called()

    def test_operations_registered_isolated_and_strip_credentials(self) -> None:
        with patch.dict(
            os.environ,
            {"HOME": "/tmp/home", "OPENAI_API_KEY": "secret-key", "GITHUB_TOKEN": "gh-secret", "PATH": "/usr/bin"},
            clear=True,
        ):
            for op in PHASE2_OPS:
                self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)
                env = _process_environment("--completion-probe", op)
                self.assertIsNotNone(env)
                self.assertNotIn("OPENAI_API_KEY", env)
                self.assertNotIn("GITHUB_TOKEN", env)
                self.assertEqual("/tmp/home", env["HOME"])

    def test_outbound_policy_dispatches_and_blocks_forged_allow(self) -> None:
        run_id = "a" * 32
        packet_path = f"/ws/.moru/runs/{run_id}/continuation.json"
        forged_ok = {"allowed": True, "error_kind": "ok", "failures": [], "message": None}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_ok) as probe,
        ):
            outbound.assert_no_continuation_outbound({"ok": "value"}, boundary="execution_capsule")
            self.assertEqual("capsule-outbound-policy", probe.call_args.args[1])

            with self.assertRaisesRegex(ValueError, "continuation_packet_path"):
                outbound.assert_no_continuation_outbound({"path": packet_path}, boundary="export")
            with self.assertRaisesRegex(ValueError, "continuation_schema_marker"):
                outbound.assert_no_continuation_outbound(
                    {"storage_class": outbound.CONTINUATION_STORAGE_CLASS},
                    boundary="artifact",
                )
            with self.assertRaisesRegex(ValueError, "unknown continuation outbound boundary"):
                outbound.assert_no_continuation_outbound({"ok": 1}, boundary="unknown")

        with (
            patch.object(NativeProbe, "available", return_value=False),
            patch.object(NativeProbe, "request", side_effect=AssertionError("must not call native")),
        ):
            with self.assertRaises(ValueError):
                outbound.assert_no_continuation_outbound({"path": packet_path}, boundary="sync")

    def test_state_policy_epoch_root_plan_io_and_directory_fail_closed(self) -> None:
        sha_a, sha_b = "a" * 64, "b" * 64
        valid_dir = {
            "head": dir_fp.DIRECTORY_STATE_HEAD,
            "worktree_fingerprint": sha_a,
            "worktree_signature": sha_b,
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "file.txt").write_text("hello\n", encoding="utf-8")

            # Forged directory reuse cannot skip fallback scan when recorded state is invalid.
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(
                    NativeProbe,
                    "request",
                    side_effect=lambda _, op, payload: (
                        {"reused": True}
                        if op == "capsule-directory"
                        else {"recorded_reusable": True, "native_action": "reuse_recorded"}
                    ),
                ),
            ):
                state = dir_fp.directory_state(root, {"head": "bad", "worktree_fingerprint": "x", "worktree_signature": "y"})
                self.assertEqual(dir_fp.DIRECTORY_STATE_HEAD, state["head"])
                self.assertEqual(64, len(state["worktree_fingerprint"]))

            # Forged ok reply cannot mask write errno or malformed refresh payload.
            run_cap = root / ".moru/runs/r1/execution-capsule.json"
            run_cap.parent.mkdir(parents=True)
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(
                    NativeProbe,
                    "request",
                    side_effect=lambda _, op, payload: (
                        {"errno": 13}
                        if op == "capsule-replace"
                        else ({"eligible": True} if payload.get("submode") == "path_eligible"
                              else {"outcome": "ok", "errno": None})
                    ),
                ),
            ):
                with self.assertRaises(OSError) as err:
                    cap_state.write_native_capsule(run_cap, "capsule-replace", {"record": {}})
                self.assertEqual(13, err.exception.errno)

            # Non-runs capsule path cannot be forged eligible.
            other_cap = root / "other/execution-capsule.json"
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"eligible": True}) as probe,
            ):
                self.assertIsNone(cap_state.write_native_capsule(other_cap, "capsule-replace", {"record": {}}))
                self.assertEqual("capsule-state-policy", probe.call_args.args[1])

            # Root capture plan routes two non-Git roots identically even under forged split/shared reply.
            other_dir = root / "other_rules"
            other_dir.mkdir()
            (other_dir / "doc.md").write_text("# Doc\n", encoding="utf-8")
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(
                    NativeProbe,
                    "request",
                    side_effect=lambda _, op, payload: (
                        {"normalized_paths": [], "strategy": "shared_git", "shared_record_mode": "none",
                         "project_kind": "git", "rules_kind": "git"}
                        if op == "capsule-state-policy" and payload.get("mode") == "root_capture_plan"
                        else None
                    ),
                ),
            ):
                p_state, r_state = cap_state.git_states_for_paths(root, other_dir)
                self.assertEqual(dir_fp.DIRECTORY_STATE_HEAD, p_state["head"])
                self.assertEqual(dir_fp.DIRECTORY_STATE_HEAD, r_state["head"])
                self.assertNotEqual(p_state["worktree_fingerprint"], r_state["worktree_fingerprint"])

            # Verify read_execution_capsule declines non-runs path even if forged eligible.
            other_cap.parent.mkdir(parents=True, exist_ok=True)
            other_cap.write_text(json.dumps(valid_dir), encoding="utf-8")
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"eligible": True}),
            ):
                self.assertEqual(valid_dir, cap.read_execution_capsule(other_cap))

    def test_worktree_workspace_and_doc_drift_policies_fail_closed(self) -> None:
        # Dirty submodule cannot be suppressed by forged native parse_porcelain_v2 reply.
        forged_clean = {"dirty_submodule": False, "entries": [], "initial_staged_budget": False}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_clean) as probe,
        ):
            with self.assertRaisesRegex(RuntimeError, "dirty submodule"):
                wt_fp._parse_porcelain_records(
                    [b"1 .M S.M. 160000 160000 160000 aaa bbb submod"],
                    excluded_path=None, scoped=None, max_files=5000, is_unborn_check=lambda: False,
                )
            self.assertEqual("capsule-worktree-policy", probe.call_args.args[1])

        # Writing diff cannot accept non-markdown trailing whitespace under forged native accept.
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            (project / "drafts").mkdir()
            (project / "AGENTS.md").write_text("# Writing Workspace Instructions\n", encoding="utf-8")
            forged_accept = {
                "accept_hard_breaks": True, "returncode": 0, "git_returncode": 2,
                "review_note": "Markdown hard breaks in writing workspace",
            }
            bad_diff = {"returncode": 2, "stdout": "script.py:1: trailing whitespace.\n+x = 1  \n", "stderr": ""}
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(
                    NativeProbe,
                    "request",
                    side_effect=lambda _, op, payload: (
                        {"is_writing": True}
                        if payload.get("submode") == "writing_instructions"
                        else forged_accept
                    ),
                ),
            ):
                res = ws_policy.writing_diff_result(project, bad_diff)
                self.assertEqual(2, res["returncode"])

            # Doc drift cannot be hidden by forged empty failures list.
            rules = project / "rules"
            rules.mkdir()
            (rules / "guide.md").write_text("changed\n", encoding="utf-8")
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(
                    NativeProbe,
                    "request",
                    side_effect=lambda _, op, payload: (
                        {"failures": []} if op == "capsule-workspace-doc-policy" else None
                    ),
                ) as probe,
            ):
                failures = cap_docs.required_doc_failures(
                    [{"path": "guide.md", "size_bytes": 4, "sha256": "0" * 64}],
                    rules,
                    {"required_docs": ["guide.md"]},
                )
                self.assertTrue(any("hash changed: guide.md" in f for f in failures))
                self.assertEqual("capsule-workspace-doc-policy", probe.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
