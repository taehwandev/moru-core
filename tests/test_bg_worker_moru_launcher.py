"""Managed background workers require and request the Moru harness."""

from __future__ import annotations

import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import agent_lab_worker as worker
from scripts.support import bg_worker_protocol as protocol


def _executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


class MoruLauncherCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.moru = _executable(self.root / "bin" / "moru")
        protocol._resolve_launcher.cache_clear()

    def tearDown(self) -> None:
        protocol._resolve_launcher.cache_clear()
        self.tmp.cleanup()

    def _pair(self, runtime: str, **kwargs: object) -> tuple[tuple[list[str], str | None], tuple[list[str], str | None]]:
        with_moru = protocol.build_command(runtime, "do it", environ={"MORU_CLI_BIN": str(self.moru)}, **kwargs)
        direct = protocol.build_command(runtime, "do it", environ={f"MORU_WORKER_BIN_{runtime.upper()}": runtime}, **kwargs)
        return with_moru, direct

    def _assert_wrapped(self, runtime: str, **kwargs: object) -> None:
        (wrapped, wrapped_stdin), (direct, direct_stdin) = self._pair(runtime, **kwargs)
        self.assertEqual(direct[0], runtime)
        self.assertEqual(wrapped, [str(self.moru.resolve()), runtime, "--harness", "--", *direct[1:]])
        self.assertEqual(wrapped_stdin, direct_stdin)

    def test_claude_starts_and_resumes_through_moru(self) -> None:
        self._assert_wrapped("claude", model="claude-opus-5-5")
        self._assert_wrapped("claude", conversation_id="abc-1")
        (cmd, stdin), _ = self._pair("claude")
        self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "bypassPermissions")
        self.assertEqual(stdin, "do it")

    def test_codex_starts_and_resumes_through_moru(self) -> None:
        self._assert_wrapped("codex", model="gpt-x")
        self._assert_wrapped("codex", conversation_id="c-1")
        (cmd, _), _ = self._pair("codex", conversation_id="c-1")
        self.assertEqual(cmd[4:7], ["exec", "resume", "--json"])

    def test_agy_starts_through_moru_with_the_prompt_in_argv(self) -> None:
        self._assert_wrapped("agy", conversation_id="g-1")
        (cmd, stdin), _ = self._pair("agy")
        self.assertEqual((cmd[-1], stdin), ("-p=do it", None))

    def test_grok_starts_and_resumes_through_moru(self) -> None:
        self._assert_wrapped("grok", model="grok-5")
        self._assert_wrapped("grok", conversation_id="k-1")

    def test_launcher_order_is_explicit_then_local_bin_then_path(self) -> None:
        home = self.root / "home"
        local = _executable(home / ".local" / "bin" / "moru")
        on_path = _executable(self.root / "path" / "moru")
        path = str(on_path.parent)
        self.assertEqual(protocol.moru_launcher({"MORU_CLI_BIN": str(self.moru), "HOME": str(home), "PATH": path}),
                         str(self.moru))
        self.assertEqual(protocol.moru_launcher({"HOME": str(home), "PATH": path}), str(local))
        self.assertEqual(protocol.moru_launcher({"HOME": str(self.root / "none"), "PATH": path}), str(on_path))
        self.assertIsNone(protocol.moru_launcher({"MORU_CLI_BIN": str(self.root / "missing"),
                                                  "HOME": str(self.root / "none"), "PATH": str(self.root / "none")}))

    def test_an_explicit_worker_binary_runs_directly(self) -> None:
        cmd, _ = protocol.build_command("claude", "do it",
                                        environ={"MORU_CLI_BIN": str(self.moru), "MORU_WORKER_BIN_CLAUDE": "/x/claude"})
        self.assertEqual(cmd[0], "/x/claude")
        self.assertNotIn(str(self.moru), cmd)

    def test_resume_hint_uses_moru_when_installed(self) -> None:
        self.assertEqual(protocol.resume_command("claude", "c1", str(self.moru)), "moru claude -- --resume c1")
        self.assertEqual(protocol.resume_command("codex", "c1", str(self.moru)), "moru codex -- resume c1")
        self.assertEqual(protocol.resume_command("claude", "c1"), "claude --resume c1")

    def test_missing_launcher_blocks_managed_starts_and_resumes_for_every_runtime(self) -> None:
        for runtime in protocol.RUNTIMES:
            with self.subTest(runtime=runtime):
                with self.assertRaisesRegex(FileNotFoundError, "Install moru"):
                    worker.validate_background_launcher(runtime, {})
                for session in (None, "existing"):
                    with self.assertRaisesRegex(FileNotFoundError, "Install moru"):
                        protocol.build_command(runtime, "do it", conversation_id=session, environ={})

    def test_managed_worker_uses_the_native_launcher_result(self) -> None:
        with patch.object(protocol.NativeProbe, "request", return_value={"launcher": "/fixture/moru"}) as probe:
            command, _ = protocol.build_command("grok", "review", environ={"PATH": "/fixture/bin"})
        self.assertEqual(["/fixture/moru", "grok", "--harness", "--"], command[:4])
        probe.assert_called_once_with("--completion-probe", "managed-worker-launcher", {
            "explicit": "", "home": "", "path": "/fixture/bin",
        })


if __name__ == "__main__":
    unittest.main()
