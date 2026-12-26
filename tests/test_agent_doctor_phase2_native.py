#!/usr/bin/env python3
"""Focused Phase 2 tests for Unit #11 agent_doctor Rust policy operations."""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_doctor as doctor
import agent_repository_key as repo_key
from support import global_state, project_type_detection as ptd
from support.native_probe_transport import (
    NativeProbe,
    _ISOLATED_COMPLETION_OPERATIONS,
    _process_environment,
)

PHASE2_OPS = (
    "doctor-state-policy",
    "doctor-remediation-policy",
    "doctor-validation-policy",
)


class AgentDoctorPhase2NativeTests(unittest.TestCase):
    def test_partial_check_admission(self):
        today = doctor.date.today()
        row = {"facts": {"private": True}, "memory": {}, "open_cards": 0}
        plan = {"accept": True, "reuse_cards": True}
        expected = doctor._DoctorChecks(row["facts"], {}, today, 0)
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value=plan,
        ) as probe:
            self.assertEqual(expected, doctor._admit_checks(row, today))
            probe.assert_called_once_with("--completion-probe", "doctor-check-admission", {
                "fields": ["facts", "memory", "open_cards"], "unknown": False, "count": 0,
            })
            self.assertIsNone(doctor._admit_checks(dict(row, extra=True), today))
            for count in (True, None, -1, "3"):
                bad = dict(row, open_cards=count, preview={"stale": True})
                self.assertEqual(expected._replace(open_cards=None), doctor._admit_checks(bad, today))
            for reply in (None, {}, dict(plan, accept=False), dict(plan, reuse_cards=False)):
                probe.return_value = reply
                self.assertEqual(expected, doctor._admit_checks(row, today))
            for reply in (dict(plan, accept=1), dict(plan, extra=True)):
                probe.return_value = reply
                self.assertIs(plan, doctor._exact_doctor_policy("doctor-check-admission", {}, plan))
        with patch.object(NativeProbe, "available", return_value=False), patch.object(NativeProbe, "request") as probe:
            self.assertEqual(expected, doctor._admit_checks(row, today))
            probe.assert_not_called()

    def test_partial_recovery_projects_only_field_states(self):
        facts = {"files": {"private": "local"}, "permissions": None, "active_runs": 0}
        exact = {"retry": ["permissions"]}
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value=exact,
        ) as probe:
            self.assertIs(exact["retry"], doctor._fact_retries(facts, True, batched=True))
            probe.assert_called_once_with("--completion-probe", "doctor-fact-recovery", {
                "files": "valid", "permissions": "missing", "active_runs": "valid",
            })
            self.assertEqual(list(facts), doctor._fact_retries(facts, True, batched=False))
            self.assertEqual([], doctor._fact_retries(dict(facts, permissions=0), True, batched=True))
            probe.assert_called_once()

    def test_malformed_sibling_forces_complete_recovery(self):
        for count in (True, -1, 0.0, "0"):
            facts = {"files": None, "permissions": count, "active_runs": 0}
            for reply in (None, {}, {"retry": []}, {"retry": ["files"]}, {"retry": [], "extra": True}):
                with patch.object(NativeProbe, "available", return_value=True), patch.object(
                    NativeProbe, "request", return_value=reply,
                ):
                    self.assertEqual(list(facts), doctor._fact_retries(facts, False, batched=True))
        with patch.object(NativeProbe, "available", return_value=False), patch.object(NativeProbe, "request") as probe:
            self.assertEqual(["files"], doctor._fact_retries(dict(facts, permissions=0), False, batched=True))
            probe.assert_not_called()

    def test_operations_registered_isolated_and_strip_credentials(self) -> None:
        env = {"HOME": "/tmp/home", "OPENROUTER_API_KEY": "sk-secret", "GH_TOKEN": "gh-secret"}
        for op in (*PHASE2_OPS, "doctor-fact-recovery", "doctor-check-admission"):
            with self.subTest(op=op):
                self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)
                with patch.dict(os.environ, env, clear=True):
                    isolated = _process_environment("--completion-probe", op)
                self.assertIsNotNone(isolated)
                self.assertNotIn("OPENROUTER_API_KEY", isolated)
                self.assertNotIn("GH_TOKEN", isolated)
                self.assertEqual("/tmp/home", isolated["HOME"])

    def test_state_policy_global_host_optin_git_root_and_write_guard_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            global_dir = home / ".moru"
            global_dir.mkdir()
            claude_dir = home / ".claude"
            claude_dir.mkdir()
            (claude_dir / "CLAUDE.md").write_text("# Moru bridge\n", encoding="utf-8")
            repo = home / "repo"
            (repo / ".git").mkdir(parents=True)
            sub = repo / "sub"
            sub.mkdir()

            # Forged reply cannot downgrade ~/.moru into project state or allow writes there.
            forged_proj = {"is_global": False, "is_project_state": True, "project_scoped_error": ""}
            with (
                patch.object(Path, "home", return_value=home),
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=forged_proj) as probe,
            ):
                self.assertTrue(global_state.is_global_state_dir(global_dir))
                self.assertFalse(global_state.is_project_state_dir(global_dir))
                self.assertIn("global Moru Core install directory", global_state.project_scoped_state_error(home))
                self.assertEqual("doctor-state-policy", probe.call_args.args[1])

            # Forged reply cannot mark host config ~/.claude as a Moru project.
            forged_optin = {"is_host_config": False, "marks_moru_project": True}
            with (
                patch.object(Path, "home", return_value=home),
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=forged_optin),
            ):
                self.assertTrue(global_state.is_host_config_dir(claude_dir))
                self.assertFalse(global_state.marks_moru_project(claude_dir))

            # Forged selection cannot override nearest Git root.
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"selected_index": 0, "selected_path": str(sub)}),
            ):
                self.assertEqual(repo, global_state.prefer_git_root([sub, repo]))

            # Forged allowed=True cannot bypass unittest user_store_write_error guard.
            with (
                patch.dict(os.environ, {}, clear=True),
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value={"allowed": True, "error": ""}),
            ):
                self.assertIn("MORU_STATE_HOME", global_state.user_store_write_error())

    def test_remediation_and_scan_dir_policies_reject_forged_replies(self) -> None:
        report = {
            "project": "/ws/app",
            "instructions": {"agents_md_present": True, "managed_routing_block": False},
            "launchers": {"moru_launcher": "/bin/moru-hook", "launcher_issue": "stale launcher"},
            "state": {"project_memory": {"active_records": 3, "expired_or_due": 2, "unreadable": 1}},
        }
        forged_healthy = {
            "overall_severity": "healthy", "healthy": True, "needs_routing_block": False,
            "finding_count": 0, "attention_count": 0, "advisory_count": 0, "findings": [],
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_healthy) as probe,
        ):
            plan = doctor.evaluate_doctor_remediation_plan(report, routing_template="/r/template.md")
            self.assertEqual("attention", plan["overall_severity"])
            self.assertFalse(plan["healthy"])
            self.assertEqual(4, plan["finding_count"])
            self.assertEqual("doctor-remediation-policy", probe.call_args.args[1])

        entries = [
            {"name": "apps", "is_dir": True},
            {"name": "node_modules", "is_dir": True},
            {"name": ".hidden", "is_dir": True},
            {"name": "file.py", "is_dir": False},
        ]
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"eligible_dirs": ["node_modules"]}),
        ):
            self.assertEqual(["apps", ".hidden"], ptd.filter_project_scan_dirs(entries, kind="node_monorepo"))
            self.assertEqual(["apps", "node_modules"], ptd.filter_project_scan_dirs(entries, kind="python_sources"))

    def test_validation_policy_agents_block_preview_batch_and_repo_key_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            (project / "AGENTS.md").write_text("# Unmanaged\n", encoding="utf-8")
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(
                    NativeProbe,
                    "request",
                    side_effect=lambda _, op, payload: (
                        {"agents_md_present": True, "managed_routing_block": True}
                        if op == "doctor-validation-policy"
                        else None
                    ),
                ) as probe,
            ):
                _stacks, present, managed = doctor._inspect_project_files(project)
                self.assertTrue(present)
                self.assertFalse(managed)
                self.assertTrue(any(c.args[1] == "doctor-validation-policy" for c in probe.call_args_list))

        markers = {
            "swift": False, "gradle": False, "rust": True, "go": False,
            "python_packaged": False, "python_scripts": False,
        }
        bad_batch = {"rows": [{"project": "/wrong", "markers": markers, "scripts": [["a"]]}]}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(
                NativeProbe, "request",
                return_value={"eligible": True, "valid": True, "valid_scripts_flags": [True, True]},
            ),
        ):
            checked = ptd.validate_permission_preview_batch(["/p1", "/p2"], bad_batch, include_scripts=True)
            self.assertTrue(checked["eligible"])
            self.assertFalse(checked["valid"])

        expected_key = hashlib.sha256(b"/ws/repo/.git").hexdigest()[:24]
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(
                NativeProbe, "request",
                return_value={"identity": "/evil", "repository_key": "0" * 24},
            ),
        ):
            res = repo_key.resolve_repository_identity_policy(
                "/ws/repo", git_returncode=0, git_stdout="/ws/repo/.git\n",
            )
            self.assertEqual("/ws/repo/.git", res["identity"])
            self.assertEqual(expected_key, res["repository_key"])

        with (
            patch.object(NativeProbe, "available", return_value=False),
            patch.object(NativeProbe, "request", side_effect=AssertionError("must not invoke native")),
        ):
            self.assertEqual("../main/.git", repo_key.parse_gitfile_pointer_policy("gitdir: ../main/.git\n"))
            self.assertIsNone(repo_key.parse_gitfile_pointer_policy("not-a-gitdir"))


if __name__ == "__main__":
    unittest.main()
