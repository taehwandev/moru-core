"""Real Git fixtures for nonblocking staging advice."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_claude_pretool_gate import _decide, gate
from claude_bash_syntax import bash_invocation
from claude_stage_advice import stage_advice


class StageAdviceTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.git("init", "-qb", "main")
        self.assets = self.repo / "Assets"
        self.assets.mkdir()
        self.settings = self.assets / "UniversalRenderPipelineGlobalSettings.asset"
        self.source = self.assets / "level.cs"
        self.other = self.repo / "other"
        policy = self.repo / gate.WORKTREE_POLICY_PATH
        policy.parent.mkdir(parents=True)
        policy.write_text(json.dumps(dict(schema_version=1, require_linked_worktree=True,
                                          protected_branches=["main"])))
        for f in (self.settings, self.source, self.other):
            f.write_text("original")
        self.git("add", ".")
        self.git("-c", "user.name=test", "-c", "user.email=test@example.org", "commit", "-qm", "base")
        self.work = self.base / "task"
        self.git("worktree", "add", "-qb", "alice/feat/task", str(self.work))
        self.transcript = self.base / "session"
        self.transcript.touch()

    def advice(self, command):
        cwd, tokens, _ = bash_invocation({"tool_input": {"command": command}}, self.repo)
        return stage_advice(self.repo, cwd, tokens)

    def test_broad_staging_uses_real_overlap_and_never_changes_index(self):
        self.source.write_text("level")
        self.assertIsNone(self.advice("git add Assets"))
        self.settings.write_text("renderer")
        before = self.git("diff", "--cached")
        for command in ("git add Assets && git commit -qm level", "git add .", "git add -A",
                        "git commit -am level", "git -C Assets add .", "git add -u"):
            with self.subTest(command):
                self.assertIn("Unity render settings", self.advice(command)[1])
        self.assertEqual(before, self.git("diff", "--cached"))
        self.assertEqual("renderer", self.settings.read_text())

    def test_silent_on_explicit_paths_unrelated_folder_and_quoted_text(self):
        self.settings.write_text("renderer")
        with patch("claude_stage_advice.subprocess.run") as run:
            for command in ("git add -- Assets/level.cs", "git status", "git commit -m 'git add Assets'",
                            "git add -- Assets/UniversalRenderPipelineGlobalSettings.asset"):
                self.assertIsNone(self.advice(command))
            run.assert_not_called()
        self.assertIsNone(self.advice("git add .agents"))
        self.assertIsNone(self.advice("git add .agents Assets/UniversalRenderPipelineGlobalSettings.asset"))

    def test_timeout_is_silent_and_worker_guidance_is_scoped(self):
        from agent_sub_run_preflight import format_worker_prompt
        with patch("claude_stage_advice.subprocess.run", side_effect=subprocess.TimeoutExpired("git", 0.6)):
            self.assertNotIn("Bulk Git", str(self.verdict(self.work)))
        base = dict(targetRepo="/repo", workDir="/task", coreRunId="run", evidencePath="/p", sessionId="s")
        for effect in ("read", "local_write", "git_write", "external_write"):
            brief = format_worker_prompt("Test", dict(base, approvedEffect=effect))
            self.assertEqual("stage named files" in brief, effect in ("git_write", "external_write"))

    def test_partial_and_foreign_staging_survive(self):
        self.other.write_text("prior staged")
        self.git("add", "other")
        self.source.write_text("first")
        self.git("add", "Assets/level.cs")
        self.source.write_text("second")
        before = self.git("write-tree")
        note = self.advice("git add Assets")[1]
        self.assertIn("outside the selection", note)
        self.assertIn("partially staged", note)
        self.assertEqual(before, self.git("write-tree"))
        self.assertEqual("second", self.source.read_text())

    def verdict(self, root):
        code, raw = _decide(dict(tool_name="Bash", cwd=str(root), session_id="stage-test",
                                 transcript_path=str(self.transcript), tool_input={"command": "git add Assets"}))
        self.assertEqual(code, 0)
        return json.loads(raw).get("hookSpecificOutput", {}) if raw else {}

    def test_gate_keeps_original_verdict_and_deduplicates(self):
        with patch.object(gate, "global_state_dir", return_value=self.base / "state"):
            normal = self.verdict(self.work)
            (self.work / self.settings.relative_to(self.repo)).write_text("renderer")
            advised = self.verdict(self.work)
            self.assertIn("Unity render settings", advised.pop("additionalContext"))
            self.assertEqual(normal, advised)
            self.assertEqual(normal, self.verdict(self.work))
            with patch("claude_stage_advice.stage_advice", side_effect=RuntimeError):
                self.assertEqual(normal, self.verdict(self.work))
            self.assertEqual("deny", self.verdict(self.repo).get("permissionDecision"))

    def test_compound_and_options_preserve_gate_decisions(self):
        (self.work / self.settings.relative_to(self.repo)).write_text("renderer")
        for cmd in ("git commit -q -a -m level", "git commit -m msg -a", "git commit --amend -a",
                    "git commit -sa", "git add Assets/level.cs && git add .", "git add Assets/*",
                    "git add -Af", "git -CAssets add .", "git -c color.ui=false add ."):
            payload = dict(tool_name="Bash", cwd=str(self.work), session_id="cross",
                           tool_input={"command": cmd})
            with self.subTest(cmd=cmd):
                with patch("claude_stage_advice.stage_advice", return_value=None):
                    before = _decide(payload)
                after = _decide(payload)
                def decision(pair):
                    data = json.loads(pair[1] or "{}").get("hookSpecificOutput", {})
                    return pair[0], data.get("permissionDecision")
                self.assertEqual(decision(before), decision(after))
                if decision(after)[1] not in {"ask", "deny"}:
                    self.assertIn("Unity render settings", after[1])
        self.settings.write_text("renderer")
        self.assertIn("Unity render settings", self.advice("git -c color.ui=false add .")[1])
        self.assertIsNone(self.advice("git commit -m '-a'"))

    def test_new_shared_file_is_checked_only_when_eligible(self):
        (self.repo / "AGENTS.md").write_text("new")
        for cmd in ("git add .", "git add -A", "git add Assets/level.cs && git add ."):
            self.assertIn("agent instructions", self.advice(cmd)[1])
        for cmd in ("git add Assets", "git add -u", "git commit -am test", "git add AGENTS.md"):
            self.assertIsNone(self.advice(cmd))
        (self.repo / ".git/info/exclude").write_text("AGENTS.md\n")
        self.assertIsNone(self.advice("git add ."))
        self.assertIn("agent instructions", self.advice("git add -Af")[1])
