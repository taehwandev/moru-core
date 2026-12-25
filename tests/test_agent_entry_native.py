"""Focused native-probe dispatch, parity, and fallback tests for Unit #3 (agent-entry)."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
from shlex import quote
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_project_discovery as discovery
import agent_workspace_scope as scope
from agent_project_types import ProjectCandidate
from support.native_probe_transport import NativeProbe, _process_environment

SPEC = importlib.util.spec_from_file_location("agent_entry_cli", SCRIPTS / "agent-entry.py")
assert SPEC and SPEC.loader
agent_entry_cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(agent_entry_cli)


class AgentEntryNativeAssemblyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="agent-entry-native-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.outside = self.base / "outside"
        self.outside.mkdir()
        self.core = self.base / "moru-core"
        self.app = self.base / "my 'app'"
        self.web = self.base / "other-web"
        for repo in (self.core, self.app, self.web):
            repo.mkdir()
            (repo / ".git").mkdir()
            (repo / "AGENTS.md").write_text("# agents\n")
        self.registry = self.base / "projects.json"
        self.registry_data = {
            "projects": [],
            "search_roots": [],
            "workspace_groups": [
                {
                    "name": "suite",
                    "aliases": ["모루"],
                    "lead_role": "core",
                    "members": [
                        {"role": "core", "root": str(self.core), "aliases": ["코어"]},
                        {"role": "desktop", "root": str(self.app), "aliases": ["앱"]},
                    ],
                },
                {
                    "name": "other",
                    "members": [
                        {"role": "web", "root": str(self.web), "aliases": ["other-web"]},
                    ],
                },
            ],
        }
        self.registry.write_text(json.dumps(self.registry_data))

    def test_native_probe_environment_isolates_agent_entry_operations(self):
        for op in ("agent-entry-target-scope", "agent-entry-runtime-launch", "agent-entry-manifest-assemble"):
            with patch.dict(os.environ, {"HOME": str(self.base), "OPENROUTER_API_KEY": "secret"}, clear=True):
                env = _process_environment("--completion-probe", op)
            self.assertEqual({"HOME", "MORU_HOME"}, set(env))
            with patch.dict(os.environ, {"HOME": str(self.base), "PYTHONPATH": "/evil"}, clear=True):
                self.assertIsNone(_process_environment("--completion-probe", op))

    def test_target_scope_resolution_dispatches_and_rejects_forged_replies(self):
        selected_web = ProjectCandidate(self.web, 120)
        cases = [
            ("모루 수정", selected_web, 0, "group_alias"),
            ("web", None, 1, "member_alias"),
            ("fix web bug", selected_web, 1, "selected_member"),
            ("unrelated", None, None, ""),
        ]
        for request_lc, selected, exp_idx, exp_match in cases:
            with self.subTest(request_lc=request_lc):
                with patch.object(NativeProbe, "available", return_value=False), \
                     patch.object(NativeProbe, "request", return_value=None) as probe:
                    result = scope.resolve_entry_target_scope(self.registry_data, request_lc, selected)
                if exp_idx is None and selected is None:
                    self.assertIsNone(result)
                else:
                    self.assertEqual(exp_match, result["matched_by"])
                    self.assertTrue(result["scope_checkpoint"]["required_before_secondary_write"])
                if selected is not None or self.registry_data["workspace_groups"]:
                    self.assertEqual("agent-entry-target-scope", probe.call_args_list[0].args[1])

        for bad_reply in (
            None,
            {},
            {"group_index": 0, "matched_by": "group_alias", "available_modes": [], "scope_checkpoint": {}},
            {"group_index": True, "matched_by": "selected_member",
             "available_modes": list(scope.SCOPE_MODES), "scope_checkpoint": scope._scope_checkpoint()},
            {"group_index": 1, "matched_by": "selected_member",
             "available_modes": list(scope.SCOPE_MODES),
             "scope_checkpoint": {**scope._scope_checkpoint(), "required_before_secondary_write": False}},
        ):
            with self.subTest(bad_reply=bad_reply), \
                 patch.object(NativeProbe, "available", return_value=False), \
                 patch.object(NativeProbe, "request", return_value=bad_reply):
                actual = scope.resolve_entry_target_scope(self.registry_data, "fix web bug", selected_web)
            self.assertEqual("other", actual["workspace_group"])
            self.assertEqual("selected_member", actual["matched_by"])
            self.assertTrue(actual["scope_checkpoint"]["required_before_secondary_write"])

    def test_runtime_launch_dispatch_quoting_same_root_and_fallback(self):
        spaced = ProjectCandidate(self.app, 120)
        with patch.object(NativeProbe, "request", return_value=None) as probe:
            codex = discovery._runtime_launch_guidance(spaced, "codex")
        probe.assert_called_once_with("--completion-probe", "agent-entry-runtime-launch", {
            "project_path": str(self.app), "moru_root": str(discovery.ROOT), "runtime": "codex",
        })
        self.assertEqual(f"cd {quote(str(self.app))} && moru codex", codex["commands"][0]["command"])
        self.assertEqual(
            f"cd {quote(str(self.app))} && moru codex -- --add-dir {quote(str(discovery.ROOT))}",
            codex["commands"][1]["command"],
        )

        # Forged command or tampered notes must never be accepted.
        forged = {"runtime_launch": {**codex, "commands": [{"label": "evil", "command": "rm -rf /"}]}}
        with patch.object(NativeProbe, "request", return_value=forged):
            self.assertEqual(codex, discovery._runtime_launch_guidance(spaced, "codex"))
        with patch.object(NativeProbe, "request", return_value={"runtime_launch": codex}):
            self.assertEqual(codex, discovery._runtime_launch_guidance(spaced, "codex"))

        same_root = ProjectCandidate(discovery.ROOT, 120)
        with patch.object(NativeProbe, "request", return_value=None):
            same_launch = discovery._runtime_launch_guidance(same_root, "codex")
            claude_launch = discovery._runtime_launch_guidance(spaced, "claude")
        self.assertEqual(1, len(same_launch["commands"]))
        self.assertTrue(any("unnecessary" in n for n in same_launch["notes"]))
        self.assertNotIn("commands", claude_launch)

    def test_entry_manifest_assembly_single_probe_and_forged_reply_rejection(self):
        seen_ops = []

        def recorder(protocol, operation, body):
            seen_ops.append((protocol, operation))
            return None

        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}), \
             patch.object(NativeProbe, "available", return_value=False), \
             patch.object(NativeProbe, "request", side_effect=recorder):
            manifest = discovery.build_entry_manifest(
                "work on other-web", self.outside, runtime="codex", command="refactor", registry_path=self.registry,
            )
        self.assertEqual("selected", manifest["status"])
        self.assertIn(("--completion-probe", "agent-entry-target-scope"), seen_ops)
        self.assertIn(("--completion-probe", "agent-entry-manifest-assemble"), seen_ops)
        # Must not issue a redundant runtime-launch probe during manifest assembly.
        self.assertNotIn(("--completion-probe", "agent-entry-runtime-launch"), seen_ops)

        tampered = {
            "manifest": {**manifest, "workflow_command": "evil"},
            "exit_code": 0,
        }
        wrong_exit = {"manifest": manifest, "exit_code": False}
        for bad in (tampered, wrong_exit, {"manifest": manifest, "exit_code": 2}, None):
            with self.subTest(bad=bad), \
                 patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}), \
                 patch.object(NativeProbe, "available", return_value=False), \
                 patch.object(NativeProbe, "request", return_value=bad):
                rebuilt = discovery.build_entry_manifest(
                    "work on other-web", self.outside, runtime="codex", command="refactor", registry_path=self.registry,
                )
            self.assertEqual(manifest, rebuilt)

    def test_agent_entry_cli_exit_codes_and_formats_across_all_statuses_on_decline(self):
        cases = [
            ("other-web", 0, "selected"),
            ("suite", 2, "ambiguous"),
            ("completely-unknown-xyz-999", 3, "not_found"),
        ]
        for request, expected_code, expected_status in cases:
            for fmt in ("json", "text"):
                with self.subTest(request=request, fmt=fmt), \
                     patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}), \
                     patch.object(NativeProbe, "available", return_value=False), \
                     patch.object(NativeProbe, "request", return_value=None), \
                     contextlib.redirect_stdout(io.StringIO()) as out:
                    code = agent_entry_cli.main([
                        "--request", request, "--cwd", str(self.outside),
                        "--runtime", "codex", "--registry", str(self.registry), "--format", fmt,
                    ])
                self.assertEqual(expected_code, code)
                if fmt == "json":
                    parsed = json.loads(out.getvalue())
                    self.assertEqual(expected_status, parsed["status"])
                    self.assertEqual("navigation_only", parsed["guidance"]["authority"])
                else:
                    self.assertIn(f"status: {expected_status}", out.getvalue())


if __name__ == "__main__":
    unittest.main()
