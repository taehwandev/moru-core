"""Synthetic, isolated workflow entrypoints. No installation or live prompt data."""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from native_pretool_support import PROJECT, environment, result
from support.native_probe_transport import NativeProbe
from support.native_source_inputs import pretool_contract
from support.stable_launcher import _launcher_script_text


class PythonEntryTests(unittest.TestCase):
    def test_python_owners_skip_probes_even_inside_an_existing_process(self):
        import agent_inprocess
        import workflow
        import workflow_route

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            env = environment(base)
            Path(env["HOME"]).mkdir()
            project = base / "sample"
            project.mkdir()
            (project / "AGENTS.md").write_text("synthetic project\n")
            env["MORU_NO_VALIDATE_CACHE"] = "1"
            with patch.dict(os.environ, env, clear=True), patch.object(
                NativeProbe, "request", side_effect=AssertionError("unexpected probe")
            ), redirect_stdout(io.StringIO()) as out:
                self.assertFalse(workflow_route.resolve_docs("triage", None, [], advisory=True)["missing"])
                self.assertEqual(0, workflow.main(["route", "triage", "--advisory"]))
                self.assertEqual(0, workflow.main(["validate"]))
                self.assertEqual(0, agent_inprocess.run_workflow_validate(PROJECT)["returncode"])
                entry = runpy.run_path(str(PROJECT / "scripts/agent-entry.py"))
                self.assertEqual(0, entry["main"](["--cwd", str(project), "--request", "inspect"]))
                self.assertIn("status: selected", out.getvalue())
                self.assertFalse(NativeProbe.suppressed())

    def test_nested_decline_precedes_memo_and_restores_the_caller(self):
        request = ("--workflow-query-probe", "doc-modal-digest", {"digests": ["a" * 64], "minimum": 2})
        reply = subprocess.CompletedProcess([], 0, b'{"schema_version":1,"result":{"winner":""}}', b"")
        with patch.dict("support.native_probe_transport._READ_MEMO", clear=True), \
                patch.object(NativeProbe, "_invoke", return_value=reply) as invoke:
            self.assertEqual(NativeProbe.request(*request), {"winner": ""})
            invoke.assert_called_once()
            invoke.reset_mock()
            with self.assertRaises(ValueError), NativeProbe.python_only():
                with NativeProbe.python_only():
                    self.assertFalse(NativeProbe.available())
                self.assertIsNone(NativeProbe.request(*request))
                raise ValueError("synthetic failure")
            self.assertFalse(NativeProbe.suppressed())
            self.assertEqual(NativeProbe.request(*request), {"winner": ""})
            invoke.assert_not_called()


@unittest.skipUnless(os.environ.get("MORU_WORKFLOW_TEST_BINARY"), "run the workflow_advisory Cargo test")
class AdvisoryLauncherTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "rules"
        self.project = self.base / "project space 한글"
        self.project.mkdir()
        (self.project / ".moru").mkdir()
        (self.project / "AGENTS.md").write_text("synthetic project\n")
        sources, directories = pretool_contract(PROJECT)
        for directory in directories:
            (self.root / directory).mkdir(parents=True, exist_ok=True)
        for name in [*sources, "AGENTS.md", "index.md", "workflow-doc-surfaces.json"]:
            shutil.copyfile(PROJECT / name, self.root / name)
        for area in ("common", "workflows"):
            for path in (PROJECT / area / "skills").rglob("*.md"):
                target = self.root / path.relative_to(PROJECT)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
        (self.root / ".moru").mkdir()
        self.env = environment(self.base, self.root)
        directory = Path(self.env["HOME"]) / ".moru/bin"
        directory.mkdir(parents=True)
        self.launcher = directory / "moru-hook"
        self.launcher.write_text(_launcher_script_text(native=True))
        self.launcher.chmod(0o755)
        (directory.parent / "moru-root").write_text(str(self.root) + "\n")
        binary = Path(os.environ["MORU_WORKFLOW_TEST_BINARY"])
        self.assertTrue(binary.is_file(), "run the workflow_advisory Cargo integration test")
        (directory / "moru-hook-native").symlink_to(binary.resolve())
        self.marker = self.base / "invocations"
        self.shim = self.base / "python3"
        self.env["PATH"] = str(self.base) + os.pathsep + self.env["PATH"]
        self.cache = self.root / ".moru/cache/pointer-entrypoints.json"

    def call(self, args, backend, *, deny=False, data=b""):
        self.marker.write_bytes(b"")
        action = "exit 93" if deny else f'exec {shlex.quote(sys.executable)} "$@"'
        self.shim.write_text(f"#!/bin/sh\nprintf P >> {shlex.quote(str(self.marker))}\n{action}\n")
        self.shim.chmod(0o755)
        done = subprocess.run([self.launcher, "workflow", "route", *args], cwd=self.project,
                              env=dict(self.env, MORU_LAUNCHER_BACKEND=backend),
                              input=data, capture_output=True, timeout=15)
        self.assertEqual(b"" if deny else b"P", self.marker.read_bytes(), args)
        return result(done)

    def state(self):
        return {p.relative_to(self.base): p.read_bytes()
                for root in (self.root / ".moru", self.project / ".moru", self.base / "state", self.base / "home")
                for p in root.rglob("*") if p.is_file() and not p.is_symlink()}

    def test_warm_advisory_without_python(self):
        for profile in (None, "core", "advanced"):
            if profile:
                self.env["MORU_WORKFLOW_PROFILE"] = profile
            for args in (["triage", "--advisory"], ["analysis", "--advisory", "--format", "markdown"],
                         ["triage", "--advisory", "--format=markdown"]):
                with self.subTest(profile=profile, args=args):
                    expected = self.call(args, "python")
                    self.assertEqual(0, expected[0])
                    self.assertIn(b"## Read First", expected[1])
                    state = self.state()
                    for backend in ("auto", "rust"):
                        self.assertEqual(expected, self.call(args, backend, deny=True))
                        self.assertEqual(state, self.state())

    def test_uncertain_and_rejected_arguments_replay_once(self):
        plain = ["triage", "--advisory"]
        self.call(plain, "python")
        for args, code in [
            (plain + ["--request-classified"], 2),
            (plain + ["--format", "bogus"], 2),
            (plain + ["--format"], 2),
            (plain + ["--format=json"], 0),
            (plain + ["--project", str(self.project)], 0),
            (["build", "--request", "synthetic"], 2),
            (["triage", "--request-classified"], 2),
        ]:
            with self.subTest(args=args):
                expected = self.call(args, "python")
                self.assertEqual(code, expected[0])
                state = self.state()
                self.assertEqual(expected, self.call(args, "rust"))
                self.assertEqual(state, self.state())

    def test_cold_cache_state_and_hook_stdin(self):
        args = ["triage", "--advisory"]
        first = self.call(args, "auto")
        state = self.state()
        self.cache.rename(self.base / "first-cache")
        self.assertEqual(first, self.call(args, "python"))
        self.assertEqual(state, self.state())
        hook = [*args, "--hook-stdin"]
        data = b'{"session_id":"sample-session"}\n'
        expected = self.call(hook, "python", data=data)
        state = self.state()
        (self.project / ".moru/cache/advisory-route.json").rename(self.base / "receipt")
        self.assertEqual(expected, self.call(hook, "auto", data=data))
        self.assertEqual(state, self.state())
        self.assertEqual((0, b"", b""), self.call(hook, "auto", data=data))

    def test_policy_drift_and_missing_required_document_never_get_native_success(self):
        args = ["triage", "--advisory"]
        self.call(args, "python")
        rules = self.root / "workflow-doc-surfaces.json"
        rules.write_text('{"schema_version": 42}')
        expected = self.call(args, "python")
        self.assertEqual(2, expected[0])
        self.assertEqual(expected, self.call(args, "auto"))
        rules.write_text('{"schema_version":1,"request_intents":[],"project_signals":[{"request_not":["["]}]}')
        expected = self.call(args, "python")
        self.assertNotEqual(0, expected[0])
        self.assertEqual(expected, self.call(args, "auto"))
        shutil.copyfile(PROJECT / rules.name, rules)
        guide = self.root / "common/skills/agent-operating-skill/SKILL.md"
        guide.rename(self.base / "missing")
        expected = self.call(args, "python")
        self.assertEqual(1, expected[0])
        self.assertIn(b"Missing Documents", expected[1])
        self.assertEqual(expected, self.call(args, "auto"))

    def test_stale_cache_and_changed_required_links(self):
        args = ["triage", "--advisory"]
        self.call(args, "python")
        old = self.cache.read_bytes()
        guide = self.root / "common/skills/agent-operating-skill/SKILL.md"
        guide.write_text(guide.read_text().replace("---\n", "---\nrequires: index.md\n", 1))
        expected = self.call(args, "python")
        self.assertIn(b"index.md", expected[1])
        state = self.state()
        self.cache.write_bytes(old)
        self.assertEqual(expected, self.call(args, "auto"))
        self.assertEqual(state, self.state())
        self.assertEqual(expected, self.call(args, "auto"))
