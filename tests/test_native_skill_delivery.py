"""Source-bound skill report parity with no Python interpreter on native PATH."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from native_launcher_support import PROJECT, require_launcher_binary
from native_pretool_support import environment, prepare, result
from support.stable_launcher import _launcher_script_text
from agent_skill_delivery import delivery_binding
from agent_skill_state import candidate_id


class NativeSkillDelivery(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        binary = require_launcher_binary()
        self.launcher, self.repo = prepare(self.base)
        self.launcher.write_text(_launcher_script_text(native=True))
        target = self.launcher.with_name("moru-hook-native")
        if target.exists():
            target.rename(self.base / "unused-launcher")
        target.symlink_to(binary)
        self.env = environment(self.base)
        for key in ("FORCE_COLOR", "LANGUAGE", "PYTHON_COLORS"):
            self.env.pop(key, None)
        self.env.update(LC_ALL="C", COLUMNS="80", NO_COLOR="1", GIT_AUTHOR_NAME="Test",
                        GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_NAME="Test",
                        GIT_COMMITTER_EMAIL="test@example.invalid", GIT_CONFIG_COUNT="1",
                        GIT_CONFIG_KEY_0="maintenance.auto", GIT_CONFIG_VALUE_0="false")
        self.tools = self.base / "tools"
        self.tools.mkdir()
        (self.tools / "git").symlink_to(shutil.which("git"))
        self.root = self.base / "state root"
        self.tree = self.root / "skill-learning"
        self.content = b"verified\x00bytes\n"
        self.target = self.repo / "skill\nfile"

    def git(self, *args, data=None):
        return subprocess.run(["git", *args], cwd=self.repo, env=self.env, input=data,
                              capture_output=True, check=True, timeout=15).stdout.decode().strip()

    def snapshot(self):
        return {p.relative_to(self.base): (os.readlink(p) if p.is_symlink() else
                (p.read_bytes(), p.stat().st_mtime_ns) if p.is_file() else None)
                for p in self.base.rglob("*")}

    def compare(self, *args, default=False, code=0):
        if not default:
            args = ("--state-root", str(self.root), *args)
        before = self.snapshot()
        ref = subprocess.run([sys.executable, PROJECT / "scripts/agent_skill_delivery.py", *args],
                             env=self.env, cwd=self.repo, capture_output=True, timeout=15)
        self.assertEqual(code, ref.returncode, ref.stderr)
        self.assertEqual(before, self.snapshot())
        native = subprocess.run([self.launcher, "skill-delivery", *args], cwd=self.repo,
                                env={**self.env, "PATH": str(self.tools)}, capture_output=True, timeout=15)
        self.assertEqual(result(ref), result(native))
        self.assertEqual(before, self.snapshot())
        return json.loads(native.stdout) if native.stdout.startswith(b"[") else None

    def record(self, skill="sample", status="applied", folder="completed", **fields):
        signal = fields.pop("signal", "missing_rule")
        key = candidate_id(skill, signal)
        row = dict(skill_id=skill, candidate_id=key, signal=signal, schema_version=1,
                   privacy="safe_slugs_and_opaque_ids_only", status=status)
        row.update(fields)
        path = self.tree / folder / (key + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(row))
        return path

    def receipt(self):
        self.git("commit", "--allow-empty", "-qm", "base")
        binding = delivery_binding(self.repo, self.target.name, hashlib.sha256(self.content).hexdigest())
        self.record(delivery=binding)
        return binding

    def commit(self, content):
        self.target.write_bytes(content)
        self.git("add", ".")
        self.git("commit", "-qm", "change")
        return self.git("rev-parse", "HEAD")

    def test_cli(self):
        self.assertEqual([], self.compare(default=True))
        for args in [("-h",), ("--help",), ("--branch=main", "--state-root=absent")]:
            self.compare(*args, default=True)
        for args in [("--bad", "flag"), ("--branch",), ("--state-root", "--branch"),
                     ("--help=no",), ("extra",)]:
            self.compare(*args, default=True, code=2)

    def test_validation_order_and_links(self):
        for name, count in (("bad", 1), ("good", 2)):
            self.record(name, "review_ready", "review-queue", distinct_occurrences=count)
        for name, sha in (("ok", "a"), ("wrong", "G")):
            self.record(name, "staged_patch", "staged", review_decision="stage_patch", gap_type="gap",
                        change_type="edit", promotion_target="doc", draft_id="b"*16, draft_sha256=sha*64)
        path = self.record("linked")
        dest = path.rename(self.base / "outside")
        path.symlink_to(dest)
        self.record("private", privacy="invalid")
        self.record("invalid", signal="unknown_signal")
        self.record("rejected", "rejected")
        self.record("done", "no_change")
        (path.parent / "broken.json").write_text("{")
        rows = self.compare()
        self.assertEqual(["good", "ok"], [r["skill"] for r in rows[:2]])
        self.assertEqual(sorted(candidate_id(k, "missing_rule") for k in ("done", "rejected")),
                         [r["candidate"] for r in rows[2:]])

    def test_unproven_input_replays_before_output(self):
        self.record("first", "review_ready", "review-queue", distinct_occurrences=2)
        self.record("second", "rejected", note=10**60)
        (self.tools / "python3").symlink_to(sys.executable)
        self.assertEqual(2, len(self.compare()))

    def test_observations(self):
        self.record(completed_at="2026-01-01T09:00:00+09:00", gap_types=[" gap "])
        def seen():
            return self.compare()[0]["same_gap_observed_after_verification"]
        def observe(stamp, key="a"*16):
            return self.record(folder="observations", signal="custom_evidence_binding",
                               occurrence_key=key, gap_type="gap", created_at=stamp)
        for stamp in ("2026-01-01T00:00:00+00:00", "2026-02-01T00:00:00", "bad"):
            observe(stamp)
            self.assertIs(seen(), False)
        observe("2026-01-01T00:00:01+00:00", "bad")
        self.assertIs(seen(), False)
        observe("2026-01-01T00:00:01Z")
        self.assertIs(seen(), sys.version_info >= (3, 11))
        path = observe("2025-12-31T23:00:00.000001-01:00")
        self.assertIs(seen(), True)
        path.symlink_to(path.rename(self.base / "observation"))
        self.assertIs(seen(), False)
        self.record(completed_at="2026-01-01T00:00:00", gap_types=["gap"])
        self.assertIsNone(seen())

    def test_merge_resolution_and_drift(self):
        binding = self.receipt()
        self.assertEqual("unconfirmed", self.compare()[0]["state"])
        self.git("checkout", "-qb", "topic")
        local = self.commit(self.content)
        self.assertEqual("committed_here", self.compare()[0]["state"])
        self.git("checkout", "-q", "main")
        self.git("merge", "--no-ff", "-s", "ours", "-m", "discard", "topic")
        self.assertEqual("unconfirmed", self.compare()[0]["state"])
        self.git("checkout", "-qb", "keep")
        self.commit(self.content)
        self.git("checkout", "-q", "main")
        self.git("merge", "--no-ff", "-m", "keep", "keep")
        merge = self.git("rev-parse", "HEAD")
        self.assertNotEqual(local, merge)
        self.assertEqual(merge, self.compare()[0]["commit"])
        self.assertEqual("integrated", self.compare("--branch", "topic")[0]["state"])
        drift = self.commit(b"changed")
        self.git("replace", drift, merge)
        self.assertEqual("changed_since", self.compare()[0]["state"])
        self.assertEqual("unknown", self.compare("--branch=../bad")[0]["state"])
        self.record(delivery={**binding, "base": "f"*39})
        self.assertEqual("unknown", self.compare()[0]["state"])
        self.record(delivery={**binding, "repository": "elsewhere"})
        self.assertEqual("other_repository", self.compare()[0]["state"])

    def test_sha256(self):
        self.repo = self.base / "sha256"
        self.repo.mkdir()
        self.target = self.repo / "file"
        self.git("init", "-q", "-b", "main", "--object-format=sha256")
        self.receipt()
        commit = self.commit(self.content)
        self.assertEqual(64, len(commit))
        self.assertEqual(commit, self.compare()[0]["commit"])

    def test_symlink_blob_cannot_prove_delivery(self):
        self.content = b"destination"
        self.receipt()
        self.target.symlink_to("destination")
        self.git("add", ".")
        self.git("commit", "-qm", "link")
        self.assertEqual("unconfirmed", self.compare()[0]["state"])

    def test_first_parent_limit(self):
        self.receipt()
        commit = self.commit(self.content)
        stream = "".join(f"commit refs/heads/main\ncommitter Test <t@example.invalid> {1700000000+i} +0000\n"
                         "data 1\nx\n" + (f"from {commit}\n" if not i else "") + "\n" for i in range(255))
        self.git("fast-import", "--quiet", data=stream.encode())
        self.assertEqual(commit, self.compare()[0]["commit"])
        overflow = self.git("commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "overflow")
        self.git("update-ref", "refs/heads/main", overflow)
        self.assertEqual("unknown", self.compare()[0]["state"])
