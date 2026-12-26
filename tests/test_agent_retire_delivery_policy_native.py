#!/usr/bin/env python3
"""Focused tests for RetireDeliveryPolicy native dispatch, parity, negative controls, and fallback."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_retire_delivery as rd
from support import native_probe_transport
from support.native_probe_transport import NativeProbe, _ISOLATED_COMPLETION_OPERATIONS


class RetireDeliveryPolicyNativeTests(unittest.TestCase):
    def test_operations_are_registered_as_isolated_completion_probes(self) -> None:
        for op in (
            "retire-delivery-byte-registration",
            "retire-delivery-plan",
            "retire-delivery-cli-validate",
            "retire-delivery-validate-target",
            "retire-delivery-forge-remote-policy",
            "retire-delivery-registered-checkout",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_byte_registration_keeps_paths_local_and_rejects_forged_indices(self):
        op = "retire-delivery-byte-registration"
        with patch.dict(os.environ, {"HOME": str(ROOT), "UNRELATED": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(native_probe_transport._process_environment(
                "--completion-probe", op)))
        raw = b"/private-task-\xff"
        other = b"worktree /other\0HEAD abc\0branch refs/heads/task-old"
        task = b"worktree " + raw + b"\0HEAD abc\0branch refs/heads/task"
        with patch.object(NativeProbe, "available", return_value=False):
            self.assertEqual(raw, rd._byte_registration([other, task], "task", "abc"))
        for reply in ({"index": 1}, None, FileNotFoundError(), {"index": 0}, {"index": -1},
                      {"index": None}, {"index": 99}, {"index": 0, "extra": True}):
            with (patch.object(rd, "_git", return_value=other + b"\0\0" + task),
                  patch.object(Path, "resolve", autospec=True, side_effect=lambda path: path),
                  patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=[reply]) as probe):
                path = rd.registered_checkout(ROOT, "task", "abc")
            self.assertEqual(raw, os.fsencode(path))
            probe.assert_called_once_with("--completion-probe", op, {
                "matches": [[False, True], [True, True]],
            })

    def test_byte_registration_requires_unique_branch_even_with_one_correct_head(self):
        good = b"worktree /task-\xff\0HEAD abc\0branch refs/heads/task"
        moved = good.replace(b"HEAD abc", b"HEAD abcd")
        with (patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", return_value={"index": 0}) as probe):
            for blocks in ([good, moved], [moved, good], [moved], [good, good], [b"worktree /other"]):
                with self.assertRaisesRegex(ValueError, "expected one registered checkout"):
                    rd._byte_registration(blocks, "task", "abc")
            probe.reset_mock()
            self.assertEqual(b"/task-\xff", rd._byte_registration([b""] * 4096 + [good], "task", "abc"))
            probe.assert_not_called()

    def test_plan_mode_matrix_and_environment(self):
        op = "retire-delivery-plan"
        with patch.dict(os.environ, {"HOME": str(ROOT), "UNRELATED": "private"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(native_probe_transport._process_environment(
                "--completion-probe", op)))
        for state in ("attached", "absent", "locked", "partial"):
            for mode in ("default", "delete_remote", "local_only", "integrate"):
                flags = {key: key == mode for key in ("delete_remote", "local_only", "integrate")}
                with patch.object(NativeProbe, "available", return_value=False):
                    expected = rd._retirement_plan(state, **flags)
                self.assertEqual(state == "attached" or (state == "absent" and mode == "delete_remote"),
                                 expected["allowed"])
                self.assertEqual(mode in ("local_only", "integrate"), expected["explicit_local"])
                self.assertEqual(mode == "delete_remote", "and remote removal" in expected["summary"])
                with patch.object(NativeProbe, "available", return_value=True), patch.object(
                    NativeProbe, "request", return_value=expected
                ) as request:
                    self.assertIs(expected, rd._retirement_plan(state, **flags))
                    request.assert_called_once_with("--completion-probe", op, {"state": state, **flags})

    def test_locked_checkout_cannot_be_approved_by_probe(self):
        expected = {"allowed": False, "attached": False, "explicit_local": False,
                    "summary": "verified local removal and remote removal"}
        for reply in (None, OSError(), dict(expected, allowed=True), dict(expected, attached=0),
                      dict(expected, explicit_local=True), dict(expected, extra=True)):
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", side_effect=[reply]
            ):
                result = rd._retirement_plan("locked", True, False, False)
                self.assertEqual(expected, result)
                self.assertIs(result["attached"], False)

    def test_retire_stops_before_remote_followup_on_locked_checkout(self):
        with patch.object(rd, "validate_delivery_target", return_value={"allowed": True}), \
                patch.object(rd, "_git", side_effect=[b"", b"refs/heads/main", b"", b"url"]), \
                patch.object(rd, "_forge"), patch.object(rd, "inspect_checkout", return_value="locked"), \
                patch.object(rd, "_remote") as remote, patch.object(NativeProbe, "available", return_value=False):
            with self.assertRaisesRegex(ValueError, "checkout locked"):
                rd.retire(ROOT, ROOT / "task", "owner/fix/task", "a" * 40, delete_remote=True)
            remote.assert_not_called()

    def test_cli_validate_enforces_no_abbrev_mutual_exclusion_and_fallback(self) -> None:
        tip = "a" * 40
        argv = ["owner/fix/topic", tip, "--local-only"]
        expected = {
            "status": "ok", "worktree": None, "branch": "owner/fix/topic", "tip": tip,
            "delete_remote": False, "local_only": True, "integrate_local": False,
            "exit_code": 0, "error_kind": None, "error_detail": None,
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=expected) as probe,
        ):
            self.assertIs(expected, rd.validate_delivery_cli_args(argv))
            probe.assert_called_once_with("--completion-probe", "retire-delivery-cli-validate", {"argv": argv})

        for bad_argv, expected_kind in (
            (["owner/fix/topic", tip, "--local-only", "--delete-remote"], "mutually_exclusive_modes"),
            (["owner/fix/topic", tip, "--local"], "unrecognized_arguments"),
            (["owner/fix/topic"], "missing_required"),
            (["--local-only=1", "owner/fix/topic", tip], "ignored_argument"),
        ):
            for forged in (None, expected, {**expected, "exit_code": False}):
                with (
                    patch.object(NativeProbe, "available", return_value=True),
                    patch.object(NativeProbe, "request", return_value=forged),
                ):
                    res = rd.validate_delivery_cli_args(bad_argv)
                    self.assertEqual("error", res["status"])
                    self.assertEqual(expected_kind, res["error_kind"])
                    self.assertIs(2, res["exit_code"])

    def test_target_validation_rejects_forged_approvals_for_protected_and_dirty_modes(self) -> None:
        tip = "a" * 40
        forged_allow = {"allowed": True, "error": None}
        cases = [
            (dict(branch="release/fix/t", tip=tip, local_only=True), "protected branch or conflicting mode"),
            (dict(branch="owner/perf/fast", tip=tip, delete_remote=True), "expected owner/type/task branch"),
            (dict(branch="owner/fix/t", tip="short", local_only=True), "full reviewed tip required"),
            (dict(branch="owner/fix/t", tip=tip, integrate=True, base="refs/heads/main", primary_dirty=True),
             "dirty integration checkout"),
            (dict(branch="owner/fix/t", tip=tip, local_only=True, base="refs/heads/main", origin_url="-bad"),
             "ambiguous origin"),
        ]
        for kwargs, expected_error in cases:
            with (
                patch.object(NativeProbe, "available", return_value=True),
                patch.object(NativeProbe, "request", return_value=forged_allow) as probe,
            ):
                verdict = rd.validate_delivery_target(**kwargs)
                self.assertEqual({"allowed": False, "error": expected_error}, verdict)
                self.assertEqual("retire-delivery-validate-target", probe.call_args.args[1])

    def test_forge_remote_merge_error_and_registered_checkout_fail_closed(self) -> None:
        tip = "a" * 40
        forged_valid = {"valid": True, "repo": "owner/repo", "error": None}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=forged_valid) as probe,
        ):
            bad_user = rd.verify_forge_policy("https://github.com/owner/repo.git", "owner/fix/t", "main", tip, gh_user="other")
            self.assertEqual("branch owner mismatch", bad_user["error"])
            bad_pr = rd.verify_forge_policy("https://github.com/owner/repo.git", "owner/fix/t", "main", tip,
                                            gh_user="owner", pulls=[{"merged_at": None, "base": {"ref": "main"}, "head": {"sha": tip}}])
            self.assertEqual("pull request does not prove integration", bad_pr["error"])
            self.assertEqual("retire-delivery-forge-remote-policy", probe.call_args.args[1])

        remote_lines = [
            "ref: refs/heads/main\tHEAD",
            f"{tip}\trefs/heads/main",
            f"{'b' * 40}\trefs/heads/owner/fix/t",
        ]
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"valid": True, "base_sha": tip, "remote_ref_sha": tip, "error": None}),
        ):
            moved = rd.verify_remote_symref(remote_lines, "refs/heads/owner/fix/t", "refs/heads/main", tip=tip)
            self.assertFalse(moved["valid"])
            self.assertEqual("remote branch moved", moved["error"])

        blocks = [["worktree /task", f"HEAD {tip}", "branch refs/heads/owner/fix/t"]]
        ok_wt = {"valid": True, "worktree": "/task", "error": None}
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value=ok_wt) as probe,
        ):
            self.assertIs(ok_wt, rd.select_registered_checkout(blocks, "/repo", "owner/fix/t", tip))
            self.assertEqual("retire-delivery-registered-checkout", probe.call_args.args[1])
            bad_wt = rd.select_registered_checkout(blocks, "/task", "owner/fix/t", tip)
            self.assertFalse(bad_wt["valid"])
            self.assertEqual("unsafe checkout registration", bad_wt["error"])

        with (
            patch.object(NativeProbe, "available", return_value=False),
            patch.object(NativeProbe, "request", side_effect=AssertionError("should not invoke native")),
        ):
            msg = rd.classify_merge_failure("git", "merge", "Unable to create '/secret/.git/index.lock'", merging=True)
            self.assertIn("could not acquire .git/index.lock", msg)
            self.assertNotIn("secret", msg)


if __name__ == "__main__":
    unittest.main()
