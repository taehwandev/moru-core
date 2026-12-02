"""Unit tests for workspace_groups lead_role and group-alias==member-folder-name ambiguity guard."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from agent_workspace_scope import (  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
