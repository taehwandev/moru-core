"""Real sibling worktrees and preflight. Never execute a removal command."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agent_sub_run_preflight as preflight
import claude_pretool_gate as gate
import agent_sub_run as sub


class CleanupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        repo = Path(temp.name).resolve()
        self.actor, self.other = [repo / ".moru/worktrees" / name for name in ("actor", "other")]
        self.target = self.other / ".moru/unity-installers"
        for args in (["init", "-b", "main"], ["-c", "user.name=Test", "-c", "user.email=test@example.org",
                     "commit", "--allow-empty", "-m", "base"], ["worktree", "add", str(self.actor)],
                     ["worktree", "add", str(self.other)]):
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
        self.target.mkdir(parents=True)
        (self.other / ".moru/runs/owner").mkdir(parents=True)
        (self.other / ".gitignore").write_text(".moru/\n")
        self.file = self.target / "download"
        self.file.touch()
        self.run_info = preflight.prepare_sub_run_preflight(
            requesting_project=repo, target_repo=repo, work_dir=self.actor, rules=ROOT, runtime="claude",
            prompt="Clean the approved download directory", requested_effect="destructive",
            approved_effect="destructive", approved_path=str(self.target))
        self.marker = Path(self.run_info["evidencePath"]).with_name("sub-run-binding.json")
        self.binding = json.loads(self.marker.read_text())
        self.command = f'rm -r -- "{self.target}/"'

    def decision(self, command=None, session=None):
        payload = {"tool_name": "Bash", "cwd": str(self.actor),
                   "session_id": session or self.run_info["sessionId"],
                   "tool_input": {"command": command or self.command}}
        with patch.dict(os.environ, MORU_PRETOOL_RUNTIME="claude"), redirect_stdout(io.StringIO()) as out:
            gate.decide(payload)
        answer = json.loads(out.getvalue() or "{}").get("hookSpecificOutput", {})
        self.reason = answer.get("permissionDecisionReason", "")
        return answer.get("permissionDecision")

    def test_exact_and_open(self):
        self.assertEqual("allow", self.decision())
        with self.file.open():
            self.assertEqual("deny", self.decision())
        self.assertEqual("deny", self.decision(session="different"))
        with patch("agent_cleanup_path._idle", side_effect=OSError):
            self.assertEqual("deny", self.decision())
        self.marker.write_text(json.dumps(dict(self.binding, coreRunId="other")))
        self.assertEqual("deny", self.decision())
        self.marker.write_text("{}")
        self.assertEqual("deny", self.decision())
        self.assertIn("--approved-path", self.reason)

    def test_external_cache_and_recording_require_exact_grant_and_native_consent(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        cache = home / "Library/Developer/Xcode/DerivedData/App Demo"
        video = home / ".gemini/antigravity-cli/brain/job/screen.webm"
        cache.mkdir(parents=True)
        video.parent.mkdir(parents=True)
        video.write_bytes(b"test")
        gradle = home / ".gradle/caches"
        gradle.mkdir(parents=True)
        with patch.dict(os.environ, self.run_info["env"]), patch("pathlib.Path.home", return_value=home), patch(
                "claude_scratch_effect.effect_beyond_scratch", return_value=None):
            for target, verb in ((cache, "rm -r"), (video, "rm"), (gradle, "rm -r")):
                with self.subTest(target=target):
                    self.marker.write_text(json.dumps(dict(self.binding, approvedPath=str(target))))
                    command = f'{verb} -- "{target}"'
                    self.assertEqual("ask", self.decision(command))
                    self.assertEqual("deny", self.decision(command + " && true"))
                    self.assertEqual("deny", self.decision(command, session="other"))
                    self.assertEqual("deny", self.decision(f'{verb} -- "{target.parent}"'))
            for target in (home, video.parent, home / ".gradle", home / ".ssh"):
                target.mkdir(exist_ok=True)
                self.marker.write_text(json.dumps(dict(self.binding, approvedPath=str(target))))
                self.assertEqual("deny", self.decision(f'rm -r -- "{target}"'))
            self.marker.write_text(json.dumps(dict(self.binding, approvedPath=str(cache))))
            (cache / "link").symlink_to(home)
            self.assertEqual("deny", self.decision(f'rm -r -- "{cache}"'))

    def test_commands(self):
        for command in [self.command + suffix for suffix in (" && true", "; true", " | cat", "\ntrue", " /tmp")] + [
                f"rm -r -- {self.target.parent}", f"rm -r -- {self.target}/*",
                f"rm -r -- {self.target}/../{self.target.name}", f"touch {self.file}"]:
            with self.subTest(command=command):
                self.assertEqual("deny", self.decision(command))

    def test_protected(self):
        for relative in (".", ".git", ".moru", ".moru/runs/test", ".moru/hq", ".moru/evidence", "src"):
            target = self.other / relative
            if not target.exists():
                target.mkdir(parents=True)
            if relative == "src":
                (target / "work.py").touch()
            self.marker.write_text(json.dumps(dict(self.binding, approvedPath=str(target))))
            with self.subTest(path=relative):
                self.assertEqual("deny", self.decision(f'rm -r -- "{target}"'))

    def test_tracked_and_links(self):
        link = self.target / "escape"
        link.symlink_to(self.actor)
        self.assertEqual("deny", self.decision())
        link.rename(self.other / "link")
        self.target.rename(self.other / "saved")
        self.target.symlink_to(self.other / "saved")
        self.assertEqual("deny", self.decision())
        self.target.rename(self.other / "alias")
        (self.other / "saved").rename(self.target)
        subprocess.run(["git", "add", "-f", str(self.file)], cwd=self.other, check=True)
        self.assertEqual("deny", self.decision())


class RequestTests(unittest.TestCase):
    def test_only_explicit_destructive_path(self):
        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp).resolve() / "downloads")
            args = dict(project=Path(temp), runtime="claude", prompt=f"Clean {path}", emit=dict,
                        requested_effect="destructive", approved_effect="destructive")
            self.assertNotIn("approvedPath", sub.request_sub_run(**args))
            self.assertEqual(path, sub.request_sub_run(**args, approved_path=path)["approvedPath"])
            for invalid in ("downloads", path + "/*", path + "/../other"):
                with self.assertRaises(ValueError):
                    sub.request_sub_run(**args, approved_path=invalid)
            with self.assertRaises(ValueError):
                sub.request_sub_run(**dict(args, requested_effect="local_write", approved_effect="local_write"),
                                    approved_path=path)
