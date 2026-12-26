"""Synthetic replay boundaries with a real launcher and registry reader."""
import fcntl
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agent_registry_read import active_run_bindings, callback_bindings
from agent_state_read import evidence_binding_key
from native_pretool_support import PROJECT, environment, encode, request, result
from support.native_source_inputs import pretool_contract
from support.stable_launcher import _launcher_script_text


class CallbackScope(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.project = self.base / "project"
        self.state = self.project / ".moru"
        self.state.mkdir(parents=True)
        self.locks = [self.state / name for name in (".state.lock.lock", ".run-registry.json.lock")]
        for lock in self.locks:
            lock.touch()
        self.registry = self.state / "run-registry.json"
        self.entry = self.base / "home/.moru/bin/moru-hook"
        self.entry.parent.mkdir(parents=True)
        self.entry.write_text(_launcher_script_text(native=True))
        self.entry.chmod(0o700)
        target = Path(os.environ.get("CARGO_TARGET_DIR", PROJECT / ".moru/cargo"))
        default = target / "release/moru-native-launcher"
        if not default.exists():
            default = target / "debug/moru-native-launcher"
        self.binary = Path(os.environ.get("MORU_TEST_NATIVE_LAUNCHER", default)).resolve(strict=True)
        self.pointer = self.entry.parent.parent / "moru-root"
        self.pointer.write_text(str(PROJECT))
        self.log = self.base / "calls"
        native = self.entry.with_name("moru-hook-native")
        native.write_text(
            '#!/bin/sh\ncase "$2" in --*) echo "$3" >> "$HOME/../calls";;\n'
            'checkout-identity) echo "child:$MORU_LAUNCHER_BACKEND" >> "$HOME/../calls"; exit 0;; esac\n'
            'exec ' + shlex.quote(str(self.binary)) + ' "$@"\n')
        native.chmod(0o700)
        self.env = environment(self.base)

    def test_matching_locked_reads_and_no_checkpoint_or_probe_override(self):
        states = frozenset({"running", "paused", "resuming"})
        data = dict(state_dir=str(self.state), states=sorted(states),
                    legacy_key=evidence_binding_key(self.project, self.state / "preflight.json"))
        rows = [dict(run_id="a", evidence_key="old", state="running"),
                dict(run_id="b", evidence_key="key", state="paused", resume_generation=4),
                dict(run_id="c", evidence_name="preflight.json", state="resuming")]
        with patch.dict(os.environ, self.env, clear=True):
            for status in ("completed", "cancelled", "failed", "claiming", "running"):
                runs = rows + [dict(run_id="d", evidence_key="old", state=status)]
                self.registry.write_text(json.dumps(dict(schema_version=1, runs=runs)))
                before = {p.name: p.read_bytes() for p in self.state.iterdir()}
                raw = subprocess.run([self.binary, self.entry, "--registry-read-probe", "bindings"],
                                     env=self.env, cwd=self.project, input=encode(data), capture_output=True)
                self.assertEqual((0, b""), (raw.returncode, raw.stderr))
                with callback_bindings():
                    snapshot = active_run_bindings(self.project, states)
                    self.assertEqual(json.loads(raw.stdout)["result"]["value"],
                                     [[k, v] for k, v in snapshot.items()])
                self.assertEqual(before, {p.name: p.read_bytes() for p in self.state.iterdir()})
            self.assertFalse(self.log.exists())
            # Same process, outside the callback scope. No suppression survives.
            self.assertEqual(snapshot, active_run_bindings(self.project, states))
            self.assertEqual(["bindings"], self.log.read_text().splitlines())

    def test_read_only_lock_keeps_native_reader_eligible(self):
        self.registry.write_text('{"schema_version":1,"runs":[]}')
        with patch.dict(os.environ, self.env, clear=True), callback_bindings(), \
                patch("agent_registry_read.os.access", return_value=False):
            self.assertEqual({}, active_run_bindings(self.project))
        self.assertEqual(["bindings"], self.log.read_text().splitlines())

    def test_contended_local_read_never_bypasses_either_lock(self):
        from agent_state_lock import nonblocking_state_locks

        self.registry.write_text('{"schema_version":1,"runs":[]}')
        with patch.dict(os.environ, self.env, clear=True), callback_bindings(), nonblocking_state_locks():
            for path in self.locks:
                with path.open("rb") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    with self.assertRaises(BlockingIOError):
                        active_run_bindings(self.project)
        self.assertFalse(self.log.exists())

    def test_children_keep_original_backend_and_nonbinding_reads_stay_native(self):
        src = self.base / "source"
        files, dirs = pretool_contract(PROJECT)
        for name in dirs:
            (src / name).mkdir(parents=True, exist_ok=True)
        for name in [*files, "AGENTS.md", "index.md"]:
            shutil.copyfile(PROJECT / name, src / name)
        self.pointer.write_text(str(src))
        env = environment(self.base, src)
        self.registry.write_text('{"schema_version":1,"runs":[]}')
        for args, module in [
            (["claude-pretool-gate"], "claude_pretool_gate"),
            (["codex-pretool-gate"], "codex_pretool_gate"),
            (["claude-continuation-hook"], "claude_continuation_hook"),
            (["claude-continuation-hook", "session-start"], "claude_continuation_hook"),
            (["claude-stop-gate"], "claude_stop_gate"),
            (["codex-stop-gate"], "codex_stop_gate"),
            (["agy-hook", "pre-tool"], "agy_hook_adapter"),
            (["agy-hook", "stop"], "agy_hook_adapter"),
            (["agy-hook", "pre-invocation"], "agy_hook_adapter"),
            (["grok-hook", "pre-tool"], "grok_hook_adapter"),
            (["grok-hook", "stop"], "grok_hook_adapter"),
            (["mailbox-hook", "deliver", "--runtime", "codex"], "agent_mailbox_hook"),
        ]:
            with self.subTest(args=args):
                self.log.write_bytes(b"")
                (src / "scripts" / (module + ".py")).write_text(
                    "import sys, subprocess\nfrom pathlib import Path\n"
                    "from agent_registry_read import active_run_bindings, active_runs\n"
                    "def main():\n"
                    "    active_run_bindings(Path.cwd())\n"
                    "    active_runs(Path.cwd())\n"
                    "    subprocess.run([Path.home()/'.moru/bin/moru-hook','checkout-identity'], check=True)\n"
                    "    sys.stdout.buffer.write(sys.stdin.buffer.read())\n"
                    "    return 73\n")
                raw = b" \t" + encode(request(self.project, "printf x > file")) + b"\r\n"
                p = subprocess.run([self.entry, *args], env=env, cwd=self.project, input=raw,
                                   capture_output=True, timeout=15)
                self.assertEqual((73, raw, b""), result(p))
                calls = [] if args[0].endswith("pretool-gate") else ["active"]
                if args[0] == "mailbox-hook":
                    calls.insert(0, "bindings")
                self.assertEqual([*calls, "child:auto"], self.log.read_text().splitlines())

    def test_pre_invocation_keeps_session_matching_and_delivery_transactions(self):
        from contextlib import ExitStack
        import agy_required_docs_hook as docs
        from support.native_doc_transcript import local_agy_discovery
        from test_agy_required_docs_hook import AgyHookTests

        fixture = AgyHookTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        evidence = fixture.evidence
        data = json.loads(evidence.read_bytes())
        data["runtime_session"] = {"runtime": "antigravity", "session_id": "registered"}
        evidence.write_text(json.dumps(data))
        state = fixture.project / ".moru"
        for lock in self.locks:
            (state / lock.name).touch()
        row = dict(run_id=evidence.parent.name, state="running", evidence_name=evidence.name,
                   evidence_key=evidence_binding_key(fixture.project, evidence))
        (state / "run-registry.json").write_text(json.dumps(dict(schema_version=1, runs=[row])))
        nested = fixture.project / "한글"
        nested.mkdir()
        initial = self.base / "initial"
        shutil.copytree(state, initial)
        outcomes = []
        for local in (False, True):
            if local:
                shutil.rmtree(state)
                shutil.copytree(initial, state)
            self.log.write_bytes(b"")
            outputs = []
            with patch.dict(os.environ, self.env, clear=True), ExitStack() as stack:
                if local:
                    stack.enter_context(callback_bindings())
                    stack.enter_context(local_agy_discovery())
                for sid in ("other", "registered", "registered"):
                    outputs.append(docs.respond(dict(
                        conversationId=sid, workspacePaths=[str(nested)],
                        transcriptPath=str(fixture.transcript))))
            self.assertEqual(({}, {}), (outputs[0], outputs[2]))
            self.assertIn("Keep state immutable.", fixture._text(outputs[1]))
            self.assertTrue(evidence.with_name("required-docs-delivered.json").is_file())
            calls = self.log.read_text().splitlines()
            for operation in ("agy-delivery-request", "nearest-registry-project", "bindings"):
                self.assertEqual(not local, operation in calls, operation)
            self.assertIn("evidence-session-matches", calls)
            self.assertIn("agy-redelivery", calls)
            outcomes.append((outputs, {p.relative_to(state): (p.stat().st_mode, p.read_bytes())
                                        for p in state.rglob("*") if p.is_file()}))
        self.assertEqual(*outcomes)

    def test_pre_invocation_discovery_preserves_defaults_and_lexical_ancestors(self):
        import agy_required_docs_hook as docs
        from agent_required_doc_delivery import _session_run
        from support.native_doc_transcript import agy_delivery_request, local_agy_discovery, nearest_registry_project

        self.registry.write_text('{"schema_version":1,"runs":[]}')
        nested = self.project / "nested"
        (nested / ".moru").mkdir(parents=True)
        link = nested / ".moru/run-registry.json"
        link.symlink_to(self.registry)
        paths = [str(nested), str(self.project), str(nested)]

        def observe(payload):
            edits = []
            with patch("agent_required_doc_delivery.delivery_text", side_effect=lambda edit, *a, **kw: edits.append(edit)):
                docs.respond(payload, lambda _: None)
            return edits

        with patch.dict(os.environ, self.env, clear=True):
            for payload in ({}, {"conversationId": None, "workspacePaths": []},
                            dict(conversationId="한글", workspacePaths=paths, transcriptPath="trace"),
                            dict(conversationId="x", workspacePaths=[1, None]),
                            dict(conversationId="x", workspacePaths=paths, transcriptPath=1)):
                expected = observe(payload)
                with local_agy_discovery():
                    self.assertIsNone(agy_delivery_request(payload=payload))
                    self.assertEqual(expected, observe(payload))
            for ancestor in (nested, self.project):
                path = nested / "file"
                self.assertEqual((ancestor,), nearest_registry_project(path))
                with local_agy_discovery():
                    self.assertIsNone(nearest_registry_project(path))
                    self.assertEqual(ancestor, _session_run({"tool_input": {"path": str(path)}}, lambda p: p))
                link.unlink(missing_ok=True)
