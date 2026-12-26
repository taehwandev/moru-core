from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_android_external_skill_manifest as android_manifest
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS


class AndroidExternalSkillManifestPolicyNativeTests(unittest.TestCase):
    def test_inventory_references_and_exact_fallback(self):
        from support.native_probe_transport import _process_environment
        op = "android-manifest-inventory"
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "fixture"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        first = dict(name="a", source_root="/a", exists=True, commit="abc",
                     actual=["a.md", "b.md", "한.md"], listed=["a.md", "old.md", "한.md"])
        second = dict(first, name="b", actual=["한.md"], listed=["한.md"])
        sources = [first, second]
        compact = [dict(first, listed=[0, "old.md", 2]), dict(second, listed=[0])]
        with patch.object(NativeProbe, "available", return_value=False), patch.object(NativeProbe, "request") as req:
            expected = android_manifest._manifest_output(sources)
            req.assert_not_called()
        self.assertEqual(expected["exit_code"], 1)
        for reply in (expected, None, OSError(), dict(expected, exit_code=True), dict(expected, exit_code=0),
                      dict(expected, lines=expected["lines"][::-1]), dict(expected, extra=True)):
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=[reply]) as req):
                result = android_manifest._manifest_output(sources)
                self.assertEqual(result, expected)
                self.assertEqual(result is reply, reply is expected)
                req.assert_called_once_with("--completion-probe", op, {"sources": compact})
        self.assertEqual(first["listed"], ["a.md", "old.md", "한.md"])

    def test_output_isolated_environment(self):
        from support.native_probe_transport import _process_environment
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE_KEY": "fixture"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", "android-manifest-output"),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})

    def test_output_exact_reply_and_fallback(self):
        sources = [
            dict(name="a", source_root="/a", exists=True, commit="abc", actual=["한.md"], listed=[]),
            dict(name="b", source_root="/b", exists=False, commit="unknown", actual=[], listed=[]),
        ]
        expected = {"exit_code": 1, "lines": [
            ["stderr", "[b] missing source snapshot: /b"],
            ["stdout", "[a] commit=abc actual=1 listed=0 missing=1 stale=0"],
            ["stdout", "missing:"], ["stdout", "- 한.md"],
        ]}
        with patch.object(NativeProbe, "available", return_value=True):
            for reply in (expected, None, dict(expected, exit_code=0), dict(expected, exit_code=True),
                          dict(expected, lines=expected["lines"][::-1]), dict(expected, extra=True)):
                with self.subTest(reply=reply), patch.object(NativeProbe, "request", return_value=reply) as req:
                    result = android_manifest._manifest_output(sources)
                    self.assertEqual(result, expected)
                    self.assertIs(type(result["exit_code"]), int)
                    self.assertEqual(result is reply, reply is expected)
                    req.assert_called_once_with("--completion-probe", "android-manifest-output",
                                                {"sources": sources})

    def test_output_unavailable_or_unencodable(self):
        with patch.object(NativeProbe, "request") as req:
            with patch.object(NativeProbe, "available", return_value=False):
                self.assertEqual(android_manifest._manifest_output([]), {"lines": [], "exit_code": 0})
            with patch.object(NativeProbe, "available", return_value=True):
                missing = dict(name="a", source_root="/\udcff", exists=False)
                self.assertEqual(android_manifest._manifest_output([missing])["exit_code"], 1)
            req.assert_not_called()

    def test_isolated_completion_operations_register_android_manifest_policy_ops(self) -> None:
        for op in (
            "android-manifest-delegation-policy",
            "android-manifest-filter-policy",
            "android-manifest-drift-report",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_delegation_policy_enforces_reentry_checkout_ownership_and_rejects_forgeries(self) -> None:
        allow_payload = {
            "backend": "auto",
            "pointer_resolved": "/repo/moru",
            "script_root": "/repo/moru",
            "native_exists": True,
            "is_package": False,
        }
        expected_allow = android_manifest._delegation_policy("try_native", allow_payload, native=False)
        self.assertTrue(expected_allow["delegate"])

        self.assertFalse(
            android_manifest._delegation_policy("try_native", {**allow_payload, "backend": "python"}, native=False)[
                "delegate"
            ]
        )
        self.assertFalse(
            android_manifest._delegation_policy(
                "try_native", {**allow_payload, "pointer_resolved": "/repo/other"}, native=False
            )["delegate"]
        )
        self.assertEqual(
            android_manifest._delegation_policy("child_status", {"returncode": 125}, native=False),
            {"accepted": False, "exit_code": None},
        )
        self.assertEqual(
            android_manifest._delegation_policy(
                "entry_guard",
                {"native_attempt": "1", "manifest_exists": True, "manifest_path": "/repo/m.md"},
                native=False,
            ),
            {"action": "defer_fallback", "exit_code": 125, "stderr": None},
        )
        self.assertEqual(
            android_manifest._delegation_policy(
                "entry_guard",
                {"native_attempt": None, "manifest_exists": False, "manifest_path": "/repo/m.md"},
                native=False,
            ),
            {"action": "missing_manifest", "exit_code": 1, "stderr": "missing manifest: /repo/m.md\n"},
        )

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected_allow) as req,
        ):
            self.assertEqual(android_manifest._delegation_policy("try_native", allow_payload), expected_allow)
            req.assert_called_once_with(
                "--completion-probe",
                "android-manifest-delegation-policy",
                {"mode": "try_native", **allow_payload},
            )

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"delegate": True}),
        ):
            self.assertFalse(
                android_manifest._delegation_policy("try_native", {**allow_payload, "backend": "python"})["delegate"]
            )

    def test_filter_policy_handles_relevance_backticks_nul_and_fallback(self) -> None:
        paths = [
            "SKILL.md", "a/README.md", "a/references/r.kt", "docs/fig.png",
            "x/skills.schema.json", "references/root.kt", "readme.md", "x/docs/a.md", "code.kt",
        ]
        filtered = android_manifest._filter_policy("filter_relevant", {"paths": paths}, native=False)
        self.assertEqual(
            filtered,
            {
                "relevant": ["SKILL.md", "a/README.md", "a/references/r.kt", "docs/fig.png", "x/skills.schema.json"],
                "excluded_count": 4,
            },
        )

        text = "``foo.md` `a.md``b.json` `/abs.md` `bad\0.md` `code.kt` `unclosed.md"
        extracted = android_manifest._filter_policy("extract_doc_candidates", {"text": text}, native=False)
        self.assertEqual(extracted, {"candidates": ["a.md", "b.json", "foo.md"]})

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=None),
        ):
            self.assertEqual(
                android_manifest._filter_policy("extract_doc_candidates", {"text": text}), extracted
            )

    def test_drift_report_and_main_preserve_missing_snapshot_drift_and_clean_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "current-guidance.md"
            snap = root / "snap"
            (snap / "docs").mkdir(parents=True)
            (snap / "README.md").write_text("", encoding="utf-8")
            (snap / "docs/a.md").write_text("", encoding="utf-8")
            (snap / "notes.md").write_text("", encoding="utf-8")
            manifest.write_text("`README.md` `notes.md`\n", encoding="utf-8")

            stdout, stderr = io.StringIO(), io.StringIO()
            with (
                patch.object(android_manifest, "MANIFEST", manifest),
                patch.object(android_manifest, "SOURCES", {"missing": root / "absent", "ok": snap}),
                patch.object(android_manifest, "git_head", return_value="abc123"),
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                code = android_manifest.main()
            self.assertEqual(code, 1)
            self.assertIn("[missing] missing source snapshot:", stderr.getvalue())
            self.assertEqual(
                stdout.getvalue(),
                "[ok] commit=abc123 actual=2 listed=2 missing=1 stale=1\nmissing:\n- docs/a.md\nstale:\n- notes.md\n",
            )

            manifest.write_text("`README.md` `docs/a.md`\n", encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with (
                patch.object(android_manifest, "MANIFEST", manifest),
                patch.object(android_manifest, "SOURCES", {"ok": snap}),
                patch.object(android_manifest, "git_head", return_value="def456"),
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                code = android_manifest.main()
            self.assertEqual(code, 0)
            self.assertEqual(stderr.getvalue(), "")
            self.assertEqual(stdout.getvalue(), "[ok] commit=def456 actual=2 listed=2 missing=0 stale=0\n")

        drift_payload = {
            "sources": [{
                "name": "android", "source_root": "/tmp/s", "exists": True,
                "commit": "abc", "actual": ["README.md"], "listed": [],
            }]
        }
        expected = android_manifest._drift_report_policy(drift_payload, native=False)
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={**expected, "failed": False, "exit_code": 0}),
        ):
            self.assertEqual(android_manifest._drift_report_policy(drift_payload), expected)


if __name__ == "__main__":
    unittest.main()
