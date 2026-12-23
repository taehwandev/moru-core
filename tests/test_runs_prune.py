"""Retention removes evidence, so every rule is stated from the keeping side.

The expensive mistake is not keeping too much. It is removing a run someone
could still resume, which is why an unreadable packet counts as unfinished and
why the name has to look like a run id before anything is touched.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location("runs_prune", SCRIPTS / "runs-prune.py")
runs_prune = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(runs_prune)

# The rules live in an importable module; the script above only prints them.
# That split is what let the maintenance pass call this policy at all -- a
# hyphen in a filename is why nothing could.
from agent_os_maintenance import run_maintenance  # noqa: E402
from agent_run_evidence import prune_run_evidence  # noqa: E402
import agent_run_evidence as retention  # noqa: E402
from support.native_probe_transport import NativeProbe  # noqa: E402
from agent_run_registry import register_run, registered_run, resume_run, transition_run  # noqa: E402
from agent_state_lock import fcntl  # noqa: E402


def _run_id(index: int) -> str:
    return f"{index:032x}"


class RunsPruneTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.project = Path(self.directory.name)
        self.runs = runs_prune.runs_dir(self.project)
        self.runs.mkdir(parents=True)
        self.clock = 1_700_000_000

    def _run(self, index: int, phase: str | None, *, packet: bool = True) -> Path:
        path = self.runs / _run_id(index)
        path.mkdir()
        (path / "preflight.json").write_text("{}", encoding="utf-8")
        if packet:
            body = "{" if phase is None else json.dumps({"phase": phase})
            (path / "continuation.json").write_text(body, encoding="utf-8")
        # Ordering is by mtime, so it is set rather than inferred from creation.
        self.clock += 60
        os.utime(path, (self.clock, self.clock))
        return path

    def _names(self, paths: list[Path]) -> set[str]:
        return {path.name for path in paths}

    def _plan(self, **arguments) -> dict:
        """Plan as of just after the last run was touched.

        The fixture sets mtimes on an artificial clock in the past, so without
        a stated `now` every run in it would read as abandoned. Age is a rule
        worth testing on purpose, not one worth tripping over everywhere.
        """

        arguments.setdefault("now", self.clock + 1)
        return runs_prune.plan(self.project, **arguments)

    def test_the_newest_finished_runs_are_kept(self) -> None:
        for index in range(5):
            self._run(index, "done")

        report = self._plan(keep=2)

        self.assertEqual({_run_id(4), _run_id(3)}, self._names(report["kept"]))
        self.assertEqual(
            {_run_id(0), _run_id(1), _run_id(2)}, self._names(report["removable"])
        )

    def test_an_unfinished_run_that_could_still_resume_is_not_removable(self) -> None:
        # Its packet is the only record of where it stopped.
        for index, phase in enumerate(("reviewing", "acting", "blocked", "scoped")):
            with self.subTest(phase=phase):
                path = self._run(index, phase)
                report = self._plan(keep=0)

                self.assertIn(path.name, self._names(report["unfinished"]))
                self.assertNotIn(path.name, self._names(report["removable"]))

    def test_an_unfinished_run_left_for_the_window_is_abandoned(self) -> None:
        """Unfinished is not immortal, or retention reclaims almost nothing.

        On the reference machine 34 of 58 runs were unfinished, some three
        weeks old, and the rule that kept every one of them forever is why the
        pass could free 1.2 MB of 28.8 -- 4%. A run nobody has touched for the
        retention window was abandoned, not paused.
        """

        path = self._run(1, "reviewing")

        report = self._plan(keep=0, now=self.clock + runs_prune.DEFAULT_ABANDONED_AFTER_SECONDS + 1)

        self.assertIn(path.name, self._names(report["abandoned"]))
        self.assertIn(path.name, self._names(report["removable"]))
        self.assertNotIn(path.name, self._names(report["unfinished"]))

    def test_the_abandonment_window_is_the_callers_to_set(self) -> None:
        """Maintenance passes the same window the registry prunes records on."""

        path = self._run(1, "acting")

        report = self._plan(keep=0, abandoned_after_seconds=30, now=self.clock + 31)

        self.assertIn(path.name, self._names(report["removable"]))

    def test_a_human_named_directory_is_never_abandoned(self) -> None:
        """Age does not authorise removing evidence a person named."""

        named = self.runs / "ship-discovery-20260819"
        named.mkdir()
        os.utime(named, (self.clock, self.clock))

        report = self._plan(keep=0, now=self.clock + runs_prune.DEFAULT_ABANDONED_AFTER_SECONDS + 1)

        self.assertEqual({named.name}, self._names(report["unclassified"]))
        self.assertEqual([], report["removable"])

    def test_an_unreadable_packet_counts_as_unfinished(self) -> None:
        """Retention fails towards keeping a run whose state it cannot read."""

        broken = self._run(1, None)
        absent = self._run(2, None, packet=False)

        report = self._plan(keep=0)

        self.assertEqual({broken.name, absent.name}, self._names(report["unfinished"]))
        self.assertEqual(set(), self._names(report["removable"]))

    def test_a_directory_that_is_not_a_run_id_is_kept_and_reported(self) -> None:
        """Left alone is right; left out of the report is not.

        This directory also holds evidence under human-chosen names -- 45 of
        them on the reference machine against 51 opaque ids. Counting only the
        ids reads as a total when it is not one.
        """

        names = {"ship-discovery-20260819", "0" * 31, "0" * 33, "z" * 32}
        for name in names:
            (self.runs / name).mkdir()

        report = self._plan(keep=0)

        self.assertEqual([], report["finished"])
        self.assertEqual([], report["unfinished"])
        self.assertEqual([], report["removable"])
        self.assertEqual(names, self._names(report["unclassified"]))

    def test_apply_removes_only_what_the_plan_named(self) -> None:
        kept = self._run(1, "done")
        open_run = self._run(2, "reviewing")
        stale = self._run(3, "done")
        # `stale` is newest by mtime, so make `kept` the newest instead.
        self.clock += 60
        os.utime(kept, (self.clock, self.clock))

        report = self._plan(keep=1)
        removed = runs_prune.apply_plan(report["removable"])

        self.assertEqual(1, removed)
        self.assertFalse(stale.exists())
        self.assertTrue(kept.exists())
        self.assertTrue(open_run.exists())

    def test_a_report_removes_nothing(self) -> None:
        for index in range(3):
            self._run(index, "done")

        code = runs_prune.main(["--project", str(self.project), "--keep", "0"])

        self.assertEqual(0, code)
        self.assertEqual(3, len(list(self.runs.iterdir())))

    def test_resume_after_preview_preserves_evidence_and_other_expired_runs_prune(self) -> None:
        revived = self._run(1, "acting")
        expired = self._run(2, "acting")
        evidence = revived / "preflight.json"
        run = register_run(self.project, evidence, {"command": "bugfix"}, {})
        transition_run(self.project, evidence, "failed")
        stale_states = {run["run_id"]: "failed"}
        original = retention.directory_bytes
        resumed = False

        def resume_at_size_probe(paths):
            nonlocal resumed
            if not resumed and revived in paths:
                resumed = True
                self.assertEqual("running", resume_run(self.project, run["run_id"])["state"])
            return original(paths)

        with patch.object(retention, "directory_bytes", side_effect=resume_at_size_probe):
            result = prune_run_evidence(self.project, registry_states=stale_states)

        self.assertTrue(resumed)
        self.assertEqual("running", registered_run(self.project, evidence)["state"])
        self.assertTrue(evidence.exists())
        self.assertFalse(expired.exists())
        self.assertEqual(1, result["removed"])
        self.assertLess(result["freed_bytes"], result["removable_bytes"])

    def test_standalone_apply_rechecks_live_registry_despite_preview_override(self) -> None:
        path = self._run(1, "acting")
        evidence = path / "preflight.json"
        run = register_run(self.project, evidence, {"command": "bugfix"}, {})
        transition_run(self.project, evidence, "failed")
        preview = retention.plan(self.project, registry_states={run["run_id"]: "failed"})
        self.assertIn(path, preview["removable"])
        resume_run(self.project, run["run_id"])

        self.assertEqual(0, retention.apply_plan(preview["removable"]))
        self.assertTrue(evidence.exists())

    def test_changed_evidence_is_not_deleted_even_if_directory_age_stays_old(self) -> None:
        changed = self._run(1, "done")
        expired = self._run(2, "done")
        preview = retention.plan(self.project, keep=0)
        old_directory_time = changed.stat().st_mtime_ns
        (changed / "preflight.json").write_text('{"updated":true}')
        self.assertEqual(old_directory_time, changed.stat().st_mtime_ns)

        self.assertEqual(1, retention.apply_plan(preview["removable"]))
        self.assertTrue(changed.exists())
        self.assertFalse(expired.exists())

    def test_recheck_skips_intermediate_identity_but_checks_each_original_before_removal(self) -> None:
        changed = self._run(1, "done")
        unchanged = self._run(2, "done")
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
            original = retention.plan(self.project, keep=0)["removable"]
        self.assertEqual({changed, unchanged}, set(original.identities))
        (changed / "preflight.json").write_text("changed after preview")
        added = self._run(3, "done")
        finished = [added.name, unchanged.name, changed.name]
        live = dict(finished=finished, unfinished=[], abandoned=[], orphaned=[],
                    unclassified=[], kept=[], removable=finished)
        checked = []

        def observe(frame, event, arg):
            if event == "call" and frame.f_code is retention._identity.__code__:
                checked.append(frame.f_locals["path"])

        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value={"value": live}) as request, \
                patch.object(retention, "read_registry_states", return_value=None) as read, \
                patch.object(retention.shutil, "rmtree") as remove:
            previous = sys.getprofile()
            try:
                sys.setprofile(observe)
                retention.apply_plan(original)
            finally:
                sys.setprofile(previous)
        remove.assert_called_once_with(unchanged, ignore_errors=True)
        read.assert_called_once_with(self.project)
        request.assert_called_once()
        self.assertEqual({"recheck"}, set(request.call_args.args[2]))
        self.assertEqual(list(original), checked)

    def test_recheck_declines_held_running_uncertain_and_untrusted_rows(self) -> None:
        path = self._run(1, "done")
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
            original = retention.plan(self.project, keep=0)["removable"]
        states = {path.name: "completed"}
        live = dict(finished=[path.name], unfinished=[], abandoned=[], orphaned=[],
                    unclassified=[], kept=[], removable=[path.name])
        for registry, held, response in (
            (states, {path.name}, live), ({path.name: "running"}, set(), live),
            (None, set(), live), (states, {path.name}, dict(live, identities=[])),
            (states, {path.name}, dict(live, removable=["../escape"])),
            (states, {path.name}, None),
        ):
            (self.project / ".moru/run-registry.json").write_text("{}")
            with self.subTest(registry=registry, held=held, response=response), \
                    patch("agent_run_registry.retention_protected_run_ids", return_value=held), \
                    patch.object(retention, "read_registry_states", return_value=registry) as read, \
                    patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value={"value": response}) as request, \
                    patch.object(retention.shutil, "rmtree") as remove:
                self.assertEqual(0, retention.apply_plan(original))
                read.assert_called_once_with(self.project)
                self.assertEqual(sorted(held), request.call_args_list[0].args[2]["recheck"]["protected"])
                remove.assert_not_called()

    def test_touched_and_replaced_directories_do_not_reuse_preview(self) -> None:
        touched = self._run(1, "done")
        replaced = self._run(2, "done")
        preview = retention.plan(self.project, keep=0)
        os.utime(touched, None)
        replacement_backup = self.runs / "old-copy"
        replaced.rename(replacement_backup)
        self._run(2, "done")

        self.assertEqual(0, retention.apply_plan(preview["removable"]))
        self.assertTrue(touched.exists())
        self.assertTrue(replaced.exists())

    def test_unplanned_paths_and_old_unreadable_evidence_are_preserved(self) -> None:
        malformed = self._run(1, None)
        missing = self._run(2, None, packet=False)
        finished = self._run(3, "done")
        self.assertEqual(0, retention.apply_plan([finished]))
        preview = retention.plan(self.project, keep=0)
        self.assertNotIn(malformed, preview["removable"])
        self.assertNotIn(missing, preview["removable"])
        self.assertEqual(1, retention.apply_plan(preview["removable"]))

    def test_registry_becoming_unreadable_preserves_previewed_evidence(self) -> None:
        finished = self._run(1, "done")
        preview = retention.plan(self.project, keep=0)
        registry = self.project / ".moru" / "run-registry.json"
        for invalid in (
            '{', '{"schema_version":1,"runs":[{}]}',
            json.dumps({"schema_version": 1, "runs": [{"run_id": finished.name, "state": "unknown"}]}),
        ):
            with self.subTest(registry=invalid):
                registry.write_text(invalid)
                self.assertEqual(0, retention.apply_plan(preview["removable"]))
                self.assertTrue(finished.exists())

    @unittest.skipUnless(fcntl is not None, "requires POSIX flock")
    def test_evidence_deletion_holds_both_registry_mutation_locks(self) -> None:
        finished = self._run(1, "done")
        original = retention.shutil.rmtree

        def check_locks_then_delete(path, **options):
            for name in (".state.lock.lock", ".run-registry.json.lock"):
                with (self.project / ".moru" / name).open("a+b") as lock_file:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return original(path, **options)

        with patch.object(retention.shutil, "rmtree", side_effect=check_locks_then_delete):
            result = prune_run_evidence(self.project, keep=0)
        self.assertEqual(1, result["removed"])
        self.assertFalse(finished.exists())

    def test_dry_run_creates_no_locks(self) -> None:
        self._run(1, "done")
        before = set(self.project.rglob("*"))
        result = prune_run_evidence(self.project, keep=0, apply=False)
        self.assertEqual(1, result["removable"])
        self.assertEqual(before, set(self.project.rglob("*")))

    def test_apply_removes_and_reports_success(self) -> None:
        for index in range(3):
            self._run(index, "done")

        code = runs_prune.main(
            ["--project", str(self.project), "--keep", "1", "--apply"]
        )

        self.assertEqual(0, code)
        self.assertEqual(1, len(list(self.runs.iterdir())))

    def test_a_missing_run_directory_is_not_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(0, runs_prune.main(["--project", empty]))


class MaintenanceRunsThisPolicyTests(unittest.TestCase):
    """The policy existed and nothing called it, which is the whole defect.

    `prune_runtime_state` had pruned the registry's *records* on a thirty-day
    window since the first day; the directories those records pointed at were
    pruned by nothing, because the only file that knew how to do it has a
    hyphen in its name and cannot be imported.
    """

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.project = Path(self.directory.name)
        self.runs = runs_prune.runs_dir(self.project)
        self.runs.mkdir(parents=True)

    def _run(self, index: int, phase: str, age_seconds: int) -> Path:
        path = self.runs / _run_id(index)
        path.mkdir()
        (path / "continuation.json").write_text(
            json.dumps({"phase": phase}), encoding="utf-8"
        )
        (path / "preflight.json").write_text("x" * 100, encoding="utf-8")
        when = time.time() - age_seconds
        os.utime(path, (when, when))
        return path

    def test_the_maintenance_pass_removes_what_nothing_can_resume(self) -> None:
        abandoned = self._run(1, "reviewing", age_seconds=60 * 60 * 24 * 40)
        live = self._run(2, "reviewing", age_seconds=60)

        # This fixture verifies project retention; global skill curation has its own tests.
        summary = run_maintenance(self.project, curate_skills=False)["pruned_run_evidence"]

        self.assertFalse(abandoned.exists())
        self.assertTrue(live.exists())
        self.assertEqual(1, summary["removed"])
        self.assertEqual(1, summary["abandoned"])
        self.assertEqual(1, summary["unfinished"])

    def test_what_it_will_not_remove_is_counted_rather_than_hidden(self) -> None:
        named = self.runs / "ship-discovery-20260819"
        named.mkdir()
        (named / "preflight.json").write_text("x" * 100, encoding="utf-8")

        summary = prune_run_evidence(self.project)

        self.assertTrue(named.exists())
        self.assertEqual(1, summary["unclassified"])
        self.assertEqual(100, summary["unclassified_bytes"])

    def test_preview_combines_counts_without_identity_or_byte_requests(self) -> None:
        done = self._run(1, "done", 1)
        held = self._run(2, "done", 1)
        named = self.runs / "notes"
        named.mkdir()
        (named / "data").write_bytes(b"abc")
        states = {done.name: "completed", held.name: "completed"}
        options = dict(keep=0, protected=[held.name], registry_states=states, apply=False)
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = prune_run_evidence(self.project, **options)
        reply = {key: str(v) if key.endswith("_bytes") else v for key, v in expected.items()
                 if key not in {"removed", "freed_bytes"}}
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value={"value": reply}) as request, \
                patch.object(retention, "ordered_paths", side_effect=AssertionError("reclassified")), \
                patch.object(retention, "apply_plan", side_effect=AssertionError("applied")):
            self.assertEqual(expected, prune_run_evidence(self.project, **options))
        request.assert_called_once()
        protocol, operation, payload = request.call_args.args
        self.assertEqual(("--registry-read-probe", "retention-plan"), (protocol, operation))
        self.assertEqual([held.name], payload["preview"]["protected"])
        self.assertEqual(3, expected["unclassified_bytes"])
        self.assertTrue(done.exists() and held.exists() and named.exists())

    def test_preview_declines_bad_or_legacy_counts_without_replaying_inputs(self) -> None:
        held = self._run(1, "done", 1)
        values = dict(finished=0, unfinished=1, abandoned=0, orphaned=0, unclassified=0,
                      removable=0, removable_bytes="0", unclassified_bytes="0")
        expected = dict(values, removed=0, freed_bytes=0, removable_bytes=0, unclassified_bytes=0)
        for bad in (None, {"identities": []}, dict(values, removed=1), dict(values, finished=False),
                    dict(values, removable=1), dict(values, removable_bytes="1"),
                    dict(values, unclassified_bytes="00"), dict(values, unclassified_bytes="०"),
                    dict(values, unclassified_bytes="1" * 25), dict(values, unfinished=4097)):
            with self.subTest(reply=bad), patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value={"value": bad} if bad else None) as request, \
                    patch.object(retention, "read_registry_states", return_value={}) as read:
                actual = prune_run_evidence(self.project, keep=0, protected=iter([held.name]), apply=False)
                self.assertEqual(expected, actual)
                read.assert_called_once()
                self.assertEqual(1, sum(c.args[1] == "retention-plan" for c in request.call_args_list))

    def test_preview_preserves_custom_candidate_iteration(self) -> None:
        self._run(1, "done", 1)
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value=None) as request, \
                patch.object(retention._RemovalCandidates, "__iter__", lambda paths: iter(())):
            result = prune_run_evidence(self.project, keep=0, apply=False)
        self.assertEqual(1, result["removable"])
        self.assertEqual(0, result["removable_bytes"])
        self.assertFalse(any("preview" in call.args[2] for call in request.call_args_list))

    def test_preview_preserves_custom_byte_reader_and_apply_uses_full_plans(self) -> None:
        path = self._run(1, "done", 1)
        with patch.object(NativeProbe, "available", return_value=True), \
                patch.object(NativeProbe, "request", return_value=None) as request, \
                patch.object(retention, "directory_bytes", return_value=27) as size:
            result = prune_run_evidence(self.project, keep=0, apply=False)
            self.assertEqual(27, result["removable_bytes"])
            self.assertTrue(size.called)
            self.assertTrue(path.exists())
            result = prune_run_evidence(self.project, keep=0, apply=True)
            self.assertEqual(1, result["removed"])
        plans = [call.args[2] for call in request.call_args_list if call.args[1] == "retention-plan"]
        self.assertTrue(plans)
        self.assertTrue(all("directory" in plan and "preview" not in plan for plan in plans))

    def test_a_report_only_pass_removes_nothing(self) -> None:
        abandoned = self._run(1, "acting", age_seconds=60 * 60 * 24 * 40)

        summary = prune_run_evidence(self.project, apply=False)

        self.assertTrue(abandoned.exists())
        self.assertEqual(0, summary["removed"])
        self.assertEqual(0, summary["freed_bytes"])
        # Reported anyway: what a report is for is knowing the size before
        # agreeing to lose it.
        self.assertGreater(summary["removable_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
