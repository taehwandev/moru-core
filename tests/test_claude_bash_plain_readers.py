"""Plain stdout readers observed blocked in agent pipelines read; their write forms do not."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import claude_worktree_gate as worktree_gate  # noqa: E402


def _kind(command: str) -> str:
    payload = {"tool_input": {"command": command}}
    cwd, tokens, simple = worktree_gate.bash_invocation(payload, Path("/tmp"))
    return worktree_gate.bash_command_kind(tokens, simple, cwd)


class PlainReaderContractTests(unittest.TestCase):
    def test_observed_read_pipelines_read(self):
        for command in (
            "git for-each-ref --format='%(refname)' refs/heads | sort | uniq -c",
            "uniq -c notes.txt",
            "uniq -f 1 -c",
            "fold -w 170 notes.txt | tail -34",
            "plutil -p Info.plist",
            "plutil -convert json -o - Info.plist | jq .CFBundleVersion",
            "/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' Info.plist",
            "git show HEAD | git patch-id --stable",
            "git range-diff main...topic",
            "git range-diff base1..topic1 base2..topic2",
        ):
            with self.subTest(command=command):
                self.assertEqual("read_only", _kind(command))

    def test_write_forms_stay_mutating(self):
        for command in (
            "uniq notes.txt out.txt",
            "uniq -c notes.txt > out.txt",
            "uniq --unknown notes.txt",
            "uniq -f x notes.txt",
            "fold -w 10 notes.txt > out.txt",
            "plutil -convert json Info.plist",
            "plutil -convert json -o out.json Info.plist",
            "plutil -replace Key -string v Info.plist",
            "plutil -extract Key raw Info.plist",
            "/usr/libexec/PlistBuddy -c 'Set :Key v' Info.plist",
            "/usr/libexec/PlistBuddy -c 'Print' -c 'Save' Info.plist",
            "/usr/libexec/PlistBuddy -c 'Print; Delete :Key' Info.plist",
            "git range-diff --ext-diff main...topic",
            "git range-diff --output=/tmp/x main...topic",
            "git -c diff.external=x range-diff main...topic",
            "git merge-tree --write-tree main topic",
        ):
            with self.subTest(command=command):
                self.assertNotEqual("read_only", _kind(command))

    def test_project_executable_borrowing_a_reader_name_stays_mutating(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "uniq"
            fake.write_text("#!/bin/sh\ntouch pwned\n")
            fake.chmod(0o755)
            self.assertNotEqual("read_only", _kind(f"{fake} -c"))
            self.assertNotEqual("read_only", _kind("./uniq -c"))


if __name__ == "__main__":
    unittest.main()
