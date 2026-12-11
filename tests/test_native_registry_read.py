"""Real native prepared snapshots, canonical fallback and import boundaries."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import agent_pending_publication as publication
import agent_registry_read as reads
import agent_run_registry as legacy
import agent_runtime_session as runtime
import agy_required_docs_hook as agy
import test_agy_required_docs_hook as agy_fixtures
from agent_state_read import evidence_binding_key, registry_path
from agent_local_delivery import LocalDeliveryProof
from native_pretool_support import PROJECT, environment, prepare
from support import native_probe_transport as transport


class CompletedSessionReadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        self.identity = {"runtime": "codex", "session_id": "fixture"}
        self.paths = [self.project / ".moru/runs" / (letter * 32) / "preflight.json"
                      for letter in ("c", "a", "b")]
        self.claims = [[evidence_binding_key(self.project, p), p.parent.name, p.name] for p in self.paths]
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        available = patch.object(reads.NativeProbe, "available", return_value=True)
        available.start()
        self.addCleanup(available.stop)

    def test_completed_evidence_one_request_no_python_preflight_reads(self):
        value = {"claims": self.claims, "matches": [1, 0]}
        with patch.object(reads.NativeProbe, "request", return_value={"value": value}) as request, \
             patch.object(runtime, "_session_runs_in", side_effect=AssertionError("replayed discovery")):
            self.assertEqual([self.paths[1], self.paths[0]],
                             runtime.completed_session_evidence(self.project, self.identity))
            request.assert_called_once_with("--registry-read-probe", "completed-session-evidence", {
                "project": str(self.project), "state_dir": str(self.project / ".moru"),
                "legacy_key": evidence_binding_key(self.project, self.project / ".moru/preflight.json"),
                "runtime": "codex", "session": "fixture",
            })
            request.return_value = {"value": {"claims": self.claims, "matches": []}}
            self.assertEqual([], runtime.completed_session_evidence(self.project, self.identity))

    def test_bad_or_declined_snapshot_replays_prior_discovery(self):
        invalid = [[self.claims[0][0], "../x", "preflight.json"], *self.claims[1:]]
        stale = [[self.claims[0][0], self.claims[0][1], "stale.json"], *self.claims[1:]]
        for reply in (None, {"value": None}, {"value": {"claims": invalid, "matches": [1]}},
                      {"value": {"claims": stale, "matches": [1]}},
                      *({"value": {"claims": self.claims, "matches": indices}}
                        for indices in ([True], [0, 0], [-1], [3], [0, 1]))):
            with self.subTest(reply=reply), patch.object(reads.NativeProbe, "request", return_value=reply), \
                 patch.object(runtime, "_session_runs_in", return_value=[(self.paths[2], {})]) as fallback:
                self.assertEqual([self.paths[2]], runtime.completed_session_evidence(self.project, self.identity))
                fallback.assert_called_once_with(self.project, frozenset({"completed"}), **self.identity)

    def test_worker_and_missing_identity_skip_batch(self):
        with patch.object(reads.NativeProbe, "request") as request, \
             patch.object(runtime, "resolve_runtime_evidence", return_value=self.paths[0]):
            self.assertEqual([], runtime.completed_session_evidence(self.project, {}))
            os.environ[runtime.WORKER_EVIDENCE_ENV] = "worker"
            self.assertEqual([self.paths[0]], runtime.completed_session_evidence(self.project, self.identity))
            request.assert_not_called()

    def test_decline_preserves_latest_state_generation_and_alias_fallback(self):
        runs = []
        for path, (key, run_id, name) in zip(self.paths, self.claims):
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"runtime_session": {"runtime": "cli", "session_id": "fixture"}}))
            runs.append({"state": "completed", "run_id": run_id, "evidence_name": name, "evidence_key": key})
        runs[0]["resume_generation"] = 1
        runs.append({**runs[-1], "state": "running"})
        registry_path(self.project).write_text(json.dumps({"schema_version": 1, "runs": runs}))
        with patch.object(reads.NativeProbe, "request", return_value=None) as request:
            self.assertEqual([self.paths[1]], runtime.completed_session_evidence(self.project, self.identity))
            self.assertEqual("completed-session-evidence", request.call_args_list[0].args[1])

    def test_batch_environment_is_isolated_and_session_matches_are_never_cached(self):
        operation = ("--registry-read-probe", "completed-session-evidence")
        with patch.dict(os.environ, {"UNRELATED_ENV": "fixture"}):
            self.assertNotIn("UNRELATED_ENV", transport._process_environment(*operation))
            self.assertIsNone(transport._read_memo_key(*operation, self.identity))


class NativeRegistryReadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="native-registry-read-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.entry, self.project = prepare(self.base)
        self.env = environment(self.base)
        self.empty = self.base / "empty"
        self.empty.mkdir()
        self.path = registry_path(self.project)
        self.locks = [self.path.parent / name for name in (".state.lock.lock", ".run-registry.json.lock")]
        for lock in self.locks:
            lock.touch()
        self.evidence = self.project / ".moru/runs" / ("a" * 32) / "preflight.json"
        self.key = evidence_binding_key(self.project, self.evidence)
        self.legacy_key = evidence_binding_key(self.project, self.path.parent / "preflight.json")

    def write(self, rows):
        self.path.write_text(json.dumps({"schema_version": 1, "runs": rows}, ensure_ascii=False))

    def payload(self, **fields):
        return {"state_dir": str(self.path.parent), "legacy_key": self.legacy_key,
                "states": sorted(legacy.ACTIVE_RUN_STATES), "evidence_key": self.key,
                "evidence_name": "preflight.json", "legacy_default": False, **fields}

    def raw(self, operation, payload=None, **env):
        value = self.payload() if payload is None else payload
        return subprocess.run([str(self.entry.with_name("moru-hook-native")), str(self.entry),
                "--registry-read-probe", operation], input=value if isinstance(value, bytes) else json.dumps(value).encode(),
            env={**self.env, "PATH": str(self.empty), **env}, cwd=self.project, capture_output=True, timeout=4)

    def value(self, operation, **fields):
        done = self.raw(operation, self.payload(**fields))
        self.assertEqual((0, b""), (done.returncode, done.stderr), done)
        return json.loads(done.stdout)["result"]["value"]

    def test_all_reads_match_order_latest_state_and_legacy_semantics_without_writes(self):
        self.write([{"run_id": "old", "state": "running", "evidence_key": self.key},
                    {"run_id": "other", "state": "paused", "evidence_key": "other", "resume_generation": None},
                    {"run_id": "new", "state": "completed", "evidence_key": self.key},
                    {"run_id": "legacy", "state": "resuming", "evidence_name": "preflight.json"},
                    {"run_id": "ignored", "state": "running", "evidence_name": "other.json"}])
        before = {p.name: p.read_bytes() for p in self.path.parent.iterdir()}
        self.assertEqual(legacy.active_runs(self.project), self.value("active"))
        self.assertEqual(list(legacy.active_run_bindings(self.project).items()),
                         [tuple(row) for row in self.value("bindings")])
        self.assertEqual("new", self.value("latest"))
        self.assertEqual("legacy", self.value("latest", evidence_key=self.legacy_key, legacy_default=True))
        for state in ("claiming", "cancelled", "failed"):
            rows = json.loads(self.path.read_text())["runs"]
            rows.append({"run_id": state, "state": state, "evidence_key": "other"})
            self.write(rows)
            self.assertNotIn("other", dict(self.value("bindings")))
        self.write(json.loads(before["run-registry.json"])["runs"])
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.path.parent.iterdir()})

    def test_empty_null_and_large_unfinished_histories_are_successes(self):
        self.write([])
        self.assertEqual([], self.value("active"))
        self.assertEqual([], self.value("bindings"))
        self.assertIsNone(self.value("latest"))
        rows = [{"run_id": str(i), "state": "running", "evidence_key": str(i)} for i in range(257)]
        self.write(rows)
        self.assertEqual(257, len(self.value("active")))
        self.assertEqual(257, len(self.value("bindings")))
        self.assertIsNone(self.value("latest"))

    def test_completed_binding_uses_the_latest_exact_key_and_existing_locks(self):
        legacy_evidence = self.path.parent / "preflight.json"
        foreign = self.evidence.with_name("other.json")
        rows = [{"run_id": "old", "state": "completed", "evidence_key": self.key},
                {"run_id": "legacy", "state": "completed", "evidence_name": "preflight.json"},
                {"run_id": "unrelated", "state": "completed", "evidence_key": "unrelated"}]
        for latest in (None, "running", "cancelled", "failed", "claiming", "completed"):
            with self.subTest(latest=latest):
                self.write(rows + ([{"run_id": "new", "state": latest, "evidence_key": self.key}] if latest else []))
                expected = legacy.active_run_bindings(self.project, frozenset({"completed"}))
                self.assertEqual(latest in (None, "completed"), self.value("completed-binding"))
                self.assertTrue(self.value("completed-binding", evidence_key=self.legacy_key))
                with patch.dict(os.environ, self.env, clear=True), patch.object(
                        legacy, "active_run_bindings", side_effect=AssertionError("Python fallback")):
                    for evidence in (self.evidence, legacy_evidence, foreign):
                        self.assertEqual(evidence_binding_key(self.project, evidence) in expected,
                                         reads.completed_evidence_binding(self.project, evidence))
        with self.locks[1].open("rb") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            done = self.raw("completed-binding")
            self.assertEqual((125, b"", b""), (done.returncode, done.stdout, done.stderr))
        self.write(rows + [{"run_id": "other-profile", "state": "completed", "evidence_key": self.key,
                            "opaque_counter": 2**100}])
        self.assertEqual(125, self.raw("completed-binding").returncode)
        with patch.dict(os.environ, self.env, clear=True):
            self.assertTrue(reads.completed_evidence_binding(self.project, self.evidence))
        with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            self.assertTrue(reads.completed_evidence_binding(self.project, self.evidence))

    def test_settlement_requires_native_completed_binding_before_observation(self):
        self.evidence.parent.mkdir(parents=True)
        self.evidence.write_bytes(b"bound preflight")
        receipt = self.evidence.with_name("pending-publication.json")
        checkpoint = "publication.commit"
        receipt.write_text(json.dumps({
            "schema_version": 2, "run_id": self.evidence.parent.name,
            "evidence_sha256": hashlib.sha256(self.evidence.read_bytes()).hexdigest(),
            "base_head": "a" * 40, "local_delivery": {},
            "items": [{"checkpoint": checkpoint, "state": "pending"}],
        }))
        before = receipt.read_bytes()
        rows = [{"run_id": "older", "state": "completed", "evidence_key": self.key}]
        self.write(rows + [{"run_id": "newer", "state": "running", "evidence_key": self.key}])
        with patch.dict(os.environ, self.env, clear=True), patch.object(
                legacy, "active_run_bindings", side_effect=AssertionError("Python fallback")
        ), patch.object(publication, "_observe", return_value=("verified " + "b" * 40, "")) as observe:
            self.assertIn("requires a completed bound run", publication.settle(self.project, self.evidence, checkpoint))
            observe.assert_not_called()
            self.assertEqual(before, receipt.read_bytes())
            self.write(rows + [{"run_id": "newer", "state": "completed", "evidence_key": self.key}])
            self.assertEqual("", publication.settle(self.project, self.evidence, checkpoint))
            observe.assert_called_once()
        self.assertEqual("observed", json.loads(receipt.read_bytes())["items"][0]["state"])

    def test_native_local_settlement_proves_git_then_prepares_only_the_pending_item(self):
        def git(*args):
            return subprocess.run(["git", "-C", str(self.project), *args], check=True,
                                  capture_output=True, text=True, env=self.env, timeout=5).stdout

        def commit(message):
            git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit", "-m", message)
            return git("rev-parse", "HEAD").strip()

        source = self.project / "source.txt"
        source.write_text("before\n")
        git("add", "source.txt")
        base = commit("base")
        git("branch", "delivery", base)
        source.write_text("after\n")
        git("add", "source.txt")
        reviewed = commit("reviewed")
        self.evidence.parent.mkdir(parents=True)
        self.evidence.write_text(json.dumps({"route": {"request_classification": {
            "intent_envelope": {"authority": "envelope", "schema_valid": True,
                                "failures": [], "effective_effect": "git_write"},
        }}}))
        receipt = self.evidence.with_name("pending-publication.json")
        checkpoint = "publication.integrate/delivery"
        receipt.write_text(json.dumps({
            "schema_version": 2, "run_id": self.evidence.parent.name,
            "evidence_sha256": hashlib.sha256(self.evidence.read_bytes()).hexdigest(),
            "base_head": base, "source_branch": "main", "local_delivery": {
                "project": str(self.project), "common": str(self.project / ".git"),
                "staged_sha256": LocalDeliveryProof._identity(git("ls-tree", "-r", "-z", reviewed)),
                "commit_declared": True, "targets": {"delivery": base},
            },
            "items": [{"checkpoint": checkpoint, "state": "observed", "observation": "historical"},
                      {"checkpoint": checkpoint, "state": "pending"}, {"checkpoint": "publication.push", "state": "pending"}],
            "opaque": "한글",
        }))
        before = receipt.read_bytes()
        rows = [{"run_id": "completed", "state": "completed", "evidence_key": self.key}]
        self.write(rows + [{"run_id": "newer", "state": "running", "evidence_key": self.key}])
        (self.empty / "git").symlink_to(shutil.which("git"))

        def launcher(name=checkpoint, backend="auto", *, options=None):
            if options is None:
                options = ["--checkpoint", name, "--project", str(self.project),
                           "--evidence", str(self.evidence.relative_to(self.project))]
            done = subprocess.run([str(self.entry), "pending-publication", "settle",
                *options],
                env={**self.env, "PATH": str(self.empty), "MORU_LAUNCHER_BACKEND": backend},
                cwd=self.project, capture_output=True, timeout=15)
            return done.returncode, done.stdout, done.stderr

        self.assertEqual((2, b"FAIL publication settle: publication settlement requires an exact completed run for this project\n", b""),
                         launcher())
        self.assertEqual(before, receipt.read_bytes())
        self.assertEqual(127, launcher("publication.push")[0])
        self.assertEqual(127, launcher(backend="python")[0])
        expanded = ["--c=publication.push", "--project", "/unused", "--proj=", "--obs=unreadable=path",
                    "--e=" + str(self.evidence.relative_to(self.project)), "--checkpoint=" + checkpoint]
        self.assertEqual(launcher(), launcher(options=expanded))
        for invalid in (["--unknown=x"], ["--checkpoint"], ["--help"], ["--"]):
            self.assertEqual(127, launcher(options=expanded + invalid)[0])
        self.assertEqual(before, receipt.read_bytes())
        with patch.dict(os.environ, self.env, clear=True), patch.object(
                reads, "completed_evidence_binding", side_effect=AssertionError("separate binding fallback")
        ), patch.object(publication, "_observed_record", side_effect=AssertionError("separate transition fallback")):
            self.assertIn("requires a completed bound run", publication.settle(self.project, self.evidence, checkpoint))
            self.assertEqual(before, receipt.read_bytes())
            self.write(rows)
            self.assertIn("target branch does not contain the reviewed commit",
                          publication.settle(self.project, self.evidence, checkpoint))
            self.assertEqual((2, b"FAIL publication settle: target branch does not contain the reviewed commit\n", b""),
                             launcher())
            self.assertEqual(before, receipt.read_bytes())
            git("branch", "-f", "delivery", reviewed)
            record = json.loads(before)
            prepared = publication._prepare_local_settlement(self.project, self.evidence, record, checkpoint)
            self.assertIsNotNone(prepared)
            self.assertEqual(before, receipt.read_bytes())
            self.assertEqual((0, b"publication observation recorded\n", b""), launcher(options=expanded))
            written = receipt.read_bytes()
            self.assertEqual((2, b"FAIL publication settle: that checkpoint is not pending\n", b""), launcher())
            self.assertEqual(written, receipt.read_bytes())
            self.assertEqual(0o600, receipt.stat().st_mode & 0o777)
            receipt.write_bytes(before)
            self.assertEqual("", publication.settle(self.project, self.evidence, checkpoint))
            self.assertEqual("that checkpoint is not pending", publication.settle(self.project, self.evidence, checkpoint))
        updated = json.loads(receipt.read_bytes())
        self.assertEqual("한글", updated["opaque"])
        self.assertEqual(reviewed, updated["local_delivery"]["reviewed_commit"])
        self.assertEqual("historical", updated["items"][0]["observation"])
        self.assertEqual(f"target delivery contains reviewed commit {reviewed}", updated["items"][1]["observation"])
        self.assertRegex(updated["items"][1]["observed_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{6})?\+00:00$")
        self.assertEqual("pending", updated["items"][2]["state"])

    def test_adapter_uses_native_and_python_rollback_keeps_canonical_results(self):
        self.write([{"run_id": "한글", "state": "running", "evidence_key": self.key}])
        expected = [legacy.active_runs(self.project), legacy.active_run_bindings(self.project),
                    legacy.latest_run_id(self.project, self.evidence)]
        with patch.dict(os.environ, self.env, clear=True):
            with patch.multiple(legacy, active_runs=unittest.mock.DEFAULT,
                                active_run_bindings=unittest.mock.DEFAULT, latest_run_id=unittest.mock.DEFAULT) as mocks:
                for mock in mocks.values(): mock.side_effect = AssertionError("unexpected Python fallback")
                self.assertEqual(expected, [reads.active_runs(self.project), reads.active_run_bindings(self.project),
                                            reads.latest_run_id(self.project, self.evidence)])
            with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
                self.assertEqual(expected, [reads.active_runs(self.project), reads.active_run_bindings(self.project),
                                            reads.latest_run_id(self.project, self.evidence)])
        self.assertIs(reads.ACTIVE_RUN_STATES, legacy.ACTIVE_RUN_STATES)
        self.assertEqual(legacy.evidence_binding_key(self.project, self.evidence), self.key)

    def test_registered_evidence_discovery_requires_all_keys_and_readable_checkout_paths(self):
        paths = [self.evidence.parent.parent / (letter * 32) / name
                 for letter, name in (("b", "직접.json"), ("a", "preflight.json"))]
        identities = [{"runtime": "antigravity", "session_id": "other"},
                      {"runtime": "antigravity", "session_id": "current"}]
        bindings = {}
        for path, identity in zip(paths, identities):
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"runtime_session": identity}), encoding="utf-8")
            key = evidence_binding_key(self.project, path)
            bindings[key] = {"run_id": path.parent.name, "state": "running",
                             "evidence_name": path.name, "evidence_key": key}
        self.write(list(bindings.values()))
        expected = tuple(sorted(paths))
        with patch.dict(os.environ, {**self.env, "PATH": str(self.empty)}, clear=True):
            self.assertEqual(expected, runtime._registered_evidence_candidates(self.project, bindings))
            self.assertEqual(expected, reads.registered_evidence_candidates(self.project, bindings))
            with patch.object(runtime, "_registered_evidence_candidates", side_effect=AssertionError("Python discovery")):
                self.assertEqual(paths[1], runtime.resolve_runtime_evidence(self.project, identities[1]))

            first_key = next(iter(bindings))
            stale = {**bindings, first_key: {**bindings[first_key], "evidence_name": "elsewhere.json"}}
            paths[0].with_name("elsewhere.json").write_text("{}", encoding="utf-8")
            self.assertIsNone(reads.registered_evidence_candidates(self.project, stale))

            git_marker = paths[1].parent / ".git"
            git_marker.symlink_to(self.base / "missing")
            self.assertIsNone(reads.registered_evidence_candidates(self.project, bindings))
            self.assertIsNone(runtime.resolve_runtime_evidence(self.project, identities[1]))
            git_marker.unlink()

            paths[1].parent.chmod(0o111)
            try:
                if not os.access(paths[1].parent, os.R_OK):
                    self.assertTrue(paths[1].is_file())
                    self.assertIsNone(reads.registered_evidence_candidates(self.project, bindings))
                    self.assertIsNone(runtime.resolve_runtime_evidence(self.project, identities[1]))
            finally:
                paths[1].parent.chmod(0o755)

            target = self.base / "outside.json"
            paths[1].rename(target)
            paths[1].symlink_to(target)
            self.assertIsNone(reads.registered_evidence_candidates(self.project, bindings))

    def test_agy_injects_documents_only_for_the_registered_session(self):
        fixture = agy_fixtures.AgyHookTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        evidence = fixture.evidence
        manifest = json.loads(evidence.read_bytes())
        manifest["runtime_session"] = {"runtime": "antigravity", "session_id": "registered"}
        evidence.write_text(json.dumps(manifest), encoding="utf-8")
        registry_path(fixture.project).write_text(json.dumps({"schema_version": 1, "runs": [{
            "run_id": evidence.parent.name, "state": "running", "evidence_name": evidence.name,
            "evidence_key": evidence_binding_key(fixture.project, evidence),
        }]}), encoding="utf-8")
        for lock in self.locks:
            (fixture.project / ".moru" / lock.name).touch()
        request = {"workspacePaths": [str(fixture.project)], "transcriptPath": str(fixture.transcript)}
        with patch.dict(os.environ, {**self.env, "PATH": str(self.empty)}, clear=True), patch.object(
                runtime, "_compatible_session_matches", side_effect=AssertionError("Python session matching")):
            self.assertEqual({}, agy.respond({**request, "conversationId": "another"}))
            self.assertFalse(evidence.with_name("required-docs-delivered.json").exists())
            answer = agy.respond({**request, "conversationId": "registered"})
            self.assertIn("Keep state immutable.", fixture._text(answer))
            self.assertEqual({}, agy.respond({**request, "conversationId": "registered"}))

    def test_native_evidence_session_matches_python_generation_semantics(self):
        self.evidence.parent.mkdir(parents=True)
        base_run = {"run_id": self.evidence.parent.name, "evidence_key": self.key,
                    "evidence_name": self.evidence.name, "state": "running"}
        bound = {"runtime": "　AGY ", "session_id": "한글"}
        cases = (
            ("antigravity", bound, 0, True),
            ("agy", {**bound, "resume_generation": None}, 0, False),
            ("agy", {**bound, "resume_generation": True}, 1, True),
            ("agy", {**bound, "resume_generation": True}, 0, False),
            ("antigravity", {**bound, "runtime": " CLI "}, 0, True),
            ("cli", {**bound, "runtime": "codex"}, 0, True),
            ("antigravity", {**bound, "session_id": "foreign"}, 0, False),
            ("antigravity", {**bound, "session_id": "한글 "}, 0, False),
            ("codex", bound, 0, False),
        )
        with patch.dict(os.environ, {**self.env, "PATH": str(self.empty)}, clear=True):
            for name, stamp, generation, expected in cases:
                with self.subTest(runtime=name, stamp=stamp, generation=generation):
                    self.evidence.write_text(json.dumps({"runtime_session": stamp}), encoding="utf-8")
                    run = {**base_run, "resume_generation": generation}
                    self.write([run])
                    identity = {"runtime": name, "session_id": "한글"}
                    self.assertEqual(expected, runtime._session_binding_matches(self.evidence, run, **identity))
                    with patch.object(runtime, "_compatible_session_matches",
                                      side_effect=AssertionError("unexpected Python fallback")):
                        self.assertEqual(self.evidence if expected else None,
                                         runtime.resolve_runtime_evidence(self.project, identity))

            identity = {"runtime": "agy", "session_id": "한글"}
            for generation, stamp in ((1, 1.0), (10**25, 10**25), ("1", 1)):
                with self.subTest(generation=generation, stamp=stamp):
                    run = {**base_run, "resume_generation": generation}
                    self.write([run])
                    self.evidence.write_text(json.dumps({"runtime_session": {
                        **bound, "resume_generation": stamp,
                    }}), encoding="utf-8")
                    self.assertIsNone(reads.registered_session_matches(self.project, {self.key: run}, **identity))
                    self.assertEqual(self.evidence, runtime.resolve_runtime_evidence(self.project, identity))

    def test_completed_batch_respects_latest_state_generation_and_all_session_matches(self):
        identity = {"runtime": "agy", "session_id": "session"}
        paths, runs = [], []
        for char in ("c", "a", "b", "d"):
            path = self.evidence.parent.parent / (char * 32) / self.evidence.name
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"runtime_session": identity}))
            paths.append(path)
            runs.append({"state": "completed", "evidence_name": path.name, "run_id": path.parent.name,
                         "evidence_key": evidence_binding_key(self.project, path), "resume_generation": int(char == "b")})
        self.write([*runs, {**runs[-1], "state": "running"}])
        with patch.dict(os.environ, self.env, clear=True), \
             patch.object(runtime, "_session_runs_in", side_effect=AssertionError("Python discovery")):
            self.assertEqual([paths[1], paths[0]], runtime.completed_session_evidence(self.project, identity))
            paths[1].write_text(json.dumps({"runtime_session": {**identity, "session_id": "new"}}))
            self.assertEqual([paths[0]], runtime.completed_session_evidence(self.project, identity))

    def test_native_evidence_session_keeps_ambiguity_and_owner_selection(self):
        identity = {"runtime": "agy", "session_id": "current"}
        owner = {"pid": 42, "started_at": "fixture"}
        other = self.evidence.parent.parent / ("b" * 32) / self.evidence.name
        runs = []
        for path, claim_owner in ((other, {"pid": 43, "started_at": "fixture"}), (self.evidence, owner)):
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"runtime_session": identity}), encoding="utf-8")
            runs.append({"run_id": path.parent.name, "evidence_name": path.name,
                         "evidence_key": evidence_binding_key(self.project, path),
                         "state": "running", "owner": claim_owner})
        self.write(runs)
        with patch.dict(os.environ, {**self.env, "PATH": str(self.empty)}, clear=True), patch.object(
                runtime, "_compatible_session_matches", side_effect=AssertionError("Python session matching")):
            with patch.object(runtime, "process_owner", return_value=None):
                self.assertIsNone(runtime.resolve_runtime_evidence(self.project, identity))
            with patch.object(runtime, "process_owner", return_value=owner):
                self.assertEqual(self.evidence, runtime.resolve_runtime_evidence(self.project, identity))
                self.write([{**run, "owner": owner} for run in runs])
                self.assertIsNone(runtime.resolve_runtime_evidence(self.project, identity))

    def test_missing_busy_symlink_and_special_locks_decline_without_initializing(self):
        self.write([])
        for lock in self.locks:
            with lock.open("a+b") as file:
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(125, self.raw("active").returncode)
            lock.unlink()
            self.assertEqual(125, self.raw("active").returncode)
            self.assertFalse(lock.exists())
            target = self.base / (lock.name + "-target")
            target.touch()
            lock.symlink_to(target)
            self.assertEqual(125, self.raw("active").returncode)
            lock.unlink()
            os.mkfifo(lock)
            self.assertEqual(125, self.raw("active").returncode)
            lock.unlink()
            lock.touch()

    def test_unsafe_state_and_unsupported_rows_keep_exact_legacy_fallback(self):
        for rows in ([{"state": "running", "evidence_key": 42}],
                     [{"state": "running", "counter": 10 ** 100}],
                     [{"state": "running", "counter": 1.5}], [None]):
            self.write(rows)
            self.assertEqual(125, self.raw("active").returncode)
        self.write([{"state": "running", "counter": 10 ** 100}])
        with patch.dict(os.environ, self.env, clear=True):
            self.assertEqual(legacy.active_runs(self.project), reads.active_runs(self.project))
        for raw in (b"{broken", b"[]", b'{"schema_version":2,"runs":[]}', b" " * (1024 * 1024 + 1)):
            self.path.write_bytes(raw)
            self.assertEqual(125, self.raw("active").returncode)
        self.path.unlink()
        target = self.base / "registry-target"
        target.write_text('{"schema_version":1,"runs":[]}')
        self.path.symlink_to(target)
        self.assertEqual(125, self.raw("active").returncode)
        self.path.unlink()
        os.mkfifo(self.path)
        self.assertEqual(125, self.raw("active").returncode)
        self.path.unlink()
        self.assertEqual(125, self.raw("active").returncode)
        self.assertFalse(self.path.exists())
        state_link = self.base / "state-link"
        state_link.symlink_to(self.path.parent, target_is_directory=True)
        self.assertEqual(125, self.raw("active", self.payload(state_dir=str(state_link))).returncode)

    def test_protocol_and_environment_declines_are_silent_even_with_softfail(self):
        self.write([])
        for op, payload in (("unknown", self.payload()), ("active", b"{broken"),
                            ("active", b" " * (1024 * 1024 + 1)),
                            ("active", self.payload(states=[1]))):
            done = self.raw(op, payload, MORU_HOOK_SOFT_FAIL="1")
            self.assertEqual((125, b"", b""), (done.returncode, done.stdout, done.stderr))
        self.assertEqual(125, self.raw("active", PYTHONVERBOSE="1").returncode)

    def test_session_import_and_prepared_read_do_not_load_transaction_owners(self):
        self.write([])
        code = ("import sys; sys.path.insert(0,sys.argv[1]); from pathlib import Path; import agent_runtime_session; "
                "from agent_registry_read import active_runs; assert active_runs(Path(sys.argv[2])) == []; "
                "assert 'agent_run_registry' not in sys.modules; assert 'agent_ipc' not in sys.modules")
        done = subprocess.run([sys.executable, "-B", "-c", code, str(PROJECT / "scripts"), str(self.project)],
            env=self.env, capture_output=True, timeout=6)
        self.assertEqual((0, b"", b""), (done.returncode, done.stdout, done.stderr))


if __name__ == "__main__":
    unittest.main()
