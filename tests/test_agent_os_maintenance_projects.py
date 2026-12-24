"""Retention runs for every managed checkout, with one set of rules.

The pass used to visit the Moru checkout alone, so every other project kept its
unfinished runs and evidence forever. These tests build whole projects in temp
directories; nothing here reads or writes a real checkout or the real home.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from importlib import util as importlib_util
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_os_maintenance  # noqa: E402
from agent_continuation_resume import session_resume_summaries  # noqa: E402
from agent_os_maintenance import (  # noqa: E402
    managed_projects,
    run_all_maintenance,
    run_maintenance,
)
from agent_run_owner import process_owner  # noqa: E402
from agent_run_registry import (  # noqa: E402
    _expired_run_ids_reference, recover_stale_runs, retention_protected_run_ids, settle_expired_runs,
)
from native_pretool_support import environment, prepare  # noqa: E402
from support.native_probe_transport import NativeProbe  # noqa: E402

_spec = importlib_util.spec_from_file_location(
    "agent_os_maintenance_cli", SCRIPTS / "agent-os-maintenance.py"
)
maintenance_cli = importlib_util.module_from_spec(_spec)
_spec.loader.exec_module(maintenance_cli)

DAY = 24 * 60 * 60


def _run_id(index: int) -> str:
    return f"{index:032x}"


def _iso(age_seconds: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=age_seconds)).isoformat()


class ProjectFixture:
    """A checkout with a run registry and run directories of chosen ages."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.runs = root / ".moru" / "runs"
        self.runs.mkdir(parents=True, exist_ok=True)
        self.records: list[dict] = []

    def record(self, index: int, state: str, *, age: float, owner: dict | None = None) -> str:
        run = {
            "run_id": _run_id(index),
            "state": state,
            "updated_at": _iso(age),
            "resume_generation": 0,
            "command": "bugfix",
        }
        if owner is not None:
            run["owner"] = owner
        self.records.append(run)
        self._write_registry()
        return run["run_id"]

    def directory(self, index: int, phase: str, *, age: float) -> Path:
        path = self.runs / _run_id(index)
        path.mkdir(exist_ok=True)
        (path / "continuation.json").write_text(json.dumps({"phase": phase}), encoding="utf-8")
        (path / "preflight.json").write_text("{}", encoding="utf-8")
        when = time.time() - age
        os.utime(path, (when, when))
        return path

    def registry(self) -> dict[str, str]:
        payload = json.loads((self.root / ".moru" / "run-registry.json").read_text())
        return {run["run_id"]: run["state"] for run in payload["runs"]}

    def _write_registry(self) -> None:
        (self.root / ".moru" / "run-registry.json").write_text(
            json.dumps({"schema_version": 1, "runs": self.records}), encoding="utf-8"
        )


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes() if path.is_file() else b"<dir>"
        for path in sorted(root.rglob("*"))
    }


class MaintenanceInputTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.fixture = ProjectFixture(Path(directory.name).resolve() / "project")
        self.project = self.fixture.root
        self.path = self.project / ".moru" / "run-registry.json"
        self.old = "2024-01-01T00:00:00+00:00"
        self.finished = {"run_id": "done", "state": "completed", "updated_at": self.old}
        for patcher in (patch.object(NativeProbe, "available", return_value=True),
                        patch("agent_run_registry._safe_event")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_large_registry_projects_claim_and_regular_owners_and_keeps_original_rows(self) -> None:
        owner = {"pid": 17, "start_token": "token"}
        claim = {"pid": 21, "start_token": ""}
        recently_stale = _iso(2 * 3600)
        extra = "x" * (1024 * 1024)
        self.fixture.records = [
            self.finished,
            {"run_id": "old", "state": "blocked", "updated_at": self.old, "owner": {**owner, "note": extra}},
            {"run_id": "claim", "state": "claiming", "updated_at": self.old, "owner": owner,
             "claim_owner": {**claim, "note": "private"}, "resume_generation": 3},
            {"run_id": "held", "state": "paused", "updated_at": recently_stale, "owner": owner},
        ]
        self.fixture._write_registry()
        self.assertGreater(self.path.stat().st_size, 1024 * 1024)
        with patch.object(NativeProbe, "request", side_effect=[
            {"recovered": [2], "held": [3]}, {"indexes": [1]}, {"indexes": [3]},
        ]) as request, patch("agent_run_registry._sweep_stale_runs_reference", side_effect=AssertionError), \
             patch("agent_run_registry._expired_run_ids_reference", side_effect=AssertionError), \
             patch("agent_run_registry._protected_run_ids_reference", side_effect=AssertionError):
            recovered = recover_stale_runs(self.project)
            self.assertEqual(["claim"], [row["run_id"] for row in recovered])
            self.assertEqual(["old"], settle_expired_runs(self.project, retention_seconds=60))
            self.assertEqual({"held"}, retention_protected_run_ids(self.project))
        recovery, settlement, protection = [call.args for call in request.call_args_list]
        self.assertEqual(["maintenance-recover-runs", "maintenance-settlement", "maintenance-protected-runs"],
                         [args[1] for args in (recovery, settlement, protection)])
        for _, _, payload in (recovery, settlement, protection):
            self.assertLess(len(json.dumps(payload)), 2048)
            self.assertNotIn("note", json.dumps(payload))
        self.assertEqual([
            {}, {}, {"state": "claiming", "updated_at": self.old, "claim_owner": claim},
            {"state": "paused", "updated_at": recently_stale, "owner": owner},
        ], recovery[2]["records"])
        self.assertEqual({"run_id": "old", "state": "blocked", "updated_at": self.old, "owner": owner},
                         settlement[2]["records"][1])
        self.assertEqual("failed", settlement[2]["records"][2]["state"])
        self.assertEqual("cancelled", protection[2]["records"][1]["state"])
        self.assertEqual(owner, protection[2]["records"][1]["owner"])
        stored = json.loads(self.path.read_text())["runs"]
        self.assertEqual(extra, stored[1]["owner"]["note"])
        self.assertEqual({"pid": 21, "start_token": "", "note": "private"}, stored[2]["claim_owner"])
        self.assertEqual(3, stored[2]["resume_generation"])

    def test_no_probe_when_no_state_can_recover_or_settle(self) -> None:
        self.fixture.records = [self.finished, {**self.finished, "state": "cancelled", "run_id": "cancel"}]
        self.fixture._write_registry()
        with patch.object(NativeProbe, "request") as request:
            self.assertEqual([], recover_stale_runs(self.project))
            self.assertEqual([], settle_expired_runs(self.project, retention_seconds=60))
        request.assert_not_called()

    def test_unprojectable_values_keep_reference_behavior(self) -> None:
        for values in ({"owner": "unexpected"}, {"owner": {"pid": True}},
                       {"owner": {"pid": "21"}}, {"owner": {"start_token": []}},
                       {"updated_at": None}, {"run_id": 1}, {"state": None}):
            with self.subTest(values=values), patch.object(NativeProbe, "request") as request:
                self.fixture.records = [{**self.finished, "state": "failed", **values}]
                self.fixture._write_registry()
                expected = [] if "updated_at" in values or "state" in values else [str(values.get("run_id", "done"))]
                self.assertEqual(expected, settle_expired_runs(self.project, retention_seconds=60, apply=False))
                self.assertEqual(set(), retention_protected_run_ids(self.project))
                request.assert_not_called()

    @unittest.skipUnless(os.name == "posix", "live owner checks require POSIX")
    def test_malformed_claim_owner_does_not_silently_become_ownerless(self) -> None:
        self.fixture.records = [{**self.finished, "state": "claiming", "updated_at": _iso(2 * 3600),
                                 "claim_owner": {"pid": str(os.getpid())}}]
        self.fixture._write_registry()
        with patch.object(NativeProbe, "request") as request:
            self.assertEqual([], recover_stale_runs(self.project))
        request.assert_not_called()
        self.assertEqual({"done": "claiming"}, self.fixture.registry())

    def test_invalid_recovery_indexes_keep_ineligible_records_untouched(self) -> None:
        self.fixture.records = [self.finished, {**self.finished, "state": "running", "run_id": "stale"}]
        for reply in (None, ["held", "recovered"], {"held": [], "recovered": [0]},
                      {"held": [1], "recovered": [1]}, {"held": [], "recovered": [True]},
                      {"held": [2], "recovered": []}, {"held": [1, 1], "recovered": []}):
            with self.subTest(reply=reply), patch.object(NativeProbe, "request", return_value=reply) as request:
                self.fixture._write_registry()
                self.assertEqual(["stale"], [row["run_id"] for row in recover_stale_runs(self.project)])
                self.assertEqual({"done": "completed", "stale": "failed"}, self.fixture.registry())
                request.assert_called_once()

    def test_invalid_retention_indexes_and_missing_protection_use_reference(self) -> None:
        self.fixture.records = [self.finished, {**self.finished, "state": "interrupted", "run_id": "old"},
                                {"state": "claiming", "run_id": "held"}]
        self.fixture._write_registry()
        before = _snapshot(self.project)
        for reply in (None, ["indexes"], {"indexes": [0]}, {"indexes": [-1]}, {"indexes": [3]},
                      {"indexes": [False]}, {"indexes": [1, 1]}, {"indexes": [1, 0]}):
            with self.subTest(reply=reply), patch.object(NativeProbe, "request", return_value=reply) as request:
                self.assertEqual(["old"], settle_expired_runs(self.project, retention_seconds=60, apply=False))
                self.assertEqual({"held"}, retention_protected_run_ids(self.project))
                self.assertEqual(2, request.call_count)
        self.assertEqual(before, _snapshot(self.project))


class MaintenanceProjectTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        # Neither the real search roots nor the real skill state may be touched.
        for name, value in (
            ("default_search_roots", []),
            ("env_search_roots", []),
            ("record_skill_curation", ({"status": "skipped"}, [])),
        ):
            patcher = patch.object(agent_os_maintenance, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.moru_root = self.base / "moru-core"
        (self.moru_root / ".moru").mkdir(parents=True)
        self.registry_file = self.base / "projects.json"

    def _register(self, *roots: Path, search_roots: list[Path] | None = None) -> None:
        self.registry_file.write_text(
            json.dumps(
                {
                    "projects": [{"root": str(root), "aliases": []} for root in roots],
                    "search_roots": [str(root) for root in search_roots or []],
                    "workspace_groups": [],
                }
            ),
            encoding="utf-8",
        )

    def test_every_managed_checkout_and_its_worktrees_are_visited(self) -> None:
        listed = ProjectFixture(self.base / "listed").root
        worktree = ProjectFixture(listed / ".moru" / "worktrees" / "task").root
        search = self.base / "src"
        found = ProjectFixture(search / "found").root
        (search / "plain").mkdir(parents=True)  # no Moru state: not visited
        missing = self.base / "gone"
        self._register(listed, missing, search_roots=[search])

        checkouts = managed_projects(self.moru_root, projects_registry=self.registry_file)

        self.assertEqual(
            [self.moru_root, listed, worktree, found],
            checkouts,
        )

    def test_repeated_roots_keep_explicit_linked_checkout_children(self) -> None:
        parent = ProjectFixture(self.base / "parent").root
        alias = self.base / "alias"
        alias.symlink_to(parent, target_is_directory=True)
        linked = ProjectFixture(parent / ".moru/worktrees/first").root
        nested = ProjectFixture(linked / ".moru/worktrees/second").root
        found = ProjectFixture(parent / "child").root
        self._register(parent, alias, parent, linked)
        before = _snapshot(self.base)
        observed = managed_projects(self.moru_root, projects_registry=self.registry_file,
                                    search_roots=[parent, parent, alias])
        self.assertEqual([self.moru_root, parent, linked, nested, found], observed)
        self.assertEqual(before, _snapshot(self.base))

    def test_native_duplicate_scans_do_not_exhaust_the_entry_budget(self) -> None:
        native_home = self.base / "native"
        native_home.mkdir()
        prepare(native_home)
        parent = ProjectFixture(self.base / "parent").root
        linked = ProjectFixture(parent / ".moru/worktrees/first").root
        nested = ProjectFixture(linked / ".moru/worktrees/second").root
        for index in range(64):
            (parent / f"plain-{index}").mkdir()
        self._register(parent, linked)
        before = _snapshot(self.base)
        with patch.dict(os.environ, environment(native_home), clear=True), patch.object(
            agent_os_maintenance, "_managed_projects_reference",
            side_effect=AssertionError("duplicate scans exhausted the native budget"),
        ):
            observed = managed_projects(self.moru_root, projects_registry=self.registry_file,
                                        search_roots=[parent] * 64)
        self.assertEqual([self.moru_root, parent, linked, nested], observed)
        self.assertEqual(before, _snapshot(self.base))

    def test_native_targets_preserve_root_admission_order_and_deduplication(self) -> None:
        native_home = self.base / "native"
        native_home.mkdir()
        prepare(native_home)
        listed = ProjectFixture(self.base / "listed").root
        alias = self.base / "alias"
        alias.symlink_to(listed, target_is_directory=True)
        worktrees = listed / ".moru/worktrees"
        later = ProjectFixture(worktrees / "z-branch").root
        earlier = ProjectFixture(worktrees / "a-branch").root
        ProjectFixture(earlier / ".moru/worktrees/nested")
        search = ProjectFixture(self.base / "search").root
        child = ProjectFixture(search / "한글").root
        for name in (".hidden", "node_modules", "build", "dist", "target"):
            ProjectFixture(search / name)
        ProjectFixture(search / "with-no-state" / "grandchild")
        protected = ProjectFixture(self.base / "Documents").root
        self._register(alias, listed, self.base / "missing", search_roots=[search])
        before = _snapshot(self.base)
        with patch.object(agent_os_maintenance, "default_search_roots", return_value=[protected]):
            with patch.dict(os.environ, {**environment(native_home), "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
                reference = managed_projects(self.moru_root, projects_registry=self.registry_file)
            with patch.dict(os.environ, environment(native_home), clear=True), patch.object(
                agent_os_maintenance, "_managed_projects_reference",
                side_effect=AssertionError("native discovery declined"),
            ):
                native = managed_projects(self.moru_root, projects_registry=self.registry_file)
        self.assertEqual([self.moru_root, listed, earlier, later, search, child], reference)
        self.assertEqual(reference, native)
        self.assertEqual(before, _snapshot(self.base))

    def test_native_settlement_preview_preserves_cutoff_order_and_live_owner(self) -> None:
        native_home = self.base / "native"
        native_home.mkdir()
        prepare(native_home)
        fixture = ProjectFixture(self.base / "target")
        moment = datetime(2026, 1, 2, 1, 0, 0, 123456, tzinfo=timezone.utc)
        cutoff = moment - timedelta(minutes=2)
        local_zone = timezone(timedelta(hours=1))

        def row(run_id, state, updated, owner=None):
            return {"run_id": run_id, "state": state, "updated_at": updated.isoformat(), "owner": owner}

        fixture.records = [
            row("equal", "failed", cutoff),
            row("protected", "failed", cutoff - timedelta(seconds=1), process_owner(current_process=True)),
            row("boundary", "failed", (cutoff - timedelta(microseconds=1)).astimezone(local_zone)),
            row("held", "running", cutoff - timedelta(hours=1)),
            row("earlier", "failed", cutoff - timedelta(hours=1)),
        ]
        fixture._write_registry()
        before = _snapshot(fixture.root)
        with patch.dict(os.environ, {**environment(native_home), "MORU_LAUNCHER_BACKEND": "python"},
                        clear=True):
            reference = settle_expired_runs(fixture.root, retention_seconds=120, apply=False, now=moment)
        with patch.dict(os.environ, environment(native_home), clear=True), patch(
            "agent_run_registry._expired_run_ids_reference",
            side_effect=AssertionError("native settlement declined"),
        ):
            native = settle_expired_runs(fixture.root, retention_seconds=120, apply=False, now=moment)
        self.assertEqual(["boundary", "earlier"], reference)
        self.assertEqual(reference, native)
        self.assertEqual(before, _snapshot(fixture.root))

    def test_native_owner_protection_matches_live_absent_reused_and_unknown_tokens(self) -> None:
        native_home = self.base / "native"
        native_home.mkdir()
        prepare(native_home)
        fixture = ProjectFixture(self.base / "target")
        moment = datetime(2026, 1, 2, tzinfo=timezone.utc)
        recent = moment - timedelta(minutes=30)
        live = process_owner(current_process=True)
        self.assertTrue(live["start_token"])
        with subprocess.Popen([sys.executable, "-c", "pass"]) as child:
            dead_pid = child.pid
            self.assertEqual(0, child.wait(timeout=10))

        fixture.records = [
            {"run_id": run_id, "state": state, "owner": owner, "updated_at": updated.isoformat()}
            for run_id, state, owner, updated in (
                ("live", "failed", live, recent),
                ("reused", "failed", {**live, "start_token": "old-token"}, recent),
                ("unknown", "failed", {**live, "start_token": ""}, recent),
                ("absent", "failed", {"pid": dead_pid}, recent),
                ("stale", "failed", live, recent - timedelta(microseconds=1)),
                ("held", "running", None, recent - timedelta(days=1)),
            )
        ]
        fixture._write_registry()
        before = _snapshot(fixture.root)
        with patch.dict(os.environ, {**environment(native_home), "MORU_LAUNCHER_BACKEND": "python"},
                        clear=True):
            reference = retention_protected_run_ids(fixture.root, now=moment)
        with patch.dict(os.environ, environment(native_home), clear=True), patch(
            "agent_run_registry._protected_run_ids_reference",
            side_effect=AssertionError("native protection declined"),
        ):
            native = retention_protected_run_ids(fixture.root, now=moment)
        self.assertEqual({"live", "unknown", "held"}, reference)
        self.assertEqual(reference, native)
        self.assertEqual(before, _snapshot(fixture.root))

    def test_native_settlement_defers_an_unreadable_timestamp(self) -> None:
        native_home = self.base / "native"
        native_home.mkdir()
        prepare(native_home)
        fixture = ProjectFixture(self.base / "target")
        moment = datetime(2026, 1, 2, tzinfo=timezone.utc)
        fixture.records = [
            {"run_id": "unreadable", "state": "failed", "updated_at": "unknown"},
            {"run_id": "expired", "state": "failed", "updated_at": "2026-01-01T00:00:00+00:00"},
        ]
        fixture._write_registry()
        with patch.dict(os.environ, environment(native_home), clear=True), patch(
            "agent_run_registry._expired_run_ids_reference", wraps=_expired_run_ids_reference,
        ) as reference:
            result = settle_expired_runs(fixture.root, retention_seconds=120, apply=False, now=moment)
        reference.assert_called_once()
        self.assertEqual(["expired"], result)

    def test_native_stale_recovery_matches_locked_reference_and_grace_boundary(self) -> None:
        native_home = self.base / "native"
        native_home.mkdir()
        prepare(native_home)
        moment = datetime(2026, 1, 2, tzinfo=timezone.utc)
        cutoff = moment - timedelta(minutes=1)
        grace = moment - timedelta(minutes=12)
        live = process_owner(current_process=True)
        with subprocess.Popen([sys.executable, "-c", "pass"]) as child:
            dead = {"pid": child.pid, "start_token": ""}
            self.assertEqual(0, child.wait(timeout=10))

        records = [
            {"state": "running", "run_id": run_id, "updated_at": updated, "owner": owner}
            for run_id, updated, owner in (
                ("at-cutoff", cutoff.isoformat(), None),
                ("unowned-stale", (cutoff - timedelta(microseconds=1)).isoformat(), None),
                ("live-at-grace", grace.isoformat(), live),
                ("past-live-grace", (grace - timedelta(microseconds=1)).isoformat(), live),
                ("dead-before-cutoff", moment.isoformat(), dead),
                ("dead-invalid-date", "unknown", dead),
            )
        ]
        records.append({"run_id": "claim", "state": "claiming", "owner": dead,
                        "claim_owner": live, "updated_at": grace.isoformat()})
        records.append({"run_id": "dead-claim", "state": "claiming", "owner": live,
                        "claim_owner": dead, "updated_at": moment.isoformat()})
        reference_project = ProjectFixture(self.base / "reference")
        native_project = ProjectFixture(self.base / "target")
        for fixture in (reference_project, native_project):
            fixture.records = records
            fixture._write_registry()
        with patch("agent_run_registry.datetime", wraps=datetime) as clock:
            clock.now.return_value = moment
            with patch.dict(os.environ, {**environment(native_home), "MORU_LAUNCHER_BACKEND": "python"},
                            clear=True):
                reference = recover_stale_runs(reference_project.root, stale_after_seconds=60)
            with patch.dict(os.environ, environment(native_home), clear=True), patch(
                "agent_run_registry._sweep_stale_runs_reference",
                side_effect=AssertionError("native recovery declined"),
            ):
                native = recover_stale_runs(native_project.root, stale_after_seconds=60)
        self.assertEqual(["unowned-stale", "past-live-grace", "dead-before-cutoff", "dead-invalid-date", "dead-claim"],
                         [run["run_id"] for run in native])
        self.assertEqual(reference, native)
        self.assertEqual(reference_project.registry(), native_project.registry())
        self.assertEqual("claiming", native_project.registry()["claim"])

    def test_a_pass_applies_retention_in_every_checkout(self) -> None:
        first = ProjectFixture(self.base / "first")
        second = ProjectFixture(self.base / "second")
        worktree = ProjectFixture(second.root / ".moru" / "worktrees" / "task")
        for fixture in (first, second, worktree):
            fixture.record(99, "completed", age=60)
            fixture.directory(1, "acting", age=20 * DAY)  # orphan past 14 days
        self._register(first.root, second.root)

        summary = run_all_maintenance(self.moru_root, projects_registry=self.registry_file)

        for fixture in (first, second, worktree):
            with self.subTest(checkout=fixture.root.name):
                self.assertFalse((fixture.runs / _run_id(1)).exists())
                result = summary["projects"][str(fixture.root)]
                self.assertEqual(1, result["pruned_run_evidence"]["removed"])

    def test_an_orphan_packet_is_removed_only_after_its_window(self) -> None:
        project = ProjectFixture(self.base / "project")
        project.record(99, "completed", age=60)
        old = project.directory(1, "acting", age=15 * DAY)
        recent = project.directory(2, "acting", age=2 * DAY)
        recorded = project.directory(99, "done", age=15 * DAY)

        evidence = run_maintenance(project.root)["pruned_run_evidence"]

        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())
        self.assertTrue(recorded.exists())
        self.assertEqual(2, evidence["orphaned"])
        self.assertEqual(1, evidence["removed"])

    def test_a_failed_run_past_the_window_is_settled_and_leaves_resume(self) -> None:
        project = ProjectFixture(self.base / "project")
        stale = project.record(1, "failed", age=40 * DAY)
        fresh = project.record(2, "failed", age=DAY)
        stale_dir = project.directory(1, "acting", age=40 * DAY)
        project.directory(2, "acting", age=DAY)
        self.assertEqual(
            {stale, fresh}, {entry["run_id"] for entry in session_resume_summaries(project.root)}
        )

        result = run_maintenance(project.root)

        self.assertEqual(1, result["settled_runs"])
        self.assertEqual(
            [fresh], [entry["run_id"] for entry in session_resume_summaries(project.root)]
        )
        # Settled, then pruned on the same window, then its directory went too:
        # registry and run directory agree instead of leaving an orphan behind.
        self.assertNotIn(stale, project.registry())
        self.assertFalse(stale_dir.exists())
        self.assertEqual("failed", project.registry()[fresh])

    def test_a_live_owner_active_moments_ago_is_never_touched(self) -> None:
        project = ProjectFixture(self.base / "project")
        owner = process_owner()
        held = project.record(1, "failed", age=5 * 60, owner=owner)
        running = project.record(2, "running", age=5 * 60, owner=owner)
        finished = project.record(3, "completed", age=5 * 60, owner=owner)
        held_dir = project.directory(1, "acting", age=40 * DAY)
        running_dir = project.directory(2, "acting", age=40 * DAY)
        finished_dir = project.directory(3, "done", age=40 * DAY)

        result = run_maintenance(project.root, retention_seconds=60)

        self.assertEqual(0, result["settled_runs"])
        registry = project.registry()
        self.assertEqual("failed", registry[held])
        self.assertEqual("running", registry[running])
        for path in (held_dir, running_dir, finished_dir):
            self.assertTrue(path.exists(), path.name)
        self.assertIn(finished, registry)

    def test_dry_run_report_batches_rollups_errors_and_footer(self) -> None:
        projects = {
            "/한글 path": {"dry_run": True, "settled_runs": 2,
                           "pruned": {"runs": 3},
                           "pruned_run_evidence": {"removable": 4, "removable_bytes": 5}},
            "/broken": {"error": "OSError"},
            "/empty": {"dry_run": True},
        }
        expected = [
            "/한글 path: settle_runs=2 registry_prune=3 run_dirs removable=4 "
            "(finished=0 unfinished=0 abandoned=0 orphaned=0 unclassified=0) bytes=5",
            "/broken: error=OSError",
            "/empty: settle_runs=0 registry_prune=0 run_dirs removable=0 "
            "(finished=0 unfinished=0 abandoned=0 orphaned=0 unclassified=0) bytes=0",
            "checkouts: 3 errors: 1 (dry run, nothing changed)",
        ]
        with patch.object(agent_os_maintenance.NativeProbe, "available", return_value=True), \
             patch.object(agent_os_maintenance.NativeProbe, "request") as request:
            request.return_value = {"lines": expected}
            with patch.object(maintenance_cli, "run_all_maintenance", return_value={"projects": projects}):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(1, maintenance_cli.main(["--all-projects", "--dry-run"]))
            self.assertEqual(expected, output.getvalue().splitlines())
            request.assert_called_once()
            protocol, operation, payload = request.call_args.args
            self.assertEqual(("--completion-probe", "maintenance-report"), (protocol, operation))
            self.assertEqual(1, payload["errors"])
            self.assertEqual([
                {"checkout": "/한글 path", "settled": 2, "pruned": 3, "removable": 4,
                 "finished": 0, "unfinished": 0, "abandoned": 0, "orphaned": 0,
                 "unclassified": 0, "removable_bytes": 5},
                {"checkout": "/broken", "error": "OSError"},
                {"checkout": "/empty", "settled": 0, "pruned": 0, "removable": 0,
                 "finished": 0, "unfinished": 0, "abandoned": 0, "orphaned": 0,
                 "unclassified": 0, "removable_bytes": 0},
            ], payload["rows"])
            for reply in (None, {"lines": ["truncated"]}):
                request.return_value = reply
                self.assertEqual(expected, agent_os_maintenance.format_batch_report(
                    projects, dry_run=True, failed=1,
                ))
            request.reset_mock()
            applied = agent_os_maintenance.format_batch_report(projects, dry_run=False, failed=1)
            self.assertEqual("checkouts: 3 errors: 1 (applied)", applied[-1])
            oversized = {"/" + "x" * 400_000: {"error": "OSError"}}
            self.assertEqual("checkouts: 1 errors: 1 (dry run, nothing changed)",
                             agent_os_maintenance.format_batch_report(
                                 oversized, dry_run=True, failed=1,
                             )[-1])
            request.assert_not_called()
        with patch.object(agent_os_maintenance.NativeProbe, "available", return_value=False):
            self.assertEqual(expected, agent_os_maintenance.format_batch_report(
                projects, dry_run=True, failed=1,
            ))

    def test_applied_cli_reports_actual_removals_in_one_native_batch(self) -> None:
        projects = {
            "/processed": {"settled_runs": 2, "pruned": {"runs": 3}, "pruned_run_evidence": {
                "removed": 4, "removable": 7, "finished": 3, "orphaned": 1, "removable_bytes": 90,
            }},
            "/broken": {"error": "OSError"},
        }
        expected = [
            "/processed: settle_runs=2 registry_prune=3 run_dirs removed=4 "
            "(finished=3 unfinished=0 abandoned=0 orphaned=1 unclassified=0) bytes=90",
            "/broken: error=OSError",
            "checkouts: 2 errors: 1 (applied)",
        ]
        with patch.object(agent_os_maintenance.NativeProbe, "available", return_value=True), \
             patch.object(agent_os_maintenance.NativeProbe, "request", return_value={"lines": expected}) as request:
            with patch.object(maintenance_cli, "run_all_maintenance", return_value={"projects": projects}) as dispatch:
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(1, maintenance_cli.main(["--all-projects"]))
            self.assertFalse(dispatch.call_args.kwargs["dry_run"])
            self.assertEqual(expected, output.getvalue().splitlines())
            request.assert_called_once_with("--completion-probe", "maintenance-report", {
                "rows": [
                    {"checkout": "/processed", "settled": 2, "pruned": 3, "removed": 4,
                     "finished": 3, "unfinished": 0, "abandoned": 0, "orphaned": 1,
                     "unclassified": 0, "removable_bytes": 90},
                    {"checkout": "/broken", "error": "OSError"},
                ],
                "errors": 1, "applied": True,
            })
            request.return_value = None
            self.assertEqual(expected, agent_os_maintenance.format_batch_report(projects, dry_run=False, failed=1))

    def test_a_dry_run_prints_counts_and_changes_nothing(self) -> None:
        project = ProjectFixture(self.base / "project")
        project.record(1, "failed", age=40 * DAY)
        project.record(99, "completed", age=60)
        project.directory(1, "acting", age=40 * DAY)
        project.directory(2, "acting", age=20 * DAY)
        self._register(project.root)
        before = _snapshot(self.base)

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = maintenance_cli.main(
                [
                    "--all-projects",
                    "--dry-run",
                    "--project",
                    str(self.moru_root),
                    "--projects-registry",
                    str(self.registry_file),
                ]
            )

        self.assertEqual(0, code)
        self.assertEqual(before, _snapshot(self.base))
        lines = output.getvalue().splitlines()
        line = next(item for item in lines if item.startswith(f"{project.root}:"))
        self.assertIn("settle_runs=1", line)
        self.assertIn("registry_prune=1", line)
        self.assertIn("run_dirs removable=2", line)
        self.assertIn("orphaned=1", line)
        self.assertTrue(any(item.startswith(f"{self.moru_root}:") for item in lines))
        self.assertIn("dry run, nothing changed", lines[-1])

    def test_an_unreadable_registry_never_makes_every_run_an_orphan(self) -> None:
        project = ProjectFixture(self.base / "project")
        (project.root / ".moru" / "run-registry.json").write_text("{", encoding="utf-8")
        path = project.directory(1, "acting", age=20 * DAY)

        evidence = run_maintenance(project.root, dry_run=True)["pruned_run_evidence"]

        self.assertEqual(0, evidence["orphaned"])
        self.assertEqual(0, evidence["removable"])
        self.assertTrue(path.exists())


if __name__ == "__main__":
    unittest.main()
