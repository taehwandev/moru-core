"""Tests for opt-in before/after regression checks in isolated auxiliary worktrees."""

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import agent_regression_check as reg
import agent_verification_hook as verify
from _moru_test_support import ROOT


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)


def _init_buggy_repo(repo: Path) -> None:
    _git(repo, "init", "-q", "-b", "main")
    (repo / ".gitignore").write_text(".moru/\n__pycache__/\n", encoding="utf-8")
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_calc.py").write_text(
        "import unittest\nimport calc\n\n"
        "class CalcTests(unittest.TestCase):\n"
        "    def test_zero(self):\n"
        "        self.assertEqual(calc.add(0, 0), 0)\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "initial buggy")


def _unittest_cmd(repo: Path, selector: str = "test_calc") -> list[str]:
    args = SimpleNamespace(
        project=repo,
        test_directory="tests",
        test_pattern="test_*.py",
        test_selector=[selector],
        verify_timeout=30,
    )
    return verify.unittest_command(args)


class RegressionCheckTests(unittest.TestCase):
    def _make_repo(self) -> Path:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        repo = Path(temp.name).resolve()
        _init_buggy_repo(repo)
        return repo

    def test_before_fails_after_passes_is_verified_and_cleans_worktree(self):
        repo = self._make_repo()
        (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        (repo / "tests" / "test_calc.py").write_text(
            "import unittest\nimport calc\n\n"
            "class CalcTests(unittest.TestCase):\n"
            "    def test_add_positive(self):\n"
            "        self.assertEqual(calc.add(2, 3), 5)\n",
            encoding="utf-8",
        )
        cmd = _unittest_cmd(repo, "test_calc")
        capture = {}
        with contextlib.redirect_stdout(io.StringIO()):
            code, count, passed = verify.execute_unittest(cmd, repo, 30, capture=capture)
            report = reg.run_regression_check(
                project=repo,
                command=cmd,
                test_directory="tests",
                test_pattern="test_*.py",
                test_selectors=["test_calc"],
                base_ref="HEAD",
                test_paths=[],
                timeout=30,
                run_id="",
                after_code=code,
                after_count=count,
                after_passed=passed,
                after_stable=True,
                after_tail=capture.get("tail", ""),
            )
        self.assertEqual(report["status"], "verified")
        self.assertEqual(report["before"]["failure_class"], "test_failure")
        self.assertNotEqual(report["before"]["exit_code"], 0)
        self.assertEqual(report["after"]["exit_code"], 0)
        self.assertTrue(report["after"]["successful"])
        self.assertTrue(report["worktree_cleaned"])
        self.assertEqual(report["unverified_reason"], "")
        self.assertIn("VERIFIED", report["summary"])
        self.assertEqual(report["test_paths"], ["tests/test_calc.py"])
        wt_root = repo / ".moru" / "worktrees"
        self.assertEqual(list(wt_root.iterdir()) if wt_root.exists() else [], [])

    def test_before_environment_or_missing_symbol_error_is_unverified(self):
        repo = self._make_repo()
        (repo / "calc.py").write_text(
            "def add(a, b):\n    return a + b\n\ndef new_helper():\n    return 42\n",
            encoding="utf-8",
        )
        (repo / "tests" / "test_calc.py").write_text(
            "import unittest\nfrom calc import new_helper\n\n"
            "class CalcTests(unittest.TestCase):\n"
            "    def test_helper(self):\n"
            "        self.assertEqual(new_helper(), 42)\n",
            encoding="utf-8",
        )
        cmd = _unittest_cmd(repo, "test_calc")
        capture = {}
        with contextlib.redirect_stdout(io.StringIO()):
            code, count, passed = verify.execute_unittest(cmd, repo, 30, capture=capture)
            report = reg.run_regression_check(
                project=repo,
                command=cmd,
                test_directory="tests",
                test_pattern="test_*.py",
                test_selectors=["test_calc"],
                base_ref="HEAD",
                test_paths=[],
                timeout=30,
                run_id="",
                after_code=code,
                after_count=count,
                after_passed=passed,
                after_stable=True,
                after_tail=capture.get("tail", ""),
            )
        self.assertEqual(report["status"], "unverified")
        self.assertEqual(report["before"]["failure_class"], "environment_error")
        self.assertEqual(report["unverified_reason"], "before_environment_error")
        self.assertIn("UNVERIFIED", report["summary"])
        self.assertTrue(report["worktree_cleaned"])

    def test_tautology_that_passes_before_fix_is_unverified(self):
        repo = self._make_repo()
        (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        (repo / "tests" / "test_calc.py").write_text(
            "import unittest\n\n"
            "class CalcTests(unittest.TestCase):\n"
            "    def test_always_true(self):\n"
            "        self.assertTrue(True)\n",
            encoding="utf-8",
        )
        cmd = _unittest_cmd(repo, "test_calc")
        capture = {}
        with contextlib.redirect_stdout(io.StringIO()):
            code, count, passed = verify.execute_unittest(cmd, repo, 30, capture=capture)
            report = reg.run_regression_check(
                project=repo,
                command=cmd,
                test_directory="tests",
                test_pattern="test_*.py",
                test_selectors=["test_calc"],
                base_ref="HEAD",
                test_paths=[],
                timeout=30,
                run_id="",
                after_code=code,
                after_count=count,
                after_passed=passed,
                after_stable=True,
                after_tail=capture.get("tail", ""),
            )
        self.assertEqual(report["status"], "unverified")
        self.assertEqual(report["before"]["failure_class"], "passed_without_fix")
        self.assertEqual(report["unverified_reason"], "before_passed_without_fix")
        self.assertTrue(report["worktree_cleaned"])

    def test_dirty_working_tree_is_preserved_untouched(self):
        repo = self._make_repo()
        (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        (repo / "tests" / "test_calc.py").write_text(
            "import unittest\nimport calc\n\n"
            "class CalcTests(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(calc.add(3, 4), 7)\n",
            encoding="utf-8",
        )
        unrelated = repo / "notes_untracked.txt"
        unrelated.write_text("keep my local work\n", encoding="utf-8")
        status_before = _git(repo, "status", "--porcelain").stdout

        cmd = _unittest_cmd(repo, "test_calc")
        capture = {}
        with contextlib.redirect_stdout(io.StringIO()):
            code, count, passed = verify.execute_unittest(cmd, repo, 30, capture=capture)
            report = reg.run_regression_check(
                project=repo,
                command=cmd,
                test_directory="tests",
                test_pattern="test_*.py",
                test_selectors=["test_calc"],
                base_ref="HEAD",
                test_paths=["tests/test_calc.py"],
                timeout=30,
                run_id="",
                after_code=code,
                after_count=count,
                after_passed=passed,
                after_stable=True,
                after_tail=capture.get("tail", ""),
            )
        self.assertEqual(report["status"], "verified")
        self.assertEqual(_git(repo, "status", "--porcelain").stdout, status_before)
        self.assertEqual(unrelated.read_text(encoding="utf-8"), "keep my local work\n")
        self.assertIn("return a + b", (repo / "calc.py").read_text(encoding="utf-8"))

    def test_timeout_marks_unverified_and_cleans_worktree(self):
        repo = self._make_repo()
        cmd = _unittest_cmd(repo, "test_calc")

        def fake_timeout(command, cwd, timeout, observed=None, capture=None):
            if capture is not None:
                capture["tail"] = ""
            return 124, 0, False

        report = reg.run_regression_check(
            project=repo,
            command=cmd,
            test_directory="tests",
            test_pattern="test_*.py",
            test_selectors=["test_calc"],
            base_ref="HEAD",
            test_paths=[],
            timeout=1,
            run_id="",
            after_code=0,
            after_count=1,
            after_passed=True,
            after_stable=True,
            after_tail="OK\n",
            runner=fake_timeout,
        )
        self.assertEqual(report["status"], "unverified")
        self.assertEqual(report["before"]["failure_class"], "timeout")
        self.assertEqual(report["unverified_reason"], "before_timeout")
        self.assertTrue(report["worktree_cleaned"])

    def test_invalid_targets_and_non_git_workspace_are_unverified(self):
        repo = self._make_repo()
        cmd = _unittest_cmd(repo, "test_calc")
        cases = [
            ("bad_ref", {"base_ref": "nonexistent-ref-xyz", "test_paths": [], "timeout": 30}, "invalid_target"),
            ("option_ref", {"base_ref": "--exec=evil", "test_paths": [], "timeout": 30}, "invalid_target"),
            ("escape_path", {"base_ref": "HEAD", "test_paths": ["../escape.py"], "timeout": 30}, "invalid_target"),
            ("outside_test_dir", {"base_ref": "HEAD", "test_paths": ["calc.py"], "timeout": 30}, "invalid_target"),
            ("bad_timeout", {"base_ref": "HEAD", "test_paths": [], "timeout": 0}, "invalid_target"),
        ]
        for label, overrides, expected_reason in cases:
            with self.subTest(label=label):
                report = reg.run_regression_check(
                    project=repo,
                    command=cmd,
                    test_directory="tests",
                    test_pattern="test_*.py",
                    test_selectors=["test_calc"],
                    run_id="",
                    after_code=0,
                    after_count=1,
                    after_passed=True,
                    after_stable=True,
                    after_tail="OK\n",
                    **overrides,
                )
                self.assertEqual(report["status"], "unverified")
                self.assertEqual(report["unverified_reason"], expected_reason)

        with tempfile.TemporaryDirectory() as plain_dir:
            plain = Path(plain_dir).resolve()
            (plain / "tests").mkdir()
            (plain / "tests" / "test_a.py").write_text("import unittest\n", encoding="utf-8")
            plain_cmd = _unittest_cmd(plain, "test_a")
            report = reg.run_regression_check(
                project=plain,
                command=plain_cmd,
                test_directory="tests",
                test_pattern="test_*.py",
                test_selectors=["test_a"],
                base_ref="HEAD",
                test_paths=[],
                timeout=30,
                run_id="",
                after_code=0,
                after_count=1,
                after_passed=True,
                after_stable=True,
                after_tail="OK\n",
            )
            self.assertEqual(report["status"], "unverified")
            self.assertEqual(report["unverified_reason"], "non_git_workspace")

    def test_after_failure_and_after_timeout_distinguished(self):
        repo = self._make_repo()
        cmd = _unittest_cmd(repo, "test_calc")
        failed = reg.run_regression_check(
            project=repo, command=cmd, test_directory="tests", test_pattern="test_*.py",
            test_selectors=["test_calc"], base_ref="HEAD", test_paths=[], timeout=30, run_id="",
            after_code=1, after_count=1, after_passed=False, after_stable=True, after_tail="FAILED (failures=1)\n",
        )
        self.assertEqual(failed["status"], "failed")
        self.assertIn("FAILED", failed["summary"])

        timed_out = reg.run_regression_check(
            project=repo, command=cmd, test_directory="tests", test_pattern="test_*.py",
            test_selectors=["test_calc"], base_ref="HEAD", test_paths=[], timeout=30, run_id="",
            after_code=124, after_count=0, after_passed=False, after_stable=True, after_tail="",
        )
        self.assertEqual(timed_out["status"], "unverified")
        self.assertEqual(timed_out["unverified_reason"], "after_timeout")

    def test_verify_hook_opt_in_and_cli_rejection(self):
        hook_script = ROOT / "scripts" / "agent-hook.py"
        rejected = subprocess.run(
            [sys.executable, str(hook_script), "finish", "--project", str(ROOT), "--regression-check"],
            capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("--regression-check", rejected.stderr)

        repo = self._make_repo()
        (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        (repo / "tests" / "test_calc.py").write_text(
            "import unittest\nimport calc\n\n"
            "class CalcTests(unittest.TestCase):\n"
            "    def test_add_positive(self):\n"
            "        self.assertEqual(calc.add(2, 3), 5)\n",
            encoding="utf-8",
        )
        evidence = repo / ".moru" / "runs" / "run1" / "preflight.json"
        evidence.parent.mkdir(parents=True)
        preflight = {
            "agent_run_id": "run1",
            "project": str(repo),
            "rules": str(ROOT),
            "runtime_session": {"runtime": "test", "session_id": "s1"},
            "route": {"command": "feature", "gates": ["tests", "review hook"], "root": str(ROOT)},
            "execution_snapshot": {"schema_version": 1, "required_docs": []},
        }
        evidence.write_text(json.dumps(preflight), encoding="utf-8")
        (repo / ".moru" / "run-registry.json").write_text(
            json.dumps({"runs": [{"run_id": "run1", "state": "running"}]}), encoding="utf-8",
        )
        out_path = repo / ".moru" / "verify-out.json"
        args = SimpleNamespace(
            project=repo,
            rules=ROOT,
            evidence=evidence,
            test_directory="tests",
            test_pattern="test_*.py",
            test_selector=["test_calc"],
            verify_timeout=30,
            retry_reason="",
            regression_check=True,
            regression_base="HEAD",
            regression_test_path=[],
            regression_timeout=30,
            output=out_path,
            repair_cycle=0,
        )
        with (
            patch.object(verify, "runtime_session", return_value={"runtime": "test", "session_id": "s1"}),
            patch.object(verify, "resolve_runtime_evidence", return_value=evidence),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            rc = verify.verification_hook(args)
        self.assertEqual(rc, 0)
        payload = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["regression_check"]["status"], "verified")
        self.assertEqual(payload["gate_evidence"]["fields"]["regression_status"], "verified")
        self.assertIn("VERIFIED", payload["gate_evidence"]["fields"]["regression_summary"])

    def test_before_error_skip_unclear_and_target_mismatch_are_unverified(self):
        repo = self._make_repo()
        (repo / "calc.py").write_text("def add(a, b, extra=0):\n    return a + b + extra\n", encoding="utf-8")
        (repo / "tests" / "test_calc.py").write_text(
            "import unittest\nimport calc\n\n"
            "class CalcTests(unittest.TestCase):\n"
            "    def test_add_extra(self):\n"
            "        self.assertEqual(calc.add(2, 3, extra=1), 6)\n",
            encoding="utf-8",
        )
        cmd = _unittest_cmd(repo, "test_calc")
        capture = {}
        observed = {}
        with contextlib.redirect_stdout(io.StringIO()):
            code, count, passed = verify.execute_unittest(cmd, repo, 30, observed=observed, capture=capture)
            report = reg.run_regression_check(
                project=repo, command=cmd, test_directory="tests", test_pattern="test_*.py",
                test_selectors=["test_calc"], base_ref="HEAD", test_paths=[], timeout=30, run_id="",
                after_code=code, after_count=count, after_passed=passed, after_stable=True,
                after_tail=capture.get("tail", ""), after_observed=observed,
            )
        self.assertEqual(report["status"], "unverified")
        self.assertEqual(report["before"]["failure_class"], "test_error")
        self.assertEqual(report["unverified_reason"], "before_test_error")

        after_obs = {
            "passed_ids": ["test_calc.CalcTests.test_a"],
            "failed_ids": [],
            "ids_complete": True,
            "skip_events": 0,
        }
        cases = [
            (
                "skip_in_before",
                lambda _c, _w, _t, observed=None, capture=None: (
                    observed.update({"passed_ids": [], "failed_ids": [], "ids_complete": True, "skip_events": 1}),
                    capture.update({"tail": "Ran 1 test in 0.000s\n\nOK (skipped=1)\n"}),
                    (0, 1, False),
                )[2],
                "skipped",
                "before_skipped",
            ),
            (
                "unclear_nonzero",
                lambda _c, _w, _t, observed=None, capture=None: (
                    observed.update({"passed_ids": [], "failed_ids": ["test_calc.CalcTests.test_a"], "ids_complete": True, "skip_events": 0}),
                    capture.update({"tail": "exited with random error\n"}),
                    (1, 1, False),
                )[2],
                "unclear_failure",
                "before_unclear_failure",
            ),
            (
                "count_mismatch",
                lambda _c, _w, _t, observed=None, capture=None: (
                    observed.update({"passed_ids": [], "failed_ids": ["test_calc.CalcTests.test_a", "test_calc.CalcTests.test_b"], "ids_complete": True, "skip_events": 0}),
                    capture.update({"tail": "FAIL: test_a\nAssertionError: 1 != 2\nFAILED (failures=2)\n"}),
                    (1, 2, False),
                )[2],
                "target_mismatch",
                "before_target_mismatch",
            ),
            (
                "target_id_mismatch",
                lambda _c, _w, _t, observed=None, capture=None: (
                    observed.update({"passed_ids": [], "failed_ids": ["test_calc.CalcTests.test_other"], "ids_complete": True, "skip_events": 0}),
                    capture.update({"tail": "FAIL: test_other\nAssertionError: 1 != 2\nFAILED (failures=1)\n"}),
                    (1, 1, False),
                )[2],
                "target_mismatch",
                "before_target_mismatch",
            ),
        ]
        for label, fake_runner, expected_class, expected_reason in cases:
            with self.subTest(label=label):
                report = reg.run_regression_check(
                    project=repo, command=cmd, test_directory="tests", test_pattern="test_*.py",
                    test_selectors=["test_calc"], base_ref="HEAD", test_paths=[], timeout=30, run_id="",
                    after_code=0, after_count=1, after_passed=True, after_stable=True,
                    after_tail="Ran 1 test\n\nOK\n", after_observed=after_obs, runner=fake_runner,
                )
                self.assertEqual(report["status"], "unverified")
                self.assertEqual(report["before"]["failure_class"], expected_class)
                self.assertEqual(report["unverified_reason"], expected_reason)
                self.assertTrue(report["worktree_cleaned"])

    def test_baseline_symlink_file_and_dir_copy_are_blocked(self):
        outside_temp = tempfile.TemporaryDirectory()
        self.addCleanup(outside_temp.cleanup)
        outside = Path(outside_temp.name).resolve()
        outside_file = outside / "victim.py"
        outside_file.write_text("KEEP_ME = True\n", encoding="utf-8")

        repo = self._make_repo()
        (repo / "tests" / "test_calc.py").unlink()
        (repo / "tests" / "test_calc.py").symlink_to(outside_file)
        _git(repo, "add", "tests/test_calc.py")
        _git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "symlink file baseline")

        (repo / "tests" / "test_calc.py").unlink()
        (repo / "tests" / "test_calc.py").write_text(
            "import unittest\nclass CalcTests(unittest.TestCase):\n    def test_x(self): self.assertEqual(1, 1)\n",
            encoding="utf-8",
        )
        cmd = _unittest_cmd(repo, "test_calc")
        report = reg.run_regression_check(
            project=repo, command=cmd, test_directory="tests", test_pattern="test_*.py",
            test_selectors=["test_calc"], base_ref="HEAD", test_paths=[], timeout=30, run_id="",
            after_code=0, after_count=1, after_passed=True, after_stable=True, after_tail="OK\n",
        )
        self.assertEqual(report["status"], "unverified")
        self.assertEqual(report["unverified_reason"], "worktree_isolation_failed")
        self.assertEqual(outside_file.read_text(encoding="utf-8"), "KEEP_ME = True\n")
        self.assertTrue(report["worktree_cleaned"])

        outside_dir = outside / "victim_dir"
        outside_dir.mkdir()
        repo2 = self._make_repo()
        (repo2 / "tests" / "sub").symlink_to(outside_dir)
        _git(repo2, "add", "tests/sub")
        _git(repo2, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "symlink dir baseline")

        (repo2 / "tests" / "sub").unlink()
        (repo2 / "tests" / "sub").mkdir()
        (repo2 / "tests" / "sub" / "test_nested.py").write_text(
            "import unittest\nclass SubTests(unittest.TestCase):\n    def test_x(self): self.assertEqual(1, 1)\n",
            encoding="utf-8",
        )
        cmd2 = _unittest_cmd(repo2, "sub.test_nested")
        report2 = reg.run_regression_check(
            project=repo2, command=cmd2, test_directory="tests", test_pattern="test_*.py",
            test_selectors=["sub.test_nested"], base_ref="HEAD", test_paths=["tests/sub/test_nested.py"],
            timeout=30, run_id="", after_code=0, after_count=1, after_passed=True, after_stable=True,
            after_tail="OK\n",
        )
        self.assertEqual(report2["status"], "unverified")
        self.assertEqual(report2["unverified_reason"], "worktree_isolation_failed")
        self.assertEqual(list(outside_dir.iterdir()), [])
        self.assertTrue(report2["worktree_cleaned"])

    def test_cleanup_verifies_ownership_and_location_and_runs_once(self):
        repo = self._make_repo()
        wt_root = repo / ".moru" / "worktrees"
        wt_root.mkdir(parents=True)

        foreign = wt_root / "other-checkout"
        _git(repo, "worktree", "add", "--detach", str(foreign), "HEAD")
        self.addCleanup(lambda: subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(foreign)], check=False))
        self.assertFalse(reg._cleanup_worktree(repo, foreign, expected_token="tok1"))
        self.assertTrue(foreign.is_dir())

        unowned_reg = wt_root / "regression-unowned123"
        _git(repo, "worktree", "add", "--detach", str(unowned_reg), "HEAD")
        self.addCleanup(lambda: subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(unowned_reg)], check=False))
        self.assertFalse(reg._cleanup_worktree(repo, unowned_reg, expected_token="tok1"))
        self.assertTrue(unowned_reg.is_dir())

        reg._record_regression_owner(unowned_reg, repo, "run1", "other-token")
        self.assertFalse(reg._cleanup_worktree(repo, unowned_reg, expected_token="tok1", expected_run_id="run1"))
        self.assertTrue(unowned_reg.is_dir())

        self.assertFalse(reg._cleanup_worktree(repo, repo, expected_token="tok1"))
        self.assertTrue(repo.is_dir())

        cmd = _unittest_cmd(repo, "test_calc")
        cleanup_calls = []
        real_cleanup = reg._cleanup_worktree

        def spy_cleanup(*args, **kwargs):
            cleanup_calls.append((args, kwargs))
            return real_cleanup(*args, **kwargs)

        def boom(*_args, **_kwargs):
            raise RuntimeError("runner exploded")

        with patch.object(reg, "_cleanup_worktree", side_effect=spy_cleanup):
            report = reg.run_regression_check(
                project=repo, command=cmd, test_directory="tests", test_pattern="test_*.py",
                test_selectors=["test_calc"], base_ref="HEAD", test_paths=[], timeout=30, run_id="",
                after_code=0, after_count=1, after_passed=True, after_stable=True, after_tail="OK\n",
                runner=boom,
            )
        self.assertEqual(report["status"], "unverified")
        self.assertEqual(report["unverified_reason"], "worktree_isolation_failed")
        self.assertTrue(report["worktree_cleaned"])
        self.assertEqual(len(cleanup_calls), 1)


if __name__ == "__main__":
    unittest.main()
