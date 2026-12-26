"""Real Git review inputs through the Rust assembly transport and Python oracle."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import test_agent_review_packet as fixture
from agent_review_packet import ReviewPacket
from agent_review_packet_assembly import ReviewAssembly
from native_launcher_support import NATIVE as LAUNCHER


class ReviewPacketProfiles(unittest.TestCase):
    setUp = fixture.ReviewPacketTest.setUp
    write = fixture.ReviewPacketTest.write

    def compare(self, paths, **options):
        home = self.base / "home"
        bin_dir = home / ".moru/bin"
        bin_dir.mkdir(parents=True)
        root = Path(__file__).resolve().parents[1]
        (bin_dir.parent / "moru-root").write_text(str(root), encoding="utf-8")
        (bin_dir / "moru-hook-native").symlink_to(LAUNCHER)
        env = {"HOME": str(home), "PATH": os.defpath, "PYTHONUTF8": "1"}
        with patch.dict(os.environ, {**env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            reference = ReviewPacket.build(self.root, paths, **options)
        with patch.dict(os.environ, env, clear=True), patch.object(
            ReviewAssembly, "build", side_effect=AssertionError("Python assembly fallback")
        ):
            native = ReviewPacket.build(self.root, paths, **options)
        self.assertEqual(ReviewPacket.render(reference), ReviewPacket.render(native))
        self.assertFalse((self.root / "EXECUTED").exists())
        return native

    def test_resolved_and_missing_contexts(self):
        packet = self.compare(["app.py"], contexts=fixture.CONTEXTS, checks=fixture.CHECKS)
        self.assertEqual({"Fixture", "unrelated"}, {row["symbol"] for row in packet["contexts"]})
        self.assertIn("symbol_not_found", {row["reason"] for row in packet["omissions"]})

    def test_findings_use_native_section_assembly(self):
        packet = self.compare(["app.py"], findings=[{
            "id": "F-OPEN",
            "file": "app.py",
            "line": 1,
            "severity": "high",
            "claim": "Review the changed helper",
            "state": "open",
        }])
        self.assertEqual(["F-OPEN"], [row["id"] for row in packet["findings"]])

    def test_deleted_source(self):
        fixture.git(self.root, "rm", "-qf", "notes.txt")
        packet = self.compare(["notes.txt", "app.py"])
        self.assertEqual("deleted", packet["files"][0]["status"])
        self.assertIn("-first", packet["diffs"][0]["lines"])

    def test_section_count_with_context(self):
        self.write("big.py", "".join(f"def item{i}():\n    return {i}\n\n" for i in range(150)))
        packet = self.compare(["big.py"], contexts=["fixtures.py:Fixture"], max_bytes=500000)
        self.assertIn("section_count_budget", {row["reason"] for row in packet["omissions"]})
        self.assertEqual(["Fixture"], [row["symbol"] for row in packet["contexts"]])

    def test_cross_file_contract(self):
        self.write("api.py", "def fetch(timeout: int = 3):\n    return timeout\n")
        fixture.git(self.root, "add", "api.py")
        fixture.git(self.root, "commit", "-qm", "api baseline")
        self.write("app.py", "from api import fetch\n\ndef run():\n    return fetch(timeout=4)\n")
        packet = self.compare(["app.py"])
        self.assertIn(("api.py", "fetch"), {(row["path"], row["symbol"]) for row in packet["contracts"]})

    def test_source_line_budget_preserves_other_inputs(self):
        self.write("big.py", "value = 1\n" * 5000)
        packet = self.compare(["big.py", "app.py"])
        self.assertIn(
            {"kind": "source", "path": "big.py", "reason": "source_line_budget"},
            packet["omissions"],
        )
        self.assertEqual({"app.py"}, {row["path"] for row in packet["definitions"]})


if __name__ == "__main__":
    LAUNCHER = Path(sys.argv.pop(1)).resolve(strict=True)
    unittest.main(verbosity=2)
