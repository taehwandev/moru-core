from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_react_rn_external_skill_manifest as checker
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS, _process_environment


class ReactRnExternalSkillManifestPolicyNativeTests(unittest.TestCase):
    def test_isolated_completion_operations_register_react_rn_manifest_policy_ops(self) -> None:
        for op in (
            "react-rn-manifest-inventory",
            "react-rn-manifest-delegation-policy",
            "react-rn-manifest-provenance-policy",
            "react-rn-manifest-report-policy",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_entry_checks_exact_order_and_isolation(self):
        op = "react-rn-entry-checks"
        self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        rows = [["한/../SKILL.md", "a" * 64], ["a..b/SKILL.md", "A" * 64],
                ["/SKILL.md", "0" * 63], ["./SKILL.md", "0" * 64]]
        entries = [None] + [dict(path=p, sha256=h, owners=["private"]) for p, h in rows]
        checks = [[False, True], [True, False], [False, False], [True, True]]
        with (patch.object(NativeProbe, "available", return_value=True) as available,
              patch.object(NativeProbe, "request", return_value={"checks": checks}) as probe):
            self.assertIs(checker._entry_checks(entries), checks)
            probe.assert_called_once_with("--completion-probe", op, {"rows": rows})
            for reply in (None, {}, {"checks": checks[::-1]}, {"checks": checks[:-1]},
                          {"checks": [[0, 1]] + checks[1:]}, {"checks": checks, "extra": True}):
                probe.return_value = reply
                result = checker._entry_checks(entries)
                self.assertEqual(result, checks)
                self.assertIs(result[0][0], False)
                self.assertIsNot(result, checks)
            available.return_value = False
            probe.reset_mock()
            self.assertEqual(checker._entry_checks(entries), checks)
            probe.assert_not_called()

    def test_inventory_exact_order_and_isolation(self):
        op = "react-rn-manifest-inventory"
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        entries = [{"path": "한", "provider": "expo", "installable": 1, "owners": ["private"]},
                   {"path": "a"}, {"path": "a", "provider": [], "installable": True}, None]
        errors = [
            "manifest must contain 41 unique SKILL.md paths",
            "manifest SKILL.md paths must stay sorted",
            "manifest must identify exactly 32 installable skills",
            "installable provider counts must remain Vercel 4, Expo 20, Callstack 7, Software Mansion 1",
            "snapshot counts must declare 32 installable, 9 nested, and 41 total",
        ]
        args = entries, {"nested_skills": 9}, {"expo": {"commit": "private"}}
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value={"failures": errors}) as probe:
            self.assertIs(checker._inventory_failures(*args), errors)
            probe.assert_called_once_with("--completion-probe", op, {
                "total": 4, "paths": ["한", "a", "a"], "installable": 2,
                "provider_counts": {"expo": 1}, "snapshot": [None, 9, None],
            })
            for reply in (None, {}, {"failures": []}, {"failures": errors[::-1]},
                          {"failures": False}, {"failures": errors, "extra": 1}):
                probe.return_value = reply
                actual = checker._inventory_failures(*args)
                self.assertEqual(actual, errors)
                self.assertIsNot(actual, errors)

    def test_inventory_absent_binary_and_numeric_snapshot(self):
        data = checker._load_manifest(checker.DEFAULT_MANIFEST)
        data["snapshot"]["skill_files"] = 41.0
        with patch.object(NativeProbe, "available", return_value=False), patch.object(NativeProbe, "request") as probe:
            self.assertEqual(checker._inventory_failures(data["skills"], data["snapshot"], data["repositories"]), [])
            probe.assert_not_called()

    def test_delegation_policy_guards_offline_exec_remote_head_and_forgeries(self) -> None:
        base = {
            "backend": "auto",
            "argv_is_none": True,
            "remote_check": False,
            "direct_entry": True,
            "bound_root_is_abs": True,
            "bound_root_resolved": "/repo/moru",
            "script_root": "/repo/moru",
            "native_executable": True,
        }
        allow = checker._delegation_policy("exec_native", base, native=False)
        self.assertEqual(allow, {"delegate": True})
        self.assertFalse(checker._delegation_policy("exec_native", {**base, "remote_check": True}, native=False)["delegate"])
        self.assertFalse(checker._delegation_policy("exec_native", {**base, "backend": "python"}, native=False)["delegate"])

        sha = "a" * 40
        parsed = checker._delegation_policy("parse_remote_head", {"returncode": 0, "stdout": f"{sha}\tHEAD\n"}, native=False)
        self.assertEqual(parsed, {"head": sha})
        self.assertEqual(
            checker._delegation_policy("parse_remote_head", {"returncode": 0, "stdout": f"{'A' * 40}\tHEAD\n"}, native=False),
            {"head": None},
        )
        self.assertEqual(
            checker._delegation_policy("parse_remote_head", {"returncode": 1, "stdout": f"{sha}\tHEAD\n"}, native=False),
            {"head": None},
        )

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=allow) as req,
        ):
            self.assertEqual(checker._delegation_policy("exec_native", base), allow)
            req.assert_called_once_with(
                "--completion-probe",
                "react-rn-manifest-delegation-policy",
                {"mode": "exec_native", **base},
            )

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"delegate": True}),
        ):
            self.assertFalse(checker._delegation_policy("exec_native", {**base, "remote_check": True})["delegate"])

    def test_provenance_policy_checks_repositories_source_diff_and_fallback(self) -> None:
        bad_repos = {
            "bare": "https://example.test/repo",
            "bad": {
                "url": "git@example.test:repo.git",
                "commit": "short",
                "provenance": "content_verified",
                "verified_at": " ",
            },
        }
        expected_bad = checker._provenance_policy("repositories", {"repositories": bad_repos}, native=False)
        self.assertFalse(expected_bad["valid"])
        self.assertEqual(len(expected_bad["failures"]), 4)

        diff_payload = {
            "expected": {"a/SKILL.md": "111", "b/SKILL.md": "222"},
            "actual": {"b/SKILL.md": "999", "c/SKILL.md": "333"},
        }
        expected_diff = checker._provenance_policy("source_diff", diff_payload, native=False)
        self.assertFalse(expected_diff["valid"])
        self.assertEqual(
            expected_diff["failures"],
            [
                "missing source skill: a/SKILL.md",
                "unexpected source skill: c/SKILL.md",
                "source skill hash changed: b/SKILL.md",
            ],
        )

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={**expected_diff, "valid": True, "failures": []}),
        ):
            self.assertEqual(checker._provenance_policy("source_diff", diff_payload), expected_diff)

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=None),
        ):
            self.assertEqual(checker._provenance_policy("source_diff", diff_payload), expected_diff)

    def test_report_policy_projects_remote_outcomes_and_final_summary(self) -> None:
        pin, moved = "c" * 40, "d" * 40
        obs_payload = {
            "observations": [
                {"provider": "vercel", "is_object": True, "url": "https://v", "commit": pin, "remote_head": pin},
                {"provider": "expo", "is_object": True, "url": "https://e", "commit": pin, "remote_head": moved},
                {"provider": "callstack", "is_object": True, "url": "https://c", "commit": "unknown", "remote_head": None},
                {"provider": "a_bad", "is_object": True, "url": "https://a", "commit": pin, "remote_head": None},
            ]
        }
        remote = checker._report_policy("remote_outcome", obs_payload, native=False)
        self.assertEqual(len(remote["failures"]), 2)
        self.assertEqual(len(remote["stdout_lines"]), 2)
        self.assertTrue(remote["stdout_lines"][0].startswith("MOVED: expo"))
        self.assertTrue(remote["stdout_lines"][1].startswith("CURRENT: vercel"))

        final_ok = checker._report_policy(
            "final_report",
            {"failures": [], "total_skills": 41, "installable_skills": 32},
            native=False,
        )
        self.assertEqual(final_ok["exit_code"], 0)
        self.assertEqual(
            final_ok["stdout_lines"],
            ["OK: React/RN external skill manifest covers 41 SKILL.md files (32 installable, 9 nested)"],
        )

        final_fail = checker._report_policy(
            "final_report",
            {"failures": ["bad"], "total_skills": 41, "installable_skills": 32},
            native=False,
        )
        self.assertEqual(final_fail["exit_code"], 1)
        self.assertEqual(final_fail["stdout_lines"], ["FAIL: bad"])

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=final_ok) as req,
        ):
            self.assertEqual(
                checker._report_policy("final_report", {"failures": [], "total_skills": 41, "installable_skills": 32}),
                final_ok,
            )
            req.assert_called_once_with(
                "--completion-probe",
                "react-rn-manifest-report-policy",
                {"mode": "final_report", "failures": [], "total_skills": 41, "installable_skills": 32},
            )


if __name__ == "__main__":
    unittest.main()
