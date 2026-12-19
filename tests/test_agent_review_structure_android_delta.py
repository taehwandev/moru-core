"""Regression checks for baseline-aware Compose action review."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agent_review_structure import android_action_delta_failures


class AndroidActionDeltaTests(unittest.TestCase):
    baseline = "@Composable\nfun Screen() {\n    router.navigate(route)\n}"
    path = Path("feature/Screen.kt")

    def review(self, current, baseline=None, status="M", returncode=0, previous_path=None):
        commands = []

        def run_command(command, project):
            commands.append(command)
            return {"returncode": returncode, "stdout": baseline or self.baseline}

        metadata = {"status": status, "previous_path": previous_path}
        result = android_action_delta_failures(
            Path("."), self.path, current.splitlines(), metadata, run_command,
        )
        return result, commands

    def test_compose_batches_fit_escaped_transport_and_isolate_process(self):
        import json
        from unittest.mock import patch
        from agent_android_action_boundary import _action_file_batches
        from support.native_probe_transport import _process_environment

        files = [(self.path, "한" * 80000)] * 4
        batches = list(_action_file_batches(files))
        self.assertEqual([[0, 1], [2, 3]], batches)
        for batch in batches:
            payload = {"action_files": [files[i][1] for i in batch], "unicode": "14.0.0"}
            self.assertLessEqual(len(json.dumps(payload)), 1024 * 1024)
        self.assertEqual([128, 1], list(map(len, _action_file_batches([(self.path, "")] * 129))))
        with patch.dict("os.environ", {"UNRELATED_ENV": "example"}, clear=True):
            for operation in ("kotlin-literal-mask", "structure-action-delta"):
                env = _process_environment("--completion-probe", operation)
                self.assertIn("MORU_HOME", env)
                self.assertNotIn("UNRELATED_ENV", env)

    def test_action_sources_batch_only_flagged_existing_baselines(self):
        import agent_review_structure as structure
        from unittest.mock import Mock, patch

        lines = self.baseline.splitlines()
        files = [(Path(name), lines, {"status": status}, None) for name, status in (
            ("One.kt", "M"), ("New.kt", "A"), ("Clean.kt", "M"), ("Two.kt", "M"), ("Other.py", "M"),
        )]
        command = Mock(return_value={"returncode": 0, "stdout": self.baseline})
        replies = [{"action_files": [{"index": i, "action_findings": findings}
                                     for i, findings in enumerate(batch)]}
                   for batch in ([[[3, 2]], [[3, 2]], [], [[3, 2]]], [[[3, 2]], [[3, 2]]])]
        with patch.object(structure.NativeProbe, "request", side_effect=replies) as probe:
            rows = structure._action_inputs(Path("."), files, command)
        self.assertEqual([4, 2], [len(c.args[2]["action_files"]) for c in probe.call_args_list])
        self.assertEqual(["HEAD:One.kt", "HEAD:Two.kt"], [c.args[0][-1] for c in command.call_args_list])
        self.assertEqual([True, False, False, True, False], [row is not None for _, row in rows])
        self.assertEqual([1, 1, 0, 1, 0], [len(current) for current, _ in rows])

    def test_source_batch_retries_only_invalid_findings(self):
        import agent_review_structure as structure
        from unittest.mock import patch

        files = [(Path(name), self.baseline) for name in ("One.kt", "Two.kt")]
        for bad in ({"index": 1, "action_findings": [[True, 2]]}, {"index": 0, "action_findings": []}, None):
            reply = {"action_files": [{"index": 0, "action_findings": []}, bad]}
            with patch.object(structure.NativeProbe, "request", side_effect=[reply, None]) as probe:
                clean, retry = structure._scan_action_files(files)
            self.assertEqual([], clean)
            self.assertIn("Two.kt:3:", retry[0])
            self.assertEqual(2, probe.call_count)

    def test_batch_omits_new_files_and_falls_back_for_malformed_flags(self):
        import agent_review_structure as structure
        from unittest.mock import patch

        rows = [structure._action_input(Path("."), self.path, self.baseline.splitlines(),
                                         {"status": status}, None, baseline)
                for status, baseline in (("M", self.baseline), ("A", False), ("M", ""))]
        with patch.object(structure.NativeProbe, "request", return_value=None) as probe:
            expected = structure._action_batch(rows)
            self.assertEqual([(0, 1), (1, 0), (1, 0)], [(len(f), len(w)) for f, w in expected])
            probe.reset_mock()
            probe.return_value = {"files": [[True], [False]]}
            with patch.object(structure, "SequenceMatcher", side_effect=AssertionError("fallback")):
                self.assertEqual(expected, structure._action_batch(rows))
            self.assertEqual(1, probe.call_count)
            self.assertEqual(2, len(probe.call_args.args[2]["files"]))
            for bad in ([[True]], [[1], [False]], [[True], []]):
                probe.return_value = {"files": bad}
                self.assertEqual(expected, structure._action_batch(rows))

    def test_unmodified_violation_after_line_shift_is_warning(self):
        (failures, warnings), _ = self.review("// unrelated copy change\n" + self.baseline)
        self.assertEqual([], failures)
        self.assertEqual(1, len(warnings))
        self.assertIn(":4:", warnings[0])

    def test_added_violation_still_blocks(self):
        current = self.baseline.replace("\n}", "\n    router.navigate(otherRoute)\n}")
        (failures, warnings), _ = self.review(current)
        self.assertEqual(1, len(failures))
        self.assertEqual(1, len(warnings))

    def test_modified_violation_still_blocks(self):
        (failures, warnings), _ = self.review(self.baseline.replace("route)", "otherRoute)"))
        self.assertEqual(1, len(failures))
        self.assertEqual([], warnings)

    def test_new_file_still_blocks_and_never_reads_baseline(self):
        (failures, warnings), commands = self.review(self.baseline, status="A")
        self.assertEqual(1, len(failures))
        self.assertEqual([], warnings)
        self.assertEqual([], commands)

    def test_unavailable_baseline_fails_closed(self):
        (failures, warnings), _ = self.review(self.baseline, returncode=128)
        self.assertEqual(1, len(failures))
        self.assertEqual([], warnings)

    def test_renamed_file_reads_original_path(self):
        (failures, warnings), commands = self.review(self.baseline, status="R", previous_path="old/Screen.kt")
        self.assertEqual([], failures)
        self.assertEqual(1, len(warnings))
        self.assertEqual(["git", "show", "HEAD:old/Screen.kt"], commands[0])

    def test_new_violation_on_existing_line_still_blocks(self):
        baseline = self.baseline.replace("@Composable\n", "")
        (failures, warnings), _ = self.review(self.baseline, baseline=baseline)
        self.assertEqual(1, len(failures))
        self.assertEqual([], warnings)


if __name__ == "__main__":
    unittest.main()
