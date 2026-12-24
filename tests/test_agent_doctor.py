"""Tests for agent_doctor.py (`doctor` read-only diagnostics)."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import agent_doctor as doctor  # noqa: E402
from support import native_probe_transport  # noqa: E402


class AgentDoctorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state_home = self.root / "state-home"
        env = mock.patch.dict(os.environ, {"MORU_STATE_HOME": str(self.state_home)})
        env.start()
        self.addCleanup(env.stop)
        self.project = self.root / "sample-project"
        self.project.mkdir()
        subprocess.run(["git", "-C", str(self.project), "init", "-q"], check=True)

    def test_nested_build_affects_permissions_without_changing_root_stack(self):
        (self.project / "Cargo.toml").touch()
        child = self.project / "child"
        child.mkdir()
        with mock.patch.object(doctor.NativeProbe, "request", return_value=None):
            before = doctor._permission_count(self.project)
            (child / "build.gradle.kts").touch()
            self.assertEqual(["rust"], doctor.detect_project_stacks(self.project))
            self.assertEqual(before + 4, doctor._permission_count(self.project))
            hidden = self.project / ".hidden"
            hidden.mkdir()
            (hidden / "ignored.py").touch()
            (child / "deep").mkdir()
            (child / "deep" / "ignored.py").touch()
            self.assertEqual(before + 4, doctor._permission_count(self.project))
            (child / "visible.py").touch()
            self.assertEqual(before + 5, doctor._permission_count(self.project))

    def test_linked_python_sources_affect_only_permissions(self):
        (self.project / "build.gradle").touch()
        target = self.root / "linked"
        target.mkdir()
        (target / "child.py").touch()
        with mock.patch.object(doctor.NativeProbe, "request", return_value=None):
            before = doctor._permission_count(self.project)
            (self.project / "link").symlink_to(target, target_is_directory=True)
            self.assertEqual(["gradle"], doctor.detect_project_stacks(self.project))
            self.assertEqual(before + 1, doctor._permission_count(self.project))
            (self.project / "setup.py").touch()
            self.assertEqual(before + 15, doctor._permission_count(self.project))

    def test_node_permission_count_matches_expanded_wildcard_collisions(self):
        from support.project_type_detection import _entries_for_scripts

        candidates = ("", "*", " *", "install", "install *", "install * *", "x", "x *", "x ", "한글")
        for mask in range(1 << len(candidates)):
            names = {name for i, name in enumerate(candidates) if mask & (1 << i)}
            overlaps = sum(name.endswith(" *") and name[:-2] in names for name in names)
            yarn = ("*" in names) + ("install" in names) + bool({"install", "install *"} & names)
            expected = 4 * (2 * len(names) - overlaps) + 18 - yarn
            expanded = _entries_for_scripts([*names, *names])
            self.assertEqual(expected, len(set(expanded)), names)

    def test_active_count_preserves_snapshot_errors(self):
        registry = {"runs": [None, {"state": "paused"}, {"state": "running"}, {"state": "done"}]}
        tasks = {"tasks": [{"state": []}]}
        events = {"events": [None, {"event_type": {"x": 1}}]}
        with mock.patch.object(doctor.NativeProbe, "request", return_value=None):
            for runs, scheduler, error in (
                (registry, tasks, None),
                (registry, {"tasks": [None]}, AttributeError),
                ({"runs": [{"state": []}]}, tasks, TypeError),
            ):
                with mock.patch("agent_observability.read_json_object", side_effect=[runs, scheduler, events]):
                    if error:
                        with self.assertRaises(error):
                            doctor._active_run_count(self.project)
                    else:
                        self.assertEqual(2, doctor._active_run_count(self.project))

    def test_manifest_presence_and_cross_directory_script_duplicates(self):
        with mock.patch.object(doctor.NativeProbe, "request", return_value=None):
            baseline = doctor._permission_count(self.project)
            (self.project / "package.json").write_text("{}")
            self.assertEqual(baseline + 18, doctor._permission_count(self.project))
            for folder in ("one", "two"):
                child = self.project / folder
                child.mkdir()
                (child / "package.json").write_text('{"scripts":{"test":"ignored"}}')
                self.assertEqual(baseline + 26, doctor._permission_count(self.project))

    def test_node_children_still_count_after_gradle_and_python_are_known(self):
        (self.project / "build.gradle").touch()
        (self.project / "pyproject.toml").touch()
        with mock.patch.object(doctor.NativeProbe, "request", return_value=None):
            baseline = doctor._permission_count(self.project)
            for folder in ("one", "two", "node_modules", "build"):
                child = self.project / folder
                child.mkdir()
                (child / "package.json").write_text(json.dumps({"scripts": {folder: "ignored"}}))
            self.assertEqual(baseline + 34, doctor._permission_count(self.project))

    def test_legacy_script_sequences_count_once_per_distinct_name(self):
        manifest = self.project / "package.json"
        with mock.patch.object(doctor.NativeProbe, "request", return_value=None):
            baseline = doctor._permission_count(self.project)
            for scripts, size in ((["z", "z", "한"], 34), ("한a한", 34), ([], 18),
                                  (["test"] * 4096, 26), ("🙂한🙂", 34)):
                manifest.write_bytes(b"{\r\n" + json.dumps({"scripts": scripts}).encode()[1:-1] + b"\r}")
                self.assertEqual(baseline + size, doctor._permission_count(self.project))
            manifest.write_text('{"scripts":null}')
            with self.assertRaises(TypeError):
                doctor._permission_count(self.project)

    def test_node_command_text_is_opaque_to_permission_counts(self):
        manifest = self.project / "package.json"
        with mock.patch.object(doctor.NativeProbe, "request", return_value=None):
            baseline = doctor._permission_count(self.project)
            manifest.write_text(json.dumps({"scripts": {"test": "7" * 641}}))
            self.assertEqual(baseline + 26, doctor._permission_count(self.project))
            manifest.write_text('{"scripts":')
            self.assertEqual(baseline, doctor._permission_count(self.project))

    def test_missing_pointer_warning_follows_launcher_warning(self):
        from support import stable_launcher

        launcher = self.root / "launcher"
        pointer = self.root / "pointer"
        with (
            mock.patch.object(stable_launcher, "stable_launcher_path", return_value=launcher),
            mock.patch.object(stable_launcher, "stable_root_pointer_path", return_value=pointer),
            mock.patch("support.native_launcher_install.artifact_plan", return_value=None),
            mock.patch.object(stable_launcher, "_launcher_script_text", return_value="expected"),
        ):
            self.assertIn("stable launcher", stable_launcher.stable_launcher_issue(self.project))
            launcher.write_text("expected")
            launcher.chmod(0o755)
            self.assertIn("root pointer", stable_launcher.stable_launcher_issue(self.project))
            pointer.write_text(f"{self.project.resolve()}\n" + " " * 4096)
            self.assertIn("root pointer", stable_launcher.stable_launcher_issue(self.project))
            pointer.write_text(f"{self.project.resolve()}\n")
            self.assertEqual("", stable_launcher.stable_launcher_issue(self.project))

    def test_detect_project_stacks_identifies_manifests(self) -> None:
        self.assertEqual([], doctor.detect_project_stacks(self.project))
        (self.project / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
        (self.project / "package.json").write_text('{"scripts":{"test":"jest"}}\n', encoding="utf-8")
        self.assertEqual(["node", "python"], doctor.detect_project_stacks(self.project))

    def test_doctor_reports_missing_agents_and_legacy_state_without_mutating(self) -> None:
        (self.project / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
        report = doctor.inspect_project_health(self.project)
        self.assertEqual(str(self.project.resolve()), report["project"])
        self.assertIn("python", report["stacks"])
        self.assertFalse(report["instructions"]["agents_md_present"])
        self.assertTrue(any("repo-agents-routing.md" in rec for rec in report["recommendations"]))
        self.assertFalse((self.project / "AGENTS.md").exists())

    def test_cli_markdown_and_json_modes(self) -> None:
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            code = doctor.main(["--project", str(self.project), "--format", "json"])
        self.assertEqual(0, code)
        payload = json.loads(out.getvalue())
        self.assertEqual(str(self.project.resolve()), payload["project"])
        self.assertEqual(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n", out.getvalue())

    def test_json_fallback_preserves_unicode_and_escaping(self):
        project = self.project / '한글 "project"'
        project.mkdir()
        with mock.patch.object(doctor.NativeProbe, "request", return_value=None):
            report, text = doctor._project_health_report(project, doctor.ROOT, output_format="json")
        self.assertIn(r'한글 \"project\"', text)
        self.assertEqual(json.dumps(report, ensure_ascii=False, sort_keys=True), text)


class DoctorChecksTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        self.directory = self.project / "memory"
        self.today = date(2026, 12, 12)
        self.facts = {
            "files": {"stacks": ["rust"], "instructions": {
                "agents_md_present": True, "managed_routing_block": False,
            }},
            "permissions": 8, "active_runs": 2,
        }
        self.memory = {"active_records": 4, "expired_or_due": 1, "unreadable": 0}
        self.replies = {"doctor-project-checks": {"facts": self.facts, "memory": self.memory}}
        self.calls = []

    def inspect(self, *, tomorrow=None, encoding="UTF-8", output_format=None):
        def request(protocol, operation, payload):
            self.assertEqual("--completion-probe", protocol)
            self.calls.append((operation, payload))
            return self.replies.get(operation)

        with (
            mock.patch.object(doctor.NativeProbe, "request", side_effect=request),
            mock.patch.object(doctor.NativeProbe, "available", return_value=True),
            mock.patch.object(doctor, "project_memory_store", return_value=self.directory),
            mock.patch.object(doctor.NativeCards, "count_open", return_value=3) as cards,
            mock.patch.object(doctor, "repository_key", return_value="a" * 24),
            mock.patch.object(doctor.locale, "getpreferredencoding", return_value=encoding),
            mock.patch.object(doctor, "stable_launcher_issue", return_value=""),
            mock.patch.object(doctor, "date") as clock,
        ):
            self.cards = cards
            clock.today.side_effect = [self.today, *([tomorrow or self.today] * 4)]
            if output_format:
                return doctor._project_health_report(self.project, doctor.ROOT, output_format=output_format)
            return doctor.inspect_project_health(self.project)

    def test_report_batches_project_and_memory_reads_once(self):
        report = self.inspect()
        self.assertEqual(["doctor-project-checks", "doctor-report"], [name for name, _ in self.calls])
        output = self.calls[0][1]["output"]
        self.assertEqual({
            "rules": report["rules"], "active_state_dir": report["state"]["active_state_dir"],
            "launchers": report["launchers"], "format": None,
            "routing_template": str(doctor.ROOT / "templates" / "repo-agents-routing.md"),
        }, output)
        self.assertEqual({
            "project": str(self.project), "repo": "a" * 24, "output": output,
            "memory": {"path": str(self.directory), "today": self.today.isoformat(),
                       "unicode": doctor.unicodedata.unidata_version, "statuses": sorted(doctor.RECALLABLE_STATUSES)},
        }, self.calls[0][1])
        self.assertEqual(["rust"], report["stacks"])
        self.assertEqual(8, report["detected_permission_count"])
        self.assertEqual(2, report["state"]["active_runs"])
        self.assertEqual(3, report["state"]["open_work_cards"])
        self.assertEqual(self.memory, report["state"]["project_memory"])

    def test_complete_report_reuses_checks_for_library_and_cli(self):
        expected = self.inspect()
        for fmt, text in ((None, None), ("json", json.dumps(expected, ensure_ascii=False, sort_keys=True)),
                          ("markdown", doctor._render_markdown_doctor(expected))):
            with self.subTest(fmt=fmt):
                self.calls.clear()
                self.replies["doctor-project-checks"].update(
                    open_cards=3, preview={"report": expected, "rendered": text},
                )
                with mock.patch.object(doctor, "_assemble_report_python", side_effect=AssertionError("replay")):
                    self.assertEqual((expected, text) if fmt else expected, self.inspect(output_format=fmt))
                self.assertEqual(["doctor-project-checks"], [name for name, _ in self.calls])
                self.assertEqual(fmt, self.calls[0][1]["output"]["format"])
                self.cards.assert_not_called()

    def test_unbound_preview_retries_only_report(self):
        report = self.inspect()
        bad = (
            {"project": "foreign"}, {"state": {**report["state"], "open_work_cards": 5}},
            {"instructions": {**report["instructions"], "agents_md_present": 1}},
            {"status": "attention"}, {"recommendations": ["stale"]}, {"extra": 1},
        )
        for change in bad:
            with self.subTest(change=change):
                self.calls.clear()
                self.replies["doctor-project-checks"].update(
                    open_cards=3, preview={"report": {**report, **change}, "rendered": None},
                )
                self.assertEqual(report, self.inspect())
                self.assertEqual(["doctor-project-checks", "doctor-report"], [name for name, _ in self.calls])
                self.cards.assert_not_called()

    def test_preview_cannot_replace_stale_memory_or_emit_foreign_json(self):
        report = self.inspect()
        self.replies["doctor-project-checks"].update(
            open_cards=3, preview={"report": report, "rendered": '{"project":"other"}'},
        )
        self.calls.clear()
        self.assertEqual(report, json.loads(self.inspect(output_format="json")[1]))
        self.assertEqual("doctor-report", self.calls[-1][0])
        self.replies["doctor-project-checks"]["preview"]["rendered"] = None
        with mock.patch.object(doctor, "project_memory_scan", return_value=([], 2)), mock.patch.object(
            doctor, "project_memory_findings", return_value={},
        ):
            refreshed = self.inspect(tomorrow=date(2026, 12, 13))
        self.assertEqual(2, refreshed["state"]["project_memory"]["unreadable"])
        self.assertEqual("doctor-report", self.calls[-1][0])

    def test_same_header_cannot_hide_truncated_or_stale_markdown(self):
        report = self.inspect()
        text = doctor._render_markdown_doctor(report)
        for bad in (text.split("\n")[0] + "\n", text + "\n", text.replace("active runs: 2", "active runs: 5"),
                    text.replace("1 record(s)", "7 record(s)")):
            self.assertNotEqual(bad, text)
            self.calls.clear()
            self.replies["doctor-project-checks"].update(
                open_cards=3, preview={"report": report, "rendered": bad},
            )
            self.assertEqual((report, text), self.inspect(output_format="markdown"))
            self.assertEqual(["doctor-project-checks", "doctor-report"], [name for name, _ in self.calls])

    def test_card_count_is_independently_validated(self):
        for value in (0, 3, None, True, -1, "4"):
            with self.subTest(value=value):
                self.replies["doctor-project-checks"]["open_cards"] = value
                valid = type(value) is int and value >= 0
                self.assertEqual(value if valid else 3, self.inspect()["state"]["open_work_cards"])
                self.assertEqual(0 if valid else 1, self.cards.call_count)

    def test_unsupported_batch_keeps_individual_probes(self):
        self.replies = {"doctor-project-facts": self.facts, "doctor-memory": self.memory}
        self.assertEqual(self.memory, self.inspect()["state"]["project_memory"])
        self.assertEqual(["doctor-project-checks", "doctor-project-facts", "doctor-memory", "doctor-report"],
                         [name for name, _ in self.calls])

    def test_partial_project_counts_retry_only_missing_reads(self):
        for permissions, runs in ((None, 0), (0, None), (None, None)):
            with self.subTest(permissions=permissions, runs=runs):
                self.replies["doctor-project-checks"].update(
                    facts={**self.facts, "permissions": permissions, "active_runs": runs}, open_cards=0,
                )
                with (
                    mock.patch.object(doctor, "_inspect_project_files", side_effect=AssertionError("rescan")),
                    mock.patch.object(doctor, "_permission_count", return_value=8) as permission_read,
                    mock.patch.object(doctor, "_active_run_count", return_value=2) as run_read,
                ):
                    report = self.inspect()
                self.assertEqual(["rust"], report["stacks"])
                self.assertEqual(8 if permissions is None else 0, report["detected_permission_count"])
                self.assertEqual(2 if runs is None else 0, report["state"]["active_runs"])
                self.assertEqual(int(permissions is None), permission_read.call_count)
                self.assertEqual(int(runs is None), run_read.call_count)
                self.cards.assert_not_called()

    def test_only_explicit_file_decline_preserves_native_counts(self):
        for files in (None, {}, False):
            with self.subTest(files=files):
                self.replies["doctor-project-checks"].update(
                    facts={**self.facts, "files": files}, open_cards=0,
                )
                with (
                    mock.patch.object(doctor, "_inspect_project_files", return_value=(["go"], True, False)) as scan,
                    mock.patch.object(doctor, "_permission_count", return_value=3) as permissions,
                    mock.patch.object(doctor, "_active_run_count", return_value=0) as runs,
                ):
                    report = self.inspect()
                scan.assert_called_once()
                self.assertEqual(["go"], report["stacks"])
                self.assertEqual(8 if files is None else 3, report["detected_permission_count"])
                self.assertEqual(2 if files is None else 0, report["state"]["active_runs"])
                self.assertEqual(int(files is not None), permissions.call_count)
                self.assertEqual(int(files is not None), runs.call_count)

    def test_declined_or_malformed_project_counts_do_not_discard_valid_memory(self):
        for facts in (None, {**self.facts, "active_runs": True}):
            self.replies["doctor-project-checks"]["facts"] = facts
            with (
                mock.patch.object(doctor, "_inspect_project_files", return_value=(["node"], False, False)),
                mock.patch.object(doctor, "_permission_count", return_value=5),
                mock.patch.object(doctor, "_active_run_count", return_value=0),
            ):
                report = self.inspect()
            self.assertEqual(["node"], report["stacks"])
            self.assertEqual(self.memory, report["state"]["project_memory"])
        self.assertEqual(["doctor-project-checks", "doctor-report"] * 2, [name for name, _ in self.calls])

    def test_stale_or_invalid_memory_rechecks_only_memory(self):
        tomorrow = date(2026, 12, 13)
        for memory, expected_day in ((self.memory, tomorrow), ({**self.memory, "unreadable": -1}, self.today)):
            self.replies["doctor-project-checks"]["memory"] = memory
            with (
                mock.patch.object(doctor, "project_memory_scan", return_value=([], 2)),
                mock.patch.object(doctor, "project_memory_findings", return_value={}) as findings,
            ):
                report = self.inspect(tomorrow=expected_day)
            findings.assert_called_once_with([], 2, today=expected_day)
            self.assertEqual(2, report["state"]["project_memory"]["unreadable"])
            self.assertEqual(8, report["detected_permission_count"])
        self.assertEqual(["doctor-project-checks", "doctor-report"] * 2, [name for name, _ in self.calls])

    def test_non_utf8_project_keeps_python_permission_detection(self):
        self.replies["doctor-memory"] = self.memory
        with (
            mock.patch.object(doctor, "_inspect_project_files", return_value=([], False, False)),
            mock.patch.object(doctor, "_active_run_count", return_value=0),
            mock.patch.object(doctor, "detect_project_permissions", return_value=["one"]),
        ):
            self.assertEqual(1, self.inspect(encoding="ascii")["detected_permission_count"])
        self.assertEqual(["doctor-memory", "doctor-report"], [name for name, _ in self.calls])

    def test_batch_drops_ambient_credentials(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.project), "UNRELATED": "fixture"}, clear=True):
            env = native_probe_transport._process_environment("--completion-probe", "doctor-project-checks")
        self.assertEqual({"HOME", "MORU_HOME"}, set(env))


if __name__ == "__main__":
    unittest.main()
