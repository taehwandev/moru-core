"""Focused parity, security negative-control, and fallback tests for figma-handoff native policy probes."""
from __future__ import annotations

import sys
import os
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
FIGMA = SCRIPTS / "figma-handoff"
for folder in (str(SCRIPTS), str(FIGMA)):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import figma_api  # noqa: E402
import figma_cli  # noqa: E402
import figma_render  # noqa: E402
import figma_bundle_output  # noqa: E402
import figma_cli_arguments  # noqa: E402
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS  # noqa: E402


class FigmaHandoffPolicyNativeTests(unittest.TestCase):
    def test_fallback_ancestors_are_first_valid_per_format(self):
        from support.native_probe_transport import _process_environment
        op = "figma-fallback-assets"
        with mock.patch.dict(os.environ, {"HOME": "/fixture", "FIGMA_TOKEN": "fixture"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        rows = [(key, kind, {"name": "private"}) for key, kind in (
            ("a", "svg"), ("b", "png"), ("a", "svg"), ("a", "png"), ("b", "png"))]
        flags = [False, True, True, True, True]
        expected = [1, 2, 3]
        with (mock.patch.object(NativeProbe, "available", return_value=False),
              mock.patch.object(NativeProbe, "request") as probe):
            self.assertEqual(figma_render._fallback_indices(rows, flags), expected)
            probe.assert_not_called()
        for reply in (None, OSError(), {"indices": expected}, {"indices": [True, 2, 3]},
                      {"indices": [0, 1, 3]}, {"indices": [2, 3, 4]}, {"indices": expected, "extra": 1}):
            with (mock.patch.object(NativeProbe, "available", return_value=True),
                  mock.patch.object(NativeProbe, "request", side_effect=[reply]) as probe):
                result = figma_render._fallback_indices(rows, flags)
                self.assertEqual(result, expected)
                self.assertIs(type(result[0]), int)
                self.assertEqual(result is expected, isinstance(reply, dict) and len(reply) == 1
                                 and reply["indices"] is expected)
                probe.assert_called_once_with("--completion-probe", op, {"rows": [
                    [0, False, False], [1, True, True], [0, False, True], [0, True, True], [1, True, True]]})

    def test_asset_environment(self):
        from support.native_probe_transport import _process_environment
        with mock.patch.dict(os.environ, {"HOME": "/fixture", "FIGMA_TOKEN": "fixture"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", "figma-asset-bindings"),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})

    def test_asset_binding_exact_dispatch_and_fallback(self):
        rows = [{"id": key} for key in ("a", "missing", "a", "b")]
        paths = {"b": "b.png", "unused": "other", "a": "a.png"}
        expected = [[0, 2], [2, 2], [3, 0]]
        with mock.patch.object(NativeProbe, "available", return_value=False):
            self.assertEqual(figma_cli._asset_bindings(rows, paths), expected)
        for reply in (None, {"bindings": expected}, {"bindings": [[1, 0]]},
                      {"bindings": [[False, 2], [2, 2], [3, 0]]}, {"bindings": expected, "extra": True}):
            with (self.subTest(reply=reply), mock.patch.object(NativeProbe, "available", return_value=True),
                  mock.patch.object(NativeProbe, "request", return_value=reply) as req):
                result = figma_cli._asset_bindings(rows, paths)
                self.assertEqual(result, expected)
                self.assertIs(type(result[0][0]), int)
                req.assert_called_once_with("--completion-probe", "figma-asset-bindings",
                                            {"candidates": [0, 1, 0, 2], "exports": [2, 3, 0]})

    def test_render_rejects_forged_asset_destination(self):
        output = mock.Mock(root=mock.MagicMock())
        output.portable_paths.return_value = {"a": "assets/a.png"}
        rows = [{"id": "missing"}, {"id": "a"}]
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value={"bindings": [[0, 0]]})):
            figma_cli._render_assets(mock.Mock(), mock.Mock(export_assets=True), "file",
                                     {"assetCandidates": rows}, output, Path("raw"), [])
        self.assertEqual(rows, [{"id": "missing"}, {"id": "a", "assetPath": "assets/a.png"}])

    def test_isolated_completion_operations_register_figma_handoff_policy_ops(self) -> None:
        expected = {
            "figma-cli-validate-args",
            "figma-api-url-guard",
            "figma-api-download-guard",
            "figma-bundle-output-policy",
        }
        self.assertTrue(expected.issubset(_ISOLATED_COMPLETION_OPERATIONS))

    def test_cli_validate_args_enforces_bounds_token_gate_and_rejects_forgeries(self) -> None:
        base = {
            "scale": 2.0, "timeout": 60, "max_flow_depth": 4, "max_assets": None,
            "format": "png", "token_env": "FIGMA_TOKEN", "dry_run": True, "has_token": False,
        }
        cases = [
            (base, True, None),
            ({**base, "dry_run": False, "has_token": False}, False, "Set FIGMA_TOKEN before running this command."),
            ({**base, "scale": 5.0}, False, "--scale must be between 0.01 and 4.0."),
            ({**base, "timeout": 0}, False, "--timeout must be greater than zero."),
            ({**base, "max_flow_depth": -1}, False, "--max-flow-depth must not be negative."),
            ({**base, "max_assets": -2}, False, "--max-assets must not be negative."),
            ({**base, "token_env": "BAD=NAME"}, False, "--token-env must name an environment variable."),
        ]
        for payload, valid, err in cases:
            with self.subTest(err=err):
                expected = figma_cli_arguments._validate_cli_args_policy_python(payload)
                self.assertEqual((expected["valid"], expected["error"]), (valid, err))
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", return_value={"valid": not valid}) as req):
                    self.assertEqual(figma_cli_arguments._validate_cli_args_policy(payload), expected)
                req.assert_called_once_with("--completion-probe", "figma-cli-validate-args", payload)

    def test_api_url_and_download_guards_enforce_ssrf_mime_limits_and_fallback(self) -> None:
        url_cases = [
            ("api_origin", "https://api.figma.com/v1/files/ABC", True, False),
            ("api_origin", "https://attacker.example/v1/files/ABC", False, False),
            ("public_asset", "https://cdn.example/a.svg", True, True),
            ("public_asset", "http://cdn.example/a.svg", False, False),
            ("public_asset", "https://localhost/a.svg", False, False),
            ("public_asset", "https://169.254.169.254/a.svg", False, False),
            ("public_asset", "https://[::ffff:127.0.0.1]/a.svg", False, False),
        ]
        for mode, url, allowed, dns in url_cases:
            with self.subTest(mode=mode, url=url):
                expected = figma_api._api_url_guard_policy_python(mode, url)
                self.assertEqual((expected["allowed"], expected["needs_dns_check"]), (allowed, dns))
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", return_value={"allowed": not allowed}) as req):
                    self.assertEqual(figma_api._api_url_guard_policy(mode, url), expected)
                req.assert_called_once_with("--completion-probe", "figma-api-url-guard", {"mode": mode, "url": url})

        dl_cases = [
            ({"expected_format": "jpeg", "content_length": "100", "content_type": "image/jpeg; charset=binary",
              "max_download_bytes": 1000}, True, "jpg"),
            ({"expected_format": "bmp", "content_length": None, "content_type": None,
              "max_download_bytes": 1000}, False, None),
            ({"expected_format": "png", "content_length": "2000", "content_type": "image/png",
              "max_download_bytes": 1000}, False, "png"),
            ({"expected_format": "png", "content_length": "10", "content_type": "text/html",
              "max_download_bytes": 1000}, False, "png"),
        ]
        for payload, valid, norm_fmt in dl_cases:
            with self.subTest(fmt=payload["expected_format"], ct=payload["content_type"]):
                expected = figma_api._download_guard_policy_python(payload)
                self.assertEqual((expected["valid"], expected["normalized_format"]), (valid, norm_fmt))
                with (mock.patch.object(NativeProbe, "available", return_value=True),
                      mock.patch.object(NativeProbe, "request", return_value=None) as req):
                    self.assertEqual(figma_api._download_guard_policy(payload), expected)
                req.assert_called_once_with("--completion-probe", "figma-api-download-guard", payload)

    def test_bundle_output_policy_blocks_escape_and_projects_report_lines(self) -> None:
        ok_payload = {"bundle_root": "/tmp/bundle", "entries": [["1:2", "/tmp/bundle/frames/1-2.png"]]}
        ok = figma_bundle_output._bundle_output_policy("portable_paths", ok_payload, native=False)
        self.assertEqual(ok, {"valid": True, "paths": {"1:2": "frames/1-2.png"}, "error": None})

        esc_payload = {"bundle_root": "/tmp/bundle", "entries": [["1:2", "/tmp/bundle2/evil.png"]]}
        expected_esc = figma_bundle_output._bundle_output_policy_python("portable_paths", esc_payload)
        self.assertFalse(expected_esc["valid"])
        with (mock.patch.object(NativeProbe, "available", return_value=True),
              mock.patch.object(NativeProbe, "request", return_value={"valid": True, "paths": {}}) as req):
            self.assertEqual(figma_bundle_output._bundle_output_policy("portable_paths", esc_payload), expected_esc)
        req.assert_called_once_with("--completion-probe", "figma-bundle-output-policy",
                                    {"mode": "portable_paths", **esc_payload})

        report_payload = {"root": "/tmp/bundle", "image_count": 2, "asset_count": 1,
                          "warning_count": 3, "problem_count": 1}
        report = figma_bundle_output._bundle_output_policy("report_lines", report_payload, native=False)
        self.assertEqual(report["stderr_lines"], ["WARNING: design-summary.json failed 1 schema check(s)."])
        self.assertEqual(len(report["stdout_lines"]), 6)


if __name__ == "__main__":
    unittest.main()
