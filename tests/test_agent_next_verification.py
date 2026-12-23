"""Tests for agent_next_verification.py (directory-relative selectors, batching, quoting, omissions)."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import agent_next_verification as next_ver  # noqa: E402


class AgentNextVerificationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name).resolve() / "project"
        self.project.mkdir()
        (self.project / "tests").mkdir()

    def test_inferred_matches_are_shared_per_call_and_dangling_targets_stay_missing(self):
        test = self.project / "tests/test_same.py"
        test.write_text("")
        paths = ["one/same.py", "two/same.py", "three/same.py"]
        with (patch.object(next_ver.NativeProbe, "available", return_value=False),
              patch.object(next_ver, "_check_selector_eligibility", wraps=next_ver._check_selector_eligibility) as check):
            found = next_ver.discover_verification_targets(self.project, paths)
            self.assertEqual(found["test_selectors"], ["test_same"])
            check.assert_called_once()
            test.rename(test.with_suffix(".old"))
            test.symlink_to("absent.py")
            missing = next_ver.discover_verification_targets(self.project, paths)
            self.assertEqual(check.call_count, 2)
            self.assertEqual(missing["test_selectors"], [])
            self.assertEqual([row["reason"] for row in missing["omissions"]], ["missing_or_deleted"])

    def test_east_asian_selector_letters_and_ascii_punctuation(self):
        directory = self.project / "tests" / "검증"
        directory.mkdir()
        names = ["test_한글", "test_한", "test_漢字", "test_かなカナ2", "test_한글-bad"]
        paths = []
        for name in names:
            (directory / (name + ".py")).touch()
            paths.append(f"tests/검증/{name}.py")
        with patch.object(next_ver.NativeProbe, "available", return_value=False):
            result = next_ver.discover_verification_targets(self.project, paths)
        self.assertEqual(sorted("검증." + name for name in names[:-1]), result["test_selectors"])
        self.assertEqual(["invalid_selector_identifier"], [row["reason"] for row in result["omissions"]])

    def test_directory_relative_and_nested_selectors_are_unqualified(self) -> None:
        pkg = self.project / "tests" / "pkg"
        pkg.mkdir()
        (pkg / "test_nested.py").write_text("import unittest\n", encoding="utf-8")
        (self.project / "scripts").mkdir()
        (self.project / "scripts" / "alpha_mod.py").write_text("x = 1\n", encoding="utf-8")
        (self.project / "tests" / "test_alpha_mod.py").write_text("import unittest\n", encoding="utf-8")

        res = next_ver.discover_verification_targets(
            self.project,
            ["scripts/alpha_mod.py", "tests/pkg/test_nested.py"],
        )
        self.assertEqual(["pkg.test_nested", "test_alpha_mod"], res["test_selectors"])
        self.assertEqual(["tests.pkg.test_nested", "tests.test_alpha_mod"], res["matched_test_modules"])
        self.assertEqual(["pkg.test_nested", "test_alpha_mod"], res["next_verify_batch"])
        self.assertEqual([], res["remaining_test_selectors"])
        self.assertEqual([], res["omissions"])

    def test_existing_verification_engine_accepts_the_changed_paths_through_one_probe(self) -> None:
        paths = ["tests/test_probe.py"]
        (self.project / paths[0]).write_text("", encoding="utf-8")
        with patch.object(next_ver.NativeProbe, "available", return_value=False):
            expected = next_ver.discover_verification_targets(self.project, paths)
        with patch.object(next_ver.NativeProbe, "available", return_value=True), patch.object(
            next_ver.NativeProbe, "request", return_value=expected,
        ) as probe, patch.object(next_ver, "_check_selector_eligibility") as python_discovery:
            self.assertEqual(expected, next_ver.discover_verification_targets(self.project, paths))
        probe.assert_called_once_with("--completion-probe", "next-verification-targets", {
            "project": str(self.project), "paths": paths,
        })
        python_discovery.assert_not_called()

        invalid = {**expected, "next_verify_batch": ["different_test"]}
        with patch.object(next_ver.NativeProbe, "available", return_value=True), patch.object(
            next_ver.NativeProbe, "request", return_value=invalid,
        ) as probe:
            self.assertEqual(expected, next_ver.discover_verification_targets(self.project, paths))
            next_ver.discover_verification_targets(self.project, ["../outside.py"])
        probe.assert_called_once()

    def test_mixed_status_preserves_inventory_and_batches_without_another_git_read(self):
        import agent_next_action as action

        docs = [f"docs/{i}.md" for i in range(513)]
        targets = [f"tests/test_{i:02}.py" for i in range(65)]
        for path in targets:
            (self.project / path).touch()
        status = "".join(f" M {p}\n" for p in docs + targets[1:])
        status += "R  old.py -> tests/test_00.py\n?? .moru/ignored.py\n M tests/test_01.py\n"
        paths = sorted(docs + targets)
        with patch.object(next_ver.NativeProbe, "available", return_value=False):
            expected = next_ver.discover_verification_targets(self.project, paths)
            missing = next_ver.discover_verification_targets(self.project, paths[:-1])
        self.assertEqual(expected["remaining_test_selectors"], ["test_64"])
        self.assertEqual([o["kind"] for o in expected["omissions"]], ["batch_limit", "compile_limit"])
        for reply in (expected, None, dict(expected, changed_paths=targets), dict(missing, changed_paths=paths),
                      dict(expected, suggested_commands=["unrelated"]), dict(expected, remaining_test_selectors=[])):
            with (patch.object(action, "run_git", return_value=subprocess.CompletedProcess([], 0, status)) as git,
                  patch.object(next_ver.NativeProbe, "available", return_value=True),
                  patch.object(next_ver.NativeProbe, "request", return_value=reply) as probe,
                  patch.object(next_ver, "_check_selector_eligibility", wraps=next_ver._check_selector_eligibility) as local):
                self.assertEqual(action.suggest_verification_targets(self.project), expected)
            git.assert_called_once()
            self.assertEqual(local.call_count == 0, reply is expected)
            probe.assert_called_once_with("--completion-probe", "next-verification-targets", {
                "project": str(self.project),
                "mixed_status": {"porcelain": status, "python_paths": targets},
            })

    def test_framework_status_preserves_inventory_marker_priority_and_exact_replay(self):
        import agent_next_action as action

        docs = [f"docs/{n:04}.md" for n in range(512)]
        status = "".join(f" M {p}\n" for p in reversed(docs))
        status += "R  old.py -> new.md\n?? .moru/temp.py\n M docs/0000.md\n"
        paths = [*docs, "new.md"]
        (self.project / "package.json").touch()
        (self.project / "go.mod").touch()
        with patch.object(next_ver.NativeProbe, "available", return_value=False):
            reference = next_ver.discover_verification_targets(self.project, paths)
        self.assertEqual(reference["suggested_commands"], ["npm test"])
        valid = dict(reference)
        for reply in (valid, None, dict(valid, changed_paths=docs), dict(valid, changed_paths=paths[::-1]),
                      dict(valid, suggested_commands=["go test ./..."]), dict(valid, test_selectors=["test_other"]),
                      dict(valid, coverage_note="verified"), dict(valid, omissions=[{"kind": "unsupported_test_file"}])):
            with (patch.object(action, "run_git", return_value=subprocess.CompletedProcess([], 0, status)) as git,
                  patch.object(next_ver.NativeProbe, "available", return_value=True),
                  patch.object(next_ver.NativeProbe, "request", return_value=reply) as probe):
                result = action.suggest_verification_targets(self.project)
            git.assert_called_once()
            probe.assert_called_once_with("--completion-probe", "next-verification-targets", {
                "project": str(self.project), "framework_status": status,
            })
            self.assertEqual(result, reference)
            self.assertEqual(result is reply, reply is valid)

    def test_framework_status_requires_a_bounded_lexical_snapshot(self):
        paths = [f"docs/{i:04}.md" for i in range(513)]
        status = "".join(f"?? {p}\n" for p in paths).ljust(65_536, "\n")
        with (patch.object(next_ver.NativeProbe, "available", return_value=True),
              patch.object(next_ver.NativeProbe, "request", return_value=None) as probe):
            for items, raw in ((paths, None), (paths, status + "\n"), (paths[::-1], status),
                               (paths + [paths[-1]], status), (["../outside.md", *paths], status)):
                self.assertIsNone(next_ver._discover_native_targets(self.project, items, raw))
            probe.assert_not_called()
            next_ver._discover_native_targets(self.project, paths, status)
            probe.assert_called_once()

    def test_mixed_status_keeps_path_and_snapshot_limits(self):
        docs = [f"d{i}.md" for i in range(513)]
        targets = [f"t{i}.py" for i in range(513)]
        status = "".join(f"?? {path}\n" for path in docs + targets)
        with (patch.object(next_ver.NativeProbe, "available", return_value=True),
              patch.object(next_ver.NativeProbe, "request", return_value=None) as probe):
            for paths, raw in ((docs, status), (targets, status), (docs + targets[:1], None),
                               (docs + targets[:1], status + "한" * 22000),
                               (docs + ["../outside.py"], status), (docs + ["t0.py", "a//b"], status)):
                self.assertIsNone(next_ver._discover_native_targets(self.project, paths, raw))
            probe.assert_not_called()
            paths = sorted(docs[:1] + targets[:512])
            exact = "".join(f"?? {path}\n" for path in paths).ljust(65_536, "\n")
            next_ver._discover_native_targets(self.project, paths, exact)
            next_ver._discover_native_targets(self.project, paths, exact + "\n")
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[2]["mixed_status"]["python_paths"], sorted(targets[:512]))

    def test_native_advice_cannot_substitute_commands_or_unrelated_selectors(self):
        (self.project / "tests/test_elsewhere.py").write_text("")
        (self.project / "tests/test_target.py").write_text("")
        (self.project / "package.json").write_text("{}")
        (self.project / "Cargo.toml").write_text("")
        (self.project / "-a'b.py").write_text("")
        for paths in (["README.md"], ["target.py", "-a'b.py"]):
            with patch.object(next_ver.NativeProbe, "available", return_value=False):
                expected = next_ver.discover_verification_targets(self.project, paths)
            wrong = dict(expected, test_selectors=["test_elsewhere"], next_verify_batch=["test_elsewhere"],
                         matched_test_modules=["tests.test_elsewhere"])
            wrong["suggested_commands"] = next_ver._discovery_commands(
                self.project, ["-a'b.py"] if len(paths) > 1 else [], wrong["matched_test_modules"])
            omitted = dict(expected, test_selectors=[], next_verify_batch=[], matched_test_modules=[],
                           suggested_commands=next_ver._discovery_commands(
                               self.project, ["-a'b.py"] if len(paths) > 1 else [], []))
            for reply in (wrong, omitted, dict(expected, suggested_commands=["cargo test"]),
                          dict(expected, suggested_commands=expected["suggested_commands"] + ["extra"])):
                with patch.object(next_ver.NativeProbe, "available", return_value=True), patch.object(
                        next_ver.NativeProbe, "request", return_value=reply):
                    self.assertEqual(next_ver.discover_verification_targets(self.project, paths), expected)

    def test_more_than_ten_tests_are_not_silently_sliced(self) -> None:
        paths = []
        for idx in range(14):
            rel = f"tests/test_item_{idx:02d}.py"
            (self.project / rel).write_text("import unittest\n", encoding="utf-8")
            paths.append(rel)
        res = next_ver.discover_verification_targets(self.project, paths)
        self.assertEqual(14, len(res["test_selectors"]))
        self.assertEqual(14, len(res["next_verify_batch"]))
        self.assertEqual([], res["remaining_test_selectors"])
        unittest_cmd = next(c for c in res["suggested_commands"] if "unittest" in c)
        for idx in range(14):
            self.assertIn(f"tests.test_item_{idx:02d}", unittest_cmd)

    def test_over_64_selectors_emit_bounded_batch_and_remaining_selection(self) -> None:
        paths = []
        for idx in range(70):
            rel = f"tests/test_b_{idx:02d}.py"
            (self.project / rel).write_text("import unittest\n", encoding="utf-8")
            paths.append(rel)
        res = next_ver.discover_verification_targets(self.project, paths)
        self.assertEqual(70, len(res["test_selectors"]))
        self.assertEqual(64, len(res["next_verify_batch"]))
        self.assertEqual(6, len(res["remaining_test_selectors"]))
        self.assertEqual([f"test_b_{idx:02d}" for idx in range(64, 70)], res["remaining_test_selectors"])
        self.assertTrue(
            any(o["kind"] == "batch_limit" and o["count"] == 6 for o in res["omissions"])
        )

    def test_unsupported_identifiers_symlinks_missing_and_unmatched_are_exposed(self) -> None:
        (self.project / "tests" / "test_-dash.py").write_text("x = 1\n", encoding="utf-8")
        outside = self.project.parent / "outside.py"
        outside.write_text("raise RuntimeError('must not execute')\n", encoding="utf-8")
        (self.project / "tests" / "test_escape.py").symlink_to(outside)
        (self.project / "scripts").mkdir()
        (self.project / "scripts" / "orphan.py").write_text("x = 1\n", encoding="utf-8")

        res = next_ver.discover_verification_targets(
            self.project,
            [
                "tests/test_-dash.py",
                "tests/test_escape.py",
                "tests/test_deleted.py",
                "scripts/orphan.py",
            ],
        )
        self.assertEqual([], res["test_selectors"])
        reasons = {(o["kind"], o["path"], o["reason"]) for o in res["omissions"]}
        self.assertEqual(
            {
                ("unsupported_test_file", "tests/test_-dash.py", "invalid_selector_identifier"),
                ("unsupported_test_file", "tests/test_escape.py", "escapes_test_directory"),
                ("unsupported_test_file", "tests/test_deleted.py", "missing_or_deleted"),
                ("unmatched_python_file", "scripts/orphan.py", "no_matching_test_file"),
            },
            reasons,
        )

    def test_shell_quoting_protects_special_paths_and_never_executes(self) -> None:
        marker = self.project / "EXECUTED"
        special = f"a;touch {marker.name}.py"
        (self.project / special).write_text(f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n")
        (self.project / "-dash.py").write_text("x = 1\n")
        res = next_ver.discover_verification_targets(self.project, [special, "-dash.py"])
        self.assertFalse(marker.exists())
        py_cmd = next(c for c in res["suggested_commands"] if "py_compile" in c)
        self.assertIn("./-dash.py", py_cmd)
        self.assertIn(f"'{special}'", py_cmd)

    def test_non_python_fallback_preserved(self) -> None:
        (self.project / "Cargo.toml").write_text("[package]\nname='demo'\n", encoding="utf-8")
        res = next_ver.discover_verification_targets(self.project, ["src/lib.rs"])
        self.assertEqual(["cargo test"], res["suggested_commands"])

    def test_active_planning_returns_bound_advice_in_one_call(self):
        selectors = ["t" + str(i) for i in range(65)]
        evidence = self.project / "evidence path"
        context = dict(project=self.project, rules=self.project, evidence_path=evidence, launcher="local tool")
        with patch.object(next_ver.NativeProbe, "available", return_value=False):
            command = next_ver.build_verify_command("local tool", self.project, self.project, evidence, selectors[1:])
        advice = dict(verify_command=command, batch_status=None, suggested_commands=["keep", command])
        plan = dict(next=selectors[1:], remaining=[], commands=["keep"], complete=False, limit=None)
        with patch("agent_verification_receipts.ExecutionReceipts") as reader, patch.object(
                next_ver.NativeProbe, "available", return_value=True), patch.object(
                next_ver.NativeProbe, "request") as probe:
            terminal = dict(test_directory=str(self.project / "tests"), id="a" * 32, successful=True,
                            selectors=["t0"], passed_ids=["t0.case"], passed_selectors=[],
                            pending=False, inputs_sha256="x", pattern="t0")
            start = dict(terminal, successful=False, pending=True, failed_ids=[], ids_complete=False)
            # Pending starts carry pairing metadata, never successful test witnesses.
            sent_start = {k: v for k, v in start.items() if k not in ("passed_ids", "passed_selectors")}
            reader.return_value.history.return_value = [terminal, start]
            for response in (advice, dict(advice, verify_command="wrong"), dict(advice, suggested_commands=[]),
                             dict(advice, suggested_commands=[command, "keep"])):
                probe.reset_mock()
                probe.return_value = dict(coverage=[["t0", "a" * 32]], batch=dict(plan, advice=response))
                state = dict(test_selectors=selectors, omissions=[], suggested_commands=["keep"])
                self.assertTrue(next_ver.reconcile_verify_batches(state, **context))
                self.assertEqual(command, state["verify_command"])
                self.assertEqual(["keep", command], state["suggested_commands"])
                self.assertEqual(1, probe.call_count)
                self.assertEqual("verification-receipt-selection", probe.call_args.args[1])
                self.assertEqual([terminal, sent_start], probe.call_args.args[2]["facts"])
                self.assertEqual(["t0.case"], start["passed_ids"])
                self.assertEqual("local tool", probe.call_args.args[2]["batch"]["advice"]["launcher"])

            from agent_verification_receipts import covered_execution_plan
            for facts, expected in (([terminal, start], {"t0": terminal["id"]}),
                                    ([start, terminal], {}), ([None, terminal], {})):
                probe.return_value = {"coverage": [["t0", "b" * 32]], "batch": plan}
                self.assertEqual(covered_execution_plan(
                    facts, selectors, terminal["test_directory"], {}, admitted_newest=True), (expected, None))

    def test_verify_advice_and_command_dispatch_native_and_reject_malformed(self) -> None:
        evidence = self.project / ".moru" / "preflight.json"
        with (
            patch.object(next_ver.NativeProbe, "available", return_value=True),
            patch.object(next_ver.NativeProbe, "request", return_value={"command": "native-verify-cmd"}) as probe,
        ):
            cmd = next_ver.build_verify_command("/bin/moru-hook", self.project, self.project, evidence, ["test_a"])
            self.assertIn("--test-selector test_a", cmd)
            self.assertEqual(("--completion-probe", "next-verification-advice"), probe.call_args.args[:2])
            self.assertEqual("build_verify_command", probe.call_args.args[2]["kind"])
            probe.return_value = {"command": ""}
            fallback = next_ver.build_verify_command("/bin/moru-hook", self.project, self.project, evidence, ["test_a"])
            self.assertIn("--test-selector test_a", fallback)

        verification = {
            "test_selectors": ["test_a", "test_b"],
            "next_verify_batch": ["test_a"],
            "remaining_test_selectors": ["test_b"],
            "suggested_commands": ["PYTHONPATH=tests:scripts python3 -B -m unittest tests.test_a"],
        }
        native_advice = {
            "verify_command": "native-cmd",
            "suggested_commands": ["native-cmd"],
            "batch_status": "bounded batch 1 (1 of 2 selectors); 1 remaining selectors must also be verified before the tests gate is complete",
        }
        with (
            patch.object(next_ver.NativeProbe, "available", return_value=True),
            patch.object(next_ver.NativeProbe, "request", return_value=native_advice) as probe,
        ):
            out = next_ver.apply_active_verify_advice(
                verification, launcher="/bin/moru-hook", project=self.project, rules=self.project, evidence_path=evidence,
            )
            self.assertEqual(fallback, out)
            self.assertEqual(fallback, verification["verify_command"])
            self.assertEqual([fallback], verification["suggested_commands"])
            self.assertEqual(native_advice["batch_status"], verification["batch_status"])
            self.assertEqual("apply_active_verify_advice", probe.call_args.args[2]["kind"])


if __name__ == "__main__":
    unittest.main()
