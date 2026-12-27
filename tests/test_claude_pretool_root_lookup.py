"""Owner: pretool project discovery and fresh Bash entry checks.
Allowed imports: standard library and pretool gate fixtures.
Forbidden imports: live project state or runtime setup.
Callers/tests: Claude and Codex pretool decisions.
Verification: python3 -m unittest test_claude_pretool_root_lookup.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

from test_claude_pretool_gate import (
    _decide, _decision_of, _opt_in_project, _reason, _write_preflight, gate,
)


class PretoolRootLookupTests(unittest.TestCase):
    def test_nearest_opted_in_checkout_finishes_the_walk(self):
        for linked in (False, True):
            with self.subTest(linked=linked), tempfile.TemporaryDirectory() as tmp:
                outer = _opt_in_project(Path(tmp).resolve())
                (outer / ".git").mkdir()
                project = _opt_in_project(outer)
                if linked:
                    (project / ".git").write_text("gitdir: ../.git/worktrees/task\n")
                else:
                    (project / ".git").mkdir()
                child = project / "source"
                child.mkdir()
                with patch.object(gate, "opts_in", wraps=gate.opts_in) as inspect:
                    self.assertEqual(project, gate.find_project_root(child))
                self.assertEqual([call(child), call(project)], inspect.call_args_list)

    def test_marker_keeps_looking_and_a_later_lookup_sees_a_new_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            outer = _opt_in_project(Path(tmp).resolve())
            inner = _opt_in_project(outer)
            # A marker alone wins only when no opted-in Git parent exists.
            self.assertEqual(inner, gate.find_project_root(inner))
            (outer / ".git").mkdir()
            self.assertEqual(outer, gate.find_project_root(inner))
            (inner / ".git").mkdir()
            self.assertEqual(inner, gate.find_project_root(inner))

    def test_run_revoked_after_entry_still_denies_bash_without_activity(self):
        for runtime in ("claude", "codex"):
            with self.subTest(runtime=runtime), tempfile.TemporaryDirectory() as tmp, patch.dict(
                os.environ, {"MORU_PRETOOL_RUNTIME": runtime, "MORU_STATE_HOME": tmp + "/state"}
            ):
                project = _opt_in_project(Path(tmp).resolve())
                session = "changing-claim"
                _write_preflight(project, session, runtime=runtime)
                registry = project / ".moru/run-registry.json"
                original = gate.workflow_entry_allows
                entered = []

                def revoke_after_entry(root, identity, **kwargs):
                    allowed = original(root, identity, **kwargs)
                    entered.append(allowed)
                    data = json.loads(registry.read_bytes())
                    data["runs"][0]["state"] = "cancelled"
                    updated = registry.with_suffix(".next")
                    updated.write_text(json.dumps(data))
                    updated.replace(registry)
                    return allowed

                with patch.object(gate, "workflow_entry_allows", revoke_after_entry):
                    code, out = _decide({
                        "tool_name": "Bash", "cwd": str(project), "session_id": session,
                        "tool_input": {"command": "printf example > result.txt"},
                    })
                self.assertEqual([True], entered)
                self.assertEqual(0, code)
                self.assertEqual("deny", _decision_of(out))
                self.assertIn("No exact registered preflight", _reason(out))
                self.assertFalse(gate.session_projects_index(session).exists())
                self.assertFalse((project / ".moru/claude-pretool-gate/changing-claim.edited").exists())
