#!/usr/bin/env python3
"""Focused tests for HqArchivePolicy native dispatch, parity, negative controls, and fallback."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_hq_archive as ha
from support import native_probe_transport
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS


class HqArchivePolicyNativeTests(unittest.TestCase):
    def test_operations_are_registered_as_isolated_completion_probes(self) -> None:
        for op in (
            "hq-archive-subrequest-links",
            "hq-archive-subrequest-groups",
            "hq-archive-cli-validate",
            "hq-archive-classify-eligibility",
            "hq-archive-index-plan",
            "hq-archive-project-report",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_link_order_duplicates_and_strict_replay(self):
        op = "hq-archive-subrequest-links"
        with patch.dict(os.environ, {"HOME": str(ROOT), "UNRELATED": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(native_probe_transport._process_environment(
                "--completion-probe", op)))
        subs = {
            Path("subreq-1.processed.json"): {"parentRunId": "private", "runId": "private",
                                             "previousRunId": 1, "inboxId": "", "continuedBy": "ignored"},
            Path("subreq-10.json"): {"inboxId": " ", "parentHqRunId": "missing"},
        }
        expected = [("subreq-1", "private"), ("subreq-1", "private"),
                    ("subreq-10", " "), ("subreq-10", "missing")]
        edges = [[0, "runId"], [0, "parentRunId"], [1, "inboxId"], [1, "parentHqRunId"]]
        with patch.object(NativeProbe, "available", return_value=False):
            self.assertEqual(expected, list(ha._subrequest_links(subs)))
        for reply in ({"edges": edges}, None, FileNotFoundError(), {"edges": edges[:-1]},
                      {"edges": edges[::-1]}, {"edges": [[0, "continuedBy"]]}, {"edges": [[2, "runId"]]},
                      {"edges": [], "extra": True}):
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=[reply]) as probe):
                self.assertEqual(expected, list(ha._subrequest_links(subs)))
            probe.assert_called_once_with("--completion-probe", op, {"rows": [
                {"runId": True, "inboxId": False, "previousRunId": False, "parentRunId": True, "parentHqRunId": False},
                {"runId": False, "inboxId": True, "previousRunId": False, "parentRunId": False, "parentHqRunId": True},
            ]})

    def test_subrequest_link_bounds(self):
        with patch.object(NativeProbe, "available", return_value=True), patch.object(NativeProbe, "request") as probe:
            for count in (0, 1, 4097):
                subs = {Path(f"subreq-{i}.json"): {"runId": "run"} for i in range(count)}
                self.assertEqual(count, len(list(ha._subrequest_links(subs))))
            probe.assert_not_called()

    def test_subrequest_grouping_matches_exact_keys_and_strips_environment(self):
        op = "hq-archive-subrequest-groups"
        with patch.dict(os.environ, {"HOME": str(ROOT), "UNRELATED": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(native_probe_transport._process_environment(
                "--completion-probe", op)))
        names = ["subreq-1.첨부.json", "subreq-10.json", "subreq-1.processed.json",
                 "subreq-100.json", "subreq-2.json"]
        paths = [ROOT / name for name in names]
        eligible = {"subreq-1", "subreq-10", "subreq-2"}
        args = (dict.fromkeys(paths), eligible, {"subreq-10": {}}, {"subreq-2": {}})
        with patch.object(NativeProbe, "available", return_value=False):
            expected = ha._subrequest_groups(*args)
        self.assertEqual({"subreq-1": [paths[0], paths[2]]}, expected)
        for reply in ({"groups": {"subreq-1": [0, 2]}}, None, OSError(),
                      {"groups": {"subreq-1": [2, 0]}}, {"groups": {"subreq-10": [1]}},
                      {"groups": {"subreq-1": [0, 99]}}, {"groups": {"subreq-100": [3]}}):
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", side_effect=[reply]
            ) as request:
                self.assertEqual(expected, ha._subrequest_groups(*args))
                request.assert_called_once_with("--completion-probe", op, {
                    "names": names, "eligible": sorted(eligible), "shadowed": ["subreq-10", "subreq-2"],
                })

    def test_empty_and_oversized_subrequests_stay_local(self):
        with patch.object(NativeProbe, "available", return_value=True), patch.object(NativeProbe, "request") as probe:
            for size in (0, 4097):
                paths = [Path(f"subreq-{i}.json") for i in range(size)]
                result = ha._subrequest_groups(dict.fromkeys(paths), {"subreq-0"}, {}, {})
                self.assertEqual({"subreq-0": paths[:1]} if size else {}, result)
            probe.assert_not_called()

    def test_cli_validate_dispatches_native_and_rejects_forged_replies(self) -> None:
        argv = ["--proj", "/tmp/p", "--d=14", "preview"]
        expected = {
            "status": "ok", "action": "preview", "project": "/tmp/p", "days": 14,
            "exit_code": 0, "error_kind": None, "error_detail": None,
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as probe,
        ):
            self.assertIs(expected, ha.validate_hq_archive_cli_args(argv))
            probe.assert_called_once_with("--completion-probe", "hq-archive-cli-validate", {"argv": argv})

        # Negative controls: forged ok / bool exit_code / non-positive days / bad action fail closed.
        for bad_argv, expected_kind in (
            (["--project", "/tmp/p", "--days", "0", "apply"], "invalid_days"),
            (["--project", "/tmp/p", "--days", "abc", "preview"], "invalid_int"),
            (["--project", "/tmp/p", "delete"], "invalid_action"),
            (["preview"], "missing_required"),
        ):
            for forged in (None, expected, {**expected, "exit_code": False}):
                with (
                    patch.object(NativeProbe, "available", return_value=True),
                    patch.object(NativeProbe, "request", return_value=forged),
                ):
                    res = ha.validate_hq_archive_cli_args(bad_argv)
                    self.assertEqual("error", res["status"])
                    self.assertEqual(expected_kind, res["error_kind"])
                    self.assertIs(2, res["exit_code"])

    def test_eligibility_classification_dispatches_and_protects_open_records(self) -> None:
        cutoff = datetime(2026, 12, 12, tzinfo=timezone.utc)
        ok_row = {"runId": "r1", "state": "done", "finishedAt": "2026-12-01T09:00:00+09:00",
                  "sessionClosed": True, "sessionId": "s1"}
        ok_reply = {"eligible": True, "reason": None, "archive_month": "2026-12"}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=ok_reply) as probe,
        ):
            self.assertIs(ok_reply, ha.classify_hq_archive_eligibility("run", "r1", ok_row, cutoff=cutoff))
            self.assertEqual("hq-archive-classify-eligibility", probe.call_args.args[1])

        # Forged {"eligible": True} cannot archive open sessions, naive timestamps, unreported leader receipts, or active subs.
        cases = [
            (dict(kind="run", key="r1", row={**ok_row, "sessionClosed": 1}, cutoff=cutoff), "open_session"),
            (dict(kind="run", key="r1", row={**ok_row, "finishedAt": "2026-12-01T00:00:00"}, cutoff=cutoff),
             "missing_or_unexpired_timestamp"),
            (dict(kind="lead_receipt", key="leadreq-a",
                  row={"id": "leadreq-a", "state": "done", "doneAt": "2026-12-01T00:00:00Z"},
                  cutoff=cutoff, request_source="leader", reported_marker_present=False),
             "unreported_leader_result"),
            (dict(kind="sub_request", key="subreq-a", row={"runId": "r1"},
                  filename="subreq-a.processed.json", run_present=True, waiting_request_exists=True),
             "active_sub_request_file"),
        ]
        for kwargs, expected_reason in cases:
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=ok_reply),
            ):
                verdict = ha.classify_hq_archive_eligibility(**kwargs)
                self.assertFalse(verdict["eligible"])
                self.assertEqual(expected_reason, verdict["reason"])

    def test_index_plan_resolve_and_report_projection_fail_closed(self) -> None:
        existing = [{"source": "runs/a", "path": "archive/2026-11/runs/a"}]
        changed = [{"source": "runs/a", "path": "archive/2026-12/runs/a"}]
        forged_allow = {"allow_apply": True, "reason": None, "merged_entries": changed}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_allow) as probe,
        ):
            res = ha.plan_hq_archive_index_apply(existing, changed)
            self.assertEqual({"allow_apply": False, "reason": "destination_changed", "merged_entries": []}, res)
            self.assertEqual("hq-archive-index-plan", probe.call_args.args[1])

        resolved_reply = {"valid": True, "resolved": "archive/2026-11/runs/a/status.json",
                          "from_archive": True, "reason": None}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=resolved_reply),
        ):
            self.assertIs(resolved_reply, ha.resolve_hq_archive_path("runs/a/status.json", existing, live_exists=False))
            bad = ha.resolve_hq_archive_path("../outside", existing, live_exists=False)
            self.assertEqual({"valid": False, "resolved": None, "from_archive": False,
                              "reason": "unsafe_archive_path"}, bad)

        plan = [{"source": "runs/b", "files": 2, "bytes": 30}, {"source": "runs/a", "files": 1, "bytes": 12}]
        expected_report = {"entries": [plan[1], plan[0]], "files": 3, "bytes": 42}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected_report) as probe,
        ):
            self.assertIs(expected_report, ha.project_hq_archive_report(plan))
            self.assertEqual("hq-archive-project-report", probe.call_args.args[1])

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={**expected_report, "files": True}),
        ):
            safe = ha.project_hq_archive_report(plan)
            self.assertEqual(expected_report, safe)
            self.assertIs(int, type(safe["files"]))

    def test_fallback_when_native_probe_unavailable(self) -> None:
        with (
            patch.object(NativeProbe, "available", return_value=False),
            patch.object(NativeProbe, "request", side_effect=AssertionError("should not invoke native")),
        ):
            self.assertEqual("help", ha.validate_hq_archive_cli_args(["--help"])["status"])
            self.assertEqual(
                {"eligible": True, "reason": None, "archive_month": None},
                ha.classify_hq_archive_eligibility("sub_request", "subreq-a", {"runId": "r1"},
                                                   filename="subreq-a.processed.json", run_present=True),
            )
            self.assertEqual(
                {"allow_apply": False, "reason": "candidates_changed", "merged_entries": []},
                ha.plan_hq_archive_index_apply([], [], preview_matches=False),
            )
            self.assertEqual({"entries": [], "files": 0, "bytes": 0}, ha.project_hq_archive_report([]))


if __name__ == "__main__":
    unittest.main()
