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


def _completed(stdout: str | bytes, returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=["git"], returncode=returncode, stdout=stdout, stderr="")


class ExhaustiveScopeNativeCallersTests(unittest.TestCase):
    def test_real_worktree_ids_survive_enumeration_and_reconciliation(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            repo = base / "repo"
            repo.mkdir()

            def git(*args):
                subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

            git("init", "-b", "main")
            git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
                "commit", "--allow-empty", "-m", "fixture")
            paths = [base / name for name in ("plain", "plain ", "line\nbreak", "한글\u2028path", "line\nHEAD part")]
            for path in paths:
                git("worktree", "add", "--detach", str(path), "main")
            expected = sorted(map(str, paths))
            evidence = base / "preflight.json"
            with patch.object(NativeProbe, "request", return_value=None):
                listed = scope.enumerate_worktrees(repo)
                self.assertEqual(expected, listed)
                data = scope.create_manifest(evidence, kind="worktrees", items=listed)
                self.assertEqual(expected, list(data["items"]))
                for path in listed:
                    scope.record_item_status(evidence, path, "verified_done")
                fresh = scope.enumerate_worktrees(paths[0])
                report = scope.reconcile_manifest(evidence, current_items=fresh)
                self.assertEqual(expected, list(report.unexamined_ids))

                real_run = subprocess.run

                def old_git(cmd, **kwargs):
                    if cmd[-1] == "-z":
                        return _completed(b"", 129)
                    return real_run(cmd, **kwargs)

                with patch.object(scope.subprocess, "run", side_effect=old_git):
                    self.assertEqual(expected, scope.enumerate_worktrees(repo))

    def test_older_git_worktree_blocks_keep_exact_paths_on_both_paths(self):
        raw = ("worktree /main\nbare\n\nworktree /a \nHEAD abc\ndetached\n\n"
               "worktree /a\nHEAD abc\n\nworktree /한글\u2028line\nbreak\nHEAD abc\n\n")
        expected = ["/a", "/a ", "/한글\u2028line\nbreak"]
        for reply in (None, {"worktrees": expected}, {"worktrees": [False]}):
            with patch.object(scope.subprocess, "run", side_effect=[
                _completed(b"", 129), _completed(raw.encode()),
            ]), patch.object(NativeProbe, "request", return_value=reply) as probe:
                self.assertEqual(expected, scope.enumerate_worktrees(Path("/main")))
                probe.assert_called_once_with("--completion-probe", "exhaustive-worktree-porcelain",
                                              {"porcelain_lf": raw})

    def test_nul_worktree_probe_and_fallback_preserve_raw_paths(self):
        raw = ("worktree /main\0\0worktree /a \0locked note\nworktree /fake\0\0"
               "worktree /a\0\0worktree /b\r\nc\0\0")
        expected = ["/a", "/a ", "/b\r\nc"]
        with patch.object(scope.subprocess, "run", return_value=_completed(raw.encode())) as git:
            for reply in (None, {"worktrees": expected}, {"worktrees": [False]}):
                with patch.object(NativeProbe, "request", return_value=reply) as probe:
                    self.assertEqual(expected, scope.enumerate_worktrees(Path("/main")))
                    self.assertEqual(["--porcelain", "-z"], git.call_args.args[0][-2:])
                    probe.assert_called_once_with("--completion-probe", "exhaustive-worktree-porcelain",
                                                  {"porcelain_z": raw})

    def test_reference_splitlines_and_python_whitespace(self):
        cases = [
            (scope.enumerate_worktrees, "worktree /root\r\nworktree /한글\x1f\u2028worktree /a\x1cworktree /a".encode(),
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

        def old_git(cmd, **kwargs):
            return _completed(b"", 129) if cmd[-1] == "-z" else _completed(porcelain.encode())

        with (
            patch.object(scope.subprocess, "run", side_effect=old_git),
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
            patch.object(scope.subprocess, "run", return_value=_completed(oversized.encode())),
            patch.object(NativeProbe, "request") as probe,
        ):
            self.assertEqual(scope.enumerate_worktrees(Path("/repo")), ["/repo/wt-a"])
            probe.assert_not_called()

    def test_real_merged_refs_keep_unicode_and_plus_without_including_checked_out_branches(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            repo = base / "repo"
            repo.mkdir()

            def git(*args):
                subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture",
                                "-c", "user.email=fixture@example.test", *args], check=True, capture_output=True)

            git("init", "-b", "current")
            git("commit", "--allow-empty", "-m", "fixture")
            expected = sorted(["+kept", "topic", "topic\u00a0", "split\u2028name", "group/topic"])
            for name in (*expected, "main", "master", "busy"):
                git("branch", name)
            git("worktree", "add", str(base / "active"), "busy")
            git("switch", "-c", "not-merged")
            git("commit", "--allow-empty", "-m", "different")
            git("switch", "current")
            git("config", "color.branch", "always")
            git("config", "column.branch", "always")
            evidence = base / "preflight.json"
            with patch.object(NativeProbe, "request", return_value=None):
                listed = scope.enumerate_merged_branches(repo)
                self.assertEqual(expected, listed)
                data = scope.create_manifest(evidence, kind="merged_branches", items=listed)
                self.assertEqual(expected, list(data["items"]))
                for name in listed:
                    scope.record_item_status(evidence, name, "verified_done")
                fresh = scope.enumerate_merged_branches(repo)
                report = scope.reconcile_manifest(evidence, current_items=fresh)
                self.assertEqual(expected, list(report.unexamined_ids))

                # Exercise the real display fallback with only the unsupported
                # worktreepath query replaced by an old Git error.
                real_run = subprocess.run

                def old_git(cmd, **kwargs):
                    if "for-each-ref" in cmd:
                        return _completed("", 129)
                    return real_run(cmd, **kwargs)

                with patch.object(scope.subprocess, "run", side_effect=old_git):
                    self.assertEqual(expected, scope.enumerate_merged_branches(repo))

    def test_nul_merged_refs_keep_exact_names_on_both_paths(self):
        raw = "\0\nz\u00a0\0\nz\0\n+kept\0\nsplit\u2028name\0\nmain\0\nmaster\0\nz\0\n\0\n"
        expected = ["+kept", "split\u2028name", "z", "z\u00a0"]
        with patch.object(scope.subprocess, "run", return_value=_completed(raw)):
            for reply in (None, {"branches": expected}, {"branches": ["main", "master", *expected]},
                          {"branches": [False]}, {"branches": expected[:-1]}, {"branches": expected[::-1]}):
                with patch.object(NativeProbe, "request", return_value=reply) as probe:
                    self.assertEqual(expected, scope.enumerate_merged_branches(Path("/repo")))
                    probe.assert_called_once_with("--completion-probe", "exhaustive-branch-candidates",
                                                  {"merged_z": raw})

    def test_merged_branch_candidates_require_exact_filtered_names(self) -> None:
        branch_stdout = ("* main\n+ feat/active\n  zeta\n  master\n  main\n  alpha\n  zeta\n\n"
                         "  +kept\n  split\u2028name\n  zeta\u00a0\n  \n")
        expected = ["+kept", "alpha", "split\u2028name", "zeta", "zeta\u00a0"]

        def old_git(cmd, **kwargs):
            if "for-each-ref" in cmd:
                return _completed("", 128)
            self.assertEqual(["branch", "--no-column", "--no-color", "--merged"], cmd[-4:])
            return _completed(branch_stdout)

        with (
            patch.object(scope.subprocess, "run", side_effect=old_git),
            patch.object(
                NativeProbe,
                "request",
                return_value={"branches": expected},
            ) as probe,
        ):
            self.assertIs(scope.enumerate_merged_branches(Path("/repo")), expected)
            probe.assert_called_once_with(
                "--completion-probe",
                "exhaustive-branch-candidates",
                {"branch_lines": branch_stdout},
            )
            for decline in (
                None,
                {},
                {"branches": [None]},
                {"branches": ["feat/active", *expected]},
                {"branches": ["master", *expected]},
                {"branches": []},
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
