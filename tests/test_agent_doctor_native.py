"""Unit tests for Unit #11 doctor native dispatch, parity, and fail-closed fallback."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import agent_doctor as doctor  # noqa: E402
from support import native_probe_transport, project_type_detection  # noqa: E402


_EMPTY_MARKERS = dict.fromkeys(
    ("swift", "gradle", "rust", "go", "python_packaged", "python_scripts"), False,
)
_EMPTY_STACK_MARKERS = dict.fromkeys(("swift", "node", "gradle", "rust", "go", "python"), False)


def _reference_cli_args(payload: dict) -> dict | None:
    if set(payload) != {"argv", "cwd"}:
        return None
    cwd = payload["cwd"]
    argv = payload["argv"]
    if type(cwd) is not str or not cwd or type(argv) is not list or len(argv) > 64:
        return None
    if any(type(token) is not str for token in argv):
        return None
    project, output_format, idx = cwd, "markdown", 0
    while idx < len(argv):
        token = argv[idx]
        if token == "--project":
            if idx + 1 >= len(argv) or argv[idx + 1].startswith("-"):
                return None
            project = argv[idx + 1]
            idx += 2
        elif token.startswith("--project="):
            project = token[len("--project="):]
            idx += 1
        elif token == "--format":
            if idx + 1 >= len(argv) or argv[idx + 1] not in ("markdown", "json"):
                return None
            output_format = argv[idx + 1]
            idx += 2
        elif token.startswith("--format="):
            value = token[len("--format="):]
            if value not in ("markdown", "json"):
                return None
            output_format = value
            idx += 1
        else:
            return None
    return {"project": project, "format": output_format}


class DoctorNativeDispatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / "sample 한글"
        self.project.mkdir()

    def test_new_doctor_probe_operations_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "UNRELATED": "drop"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in ("doctor-permission-expand", "doctor-cli-args", "doctor-health-classify"):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_permission_expand_dispatches_native_and_matches_python_reference(self) -> None:
        markers = {**_EMPTY_MARKERS, "swift": True, "gradle": True, "rust": True, "go": True, "python_packaged": True}
        groups = [["lint", "install", "install *", "*", "x", "x *"], ["lint", "한글"]]
        expected = project_type_detection._expand_permissions_python(markers, groups)
        calls = []

        def fake_request(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return {"entries": expected, "count": len(expected)}

        with (
            mock.patch.object(project_type_detection.NativeProbe, "request", side_effect=fake_request),
            mock.patch.object(
                project_type_detection, "_expand_permissions_python",
                side_effect=AssertionError("unexpected Python fallback"),
            ),
        ):
            actual = project_type_detection.expand_project_permissions(markers, groups, native=True)
        self.assertEqual(expected, actual)
        self.assertEqual(1, len(calls))
        self.assertEqual(("--completion-probe", "doctor-permission-expand"), calls[0][:2])
        self.assertEqual({"markers": markers, "node_scripts": groups}, calls[0][2])

    def test_permission_expand_rejects_malformed_native_replies_and_falls_back(self) -> None:
        markers = {**_EMPTY_MARKERS, "rust": True, "python_scripts": True}
        groups = [["build"]]
        expected = project_type_detection._expand_permissions_python(markers, groups)
        malformed = (
            None,
            {},
            {"entries": expected},
            {"entries": expected, "count": len(expected) - 1},
            {"entries": expected, "count": True},
            {"entries": [123], "count": 1},
            {"entries": expected, "count": len(expected), "extra": 0},
        )
        for reply in malformed:
            with self.subTest(reply=reply), mock.patch.object(
                project_type_detection.NativeProbe, "request", return_value=reply,
            ):
                self.assertEqual(
                    expected, project_type_detection.expand_project_permissions(markers, groups, native=True),
                )

    def test_detect_project_permissions_wires_native_expand_without_breaking_non_string_scripts(self) -> None:
        (self.project / "Cargo.toml").touch()
        (self.project / "package.json").write_text(json.dumps({"scripts": {"lint": "eslint"}}), encoding="utf-8")
        expected = project_type_detection.detect_project_permissions(self.project)
        seen_ops = []

        def fake_request(protocol, operation, payload):
            seen_ops.append((operation, payload))
            if operation == "doctor-permission-markers":
                return {**_EMPTY_MARKERS, "rust": True}
            if operation == "doctor-node-manifests":
                return {"scripts": [["lint"]]}
            if operation == "doctor-permission-expand":
                entries = project_type_detection._expand_permissions_python(
                    payload["markers"], payload["node_scripts"],
                )
                return {"entries": entries, "count": len(entries)}
            return None

        with mock.patch.object(project_type_detection.NativeProbe, "request", side_effect=fake_request):
            actual = project_type_detection.detect_project_permissions(
                self.project, native_markers=True, native_node_scan=True,
            )
        self.assertEqual(expected, actual)
        self.assertEqual(
            ["doctor-permission-markers", "doctor-node-manifests", "doctor-permission-expand"],
            [op for op, _ in seen_ops],
        )

        # Legacy non-string script entry skips native expand and preserves Python formatting.
        (self.project / "package.json").write_text('{"scripts": ["a", 1]}', encoding="utf-8")
        with mock.patch.object(project_type_detection.NativeProbe, "request", return_value=None) as probe:
            entries = project_type_detection.detect_project_permissions(self.project, native_expand=True)
        self.assertIn("Bash(npm run 1)", entries)
        probe.assert_not_called()

    def test_cli_args_native_dispatch_parity_and_fallbacks(self) -> None:
        cases = (
            ([], (Path.cwd(), "markdown")),
            (["--format", "json"], (Path.cwd(), "json")),
            (["--format=json", "--project", str(self.project)], (self.project, "json")),
            (
                ["--project", "/first", "--format=json", f"--project={self.project}", "--format", "markdown"],
                (self.project, "markdown"),
            ),
            (["--project=-leading-dash", "--format=json"], (Path("-leading-dash"), "json")),
        )
        for argv, expected in cases:
            with self.subTest(argv=argv):
                calls = []

                def fake_request(protocol, operation, payload):
                    calls.append((protocol, operation, payload))
                    return _reference_cli_args(payload)

                with (
                    mock.patch.object(doctor.NativeProbe, "request", side_effect=fake_request),
                    mock.patch.object(
                        doctor.argparse, "ArgumentParser",
                        side_effect=AssertionError("unexpected argparse fallback"),
                    ),
                ):
                    self.assertEqual(expected, doctor._parse_cli_args(argv))
                self.assertEqual(1, len(calls))
                self.assertEqual(("--completion-probe", "doctor-cli-args"), calls[0][:2])

    def test_cli_args_forged_replies_help_and_errors_fall_back_to_argparse(self) -> None:
        for bad_reply in (
            None,
            {},
            {"project": str(self.project)},
            {"project": 42, "format": "json"},
            {"project": str(self.project), "format": "yaml"},
            {"project": str(self.project), "format": "json", "extra": True},
        ):
            with self.subTest(bad_reply=bad_reply), mock.patch.object(
                doctor.NativeProbe, "request", return_value=bad_reply,
            ):
                self.assertEqual(
                    (self.project, "json"),
                    doctor._parse_cli_args(["--project", str(self.project), "--format", "json"]),
                )

        # Help bypasses native probe completely so argparse always owns help text.
        out = io.StringIO()
        with (
            mock.patch.object(doctor.NativeProbe, "request", side_effect=AssertionError("must not probe help")),
            mock.patch("sys.stdout", out),
            self.assertRaises(SystemExit) as exit_ctx,
        ):
            doctor._parse_cli_args(["--help"])
        self.assertEqual(0, exit_ctx.exception.code)
        self.assertIn("--format", out.getvalue())

        # Invalid choice or leading-dash space value declines to argparse exit 2.
        for bad_argv in (["--format", "yaml"], ["--project", "-dash"], ["--unknown"]):
            err = io.StringIO()
            with (
                mock.patch.object(doctor.NativeProbe, "request", side_effect=lambda _p, _o, data: _reference_cli_args(data)),
                mock.patch("sys.stderr", err),
                self.assertRaises(SystemExit) as exit_ctx,
            ):
                doctor._parse_cli_args(bad_argv)
            self.assertEqual(2, exit_ctx.exception.code)

    def test_main_uses_native_cli_args_and_renders_report(self) -> None:
        out = io.StringIO()
        with (
            mock.patch.object(
                doctor.NativeProbe, "request",
                side_effect=lambda _p, op, data: _reference_cli_args(data) if op == "doctor-cli-args" else None,
            ),
            mock.patch.object(
                doctor, "_project_health_report", return_value=({"status": "ok"}, '{"status": "ok"}'),
            ) as report_call,
            mock.patch("sys.stdout", out),
        ):
            code = doctor.main(["--project", str(self.project), "--format=json"])
        self.assertEqual(0, code)
        self.assertEqual('{"status": "ok"}\n', out.getvalue())
        report_call.assert_called_once_with(self.project, doctor.ROOT, output_format="json")

    def test_health_classify_dispatches_native_and_rejects_malformed_replies(self) -> None:
        markers = {**_EMPTY_STACK_MARKERS, "node": True, "rust": True, "python": True}
        kwargs = {
            "agents_md_present": False,
            "managed_routing_block": False,
            "launcher_issue": "Moru Core stable launcher is missing or stale.",
            "moru_launcher": "/home/u/.moru/bin/moru-hook",
            "project": str(self.project),
            "routing_template": "/rules/templates/repo-agents-routing.md",
            "expired_or_due": 2,
        }
        expected = doctor._classify_health_python(markers, **kwargs)
        self.assertEqual(["node", "rust", "python"], expected["stacks"])
        self.assertEqual("attention", expected["status"])
        self.assertFalse(expected["healthy"])
        self.assertTrue(expected["needs_routing_block"])
        self.assertEqual(["launcher_issue", "missing_agents_md", "project_memory_due"], expected["attention_reasons"])
        self.assertEqual(3, len(expected["recommendations"]))

        calls = []

        def fake_request(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return expected

        with (
            mock.patch.object(doctor.NativeProbe, "request", side_effect=fake_request),
            mock.patch.object(
                doctor, "_classify_health_python", side_effect=AssertionError("unexpected Python fallback"),
            ),
        ):
            self.assertEqual(expected, doctor.classify_project_diagnostics(markers, **kwargs))
        self.assertEqual(1, len(calls))
        self.assertEqual(("--completion-probe", "doctor-health-classify"), calls[0][:2])

        # Malformed or forged native responses fall back cleanly to Python.
        for bad in (
            None,
            {},
            {**expected, "status": "warn"},
            {**expected, "stacks": ["unknown"]},
            {**expected, "stacks": ["rust", "rust"]},
            {**expected, "attention_reasons": ["made_up"]},
            {**expected, "healthy": 1},
            {**expected, "extra": True},
        ):
            with self.subTest(bad=bad), mock.patch.object(doctor.NativeProbe, "request", return_value=bad):
                self.assertEqual(expected, doctor.classify_project_diagnostics(markers, **kwargs))

        # Present AGENTS.md without managed routing block surfaces missing_managed_routing_block.
        unmanaged = doctor._classify_health_python(
            {**_EMPTY_STACK_MARKERS, "go": True},
            agents_md_present=True, managed_routing_block=False, launcher_issue="",
            moru_launcher="/home/u/.moru/bin/moru-hook", project=str(self.project),
            routing_template="/rules/templates/repo-agents-routing.md", expired_or_due=0,
        )
        self.assertEqual("ok", unmanaged["status"])
        self.assertTrue(unmanaged["healthy"])
        self.assertTrue(unmanaged["needs_routing_block"])
        self.assertEqual(["missing_managed_routing_block"], unmanaged["attention_reasons"])


if __name__ == "__main__":
    unittest.main()
