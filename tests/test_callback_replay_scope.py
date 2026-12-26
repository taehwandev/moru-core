"""Synthetic replay boundaries with a real launcher and registry reader."""
import fcntl
import hashlib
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
from agent_registry_read import active_run_bindings
from support.native_probe_transport import NativeProbe, callback_scope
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

    def test_standalone_launcher_lists_the_same_callbacks(self):
        import ast
        from support.native_probe_transport import CHECKED_CALLBACKS

        # The launcher body must load without any other Moru module.
        body = subprocess.run([sys.executable, "-I", "-B", "-c", "import runpy, sys; sys.stdout.write("
                               "runpy.run_path(sys.argv[1])['LAUNCHER_SCRIPT'])",
                               str(PROJECT / "scripts/support/launcher_python.py")],
                              capture_output=True, text=True, check=True).stdout
        listed, = [node.value for node in ast.parse(body).body if isinstance(node, ast.Assign)
                   and node.targets[0].id == "CHECKED_CALLBACKS"]
        self.assertEqual(CHECKED_CALLBACKS, ast.literal_eval(listed))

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
                with callback_scope():
                    snapshot = active_run_bindings(self.project, states)
                    self.assertEqual(json.loads(raw.stdout)["result"]["value"],
                                     [[k, v] for k, v in snapshot.items()])
                self.assertEqual(before, {p.name: p.read_bytes() for p in self.state.iterdir()})
            self.assertFalse(self.log.exists())
            # Same process, outside the callback scope. No suppression survives.
            self.assertEqual(snapshot, active_run_bindings(self.project, states))
            self.assertEqual(["bindings"], self.log.read_text().splitlines())

    def test_unreadable_lock_does_not_fall_through_to_a_native_read(self):
        self.registry.write_text('{"schema_version":1,"runs":[]}')
        original = Path.open

        def open_lock(path, mode="r", *args, **kwargs):
            if path in self.locks and mode == "a+b":
                raise PermissionError
            return original(path, mode, *args, **kwargs)

        with patch.dict(os.environ, self.env, clear=True), callback_scope(), patch.object(Path, "open", open_lock):
            with self.assertRaises(PermissionError):
                active_run_bindings(self.project)
        self.assertFalse(self.log.exists())

    def test_stop_checkout_pool_and_adapter_scripts_share_scope_but_children_do_not(self):
        import agent_pending_publication as publication
        import agy_hook_adapter
        import grok_hook_adapter
        import threading

        def checkout(root, identity):
            self.assertNotEqual(threading.main_thread(), threading.current_thread())
            self.assertTrue(NativeProbe.suppressed())
            self.assertFalse(NativeProbe.available())
            self.assertIsNone(NativeProbe.request("--registry-read-probe", "bindings", {}))
            return root.name

        env = dict(self.env, MORU_ADAPTER_SUBPROCESS="0")
        nested = self.base / "callback_target.py"
        nested.write_text(
            "import subprocess, os\nfrom pathlib import Path\n"
            "from support.native_probe_transport import NativeProbe\n"
            "def main():\n"
            "    print(NativeProbe.suppressed(), os.environ['MORU_LAUNCHER_BACKEND'])\n"
            "    subprocess.run([Path.home()/'.moru/bin/moru-hook','checkout-identity'], check=True)\n")
        with patch.dict(os.environ, env, clear=True), callback_scope():
            with patch("agent_repository_checkouts.checkouts_with_run_state", return_value=[self.base / "peer"]), \
                    patch.object(publication, "_pending_checkout_reason", checkout):
                self.assertEqual("project\npeer", publication.pending_session_reason(self.project, {}))
            for adapter in (agy_hook_adapter, grok_hook_adapter):
                with patch.object(adapter, "SCRIPTS", self.base):
                    self.assertEqual("True auto\n", adapter.run_script(nested.name, [], {}, str(self.project)))
            self.assertEqual(["child:auto", "child:auto"], self.log.read_text().splitlines())
        self.assertFalse(NativeProbe.suppressed())

    def test_contended_local_read_never_bypasses_either_lock(self):
        from agent_state_lock import nonblocking_state_locks

        self.registry.write_text('{"schema_version":1,"runs":[]}')
        with patch.dict(os.environ, self.env, clear=True), callback_scope(), nonblocking_state_locks():
            for path in self.locks:
                with path.open("rb") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    with self.assertRaises(BlockingIOError):
                        active_run_bindings(self.project)
        self.assertFalse(self.log.exists())

    def test_stop_keeps_the_only_coverage_decision_and_progress_record(self):
        from agent_continuation_checkpoint import write_continuation_checkpoint
        from agent_gate_evidence import record_gate_evidence
        from test_agent_run_interruption import Run
        from test_native_completion import contract

        for runtime in ("claude", "codex"):
            base = self.base / runtime
            base.mkdir()
            with patch.dict(os.environ, self.env, clear=True):
                run = Run(str(base), runtime, packet=True, writable=True)
                run.checkpoint()
                write_continuation_checkpoint(
                    project=run.project, rules=run.project, run_id=run.run["run_id"],
                    binding_path=run.evidence, phase="acting", kind="decision",
                    work={"requirements": contract(gate="verify"), "remaining_work": []})
                record_gate_evidence(evidence_path=run.evidence, preflight=run.binding,
                                     gate="verify", status="SUCCESS", evidence="Observed fixture check")
            raw = encode(dict(hook_event_name="Stop", session_id="bound-session", cwd=str(run.project)))
            for command in ([self.entry, runtime + "-stop-gate"],
                            [sys.executable, PROJECT / "scripts" / (runtime + "_stop_gate.py")]):
                self.log.write_bytes(b"")
                p = subprocess.run(command, env=self.env, cwd=run.project, input=raw,
                                   capture_output=True, timeout=20)
                self.assertEqual((0, b""), (p.returncode, p.stderr))
                self.assertEqual("block", json.loads(p.stdout)["decision"])
                self.assertIn(b"requirement r1", p.stdout)
                self.assertEqual(["coverage", "progress"], self.log.read_text().splitlines())
                self.assertEqual(1, len(list(run.evidence.parent.glob("completion-progress-*.json"))))
            (run.project / "plan.md").write_text("Synthetic result\n")
            self.log.write_bytes(b"")
            p = subprocess.run([self.entry, runtime + "-stop-gate"], env=self.env, cwd=run.project,
                               input=raw, capture_output=True, timeout=20)
            self.assertEqual((0, b"", b""), result(p))
            self.assertEqual(["coverage"], self.log.read_text().splitlines())

    def test_sole_owner_scope_cannot_reenable_optional_probes_or_override_python(self):
        with patch.dict(os.environ, self.env, clear=True), callback_scope():
            self.assertIsNone(NativeProbe.request("--completion-probe", "progress", {}))
            with NativeProbe.sole_owner():
                self.assertIsNone(NativeProbe.request("--registry-read-probe", "bindings", {}))
                self.assertIsNone(NativeProbe.request("--completion-probe", "capsule-directory", {}))
                with patch.dict(os.environ, MORU_LAUNCHER_BACKEND="python"):
                    self.assertFalse(NativeProbe.available())
                    self.assertIsNone(NativeProbe.request("--completion-probe", "coverage", {}))
        self.assertFalse(self.log.exists())

    def test_all_checked_callbacks_keep_probes_local_and_child_commands_native(self):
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
            (["mailbox-hook", "ack", "--runtime", "claude"], "agent_mailbox_hook"),
            (["claude-prompt-hook"], "claude_prompt_hook"),
            (["grok-hook", "stop-failure"], "grok_hook_adapter"),
            (["grok-hook", "user-prompt-submit"], "grok_hook_adapter"),
            (["claude-statusline"], "claude_statusline"),
            (["agy-statusline"], "agy_statusline"),
            (["grok-statusline"], "grok_statusline"),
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
                    "    return 73\n"
                    "if __name__ == '__main__': raise SystemExit(main())\n")
                raw = b" \t" + encode(request(self.project, "printf x > file")) + b"\r\n"
                p = subprocess.run([self.entry, *args], env=env, cwd=self.project, input=raw,
                                   capture_output=True, timeout=15)
                self.assertEqual((73, raw, b""), result(p))
                self.assertEqual(["child:auto"], self.log.read_text().splitlines())
                self.log.write_bytes(b"")
                direct = subprocess.run([sys.executable, src / "scripts" / (module + ".py"), *args[1:]],
                                        env=env, cwd=self.project, input=raw, capture_output=True, timeout=15)
                self.assertEqual((73, raw, b""), result(direct))
                self.assertEqual(["child:auto"], self.log.read_text().splitlines())

    def test_pre_invocation_keeps_session_matching_and_delivery_transactions(self):
        from contextlib import ExitStack
        import agy_required_docs_hook as docs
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
        for mode in ("native", "python", "callback"):
            if outcomes:
                shutil.rmtree(state)
                shutil.copytree(initial, state)
            self.log.write_bytes(b"")
            outputs = []
            with patch.dict(os.environ, self.env, clear=True), ExitStack() as stack:
                if mode == "python":
                    os.environ["MORU_LAUNCHER_BACKEND"] = "python"
                elif mode == "callback":
                    stack.enter_context(callback_scope())
                for sid in ("other", "registered", "registered"):
                    outputs.append(docs.respond(dict(
                        conversationId=sid, workspacePaths=[str(nested)],
                        transcriptPath=str(fixture.transcript))))
            self.assertEqual(({}, {}), (outputs[0], outputs[2]))
            self.assertIn("Keep state immutable.", fixture._text(outputs[1]))
            self.assertTrue(evidence.with_name("required-docs-delivered.json").is_file())
            calls = self.log.read_text().splitlines()
            if mode == "native":
                for operation in ("agy-delivery-request", "nearest-registry-project", "bindings",
                                  "evidence-session-matches", "agy-redelivery"):
                    self.assertIn(operation, calls)
            else:
                self.assertEqual([], calls)
                digest = hashlib.sha256(fixture._text(outputs[1]).encode()).hexdigest()
                self.assertEqual({"payload_sha256": digest},
                                 json.loads(evidence.with_name("required-docs-payload-hash.json").read_bytes()))
            outcomes.append((outputs, {p.relative_to(state): (p.stat().st_mode, p.read_bytes())
                                        for p in state.rglob("*") if p.is_file()}))
        native, python, callback = outcomes
        self.assertEqual(python, callback)
        # The private native first-delivery writer can omit Python's dedupe
        # receipt. Compare the complete delivery and every other file as well.
        self.assertEqual(native[0], callback[0])
        for _, files in (native, callback):
            files.pop(evidence.with_name("required-docs-payload-hash.json").relative_to(state), None)
        self.assertEqual(native[1], callback[1])

    def test_pre_invocation_discovery_preserves_defaults_and_lexical_ancestors(self):
        import agy_required_docs_hook as docs
        from agent_required_doc_delivery import _session_run
        from support.native_doc_transcript import agy_delivery_request, nearest_registry_project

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
                with callback_scope():
                    self.assertIsNone(agy_delivery_request(payload=payload))
                    self.assertEqual(expected, observe(payload))
            for ancestor in (nested, self.project):
                path = nested / "file"
                self.assertEqual((ancestor,), nearest_registry_project(path))
                with callback_scope():
                    self.assertIsNone(nearest_registry_project(path))
                    self.assertEqual(ancestor, _session_run({"tool_input": {"path": str(path)}}, lambda p: p))
                link.unlink(missing_ok=True)
