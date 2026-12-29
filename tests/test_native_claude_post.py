"""Synthetic auto-launcher parity, including refusal before any observation."""
from __future__ import annotations

import fcntl
import json
import os
import random
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agent_state_read import evidence_binding_key
from native_launcher_support import NATIVE
from native_pretool_support import encode, environment, prepare, request, result
from support.stable_launcher import _launcher_script_text


class NativeClaudePostTests(unittest.TestCase):
    def setUp(self):
        target = os.environ.get("CARGO_TARGET_DIR")
        binary = Path(target) / "debug/moru-native-launcher" if target else NATIVE
        if target and not binary.is_file():
            binary = Path(target) / "release/moru-native-launcher"
        if not target and not binary.is_file():
            self.skipTest("native launcher unavailable")
        self.assertTrue(binary.is_file())
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.entry, self.project = prepare(self.base)
        if target:
            self.entry.write_text(_launcher_script_text(native=True))
            self.entry.with_name("moru-hook-native").unlink(missing_ok=True)
            self.entry.with_name("moru-hook-native").symlink_to(binary.resolve())
        self.state = self.project / ".moru"
        self.registry = self.state / "run-registry.json"
        self.calls = self.base / "calls"
        stub = self.base / "python3"
        stub.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >> "$CALLS"\n/bin/cat\nexit 91\n')
        stub.chmod(0o755)
        self.env = environment(self.base)
        self.trap = {"PATH": str(self.base), "CALLS": str(self.calls)}
        self.payload = request(self.project, hook_event_name="PostToolUse")
        self.locks = [self.state / name for name in (".state.lock.lock", ".run-registry.json.lock")]
        for lock in self.locks:
            lock.touch()
        self.claim = self.bind("a")
        self.observed = self.state / "runs" / self.claim["run_id"] / "observed-tests.json"
        self.register(self.claim)

    def bind(self, letter):
        run_id = letter * 32
        path = self.state / "runs" / run_id / "preflight.json"
        path.parent.mkdir(parents=True)
        identity = {"runtime": "claude", "session_id": self.payload["session_id"], "resume_generation": 2}
        path.write_text(json.dumps({"runtime_session": identity}))
        return {"run_id": run_id, "evidence_name": path.name, "state": "running",
                "resume_generation": 2, "evidence_key": evidence_binding_key(self.project, path)}

    def register(self, *claims):
        self.registry.write_text(json.dumps({"schema_version": 1, "runs": claims}))

    def invoke(self, payload, *args, backend="auto", **extra):
        return result(subprocess.run(
            [str(self.entry), "claude-continuation-hook", *args], cwd=self.project,
            input=encode(payload), capture_output=True, timeout=15,
            env={**self.env, "MORU_LAUNCHER_BACKEND": backend, **extra},
        ))

    def snapshot(self):
        return {str(p.relative_to(self.state)): (p.stat().st_mode, p.read_bytes())
                for p in self.state.rglob("*") if p.is_file()}

    def replay(self, raw, *args, **extra):
        before = self.snapshot()
        self.calls.write_bytes(b"")
        self.assertEqual((91, encode(raw), b""), self.invoke(raw, *args, **self.trap, **extra))
        self.assertEqual([str(self.entry), "claude-continuation-hook", *args],
                         self.calls.read_text().splitlines())
        self.assertEqual(before, self.snapshot())

    def parity(self, raw, *args, initial=None, native=True):
        outcomes = []
        for backend in ("python", "auto"):
            if initial is None:
                self.observed.unlink(missing_ok=True)
            else:
                self.observed.write_bytes(initial)
                self.observed.chmod(0o644)
            trap = self.trap if native and backend == "auto" else {}
            self.calls.write_bytes(b"")
            response = self.invoke(raw, *args, backend=backend, **trap)
            self.assertEqual(b"", self.calls.read_bytes())
            outcomes.append((response, self.snapshot()))
        self.assertEqual(*outcomes)
        self.assertEqual((0, b"", b""), outcomes[0][0])

    def test_active_first_observation_and_failed_tool_preserve_exact_state(self):
        self.parity(self.payload)
        self.assertEqual(0o600, self.observed.stat().st_mode & 0o777)
        self.assertEqual([], json.loads(self.observed.read_bytes())["entries"])
        rows = [{"exit_code": i, "command": "검사 😀", "is_test_command": True} for i in range(35)]
        rows.append({"is_test_command": False})
        initial = json.dumps({"entries": rows, "schema_version": 2}, ensure_ascii=False).encode()
        nested = self.project / "nested"
        nested.mkdir()
        (nested / "AGENTS.md").write_text("moru")
        self.parity(request(nested, "rg 'fixture' src", hook_event_name="PostToolUseFailure",
                            error="Exit code 1"), initial=initial)
        self.assertEqual(rows[3:-1], json.loads(self.observed.read_bytes())["entries"])
        with self.observed.open("rb") as old:
            self.assertEqual((0, b"", b""), self.invoke(self.payload, **self.trap))
            self.assertNotEqual(os.fstat(old.fileno()).st_ino, self.observed.stat().st_ino)
            self.assertEqual(old.read(), self.observed.read_bytes())

    def test_terminal_binding_suppresses_active_and_read_events_do_nothing(self):
        self.register(self.claim, dict(self.claim, state="completed"))
        self.parity(self.payload)
        self.assertFalse(self.observed.exists())
        for name in ("Read", "Grep", "Glob"):
            self.parity(dict(self.payload, tool_name=name))
        self.parity({"hook_event_name": "SessionStart", "source": "compact"}, "session-start")

    def test_compound_non_tests_preserve_history_and_never_record_a_pass(self):
        history = [{"command": "pytest", "exit_code": 2, "is_test_command": True}]
        initial = json.dumps({"schema_version": 2, "entries": history}).encode()
        for command in ("cd src && rg name | sort", "git -C src status --short 2>&1",
                        "python3 - <<'PY'\nprint('한글')\nPY", "mkdir -p tmp; touch tmp/a"):
            for event in ("PostToolUse", "PostToolUseFailure"):
                with self.subTest(command=command, event=event):
                    payload = request(self.project, command, hook_event_name=event,
                                      tool_response={"interrupted": True}, error="Exit code 1")
                    self.parity(payload, initial=initial)
                    self.assertEqual(history, json.loads(self.observed.read_bytes())["entries"])
        self.register(dict(self.claim, state="completed"))
        self.parity(payload)
        self.assertFalse(self.observed.exists())

    def test_possible_test_in_any_segment_replays_even_on_interrupt(self):
        import agent_observed_tests as policy

        commands = [*sorted(policy._DIRECT_RUNNERS),
                    *(f"{name} {sub}" for name, subs in policy._SUBCOMMAND_RUNNERS.items()
                      for sub in sorted(subs)),
                    *(f"{name} run test:unit" for name in sorted(policy._PKG_MANAGERS)),
                    *(f"python3 -m {mod}" for mod in sorted(policy._PYTHON_MOD_RUNNERS)),
                    "python3 -m ruff check", "python3 scripts/workflow.py validate",
                    "./gradlew :app:test", "node --test", "git diff '--check'",
                    r"py'te's\t", "env timeout 3 /bin/PYTEST | cat", "pytest || true"]
        for cmd in commands:
            with self.subTest(command=cmd):
                self.replay(request(self.project, "pwd && " + cmd,
                                    hook_event_name="PostToolUse", is_interrupt=True))

    def test_long_failure_text_does_not_discard_history_or_create_a_pass(self):
        history = [{"command": "pytest", "exit_code": 7, "is_test_command": True}]
        initial = json.dumps({"schema_version": 2, "entries": history}).encode()
        payload = request(self.project, "cd src && rg name | sort",
                          hook_event_name="PostToolUseFailure", tool_response={"exit_code": 0})
        for error in ("Exit code 1\n" + "실패 １２３\n" * 512, "Exit code " + "９" * 640):
            with self.subTest(length=len(error)):
                self.parity(dict(payload, error=error), initial=initial)
                self.assertEqual(history, json.loads(self.observed.read_bytes())["entries"])
        for error in ("Exit code " + "7" * 641, "EXIT CODE " + "９٣" * 321, 1):
            self.replay(dict(payload, error=error))
        self.register(dict(self.claim, state="completed"))
        self.parity(dict(payload, error="x" * 4096))
        self.assertFalse(self.observed.exists())

    def test_failed_and_interrupted_tests_replay_once_and_stay_failed(self):
        payload = request(self.project, "cd src && pytest", hook_event_name="PostToolUseFailure",
                          error="Exit code 7\n" + "x" * 4096, tool_response={"exit_code": 0})
        for fields, expected in (({}, 7), ({"is_interrupt": True}, 130),
                                 ({"error": "Exit code 0"}, 1),
                                 ({"hook_event_name": "PostToolUse",
                                   "tool_response": {"interrupted": True}}, 130)):
            with self.subTest(fields=fields):
                raw = b" \t" + encode(dict(payload, **fields)) + b"\r\n"
                self.replay(raw)
                self.assertEqual((0, b"", b""), self.invoke(raw))
                entry = json.loads(self.observed.read_bytes())["entries"][-1]
                self.assertTrue(entry["is_test_command"])
                self.assertEqual(expected, entry["exit_code"])

    def test_denied_artifact_does_not_replace_state(self):
        for text in ("project_local_never_sync", ".moru/runs/" + "b" * 32 + "/continuation.json"):
            initial = json.dumps({"schema_version": 2, "entries": [
                {"is_test_command": True, "command": text}]}).encode()
            self.observed.write_bytes(initial)
            self.replay(self.payload)
            self.parity(self.payload, initial=initial, native=False)
            self.assertEqual(initial, self.observed.read_bytes())

    def test_malformed_wrong_event_and_oversized_inputs_replay(self):
        raw = encode(self.payload)
        for data in [b"[]", raw[:-1], raw + b"\xff", raw.ljust(131073),
                     raw[:-1] + b',"tool_name":"Write"}',
                     raw[:-1] + b',"hook_event_name":"PreToolUse"}']:
            self.replay(data)
            self.parity(data, native=False)
        self.replay(self.payload, "session-start")
        self.replay({"hook_event_name": "SessionStart", "source": "resume"}, "session-start")

    def test_checks_edits_and_worker_scope_are_never_silenced(self):
        for command in ("git diff --check", "ls && pytest", "env cargo test", "python3 -m unittest"):
            self.replay(dict(self.payload, tool_input={"command": command}))
        for name in ("Write", "Edit", "NotebookEdit", "MultiEdit"):
            self.replay(dict(self.payload, tool_name=name, tool_use_id="synthetic",
                             tool_input={"file_path": "module.py"}))
        self.replay(dict(self.payload, tool_input={"command": "pwd", "file_path": "elsewhere"}))
        for key in ("MORU_WORKER_EVIDENCE", "MORU_SUB_RUN_EVIDENCE"):
            self.replay(self.payload, **{key: str(self.base / "unknown")})

    def test_stale_foreign_and_duplicate_claims_cannot_record(self):
        self.register(dict(self.claim, resume_generation=3))
        self.parity(self.payload)
        self.register(self.claim)
        self.parity(dict(self.payload, session_id="other"))
        self.assertFalse(self.observed.exists())
        evidence = self.observed.with_name("preflight.json")
        original = evidence.read_bytes()
        for broken in (b"{", original.replace(b'"claude"', b"7")):
            evidence.write_bytes(broken)
            self.replay(self.payload)
        evidence.write_bytes(original)
        self.register(self.claim, self.bind("b"))
        self.replay(self.payload)
        self.assertFalse(self.observed.exists())

    def test_mismatched_source_root_replays_before_observation(self):
        for name in ("Read", "Bash", "Edit", "Write"):
            raw = b" \n" + encode(dict(self.payload, tool_name=name)) + b"\t"
            self.replay(raw, MORU_HOME=str(self.project))
        self.assertFalse(self.observed.exists())

    def test_lock_contention_missing_lock_and_symlinks_defer_before_writing(self):
        for lock in self.locks:
            with lock.open("a+b") as stream:
                fcntl.flock(stream, fcntl.LOCK_EX)
                self.replay(self.payload)
        self.observed.symlink_to(self.registry)
        self.replay(self.payload)
        self.observed.unlink()
        self.locks[0].unlink()
        self.replay(self.payload)
        self.assertFalse(self.locks[0].exists())

    def test_corrupt_history_replays_to_reference_recovery(self):
        self.observed.write_bytes(b"{")
        self.replay(self.payload)
        self.parity(self.payload, initial=b"{", native=False)
        self.assertTrue(json.loads(self.observed.read_bytes())["observer_active"])

    def unbound_inputs(self):
        target = self.project / "module.py"
        target.write_text("value = 1\n")
        for event in ("PostToolUse", "PostToolUseFailure"):
            data = dict(self.payload, hook_event_name=event, session_id="peer",
                        tool_use_id="synthetic", error="Exit code 7")
            for name in ("Write", "Edit"):
                yield dict(data, tool_name=name, tool_input={"file_path": str(target)})
            for command in ("pytest", "npm test", "python3 -m unittest | tail"):
                yield dict(data, tool_input={"command": command})

    def test_unbound_edits_and_runners_preserve_every_run_file(self):
        for file in ("continuation.json", ".mutation-baseline.json", "observed-tests.json"):
            self.observed.with_name(file).write_text('{"pending":"unchanged"}')
        for payload in self.unbound_inputs():
            for rows in ((self.claim,), (dict(self.claim, state="completed"),)):
                self.register(*rows)
                before = self.snapshot()
                expected = self.invoke(payload, backend="python")
                self.assertEqual((0, b"", b""), expected)
                self.assertEqual(before, self.snapshot())
                self.assertEqual(expected, self.invoke(payload, **self.trap))
                self.assertEqual(before, self.snapshot())
                self.assertFalse(self.calls.exists())

    def test_local_or_uncertain_observations_replay_once(self):
        other = self.bind("b")
        evidence = self.observed.with_name("preflight.json")
        original = evidence.read_bytes()
        for payload in list(self.unbound_inputs())[:3]:
            for state in ("running", "resuming", "paused"):
                self.register(self.claim, dict(other, state=state))
                self.replay(dict(payload, session_id=self.payload["session_id"]))
            for change in (dict(state="claiming"), dict(state="unknown"),
                           dict(evidence_key="a" * 64), dict(resume_generation=3)):
                self.register(dict(self.claim, **change))
                self.replay(payload)
            self.register(self.claim)
            for key in ("MORU_WORKER_EVIDENCE", "MORU_SUB_RUN_EVIDENCE", "PYTHONWARNINGS"):
                self.replay(payload, **{key: "default"})
            self.replay(payload, MORU_HOME=str(self.project))
            for lock in self.locks:
                with lock.open() as stream:
                    fcntl.flock(stream, fcntl.LOCK_EX)
                    self.replay(payload)
            evidence.write_bytes(b"{")
            self.replay(payload)
            evidence.write_bytes(original)

    def test_indirect_and_ambiguous_edits_never_hide_a_checkpoint(self):
        payload = next(self.unbound_inputs())
        alias = self.project / "link"
        alias.symlink_to(self.project / "module.py")
        nested = self.project / "nested"
        nested.mkdir()
        (nested / ".git").mkdir()
        (nested / "file").touch()
        for path in (alias, nested / "file", self.registry, self.base / "outside", "module.py"):
            self.replay(dict(payload, tool_input={"file_path": str(path)}))
        self.replay(dict(payload, tool_use_id=None))
        self.replay(dict(payload, tool_name="NotebookEdit"))
        self.replay(dict(payload, tool_input=dict(payload["tool_input"], notebook_path="other")))
        marker = self.state / "claude-pretool-gate/peer.edited"
        marker.parent.mkdir()
        marker.touch()
        self.replay(payload)
        for event in ("PostToolUse", "PostToolUseFailure"):
            self.replay(request(self.project, "pytest", session_id="peer", hook_event_name=event))

    def test_bare_compact_start_is_silent_only_after_source_validation(self):
        data = {"hook_event_name": "SessionStart", "source": "compact"}
        self.parity(data)
        self.replay(data, MORU_HOME=str(self.project))
        for source in ("resume", "startup", "fork", None):
            self.replay(dict(data, source=source))

    def test_settled_marker_requires_locked_history_and_direct_target(self):
        marker = self.state / "claude-pretool-gate/peer.edited"
        marker.parent.mkdir()
        marker.touch()
        for payload in list(self.unbound_inputs())[:3]:
            self.register(dict(self.claim, state="completed"))
            before = self.snapshot()
            self.assertEqual((0, b"", b""), self.invoke(payload, backend="python"))
            self.assertEqual(before, self.snapshot())
            self.assertEqual((0, b"", b""), self.invoke(payload, PATH=str(self.base / "empty")))
            self.assertEqual(before, self.snapshot())
            for lock in self.locks:
                with lock.open() as stream:
                    fcntl.flock(stream, fcntl.LOCK_EX)
                    self.replay(payload)
            self.register(self.claim)
            self.replay(payload)
            self.replay(dict(payload, session_id=self.payload["session_id"]))
        self.register(dict(self.claim, state="cancelled"))
        outside = self.base / "outside"
        outside.touch()
        self.replay(dict(next(self.unbound_inputs()), tool_input={"file_path": str(outside)}))

    def test_marked_edit_with_foreign_running_and_failed_bindings(self):
        marker = self.state / "claude-pretool-gate/peer.edited"
        marker.parent.mkdir()
        marker.touch()
        terminal = dict(self.bind("b"), state="completed")
        failed = dict(self.bind("c"), state="failed")
        self.register(terminal, failed, self.claim)
        target = self.project / "한글.py"
        target.write_text("내용")
        for data in self.unbound_inputs():
            if data["tool_name"] == "Bash":
                self.replay(data)
                continue
            data["tool_input"]["file_path"] = str(target)
            before = self.snapshot()
            self.parity(data)
            self.assertEqual(before, self.snapshot())
            for lock in self.locks:
                with lock.open() as stream:
                    fcntl.flock(stream, fcntl.LOCK_EX)
                    self.replay(data)
            for row in (self.claim, failed):
                evidence = self.state / "runs" / row["run_id"] / "preflight.json"
                original = evidence.read_bytes()
                evidence.write_bytes(original.replace(self.payload["session_id"].encode(), b"peer"))
                self.replay(data)
                evidence.write_bytes(original)
            outside = self.base / "outside.py"
            target.rename(outside)
            target.symlink_to(outside)
            self.replay(data)
            target.unlink()
            outside.rename(target)

    def test_seeded_marked_edit_combinations(self):
        rng = random.Random(192024)
        marker = self.state / "claude-pretool-gate/peer.edited"
        marker.parent.mkdir()
        marker.touch()
        terminal = self.bind("b")
        claim = self.state / "claims" / "peer"
        claim.parent.mkdir()
        inputs = [p for p in self.unbound_inputs() if p["tool_name"] != "Bash"]
        for index in range(32):
            data = rng.choice(inputs)
            path = self.project / rng.choice(["module.py", "수정.ts", "hook.py", "settings.ts", "secret.py"])
            path.touch()
            data["tool_input"]["file_path"] = str(path)
            state = rng.choice(["running", "running", "paused"])
            self.register(dict(terminal, state=rng.choice(["completed", "cancelled"])),
                          dict(self.claim, state=state))
            claimed = rng.randrange(4) == 0
            if claimed:
                claim.touch()
            with self.subTest(index=index):
                before = self.snapshot()
                expected = self.invoke(data, backend="python")
                self.assertEqual((0, b"", b""), expected)
                self.assertEqual(before, self.snapshot())
                if claimed or state != "running" or path.name not in ("module.py", "수정.ts"):
                    self.replay(data)
                    self.assertEqual(expected, self.invoke(data))
                else:
                    self.assertEqual(expected, self.invoke(data, **self.trap))
                self.assertEqual(before, self.snapshot())
            claim.unlink(missing_ok=True)

    def test_reader_chain_records_exact_history_and_declines_uncertain_state(self):
        initial = json.dumps({"schema_version": 2, "entries": [
            {"command": "pytest", "is_test_command": True, "exit_code": 7},
            {"is_test_command": False}]}).encode()
        for event in ("PostToolUse", "PostToolUseFailure"):
            for cmd in ("cd src && rg 'pytest' | head", "rg cargo; echo test"):
                payload = request(self.project, cmd, hook_event_name=event)
                self.parity(payload, initial=initial)
                expected = self.snapshot()
                self.observed.write_bytes(initial)
                self.assertEqual((0, b"", b""), self.invoke(payload, PATH=str(self.base / "empty")))
                self.assertEqual(expected, self.snapshot())
        for cmd in ("rg cargo; cargo test", "rg x && env pytest", "echo '&&' pytest",
                    "echo x # comment\npytest", "git diff '--check' | tail"):
            self.replay(dict(payload, tool_input={"command": cmd}))
        self.register(self.claim, self.bind("b"))
        self.replay(payload)
        self.register(self.claim)
        self.observed.with_name("preflight.json").write_bytes(b"{")
        self.replay(payload)

    def test_short_observer_write_never_replays_or_replaces_history(self):
        import resource
        import signal

        def short_write():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (16, 16))

        self.observed.write_bytes(b'{"schema_version":2,"entries":[]}')
        before = self.snapshot()
        payload = request(self.project, "cd src && rg pytest", hook_event_name="PostToolUse")
        done = subprocess.run([self.entry, "claude-continuation-hook"], cwd=self.project,
                              env={**self.env, **self.trap}, input=encode(payload),
                              capture_output=True, timeout=15, preexec_fn=short_write)
        self.assertEqual((0, b"", b""), result(done))
        self.assertFalse(self.calls.exists())
        self.assertEqual(before, self.snapshot())
