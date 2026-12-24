"""Muse setup: settings.json keeps schema_version 1, hooks merge per event, project hooks preserve others, agents install; identity resolves muse only via MORU_AI_TOOL."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from support import muse_setup  # noqa: E402
import agent_runtime_identity  # noqa: E402

LAUNCHER = Path("/opt/moru/bin/moru-hook")
OTHER_HOOK = {"matcher": "Read", "hooks": [{"type": "command", "command": "other-tool", "timeout": 5}]}


class MuseSetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.root = self.base / "root"
        # Fake Moru root carrying only the muse templates under test.
        shutil.copytree(ROOT / "templates" / "muse-agents", self.root / "templates" / "muse-agents")
        self.settings = self.home / ".config" / "muse" / "settings.json"
        self.project_hooks = self.root / ".muse" / "hooks.json"
        self.env = patch.dict(os.environ, {"HOME": str(self.home)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def configure(self, dry_run: bool) -> dict[str, str]:
        rows = muse_setup.configure_muse(dry_run, root=self.root, launcher_path=LAUNCHER, home=self.home)
        return {row["hook"]: row["status"] for row in rows}

    def test_dry_run_reports_and_writes_nothing(self):
        before = sorted(p.relative_to(self.base) for p in self.base.rglob("*"))
        statuses = self.configure(True)
        self.assertEqual("missing", statuses["settings.schema_version"])
        self.assertEqual("missing", statuses["PreToolUse_workflow_gate"])
        self.assertEqual("missing", statuses["Stop_finish_gate"])
        self.assertNotIn("SessionEnd_finish_gate", statuses)
        self.assertEqual({"missing"}, {statuses[f"agents.{name}"] for name in muse_setup.AGENT_NAMES})
        self.assertEqual(before, sorted(p.relative_to(self.base) for p in self.base.rglob("*")))

    def test_install_preserves_unrelated_content_and_is_idempotent(self):
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(json.dumps({
            "schema_version": 1,
            "other_setting": True,
            "hooks": {"PreToolUse": [OTHER_HOOK]},
        }))
        statuses = self.configure(False)
        self.assertEqual({"installed"}, {statuses["PreToolUse_workflow_gate"], statuses["Stop_finish_gate"]})
        self.assertEqual("ok", statuses["settings.schema_version"])
        config = json.loads(self.settings.read_text())
        self.assertEqual(1, config["schema_version"])
        self.assertTrue(config["other_setting"])
        # The unrelated PreToolUse group survives beside the managed one.
        self.assertIn(OTHER_HOOK, config["hooks"]["PreToolUse"])
        managed = [g for g in config["hooks"]["PreToolUse"] if "matcher" not in g][0]
        self.assertIn("muse-hook pre-tool", managed["hooks"][0]["command"])
        self.assertNotIn("matcher", config["hooks"]["Stop"][0])
        self.assertIn("muse-hook stop", config["hooks"]["Stop"][0]["hooks"][0]["command"])
        self.assertNotIn("SessionEnd", config["hooks"])
        self.assertFalse(self.project_hooks.exists())
        for name in muse_setup.AGENT_NAMES:
            installed = (self.settings.parent / "agents" / f"{name}.md").read_text()
            self.assertIn("# Moru Core managed Muse agent", installed)
            self.assertIn(f"name: {name}", installed)
        after_first = self.settings.read_text()
        self.assertEqual({"ok"}, set(self.configure(False).values()))
        self.assertEqual(after_first, self.settings.read_text())

    def test_non_one_schema_version_is_a_conflict_and_untouched(self):
        self.settings.parent.mkdir(parents=True)
        original = json.dumps({"schema_version": 2, "hooks": {}})
        self.settings.write_text(original)
        statuses = self.configure(False)
        self.assertEqual("conflict", statuses["settings.schema_version"])
        self.assertNotIn("PreToolUse_workflow_gate", statuses)
        self.assertEqual(original, self.settings.read_text())

    def test_stale_managed_command_is_replaced_not_duplicated(self):
        self.settings.parent.mkdir(parents=True)
        stale = f"MORU_HOOK_SOFT_FAIL=1 '/old/moru' muse-pretool-gate"
        self.settings.write_text(json.dumps({
            "schema_version": 1,
            "hooks": {"PreToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "command": stale, "timeout": 10}]}]},
        }))
        self.assertEqual("would_update", self.configure(True)["PreToolUse_workflow_gate"])
        self.configure(False)
        groups = json.loads(self.settings.read_text())["hooks"]["PreToolUse"]
        commands = [h["command"] for g in groups for h in g["hooks"]]
        self.assertEqual(1, sum("muse-hook pre-tool" in c for c in commands))
        self.assertNotIn(stale, commands)


class MuseIdentityTests(unittest.TestCase):
    def test_muse_resolves_using_native_session_without_borrowing_launcher_id(self):
        env = {"MUSE_SESSION_ID": "sess-1", "MORU_CLI_SESSION_ID": "launcher"}
        self.assertEqual(("muse", "sess-1"), agent_runtime_identity.detect_runtime(env))
        self.assertEqual(("muse", "child"), agent_runtime_identity.detect_runtime({
            **env, "MUSE_THREAD_ID": "child",
        }))
        # MORU_CLI_SESSION_ID alone never identifies muse: a Claude session
        # launched by moru carries it too, and must still resolve as claude.
        env = {"MORU_CLI_SESSION_ID": "sess-1", "CLAUDE_CODE_SESSION_ID": "claude-9"}
        self.assertEqual(("claude", "claude-9"), agent_runtime_identity.detect_runtime(env))
        self.assertEqual(("muse", ""), agent_runtime_identity.detect_runtime({"MORU_AI_TOOL": "muse"}))


class MuseLauncherHookTests(unittest.TestCase):
    def test_auto_launcher_only_routes_exact_muse_pre_tool_to_native(self):
        from support.native_launcher_install import native_launcher_header

        with tempfile.TemporaryDirectory() as tmp:
            entry = Path(tmp) / "moru-hook"
            entry.write_text(native_launcher_header())
            entry.chmod(0o755)
            for name in ("moru-hook-native", "python3"):
                stub = entry.with_name(name)
                stub.write_text(f'#!/bin/sh\necho "{name} $2 $3"\n')
                stub.chmod(0o755)
            for args, backend in ((["pre-tool"], "moru-hook-native"), (["stop"], "python3"),
                                  (["pre-tool", "extra"], "python3"), ([], "python3")):
                with self.subTest(args=args):
                    done = subprocess.run([str(entry), "muse-hook", *args], env={"PATH": tmp},
                                          text=True, capture_output=True, check=True, timeout=5)
                    self.assertEqual(f"{backend} muse-hook {args[0] if args else ''}\n", done.stdout)

    def test_launcher_routes_pretool_and_keeps_muse_approval_for_reads(self):
        for tool, expected in (("read_file", None), ("write_file", "deny")):
            with self.subTest(tool=tool):
                result = subprocess.run(
                    [sys.executable, "-c",
                     "from support.launcher_python import LAUNCHER_SCRIPT; exec(LAUNCHER_SCRIPT)",
                     "muse-hook", "pre-tool"],
                    cwd=ROOT, env={**os.environ, "MORU_HOME": str(ROOT), "PYTHONPATH": str(ROOT / "scripts")},
                    input=json.dumps({
                        "hook_event_name": "PreToolUse", "cwd": str(ROOT),
                        "tool_name": tool, "tool_input": {"path": "README.md"},
                    }),
                    text=True, capture_output=True, check=True, timeout=10,
                )
                specific = json.loads(result.stdout).get("hookSpecificOutput", {})
                self.assertEqual(expected, specific.get("permissionDecision"))


class MuseToolPolicyTests(unittest.TestCase):
    """Muse 1.4.28 tool ids: mutating ones reach the gate or are denied; an unknown mutating name never runs ungated."""

    def decide(self, tool, tool_input=None, session="s-1"):
        import muse_hook_adapter  # noqa: PLC0415 - scripts/ is on sys.path above

        payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input or {}, "cwd": str(ROOT)}
        if session:
            payload["session_id"] = session
        gated = []

        def gate(script, sent, runtime_key):
            gated.append(sent)
            return {"hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": "gate saw it"}}

        with patch.object(muse_hook_adapter, "_run_gate", gate):
            verdict = muse_hook_adapter._pre_tool(payload)
        return verdict.get("hookSpecificOutput", {}).get("permissionDecision"), gated

    def test_shell_and_file_tools_reach_the_gate_as_the_shared_tools(self):
        for tool, tool_input, shared in (
            ("shell", {"command": "rm -rf build"}, "Bash"), ("bash", {"command": "ls"}, "Bash"),
            ("powershell", {"command": "Remove-Item x"}, "Bash"), ("execute_command", {"command": "make"}, "Bash"),
            ("bash_input", {"input": "git push\n"}, "Bash"), ("write_file", {"path": "a.txt"}, "Write"),
            ("edit_file", {"path": "a.txt"}, "Edit"), ("multi_edit", {"path": "a.txt"}, "Edit"),
            ("Write", {"path": "a.txt"}, "Write"), ("apply_patch", "*** Begin Patch", "ApplyPatch"),
        ):
            with self.subTest(tool=tool):
                decision, gated = self.decide(tool, tool_input)
                self.assertEqual("deny", decision)
                self.assertEqual([shared], [sent["tool_name"] for sent in gated])
        _, gated = self.decide("bash_input", {"input": "git push\n"})
        self.assertEqual("git push\n", gated[0]["tool_input"]["command"])

    def test_unknown_or_unreadable_mutating_tools_are_denied_without_the_gate(self):
        for tool, tool_input in (("code_exec", {"code": "workspace.write_file('a', 'b')"}),
                                 ("image_generation", {"prompt": "a cat"}), ("mcp__github__create_issue", {}),
                                 ("delete_everything", {}), ("bash_input", {"session": "t1"})):
            with self.subTest(tool=tool):
                decision, gated = self.decide(tool, tool_input)
                self.assertEqual("deny", decision)
                self.assertEqual([], gated)
        # A gated tool still needs Muse's session id.
        self.assertEqual(("deny", []), self.decide("shell", {"command": "ls"}, session=None))

    def test_read_only_and_session_tools_pass_and_a_tool_naming_a_file_is_gated(self):
        for tool in ("read_file", "READ", "search", "Search_Files", "glob", "grep", "web_fetch",
                     "read_skill", "monitor", "subagent_wait", "add_memory",
                     "create_goal", "cron_create", "subagent_spawn", "workflow", "mcp__github__get_issue"):
            with self.subTest(tool=tool):
                self.assertEqual((None, []), self.decide(tool, {"query": "x"}))
        # Negative control: an unknown tool that names a file is checked as a write of that file, not passed.
        decision, gated = self.decide("artifact", {"path": "report.md"})
        self.assertEqual("deny", decision)
        self.assertEqual([("Write", "report.md")], [(sent["tool_name"], sent["tool_input"]["file_path"]) for sent in gated])

    def test_worker_queries_return_an_empty_verdict_only_for_exact_names(self):
        import muse_hook_adapter

        with patch.object(muse_hook_adapter, "_run_gate", side_effect=AssertionError("unexpected gate")):
            for name in ("subagent_status", "subagent_read_result", "subagent_wait", "work_status", "work_list",
                         "Subagent_Status", "WORK_LIST"):
                with self.subTest(name=name):
                    self.assertIn(name.lower(), muse_hook_adapter.READ_ONLY_TOOLS)
                    self.assertEqual({}, muse_hook_adapter._pre_tool({
                        "hook_event_name": "PreToolUse", "tool_name": name,
                        "tool_input": {"path": "README.md"},
                    }))
        for name in ("subagent_status_update", "subagent_read_result_v2", "subagent_wait ", "work_status_write"):
            with self.subTest(name=name):
                decision, gated = self.decide(name, {"path": "README.md"})
                self.assertEqual("deny", decision)
                self.assertEqual(["Write"], [sent["tool_name"] for sent in gated])

    def test_read_only_roles_have_no_shell_and_say_so(self):
        for name in ("moru-explorer", "moru-reviewer"):
            text = (ROOT / "templates" / "muse-agents" / f"{name}.md.template").read_text()
            disallowed = text.split("disallowedTools: [", 1)[1].split("]", 1)[0].split(", ")
            with self.subTest(role=name):
                self.assertTrue({"shell", "bash", "bash_input", "powershell", "exec_command", "code_exec",
                                 "write_file", "edit_file", "apply_patch"} <= set(disallowed))
                self.assertNotIn("Use Bash", text)


if __name__ == "__main__":
    unittest.main()
