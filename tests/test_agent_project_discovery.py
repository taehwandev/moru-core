from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from agent_project_discovery import build_entry_manifest, discover_projects, find_project_root
from agent_project_types import format_entry_text
from agent_project_search import default_registry_path


class AgentProjectDiscoveryTests(unittest.TestCase):
    @patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python", "MORU_PROJECT_SEARCH_ROOTS": ""})
    def test_repeated_separators_after_tilde_keep_the_home_project(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            home, other = base / "home", base / "outside"
            inside = home / other.relative_to(other.anchor)
            for project in (inside, other):
                project.mkdir(parents=True)
                (project / "AGENTS.md").touch()
            registry = base / "registry.json"
            raw = "~/" + str(other)
            registry.write_text(json.dumps({"projects": [{"root": "$TEST_TARGET", "aliases": ["launch"]}]}))
            with patch.dict(os.environ, {"HOME": str(home), "TEST_TARGET": raw}):
                for request, cwd, source in (
                    (f"edit {raw}", other, "request_path"),
                    ("launch", other, "registry"),
                    ("continue", Path("~//" + str(other)), "cwd"),
                ):
                    with self.subTest(source=source):
                        result = discover_projects(request, cwd, registry_path=registry)
                        self.assertEqual("selected", result.status)
                        self.assertEqual(inside, result.selected.path)
                        self.assertIn(source, result.selected.sources)

    def test_default_registry_uses_moru_state_home(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"MORU_STATE_HOME": directory, "MORU_PROJECT_REGISTRY": ""}):
                self.assertEqual(Path(directory) / "projects.json", default_registry_path())

    def test_find_project_root_uses_nearest_agent_instructions(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            project = Path(temp_dir) / "project"
            nested = project / "src" / "feature"
            nested.mkdir(parents=True)
            (project / "AGENTS.md").write_text("# instructions\n", encoding="utf-8")

            self.assertEqual(project.resolve(), find_project_root(nested))

    @patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python", "MORU_PROJECT_SEARCH_ROOTS": ""})
    def test_shared_file_uses_its_checkout_for_registry_group_and_explicit_path(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            checkout, shared = base / "checkout", base / "shared"
            checkout.mkdir()
            shared.mkdir()
            (shared / "AGENTS.md").touch()
            link = checkout / "AGENTS.md"
            link.symlink_to("../shared/AGENTS.md")
            registry = base / "projects.json"
            registry.write_text(json.dumps({
                "projects": [{"root": str(link), "aliases": ["launch"]}],
                "workspace_groups": [{"name": "tools", "members": [{"path": str(link), "role": "kit"}]}],
            }))
            for request, cwd, expected, source in (
                ("launch", shared, checkout, "registry"),
                ("kit", shared, checkout, "workspace_group"),
                (f'edit "{link}"', shared, checkout, "request_path"),
                ("continue", link, shared, "cwd"),
            ):
                with self.subTest(source=source):
                    result = discover_projects(request, cwd, registry_path=registry)
                    self.assertEqual("selected", result.status)
                    self.assertEqual(expected, result.selected.path)
                    self.assertIn(source, result.selected.sources)

    @patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python", "MORU_PROJECT_SEARCH_ROOTS": ""})
    def test_unmarked_link_parent_only_uses_immediate_target_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            shared = base / "shared"
            nested = shared / "nested"
            nested.mkdir(parents=True)
            (shared / "AGENTS.md").touch()
            (nested / "guide").touch()
            registry = base / "projects.json"
            link = base / "copy"
            registry.write_text(json.dumps({"projects": [{"path": str(link), "aliases": ["launch"]}]}))
            link.symlink_to(shared / "AGENTS.md")
            self.assertEqual(shared, discover_projects("launch", base, registry_path=registry).selected.path)
            link.unlink()
            link.symlink_to(nested / "guide")
            self.assertEqual("not_found", discover_projects("launch", base, registry_path=registry).status)

    def test_cwd_project_is_selected_with_instruction_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            project = Path(temp_dir) / "app"
            (project / ".agents").mkdir(parents=True)
            (project / "AGENTS.md").write_text("# agent\n", encoding="utf-8")
            (project / ".agents" / "README.md").write_text("# shared\n", encoding="utf-8")
            cwd = project / "src"
            cwd.mkdir()

            result = discover_projects("fix this app", cwd, search_roots=[], max_depth=0, include_default_search_roots=False)

            self.assertEqual("selected", result.status)
            self.assertEqual(project.resolve(), result.selected.path)
            self.assertIn("AGENTS.md", result.selected.instruction_files)
            self.assertIn(".agents/README.md", result.selected.instruction_files)

    def test_explicit_request_path_beats_current_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            current = base / "current"
            target = base / "target"
            current.mkdir()
            target.mkdir()
            (current / "AGENTS.md").write_text("# current\n", encoding="utf-8")
            (current / ".git").mkdir()
            (target / "CLAUDE.md").write_text("# target\n", encoding="utf-8")

            result = discover_projects(
                f"apply this to {target}",
                current,
                search_roots=[],
                max_depth=0,
                include_default_search_roots=False,
            )

            self.assertEqual("selected", result.status)
            self.assertEqual(target.resolve(), result.selected.path)
            self.assertIn("explicit path in request", result.selected.reasons)

    def test_registry_alias_beats_current_git_project(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            current = base / "current"
            target = base / "target"
            current.mkdir()
            target.mkdir()
            (current / "AGENTS.md").write_text("# current\n", encoding="utf-8")
            (current / ".git").mkdir()
            (target / "AGENTS.md").write_text("# target\n", encoding="utf-8")
            registry = base / "projects.json"
            registry.write_text(
                json.dumps({"projects": [{"root": str(target), "aliases": ["target-app"]}]}),
                encoding="utf-8",
            )

            result = discover_projects(
                "work on target-app",
                current,
                registry_path=registry,
                search_roots=[],
                max_depth=0,
                include_default_search_roots=False,
            )

            self.assertEqual("selected", result.status)
            self.assertEqual(target.resolve(), result.selected.path)

    def test_registry_alias_selects_project_from_home_like_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            project = base / "nunu-os-main"
            project.mkdir()
            (project / "AGENTS.md").write_text("# agent\n", encoding="utf-8")
            registry = base / "projects.json"
            registry.write_text(
                json.dumps({"projects": [{"root": str(project), "aliases": ["nunu"]}]}),
                encoding="utf-8",
            )

            result = discover_projects(
                "work on nunu",
                base,
                registry_path=registry,
                search_roots=[],
                max_depth=0,
                include_default_search_roots=False,
            )

            self.assertEqual("selected", result.status)
            self.assertEqual(project.resolve(), result.selected.path)
            self.assertIn("nunu", result.selected.aliases)

    def test_explicit_project_slug_does_not_select_conflicting_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            current = base / "Spill"
            current.mkdir()
            (current / "AGENTS.md").write_text("# spill app\n", encoding="utf-8")
            (current / ".git").mkdir()
            registry = base / "projects.json"
            registry.write_text(json.dumps({"projects": []}), encoding="utf-8")

            result = discover_projects(
                "spill-web 작업해줘",
                current,
                registry_path=registry,
                search_roots=[],
                max_depth=0,
                include_default_search_roots=False,
            )

            self.assertEqual("not_found", result.status)

    def test_registry_exact_slug_beats_conflicting_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            current = base / "Spill"
            target = base / "Spill-web"
            current.mkdir()
            target.mkdir()
            (current / "AGENTS.md").write_text("# spill app\n", encoding="utf-8")
            (current / ".git").mkdir()
            (target / "AGENTS.md").write_text("# spill web\n", encoding="utf-8")
            (target / ".git").mkdir()
            registry = base / "projects.json"
            registry.write_text(
                json.dumps({"projects": [{"root": str(target), "aliases": ["spill-web", "spill web"]}]}),
                encoding="utf-8",
            )

            result = discover_projects(
                "spill-web 작업해줘",
                current,
                registry_path=registry,
                search_roots=[],
                max_depth=0,
                include_default_search_roots=False,
            )

            self.assertEqual("selected", result.status)
            self.assertEqual(target.resolve(), result.selected.path)

    def test_search_root_slug_match_ignores_prefix_and_generic_web(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            spill = base / "Spill"
            spill_web = base / "Spill-web"
            generic_web = base / "DTP" / "web"
            for project in (spill, spill_web, generic_web):
                project.mkdir(parents=True)
                (project / "AGENTS.md").write_text("# agent\n", encoding="utf-8")
                (project / ".git").mkdir()
            outside = base / "outside"
            outside.mkdir()
            registry = base / "projects.json"
            registry.write_text(json.dumps({"projects": []}), encoding="utf-8")

            result = discover_projects(
                "spill-web 작업해줘",
                outside,
                registry_path=registry,
                search_roots=[base],
                max_depth=2,
                include_default_search_roots=False,
            )

            self.assertEqual("selected", result.status)
            self.assertEqual(spill_web.resolve(), result.selected.path)

    def test_search_roots_report_ambiguous_when_projects_tie(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            one = base / "one"
            two = base / "two"
            one.mkdir()
            two.mkdir()
            (one / "AGENTS.md").write_text("# one\n", encoding="utf-8")
            (two / "AGENTS.md").write_text("# two\n", encoding="utf-8")
            outside = base / "outside"
            outside.mkdir()

            result = discover_projects(
                "update the app",
                outside,
                search_roots=[base],
                max_depth=1,
                include_default_search_roots=False,
            )

            self.assertEqual("ambiguous", result.status)
            self.assertEqual([one.resolve(), two.resolve()], [candidate.path for candidate in result.candidates[:2]])

    def test_directory_scanning_requires_explicit_search_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            project = base / "app"
            outside = base / "outside"
            project.mkdir()
            outside.mkdir()
            (project / "AGENTS.md").write_text("# app\n", encoding="utf-8")

            result = discover_projects("update app", outside, max_depth=1)

            self.assertEqual("not_found", result.status)

    def test_entry_manifest_tells_runtime_to_read_project_instructions(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            project = Path(temp_dir) / "app"
            project.mkdir()
            (project / "AGENTS.md").write_text("# agent\n", encoding="utf-8")

            manifest = build_entry_manifest(
                "update app",
                project,
                runtime="codex",
                command="feature",
                include_default_search_roots=False,
            )

            self.assertEqual("selected", manifest["status"])
            self.assertEqual("codex", manifest["runtime"])
            self.assertIn("workflow.py", manifest["workflow_command"])
            self.assertIn("AGENTS.md", manifest["selected_project"]["instruction_files"])
            self.assertIn("Open the selected project's runtime instruction files before project work.", manifest["next_steps"])

    def test_entry_manifest_includes_codex_runtime_launch_guidance(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            project = Path(temp_dir) / "app"
            project.mkdir()
            (project / "AGENTS.md").write_text("# agent\n", encoding="utf-8")

            manifest = build_entry_manifest(
                "update app",
                project,
                runtime="codex",
                command="feature",
                include_default_search_roots=False,
            )

            runtime_launch = manifest["runtime_launch"]
            self.assertEqual(str(project.resolve()), runtime_launch["primary_workspace"])
            self.assertEqual(str(ROOT), runtime_launch["moru_root"])
            commands = [item["command"] for item in runtime_launch["commands"]]
            self.assertTrue(any(command.startswith("cd ") and command.endswith(" && moru codex") for command in commands))
            self.assertTrue(any("&& moru codex -- --add-dir " in command and str(ROOT) in command for command in commands))
            self.assertIn("runtime_launch:", format_entry_text(manifest))

    def test_workspace_group_alias_reports_primary_candidates_without_guessing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            app = base / "keyflow-app"
            web = base / "keyflow-web"
            outside = base / "outside"
            for project in (app, web):
                project.mkdir()
                (project / "AGENTS.md").write_text("# agent\n", encoding="utf-8")
            outside.mkdir()
            registry = base / "projects.json"
            registry.write_text(
                json.dumps(
                    {
                        "workspace_groups": [
                            {
                                "name": "keyflow",
                                "aliases": ["keyflow"],
                                "members": [
                                    {"role": "app", "root": str(app), "aliases": ["desktop", "app"]},
                                    {"role": "web", "root": str(web), "aliases": ["web"]},
                                ],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            manifest = build_entry_manifest(
                "keyflow 작업해줘",
                outside,
                runtime="codex",
                registry_path=registry,
                include_default_search_roots=False,
            )

            self.assertEqual("ambiguous", manifest["status"])
            self.assertEqual("needs_target_decision", manifest["workspace_scope"]["scope_mode"])
            self.assertEqual("keyflow", manifest["workspace_scope"]["workspace_group"])
            self.assertEqual([str(app.resolve()), str(web.resolve())], manifest["workspace_scope"]["primary_candidates"])
            self.assertIn("workspace_scope:", format_entry_text(manifest))

    def test_registered_generic_alias_requires_standalone_selector(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            local, remote = base / "current", base / "sample"
            for root in (local, remote):
                root.mkdir()
                (root / "AGENTS.md").touch()
            registry = base / "projects.json"
            registry.write_text(json.dumps({"projects": [
                {"root": str(remote), "aliases": ["app", "web", "publisher"]},
            ]}))
            for request, expected in (("fix this app", local), ("web 수정", local),
                                      (" APP ", remote), ("fix publisher", remote)):
                with self.subTest(request=request):
                    result = discover_projects(request, local, registry_path=registry,
                                               include_default_search_roots=False)
                    self.assertEqual(expected.resolve(), result.selected.path)

    def test_generic_member_role_cannot_redirect_an_unrelated_request(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            local, remote, other = (base / name for name in ("local", "sample-app", "second-app"))
            for root in (local, remote, other):
                root.mkdir()
                (root / "AGENTS.md").touch()
            registry = base / "projects.json"
            registry.write_text(json.dumps({"workspace_groups": [
                {"name": "suite", "members": [{"role": "app", "root": str(remote),
                                               "aliases": ["desktop", "browser"]}]},
                {"name": "second", "members": [{"role": "app", "root": str(other)}]},
            ]}))

            def manifest(request, cwd=local):
                return build_entry_manifest(request, cwd, runtime="codex", registry_path=registry,
                                            include_default_search_roots=False)

            for request in ("fix this app", "desktop 수정"):
                with self.subTest(request=request):
                    entry = manifest(request)
                    self.assertEqual(str(local.resolve()), entry["selected_project"]["path"])
                    self.assertIsNone(entry["workspace_scope"]["workspace_group"])
                    self.assertEqual("not_found", manifest(request, base)["status"])
            for request, target, group in (("  DESKTOP  ", remote, "suite"),
                                           ("fix browser", remote, "suite"),
                                           ("second app 수정", other, "second")):
                with self.subTest(request=request):
                    entry = manifest(request)
                    self.assertEqual(str(target.resolve()), entry["selected_project"]["path"])
                    self.assertEqual(group, entry["workspace_scope"]["workspace_group"])

    def test_workspace_group_member_alias_selects_primary_with_checkpoint_guidance(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            app = base / "keyflow-app"
            web = base / "keyflow-web"
            outside = base / "outside"
            for project in (app, web):
                project.mkdir()
                (project / "AGENTS.md").write_text("# agent\n", encoding="utf-8")
            outside.mkdir()
            registry = base / "projects.json"
            registry.write_text(
                json.dumps(
                    {
                        "workspace_groups": [
                            {
                                "name": "keyflow",
                                "aliases": ["keyflow"],
                                "members": [
                                    {"role": "app", "root": str(app), "aliases": ["desktop", "app"]},
                                    {"role": "web", "root": str(web), "aliases": ["web"]},
                                ],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            manifest = build_entry_manifest(
                "keyflow web 수정",
                outside,
                runtime="codex",
                registry_path=registry,
                include_default_search_roots=False,
            )

            self.assertEqual("selected", manifest["status"])
            self.assertEqual(str(web.resolve()), manifest["selected_project"]["path"])
            self.assertEqual("primary_selected_checkpoint_before_expansion", manifest["workspace_scope"]["scope_mode"])
            self.assertEqual("web", manifest["workspace_scope"]["primary_role"])
            self.assertTrue(manifest["workspace_scope"]["scope_checkpoint"]["required_before_secondary_write"])


if __name__ == "__main__":
    unittest.main()


class EntryGuidanceTests(unittest.TestCase):
    def test_new_workspace_request_still_gets_task_guidance(self):
        import tempfile
        from agent_project_discovery import build_entry_manifest

        with tempfile.TemporaryDirectory() as tmp:
            manifest = build_entry_manifest(
                "Create an interactive 3D webpage with a spaceship, orbit, zoom and reset camera controls.",
                Path(tmp), runtime="generic")
        self.assertEqual("not_found", manifest["status"])
        docs = manifest["guidance"]["required_docs"]
        self.assertIn("platforms/web/skills/web-3d-interaction/SKILL.md", docs)
        self.assertEqual([], manifest["guidance"]["missing"])


class RequestDrivenUiGuidanceTests(unittest.TestCase):
    UI = "common/skills/ui-visual-verification/SKILL.md"

    def docs(self, request):
        from workflow_route import resolve_docs

        return resolve_docs("task", None, [], request_text=request,
                            request_classified=True, advisory=True)["required_docs"]

    def test_visible_ui_requests_get_ui_verification_without_a_platform(self):
        for request in (
            "Create a polished landing page for a coffee shop",
            "Build a dashboard with tables and charts",
            "Fix the padding and overlapping buttons on mobile",
            "로그인 화면 디자인을 다듬어줘",
        ):
            with self.subTest(request=request):
                self.assertEqual(1, self.docs(request).count(self.UI))

    def test_non_ui_requests_do_not_get_ui_verification(self):
        for request in (
            "Add retry with backoff to the Python HTTP client",
            "Fix the retry bug in the payment page API handler",
            "Write a CLI that parses CSV files and prints totals",
        ):
            with self.subTest(request=request):
                self.assertNotIn(self.UI, self.docs(request))

    def test_small_ui_spacing_requests_select_visual_verification(self):
        from workflow_route import resolve_docs

        requests = (
            "Fix card padding on the dashboard",
            "카드 안쪽 여백이 너무 좁고 버튼 글자가 테두리에 붙어 있어. 고쳐줘",
        )
        with tempfile.TemporaryDirectory() as directory:
            for request in requests:
                for runtime in ("codex", "claude", "antigravity"):
                    with self.subTest(request=request, runtime=runtime):
                        manifest = build_entry_manifest(
                            request, Path(directory), runtime=runtime, command="small-change",
                        )
                        self.assertEqual(1, manifest["guidance"]["required_docs"].count(self.UI))
                        self.assertFalse(manifest["guidance"]["missing"])
                for platform in ("web", "ios", "android"):
                    with self.subTest(request=request, platform=platform):
                        route = resolve_docs("small-change", platform, [], request_text=request,
                                             request_classified=True)
                        self.assertEqual(1, route["required_docs"].count(self.UI))

    def test_small_non_ui_or_excluded_spacing_requests_do_not_select_visual_verification(self):
        from workflow_route import resolve_docs

        for request in (
            "Adjust padding in a binary packet parser",
            "Do not change card padding; fix the cache",
            "Fix a button click handler",
        ):
            with self.subTest(request=request):
                route = resolve_docs("small-change", None, [], request_text=request,
                                     request_classified=True, advisory=True)
                self.assertNotIn(self.UI, route["required_docs"])


class EntryStartCommandTests(unittest.TestCase):
    def test_new_workspace_entry_prints_the_start_command_and_routes(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            manifest = build_entry_manifest("Create a 3D webpage", Path(tmp), runtime="generic")
        steps = "\n".join(manifest["next_steps"])
        self.assertIn("moru-hook start --project <ABS_DIR>", steps)
        self.assertIn("--command build", steps)
