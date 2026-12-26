"""Generated statusline entrypoints, isolated from user settings and provider binaries."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from native_pretool_support import PROJECT, environment, result
from support.native_source_inputs import pretool_contract
from support.stable_launcher import _launcher_script_text

CLAUDE, AGY, GROK = "claude-statusline", "agy-statusline", "grok-statusline"
CODEX = "codex-statusline-setup"
READY = b'[tui]\nstatus_line=["five-hour-limit", "weekly-limit"]\n'
TIMER = b' { "model":"Example", "trigger":"refresh_interval" }\r\n'


class StatuslineAliases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        target = Path(os.environ.get("CARGO_TARGET_DIR", PROJECT / ".moru/cargo"))
        binary = target / "debug/moru-native-launcher"
        if not binary.is_file():
            binary = PROJECT / ".moru/native/bin/moru-native-launcher"
        if not binary.is_file():
            raise unittest.SkipTest("build the launcher with the claude_statusline_cli integration test")
        cls.binary = binary.resolve()
        tmp = tempfile.TemporaryDirectory(prefix="statusline-aliases-")
        cls.addClassCleanup(tmp.cleanup)
        cls.base = Path(tmp.name).resolve()
        cls.source = cls.base / "source"
        sources, directories = pretool_contract(PROJECT)
        for name in directories:
            (cls.source / name).mkdir(parents=True, exist_ok=True)
        for name in [*sources, "AGENTS.md", "index.md"]:
            shutil.copyfile(PROJECT / name, cls.source / name)
        cls.real = cls.base / "reference"
        cls.real.mkdir()
        (cls.real / "python3").symlink_to(sys.executable)
        cls.spy = cls.base / "trap"
        cls.spy.mkdir()
        trap = cls.spy / "python3"
        trap.write_text('#!/bin/sh\nprintf x >> "$HOME/../calls"\n/bin/cat >> "$HOME/../raw"\nexit 91\n')
        trap.chmod(0o700)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=self.base)
        self.addCleanup(tmp.cleanup)
        self.case = Path(tmp.name)
        self.home = self.case / "home"
        self.config = self.home / ".codex/config.toml"
        self.entry = self.home / ".moru/bin/moru-hook"
        self.entry.parent.mkdir(parents=True)
        self.entry.write_text(_launcher_script_text(native=True))
        self.entry.chmod(0o700)
        self.entry.with_name("moru-hook-native").symlink_to(self.binary)
        (self.home / ".moru/moru-root").write_text(str(self.source) + "\n")

    def call(self, alias, raw=b"", *args, backend="auto", spy=False, **env):
        options = environment(self.case, self.source)
        for name in ("FORCE_COLOR", "LANGUAGE"):
            options.pop(name, None)
        options.update(LC_ALL="C", NO_COLOR="", COLUMNS="80", MORU_LAUNCHER_BACKEND=backend,
                       PATH=str(self.spy if spy else self.real))
        options.update(env)
        done = subprocess.run([str(self.entry), alias, *args], input=raw, env=options,
                              cwd=self.case, capture_output=True, timeout=12)
        return result(done)

    def snapshot(self):
        return {str(p.relative_to(self.case)): p.read_bytes() for p in self.case.rglob("*")
                if p.is_file() and not p.is_symlink()}

    def native(self, alias, raw=b"", *args, **env):
        before = self.snapshot()
        reference = self.call(alias, raw, *args, backend="python", **env)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(reference, self.call(alias, raw, *args, spy=True, **env))
        self.assertEqual(before, self.snapshot())
        return reference

    def replay(self, alias, raw, *args, **env):
        before = self.snapshot()
        self.assertEqual((91, b"", b""), self.call(alias, raw, *args, spy=True, **env))
        self.assertEqual({**before, "calls": b"x", "raw": raw}, self.snapshot())
        for name in ("calls", "raw"):
            (self.case / name).unlink()

    def test_colored_and_plain_lines_fold_home_at_the_python_character_limit(self):
        for alias in (CLAUDE, AGY, GROK):
            for size, no_color in ((34, ""), (35, "1")):
                path = "~/git/demo/sub/" + "한" * (size - len("~/git/demo/sub/"))
                raw = json.dumps(dict(model={"display_name": "Example"},
                                      workspace={"project_dir": str(self.home) + path[1:]},
                                      context_window={"used_percentage": 89},
                                      rate_limits={"five_hour": {"used_percentage": 89}})).encode()
                code, out, err = self.native(alias, raw, NO_COLOR=no_color)
                self.assertEqual((0, b""), (code, err))
                self.assertEqual(not no_color, b"\x1b[" in out)
                self.assertEqual(size > 34, "…".encode() in out)
                self.assertEqual(alias == GROK, out.endswith(b"\n"))
            self.assertEqual((0, b"", b""), self.native(alias, b"{broken\r\n"))

    def test_diagnostics_and_chain_never_run_a_rejected_command(self):
        for alias in (CLAUDE, AGY):
            for width in ("72", "160"):
                self.assertEqual(0, self.native(alias, b"", "--help", COLUMNS=width)[0])
                self.assertEqual(2, self.native(alias, b"", "--chain", "printf x > ran",
                                                "--invalid", COLUMNS=width)[0])
            self.assertEqual(b"M  tail", self.native(alias, b'{"model":"M"}', "--chain", "printf tail")[1])
            raw = b' {"model":"M","extra":"\\ud800"}\r\n'
            args = ("--chain", "/bin/cat")
            self.replay(alias, raw, *args)
            self.assertEqual(self.call(alias, raw, *args, backend="python"), self.call(alias, raw, *args))

    def test_grok_timer_with_no_executable_preserves_cached_windows(self):
        cache = self.home / ".moru/grok-statusline/plan-usage.json"
        cache.parent.mkdir()
        cache.write_text('{"fetched_at":4102444800,"data":{"week":{"percent":95}}}')
        self.assertIn(b"!7d ", self.native(GROK, TIMER)[1])
        self.replay(GROK, TIMER, PATH=f"{self.spy}:relative")

    def test_possible_grok_refresh_replays_before_a_single_fetch(self):
        binary = self.home / ".grok/bin/grok"
        binary.parent.mkdir(parents=True)
        binary.write_text('#!/bin/sh\nprintf x >> "$HOME/../fetch"\nexit 1\n')
        binary.chmod(0o700)
        self.replay(GROK, TIMER)
        expected = self.call(GROK, TIMER, backend="python")
        self.assertEqual(b"x", (self.case / "fetch").read_bytes())
        self.assertEqual(expected, self.call(GROK, TIMER))
        self.assertEqual(b"xx", (self.case / "fetch").read_bytes())
        binary.rename(self.spy / "grok")
        self.addCleanup((self.spy / "grok").unlink)
        self.replay(GROK, TIMER)

    def test_codex_first_install_repeat_conflict_and_invalid_option(self):
        self.assertEqual(2, self.native(CODEX, b"", "--unknown")[0])
        expected = self.call(CODEX, backend="python")
        installed = self.snapshot()
        self.config.unlink()
        self.config.parent.rmdir()
        self.assertEqual(expected, self.call(CODEX, spy=True))
        self.assertEqual(installed, self.snapshot())
        stamp = self.config.stat().st_mtime_ns
        self.assertIn(b": ok ", self.native(CODEX)[1])
        self.assertEqual(stamp, self.config.stat().st_mtime_ns)
        self.config.write_bytes(b"[tui]\nstatus_line=[1]\n")
        self.assertEqual(1, self.native(CODEX)[0])

    def test_unrelated_source_drift_keeps_each_alias_native(self):
        self.config.parent.mkdir()
        self.config.write_bytes(READY)
        unrelated = self.source / "scripts/figma-handoff/figma_parse.py"
        self.addCleanup(unrelated.write_bytes, unrelated.read_bytes())
        unrelated.write_text("# unrelated change\n")
        self.assertIn(b": ok ", self.native(CODEX)[1])
        for alias in (CLAUDE, AGY, GROK):
            self.assertIn(b"Example", self.native(alias, TIMER)[1])

    def test_shared_renderer_drift_replays_only_rendering_aliases(self):
        path = self.source / "scripts/support/statusline.py"
        self.addCleanup(path.write_bytes, path.read_bytes())
        path.write_text("# changed renderer\n")
        for alias in (CLAUDE, AGY, GROK):
            self.replay(alias, TIMER)
        self.config.parent.mkdir()
        self.config.write_bytes(READY)
        self.assertIn(b": ok ", self.native(CODEX)[1])

    def test_same_size_renderer_edit_replays_even_with_build_mtime(self):
        name = "scripts/support/statusline.py"
        path = self.source / name
        original = path.read_bytes()
        self.addCleanup(path.write_bytes, original)
        directory = "a/b/c/d/" + "x" * 27
        raw = json.dumps({"cwd": directory}).encode() + b"\r\n"
        self.assertIn("…".encode(), self.native(CLAUDE, raw)[1])
        path.write_bytes(original.replace(b"PATH_LIMIT = 34", b"PATH_LIMIT = 35"))
        stamp = (PROJECT / name).stat()
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertEqual(stamp.st_size, path.stat().st_size)
        for alias in (CLAUDE, AGY, GROK):
            self.replay(alias, raw)
            reference = self.call(alias, raw, backend="python")
            self.assertIn(directory.encode(), reference[1])
            self.assertEqual(reference, self.call(alias, raw))

    def test_new_import_shadow_replays_before_rendering(self):
        shadow = self.source / "scripts/json.py"
        shadow.write_text("# synthetic shadow\n")
        self.addCleanup(shadow.unlink)
        for alias in (CLAUDE, AGY, GROK):
            self.replay(alias, b' {"model":"M"}\r\n')

    def test_codex_dependency_drift_and_import_shadows_replay_before_writes(self):
        raw = b" untouched\r\n"
        for name in ("codex_statusline_setup.py", "launcher_python.py", "native_probe_transport.py"):
            path = self.source / "scripts/support" / name
            original = path.read_bytes()
            try:
                path.write_bytes(b"#" + original[1:])
                self.replay(CODEX, raw)
            finally:
                path.write_bytes(original)
        shadow = self.source / "scripts/support/typing.py"
        self.addCleanup(shadow.unlink)
        shadow.write_text("# synthetic shadow\n")
        self.replay(CODEX, raw)

    def test_changed_codex_owner_denies_setup_without_creating_config(self):
        owner = self.source / "scripts/support/codex_statusline_setup.py"
        self.addCleanup(owner.write_bytes, owner.read_bytes())
        owner.write_text('import sys\nprint("denied", file=sys.stderr)\nraise SystemExit(3)\n')
        self.replay(CODEX, b" untouched\r\n")
        for backend in ("python", "auto"):
            self.assertEqual((3, b"", b"denied\n"), self.call(CODEX, backend=backend))
            self.assertFalse(self.config.parent.exists())

    def test_codex_bad_utf8_and_linked_config_replay_without_mutation(self):
        self.config.parent.mkdir()
        self.config.write_bytes(b"\xff")
        self.replay(CODEX, b"bad encoding")
        self.assertEqual(self.call(CODEX, backend="python"), self.call(CODEX))
        linked = self.home / "linked.toml"
        self.config.rename(linked)
        linked.write_bytes(READY)
        self.config.symlink_to(linked)
        self.replay(CODEX, b"linked")
        self.assertEqual(self.call(CODEX, backend="python"), self.call(CODEX))
        self.assertTrue(self.config.is_symlink())
        self.assertEqual(READY, linked.read_bytes())

    def test_stale_renderer_cannot_override_a_launcher_denial(self):
        for alias in (CLAUDE, AGY, GROK):
            script = self.source / "scripts" / (alias.replace("-", "_") + ".py")
            original = script.read_bytes()
            try:
                script.unlink()
                raw = b' {"model":"not visible"}\r\n'
                self.replay(alias, raw)
                denied = self.call(alias, raw, backend="python")
                self.assertEqual(1, denied[0])
                self.assertEqual(denied, self.call(alias, raw))
            finally:
                script.write_bytes(original)

    def test_changed_renderer_cannot_override_a_denial_or_start_a_chain(self):
        for alias in (GROK, CLAUDE, AGY):
            with self.subTest(alias=alias):
                script = self.source / "scripts" / (alias.replace("-", "_") + ".py")
                original = script.read_bytes()
                args = () if alias == GROK else ("--chain", "printf x > ran")
                try:
                    script.write_text('import sys\nprint("denied", file=sys.stderr)\nraise SystemExit(3)\n')
                    for backend in ("python", "auto"):
                        self.assertEqual((3, b"", b"denied\n"), self.call(alias, TIMER, *args, backend=backend))
                    self.replay(alias, TIMER, *args)
                    self.assertFalse((self.case / "ran").exists())
                finally:
                    script.write_bytes(original)

    def test_default_root_and_resolved_alias_preserve_the_selected_renderer(self):
        link = self.case / "alias"
        link.symlink_to(self.source, target_is_directory=True)
        for alias in (CLAUDE, AGY, GROK):
            for root in ("", str(link)):
                self.assertIn(b"Model", self.native(alias, b'{"model":"Model"}', MORU_HOME=root)[1])
            self.replay(alias, b" untouched\r\n", MORU_HOME=str(self.case))
