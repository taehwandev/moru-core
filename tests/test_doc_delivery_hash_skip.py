"""Regression tests for P1 doc delivery scratch short-circuit and content-hash dedupe."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from agent_doc_delivery_guard import dedupe_delivery_payload, is_non_project_scratch_edit


class DocDeliveryHashSkipTests(unittest.TestCase):
    def test_scratch_edits_outside_project_short_circuit_but_project_edits_do_not(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "repo"
            project.mkdir()
            evidence = project / "preflight.json"
            evidence.write_text(json.dumps({"project": str(project)}), encoding="utf-8")

            scratch = Path("/Users/test/.gemini/antigravity-cli/brain/conv-1/scratch/analyze.py")
            self.assertTrue(is_non_project_scratch_edit([scratch], evidence))

            tmp_file = Path("/tmp/oneoff.py")
            self.assertTrue(is_non_project_scratch_edit([tmp_file], evidence))

            # Project file must NOT short-circuit
            real_file = project / "src" / "app.py"
            self.assertFalse(is_non_project_scratch_edit([real_file], evidence))
            self.assertFalse(is_non_project_scratch_edit([scratch, real_file], evidence))

    def test_identical_payload_is_suppressed_and_compacted_returns_one_liner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "required-docs-delivered.json"
            body = "=== SKILL.md ===\nLong guidance body"

            # First delivery passes full body
            self.assertEqual(dedupe_delivery_payload(marker, body, compacted=False), body)
            # Identical non-compacted delivery is completely suppressed (0 tokens)
            self.assertEqual(dedupe_delivery_payload(marker, body, compacted=False), "")
            # Identical post-compaction delivery returns compact 1-line unchanged notice
            compact_msg = dedupe_delivery_payload(marker, body, compacted=True)
            self.assertIn("unchanged", compact_msg)
            self.assertLess(len(compact_msg), 90)
            # Changed content passes through in full
            updated = body + "\nNew rule"
            self.assertEqual(dedupe_delivery_payload(marker, updated, compacted=False), updated)


if __name__ == "__main__":
    unittest.main()
