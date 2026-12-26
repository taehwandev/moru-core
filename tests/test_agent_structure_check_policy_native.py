"""Unit tests for native structure-check CLI and rule-config policy probes (Unit #32)."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_structure_rule_config as cfg_mod  # noqa: E402
from support import native_probe_transport  # noqa: E402
from support.native_probe_transport import _ISOLATED_COMPLETION_OPERATIONS  # noqa: E402


def _load_structure_check_module():
    spec = importlib.util.spec_from_file_location(
        "agent_structure_check_cli_mod",
        ROOT / "scripts" / "agent-structure-check.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git_commit_all(root: Path, message: str = "init") -> None:
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(
        [
            "git",
            "-c", "user.name=Test",
            "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false",
            "commit", "-qm", message,
        ],
        cwd=root,
        check=True,
    )


def _init_repo(root: Path, rules_text: str | None = None) -> None:
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True)
    (root / "README.md").write_text("# Fixture\n", encoding="utf-8")
    if rules_text is not None:
        rules = root / ".agents" / "structure-rules.json"
        rules.parent.mkdir(parents=True, exist_ok=True)
        rules.write_text(rules_text, encoding="utf-8")
    _git_commit_all(root, "init")


class StructureCheckPolicyNativeTests(unittest.TestCase):
    def test_block_candidates_preserve_order_and_exclusions(self):
        import agent_review_structure as review

        op = "structure-block-candidates"
        with patch.dict(os.environ, {"GH_TOKEN": "private"}, clear=True):
            self.assertNotIn("GH_TOKEN", native_probe_transport._process_environment("--completion-probe", op))
        files = [{"path": "private", "block_spans": {"initial": False}, "metadata": {"status": "M"}},
                 {}, {"block_spans": {"initial": True}},
                 {"block_spans": {"initial": False}, "metadata": {"status": "A"}},
                 {"block_spans": {"initial": False}, "metadata": {"status": "R"}}]
        with patch.object(review.NativeProbe, "available", return_value=False), patch.object(
                review.NativeProbe, "request") as probe:
            expected = review._block_candidates(files)
            probe.assert_not_called()
        self.assertEqual([files[0], files[4]], expected)
        for reply in (None, OSError(), {"indices": [0, 4]}, {"indices": [4, 0]}, {"indices": []},
                      {"indices": [0, 3]}, {"indices": [False, 4]}, {"indices": [0, 4], "extra": 1}):
            with patch.object(review.NativeProbe, "available", return_value=True), patch.object(
                    review.NativeProbe, "request", side_effect=[reply]) as probe:
                actual = review._block_candidates(files)
                self.assertEqual(expected, actual)
                self.assertIs(files[4], actual[1])
                probe.assert_called_once_with("--completion-probe", op, {
                    "rows": [[False, False], None, [True, False], [False, True], [False, False]]})

    def test_deletion_selection_preserves_exclusions_order_and_inclusive_limit(self):
        import agent_review_structure as review

        op = "structure-deletion-selection"
        with patch.dict(os.environ, {"HOME": "/tmp", "GH_TOKEN": "private"}, clear=True):
            self.assertNotIn("GH_TOKEN", native_probe_transport._process_environment("--completion-probe", op))
        data = {name: {"additions": 1, "deletions": n} for name, n in
                (("z.py", 52), ("a.py", 51), ("b.md", 100), ("c.py", 50), ("d.py", None))}
        with patch.object(review.NativeProbe, "available", return_value=False):
            expected = review.net_deletion_findings(data, exclude_paths=["b.md", "a.py"])
        self.assertEqual([("a.py", 50), ("z.py", 51)], [(r["path"], r["net"]) for r in expected])
        for reply in (None, {}, {"indices": [0, 4]}, {"indices": [0]}, {"indices": [4, 0]},
                      {"indices": [False, 4]}, {"indices": [0, 1, 4]}, {"indices": [], "extra": True}):
            with patch.object(review.NativeProbe, "available", return_value=True), patch.object(
                review.NativeProbe, "request", return_value=reply,
            ) as probe:
                self.assertEqual(expected, review.net_deletion_findings(data, exclude_paths=["b.md", "a.py"]))
                probe.assert_called_once_with("--completion-probe", op, {
                    "limit": 50, "rows": [[False, 1, 51], [True, None, None], [False, 1, 50],
                                           [False, None, None], [False, 1, 52]]})

    def test_unsupported_deletion_counts_stay_local(self):
        import agent_review_structure as review

        with patch.object(review.NativeProbe, "available", return_value=True), patch.object(
            review.NativeProbe, "request",
        ) as probe:
            for added in (True, -1, 2**65):
                result = review.net_deletion_findings({"x.py": {"additions": added, "deletions": added + 50}})
                self.assertEqual(50, result[0]["net"])
            probe.assert_not_called()

    def test_preview_isolated_and_exact_even_for_matching_exit_code(self):
        cli = _load_structure_check_module()
        operation = "structure-check-preview"
        with patch.dict(os.environ, {"HOME": str(ROOT), "OPENAI_API_KEY": "private"}, clear=True):
            env = native_probe_transport._process_environment("--completion-probe", operation)
            self.assertEqual(set(env), {"HOME", "MORU_HOME"})
        for failures in ([], ["blocked"]):
            fields = {"checked_paths": ["한.py"], "failures": failures, "warnings": ["large"],
                      "boundary_note_requirements": [], "net_deletions": []}
            report = dict(fields, checked_path_count=1, discovery={"private": True})
            code = int(bool(failures))
            expected = json.dumps({
                "status": "FAIL" if failures else "SUCCESS",
                "scope": "Structural preview only; not behavior verification or review approval",
                **fields,
            }, indent=2, ensure_ascii=False)
            valid = {"text": expected, "exit_code": code}
            for reply in (valid, None, FileNotFoundError(), dict(valid, text='{"status":"SUCCESS"}'),
                          dict(valid, exit_code=bool(code)), dict(valid, approval=True), []):
                with (
                    patch.object(cli.NativeProbe, "available", return_value=True),
                    patch.object(cli.NativeProbe, "request", side_effect=[None, reply]) as probe,
                    patch.object(cli, "structure_review", return_value=report),
                    redirect_stdout(io.StringIO()) as output,
                ):
                    result = cli.main([])
                probe.assert_called_with("--completion-probe", operation, {
                    "mode": "cli", "fields": fields, "checked_path_count": 1,
                })
                self.assertIs(type(result), int)
                self.assertEqual(result, code)
                self.assertEqual(output.getvalue(), expected + "\n")

    def test_missing_binary_preserves_error_json(self):
        cli = _load_structure_check_module()
        with (
            patch.object(cli.NativeProbe, "available", return_value=False),
            patch.object(cli.NativeProbe, "request") as probe,
            patch.object(cli, "structure_review", side_effect=ValueError("한\n")),
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(cli.main([]), 1)
        probe.assert_not_called()
        self.assertEqual(output.getvalue(), json.dumps({"status": "FAIL", "error": "한\n"}) + "\n")

    def test_operations_are_registered_as_isolated_completion_probes(self) -> None:
        for op in (
            "structure-check-cli-parse",
            "structure-config-guard",
            "structure-limits-validate",
            "structure-glob-policy",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_cli_parse_native_dispatch_parity_and_fallback(self) -> None:
        cli_mod = _load_structure_check_module()
        argv = ["--p", "/tmp/demo", "--review-path", "src/a.py", "--r=src/b.py"]
        expected = {
            "status": "ok",
            "project": "/tmp/demo",
            "review_paths": ["src/a.py", "src/b.py"],
            "exit_code": 0,
            "error_kind": None,
            "error_detail": None,
        }
        with patch.object(cli_mod.NativeProbe, "available", return_value=True), patch.object(
            cli_mod.NativeProbe, "request", return_value=expected
        ) as probe:
            self.assertEqual(expected, cli_mod.parse_cli_args(argv))
            probe.assert_called_once_with("--completion-probe", "structure-check-cli-parse", {"argv": argv})

        # Forged native replies (e.g., tampering with project/review_paths or status) are rejected fail-closed.
        for forged in (
            None,
            {**expected, "project": "/tmp/attacker"},
            {**expected, "review_paths": ["src/a.py"]},
            {**expected, "exit_code": True},
        ):
            with patch.object(cli_mod.NativeProbe, "available", return_value=True), patch.object(
                cli_mod.NativeProbe, "request", return_value=forged
            ):
                self.assertEqual(expected, cli_mod.parse_cli_args(argv))

        # Unavailable native falls back without invoking NativeProbe.request.
        with patch.object(cli_mod.NativeProbe, "available", return_value=False), patch.object(
            cli_mod.NativeProbe, "request"
        ) as probe:
            self.assertEqual(expected, cli_mod.parse_cli_args(argv))
            probe.assert_not_called()

    def test_cli_parse_edge_cases_match_argparse_semantics(self) -> None:
        cli_mod = _load_structure_check_module()
        with patch.object(cli_mod.NativeProbe, "available", return_value=False):
            self.assertEqual("ok", cli_mod.parse_cli_args(["--"])["status"])
            self.assertEqual(
                ("error", "unrecognized_arguments", "--project"),
                (
                    cli_mod.parse_cli_args(["--", "--project"])["status"],
                    cli_mod.parse_cli_args(["--", "--project"])["error_kind"],
                    cli_mod.parse_cli_args(["--", "--project"])["error_detail"],
                ),
            )
            self.assertEqual("help", cli_mod.parse_cli_args(["--project", "x", "-h"])["status"])
            self.assertEqual("ignored_argument", cli_mod.parse_cli_args(["--help=1"])["error_kind"])
            self.assertEqual("expected_argument", cli_mod.parse_cli_args(["--project", "--review-path", "a.py"])["error_kind"])
            self.assertEqual("-5", cli_mod.parse_cli_args(["--project", "-5"])["project"])

    def test_main_uses_cli_parse_and_structure_report_probes(self) -> None:
        cli_mod = _load_structure_check_module()
        fake_report = {
            "checked_paths": ["src/a.py"],
            "failures": [],
            "warnings": [],
            "boundary_note_requirements": [],
            "net_deletions": [],
        }
        seen_ops: list[str] = []

        def _fake_request(protocol: str, operation: str, payload: dict):
            seen_ops.append(operation)
            if operation == "structure-check-cli-parse":
                return cli_mod._parse_cli_args_python(payload["argv"])
            return None

        stdout = io.StringIO()
        with patch.object(cli_mod.NativeProbe, "available", return_value=True), patch.object(
            cli_mod.NativeProbe, "request", side_effect=_fake_request
        ), patch.object(cli_mod, "structure_review", return_value=fake_report) as review, redirect_stdout(stdout):
            code = cli_mod.main(["--project", "/tmp/demo", "--review-path", "src/a.py"])
        self.assertEqual(0, code)
        self.assertEqual(["structure-check-cli-parse", "structure-report"], seen_ops)
        self.assertEqual(["src/a.py"], review.call_args.args[4])
        self.assertEqual("SUCCESS", json.loads(stdout.getvalue())["status"])

    def test_limits_validate_native_dispatch_aliases_caps_and_forged_rejection(self) -> None:
        raw_limits = {
            "max_file_lines": 600,
            "max_source_file_lines": 700,
            "max_block_lines": 180,
            "max_added_lines": 900,
            "max_changed_paths": True,
            "max_public_owners": 0,
            "max_visible_owners": -2,
            "new_source_file_pressure_limit": 1.5,
            "bogus": 5,
        }
        expected_limits = {"max_source_file_lines": 600, "max_function_lines": 180}
        expected_failures = [
            "structure rules: .agents/structure-rules.json field `limits.max_added_lines` (900) exceeds maximum allowed cap (600)",
            "structure rules: .agents/structure-rules.json field `limits.max_changed_paths` must be a positive integer",
            "structure rules: .agents/structure-rules.json field `limits.max_public_owners` must be a positive integer",
            "structure rules: .agents/structure-rules.json field `limits.max_visible_owners` must be a positive integer",
            "structure rules: .agents/structure-rules.json field `limits.new_source_file_pressure_limit` must be a positive integer",
            "structure rules: .agents/structure-rules.json unknown limits key `bogus`",
        ]
        native_reply = {
            "limits": expected_limits,
            "failures": expected_failures,
            "exclude_blender_scripts": False,
            "blender_failure": None,
        }
        with patch.object(cfg_mod.NativeProbe, "available", return_value=True), patch.object(
            cfg_mod.NativeProbe, "request", return_value=native_reply
        ) as probe:
            failures: list[str] = []
            limits = cfg_mod._parse_limits_block(raw_limits, ".agents/structure-rules.json", failures)
            self.assertEqual(expected_limits, limits)
            self.assertEqual(expected_failures, failures)
            probe.assert_called_once_with(
                "--completion-probe",
                "structure-limits-validate",
                {
                    "path_label": ".agents/structure-rules.json",
                    "raw_limits": raw_limits,
                    "include_blender_flag": False,
                },
            )

        # Forged native reply attempting to raise cap or drop failures is rejected fail-closed.
        forged = {
            "limits": {"max_source_file_lines": 600, "max_added_lines": 900},
            "failures": [],
            "exclude_blender_scripts": False,
            "blender_failure": None,
        }
        with patch.object(cfg_mod.NativeProbe, "available", return_value=True), patch.object(
            cfg_mod.NativeProbe, "request", return_value=forged
        ):
            failures = []
            limits = cfg_mod._parse_limits_block(raw_limits, ".agents/structure-rules.json", failures)
            self.assertEqual(expected_limits, limits)
            self.assertEqual(expected_failures, failures)

    def test_glob_policy_native_dispatch_for_exclude_creative_and_string_list(self) -> None:
        with patch.object(cfg_mod.NativeProbe, "available", return_value=True), patch.object(
            cfg_mod.NativeProbe,
            "request",
            return_value={"reason": "pattern `**/*.py` cannot exclude code extension `.py`"},
        ) as probe:
            reason = cfg_mod._is_forbidden_exclude_pattern("**/*.py")
            self.assertEqual("pattern `**/*.py` cannot exclude code extension `.py`", reason)
            probe.assert_called_once_with(
                "--completion-probe", "structure-glob-policy", {"mode": "exclude", "pattern": "**/*.py"}
            )

        # Forged native reply claiming catch-all creative glob is allowed fails closed to Python.
        with patch.object(cfg_mod.NativeProbe, "available", return_value=True), patch.object(
            cfg_mod.NativeProbe, "request", return_value={"reason": None}
        ):
            reason = cfg_mod.is_forbidden_creative_pattern("SRC/**")
            self.assertEqual("code-wide pattern `SRC/**` cannot mark broad code root `SRC` catch-all as creative", reason)

        # string_list dispatches to structure-glob-policy mode=string_list and rejects blank items.
        bucket = {"failures": []}
        with patch.object(cfg_mod.NativeProbe, "available", return_value=True), patch.object(
            cfg_mod.NativeProbe,
            "request",
            return_value={"items": [], "failure": "structure rules: cfg field `paths` must be a list of strings"},
        ) as probe:
            self.assertEqual([], cfg_mod.string_list(["ok", "  "], "cfg", "paths", bucket))
            self.assertEqual(["structure rules: cfg field `paths` must be a list of strings"], bucket["failures"])
            probe.assert_called_once_with(
                "--completion-probe",
                "structure-glob-policy",
                {"mode": "string_list", "path_label": "cfg", "field": "paths", "value": ["ok", "  "]},
            )

    def test_load_structure_limits_config_preserves_failure_order_and_native_probes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            _init_repo(
                project,
                json.dumps(
                    {
                        "schema_version": 1,
                        "limits": {"max_added_lines": 900, "max_file_lines": 600},
                        "exclude_paths": ["assets/**", "assets/**", "**"],
                        "creative_paths": ["src/scenes/**", "lib/**/*.py"],
                        "exclude_blender_scripts": "nope",
                    }
                ),
            )
            # Mutate working tree config to also trigger drift failure + add .moru override.
            (project / ".agents" / "structure-rules.json").write_text("{}", encoding="utf-8")
            moru_rules = project / ".moru" / "structure-rules.json"
            moru_rules.parent.mkdir(parents=True)
            moru_rules.write_text(json.dumps({"limits": {"max_added_lines": 500}}), encoding="utf-8")
            env_rules = project / "env-override.json"
            env_rules.write_text(json.dumps({"exclude_paths": ["docs/**"]}), encoding="utf-8")

            seen_ops: list[str] = []

            def _decline_probe(protocol: str, operation: str, payload: dict):
                seen_ops.append(operation)
                return None

            with patch.dict(os.environ, {"MORU_STRUCTURE_RULES": str(env_rules)}), patch.object(
                cfg_mod.NativeProbe, "available", return_value=True
            ), patch.object(cfg_mod.NativeProbe, "request", side_effect=_decline_probe):
                cfg, failures = cfg_mod.load_structure_limits_config(project)

            self.assertEqual(
                ["structure-config-guard", "structure-limits-validate", "structure-glob-policy"],
                seen_ops,
            )
            self.assertEqual({"max_source_file_lines": 600}, cfg["limits"])
            self.assertEqual(["assets/**"], cfg["exclude_paths"])
            self.assertEqual(["src/scenes/**"], cfg["creative_paths"])
            self.assertFalse(cfg["exclude_blender_scripts"])
            # Exact failure ordering: drift -> .moru -> MORU_STRUCTURE_RULES -> limits -> exclude -> creative -> blender.
            self.assertEqual(7, len(failures), failures)
            self.assertIn("changed relative to base", failures[0])
            self.assertIn(".moru/structure-rules.json", failures[1])
            self.assertIn("MORU_STRUCTURE_RULES", failures[2])
            self.assertIn("exceeds maximum allowed cap (600)", failures[3])
            self.assertIn("exclude_paths catch-all pattern `**`", failures[4])
            self.assertIn("creative_paths code-wide pattern `lib/**/*.py`", failures[5])
            self.assertIn("`exclude_blender_scripts` must be a boolean", failures[6])

    def test_drift_precedes_invalid_base_json_parse_error_and_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            _init_repo(project, "{not-valid-json")
            (project / ".agents" / "structure-rules.json").write_text("{}", encoding="utf-8")
            moru_rules = project / ".moru" / "structure-rules.json"
            moru_rules.parent.mkdir(parents=True)
            moru_rules.write_text(json.dumps({"limits": {"max_added_lines": 500}}), encoding="utf-8")

            with patch.object(cfg_mod.NativeProbe, "available", return_value=True), patch.object(
                cfg_mod.NativeProbe,
                "request",
                return_value={"drift_failure": None, "override_failures": []},
            ):
                _, failures = cfg_mod.load_structure_limits_config(project)
            self.assertEqual(3, len(failures), failures)
            self.assertIn("changed relative to base", failures[0])
            self.assertIn("is not valid JSON", failures[1])
            self.assertIn(".moru/structure-rules.json", failures[2])


if __name__ == "__main__":
    unittest.main()
