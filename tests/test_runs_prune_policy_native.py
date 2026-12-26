"""Unit tests for native runs-prune CLI, retention, apply-guard, and report probes (Unit #51)."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_run_evidence as retention  # noqa: E402
from support.native_probe_transport import _ISOLATED_COMPLETION_OPERATIONS, _process_environment  # noqa: E402


def _load_runs_prune():
    spec = importlib.util.spec_from_file_location("runs_prune_native_mod", ROOT / "scripts" / "runs-prune.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_id(n: int) -> str:
    return f"{n:032x}"


class RunsPrunePolicyNativeTests(unittest.TestCase):
    def test_operations_are_registered_as_isolated_completion_probes(self) -> None:
        for op in (
            "runs-prune-finished-order",
            "runs-prune-cli-parse",
            "runs-prune-report-format",
            "runs-prune-report-reads",
            "runs-prune-classify",
            "runs-prune-apply-guard",
        ):
            self.assertIn(op, _ISOLATED_COMPLETION_OPERATIONS)

    def test_finished_order_is_exact_stable_and_path_free(self):
        op = "runs-prune-finished-order"
        mod = _load_runs_prune()
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        times = [-0.0, 2.5, 0.0, 2.5]
        expected = [1, 3, 0, 2]
        with (patch.object(mod.NativeProbe, "available", return_value=True) as available,
              patch.object(mod.NativeProbe, "request", return_value={"order": expected}) as probe):
            self.assertIs(retention._finished_order(times), expected)
            probe.assert_called_once_with("--completion-probe", op, {"mtimes": times})
            for reply in (None, {}, {"order": expected, "extra": True}, {"order": [1, 3]},
                          {"order": [True, 3, 0, 2]}, {"order": [3, 1, 0, 2]},
                          {"order": [1, 3, 0, 0]}, {"order": [1, 3, 0, 4]},
                          {"order": [0, 1, 2, 3]}):
                probe.return_value = reply
                actual = retention._finished_order(times)
                self.assertEqual(actual, expected)
                self.assertTrue(all(type(i) is int for i in actual))
                self.assertIsNot(actual, expected)
            probe.reset_mock()
            self.assertEqual(retention._finished_order([0.0, float("inf")]), [1, 0])
            available.return_value = False
            self.assertEqual(retention._finished_order(times), expected)
            probe.assert_not_called()

    def test_cli_parse_native_dispatch_ambiguity_and_forged_rejection(self) -> None:
        mod = _load_runs_prune()
        argv = ["--p", "/tmp/demo", "--kee=5", "--keep", "-1", "--ab=+0", "--or=-1", "--ap"]
        expected = mod._parse_cli_args_python(argv)
        self.assertEqual("ok", expected["status"])
        self.assertEqual("/tmp/demo", expected["project"])
        self.assertEqual(-1, expected["keep"])
        self.assertEqual(0, expected["abandoned_after_seconds"])
        self.assertEqual(-1, expected["orphan_after_seconds"])
        self.assertTrue(expected["apply"])

        with patch.object(mod.NativeProbe, "available", return_value=True), patch.object(
            mod.NativeProbe, "request", return_value=expected
        ) as probe:
            self.assertEqual(expected, mod._parse_cli_args(argv))
            probe.assert_called_once_with(
                "--completion-probe",
                "runs-prune-cli-parse",
                {
                    "argv": argv,
                    "default_keep": mod.DEFAULT_KEEP,
                    "default_abandoned_after_seconds": mod.DEFAULT_ABANDONED_AFTER_SECONDS,
                    "default_orphan_after_seconds": mod.DEFAULT_ORPHAN_AFTER_SECONDS,
                },
            )

        # Forged native reply attempting to flip --apply or lower --keep is rejected fail-closed.
        safe_argv = ["--project", "/tmp/demo", "--keep", "5"]
        safe_expected = mod._parse_cli_args_python(safe_argv)
        for forged in (
            None,
            {**safe_expected, "apply": True},
            {**safe_expected, "keep": 0},
            {**safe_expected, "exit_code": False},
        ):
            with patch.object(mod.NativeProbe, "available", return_value=True), patch.object(
                mod.NativeProbe, "request", return_value=forged
            ):
                self.assertEqual(safe_expected, mod._parse_cli_args(safe_argv))

        with patch.object(mod.NativeProbe, "available", return_value=False):
            self.assertEqual("ambiguous_option", mod._parse_cli_args(["--a"])["error_kind"])
            self.assertEqual("invalid_int", mod._parse_cli_args(["--keep", "bad"])["error_kind"])
            self.assertEqual("ignored_argument", mod._parse_cli_args(["--apply=1"])["error_kind"])
            self.assertEqual("help", mod._parse_cli_args(["-h"])["status"])

    def test_classify_retention_policy_guards_symlinks_human_names_active_and_uncertain(self) -> None:
        mod = _load_runs_prune()
        entries = [
            {"name": _run_id(1), "is_dir": True, "is_symlink": False, "mtime": 100.0, "phase": "done"},
            {"name": _run_id(2), "is_dir": True, "is_symlink": False, "mtime": 200.0, "phase": "done"},
            {"name": _run_id(3), "is_dir": True, "is_symlink": False, "mtime": 50.0, "phase": "acting"},
            {"name": _run_id(4), "is_dir": True, "is_symlink": False, "mtime": 50.0, "phase": ""},
            {"name": _run_id(5), "is_dir": True, "is_symlink": False, "mtime": 50.0, "phase": "acting"},
            {"name": _run_id(6), "is_dir": True, "is_symlink": True, "mtime": 10.0, "phase": "done"},
            {"name": "ship-notes", "is_dir": True, "is_symlink": False, "mtime": 10.0, "phase": "done"},
            {"name": _run_id(7), "is_dir": True, "is_symlink": False, "mtime": 10.0, "phase": "done"},
        ]
        states = {
            _run_id(1): "completed", _run_id(2): "completed",
            _run_id(3): "failed", _run_id(4): "failed", _run_id(7): "running",
        }
        expected = {
            "finished": [1, 0], "unfinished": [3, 7], "abandoned": [2], "orphaned": [4],
            "unclassified": [5, 6], "kept": [1], "removable": [0, 2, 4],
        }
        with patch.object(mod.NativeProbe, "available", return_value=True), patch.object(
            mod.NativeProbe, "request", return_value=expected
        ) as probe:
            actual = mod._classify_retention_policy(
                entries, registry_states=states, registry_uncertain=False,
                protected=[], keep=1, cutoff=80.0, orphan_cutoff=80.0,
            )
            self.assertEqual(expected, actual)
            probe.assert_called_once()
            self.assertEqual("runs-prune-classify", probe.call_args.args[1])

        # Forged reply attempting to mark running run or symlink removable is rejected fail-closed.
        forged = {**expected, "removable": [0, 2, 4, 5, 6, 7]}
        with patch.object(mod.NativeProbe, "available", return_value=True), patch.object(
            mod.NativeProbe, "request", return_value=forged
        ):
            actual = mod._classify_retention_policy(
                entries, registry_states=states, registry_uncertain=False,
                protected=[], keep=1, cutoff=80.0, orphan_cutoff=80.0,
            )
            self.assertEqual(expected, actual)

        # Uncertain registry preserves every run-id directory as unfinished.
        with patch.object(mod.NativeProbe, "available", return_value=False):
            uncertain = mod._classify_retention_policy(
                entries, registry_states=None, registry_uncertain=True,
                protected=[], keep=0, cutoff=1000.0, orphan_cutoff=1000.0,
            )
        self.assertEqual([], uncertain["removable"])
        self.assertEqual([5, 6], uncertain["unclassified"])

    def test_apply_guard_rejects_unplanned_symlinks_mutated_and_unrechecked_candidates(self) -> None:
        mod = _load_runs_prune()
        candidates = [
            {"name": _run_id(1), "is_dir": True, "is_symlink": False, "in_live_removable": True,
             "has_observed_identity": True, "identity_matches": True, "observed_regular_bytes": 40},
            {"name": _run_id(2), "is_dir": True, "is_symlink": True, "in_live_removable": True,
             "has_observed_identity": True, "identity_matches": True, "observed_regular_bytes": 10},
            {"name": _run_id(3), "is_dir": True, "is_symlink": False, "in_live_removable": True,
             "has_observed_identity": True, "identity_matches": False, "observed_regular_bytes": 20},
            {"name": _run_id(4), "is_dir": True, "is_symlink": False, "in_live_removable": False,
             "has_observed_identity": True, "identity_matches": True, "observed_regular_bytes": 30},
        ]
        # Forged native reply attempting to approve symlink/mutated runs is rejected fail-closed.
        with patch.object(mod.NativeProbe, "available", return_value=True), patch.object(
            mod.NativeProbe,
            "request",
            return_value={"approved_indices": [0, 1, 2, 3], "skipped": [], "expected_freed_bytes": 100, "all_approved": True},
        ) as probe:
            result = mod._evaluate_apply_guard(candidates, is_removal_candidates=True)
            probe.assert_called_once()
            self.assertEqual("runs-prune-apply-guard", probe.call_args.args[1])
        self.assertEqual([0], result["approved_indices"])
        self.assertEqual(40, result["expected_freed_bytes"])
        self.assertFalse(result["all_approved"])
        self.assertEqual(
            [
                {"index": 1, "reason": "not_run_directory"},
                {"index": 2, "reason": "identity_changed"},
                {"index": 3, "reason": "not_in_live_removable"},
            ],
            result["skipped"],
        )

        # Plain path list (is_removal_candidates=False) approves nothing.
        with patch.object(mod.NativeProbe, "available", return_value=False):
            unplanned = mod._evaluate_apply_guard(candidates[:1], is_removal_candidates=False)
        self.assertEqual([], unplanned["approved_indices"])
        self.assertEqual([{"index": 0, "reason": "unplanned_path_list"}], unplanned["skipped"])

    def test_report_reads_are_isolated_and_exact(self):
        mod = _load_runs_prune()
        op = "runs-prune-report-reads"
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        report = {"unfinished": [Path("private")], "unclassified": [], "removable": [Path("old")]}
        expected = dict(preview_count=1, measure_unclassified=False, measure_removable=True)
        with patch.object(mod.NativeProbe, "available", return_value=True) as available, \
                patch.object(mod.NativeProbe, "request", return_value=expected) as probe:
            self.assertIs(mod._report_reads(report), expected)
            probe.assert_called_once_with("--completion-probe", op,
                                          {"unfinished": 1, "unclassified": 0, "removable": 1})
            for reply in (None, {}, dict(expected, preview_count=True), dict(expected, measure_removable=1),
                          dict(expected, measure_unclassified=True), dict(expected, apply=True)):
                probe.return_value = reply
                actual = mod._report_reads(report)
                self.assertEqual(actual, expected)
                self.assertIsNot(actual, reply)
            available.return_value = False
            probe.reset_mock()
            for count in (0, 5, 6):
                reads = mod._report_reads(dict(unfinished=range(count), unclassified=["other"], removable=[]))
                self.assertEqual(reads, dict(preview_count=min(count, 5), measure_unclassified=True,
                                             measure_removable=False))
            probe.assert_not_called()

    def test_forged_read_plan_cannot_expand_preview_or_trigger_apply(self):
        mod = _load_runs_prune()
        paths = [Path(_run_id(i)) for i in range(7)]
        report = dict(unfinished=paths, unclassified=[], removable=[Path("old")],
                      finished=[], kept=[], orphaned=[], abandoned=[])
        forged = dict(preview_count=7, measure_unclassified=True, measure_removable=False, apply=True)
        with (patch.object(mod, "runs_dir", return_value=ROOT), patch.object(mod, "plan", return_value=report),
              patch.object(mod.NativeProbe, "available", return_value=True),
              patch.object(mod.NativeProbe, "request", return_value=forged),
              patch.object(mod, "phase_of", return_value="active") as phase,
              patch.object(mod, "directory_bytes", return_value=12) as size,
              patch.object(mod, "apply_plan") as apply, redirect_stdout(io.StringIO()) as output):
            self.assertEqual(mod.main([]), 0)
        self.assertEqual([call.args[0] for call in phase.call_args_list], paths[:5])
        size.assert_called_once_with(report["removable"])
        apply.assert_not_called()
        self.assertIn("... and 2 more", output.getvalue())

    def test_main_dispatches_cli_and_report_probes_and_falls_back_on_decline(self) -> None:
        mod = _load_runs_prune()
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            runs = mod.runs_dir(project)
            runs.mkdir(parents=True)
            for idx in range(2):
                run = runs / _run_id(idx + 1)
                run.mkdir()
                (run / "continuation.json").write_text(json.dumps({"phase": "done"}), encoding="utf-8")
                (run / "preflight.json").write_text("x" * 10, encoding="utf-8")
                os.utime(run, (1_700_000_000 + idx * 60, 1_700_000_000 + idx * 60))

            seen_ops: list[str] = []

            def _decline(protocol: str, operation: str, payload: dict):
                seen_ops.append(operation)
                return None

            stdout = io.StringIO()
            with patch.object(mod.NativeProbe, "available", return_value=True), patch.object(
                mod.NativeProbe, "request", side_effect=_decline
            ), redirect_stdout(stdout):
                code = mod.main(["--project", str(project), "--keep", "1"])
            self.assertEqual(0, code)
            self.assertIn("runs-prune-cli-parse", seen_ops)
            self.assertIn("runs-prune-report-reads", seen_ops)
            self.assertIn("runs-prune-report-format", seen_ops)
            self.assertIn("keeping the newest 1 finished; removable: 1", stdout.getvalue())
            self.assertIn("report only; pass --apply to remove them", stdout.getvalue())
            self.assertEqual(2, len(list(runs.iterdir())))


if __name__ == "__main__":
    unittest.main()
