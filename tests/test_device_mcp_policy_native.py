"""Unit tests for native device-MCP CLI, spec, install-plan, and status policy probes (Unit #38)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import device_mcp  # noqa: E402
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS  # noqa: E402


class DeviceMcpPolicyNativeTests(unittest.TestCase):
    def test_registration_plan_isolated_and_exact(self):
        from support.native_probe_transport import _process_environment
        op = "device-mcp-registration-plan"
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "fixture"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        for state, action in (("registered", "verify"), ("missing_registration", "register"),
                              ("missing_runtime", "block"), ("registration_conflict", "block")):
            with patch.object(NativeProbe, "available", return_value=False):
                expected = device_mcp._registration_plan(state, "codex")
            self.assertEqual(action, expected["action"])
            forged = dict(expected, on_ready=dict(expected.get("on_ready", {}), changed=1))
            for reply in (expected, None, OSError(), forged, dict(expected, extra=True), {"action": "register"}):
                with (patch.object(NativeProbe, "available", return_value=True),
                      patch.object(NativeProbe, "request", side_effect=[reply]) as probe):
                    result = device_mcp._registration_plan(state, "codex")
                    self.assertEqual(expected, result)
                    self.assertEqual(result is reply, reply is expected)
                    probe.assert_called_once_with("--completion-probe", op,
                                                  {"registration": state, "runtime": "codex"})

    def test_post_install_conflict_and_failed_verification_never_report_ready(self):
        setup = object.__new__(device_mcp.DeviceMcpSetup)
        setup.runtime = "claude"
        with tempfile.TemporaryDirectory() as root:
            setup.registry = Path(root) / "registry.json"
            for state, error in (("registration_conflict", "registration_conflict"),
                                 ("registered", "registration verification failed")):
                with (patch.object(setup, "status", return_value="missing_installation"),
                      patch.object(setup, "_install"), patch.object(setup, "_register") as register,
                      patch.object(setup, "_registration", return_value=state),
                      patch.object(NativeProbe, "available", return_value=True),
                      patch.object(NativeProbe, "request", return_value={"action": "register"}),
                      self.assertRaisesRegex(RuntimeError, error)):
                    setup.ensure()
                register.assert_not_called()
                self.assertFalse(setup.registry.with_suffix(".lock").exists())

    def test_ensure_environment(self):
        from support.native_probe_transport import _process_environment
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE_KEY": "fixture"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", "device-mcp-ensure"),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})

    def test_ensure_dispatch_and_decline(self):
        for state in ("missing_checkout", "missing_installation", "missing_registration",
                      "missing_runtime", "registration_conflict", "ready"):
            with patch.object(NativeProbe, "available", return_value=False):
                expected = device_mcp._ensure_plan(state, "codex")
            for reply in (expected, None, dict(expected, extra=True)):
                with (self.subTest(state=state, reply=reply),
                      patch.object(NativeProbe, "available", return_value=True),
                      patch.object(NativeProbe, "request", return_value=reply) as req):
                    plan = device_mcp._ensure_plan(state, "codex")
                    self.assertEqual(plan, expected)
                    self.assertEqual(plan is reply, reply is expected)
                    req.assert_called_once_with("--completion-probe", "device-mcp-ensure",
                                                {"runtime": "codex", "state": state})

    def test_ensure_forged_setup_cannot_start_install(self):
        setup = object.__new__(device_mcp.DeviceMcpSetup)
        setup.runtime = "claude"
        with (patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", return_value={"action": "setup"}),
              patch.object(setup, "status") as status):
            for state in ("missing_runtime", "registration_conflict"):
                status.return_value = state
                with self.assertRaisesRegex(RuntimeError, state):
                    setup.ensure()
            status.return_value = "ready"
            self.assertEqual(json.dumps(setup.ensure()),
                             '{"status": "ready", "changed": false, "runtime": "claude"}')

    def test_operations_are_registered_as_isolated_completion_probes(self) -> None:
        for op in (
            "device-mcp-cli-parse",
            "device-mcp-spec-validate",
            "device-mcp-install-plan",
            "device-mcp-status-policy",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_cli_parse_native_dispatch_ambiguity_and_forged_rejection(self) -> None:
        argv = ["ensure", "--ru", "codex", "--re=/tmp/device-mcp.json"]
        expected = {
            "status": "ok", "action": "ensure", "runtime": "codex",
            "registry": "/tmp/device-mcp.json", "exit_code": 0,
            "error_kind": None, "error_detail": None,
        }
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value=expected
        ) as probe:
            self.assertEqual(expected, device_mcp._parse_cli_args(argv))
            probe.assert_called_once_with("--completion-probe", "device-mcp-cli-parse", {"argv": argv})

        # Forged native reply attempting to escalate status -> ensure or change runtime fails closed.
        for forged in (None, {**expected, "action": "status"}, {**expected, "runtime": "claude"}):
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value=forged
            ):
                self.assertEqual(expected, device_mcp._parse_cli_args(argv))

        with patch.object(NativeProbe, "available", return_value=False):
            self.assertEqual("ambiguous_option", device_mcp._parse_cli_args(["status", "--r", "codex"])["error_kind"])
            self.assertEqual("invalid_choice", device_mcp._parse_cli_args(["status", "--runtime", "bad"])["error_kind"])
            self.assertEqual("missing_required", device_mcp._parse_cli_args(["status"])["error_kind"])

    def test_spec_validate_rejects_credentials_and_path_escape_fail_closed(self) -> None:
        # Forged native reply attempting to approve credentials or path escape is rejected fail-closed.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe,
            "request",
            return_value={"valid": True, "error": None, "name": "device-tool", "env": {"API_KEY": "x"}, "modules": ["mcp"]},
        ) as probe:
            cred = device_mcp._validate_spec_policy(
                "codex", {"schema_version": 1, "name": "device-tool", "env": {"API_KEY": "x"}}, True, True
            )
            probe.assert_called_once()
            self.assertEqual("device-mcp-spec-validate", probe.call_args.args[1])
        self.assertFalse(cred["valid"])
        self.assertIn("credentials", cred["error"])

        # End-to-end DeviceMcpSetup.__init__ dispatches device-mcp-spec-validate and falls back cleanly.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "tool"
            repo.mkdir()
            (repo / "host.py").write_text("", encoding="utf-8")
            reg = root / "device-mcp.json"
            reg.write_text(json.dumps({
                "schema_version": 1, "name": "device-tool", "checkout": str(repo),
                "entrypoint": "host.py", "env": {"MODE": "local"},
            }), encoding="utf-8")
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value=None
            ) as probe:
                setup = device_mcp.DeviceMcpSetup(reg, "codex")
            self.assertEqual("device-tool", setup.name)
            self.assertEqual({"MODE": "local"}, setup.env)
            probe.assert_called_once()
            self.assertEqual("device-mcp-spec-validate", probe.call_args.args[1])

    def test_install_plan_enforces_https_pin_and_register_commands(self) -> None:
        # Forged native reply attempting to allow http:// clone or short revision is rejected fail-closed.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"valid": True, "error": None, "commands": [["git", "clone"]]}
        ) as probe:
            bad_url = device_mcp._plan_clone_policy("http://example.org/repo.git", "a" * 40, "/tmp/tool")
            bad_rev = device_mcp._plan_clone_policy("https://example.org/repo.git", "deadbeef", "/tmp/tool")
            self.assertEqual(2, probe.call_count)
        self.assertFalse(bad_url["valid"])
        self.assertIn("HTTPS repository", bad_url["error"])
        self.assertFalse(bad_rev["valid"])
        self.assertIn("full pinned commit", bad_rev["error"])

        expected_cmd = [
            "claude", "mcp", "add", "--scope", "user", "--transport", "stdio", "device-tool",
            "--env", "MODE=test", "--", "/p", "-B", "/e",
        ]
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"command": expected_cmd}
        ) as probe:
            self.assertEqual(
                expected_cmd,
                device_mcp._plan_register_policy("claude", "device-tool", "/p", "/e", {"MODE": "test"}),
            )
            self.assertEqual("device-mcp-install-plan", probe.call_args.args[1])

    def test_status_and_host_record_policy_reject_forged_ready_or_missing_lookup(self) -> None:
        # Forged reply claiming conflict is registered is rejected fail-closed.
        expected_cfg = {"command": "/p", "args": ["-B", "/e"], "env": {}}
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"state": "registered", "error": None}
        ) as probe:
            disabled = device_mcp._evaluate_host_record_policy(
                "codex", expected_cfg, returncode=0,
                record={"enabled": False, "transport": {"type": "stdio", **expected_cfg}},
            )
            lookup_err = device_mcp._evaluate_host_record_policy(
                "codex", expected_cfg, returncode=1, stderr="invalid configuration",
            )
            self.assertEqual(2, probe.call_count)
            self.assertEqual("device-mcp-status-policy", probe.call_args.args[1])
        self.assertEqual("registration_conflict", disabled["state"])
        self.assertEqual("Codex registration lookup failed", lookup_err["error"])

        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"status": "ready", "exit_code": 0}
        ):
            unhealthy = device_mcp._evaluate_status_policy("registered", True, False)
        self.assertEqual({"status": "missing_installation", "exit_code": 1}, unhealthy)


if __name__ == "__main__":
    unittest.main()
