"""Focused parity, safety-guard, and fallback tests for migrate_skill_bundles native policy probes."""
from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import migrate_skill_bundles as migration  # noqa: E402
from support.native_probe_transport import _ISOLATED_COMPLETION_OPERATIONS  # noqa: E402


class MigrateSkillBundlesPolicyNativeTests(unittest.TestCase):
    def test_link_candidates_preserve_fragments_and_ignore_schemes(self):
        from support.native_probe_transport import _process_environment
        op = "skill-bundle-candidates"
        with mock.patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "x"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        links = [" 한.md#a#b ", "#anchor", "X+y.z-1:path", "1:file"]
        text = "".join(f"[x]({link})" for link in links + links)
        values = [["한.md", "#a#b"], None, None, ["1:file", ""]]
        expected = dict(zip(links, values))
        with mock.patch.object(migration.NativeProbe, "available", return_value=False):
            self.assertEqual(expected, migration._link_candidates(text))
        for reply in (None, OSError(), {"candidates": values}, {"candidates": values[::-1]},
                      {"candidates": values, "extra": True}, {"candidates": [False] * 4},
                      {"candidates": [["other", "#b"], *values[1:]]}):
            with (mock.patch.object(migration.NativeProbe, "available", return_value=True),
                  mock.patch.object(migration.NativeProbe, "request", side_effect=[reply]) as probe):
                self.assertEqual(expected, migration._link_candidates(text))
                probe.assert_called_once_with("--completion-probe", op, {"links": links})

    def test_manifest_isolated_environment(self):
        from support.native_probe_transport import _process_environment
        with mock.patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE_KEY": "fixture"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", "skill-bundle-manifest"),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})

    def test_manifest_exact_dispatch_preserves_order_and_duplicates(self):
        names = ["platforms/mac/한.md", "common/a.md", "common/a.md"]
        for reply in ({"valid": True}, None, {"valid": False}, {"valid": 1}, {"valid": True, "extra": 0}):
            with (self.subTest(reply=reply),
                  mock.patch.object(migration.NativeProbe, "available", return_value=True),
                  mock.patch.object(migration.NativeProbe, "request",
                                    side_effect=[{"sources": names}, reply]) as probe):
                self.assertEqual(migration.source_docs(), [migration.ROOT / name for name in names])
                probe.assert_called_with("--completion-probe", "skill-bundle-manifest", {"sources": names})

    def test_manifest_rejects_forged_admission_for_entire_list(self):
        for bad in ("common/../x.md", "docs//a.md", "common/SKILL.md", "platforms/skills/a.md",
                    "workflows/README.md", "common/a\0.md", "unknown/a.md", 1):
            with (self.subTest(bad=bad),
                  mock.patch.object(migration.NativeProbe, "available", return_value=True),
                  mock.patch.object(migration.NativeProbe, "request",
                                    side_effect=[{"sources": ["docs/a.md", bad]}, {"valid": True}]),
                  mock.patch.object(migration, "_source_docs_reference", return_value=[]) as scan):
                self.assertEqual(migration.source_docs(), [])
                scan.assert_called_once_with()

    def test_manifest_unavailable_uses_reference_discovery(self):
        with (mock.patch.object(migration.NativeProbe, "request", return_value=None) as probe,
              mock.patch.object(migration, "_source_docs_reference", return_value=[Path("a")])):
            self.assertEqual(migration.source_docs(), [Path("a")])
            probe.assert_called_once()

    def test_isolated_completion_operations_register_skill_bundle_policy_ops(self) -> None:
        expected = {
            "skill-bundle-cli-parse",
            "skill-bundle-validate-plan",
            "skill-bundle-report-policy",
        }
        self.assertTrue(expected.issubset(_ISOLATED_COMPLETION_OPERATIONS))

    def test_cli_parse_covers_flags_abbreviations_errors_and_declines(self) -> None:
        cases = [
            ([], "ok", False, False, "remove_sources", None),
            (["--keep-stubs"], "ok", True, False, "keep_stubs", None),
            (["--keep", "--dry"], "ok", True, True, "dry_run", None),
            (["-h"], "help", False, False, None, None),
            (["--he"], "help", False, False, None, None),
            (["--help=1"], "error", False, False, None, "ignored_argument"),
            (["--dry-run=1"], "error", False, False, None, "ignored_argument"),
            (["--keep-stubs=true"], "error", False, False, None, "ignored_argument"),
            (["--unknown"], "error", False, False, None, "unrecognized_arguments"),
            (["--", "--dry-run"], "error", False, False, None, "unrecognized_arguments"),
        ]
        for argv, status, keep, dry, mode, err_kind in cases:
            with self.subTest(argv=argv):
                expected = migration._parse_cli_args_python(argv)
                self.assertIsNotNone(expected)
                assert expected is not None
                self.assertEqual(expected["status"], status)
                self.assertEqual(expected["keep_stubs"], keep)
                self.assertEqual(expected["dry_run"], dry)
                self.assertEqual(expected["mode"], mode)
                self.assertEqual(expected["error_kind"], err_kind)
                with (mock.patch.object(migration.NativeProbe, "available", return_value=True),
                      mock.patch.object(migration.NativeProbe, "request", return_value=dict(expected)) as req):
                    self.assertEqual(migration._parse_cli_args(argv), expected)
                req.assert_called_once_with("--completion-probe", "skill-bundle-cli-parse", {"argv": argv})

        with mock.patch.object(migration.NativeProbe, "request") as req:
            self.assertIsNone(migration._parse_cli_args(["-hx"]))
        req.assert_not_called()

        forged = migration._cli_reply("ok", keep_stubs=False, dry_run=False)
        with (mock.patch.object(migration.NativeProbe, "available", return_value=True),
              mock.patch.object(migration.NativeProbe, "request", return_value=forged)):
            got = migration._parse_cli_args(["--keep-stubs"])
        self.assertEqual(got, migration._parse_cli_args_python(["--keep-stubs"]))

    def test_validate_plan_enforces_source_paths_body_preservation_and_frontmatter(self) -> None:
        sources_payload = {
            "sources": [
                "common/testing.md",
                "platforms/android/ui.md",
                "workflows/README.md",
                "common/../escape.md",
                "common/skills/foo/SKILL.md",
                "docs/nested/too-deep.md",
                "common/null\x00byte.md",
            ]
        }
        expected_sources = {
            "valid": False,
            "rejected": [
                "workflows/README.md",
                "common/../escape.md",
                "common/skills/foo/SKILL.md",
                "docs/nested/too-deep.md",
                "common/null\x00byte.md",
            ],
        }
        with (mock.patch.object(migration.NativeProbe, "available", return_value=True),
              mock.patch.object(migration.NativeProbe, "request", return_value=dict(expected_sources)) as req):
            self.assertEqual(migration._validate_plan_policy("source_paths", sources_payload), expected_sources)
        req.assert_called_once_with("--completion-probe", "skill-bundle-validate-plan",
                                    {"mode": "source_paths", **sources_payload})

        with (mock.patch.object(migration.NativeProbe, "available", return_value=True),
              mock.patch.object(migration.NativeProbe, "request", return_value={"valid": True, "rejected": []})):
            self.assertEqual(migration._validate_plan_policy("source_paths", sources_payload), expected_sources)

        identity = {
            "source": "common/card.md",
            "skill": "common/skills/card/SKILL.md",
            "reference": "common/skills/card/references/current-guidance.md",
        }
        current = "# Card\n[asset](../asset.txt#one)\n"
        rewritten = "# Card\n[asset](../../../../asset.txt#one)\n"
        valid_plan = {
            **identity,
            "skill_text": migration.skill_text(identity["skill"], "Card"),
            "stub_text": None,
            "reference_text": rewritten,
        }
        self.assertEqual(
            migration._validate_plan_policy("plan", {
                "identity": identity, "current": current, "preserved": None, "keep_stub": False, "plan": valid_plan,
            }),
            {"valid": True, "reason": None},
        )
        negative_cases = [
            ({**valid_plan, "source": "common/other.md"}, False, None, "identity_mismatch"),
            ({**valid_plan, "skill_text": "# Wrong\n"}, False, None, "missing_skill_heading"),
            ({**valid_plan, "stub_text": "# Card\n"}, True, None, "missing_stub_marker"),
            ({**valid_plan, "reference_text": "# Card\n[asset](https://evil.example/a#one)\n"}, False, None, "body_not_preserved"),
            ({**valid_plan, "reference_text": "# Card\n[asset](/abs/asset.txt#one)\n"}, False, None, "body_not_preserved"),
            ({**valid_plan, "reference_text": "overwrite"}, False, "# Preserved\n", "invalid_text_types"),
        ]
        for bad_plan, keep_stub, preserved, reason in negative_cases:
            with self.subTest(reason=reason, keep_stub=keep_stub):
                got = migration._validate_plan_policy("plan", {
                    "identity": identity, "current": current, "preserved": preserved,
                    "keep_stub": keep_stub, "plan": bad_plan,
                })
                self.assertEqual(got, {"valid": False, "reason": reason})

        stub_doc = migration.stub_text(identity["source"], identity["skill"], identity["reference"], "Card")
        fm_stub = migration._validate_plan_policy("frontmatter_check", {
            "relative_path": identity["source"], "is_stub": True, "text": stub_doc,
        })
        self.assertTrue(fm_stub["valid"])
        self.assertTrue(fm_stub["has_stub_marker"])

        fm_bad_skill = migration._validate_plan_policy("frontmatter_check", {
            "relative_path": identity["skill"], "is_stub": False, "text": stub_doc,
        })
        self.assertFalse(fm_bad_skill["valid"])
        self.assertIn("unexpected_stub_marker", fm_bad_skill["issues"])

    def test_report_policy_and_apply_main_wire_native_probes_with_safe_fallback(self) -> None:
        order_payload = {
            "source": "common/a.md",
            "skill": "common/skills/a/SKILL.md",
            "reference": "common/skills/a/references/current-guidance.md",
            "has_reference_text": True,
            "keep_stub": False,
        }
        expected_order = {
            "operations": [
                {"action": "write", "path": order_payload["reference"]},
                {"action": "write", "path": order_payload["skill"]},
                {"action": "unlink", "path": order_payload["source"]},
            ]
        }
        with (mock.patch.object(migration.NativeProbe, "available", return_value=True),
              mock.patch.object(migration.NativeProbe, "request", return_value=dict(expected_order)) as req):
            self.assertEqual(migration._evaluate_report_policy("write_order", order_payload), expected_order)
        req.assert_called_once_with("--completion-probe", "skill-bundle-report-policy",
                                    {"mode": "write_order", **order_payload})

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "platforms").mkdir()
            source = root / "common/card.md"
            source.parent.mkdir()
            source.write_text("# Card\n", encoding="utf-8")
            seen_ops: list[str] = []

            def fake_request(_flag: str, op: str, _payload: dict):
                seen_ops.append(op)
                return None

            out = io.StringIO()
            with (mock.patch.object(migration, "ROOT", root),
                  mock.patch.object(migration.NativeProbe, "available", return_value=True),
                  mock.patch.object(migration.NativeProbe, "request", side_effect=fake_request),
                  contextlib.redirect_stdout(out)):
                rc = migration.main(["--keep-stubs"])
            self.assertEqual(rc, 0)
            self.assertEqual(out.getvalue().strip(),
                             "migrated 1 flat guidance docs into skill bundles; kept temporary stubs")
            self.assertIn("skill-bundle-cli-parse", seen_ops)
            self.assertIn("skill-bundle-report-policy", seen_ops)


if __name__ == "__main__":
    unittest.main()
