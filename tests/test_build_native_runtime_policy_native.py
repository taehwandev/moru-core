from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_native_runtime as builder
from support import native_source_inputs as source_inputs_mod
from support.native_probe_transport import _process_environment
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS


class BuildNativeRuntimePolicyNativeTests(unittest.TestCase):
    def test_probe_sequence_exact_order_timeout_and_isolation(self):
        op = "build-runtime-probe-sequence"
        self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        checkout = ["/fixture/checkout"]
        launcher = ["/fixture/launcher", "/한 글/script.py", "checkout-identity"]
        payload = dict(checkout_probe_argv=checkout, launcher_probe_argv=launcher)
        plan = dict(payload, probe_env_overrides={"PRIVATE": "omit"})
        steps = [{"argv": checkout, "timeout": 5}, {"argv": launcher, "timeout": 5}]
        with (patch.object(NativeProbe, "available", return_value=False) as available,
              patch.object(NativeProbe, "request") as request,
              patch.object(builder.subprocess, "run", side_effect=AssertionError("execution"))):
            self.assertEqual(builder._probe_sequence(plan), steps)
            available.return_value = True
            self.assertEqual(builder._probe_sequence(plan, native=False), steps)
            request.assert_not_called()
            request.return_value = {"steps": steps}
            self.assertIs(builder._probe_sequence(plan), steps)
            request.assert_called_once_with("--completion-probe", op, payload)
            for reply in (None, {}, {"steps": steps[::-1]}, {"steps": steps[:1]},
                          {"steps": steps, "extra": True},
                          {"steps": [dict(steps[0], timeout=5.0), steps[1]]},
                          {"steps": [steps[0], dict(steps[1], argv=["other"])]}):
                request.return_value = reply
                result = builder._probe_sequence(plan)
                self.assertEqual(result, steps)
                self.assertIs(type(result[0]["timeout"]), int)
                self.assertIsNot(result, (reply or {}).get("steps"))

    def test_publication_plan_exact_order_and_fallback(self) -> None:
        paths = {"checkout_source": "/a", "checkout_dest": "/b",
                 "launcher_source": "/c", "launcher_dest": "/d"}
        plan = dict(paths, cargo_env_overrides={"PRIVATE": "fixture"})
        pairs = [["/a", "/b"], ["/c", "/d"]]
        with patch.object(NativeProbe, "available", return_value=False), patch.object(NativeProbe, "request") as req:
            self.assertEqual(builder._publication_plan(plan), pairs)
            req.assert_not_called()
        with patch.object(NativeProbe, "available", return_value=True), patch.object(NativeProbe, "request") as req:
            self.assertEqual(builder._publication_plan(plan, native=False), pairs)
            req.assert_not_called()
            req.return_value = {"pairs": pairs}
            self.assertIs(builder._publication_plan(plan), pairs)
            req.assert_called_once_with("--completion-probe", "build-runtime-publication-plan", paths)
            for reply in (None, {}, {"pairs": pairs[::-1]}, {"pairs": pairs[:1]},
                          {"pairs": [["/a", "/other"], pairs[1]]}, {"pairs": pairs, "extra": True},
                          {"pairs": [pairs[0], False]}):
                with self.subTest(reply=reply):
                    req.return_value = reply
                    result = builder._publication_plan(plan)
                    self.assertEqual(result, pairs)
                    self.assertIsNot(result, pairs)

    def test_publication_plan_strips_environment(self) -> None:
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "fixture"}, clear=True):
            env = _process_environment("--completion-probe", "build-runtime-publication-plan")
        self.assertEqual(set(env), {"HOME", "MORU_HOME"})

    def test_isolated_completion_operations_register_build_runtime_policy_ops(self) -> None:
        for op in (
            "build-runtime-preflight-plan",
            "build-runtime-source-inputs",
            "build-runtime-receipt-project",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_preflight_plan_guards_posix_toolchain_offline_flags_and_forgeries(self) -> None:
        base = {
            "os_name": "posix",
            "has_cargo": True,
            "has_rustc": True,
            "project_root": "/repo",
            "package_dir": "/repo/native/checkout-identity",
            "state_dir": "/repo/.moru/native",
            "name": "moru-checkout-identity",
            "launcher_name": "moru-native-launcher",
        }
        expected_ok = builder._preflight_plan_policy(base, native=False)
        self.assertTrue(expected_ok["admitted"])
        self.assertEqual(
            expected_ok["plan"]["cargo_argv"],
            [
                "cargo", "build", "--release", "--locked", "--offline",
                "--manifest-path", "/repo/native/checkout-identity/Cargo.toml",
            ],
        )

        non_posix = builder._preflight_plan_policy({**base, "os_name": "nt"}, native=False)
        self.assertFalse(non_posix["admitted"])
        self.assertIn("POSIX", non_posix["error"])

        no_cargo = builder._preflight_plan_policy({**base, "has_cargo": False}, native=False)
        self.assertFalse(no_cargo["admitted"])
        self.assertIn("no tools are installed automatically", no_cargo["error"])

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected_ok) as req,
        ):
            self.assertEqual(builder._preflight_plan_policy(base), expected_ok)
            req.assert_called_once_with("--completion-probe", "build-runtime-preflight-plan", base)

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"admitted": True, "error": None, "plan": {}}),
        ):
            self.assertEqual(builder._preflight_plan_policy({**base, "has_cargo": False}), no_cargo)

    def test_source_inputs_policy_filters_caches_orders_schemas_and_falls_back(self) -> None:
        filter_payload = {
            "entries": [
                {"relative": "scripts/support", "is_dir": True},
                {"relative": "scripts/support/__pycache__", "is_dir": True},
                {"relative": "scripts/support/__pycache__/x.py", "is_dir": False},
                {"relative": "scripts/support/a.py", "is_dir": False},
                {"relative": "scripts/support/notes.txt", "is_dir": False},
                {"relative": "scripts/research-triage/decision_contract.json", "is_dir": False},
            ]
        }
        filtered = source_inputs_mod._source_inputs_policy("filter_scripts", filter_payload, native=False)
        self.assertEqual(
            filtered,
            {
                "source_files": ["scripts/research-triage/decision_contract.json", "scripts/support/a.py"],
                "directories": ["scripts", "scripts/support"],
            },
        )

        legacy = source_inputs_mod._source_inputs_policy(
            "order_inputs",
            {
                "has_generator": False,
                "rust_files": ["native/checkout-identity/src/z.rs", "native/checkout-identity/src/a.rs"],
                "extra_package_files": [],
                "script_sources": [],
            },
            native=False,
        )
        self.assertEqual(legacy["schema"], "legacy")
        self.assertEqual(
            legacy["inputs"],
            [
                "native/checkout-identity/Cargo.toml",
                "native/checkout-identity/Cargo.lock",
                "native/checkout-identity/src/a.rs",
                "native/checkout-identity/src/z.rs",
            ],
        )

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=None),
        ):
            self.assertEqual(
                source_inputs_mod._source_inputs_policy("filter_scripts", filter_payload),
                filtered,
            )

    def test_receipt_project_validates_digests_paths_and_rejects_forgeries(self) -> None:
        sha_a, sha_b, sha_c = "a" * 64, "b" * 64, "c" * 64
        valid_payload = {
            "checkout_artifact": {"binary": "/repo/.moru/native/bin/moru-checkout-identity", "bytes": 14, "sha256": sha_a},
            "launcher_artifact": {"binary": "/repo/.moru/native/bin/moru-native-launcher", "bytes": 26, "sha256": sha_b},
            "rustc": " rustc 1.85.0 \n",
            "source_sha256": {"native/checkout-identity/Cargo.toml": sha_c},
        }
        expected = builder._receipt_project_policy(valid_payload, native=False)
        self.assertTrue(expected["valid"])
        self.assertEqual(expected["receipt"]["rustc"], "rustc 1.85.0")

        bad_sha = builder._receipt_project_policy(
            {**valid_payload, "checkout_artifact": {"binary": "/bin/a", "bytes": 1, "sha256": "BAD"}},
            native=False,
        )
        self.assertFalse(bad_sha["valid"])

        bad_path = builder._receipt_project_policy(
            {**valid_payload, "source_sha256": {"../escape.rs": sha_c}},
            native=False,
        )
        self.assertFalse(bad_path["valid"])

        empty_rustc = builder._receipt_project_policy({**valid_payload, "rustc": "  "}, native=False)
        self.assertFalse(empty_rustc["valid"])

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"valid": True, "error": None, "receipt": {}}),
        ):
            self.assertEqual(
                builder._receipt_project_policy({**valid_payload, "source_sha256": {"../escape.rs": sha_c}}),
                bad_path,
            )


if __name__ == "__main__":
    unittest.main()
