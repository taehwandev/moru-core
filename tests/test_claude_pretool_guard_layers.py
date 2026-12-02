"""Unit tests for Hard Safety Guard vs Optional PreToolUse layer isolation."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import claude_pretool_gate as gate  # noqa: E402
from claude_pretool_guard_layers import (  # noqa: E402
    HARD_SAFETY_GUARDS,
    OPTIONAL_PRETOOL_LAYERS,
    run_optional_advisory,
    run_optional_denial,
    should_skip_optional_sprawl,
)


class PretoolGuardLayerIsolationTests(unittest.TestCase):
    def test_layer_inventories_are_disjoint_and_explicit(self) -> None:
        self.assertTrue(HARD_SAFETY_GUARDS)
        self.assertTrue(OPTIONAL_PRETOOL_LAYERS)
        self.assertEqual(set(HARD_SAFETY_GUARDS) & set(OPTIONAL_PRETOOL_LAYERS), set())

    def test_optional_runners_isolate_exceptions_and_report_error(self) -> None:
        errors: list[tuple[str, str]] = []

        def _on_error(exc: Exception, msg: str) -> None:
            errors.append((str(exc), msg))

        ok = run_optional_advisory("unread_required_docs", lambda: (_ for _ in ()).throw(RuntimeError("boom")), on_error=_on_error)
        self.assertFalse(ok)
        self.assertEqual(errors[-1], ("boom", "optional unread_required_docs check was skipped"))

        denial = run_optional_denial("hidden_worker", lambda: (_ for _ in ()).throw(RuntimeError("crash")), on_error=_on_error)
        self.assertIsNone(denial)
        self.assertEqual(errors[-1], ("crash", "optional hidden_worker check was skipped"))

    def test_hidden_worker_crash_never_fails_open_hard_guard(self) -> None:
        payload = {"tool_name": "Edit", "cwd": str(REPO_ROOT), "tool_input": {"file_path": str(REPO_ROOT / "x.py")}}
        buf = io.StringIO()
        with (
            patch.object(gate, "_hidden_worker_denial", side_effect=RuntimeError("visible-worker crash")),
            patch.object(gate, "_queue_unread_required_docs", return_value=None),
            patch.object(gate, "_gate_internal_error") as err_mock,
            patch.object(gate, "_decide", side_effect=lambda _p: gate.deny("Hard worktree guard", code="worktree_guard")),
            redirect_stdout(buf),
        ):
            rc = gate.decide(payload)
        self.assertEqual(rc, 0)
        err_mock.assert_called_once()
        out = json.loads(buf.getvalue())
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("Hard worktree guard", out["hookSpecificOutput"]["permissionDecisionReason"])

    def test_unread_docs_crash_never_fails_open_hard_guard(self) -> None:
        payload = {"tool_name": "Edit", "cwd": str(REPO_ROOT), "tool_input": {"file_path": str(REPO_ROOT / "x.py")}}
        buf = io.StringIO()
        with (
            patch.object(gate, "_hidden_worker_denial", return_value=None),
            patch.object(gate, "_queue_unread_required_docs", side_effect=RuntimeError("doc-delivery crash")),
            patch.object(gate, "_gate_internal_error") as err_mock,
            patch.object(gate, "_decide", side_effect=lambda _p: gate.deny("Hard read-only guard", code="read_only_guard")),
            redirect_stdout(buf),
        ):
            rc = gate.decide(payload)
        self.assertEqual(rc, 0)
        err_mock.assert_called_once()
        out = json.loads(buf.getvalue())
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("Hard read-only guard", out["hookSpecificOutput"]["permissionDecisionReason"])

    def test_scope_firewall_crash_preserves_decide_verdict_instead_of_failing_open(self) -> None:
        payload = {"tool_name": "Edit", "cwd": str(REPO_ROOT), "tool_input": {"file_path": str(REPO_ROOT / "x.py")}}
        buf = io.StringIO()
        with (
            patch.dict(os.environ, {"MORU_SCOPE_FIREWALL": "1"}, clear=False),
            patch.object(gate, "_hidden_worker_denial", return_value=None),
            patch.object(gate, "_queue_unread_required_docs", return_value=None),
            patch.object(gate, "_scope_firewall_denial", side_effect=RuntimeError("firewall crash")),
            patch.object(gate, "_gate_internal_error") as err_mock,
            patch.object(gate, "_decide", side_effect=lambda _p: gate.ask("Hard approval required")),
            redirect_stdout(buf),
        ):
            rc = gate.decide(payload)
        self.assertEqual(rc, 0)
        err_mock.assert_called_once()
        out = json.loads(buf.getvalue())
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")

    def test_should_skip_optional_sprawl_respects_core_profile_env_and_repo_marker(self) -> None:
        from support.core_profile_setup import install_core_checklist

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "core-repo"
            repo.mkdir()
            (repo / ".git").mkdir()

            with patch.dict(os.environ, {"MORU_WORKFLOW_PROFILE": "standard"}, clear=False):
                self.assertFalse(should_skip_optional_sprawl(repo))

            install_core_checklist(repo, REPO_ROOT, dry_run=False)
            clean_env = {k: v for k, v in os.environ.items() if k != "MORU_WORKFLOW_PROFILE"}
            with patch.dict(os.environ, clean_env, clear=True):
                self.assertTrue(should_skip_optional_sprawl(repo))


if __name__ == "__main__":
    unittest.main()
