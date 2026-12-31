"""Canonical lookup must preserve the recursive resolver's acceptance boundary."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import _moru_test_support  # Make scripts importable in isolated discovery.
import agent_runtime_session as runtime
from support.native_probe_transport import NativeProbe

from agent_run_registry import evidence_binding_key, register_run, registry_path


class RegisteredEvidenceLookupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.env = patch.dict(os.environ, {"HOME": str(self.root),
                              "MORU_STATE_HOME": str(self.root / "state")}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.session = {"runtime": "claude", "session_id": "synthetic"}

    def add_run(self, relative, session=None):
        path = self.project / ".moru" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        run = register_run(self.project, path, {"command": "task"}, {"request": "fixture"})
        path.write_text(json.dumps({"runtime_session": session or self.session}))
        return path, run

    def update_records(self, change):
        path = registry_path(self.project)
        data = json.loads(path.read_text())
        for record in data["runs"]:
            change(record)
        path.write_text(json.dumps(data))

    def start_matches(self):
        return runtime._session_runs_in(
            self.project, runtime.SUPERSEDABLE_RUN_STATES, **self.session)

    def test_start_discovery_preserves_order_peers_generation_and_missing_files(self):
        paths = [self.add_run(f"runs/{i:032x}/preflight.json")[0] for i in reversed(range(6))]
        paths[1].write_text("{")
        paths[2].write_text(json.dumps({"runtime_session": dict(self.session, session_id="peer")}))
        paths[3].write_text(json.dumps({"runtime_session": dict(self.session, resume_generation=2)}))
        paths[4].unlink()
        for i in range(100, 500):
            (paths[0].parents[1] / f"{i:032x}").mkdir()
        with patch.object(runtime, "_start_evidence_paths", return_value=None):
            expected = self.start_matches()
        self.assertEqual([paths[5], paths[0]], [path for path, _ in expected])
        with patch.object(runtime.os, "walk", side_effect=AssertionError("recursive discovery")):
            self.assertEqual(expected, self.start_matches())
            paths[4].write_bytes(paths[0].read_bytes())
            self.assertEqual(3, len(self.start_matches()))

    def test_start_falls_back_for_redirects_and_custom_claims(self):
        path, _ = self.add_run("runs/" + "a" * 32 + "/preflight.json")
        target = path.rename(path.with_name("redirect"))
        path.symlink_to(target)
        with patch.object(runtime.os, "walk", wraps=os.walk) as walk:
            self.assertEqual([], self.start_matches())
            walk.assert_called()
        custom, _ = self.add_run("custom/preflight.json")
        self.assertEqual([custom], [p for p, _ in self.start_matches()])

    def test_start_rechecks_session_evidence_after_path_discovery(self):
        path, _ = self.add_run("runs/" + "a" * 32 + "/preflight.json")
        discover = runtime._start_evidence_paths

        def replace(project, bindings):
            found = discover(project, bindings)
            self.assertEqual((path,), found)
            path.write_text(json.dumps({"runtime_session": dict(self.session, session_id="peer")}))
            return found

        with patch.object(runtime, "_start_evidence_paths", replace):
            self.assertEqual([], self.start_matches())

    def test_start_cannot_cancel_a_generation_replaced_during_discovery(self):
        path, _ = self.add_run("runs/" + "b" * 32 + "/preflight.json")
        discover = runtime._start_evidence_paths

        def resume(project, bindings):
            found = discover(project, bindings)
            self.assertEqual((path,), found)
            self.update_records(lambda record: record.update(resume_generation=1))
            return found

        with patch.object(runtime, "_start_evidence_paths", resume):
            self.assertEqual([], runtime._settle_session_runs_in(
                self.project, frozenset(), runtime.SUPERSEDABLE_RUN_STATES,
                superseded_by="c" * 32, **self.session))
        record = json.loads(registry_path(self.project).read_text())["runs"][0]
        self.assertEqual(("running", 1), (record["state"], record["resume_generation"]))

    def test_owned_lookup_uses_only_exact_owned_claims(self):
        own, own_id = self.add_run("runs/" + "a" * 32 + "/preflight.json",
                                   {"runtime": "cli", "session_id": "own"})
        own_id = own_id["run_id"]
        peer, _ = self.add_run("runs/" + "b" * 32 + "/preflight.json",
                               {"runtime": "cli", "session_id": "peer"})
        owner = {"pid": 11}
        self.update_records(lambda r: r.update(owner=owner if r["run_id"] == own_id else {"pid": 22}))
        with patch.object(runtime, "process_owner", return_value=owner), patch.object(
            NativeProbe, "request", side_effect=lambda _, op, payload: (
                {"value": [0]} if op == "evidence-candidates" else None
            )
        ) as probe, patch.object(runtime, "_runtime_evidence_candidates") as scan:
            self.assertEqual(own, runtime.resolve_owned_runtime_evidence(self.project))
            self.assertEqual([[evidence_binding_key(self.project, own), own_id, own.name]],
                             [list(claim) for claim in probe.call_args.args[2]["claims"]])
            scan.assert_not_called()
            with patch.dict(os.environ, {"MORU_WORKER_EVIDENCE": str(peer)}):
                self.assertIsNone(runtime.resolve_owned_runtime_evidence(self.project))

    def test_owned_ambiguity_survives_missing_or_invalid_probe(self):
        for token in ("a", "b"):
            self.add_run("runs/" + token * 32 + "/preflight.json",
                         {"runtime": "cli", "session_id": token})
        owner = {"pid": 11}
        self.update_records(lambda r: r.update(owner=owner))
        for reply in (None, {"value": [0]}, {"value": [0, 9]}, {"value": [1, 0]}):
            with self.subTest(reply=reply), patch.object(runtime, "process_owner", return_value=owner):
                with patch.object(NativeProbe, "request", side_effect=lambda _, op, payload: (
                    reply if op == "evidence-candidates" else None
                )):
                    self.assertIsNone(runtime.resolve_owned_runtime_evidence(self.project))

    def test_completed_candidates_preserve_ties_and_old_pending_debt(self):
        _, later_b = self.add_run("runs/" + "b" * 32 + "/preflight.json")
        later_b = later_b["run_id"]
        _, later_a = self.add_run("runs/" + "a" * 32 + "/preflight.json")
        later_a = later_a["run_id"]
        paused, debt = self.add_run("legacy/pending.json")
        debt = debt["run_id"]
        _, foreign = self.add_run("runs/" + "c" * 32 + "/preflight.json",
                                  {"runtime": "claude", "session_id": "foreign"})
        foreign = foreign["run_id"]
        self.update_records(lambda r: r.update(
            state="interrupted" if r["run_id"] == debt else "completed",
            updated_at="2026-01-02" if r["run_id"] == debt else "2026-01-03",
            started_at="2026-01-04" if r["run_id"] == foreign else "2026-01-03",
        ))
        for reply in ({"value": [0, 1, 2]}, None, {"value": [0, 0, 2]}):
            with self.subTest(reply=reply), patch.object(NativeProbe, "request", side_effect=lambda _, op, payload: (
                reply if op == "evidence-candidates" else None
            )) as probe, patch.object(runtime, "checkouts_with_run_state", return_value=()), patch.object(
                runtime, "cancel_active_run_if_current", return_value={}
            ) as cancel:
                settled = runtime.settle_paused_runs_finished_later(self.project, **self.session)
                self.assertEqual([(debt, later_a)], settled)
                self.assertEqual((self.project, paused), cancel.call_args.args)
                self.assertEqual(later_a, cancel.call_args.kwargs["superseded_by"])
                claims = [call.args[2]["claims"] for call in probe.call_args_list
                          if call.args[1] == "evidence-candidates"]
                self.assertEqual([{later_a, later_b, foreign}], [{row[1] for row in batch} for batch in claims])

    def test_all_canonical_claims_resolve_without_recursive_enumeration(self):
        active, _ = self.add_run("runs/" + "a" * 32 + "/preflight.json")
        self.add_run("runs/" + "b" * 32 + "/preflight.json",
                     {"runtime": "codex", "session_id": "peer"})
        with patch.object(runtime.os, "walk", side_effect=AssertionError("recursive walk")):
            self.assertEqual(active, runtime.resolve_runtime_evidence(self.project, self.session))

    def test_pruned_canonical_records_do_not_walk_the_state_tree(self):
        active, _ = self.add_run("runs/" + "a" * 32 + "/preflight.json")
        file_gone, _ = self.add_run("runs/" + "b" * 32 + "/preflight.json")
        folder_gone, _ = self.add_run("runs/" + "c" * 32 + "/preflight.json")
        file_gone.unlink()
        folder_gone.unlink()
        folder_gone.parent.rmdir()
        with patch.object(NativeProbe, "request", return_value=None), patch.object(
            runtime.os, "walk", side_effect=AssertionError("recursive walk")
        ):
            self.assertEqual(active, runtime.resolve_runtime_evidence(self.project, self.session))
            active.unlink()
            self.assertIsNone(runtime.resolve_runtime_evidence(self.project, self.session))

    def test_missing_canonical_file_with_another_path_key_still_walks(self):
        moved, run = self.add_run("custom/preflight.json")
        self.assertFalse((self.project / ".moru/runs" / run["run_id"]).exists())
        with patch.object(runtime, "_runtime_evidence_candidates",
                          wraps=runtime._runtime_evidence_candidates) as scan:
            self.assertEqual(moved, runtime.resolve_runtime_evidence(self.project, self.session))
        scan.assert_called_once()

    def test_dangling_link_at_the_canonical_path_still_walks(self):
        path, _ = self.add_run("runs/" + "a" * 32 + "/preflight.json")
        path.unlink()
        path.symlink_to(path.with_name("gone.json"))
        with patch.object(runtime, "_runtime_evidence_candidates",
                          wraps=runtime._runtime_evidence_candidates) as scan:
            self.assertIsNone(runtime.resolve_runtime_evidence(self.project, self.session))
        scan.assert_called_once()

    def test_custom_claim_and_canonical_decoy_use_legacy_discovery(self):
        self.add_run("runs/" + "a" * 32 + "/preflight.json",
                     {"runtime": "codex", "session_id": "peer"})
        custom, run = self.add_run("custom/preflight.json")
        decoy = self.project / ".moru/runs" / run["run_id"] / custom.name
        decoy.parent.mkdir(parents=True)
        decoy.write_bytes(custom.read_bytes())
        with patch.object(runtime, "_runtime_evidence_candidates",
                          wraps=runtime._runtime_evidence_candidates) as scan:
            self.assertEqual(custom, runtime.resolve_runtime_evidence(self.project, self.session))
        scan.assert_called_once()

    def test_pruned_or_symlinked_canonical_paths_stay_excluded(self):
        for kind in ("nested_run", "nested_runs", "file_symlink", "runs_symlink"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp).resolve()
                path = project / ".moru/runs" / ("a" * 32) / "preflight.json"
                path.parent.mkdir(parents=True)
                register_run(project, path, {"command": "task"}, {"request": "fixture"})
                path.write_text(json.dumps({"runtime_session": self.session}))
                if kind.startswith("nested"):
                    parent = path.parent if kind == "nested_run" else path.parent.parent
                    (parent / ".git").touch()
                elif kind == "file_symlink":
                    target = path.with_name("other.json")
                    path.rename(target)
                    path.symlink_to(target)
                    registry = registry_path(project)
                    data = json.loads(registry.read_text())
                    data["runs"][0]["evidence_key"] = evidence_binding_key(project, path)
                    registry.write_text(json.dumps(data))
                else:
                    runs = path.parent.parent
                    target = project / "external-runs"
                    runs.rename(target)
                    runs.symlink_to(target, target_is_directory=True)
                self.assertIsNone(runtime.resolve_runtime_evidence(project, self.session))

    def test_execute_only_run_directory_keeps_incomplete_scan_denial(self):
        active, _ = self.add_run("runs/" + "a" * 32 + "/preflight.json")
        os.chmod(active.parent, 0o111)
        try:
            try:
                os.listdir(active.parent)
            except PermissionError:
                pass
            else:
                self.skipTest("filesystem permits listing an execute-only directory")
            self.assertTrue(active.is_file())
            self.assertIsNone(runtime.resolve_runtime_evidence(self.project, self.session))
        finally:
            os.chmod(active.parent, 0o755)

    def test_unaccounted_or_invalid_claim_falls_back(self):
        active, _ = self.add_run("runs/" + "a" * 32 + "/preflight.json")
        self.update_records(lambda r: r.update(run_id="not-an-opaque-id"))
        with patch.object(runtime, "_runtime_evidence_candidates",
                          wraps=runtime._runtime_evidence_candidates) as scan:
            self.assertEqual(active, runtime.resolve_runtime_evidence(self.project, self.session))
        scan.assert_called_once()

    def test_direct_lookup_preserves_generation_and_missing_file_denials(self):
        active, _ = self.add_run("runs/" + "a" * 32 + "/preflight.json")
        self.update_records(lambda r: r.update(resume_generation=1))
        self.assertIsNone(runtime.resolve_runtime_evidence(self.project, self.session))
        active.unlink()
        self.assertIsNone(runtime.resolve_runtime_evidence(self.project, self.session))

    def test_settled_timestamp_ties_keep_recursive_path_order(self):
        paths = [self.add_run("runs/" + token * 32 + "/preflight.json")[0]
                 for token in ("b", "a")]
        self.update_records(lambda r: r.update(state="completed"))
        for path in paths:
            os.utime(path, (1700000000, 1700000000))
        self.assertEqual(paths[1], runtime.resolve_runtime_evidence(
            self.project, self.session, frozenset({"completed"}), latest_of_several=True))

    def test_worker_claim_retains_parent_fallback_and_worker_isolation(self):
        parent, _ = self.add_run("runs/" + "a" * 32 + "/preflight.json")
        worker, _ = self.add_run("workers/0123456789abcdef/preflight.json")
        with patch.object(runtime, "_runtime_evidence_candidates",
                          wraps=runtime._runtime_evidence_candidates) as scan:
            self.assertEqual(parent, runtime.resolve_runtime_evidence(self.project, self.session))
        scan.assert_called_once()
        with patch.dict(os.environ, {"MORU_WORKER_EVIDENCE": str(worker)}):
            self.assertEqual(worker, runtime.resolve_runtime_evidence(self.project, self.session))


class CompletedSessionLookupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        env = patch.dict(os.environ, {"MORU_STATE_HOME": str(self.project / "state")}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.identity = {"runtime": "codex", "session_id": "local"}
        self.paths = []
        runs = []
        for n in range(4):
            path = self.project / ".moru/runs" / f"{n:032x}" / "preflight.json"
            path.parent.mkdir(parents=True)
            identity = dict(self.identity, runtime="cli", session_id="other" if n < 2 else "local")
            path.write_text(json.dumps({"runtime_session": identity}))
            self.paths.append(path)
            runs.append({"state": "completed", "run_id": path.parent.name, "resume_generation": int(n == 2),
                         "evidence_key": evidence_binding_key(self.project, path), "evidence_name": path.name})
        registry_path(self.project).write_text(json.dumps({"schema_version": 1, "runs": runs}))

    def lookup(self):
        with patch.object(NativeProbe, "request", return_value=None):
            return runtime.resolve_runtime_evidence(
                self.project, self.identity, frozenset({"completed"}), latest_of_several=True
            )

    def test_read_each_binding_once_and_recheck_only_exact_matches(self):
        with patch.object(runtime, "_read_object", wraps=runtime._read_object) as read, patch.object(
            runtime, "evidence_binding_key", wraps=evidence_binding_key
        ) as recheck:
            self.assertEqual(self.paths[3], self.lookup())
        self.assertCountEqual(self.paths, [call.args[0] for call in read.call_args_list])
        recheck.assert_called_once_with(self.project, self.paths[3])
        self.paths[3].write_text("{}")
        self.assertIsNone(self.lookup())

    def test_redirect_after_session_read_cannot_supply_completed_proof(self):
        original = runtime._read_object
        target = self.paths[3]

        def redirect(path):
            payload = original(path)
            if path == target and not path.is_symlink():
                other = self.project / "other.json"
                path.rename(other)
                path.symlink_to(other)
            return payload

        with patch.object(runtime, "_read_object", side_effect=redirect):
            self.assertIsNone(self.lookup())

    def test_custom_latest_claim_still_participates_in_full_discovery(self):
        path = self.project / ".moru/custom/preflight.json"
        path.parent.mkdir()
        self.paths[3].rename(path)
        registry = registry_path(self.project)
        data = json.loads(registry.read_text())
        data["runs"][3]["evidence_key"] = evidence_binding_key(self.project, path)
        registry.write_text(json.dumps(data))
        self.assertEqual(path, self.lookup())

    def test_malformed_generation_on_foreign_record_keeps_original_error(self):
        registry = registry_path(self.project)
        data = json.loads(registry.read_text())
        data["runs"][0]["resume_generation"] = "bad"
        registry.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            self.lookup()

    def test_newer_active_record_suppresses_older_completed_match(self):
        registry = registry_path(self.project)
        data = json.loads(registry.read_text())
        data["runs"].append(dict(data["runs"][3], state="running"))
        registry.write_text(json.dumps(data))
        self.assertIsNone(self.lookup())


class CanonicalClaimTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        self.path = self.project / ".moru/runs" / ("a" * 32) / "preflight.json"
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{}")
        self.claim = {"run_id": self.path.parent.name, "evidence_name": self.path.name}
        self.key = evidence_binding_key(self.project, self.path)

    def candidates(self):
        return runtime._registered_evidence_candidates(self.project, {self.key: self.claim})

    def test_direct_key_uses_the_path_just_verified(self):
        calls = []
        resolve = Path.resolve

        def record(path, *args, **kwargs):
            calls.append(path)
            return resolve(path, *args, **kwargs)

        with patch.object(Path, "resolve", record):
            self.assertEqual((self.path,), self.candidates())
        self.assertEqual([self.path], calls)

    def test_wrong_key_still_requires_discovery(self):
        self.key = evidence_binding_key(self.project, self.path.with_name("other.json"))
        self.assertIsNone(self.candidates())

    def test_matching_payload_redirected_after_discovery_cannot_bind(self):
        other = self.project / "other.json"
        other.write_text(json.dumps({"runtime_session": {"runtime": "cli", "session_id": "own"}}))
        discover = runtime._registered_evidence_candidates

        def redirect(project, bindings):
            found = discover(project, bindings)
            self.assertEqual((self.path,), found)
            self.path.unlink()
            self.path.symlink_to(other)
            return found

        with patch.object(runtime, "_registered_evidence_candidates", redirect), patch.object(
            runtime, "registered_evidence_candidates", return_value=None
        ):
            self.assertEqual((), runtime._compatible_session_matches(
                self.project, {self.key: self.claim}, "cli", "own", False, None
            ))

    def test_redirected_state_with_matching_external_key_requires_discovery(self):
        state = self.project / ".moru"
        storage = self.project / "elsewhere"
        state.rename(storage)
        state.symlink_to(storage, target_is_directory=True)
        self.key = evidence_binding_key(self.project, self.path)
        self.assertIsNone(self.candidates())

    def test_non_basenames_cannot_supply_a_direct_claim_even_with_the_right_key(self):
        for name in ("", "./preflight.json", str(self.path), "../" + self.path.parent.name + "/preflight.json"):
            with self.subTest(name=name):
                self.claim["evidence_name"] = name
                self.assertIsNone(self.candidates())


if __name__ == "__main__":
    unittest.main()
