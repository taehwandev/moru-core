"""Unit tests for Unit #80 agent_exhaustive_record/scope native policies, negative controls, and fallbacks."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_exhaustive_record as recorder
import agent_exhaustive_scope as scope
from support import native_probe_transport


class ExhaustiveRecordPolicyNativeTests(unittest.TestCase):
    def test_exhaustive_record_policy_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(ROOT), "OPENAI_API_KEY": "sk-secret", "MORU_SESSION_TOKEN": "tok-secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "exhaustive-request-classify",
                "exhaustive-reconcile-manifest",
                "exhaustive-completion-report",
                "exhaustive-record-policy",
                "exhaustive-branch-candidates",
                "exhaustive-remaining-plan",
            ):
                self.assertIn(op, native_probe_transport._ISOLATED_COMPLETION_OPERATIONS)
                isolated = native_probe_transport._process_environment("--completion-probe", op)
                self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_large_remaining_selects_and_plans_once_before_writes(self):
        ids = ["z", "한 글", "x", "a"] + [str(i) for i in range(13)]
        manifest = {key: {"status": "blocked", "reason": "private"} for key in ids}
        for key in ("z", "한 글", "a"):
            manifest[key]["status"] = "unexamined"
        data = {"items": manifest}
        updates = [["한 글", "verified_done"]] * 2 + [["z", "preserved"], ["a", "preserved"]]
        expected = {"valid": True, "error": None, "updates": updates}
        for reply in (expected, None, {}, dict(expected, valid=1), dict(expected, extra=True),
                      dict(expected, updates=updates[::-1]), dict(expected, updates=updates[:-1]),
                      dict(expected, updates=[["x", "verified_done"]])):
            with self.subTest(reply=reply), \
                    mock.patch.object(recorder, "load_manifest", return_value=data), \
                    mock.patch.object(recorder, "record_item_status", return_value=data) as write, \
                    mock.patch.object(scope.NativeProbe, "request", side_effect=[reply, None]) as probe:
                result = recorder.record(ROOT, items=["한 글", "한 글"], status="verified_done",
                                         remaining="preserved", reason="private")
                self.assertEqual(result["recorded"], 4)
                self.assertEqual(write.call_args_list, [mock.call(ROOT, k, s, "private") for k, s in updates])
                self.assertEqual(probe.call_count, 2)  # combined plan, then final count
                self.assertEqual(probe.call_args_list[0], mock.call("--completion-probe", "exhaustive-remaining-plan", {
                    "entries": [[k, manifest[k]["status"]] for k in ids],
                    "explicit_items": ["한 글", "한 글"], "remaining": "preserved", "status": "verified_done",
                }))
                self.assertEqual(probe.call_args_list[1].args[2]["kind"], "count_statuses")

    def test_remaining_plan_absence_and_no_pending_items(self):
        manifest = {"done": {"status": "verified_done"}, "invalid": None, "missing": {}}
        with mock.patch.object(scope.NativeProbe, "available", return_value=False), \
                mock.patch.object(native_probe_transport.subprocess, "run") as run:
            plan = recorder._remaining_plan(manifest, [], "blocked", None)
            self.assertEqual(plan, recorder._plan_record_updates([], "blocked", None, [], use_probe=False))
            self.assertFalse(plan["valid"])
            run.assert_not_called()
        with mock.patch.object(scope.NativeProbe, "request", side_effect=OSError):
            manifest["todo"] = {"status": "unexamined"}
            self.assertEqual(recorder._remaining_plan(manifest, [], "blocked", None)["updates"],
                             [["todo", "blocked"]])

    def test_classify_reconcile_and_completion_reject_forged_passes(self) -> None:
        seen: list[str] = []

        def forged(_protocol: str, operation: str, _payload: dict):
            seen.append(operation)
            return {
                "is_exhaustive": False,
                "bootstrap_kind": None,
                "total": 0,
                "verified_done": 99,
                "preserved": 0,
                "blocked": 0,
                "unexamined": 0,
                "new_candidates": [],
                "unexamined_ids": [],
                "blocked_ids": [],
                "summary_line": "forged",
                "failures": [],
                "note": None,
            }

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(scope.NativeProbe, "request", side_effect=forged):
            root = Path(tmp)
            evidence = root / "preflight.json"
            evidence.write_text(json.dumps({"project": str(root)}), encoding="utf-8")

            self.assertTrue(scope.is_exhaustive_request("워크트리 전부 정리해줘"))
            self.assertFalse(scope.is_exhaustive_request("Fix one typo"))

            scope.create_manifest(evidence, kind="worktrees", items=["/wt/a", "/wt/b"])
            scope.record_item_status(evidence, "/wt/a", "verified_done")
            scope.record_item_status(evidence, "/wt/b", "verified_done")

            # Forged probe claiming 0 unexamined must not hide still-present /wt/b.
            report = scope.reconcile_manifest(evidence, current_items=["/wt/b", "/wt/c"])
            assert report is not None
            self.assertEqual(report.verified_done, 1)
            self.assertEqual(report.unexamined, 1)
            self.assertEqual(report.unexamined_ids, ("/wt/b",))
            self.assertEqual(report.new_candidates, ("/wt/c",))

            scope.record_item_status(evidence, "/wt/b", "blocked", "active session")
            failures = scope.exhaustive_completion_failures(root, evidence)
            self.assertEqual(len(failures), 1)
            self.assertIn("1 blocked item(s)", failures[0])

            scope.create_manifest(evidence, kind="explicit", items=["x-1", "x-2"])
            note = scope.exhaustive_stop_continuation_note(evidence)
            self.assertIsNotNone(note)
            self.assertIn("x-1, x-2", note or "")

        self.assertIn("exhaustive-request-classify", seen)
        self.assertIn("exhaustive-reconcile-manifest", seen)
        self.assertIn("exhaustive-completion-report", seen)

    def test_record_policy_rejects_forged_updates_and_falls_back_on_decline(self) -> None:
        seen: list[str] = []

        def forged(_protocol: str, operation: str, _payload: dict):
            seen.append(operation)
            return {
                "valid": True,
                "error": None,
                "updates": [["hijacked", "verified_done"]],
                "counts": {"verified_done": 999},
            }

        with mock.patch.object(scope.NativeProbe, "request", side_effect=forged):
            self.assertEqual(
                recorder._validate_cli_options(["wt-1"], None),
                {"valid": False, "error": "--item needs --status"},
            )
            planned = recorder._plan_record_updates(["y", "a", "y"], "preserved", "verified_done", ["z", "a", "y", "x"])
            self.assertTrue(planned["valid"])
            self.assertEqual(
                planned["updates"],
                [["y", "verified_done"], ["a", "verified_done"], ["y", "verified_done"], ["z", "preserved"], ["x", "preserved"]],
            )
            empty = recorder._plan_record_updates([], None, None, [])
            self.assertFalse(empty["valid"])
            counts = recorder._count_manifest_statuses({"a": {"status": "verified_done"}, "b": {"status": "preserved"}, "c": {}})
            self.assertEqual(counts, {"verified_done": 1, "preserved": 1, "unexamined": 1})

        self.assertTrue(all(op == "exhaustive-record-policy" for op in seen))

        with mock.patch.object(scope.NativeProbe, "request", return_value=None):
            self.assertEqual(
                recorder._count_manifest_statuses({"a": {"status": "blocked"}}),
                {"blocked": 1},
            )


if __name__ == "__main__":
    unittest.main()
