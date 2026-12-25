"""Unit tests for Unit #63 agent_review_packet policy probes, security guards, and fallbacks."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_review_packet as packet_mod  # noqa: E402
from support import native_probe_transport  # noqa: E402


class ReviewPacketPolicyNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        subprocess.run(["git", "-C", str(self.root), "init", "-q"], check=True)
        (self.root / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.root), "add", "app.py"], check=True)
        subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.email=t@example.com", "-c", "user.name=t",
             "commit", "-q", "-m", "init"],
            check=True,
        )

    def test_review_packet_policy_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "ANTHROPIC_API_KEY": "secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "review-packet-validate-inputs",
                "review-packet-validate-checks",
                "review-packet-path-guard",
                "review-packet-cli-error",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_validate_inputs_and_checks_block_forged_valid_replies(self) -> None:
        with mock.patch.object(
            packet_mod.NativeProbe, "request", return_value={"valid": True, "specs": []},
        ) as req:
            with self.assertRaisesRegex(packet_mod._PacketError, "max_bytes must be an integer"):
                packet_mod.ReviewPacket.build(self.root, ["app.py"], max_bytes=1024)
        self.assertEqual(("--completion-probe", "review-packet-validate-inputs"), req.call_args.args[:2])

        with mock.patch.object(
            packet_mod.NativeProbe, "request", return_value={"valid": True, "items": []},
        ) as req_chk:
            with self.assertRaisesRegex(packet_mod._PacketError, "checks\\[0\\]"):
                packet_mod._checks([{"check": "   ", "result": "ok"}])
        self.assertEqual(("--completion-probe", "review-packet-validate-checks"), req_chk.call_args.args[:2])

    def test_path_guard_blocks_forged_allow_on_secret_env_key_git_and_traversal_paths(self) -> None:
        for forbidden in (".env", "nested/.env.production", "certs/server.pem", ".git/config", "../outside.py", "~/x.py"):
            with self.subTest(path=forbidden):
                seen = []

                def fake_probe(protocol, op, payload):
                    seen.append((protocol, op))
                    if op == "review-packet-path-guard":
                        return {"allowed": True, "error": None}
                    return None

                with mock.patch.object(packet_mod.NativeProbe, "request", side_effect=fake_probe):
                    with self.assertRaises(packet_mod._PacketError):
                        packet_mod.ReviewPacket.build(self.root, [forbidden])
                self.assertIn(("--completion-probe", "review-packet-path-guard"), seen)

    def test_cli_error_redacts_os_errors_even_if_native_forges_raw_leak(self) -> None:
        missing_checks = self.root / "does-not-exist-secret.json"
        forged_leak = {"stderr_line": f"error: {missing_checks}: SECRET_LEAK", "exit_code": 0}
        stderr = io.StringIO()
        with (
            mock.patch.object(packet_mod.NativeProbe, "request", return_value=forged_leak) as req,
            redirect_stderr(stderr),
        ):
            code = packet_mod._main([
                "--project", str(self.root), "--path", "app.py",
                "--checks-file", str(missing_checks), "--output", str(self.root / "out.json"),
            ])
        self.assertEqual(2, code)
        self.assertIn("a local file could not be read, parsed or written", stderr.getvalue())
        self.assertNotIn("SECRET_LEAK", stderr.getvalue())
        self.assertEqual(("--completion-probe", "review-packet-cli-error"), req.call_args.args[:2])

    def test_build_and_cli_succeed_on_native_decline(self) -> None:
        out_path = self.root / "packet.json"
        findings_path = self.root / "findings.json"
        findings_path.write_text(json.dumps({"findings": []}), encoding="utf-8")
        with mock.patch.object(packet_mod.NativeProbe, "request", return_value=None):
            code = packet_mod._main([
                "--project", str(self.root), "--path", "app.py",
                "--findings-file", str(findings_path), "--output", str(out_path),
            ])
        self.assertEqual(0, code)
        built = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(1, built["schema_version"])
        self.assertEqual(["app.py"], [f["path"] for f in built["files"]])


if __name__ == "__main__":
    unittest.main()
