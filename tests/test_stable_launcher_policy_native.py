from __future__ import annotations

import ast
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from support import launcher_python, stable_launcher
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS


def _launcher_python_constants() -> tuple[dict[str, str], set[str]]:
    tree = ast.parse(launcher_python.LAUNCHER_SCRIPT)
    aliases: dict[str, str] = {}
    hooks: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id == "SCRIPT_ALIASES":
                aliases = ast.literal_eval(node.value)
            elif node.targets[0].id == "HOOK_ALIASES":
                hooks = ast.literal_eval(node.value)
    return aliases, hooks


class StableLauncherPolicyNativeTests(unittest.TestCase):
    def test_isolated_completion_operations_register_stable_launcher_policy_ops(self) -> None:
        for op in (
            "stable-launcher-alias-policy",
            "stable-launcher-install-plan",
            "stable-launcher-root-guard",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_rust_alias_table_matches_launcher_python_single_source(self) -> None:
        py_scripts, py_hooks = _launcher_python_constants()
        rs_text = (ROOT / "native/checkout-identity/src/stable_launcher_alias_policy.rs").read_text(encoding="utf-8")
        script_body = rs_text.split("fn script_alias", 1)[1].split("fn is_hook_alias", 1)[0]
        rs_scripts = dict(re.findall(r'"([^"]+)"\s*=>\s*"([^"]+)"', script_body))
        self.assertEqual(rs_scripts, py_scripts)

        hook_body = rs_text.split("fn is_hook_alias", 1)[1].split("fn valid_worker_id", 1)[0]
        rs_hooks = set(re.findall(r'"([^"]+)"', hook_body))
        self.assertEqual(rs_hooks, py_hooks)

    def test_root_guard_policy_blocks_downgrade_and_rejects_forged_allow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            durable = base / "moru-core"
            worktree = durable / ".moru" / "worktrees" / "wt1"
            worktree.mkdir(parents=True)
            pointer = base / "moru-root"
            pointer.write_text(f"{durable}\n", encoding="utf-8")

            expected = stable_launcher._root_guard_policy(worktree, pointer, native=False)
            self.assertTrue(expected["target_disposable"])
            self.assertFalse(expected["current_disposable"])
            self.assertTrue(expected["downgrades"])
            self.assertIn("refusing to repoint the shared root", expected["detail"])

            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=expected) as req,
            ):
                self.assertEqual(stable_launcher._root_guard_policy(worktree, pointer), expected)
                req.assert_called_once()
                self.assertEqual(req.call_args.args[:2], ("--completion-probe", "stable-launcher-root-guard"))

            # Forged native reply cannot suppress shared-root downgrade protection.
            forged = {**expected, "downgrades": False, "detail": None}
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=forged),
            ):
                self.assertEqual(stable_launcher._root_guard_policy(worktree, pointer), expected)

            # Native decline falls back cleanly.
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=None),
            ):
                self.assertEqual(stable_launcher._root_guard_policy(worktree, pointer), expected)

    def test_install_plan_and_issue_classify_reject_forgeries_and_preserve_precedence(self) -> None:
        dry_payload = {
            "downgrades": False,
            "detail": None,
            "dry_run": True,
            "launcher_ok": False,
            "pointer_ok": True,
            "has_native": True,
            "native_ok": False,
            "launcher_path": "/h/.moru/bin/moru-hook",
            "pointer_path": "/h/.moru/moru-root",
        }
        expected = stable_launcher._install_plan_policy("install_plan", dry_payload, native=False)
        self.assertFalse(expected["write_launcher"])
        self.assertFalse(expected["install_native"])
        self.assertEqual(expected["rows"][0]["status"], "missing")
        self.assertEqual(expected["rows"][1]["status"], "ok")

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as req,
        ):
            self.assertEqual(stable_launcher._install_plan_policy("install_plan", dry_payload), expected)
            req.assert_called_once_with(
                "--completion-probe",
                "stable-launcher-install-plan",
                {"mode": "install_plan", **dry_payload},
            )

        # Forged native reply cannot turn dry_run into a writable install.
        forged_write = {**expected, "write_launcher": True, "install_native": True}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_write),
        ):
            self.assertEqual(stable_launcher._install_plan_policy("install_plan", dry_payload), expected)

        issue_payload = {
            "launcher_ok": False,
            "pointer_ok": False,
            "setup_script_path": "/repo/scripts/setup-agent-hooks.py",
        }
        issue_expected = stable_launcher._install_plan_policy("issue_classify", issue_payload, native=False)
        self.assertEqual(issue_expected["issue"], "launcher")
        self.assertIn("stable launcher is missing or stale", issue_expected["message"])

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"issue": "", "message": ""}),
        ):
            self.assertEqual(stable_launcher._install_plan_policy("issue_classify", issue_payload), issue_expected)

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=None),
        ):
            self.assertEqual(stable_launcher._install_plan_policy("issue_classify", issue_payload), issue_expected)

    def test_alias_policy_probe_enforces_direct_finish_guard_and_backend_rules(self) -> None:
        # Exercise exact-reply helper for stable-launcher-alias-policy dispatch and rejection.
        payload = {
            "mode": "resolve_alias",
            "argv": ["agent-finish-check"],
            "allow_direct_finish_check": False,
            "soft_fail": False,
        }
        fallback = {
            "kind": "soft_fail",
            "message": (
                "direct agent-finish-check is a human-debugging fallback and skips the "
                "finish hook's repair-cycle checks; run 'moru-hook finish' instead, "
                "or set MORU_ALLOW_DIRECT_FINISH_CHECK=1 to use it directly on purpose"
            ),
            "exit_code": 1,
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=fallback) as req,
        ):
            self.assertEqual(
                stable_launcher._exact_launcher_policy("stable-launcher-alias-policy", payload, fallback),
                fallback,
            )
            req.assert_called_once_with("--completion-probe", "stable-launcher-alias-policy", payload)

        forged = {"kind": "dispatch", "script_name": "agent-finish-check.py", "prepend_alias": False}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged),
        ):
            self.assertEqual(
                stable_launcher._exact_launcher_policy("stable-launcher-alias-policy", payload, fallback),
                fallback,
            )


if __name__ == "__main__":
    unittest.main()
