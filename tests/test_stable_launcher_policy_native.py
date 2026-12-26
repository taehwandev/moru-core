from __future__ import annotations

import ast
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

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
    def test_preview_exact_plan_and_environment(self):
        from support.native_probe_transport import _process_environment
        op = "stable-launcher-preview"
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE_KEY": "fixture"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        facts = dict(exists=True, text_matches=True, executable=True, has_native=True,
                     native_ok=False, pointer_exists=True, pointer_matches=True)
        paths = (Path("/private/tool"), Path("/private/root"))
        with patch.object(NativeProbe, "available", return_value=False):
            expected = stable_launcher._preview_rows(facts, *paths)
        self.assertEqual([row["status"] for row in expected], ["missing", "ok"])
        self.assertEqual([row["path"] for row in expected], list(map(str, paths)))
        rows = [dict(path=key, **{k: v for k, v in row.items() if k != "path"})
                for key, row in zip(("launcher", "pointer"), expected)]
        valid = dict(install_native=False, write_launcher=False, write_pointer=False, rows=rows)
        for reply in (valid, None, OSError(), dict(valid, rows=rows[::-1]), dict(valid, extra=True),
                      dict(valid, rows=[dict(rows[0], status="ok"), rows[1]], install_native=True)):
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=[reply]) as probe):
                result = stable_launcher._preview_rows(facts, *paths)
                self.assertEqual(result, expected)
                self.assertEqual(list(result[0]), ["tool", "hook", "status", "path"])
                probe.assert_called_once_with("--completion-probe", op, facts)

    def test_dry_run_cannot_write_or_override_downgrade(self):
        with (patch.object(stable_launcher, "_root_guard_policy") as guard,
              patch("support.native_launcher_install.artifact_plan", return_value=None) as artifact,
              patch("support.native_launcher_install.install_native") as install,
              patch.object(Path, "write_text") as write,
              patch.object(Path, "exists", return_value=False),
              patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", return_value={"write_launcher": True}) as probe):
            guard.return_value = {"downgrades": True, "detail": "blocked"}
            self.assertEqual([r["status"] for r in stable_launcher.ensure_stable_launcher(ROOT, True)],
                             ["blocked", "blocked"])
            artifact.assert_not_called()
            probe.assert_not_called()
            guard.return_value = {"downgrades": False}
            self.assertEqual([r["status"] for r in stable_launcher.ensure_stable_launcher(ROOT, True)],
                             ["missing", "missing"])
            probe.assert_called_once()
            install.assert_not_called()
            write.assert_not_called()

    def test_status_environment(self):
        from support.native_probe_transport import _process_environment
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE_KEY": "fixture"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", "stable-launcher-status"),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})

    def test_status_after_doctor_decline(self):
        launcher = Mock()
        pointer = Mock()
        setup = str(ROOT / "scripts" / "setup-agent-hooks.py")
        for exists, executable, artifact, correct, issue in (
            (False, False, False, False, "launcher"), (True, False, False, True, "launcher"),
            (True, True, False, False, "launcher"), (True, True, True, False, "pointer"),
            (True, True, True, True, ""),
        ):
            launcher.exists.return_value = exists
            expected = stable_launcher._install_plan_policy("issue_classify", {
                "launcher_ok": issue != "launcher", "pointer_ok": correct, "setup_script_path": setup,
            }, native=False)
            for reply in (expected, None, {"issue": "", "message": ""}, dict(expected, message="forged")):
                with (self.subTest(issue=issue, reply=reply),
                      patch.object(stable_launcher, "stable_launcher_path", return_value=launcher),
                      patch.object(stable_launcher, "stable_root_pointer_path", return_value=pointer),
                      patch.object(stable_launcher, "_launcher_script_text", return_value="script"),
                      patch.object(stable_launcher, "_native_launcher_issue", return_value=None),
                      patch.object(stable_launcher, "_is_executable", return_value=executable),
                      patch.object(stable_launcher, "_read_text", side_effect={
                          launcher: "script", pointer: f"{ROOT}\n" if correct else "",
                      }.__getitem__),
                      patch("support.native_launcher_install.artifact_plan", return_value={"source": "fixture"}),
                      patch("support.native_launcher_install.installed_matches", return_value=artifact) as check,
                      patch.object(NativeProbe, "available", return_value=True),
                      patch.object(NativeProbe, "request", return_value=reply) as req):
                    self.assertEqual(stable_launcher.stable_launcher_issue(ROOT, native_check=True),
                                     expected["message"])
                    self.assertEqual(check.called, executable)
                    req.assert_called_once_with("--completion-probe", "stable-launcher-status", {
                        "exists": exists, "text_matches": exists, "executable": executable,
                        "artifact_ok": artifact, "pointer_ok": correct, "setup_script_path": setup,
                    })

    def test_status_unavailable_keeps_warning(self):
        with (patch.object(NativeProbe, "available", return_value=False),
              patch.object(NativeProbe, "request") as req):
            expected = {"issue": "pointer", "message": "warning"}
            self.assertIs(stable_launcher._exact_launcher_policy("stable-launcher-status", {}, expected), expected)
            req.assert_not_called()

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
