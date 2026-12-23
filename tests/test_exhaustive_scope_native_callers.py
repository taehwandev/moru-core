"""Focused Python fixture tests for exhaustive-scope native pure-decision callers and fallbacks."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import agent_exhaustive_scope as scope
from support.native_probe_transport import NativeProbe


def _completed(stdout: str, returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["git"], returncode=returncode, stdout=stdout, stderr="")


class ExhaustiveScopeNativeCallersTests(unittest.TestCase):
    def test_reference_splitlines_and_python_whitespace(self):
        cases = [
            (scope.enumerate_worktrees, "worktree /root\r\nworktree /한글\x1f\u2028worktree /a\x1cworktree /a",
             ["/a", "/한글"]),
            (scope.enumerate_merged_branches, "* main\v+ active\u2029\x1ftopic\x1f\r\nother", ["other", "topic"]),
        ]
        for reader, stdout, expected in cases:
            with patch.object(scope.subprocess, "run", return_value=_completed(stdout)), \
                    patch.object(NativeProbe, "request", return_value=None):
                self.assertEqual(reader(Path("/repo")), expected)

    def test_enumerate_worktrees_uses_prepared_porcelain_dto_and_falls_back(self) -> None:
        porcelain = (
            "worktree /repo/primary\n"
            "HEAD 1111111\n\n"
            "worktree /repo/wt-b  \n"
            "worktree /repo/wt-a\n"
            "worktree /repo/wt-b\n"
        )
        expected = ["/repo/wt-a", "/repo/wt-b"]
        with (
            patch.object(scope.subprocess, "run", return_value=_completed(porcelain)),
            patch.object(NativeProbe, "request", return_value={"worktrees": expected}) as probe,
        ):
            self.assertEqual(scope.enumerate_worktrees(Path("/repo/primary")), expected)
            probe.assert_called_once_with(
                "--completion-probe",
                "exhaustive-worktree-porcelain",
                {"stdout": porcelain},
            )
            for decline in (
                None,
                {},
                {"worktrees": [123]},
                {"worktrees": expected, "extra": 1},
            ):
                probe.return_value = decline
                self.assertEqual(scope.enumerate_worktrees(Path("/repo/primary")), expected)
            probe.side_effect = OSError("sandboxed home")
            self.assertEqual(scope.enumerate_worktrees(Path("/repo/primary")), expected)

    def test_enumerate_worktrees_skips_probe_on_git_error_or_oversized_stdout(self) -> None:
        with (
            patch.object(scope.subprocess, "run", return_value=_completed("", returncode=128)),
            patch.object(NativeProbe, "request") as probe,
        ):
            self.assertEqual(scope.enumerate_worktrees(Path("/repo")), [])
            probe.assert_not_called()

        oversized = "worktree /repo/primary\nworktree /repo/wt-a\n" + ("# pad\n" * 50_000)
        with (
            patch.object(scope.subprocess, "run", return_value=_completed(oversized)),
            patch.object(NativeProbe, "request") as probe,
        ):
            self.assertEqual(scope.enumerate_worktrees(Path("/repo")), ["/repo/wt-a"])
            probe.assert_not_called()

    def test_enumerate_merged_branches_keeps_protected_filter_in_python_and_falls_back(self) -> None:
        branch_stdout = "* main\n+ feat/active\n  zeta\n  master\n  main\n  alpha\n  zeta\n\n"
        expected = ["alpha", "zeta"]
        with (
            patch.object(scope.subprocess, "run", return_value=_completed(branch_stdout)),
            patch.object(
                NativeProbe,
                "request",
                return_value={"branches": ["alpha", "main", "master", "zeta"]},
            ) as probe,
        ):
            self.assertEqual(scope.enumerate_merged_branches(Path("/repo")), expected)
            probe.assert_called_once_with(
                "--completion-probe",
                "exhaustive-merged-branches",
                {"stdout": branch_stdout},
            )
            for decline in (
                None,
                {},
                {"branches": [None]},
                {"branches": expected, "extra": True},
            ):
                probe.return_value = decline
                self.assertEqual(scope.enumerate_merged_branches(Path("/repo")), expected)
            probe.side_effect = OSError("sandboxed home")
            self.assertEqual(scope.enumerate_merged_branches(Path("/repo")), expected)

    def test_enumerate_merged_branches_skips_probe_on_git_error_or_oversized_stdout(self) -> None:
        with (
            patch.object(scope.subprocess, "run", return_value=_completed("", returncode=1)),
            patch.object(NativeProbe, "request") as probe,
        ):
            self.assertEqual(scope.enumerate_merged_branches(Path("/repo")), [])
            probe.assert_not_called()

        oversized = "  alpha\n" + ("  \n" * 100_000)
        with (
            patch.object(scope.subprocess, "run", return_value=_completed(oversized)),
            patch.object(NativeProbe, "request") as probe,
        ):
            self.assertEqual(scope.enumerate_merged_branches(Path("/repo")), ["alpha"])
            probe.assert_not_called()

    def test_next_batch_sends_only_bounded_id_status_pairs_and_falls_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp) / "preflight.json"
            evidence.write_text("{}", encoding="utf-8")
            scope.create_manifest(
                evidence,
                kind="explicit",
                items=["wt-1", "wt-2", "wt-3", "wt-4", "wt-5", "wt-6"],
                batch_size=2,
            )
            scope.record_item_status(evidence, "wt-1", "verified_done")
            scope.record_item_status(evidence, "wt-2", "blocked", reason="private blocker prose")
            scope.record_item_status(evidence, "wt-4", "preserved", reason="private preserve note")

            expected = ["wt-3", "wt-5"]
            expected_payload = {
                "entries": [
                    ["wt-1", "verified_done"],
                    ["wt-2", "blocked"],
                    ["wt-3", "unexamined"],
                    ["wt-4", "preserved"],
                    ["wt-5", "unexamined"],
                    ["wt-6", "unexamined"],
                ],
                "limit": 2,
            }
            with patch.object(NativeProbe, "request", return_value={"batch": expected}) as probe:
                self.assertEqual(scope.next_batch(evidence), expected)
                probe.assert_called_once_with(
                    "--completion-probe",
                    "exhaustive-manifest-batch",
                    expected_payload,
                )
                serialized = json.dumps(probe.call_args.args[2])
                self.assertNotIn("private blocker prose", serialized)
                self.assertNotIn("private preserve note", serialized)
                self.assertNotIn(str(evidence), serialized)

                for decline in (
                    None,
                    {},
                    ["batch"],
                    {"batch": []},
                    {"batch": ["wt-3"]},
                    {"batch": ["wt-5", "wt-3"]},
                    {"batch": ["wt-3", "wt-6"]},
                    {"batch": ["wt-3", "wt-3"]},
                    {"batch": ["wt-3", "unknown"]},
                    {"batch": ["wt-3", "wt-2"]},
                    {"batch": expected, "extra": 1},
                ):
                    probe.return_value = decline
                    self.assertEqual(scope.next_batch(evidence), expected)
                probe.side_effect = OSError("sandboxed home")
                self.assertEqual(scope.next_batch(evidence), expected)

    def test_next_batch_skips_probe_on_missing_manifest_or_out_of_bound_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "preflight.json"
            with patch.object(NativeProbe, "request") as probe:
                self.assertEqual(scope.next_batch(missing), [])
                probe.assert_not_called()

            long_id = "w" * (scope._NATIVE_MAX_ITEM_ID_BYTES + 1)
            scope.create_manifest(missing, kind="explicit", items=[long_id], batch_size=2)
            with patch.object(NativeProbe, "request") as probe:
                self.assertEqual(scope.next_batch(missing), [long_id])
                probe.assert_not_called()

            scope.create_manifest(missing, kind="explicit", items=["wt-1"], batch_size=2)
            with patch.object(NativeProbe, "request") as probe:
                self.assertEqual(
                    scope.next_batch(missing, limit=scope._NATIVE_MAX_ENTRIES + 1),
                    ["wt-1"],
                )
                probe.assert_not_called()

    def test_next_batch_falls_back_for_non_utf8_manifest_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp) / "preflight.json"
            evidence.write_text("{}", encoding="utf-8")
            item_id = "legacy-\ud800"
            manifest = {"schema_version": 1, "items": {item_id: {"status": "unexamined"}}}
            evidence.with_name(scope.MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
            with patch.object(NativeProbe, "request") as probe:
                self.assertEqual(scope.next_batch(evidence), [item_id])
                probe.assert_not_called()


if __name__ == "__main__":
    unittest.main()
