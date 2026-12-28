"""Synthetic HQ occupancy checks. Never inspect or retire a live checkout."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_checkout_usage as usage
import agent_repository_checkouts as checkouts


class ZombieOccupancyTests(unittest.TestCase):
    sample = "  317 Z Thu Jan  1 00:00:00 2026\n"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve() / ".moru"
        self.work = root / "worktrees/hq-example"
        self.work.mkdir(parents=True)
        self.history = root / "hq/runs"
        self.row = dict(state="done", workDir=str(self.work), pid=317,
                        pidStartedAt="2026-01-01T00:00:00.000Z")
        self.write("worker", self.row)
        for attr, name in (("kill", "os.kill"), ("probe", "subprocess.run")):
            mock = patch("agent_repository_checkouts." + name)
            setattr(self, attr, mock.start())
            self.addCleanup(mock.stop)
        self.probe.return_value = subprocess.CompletedProcess([], 0, self.sample, "")

    def write(self, name, row):
        path = self.history / name / "status.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(row))
        return path

    def hazard(self):
        return checkouts.hq_checkout_removal_hazard(self.work)

    def test_only_matching_completed_zombie_releases_its_claim(self):
        path = self.write("worker", self.row)
        before = path.read_bytes()
        self.assertEqual("", self.hazard())
        self.assertEqual(before, path.read_bytes())
        self.assertTrue(self.work.is_dir())
        self.assertIn("317", self.probe.call_args.args[0])

    def test_unknown_or_live_stays_busy(self):
        for output in ("", self.sample * 2, self.sample.replace("317", "318"),
                       self.sample.replace("2026", "2025"), self.sample.replace("00:00:00", "00:00:01"),
                       *(self.sample.replace(" Z ", f" {state} ") for state in ("S", "R", "?", "Z?", ""))):
            with self.subTest(output=output):
                self.probe.return_value = subprocess.CompletedProcess([], 0, output, "")
                self.assertTrue(self.hazard())
        for code, error in ((1, ""), (0, "partial")):
            self.probe.return_value = subprocess.CompletedProcess([], code, self.sample, error)
            self.assertTrue(self.hazard())
        for error in (OSError(), subprocess.TimeoutExpired("ps", 1)):
            self.probe.side_effect = error
            self.assertTrue(self.hazard())

    def test_ambiguous_record_or_unfinished_run(self):
        for change in (dict(pidStartedAt=None), dict(pidStartedAt="unknown"),
                       dict(pidStartedAt="2026-01-01T00:00:00.123Z"),
                       dict(state="paused"), dict(state="running"), dict(state="failed")):
            with self.subTest(change=change):
                self.write("worker", self.row | change)
                self.assertTrue(self.hazard())
        self.write("worker", self.row)
        self.kill.side_effect = PermissionError()
        self.assertTrue(self.hazard())

    def test_other_live_owners_survive(self):
        def snapshot(command, **kwargs):
            pid = command[2]
            line = self.sample if pid == "317" else f"{pid} S Thu Jan  1 00:00:00 2026\n"
            return subprocess.CompletedProcess(command, 0, line, "")

        self.probe.side_effect = snapshot
        for name, pid in (("parent", 316), ("child", 318), ("other", 501)):
            self.write(name, self.row | dict(pid=pid))
            self.assertTrue(self.hazard())
            self.write(name, self.row | dict(workDir=str(self.work.parent / name)))
        self.assertEqual("", self.hazard())

    def test_descriptor_and_git_guards_survive(self):
        self.assertEqual("", self.hazard())
        self.probe.reset_mock()
        for record in (b"fcwd\na \ntDIR", b"f7\nar\ntREG"):
            self.probe.return_value = subprocess.CompletedProcess([], 0, b"p318\n" + record + b"\nn/file\n", b"")
            self.assertTrue(usage.checkout_busy(self.work))
        self.probe.reset_mock()
        (self.work / ".git").write_text("gitdir: synthetic")
        (self.work / "index.lock").touch()
        self.probe.return_value = subprocess.CompletedProcess([], 0, bytes(self.work), b"")
        self.assertTrue(usage.checkout_busy(self.work))
        self.probe.assert_called_once()
