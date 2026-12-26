"""Unit tests for Unit #26 project-discover policy probes, parity, and fail-closed fallbacks."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_project_discovery as discovery  # noqa: E402
import agent_project_search as search  # noqa: E402
import agent_project_types as types  # noqa: E402
from support import native_probe_transport  # noqa: E402


def _load_project_discover_cli():
    spec = importlib.util.spec_from_file_location("project_discover_b10", ROOT / "scripts" / "project-discover.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


discover_cli = _load_project_discover_cli()


class ProjectDiscoverPolicyNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_cli_roots_exact_order_and_fallback(self) -> None:
        raw = ["", ".", "//host/./한글/", "///host/한글", "a//../b", "a/../b", "~"]
        argv = ["--request", "private", "--include-default-search-roots", "--no-default-search-roots"]
        for root in raw:
            argv.extend(["--search-root", root])
        args = discover_cli.build_parser().parse_args(argv)
        roots = [".", "//host/한글", "/host/한글", "a/../b", "~"]
        exact = {"roots": roots, "include_defaults": False}
        for reply in (exact, None, FileNotFoundError(), dict(exact, extra=True),
                      dict(exact, roots=roots[::-1]), dict(exact, roots=["/"]),
                      dict(exact, include_defaults=0), dict(exact, include_defaults=True)):
            with mock.patch.object(types.NativeProbe, "request", side_effect=[reply]) as probe:
                result = discover_cli._cli_roots(args)
            probe.assert_called_once_with("--completion-probe", "project-discover-cli-roots",
                                          {"roots": raw, "include": True, "exclude": True})
            self.assertEqual(exact, result)
            self.assertIs(False, result["include_defaults"])
            if reply is exact:
                self.assertIs(result, exact)

    def test_empty_roots_skip_probe_and_keep_opt_in(self) -> None:
        args = discover_cli.build_parser().parse_args(["--request", "x", "--include-default-search-roots"])
        with mock.patch.object(types.NativeProbe, "request") as probe:
            self.assertEqual({"roots": [], "include_defaults": True}, discover_cli._cli_roots(args))
            probe.assert_not_called()

    def test_new_project_discover_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "UNRELATED": "drop"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "project-discover-cli-options",
                "project-discover-cli-roots",
                "project-discover-normalize-registry",
                "project-discover-match-name",
                "project-discover-rank-candidates",
                "project-discover-format-output",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_cli_options_exact_projection_and_declines(self):
        roots = ["", "///a", "~/../b", "/a"]
        args = discover_cli.build_parser().parse_args([
            "--request", "private", "--cwd=//host/./dir/", "--registry=",
            "--include-default-search-roots", "--no-default-search-roots",
            *["--search-root=" + root for root in roots],
        ])
        expected = {"cwd": "//host/dir", "registry": None,
                    "search_roots": [".", "/a", "~/../b", "/a"], "include_default_search_roots": False}
        with mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=expected) as probe:
            self.assertIs(discover_cli._discovery_options(args), expected)
            probe.assert_called_once_with("--completion-probe", "project-discover-cli-options", {
                "cwd": "//host/./dir/", "registry": "", "search_roots": roots,
                "include_default_search_roots": True, "no_default_search_roots": True,
            })
            for bad in (None, [], {}, dict(expected, extra=True), dict(expected, cwd="/host/dir"),
                        dict(expected, registry="/evil"), dict(expected, search_roots=["/a"]),
                        dict(expected, include_default_search_roots=0),
                        dict(expected, include_default_search_roots=True)):
                with self.subTest(reply=bad):
                    probe.return_value = bad
                    actual = discover_cli._discovery_options(args)
                    self.assertEqual(actual, expected)
                    self.assertIs(actual["include_default_search_roots"], False)

    def test_cli_without_binary_preserves_discovery_arguments(self):
        with mock.patch.object(Path, "is_file", return_value=False), \
                mock.patch.object(discovery, "discover_projects") as discover, \
                mock.patch.object(discover_cli, "_format_cli_output", return_value=("ok", 0)), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(discover_cli.main([
                "--request=x", "--cwd=", "--registry=./한글", "--search-root=a/../b",
                "--include-default-search-roots", "--max-depth=-1",
            ]), 0)
            discover.assert_called_once_with("x", Path("."), registry_path=Path("한글"),
                search_roots=[Path("a/../b")], max_depth=-1, include_default_search_roots=True)

    def test_normalize_registry_dispatches_native_and_blocks_forged_shape(self) -> None:
        reg_file = self.root / "projects.json"
        raw = [{"root": str(self.root), "aliases": ["alpha"]}]
        reg_file.write_text(json.dumps(raw), encoding="utf-8")
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return {
                "registry": {"projects": raw, "search_roots": [], "workspace_groups": []},
                "search_root_strings": [],
                "project_roots": [str(self.root)],
            }

        with mock.patch.object(search.NativeProbe, "request", side_effect=fake_probe):
            loaded = search.load_registry(reg_file)
        self.assertEqual(raw, loaded["projects"])
        self.assertEqual([("--completion-probe", "project-discover-normalize-registry")], [c[:2] for c in calls])

        # Forged registry dropping projects or injecting search_roots falls back cleanly.
        forged = {
            "registry": {"projects": [], "search_roots": ["/evil"], "workspace_groups": []},
            "search_root_strings": ["/evil"],
            "project_roots": [],
        }
        with mock.patch.object(search.NativeProbe, "request", return_value=forged):
            loaded_fallback = search.load_registry(reg_file)
        self.assertEqual(raw, loaded_fallback["projects"])
        self.assertEqual([], loaded_fallback["search_roots"])

    def test_match_name_slug_and_path_tokens_dispatch_and_enforce_invariants(self) -> None:
        project_dir = self.root / "한글😀"
        project_dir.mkdir()
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            kind = payload["kind"]
            if kind == "name_match":
                return {"matched": True}
            if kind == "has_slug":
                return {"has_slug": True}
            return {"tokens": [str(project_dir)]}

        with mock.patch.object(search.NativeProbe, "request", side_effect=fake_probe):
            self.assertTrue(search.native_request_name_matches("한글😀", "한글😀 수정"))
            # Generic names must NEVER return True when allow_generic=False even if native would say True.
            self.assertFalse(search.native_request_name_matches("web", "web", allow_generic=False))
            self.assertTrue(search.request_has_explicit_project_slug("work on moru-core"))
            self.assertEqual([project_dir], search.explicit_request_paths(f"edit {project_dir}", self.root))
        self.assertEqual([("--completion-probe", "project-discover-match-name")] * 3, [c[:2] for c in calls])

        # Forged token (".." or non-path) is rejected and falls back cleanly.
        for bad in ({"tokens": [".."]}, {"tokens": ["plain"]}, None):
            with self.subTest(bad=bad), mock.patch.object(search.NativeProbe, "request", return_value=bad):
                self.assertEqual([project_dir], search.explicit_request_paths(f'edit "{project_dir}"', self.root))

    def test_rank_candidates_dispatches_native_and_blocks_forged_selection(self) -> None:
        p1, p2 = self.root / "alpha", self.root / "beta"
        c1 = types.ProjectCandidate(path=p1, confidence=100, reasons=["search"], instruction_files=["AGENTS.md"])
        c2 = types.ProjectCandidate(path=p2, confidence=95, reasons=["cwd"])
        candidates = {p1: c1, p2: c2}
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return {
                "status": "ambiguous",
                "selected_project": None,
                "candidates": [c1.to_dict(), c2.to_dict()],
            }

        with mock.patch.object(discovery.NativeProbe, "request", side_effect=fake_probe):
            res = discovery._rank_candidates(candidates, "continue")
        self.assertEqual("ambiguous", res.status)
        self.assertEqual([("--completion-probe", "project-discover-rank-candidates")], [c[:2] for c in calls])

        # Forged selection when margin < 20 must fail closed to Python reference.
        forged_select = {
            "status": "selected",
            "selected_project": c1.to_dict(),
            "candidates": [c1.to_dict(), c2.to_dict()],
        }
        with mock.patch.object(discovery.NativeProbe, "request", return_value=forged_select):
            res_fb = discovery._rank_candidates(candidates, "continue")
        self.assertEqual("ambiguous", res_fb.status)
        self.assertIsNone(res_fb.selected)

    def test_format_output_and_cli_dispatch_native_with_forged_rejection(self) -> None:
        proj = self.root / "한글😀"
        proj.mkdir()
        (proj / "AGENTS.md").write_text("# rules\n", encoding="utf-8")
        cand = types.ProjectCandidate(path=proj, confidence=120, reasons=["registry"], instruction_files=["AGENTS.md"])
        result = types.DiscoveryResult(status="selected", selected=cand, candidates=[cand])
        expected_json = json.dumps(result.to_dict(), indent=2, sort_keys=True)
        expected_text = f"status: selected\nproject: {proj}\ninstruction_files:\n- AGENTS.md"
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return {
                "output": expected_json if payload["format"] == "json" else expected_text,
                "exit_code": 0,
            }

        with mock.patch.object(types.NativeProbe, "request", side_effect=fake_probe):
            self.assertEqual(expected_text, types.format_discovery_text(result))
            out_json, code_json = discover_cli._format_cli_output(result, "json", types.format_discovery_text)
            self.assertEqual((expected_json, 0), (out_json, code_json))
        self.assertEqual([("--completion-probe", "project-discover-format-output")] * 2, [c[:2] for c in calls])

        # Forged exit code or tampered JSON output falls back cleanly.
        for forged in (
            {"output": expected_json, "exit_code": 3},
            {"output": json.dumps({"status": "not_found", "selected_project": None, "candidates": []}), "exit_code": 0},
            None,
        ):
            with self.subTest(forged=forged), mock.patch.object(types.NativeProbe, "request", return_value=forged):
                out, code = discover_cli._format_cli_output(result, "json", types.format_discovery_text)
                self.assertEqual((expected_json, 0), (out, code))

        # End-to-end project-discover.py CLI fallback emits sorted ASCII-escaped JSON and exit 0.
        buf = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}),
            mock.patch.object(types.NativeProbe, "request", return_value=None),
            redirect_stdout(buf),
        ):
            rc = discover_cli.main(["--request", "한글😀", "--cwd", str(proj), "--format", "json"])
        self.assertEqual(0, rc)
        self.assertIn("\\ud55c\\uae00\\ud83d\\ude00", buf.getvalue())
        self.assertEqual(str(proj), json.loads(buf.getvalue())["selected_project"]["path"])


if __name__ == "__main__":
    unittest.main()
