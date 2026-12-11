"""Unit tests for workspace_groups lead_role and group-alias==member-folder-name ambiguity guard."""

from __future__ import annotations

import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from agent_project_types import ProjectCandidate  # noqa: E402
from agent_workspace_scope import (  # noqa: E402
    NativeProbe,
    add_workspace_group_candidates,
    workspace_scope_manifest,
)


class WorkspaceGroupLeadGuardTests(unittest.TestCase):
    def _make_group_fixture(self, tmp: Path) -> tuple[dict[str, object], Path, Path]:
        core = tmp / "moru-core"
        app = tmp / "Moru"
        mobile = tmp / "Moru-mobile"
        for d in (core, app, mobile):
            d.mkdir(parents=True)
            (d / ".git").mkdir()
        registry: dict[str, object] = {
            "workspace_groups": [
                {
                    "id": "moru",
                    "name": "moru",
                    "aliases": ["moru", "모루"],
                    "lead_role": "core",
                    "members": [
                        {"role": "core", "root": str(core), "aliases": ["core", "코어"]},
                        {"role": "desktop", "root": str(app), "aliases": ["desktop", "macos", "앱"]},
                        {"role": "mobile", "root": str(mobile), "aliases": ["mobile", "폰", "모바일"]},
                    ],
                }
            ]
        }
        return registry, core, app

    def test_product_name_matching_member_folder_stays_ambiguous(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry, core, app = self._make_group_fixture(Path(tmp))
            candidates: dict = {}
            add_workspace_group_candidates(candidates, registry, "moru fix something")
            self.assertEqual(candidates[core.resolve()].confidence, candidates[app.resolve()].confidence)
            self.assertLess(candidates[app.resolve()].confidence, 100)

            # Specific member role DOES promote above group-only score
            desktop_candidates: dict = {}
            add_workspace_group_candidates(desktop_candidates, registry, "moru desktop fix")
            self.assertGreater(desktop_candidates[app.resolve()].confidence, desktop_candidates[core.resolve()].confidence)
            self.assertGreaterEqual(desktop_candidates[app.resolve()].confidence, 120)

    def test_workspace_scope_manifest_exposes_lead_role_and_lead_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry, core, _app = self._make_group_fixture(Path(tmp))
            manifest = workspace_scope_manifest(registry, "모루 고쳐줘", None)
            self.assertIsNotNone(manifest)
            assert manifest is not None
            self.assertEqual(manifest["workspace_group"], "moru")
            self.assertEqual(manifest["lead_role"], "core")
            self.assertEqual(manifest["lead_repo"], str(core.resolve()))
            self.assertIsNone(manifest["primary_repo"])
            self.assertEqual(manifest["scope_mode"], "needs_target_decision")

    def test_one_project_scan_includes_nested_and_missing_members_without_alias_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry, core, app = self._make_group_fixture(Path(tmp))
            (core / "AGENTS.md").touch()
            (core / "src").mkdir()
            members = registry["workspace_groups"][0]["members"]
            members[0]["root"] = str(core / "src")
            members.extend([{"disabled": True, "root": str(core)}, {}, {"path": str(app.parent / "missing")}])
            selected = ProjectCandidate(app.resolve(), 100)
            with patch.object(NativeProbe, "request", return_value=None):
                expected = workspace_scope_manifest(registry, "모루", selected)
            reply = deepcopy(expected)
            for member in reply["members"]:
                member["aliases"] = []
            with patch.object(NativeProbe, "available", return_value=True), \
                 patch.object(NativeProbe, "request", return_value={"manifest": reply}) as request, \
                 patch("agent_workspace_scope.find_project_root", side_effect=AssertionError("rescanned")):
                actual = workspace_scope_manifest(registry, "모루", selected)
            self.assertEqual(expected, actual)
            self.assertEqual(list(expected["members"][0]), list(actual["members"][0]))
            request.assert_called_once()
            protocol, operation, payload = request.call_args.args
            self.assertEqual(("--completion-probe", "workspace-project-manifest"), (protocol, operation))
            self.assertEqual([
                {"path": str((core / "src").resolve()), "role": "core"},
                {"path": str(app.resolve()), "role": "desktop"},
                {"path": str((app.parent / "Moru-mobile").resolve()), "role": "mobile"},
                {"path": str((app.parent / "missing").resolve()), "role": "member_5"},
            ], payload["members"])

    def test_invalid_batch_recomputes_the_whole_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry, core, _ = self._make_group_fixture(Path(tmp))
            with patch.object(NativeProbe, "request", return_value=None):
                expected = workspace_scope_manifest(registry, "모루", None)
            for field, value in (("path", str(core.parent / "wrong")), ("markers", [False]), ("exists", 1)):
                reply = deepcopy(expected)
                for member in reply["members"]:
                    member["aliases"] = []
                reply["members"][-1][field] = value
                with self.subTest(field=field), patch.object(NativeProbe, "available", return_value=True), \
                     patch.object(NativeProbe, "request", return_value={"manifest": reply}):
                    self.assertEqual(expected, workspace_scope_manifest(registry, "모루", None))

    def test_file_member_uses_python_file_parent_rule(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry, core, app = self._make_group_fixture(Path(tmp))
            (app / "file").touch()
            (core / "link").symlink_to(app / "file")
            registry["workspace_groups"][0]["members"][0]["root"] = str(core / "link")
            with patch.object(NativeProbe, "available", return_value=True), \
                 patch.object(NativeProbe, "request", return_value=None) as request:
                manifest = workspace_scope_manifest(registry, "모루", None)
            self.assertEqual(str(core.resolve()), manifest["lead_repo"])
            self.assertFalse(any(call.args[1] == "workspace-project-manifest" for call in request.call_args_list))

    def test_declined_probe_matches_disabled_backend_without_retrying(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry, _, _ = self._make_group_fixture(Path(tmp))
            with patch.object(NativeProbe, "available", return_value=False), \
                 patch.object(NativeProbe, "request", side_effect=AssertionError("disabled")):
                expected = workspace_scope_manifest(registry, "모루", None)
            with patch.object(NativeProbe, "available", return_value=True), \
                 patch.object(NativeProbe, "request", return_value=None) as request:
                self.assertEqual(expected, workspace_scope_manifest(registry, "모루", None))
            request.assert_called_once()


if __name__ == "__main__":
    unittest.main()
