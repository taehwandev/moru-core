"""Setup writes no runtime bridge; the explicit cleanup removes only Moru's managed bridge blocks."""

from __future__ import annotations

import io
import os
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from support import bg_worker_protocol  # noqa: E402
from support.moru_launcher_check import moru_launcher_result  # noqa: E402
from support.runtime_bridge import (  # noqa: E402
    LEGACY_RUNTIME_BRIDGE_BEGIN,
    LEGACY_RUNTIME_BRIDGE_END,
    runtime_bridge_block,
)
from support.runtime_bridge_cleanup import (  # noqa: E402
    cleanup_runtime_bridges,
    files_with_bridge_blocks,
    print_cleanup,
)
import support.setup_agent_hooks_impl as setup_impl  # noqa: E402

USER_BEFORE = "# My rules\r\nKeep CRLF here.\r\n\n"
USER_AFTER = "\n## Spill\nRead ~/.spill/runtime-instruction.md\n"
OTHER_MANAGED = "<!-- vibeguard:start version=1 -->\nkeep\n<!-- vibeguard:end -->\n"


class RuntimeBridgeCleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.block = runtime_bridge_block(ROOT, "Claude", "CLAUDE.md")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write(self, relative: str, text: str) -> Path:
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        return path

    def test_cleanup_removes_every_marker_shape_and_keeps_other_bytes(self) -> None:
        legacy = f"{LEGACY_RUNTIME_BRIDGE_BEGIN}\nold direct instructions\n{LEGACY_RUNTIME_BRIDGE_END}\n"
        superseded = "<!-- oldname-runtime-bridge:start -->\nolder marker\n<!-- oldname-runtime-bridge:end -->\n"
        claude = self._write(".claude/CLAUDE.md", USER_BEFORE + self.block + OTHER_MANAGED + USER_AFTER)
        codex = self._write(".codex/AGENTS.md", USER_BEFORE + legacy + superseded + USER_AFTER)
        gemini = self._write(".gemini/GEMINI.md", USER_BEFORE + USER_AFTER)
        grok = self._write(".grok/rules/moru-core.md", self.block)

        preview = cleanup_runtime_bridges(True, home=self.home)
        self.assertEqual({str(claude): "would_remove", str(codex): "would_remove", str(grok): "would_delete"},
                         {row["path"]: row["status"] for row in preview})
        self.assertEqual(self.block.encode(), grok.read_bytes(), "dry run changes nothing")
        out = io.StringIO()
        with redirect_stdout(out):
            print_cleanup(preview, True)
        self.assertIn("  - <!-- moru-runtime-bridge:start -->", out.getvalue())
        self.assertIn("  - old direct instructions", out.getvalue())

        done = cleanup_runtime_bridges(False, home=self.home)
        self.assertEqual({"removed", "deleted"}, {row["status"] for row in done})
        self.assertEqual((USER_BEFORE + OTHER_MANAGED + USER_AFTER).encode(), claude.read_bytes())
        self.assertEqual((USER_BEFORE + USER_AFTER).encode(), codex.read_bytes())
        self.assertEqual((USER_BEFORE + USER_AFTER).encode(), gemini.read_bytes())
        self.assertFalse(grok.exists())
        self.assertEqual([], files_with_bridge_blocks(self.home))
        self.assertEqual([], cleanup_runtime_bridges(False, home=self.home))

    def test_a_user_file_emptied_by_cleanup_stays_and_symlinks_are_left_alone(self) -> None:
        claude = self._write(".claude/CLAUDE.md", self.block)
        target = self._write("elsewhere.md", self.block)
        (self.home / ".codex").mkdir()
        (self.home / ".codex" / "AGENTS.md").symlink_to(target)
        cleanup_runtime_bridges(False, home=self.home)
        self.assertEqual(b"", claude.read_bytes())
        self.assertEqual(self.block.encode(), target.read_bytes())

    def test_launcher_check_guides_the_install_without_failing(self) -> None:
        bg_worker_protocol._resolve_launcher.cache_clear()
        missing = moru_launcher_result({"HOME": str(self.home), "PATH": str(self.home / "none")})
        self.assertEqual("not_installed", missing["status"])
        self.assertIn("moru setup", missing["hint"])
        self.assertIn("github.com/taehwandev/moru-cli", missing["hint"])
        moru = self.home / ".local" / "bin" / "moru"
        moru.parent.mkdir(parents=True)
        moru.write_text("#!/bin/sh\n", encoding="utf-8")
        moru.chmod(moru.stat().st_mode | stat.S_IEXEC)
        found = moru_launcher_result({"HOME": str(self.home), "PATH": ""})
        self.assertEqual(("ok", str(moru)), (found["status"], found["path"]))
        bg_worker_protocol._resolve_launcher.cache_clear()

    def test_setup_points_at_the_install_and_the_cleanup(self) -> None:
        from support.moru_launcher_check import print_launcher_notices

        self._write(".codex/AGENTS.md", self.block)
        err = io.StringIO()
        with patch("support.runtime_bridge_cleanup.Path.home", return_value=self.home), redirect_stderr(err):
            print_launcher_notices([{"tool": "moru", "hook": "launcher", "status": "not_installed",
                                     "path": "moru", "hint": "install moru please"}])
        self.assertIn("install moru please", err.getvalue())
        self.assertIn("--cleanup-runtime-bridges --dry-run", err.getvalue())
        self.assertIn(str(self.home / ".codex" / "AGENTS.md"), err.getvalue())

    def test_setup_cleanup_flag_runs_only_the_cleanup(self) -> None:
        claude = self._write(".claude/CLAUDE.md", USER_BEFORE + self.block)
        argv = ["setup-agent-hooks.py", "--cleanup-runtime-bridges", "--dry-run"]
        out = io.StringIO()
        with patch.object(sys, "argv", argv), patch("support.runtime_bridge_cleanup.Path.home",
                                                    return_value=self.home), redirect_stdout(out):
            setup_impl._main()
        self.assertIn(f"would_remove: {claude}", out.getvalue())
        self.assertEqual((USER_BEFORE + self.block).encode(), claude.read_bytes())
        with patch.object(sys, "argv", argv[:-1]), patch("support.runtime_bridge_cleanup.Path.home",
                                                         return_value=self.home), redirect_stdout(io.StringIO()):
            setup_impl._main()
        self.assertEqual(USER_BEFORE.encode(), claude.read_bytes())
        err = io.StringIO()
        with patch.object(sys, "argv", argv + ["--runtime", "claude"]), redirect_stderr(err), \
                self.assertRaises(SystemExit):
            setup_impl._main()

    def test_runtime_setup_writes_no_bridge_into_global_files(self) -> None:
        from support.agy_setup import configure_agy
        from support.claude_setup import configure_claude
        from support.grok_setup import configure_grok

        with patch.dict(os.environ, {"HOME": str(self.home)}), \
                patch("pathlib.Path.home", return_value=self.home):
            rows = configure_claude(True, root=ROOT, scripts_dir=ROOT / "scripts",
                                    launcher_path=Path("/opt/moru-hook"), spill_available=False)
            rows += configure_agy(True, root=ROOT, scripts_dir=ROOT / "scripts",
                                  launcher_path=Path("/opt/moru-hook"), spill_available=False)
            rows += configure_grok(True, root=ROOT, launcher_path=Path("/opt/moru-hook"), home=self.home)
            rows += setup_impl.configure_codex(True, root=ROOT)
        self.assertEqual([], [row for row in rows if "runtime_bridge" in row["hook"]])


if __name__ == "__main__":
    unittest.main()
