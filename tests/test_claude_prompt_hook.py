from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import claude_prompt_hook
from support.claude_setup import configure_claude

LAUNCHER = Path("/stable/moru-hook")


class OnePromptEntryTests(unittest.TestCase):
    @staticmethod
    def _commands(target: Path) -> list[str]:
        groups = json.loads(target.read_text())["hooks"]["UserPromptSubmit"]
        return [hook["command"] for group in groups for hook in group["hooks"]]

    def _install(self, home: Path, *, spill: bool = True, dry_run: bool = False) -> list[dict]:
        with patch.object(Path, "home", return_value=home), \
                patch("support.claude_setup.install_claude_agents", return_value=[]), \
                patch("support.claude_setup.configure_claude_continuation", return_value=[]), \
                patch("support.claude_setup.notice_claude_ask_overrides"), \
                patch("support.claude_setup.global_state_dir", return_value=home / "state"):
            return configure_claude(dry_run, root=ROOT, scripts_dir=ROOT / "scripts",
                                    launcher_path=LAUNCHER, spill_available=spill)

    def test_three_entries_collapse_into_the_unified_hook_and_keep_user_hooks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            target = home / ".claude" / "settings.json"
            target.parent.mkdir()
            managed = [
                "MORU_HOOK_SOFT_FAIL=1 SPILL_AI_TOOL=claude '/stable/moru-hook' claude-prompt-hook",
                "MORU_HOOK_SOFT_FAIL=1 SPILL_AI_TOOL=claude '/stable/moru-hook' workflow route triage "
                "--advisory --hook-stdin",
                "MORU_HOOK_SOFT_FAIL=1 '/stable/moru-hook' mailbox-hook deliver --runtime claude",
            ]
            target.write_text(json.dumps({"hooks": {"UserPromptSubmit": [
                {"matcher": ".*", "hooks": [{"type": "command", "command": command}]}
                for command in ["user-owned", *managed]
            ]}}))
            before = target.read_text()
            self._install(home, dry_run=True)
            self.assertEqual(before, target.read_text())

            self._install(home)
            commands = self._commands(target)
            second = {row["hook"]: row["status"] for row in self._install(home)}

        self.assertEqual(["user-owned", managed[0]], commands)
        self.assertEqual("ok", second["UserPromptSubmit_spill_bridge"])
        self.assertEqual("ok", second["UserPromptSubmit_mailbox_delivery"])

    def test_without_spill_only_mailbox_delivery_remains(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            self._install(home)
            self._install(home, spill=False)
            commands = self._commands(home / ".claude" / "settings.json")

        self.assertEqual(
            ["MORU_HOOK_SOFT_FAIL=1 '/stable/moru-hook' mailbox-hook deliver --runtime claude"], commands)


class UnifiedDeliveryTests(unittest.TestCase):
    def _run(self, deliver) -> str:
        payload = json.dumps({"cwd": str(ROOT), "session_id": "s1", "prompt": "hello"})
        output = io.StringIO()
        with patch("agent_inprocess.run_hook_script_inprocess", return_value="advisory\n") as route, \
                patch("agent_mailbox_hook.deliver", side_effect=deliver), \
                patch.object(sys, "stdin", io.StringIO(payload)), redirect_stdout(output):
            self.assertEqual(0, claude_prompt_hook.main())
        # The Spill runtime label reaches the route in the unified process too.
        self.assertEqual({"SPILL_AI_TOOL": "claude"}, route.call_args.args[4])
        return output.getvalue()

    def test_runs_the_full_delivery_and_unwraps_its_context(self) -> None:
        seen: list[tuple[dict, str]] = []

        def deliver(payload, runtime):
            seen.append((payload, runtime))
            print(json.dumps({"hookSpecificOutput": {"additionalContext": "packet"}}))
            return 0

        self.assertEqual("advisory\n\npacket\n", self._run(deliver))
        self.assertEqual("hello", seen[0][0]["prompt"])
        self.assertEqual("claude", seen[0][1])

    def test_a_failing_delivery_never_drops_the_advisory(self) -> None:
        def deliver(payload, runtime):
            raise OSError("mailbox unavailable")

        self.assertEqual("advisory\n", self._run(deliver))


if __name__ == "__main__":
    unittest.main()
