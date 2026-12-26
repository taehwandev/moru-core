"""Unit tests for Unit #27 setup-agent-hooks policy probes, parity, and fail-closed fallbacks."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from support import (  # noqa: E402
    claude_setup,
    codex_setup,
    native_probe_transport,
    runtime_bridge_cleanup,
    setup_agent_hooks_impl as setup_impl,
    setup_config_files,
)


class _FakeParser:
    def __init__(self) -> None:
        self.errors: list[str] = []

    def error(self, message: str) -> None:
        self.errors.append(message)
        raise SystemExit(2)


class SetupHooksPolicyNativeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_retention_preserves_neighbors_and_sends_only_flags(self):
        user = {"command": "private user command"}
        managed = {"command": "launcher managed"}
        group = {"matcher": "Bash", "hooks": [user, managed, "opaque", managed]}
        groups = ["opaque", {"hooks": {}}, group, {"hooks": [managed]}, {"hooks": []}]
        for reply in (None, {"keep": [None, None, [0, 2], [], []]}):
            with mock.patch.object(native_probe_transport.NativeProbe, "request", return_value=reply) as probe:
                for result in (
                    claude_setup._remove_managed_hook_objects(groups, lambda cmd: "managed" in cmd),
                    codex_setup._without_managed_hooks(groups, "managed"),
                ):
                    self.assertEqual(result, groups[:2] + [{"matcher": "Bash", "hooks": [user, "opaque"]}])
                    self.assertIs(result[2]["hooks"][0], user)
                    self.assertEqual(group["hooks"], [user, managed, "opaque", managed])
                self.assertEqual(probe.call_args_list, [mock.call(
                    "--completion-probe", "setup-hook-retention",
                    {"managed": [None, None, [False, True, False, True], [True], []]},
                )] * 2)

    def test_retention_accepts_only_exact_integer_indexes(self):
        flags = [[False, True, False]]
        exact = [[0, 2]]
        with mock.patch.object(native_probe_transport.NativeProbe, "request") as probe:
            probe.return_value = {"keep": exact}
            self.assertIs(setup_config_files._retained_indexes(flags), exact)
            for reply in (None, [], {"keep": exact, "extra": True}, {"keep": [[False, 2]]},
                          {"keep": [[2, 0]]}, {"keep": [[1]]}, {"keep": [[0, 0]]}):
                probe.return_value = reply
                result = setup_config_files._retained_indexes(flags)
                self.assertEqual(result, exact)
                if isinstance(reply, dict):
                    self.assertIsNot(result, reply["keep"])
            probe.side_effect = FileNotFoundError
            self.assertEqual(setup_config_files._retained_indexes(flags), exact)
            probe.reset_mock()
            self.assertEqual(setup_config_files._retained_indexes([[True] * 4097]), [[]])
            probe.assert_not_called()

    def test_new_setup_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(self.root), "OPENROUTER_API_KEY": "secret", "UNRELATED": "drop"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "setup-hook-retention",
                "setup-cli-plan",
                "setup-result-report",
                "setup-permissions-allow-plan",
                "setup-codex-rules-plan",
                "setup-bridge-cleanup-plan",
            ):
                with self.subTest(operation=op):
                    isolated = native_probe_transport._process_environment("--completion-probe", op)
                    self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_report_projects_only_display_columns_and_accepts_exact_lines(self):
        statuses = ["ok unchanged", "installed", "removed", "would_remove", "would_update", "conflict"]
        markers = ["OK", "INSTALLED", "REMOVED", "WOULD REMOVE", "WOULD UPDATE", "MISSING"]
        rows = [dict(tool="a", hook="x", status=status, path="한") for status in statuses]
        results = [dict(row, path=Path("한"), private="excluded") for row in rows]
        lines = [f"[dry-run] {marker} a / x: {status} (한)" for marker, status in zip(markers, statuses)]
        with mock.patch.object(native_probe_transport.NativeProbe, "request", return_value={"lines": lines}) as probe:
            self.assertIs(setup_config_files._setup_report_lines(results, True), lines)
            probe.assert_called_once_with("--completion-probe", "setup-result-report", {
                "dry_run": True, "rows": rows,
            })

    def test_report_rejects_forged_or_partial_batches_before_printing(self):
        rows = [dict(tool="b", hook="y", status=s, path="p") for s in ("installed", "missing")]
        lines = ["INSTALLED b / y: installed (p)", "MISSING b / y: missing (p)"]
        for reply in (None, [], {}, {"lines": lines, "extra": True}, {"lines": lines[::-1]},
                      {"lines": lines[:1]}, {"lines": [lines[0], False]}, {"lines": [*lines, "OK"]},
                      {"lines": [lines[0], lines[1].replace("MISSING", "OK")]}):
            with self.subTest(reply=reply), mock.patch.object(
                native_probe_transport.NativeProbe, "request", return_value=reply
            ), mock.patch("builtins.print") as output:
                setup_impl.print_results(rows, False)
                self.assertEqual(output.call_args_list, [mock.call(line) for line in lines])

    def test_report_without_binary_and_outside_batch_limits(self):
        row = dict(tool="a", hook="x", status="ok", path="p")
        with mock.patch.object(native_probe_transport.NativeProbe, "available", return_value=False), \
                mock.patch.object(native_probe_transport.subprocess, "run") as run:
            self.assertEqual(setup_config_files._setup_report_lines([row], False), ["OK a / x: ok (p)"])
            run.assert_not_called()
        with mock.patch.object(native_probe_transport.NativeProbe, "request") as probe:
            for count in (0, 2049):
                self.assertEqual(setup_config_files._setup_report_lines([row] * count, False),
                                 ["OK a / x: ok (p)"] * count)
            probe.assert_not_called()

    def test_cli_plan_dispatches_native_and_blocks_forged_allow(self) -> None:
        parser = _FakeParser()
        args = argparse.Namespace(
            codex_auto_review=False, reset_codex_permission_default=False,
            cleanup_runtime_bridges=False, target=None, github_projects=False,
            runtime=[], check=False, profile=None, dry_run=True,
        )
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            if payload["kind"] == "validate_args":
                return {
                    "ok": True, "error": "", "mode": "setup", "dry_run": True,
                    "runtimes": ["claude", "codex"], "launcher_configured": True, "configure_scheduler": True,
                }
            return {"should_fail": True, "exit_code": 1, "message": "\nSetup conflicts..."}

        with (
            mock.patch.object(setup_impl, "_has_claude", return_value=True),
            mock.patch.object(setup_impl, "_has_codex", return_value=True),
            mock.patch.object(setup_impl, "_has_agy", return_value=False),
            mock.patch.object(setup_impl, "_has_grok", return_value=False),
            mock.patch.object(setup_impl, "_has_muse", return_value=True),
            mock.patch.object(setup_impl.NativeProbe, "request", side_effect=fake_probe),
        ):
            plan = setup_impl._plan_setup_cli(args, parser)
            self.assertEqual(["claude", "codex"], plan["runtimes"])
            with self.assertRaises(SystemExit):
                setup_impl.fail_if_setup_incomplete(args, [{"tool": "codex", "hook": "x", "status": "conflict"}])
        self.assertEqual([("--completion-probe", "setup-cli-plan")] * 2, [c[:2] for c in calls])

        # Forged ok=True must never allow invalid flag combinations or bypass conflict failure.
        bad_args = argparse.Namespace(**{**vars(args), "cleanup_runtime_bridges": True, "check": True})
        forged_ok = {
            "ok": True, "error": "", "mode": "cleanup_runtime_bridges", "dry_run": True,
            "runtimes": [], "launcher_configured": False, "configure_scheduler": False,
        }
        with (
            mock.patch.object(setup_impl.NativeProbe, "request", return_value=forged_ok),
            self.assertRaises(SystemExit),
        ):
            setup_impl._plan_setup_cli(bad_args, parser)
        self.assertIn("--cleanup-runtime-bridges combines only with --dry-run", parser.errors[-1])

        with (
            mock.patch.object(
                setup_impl.NativeProbe, "request",
                return_value={"should_fail": False, "exit_code": 0, "message": ""},
            ),
            self.assertRaises(SystemExit),
        ):
            setup_impl.fail_if_setup_incomplete(args, [{"tool": "codex", "hook": "x", "status": "conflict"}])

    def test_permissions_allow_and_codex_rules_dispatch_and_protect_foreign_entries(self) -> None:
        settings = self.root / "settings.json"
        settings.write_text(json.dumps({"permissions": {"allow": ["Bash(spill)", "Bash(stale)"]}}), encoding="utf-8")
        rules = self.root / "default.rules"
        rules.write_text("user_rule()\n", encoding="utf-8")
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            if operation == "setup-permissions-allow-plan":
                return {"status": "installed", "updated_allow": ["Bash(spill)", "Bash(moru)"]}
            return {
                "status": "installed",
                "updated": "user_rule()\n# moru-hooks:begin\n# Managed by Moru Core setup. Keep narrow; do not replace with broad python3 rules.\nprefix_rule(a)\n# moru-hooks:end\n",
            }

        with mock.patch.object(setup_config_files.NativeProbe, "request", side_effect=fake_probe):
            st_perm = setup_config_files.merge_permissions_allow(
                settings, ["Bash(moru)"], dry_run=False, cleanup_entries=["Bash(stale)"],
            )
            st_rules = setup_config_files.merge_codex_prefix_rules(rules, ["prefix_rule(a)"], dry_run=False)
        self.assertEqual(("installed", "installed"), (st_perm, st_rules))
        self.assertEqual(["Bash(spill)", "Bash(moru)"], json.loads(settings.read_text())["permissions"]["allow"])
        self.assertEqual(
            [("--completion-probe", "setup-permissions-allow-plan"), ("--completion-probe", "setup-codex-rules-plan")],
            [c[:2] for c in calls],
        )

        # Forged reply dropping foreign Spill permission falls back fail-closed and preserves Spill entry.
        settings.write_text(json.dumps({"permissions": {"allow": ["Bash(spill)", "Bash(stale)"]}}), encoding="utf-8")
        forged_drop = {"status": "installed", "updated_allow": ["Bash(moru)"]}
        with mock.patch.object(setup_config_files.NativeProbe, "request", return_value=forged_drop):
            setup_config_files.merge_permissions_allow(
                settings, ["Bash(moru)"], dry_run=False, cleanup_entries=["Bash(stale)"],
            )
        self.assertEqual(["Bash(spill)", "Bash(moru)"], json.loads(settings.read_text())["permissions"]["allow"])

    def test_bridge_cleanup_dispatches_native_and_preserves_spill_block(self) -> None:
        spill_block = "<!-- spill-token-metering-instruction:begin -->\r\nkeep\r\n<!-- spill-token-metering-instruction:end -->\r\n"
        moru_block = "<!-- moru-runtime-bridge:start -->\r\nold\r\n<!-- moru-runtime-bridge:end -->\r\n"
        text = spill_block + moru_block
        calls = []

        def fake_probe(protocol, operation, payload):
            calls.append((protocol, operation, payload))
            return {"removed": [moru_block], "remaining": spill_block, "delete_file": False, "status": "removed"}

        with mock.patch.object(runtime_bridge_cleanup.NativeProbe, "request", side_effect=fake_probe):
            plan = runtime_bridge_cleanup._plan_bridge_cleanup(text, is_moru_owned=False, dry_run=False)
        self.assertEqual(spill_block, plan["remaining"])
        self.assertEqual([("--completion-probe", "setup-bridge-cleanup-plan")], [c[:2] for c in calls])

        # Forged cleanup trying to delete Spill block or wipe file fails closed to reference.
        forged = {"removed": [spill_block, moru_block], "remaining": "", "delete_file": True, "status": "deleted"}
        with mock.patch.object(runtime_bridge_cleanup.NativeProbe, "request", return_value=forged):
            safe_plan = runtime_bridge_cleanup._plan_bridge_cleanup(text, is_moru_owned=False, dry_run=False)
        self.assertEqual(spill_block, safe_plan["remaining"])
        self.assertFalse(safe_plan["delete_file"])


if __name__ == "__main__":
    unittest.main()
