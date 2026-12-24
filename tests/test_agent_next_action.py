"""Tests for agent_next_action.py (`next` step advisor and verification target discovery)."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import agent_next_action as next_action  # noqa: E402


class AgentNextActionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = mock.patch.dict(os.environ, {"MORU_STATE_HOME": str(self.root / "state-home")})
        env.start()
        self.addCleanup(env.stop)
        self.project = self.root / "project"
        self.project.mkdir()
        subprocess.run(["git", "-C", str(self.project), "init", "-q"], check=True)
        subprocess.run(
            ["git", "-C", str(self.project), "-c", "user.email=t@example.com", "-c", "user.name=t",
             "commit", "-q", "--allow-empty", "-m", "init"],
            check=True,
        )

    def test_no_active_run_recommends_start(self) -> None:
        info = next_action.inspect_next_action(self.project)
        self.assertEqual("no_active_run", info["status"])
        self.assertEqual("start", info["next_step"])
        self.assertIn("start --project", info["copyable_command"])

    def test_active_run_progresses_from_tests_to_review_to_closeout(self) -> None:
        run_id = "a" * 32
        run_dir = self.project / ".moru" / "runs" / run_id
        run_dir.mkdir(parents=True)
        preflight_path = run_dir / "preflight.json"
        preflight = {
            "agent_run_id": run_id,
            "work": {"id": "b" * 32},
            "route": {
                "command": "small-change",
                "gates": ["tests", "review hook", "retrospective check"],
                "required_docs": ["common/skills/agent-operating-skill/SKILL.md"],
            },
        }
        preflight_path.write_text(json.dumps(preflight), encoding="utf-8")

        step1 = next_action.inspect_next_action(self.project, evidence=preflight_path)
        self.assertEqual("active_run", step1["status"])
        self.assertEqual("record_pre_review_gates", step1["next_step"])
        self.assertIn("gate-batch", step1["copyable_command"])
        self.assertIn('"gate":"tests"', step1["copyable_command"])

        from agent_gate_evidence import record_gate_evidence
        record_gate_evidence(
            evidence_path=preflight_path,
            preflight=preflight,
            gate="tests",
            evidence="passed",
            fields={"check": "unittest", "result": "1 passed"},
        )
        step2 = next_action.inspect_next_action(self.project, evidence=preflight_path)
        self.assertEqual("review", step2["next_step"])
        self.assertIn("review --project", step2["copyable_command"])

    def test_closeout_command_leaves_outcomes_for_the_agent(self) -> None:
        command = next_action._build_gate_batch_command(
            "L", self.project, self.project / "preflight.json",
            ["retrospective check"], ["bugfix_debugging"],
        )
        record = json.loads(command.split("--gate-record '", 1)[1].rstrip("'"))[0]
        self.assertEqual("bugfix_debugging", record["fields"]["skills_checked"])
        self.assertEqual("<no_reusable_gap|no_skill_used|reusable_gap>", record["fields"]["outcome"])
        self.assertEqual("<not_needed|recorded>", record["fields"]["observation"])
        self.assertIn("alignment_evidence", record["fields"])
        self.assertIn("causal_assessment", record["fields"])
        self.assertIn("learning_decision", record["fields"])
        self.assertEqual("<SUCCESS or FAIL>", record["status"])

    def test_another_sessions_registered_run_is_not_selected(self) -> None:
        run_dir = self.project / ".moru" / "runs" / ("c" * 32)
        run_dir.mkdir(parents=True)
        (run_dir / "preflight.json").write_text("{}", encoding="utf-8")
        (self.project / ".moru" / "preflight.json").write_text("{}", encoding="utf-8")
        with mock.patch.object(next_action, "runtime_session", return_value={}):
            info = next_action.inspect_next_action(self.project)
        self.assertEqual("no_active_run", info["status"])
        self.assertIn("--rules", info["copyable_command"])
        self.assertIn("--command <route>", info["copyable_command"])

    def test_status_target_probe_binds_rename_and_uses_one_git_read(self):
        from agent_next_verification import NativeProbe
        status = "?? tests/test_a.py\nR  old.py -> a.py\n?? .moru/state\n M a.py\n"
        paths = ["a.py", "tests/test_a.py"]
        (self.project / "tests").mkdir()
        (self.project / paths[1]).write_text("", encoding="utf-8")
        with mock.patch.object(NativeProbe, "available", return_value=False):
            expected = next_action.suggest_verification_targets(self.project, paths)
        for reply in (expected, None, {**expected, "changed_paths": ["old.py"]}):
            with mock.patch.object(next_action, "run_git", return_value=subprocess.CompletedProcess(
                    [], 0, status)) as git, mock.patch.object(NativeProbe, "available", return_value=True), \
                    mock.patch.object(NativeProbe, "request", return_value=reply) as probe:
                self.assertEqual(expected, next_action.suggest_verification_targets(self.project))
                git.assert_called_once()
                probe.assert_called_once_with("--completion-probe", "next-verification-targets",
                                              {"project": str(self.project.resolve()), "porcelain": status})

    def test_suggest_verification_targets_maps_python_files_to_matching_tests(self) -> None:
        (self.project / "scripts").mkdir()
        (self.project / "tests").mkdir()
        (self.project / "scripts" / "foo_bar.py").write_text("x = 1\n", encoding="utf-8")
        (self.project / "tests" / "test_foo_bar.py").write_text("import unittest\n", encoding="utf-8")

        ver = next_action.suggest_verification_targets(self.project)
        self.assertIn("tests.test_foo_bar", ver["matched_test_modules"])
        self.assertIn("test_foo_bar", ver["test_selectors"])
        self.assertTrue(any("py_compile" in cmd for cmd in ver["suggested_commands"]))
        self.assertTrue(any("tests.test_foo_bar" in cmd for cmd in ver["suggested_commands"]))

    def test_active_tests_gate_connects_to_verify_runner_with_directory_relative_selectors(self) -> None:
        (self.project / "tests" / "pkg").mkdir(parents=True)
        (self.project / "tests" / "pkg" / "test_sub.py").write_text("import unittest\n", encoding="utf-8")
        (self.project / "scripts").mkdir()
        (self.project / "scripts" / "foo.py").write_text("x = 1\n", encoding="utf-8")
        (self.project / "tests" / "test_foo.py").write_text("import unittest\n", encoding="utf-8")

        run_id = "d" * 32
        run_dir = self.project / ".moru" / "runs" / run_id
        run_dir.mkdir(parents=True)
        preflight_path = run_dir / "preflight.json"
        preflight = {
            "agent_run_id": run_id,
            "rules": str(self.project),
            "work": {"id": "e" * 32},
            "route": {
                "command": "small-change",
                "gates": ["tests", "review hook", "retrospective check"],
                "required_docs": [],
            },
        }
        preflight_path.write_text(json.dumps(preflight), encoding="utf-8")

        info = next_action.inspect_next_action(self.project, evidence=preflight_path)
        self.assertEqual("verify", info["next_step"])
        self.assertIn(" verify ", info["copyable_command"])
        self.assertIn("--test-selector pkg.test_sub", info["copyable_command"])
        self.assertIn("--test-selector test_foo", info["copyable_command"])
        self.assertNotIn("--test-selector tests.", info["copyable_command"])
        self.assertFalse(any("unittest " in c for c in info["verification"]["suggested_commands"]))
        self.assertIn("do not prove full-suite", info["verification"]["coverage_note"])

    def test_active_tests_gate_over_64_emits_bounded_batch_and_remaining(self) -> None:
        (self.project / "tests").mkdir()
        for idx in range(68):
            (self.project / "tests" / f"test_n_{idx:02d}.py").write_text("import unittest\n", encoding="utf-8")
        run_id = "f" * 32
        run_dir = self.project / ".moru" / "runs" / run_id
        run_dir.mkdir(parents=True)
        preflight_path = run_dir / "preflight.json"
        preflight_path.write_text(
            json.dumps({
                "agent_run_id": run_id,
                "rules": str(self.project),
                "work": {"id": "a" * 32},
                "route": {"command": "small-change", "gates": ["tests", "review hook"], "required_docs": []},
            }),
            encoding="utf-8",
        )

        info = next_action.inspect_next_action(self.project, evidence=preflight_path)
        self.assertEqual("verify", info["next_step"])
        self.assertEqual(64, info["copyable_command"].count("--test-selector"))
        self.assertEqual(4, len(info["verification"]["remaining_test_selectors"]))
        self.assertIn("4 remaining selectors", info["verification"]["batch_status"])
        rendered = next_action.render_next_markdown(info)
        self.assertIn("remaining test selectors beyond 64-selector batch (4)", rendered)

    def test_active_discovery_checks_advice_and_does_not_retry_legacy_or_declined_replies(self):
        import agent_next_verification as verification

        (self.project / "tests").mkdir()
        (self.project / "tests/test_one.py").touch()
        evidence = self.project / ".moru" / "runs" / ("e" * 32) / "preflight.json"
        evidence.parent.mkdir(parents=True)
        rules = str(self.root / "rules' folder")
        preflight = {"rules": rules, "route": {"gates": ["tests", "review hook"], "required_docs": []}}
        evidence.write_text(json.dumps(preflight), encoding="utf-8")
        status = "R  old.py -> tests/test_one.py\n?? .moru/local.py\n"
        context = {"launcher": "local hook", "rules": rules, "evidence_path": str(evidence.resolve())}
        with mock.patch.object(next_action, "stable_launcher_path", return_value="local hook"), \
             mock.patch.object(next_action, "_read_status", return_value=status) as read, \
             mock.patch.object(verification, "NativeProbe") as probe:
            probe.available.return_value = False
            plain = next_action.suggest_verification_targets(self.project)
            expected = next_action.inspect_next_action(self.project, evidence=evidence)
            self.assertEqual("verify", expected["next_step"])
            command = expected["copyable_command"]
            self.assertIn("'local hook' verify", command)
            self.assertIn("--test-selector test_one", command)
            commands = expected["verification"]["suggested_commands"]
            advice = {"verify_command": command, "suggested_commands": commands, "batch_status": None}
            combined = dict(plain, advice=advice)
            probe.available.return_value = True
            probe.request.return_value = combined
            with mock.patch.object(verification, "_local_targets", side_effect=AssertionError), \
                 mock.patch.object(verification, "apply_active_verify_advice",
                                   wraps=verification.apply_active_verify_advice) as apply:
                self.assertEqual(expected, next_action.inspect_next_action(self.project, evidence=evidence))
                probe.request.assert_called_once()
                self.assertEqual(advice, apply.call_args.kwargs["prepared"])
            for reply in (plain, None, dict(plain, advice=None), dict(plain, advice=["bad"]),
                          dict(combined, changed_paths=["old.py"]), dict(combined, next_verify_batch=[]),
                          dict(plain, advice=dict(advice, verify_command=command + " --other")),
                          dict(plain, advice=dict(advice, suggested_commands=[command])),
                          dict(plain, advice=dict(advice, batch_status="stale"))):
                with self.subTest(reply=reply):
                    read.reset_mock()
                    probe.request.reset_mock()
                    probe.request.return_value = reply
                    self.assertEqual(expected, next_action.inspect_next_action(self.project, evidence=evidence))
                    read.assert_called_once_with(self.project.resolve())
                    probe.request.assert_called_once_with("--completion-probe", "next-verification-targets", {
                        "project": str(self.project.resolve()), "porcelain": status, "active": context,
                    })
            # An existing tests receipt keeps its scope even when tests are discoverable.
            with mock.patch("agent_gate_evidence.merge_gate_evidence_from_ledger",
                            return_value=({"tests": "success"}, [])):
                probe.request.reset_mock()
                probe.request.return_value = plain
                reviewed = next_action.inspect_next_action(self.project, evidence=evidence)
                self.assertEqual("review", reviewed["next_step"])
                self.assertEqual(plain, reviewed["verification"])
                probe.request.assert_called_once()
                self.assertNotIn("active", probe.request.call_args.args[2])

    def test_active_advice_is_ignored_before_large_selection_reconciliation(self):
        import agent_next_verification as verification

        (self.project / "tests").mkdir()
        paths = [f"tests/test_{i:02}.py" for i in range(65)]
        for path in paths:
            (self.project / path).touch()
        context = {"launcher": "local hook", "rules": "/rules", "evidence_path": "/preflight"}
        with mock.patch.object(verification, "NativeProbe") as probe:
            for count in (64, 65):
                probe.available.return_value = False
                plain = next_action.suggest_verification_targets(self.project, paths[:count])
                probe.available.return_value = True
                probe.request.reset_mock()
                probe.request.return_value = dict(plain, advice={"verify_command": "stale"})
                result = next_action.suggest_verification_targets(self.project, paths[:count], active=context)
                probe.request.assert_called_once()
                if count == 64:
                    self.assertEqual(64, result["verify_command"].count("--test-selector "))
                    self.assertNotIn("advice", result)
                else:
                    self.assertEqual(plain, result)

    def test_cli_json_and_markdown_outputs(self) -> None:
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            self.assertEqual(0, next_action.main(["--project", str(self.project), "--format", "json"]))
        data = json.loads(out.getvalue())
        self.assertEqual("no_active_run", data["status"])


if __name__ == "__main__":
    unittest.main()
