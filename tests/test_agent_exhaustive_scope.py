"""Regression tests for exhaustive-scope manifest enumeration, 4-state ledger, and Stop continuation."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from agent_exhaustive_scope import (
    create_manifest,
    exhaustive_completion_failures,
    exhaustive_stop_continuation_note,
    is_exhaustive_request,
    next_batch,
    reconcile_manifest,
    record_item_status,
)


class AgentExhaustiveScopeTests(unittest.TestCase):
    def test_detects_korean_and_english_exhaustive_requests(self) -> None:
        self.assertTrue(is_exhaustive_request("여기 있는 워크트리를 전부 정리해줘"))
        self.assertTrue(is_exhaustive_request("나머지 브랜치 싹 다 정리"))
        self.assertTrue(is_exhaustive_request("Clean up all merged worktrees to the end"))
        self.assertFalse(is_exhaustive_request("Fix one typo in README.md"))

    def test_eight_worktrees_four_cleaned_fails_finish_and_one_blocked_allows_remaining_seven(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-1"
            run_dir.mkdir()
            evidence = run_dir / "preflight.json"
            evidence.write_text(json.dumps({"project": tmp}), encoding="utf-8")

            items = [f"wt-{i}" for i in range(1, 9)]
            create_manifest(evidence, kind="explicit", items=items, batch_size=4)

            # First batch of 4 completed
            first_batch = next_batch(evidence)
            self.assertEqual(first_batch, ["wt-1", "wt-2", "wt-3", "wt-4"])
            for item_id in first_batch:
                record_item_status(evidence, item_id, "verified_done")

            # Finish must reject because 4 remain unexamined
            failures = exhaustive_completion_failures(Path(tmp), evidence)
            self.assertEqual(len(failures), 1)
            self.assertIn("4 unexamined", failures[0])

            # Stop hook must emit next batch prompt
            note = exhaustive_stop_continuation_note(evidence)
            self.assertIsNotNone(note)
            self.assertIn("wt-5", note or "")

            # Mark wt-5 blocked; next_batch must skip blocked wt-5 and return wt-6..wt-8
            record_item_status(evidence, "wt-5", "blocked", reason="active session still running")
            remaining = next_batch(evidence)
            self.assertEqual(remaining, ["wt-6", "wt-7", "wt-8"])

            # Complete wt-6, wt-7, preserve wt-8
            record_item_status(evidence, "wt-6", "verified_done")
            record_item_status(evidence, "wt-7", "verified_done")
            record_item_status(evidence, "wt-8", "preserved", reason="unmerged user branch")

            # Unexamined is now 0, blocked is 1 -> Stop hook stops looping, finish reports partial blocked
            self.assertIsNone(exhaustive_stop_continuation_note(evidence))
            report = reconcile_manifest(evidence)
            assert report is not None
            self.assertEqual(report.unexamined, 0)
            self.assertEqual(report.verified_done, 6)
            self.assertEqual(report.preserved, 1)
            self.assertEqual(report.blocked, 1)
            self.assertIn("열거 8 / 완료 6 / 보존 1 / 차단 1 / 미조사 0", report.summary_line)

            # Once wt-5 is resolved as preserved, finish passes cleanly
            record_item_status(evidence, "wt-5", "preserved", reason="confirmed active")
            self.assertEqual(exhaustive_completion_failures(Path(tmp), evidence), [])

    def test_re_enumeration_reverts_falsely_claimed_done_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-2"
            run_dir.mkdir()
            evidence = run_dir / "preflight.json"
            evidence.write_text("{}", encoding="utf-8")

            create_manifest(evidence, kind="worktrees", items=["/wt/a", "/wt/b"])
            record_item_status(evidence, "/wt/a", "verified_done")
            record_item_status(evidence, "/wt/b", "verified_done")

            # Fresh re-enumeration shows /wt/b still exists on disk!
            report = reconcile_manifest(evidence, current_items=["/wt/b", "/wt/new-c"])
            assert report is not None
            self.assertEqual(report.verified_done, 1)
            self.assertEqual(report.unexamined, 1)
            self.assertEqual(report.unexamined_ids, ("/wt/b",))
            self.assertEqual(report.new_candidates, ("/wt/new-c",))


    def test_small_change_allows_benign_compatibility_and_names_real_risky_concern(self):
        from workflow_request import infer_concerns_from_request
        from workflow_route import resolve_docs

        benign_req = "Fix JSON parser compatibility (호환성) and z-index 레이어 경계 bug in one file"
        benign = resolve_docs(
            command="small-change",
            platform=None,
            concerns=infer_concerns_from_request(benign_req),
            request_text=benign_req,
        )
        self.assertEqual([], benign["blocking"])

        risky_req = "Run database migration for users table"
        risky = resolve_docs(
            command="small-change",
            platform=None,
            concerns=infer_concerns_from_request(risky_req),
            request_text=risky_req,
        )
        self.assertTrue(
            any("migration" in msg for msg in risky["blocking"]),
            f"Expected blocking message naming migration, got {risky['blocking']}",
        )


if __name__ == "__main__":
    unittest.main()
