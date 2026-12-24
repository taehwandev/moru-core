"""Repository-key extraction preserves failure handling and call-scoped reuse."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import agent_repository_key as subject
from support.git_read_scope import git_read_scope


class AgentRepositoryKeyTests(unittest.TestCase):
    def test_git_presence_and_overrides_select_direct_or_command_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            project = base / "primary 한글"
            common = project / ".git"
            (common / "objects").mkdir(parents=True)
            (common / "HEAD").write_text("ref: refs/heads/main\n")
            linked = base / "linked"
            linked.mkdir()
            checkout = common / "worktrees" / "linked"
            checkout.mkdir(parents=True)
            (checkout / "commondir").write_bytes(b"../..\r\n")
            (linked / ".git").write_text("gitdir: ../primary 한글/.git/worktrees/linked\n")
            git = base / "git"
            git.write_text("#!/bin/sh\necho ran >> \"$MARKER\"\necho /override\n")
            git.chmod(0o755)
            marker = base / "invocations"

            def digest(path):
                return hashlib.sha256(str(path).encode()).hexdigest()[:24]

            with patch.dict(os.environ, {"PATH": str(base), "MARKER": str(marker)}, clear=True):
                self.assertEqual(digest(common), subject.repository_key(project))
                self.assertEqual(digest(common), subject.repository_key(linked))
                alternate = project.with_name(project.name.swapcase())
                if alternate.exists() and alternate.samefile(project):
                    self.assertEqual(digest(alternate / ".git"), subject.repository_key(alternate))
                    self.assertNotEqual(subject.repository_key(alternate), subject.repository_key(project))
                self.assertFalse(marker.exists())
                for variable in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE"):
                    with patch.dict(os.environ, {variable: "override"}):
                        self.assertEqual(digest("/override"), subject.repository_key(linked))
                (common / "HEAD").rename(base / "saved-head")
                self.assertEqual(digest("/override"), subject.repository_key(project))
                self.assertEqual(["ran"] * 4, marker.read_text().splitlines())
                git.chmod(0o644)
                self.assertEqual(digest(linked), subject.repository_key(linked))

    def test_legacy_memory_import_is_the_same_public_lookup(self):
        from agent_project_memory import repository_key
        self.assertIs(subject.repository_key, repository_key)

    def test_failure_and_timeout_keep_resolved_path_fallback(self):
        project = Path(".")
        expected = hashlib.sha256(str(project.resolve()).encode()).hexdigest()[:24]
        for failure in (OSError("unavailable"), subprocess.TimeoutExpired("git", 2)):
            with self.subTest(failure=type(failure).__name__), patch.object(subject.subprocess, "run", side_effect=failure):
                self.assertEqual(expected, subject.repository_key(project))
        with patch.object(subject.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "ignored")):
            self.assertEqual(expected, subject.repository_key(project))

    def test_identity_is_shared_only_inside_existing_git_read_scope(self):
        with patch.object(subject.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "/synthetic/common\n")) as run:
            with git_read_scope():
                first = subject.repository_key(Path("."))
                self.assertEqual(first, subject.repository_key(Path(".")))
                self.assertEqual(1, run.call_count)
            self.assertEqual(first, subject.repository_key(Path(".")))
            self.assertEqual(2, run.call_count)
