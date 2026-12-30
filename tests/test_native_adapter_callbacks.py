"""Exercise the generated launcher with synthetic hook requests and isolated state."""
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from native_launcher_support import require_launcher_binary
from native_pretool_support import PROJECT, encode, environment, result
from support.stable_launcher import _launcher_script_text


class AdapterCallbacks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="adapter-callbacks-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.project = self.base / "project"
        self.project.mkdir()
        self.env = environment(self.base)
        self.env.pop("GROK_SESSION_ID", None)
        self.state = self.base / "home/.moru"
        self.entry = self.state / "bin/moru-hook"
        self.entry.parent.mkdir(parents=True)
        (self.state / "moru-root").write_text(f"{PROJECT}\n")
        self.entry.write_text(_launcher_script_text(native=True))
        self.entry.chmod(0o755)
        binary = require_launcher_binary("MORU_TEST_NATIVE_LAUNCHER")
        self.entry.with_name("moru-hook-native").symlink_to(binary)
        self.trap = self.base / "trap"
        self.trap.mkdir()
        python = self.trap / "python3"
        python.write_text('#!/bin/sh\necho "$2 $3" >> "$HOME/calls"\n/bin/cat\nexit 91\n')
        python.chmod(0o755)
        self.agy = self.state / "agy-hook"
        self.grok = self.state / "grok-hook"
        self.agy.mkdir()
        self.grok.mkdir()
        self.transcript = self.base / "synthetic.jsonl"
        self.transcript.write_text('{"type":"USER_INPUT"}\n')
        self.step = {"conversationId": "sid", "lastUserInput": "synthetic 한글",
                     "transcriptPath": str(self.transcript), "workspacePaths": [str(self.project)]}
        key = f"{self.project}\0{0}\0{self.step['lastUserInput']}"
        (self.agy / "sid.input.digest").write_text(hashlib.sha256(key.encode()).hexdigest())
        self.read = {"sessionId": "sid", "session_id": "sid", "hookEventName": "pre_tool_use",
                     "hook_event_name": "PreToolUse", "toolName": "read_file", "tool_name": "read_file",
                     "toolInput": {"target_file": "notes.md"}}

    def invoke(self, adapter, event, payload, backend="auto", **extra):
        return result(subprocess.run([self.entry, adapter, event], input=encode(payload), cwd=self.project,
                                     env={**self.env, "MORU_LAUNCHER_BACKEND": backend, **extra},
                                     capture_output=True, timeout=15))

    def snapshot(self):
        return {str(path.relative_to(self.base)): path.read_bytes()
                for root in (self.agy, self.grok, self.project, self.base / "other", self.base / "state")
                for path in root.rglob("*") if path.is_file()}

    def replay(self, adapter, event, payload, **env):
        raw = encode(payload) + b"\r\n"
        before = self.snapshot()
        self.assertEqual((91, raw, b""), self.invoke(adapter, event, raw, PATH=str(self.trap), **env))
        calls = self.base / "home/calls"
        self.assertEqual([f"{adapter} {event}"], calls.read_text().splitlines())
        calls.write_text("")
        self.assertEqual(before, self.snapshot())

    def quiet_cases(self):
        yield "agy-hook", "pre-invocation", self.step
        yield "agy-hook", "pre-tool", {**self.step, "toolCall": {"name": "read_file", "args": {"Path": "a.py"}}}
        yield "grok-hook", "pre-tool", self.read
        yield "grok-hook", "stop", {"reason": "end_turn", "backgroundTasks": [{"id": "task"}]}

    def test_quiet_callbacks_without_python(self):
        before = self.snapshot()
        for case in [*self.quiet_cases(),
                     ("agy-hook", "pre-tool", {"toolCall": {"name": "view_file", "args": {"AbsolutePath": "a"}}}),
                     ("grok-hook", "pre-tool", {"tool_name": "grep", "session_id": "sid"}),
                     ("grok-hook", "pre-tool", {"toolName": "list_dir"}),
                     ("grok-hook", "stop", {"reason": "shutdown"}),
                     ("grok-hook", "stop", {"subagentType": "worker"})]:
            with self.subTest(case=case):
                expected = self.invoke(*case, backend="python")
                self.assertEqual((0, b'{"decision": "allow"}\n' if case[:2] == ("agy-hook", "pre-tool")
                                  else b"{}\n", b""), expected)
                self.assertEqual(expected, self.invoke(*case, PATH=str(self.trap)))
                self.assertEqual(before, self.snapshot())
        self.assertFalse((self.base / "home/calls").exists())

    def test_agy_ordinary_tools_without_interpreter(self):
        empty = self.base / "empty"
        empty.mkdir()
        before = self.snapshot()
        for name in ("update_steps", "send_message", "generate_image", "search_web",
                     "manage_task", "schedule", "manage_subagents", "ask_question"):
            with self.subTest(name=name):
                call = dict(name=name, args={"toolSummary": "한글"})
                args = ("agy-hook", "pre-tool", dict(self.step, hookEventName="PreToolUse", toolCall=call))
                expected = self.invoke(*args, backend="python")
                self.assertEqual((0, b'{"decision": "allow"}\n', b""), expected)
                self.assertEqual(before, self.snapshot())
                self.assertEqual(expected, self.invoke(*args, PATH=str(empty)))
                self.assertEqual(before, self.snapshot())

    def test_agy_tool_policy_uncertainty_replays_once(self):
        payload = dict(self.step, toolCall=dict(name="update_steps", args={}))
        for name in ("run_subagent", "invoke_subagent", "edit_file", "write_file", "update_steps_v2"):
            self.replay("agy-hook", "pre-tool", dict(payload, toolCall=dict(name=name, args={})))
        for change in (dict(conversationId=""), dict(hookEventName="Stop"),
                       dict(toolCall=dict(name="update_steps", args=[]))):
            self.replay("agy-hook", "pre-tool", dict(payload, **change))
        self.replay("agy-hook", "pre-tool", payload, PYTHONWARNINGS="default")

    def test_agy_failed_output_is_terminal(self):
        read, write = os.pipe()
        os.close(read)
        before = self.snapshot()
        with os.fdopen(write, "wb") as sink:
            done = subprocess.run(
                [self.entry, "agy-hook", "pre-tool"], cwd=self.project,
                input=encode(dict(self.step, toolCall=dict(name="update_steps", args={}))),
                env=dict(self.env, PATH=str(self.trap)), stdout=sink, stderr=subprocess.PIPE, timeout=15)
        self.assertEqual(1, done.returncode)
        self.assertFalse((self.base / "home/calls").exists())
        self.assertEqual(before, self.snapshot())

    def test_guidance_and_ambiguous_steps_replay(self):
        self.replay("agy-hook", "pre-invocation", {**self.step, "lastUserInput": "different"})
        self.replay("agy-hook", "pre-invocation", {**self.step, "hookEventName": "Other"})
        other = self.base / "other/.moru"
        other.mkdir(parents=True)
        for name in (".state.lock.lock", ".run-registry.json.lock"):
            (other / name).touch()
        (other / "run-registry.json").write_text('{"schema_version":1,"runs":[{"state":"running"}]}')
        workspaces = [str(self.project), str(other.parent)]
        self.replay("agy-hook", "pre-invocation", {**self.step, "workspacePaths": workspaces})
        self.transcript.write_text('{"type":"CHECKPOINT","content":"# Resuming from a compaction"}\n')
        self.replay("agy-hook", "pre-invocation", self.step)
        self.replay("agy-hook", "pre-tool", {"toolCall": {"name": "invoke_subagent"}})
        self.replay("agy-hook", "pre-tool", {"toolCall": {"name": "view_file", "args": {"Path": "x.db"}}})
        for case in ({"toolName": "Edit"}, {"toolName": "unknown"}, {"hookEventName": "stop"},
                     {"sessionId": "other"}, {"toolName": "run_terminal_cmd"}):
            self.replay("grok-hook", "pre-tool", {**self.read, **case})
        self.replay("grok-hook", "pre-tool", b'{"toolName":"read_file","toolName":"write_file"}')
        self.replay("grok-hook", "pre-tool", encode(self.read).ljust(128 * 1024 + 1))
        self.replay("grok-hook", "stop", {"reason": "end_turn", "backgroundTasks": []})
        self.replay("grok-hook", "stop-failure", {"error": "rate_limit"})
        self.replay("grok-hook", "unknown", self.read)

    def test_delivered_prompt_does_not_hide_new_required_docs(self):
        state = self.project / ".moru"
        (self.project / "guide.md").write_text("synthetic required guidance\n")
        results = []
        for backend in ("python", "auto"):
            state.mkdir()
            (state / "run-registry.json").write_text(json.dumps({
                "schema_version": 1, "runs": [{"state": "running", "evidence_name": "preflight.json"}],
            }))
            (state / "preflight.json").write_text(json.dumps({
                "project": str(self.project), "rules": str(self.project),
                "runtime_session": {"runtime": "antigravity", "session_id": "sid"},
                "route": {"required_docs": ["guide.md"]},
            }))
            self.replay("agy-hook", "pre-invocation", self.step)
            output = self.invoke("agy-hook", "pre-invocation", self.step, backend)
            self.assertIn(b"synthetic required guidance", output[1])
            self.assertTrue((state / "required-docs-delivered.json").is_file())
            results.append((output, self.snapshot()))
            state.rename(self.base / f"saved-{backend}")
        self.assertEqual(*results)

    def test_settled_registry_requires_existing_uncontended_locks(self):
        state = self.project / ".moru"
        state.mkdir()
        (state / "run-registry.json").write_text('{"schema_version":1,"runs":[{"state":"completed"}]}')
        case = ("agy-hook", "pre-invocation", self.step)
        self.replay(*case)
        (state / ".state.lock.lock").touch()
        with (state / ".run-registry.json.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.replay(*case)
        before = self.snapshot()
        self.assertEqual((0, b"{}\n", b""), self.invoke(*case, PATH=str(self.trap)))
        self.assertEqual((0, b"{}\n", b""), self.invoke(*case, backend="python"))
        self.assertEqual(before, self.snapshot())
        self.replay(*case, MORU_SUB_RUN_EVIDENCE=str(state / "preflight.json"))

    def test_denials_and_invalid_input_match_python(self):
        owner = self.project / ".moru/hq/owner.json"
        owner.parent.mkdir(parents=True)
        owner.write_text('{"schema":1,"kind":"leader","state":"running","sessionId":"leader"}')
        self.env["MORU_SESSION_ID"] = "leader"
        before = self.snapshot()
        for adapter, payload in [
            ("agy-hook", {"toolCall": {"name": "read_file", "args": {"Path": "x.ZIP "}}}),
            ("grok-hook", {**self.read, "toolName": "write_file", "cwd": str(self.project)}),
            ("grok-hook", {"tool_name": "Edit", "cwd": str(self.project)}),
            ("agy-hook", b"{broken"), ("grok-hook", b"{broken"),
        ]:
            with self.subTest(adapter=adapter, payload=payload):
                self.replay(adapter, "pre-tool", payload)
                expected = self.invoke(adapter, "pre-tool", payload, "python")
                if isinstance(payload, dict):
                    self.assertEqual("deny", json.loads(expected[1])["decision"])
                self.assertEqual(expected, self.invoke(adapter, "pre-tool", payload))
                self.assertEqual(before, self.snapshot())

    def test_agy_absolute_media_preserves_python_verdict_and_state(self):
        from agy_hook_adapter import _MEDIA_READ_EXTENSIONS

        headers = {
            ".png": b"\x89PNG\r\n\x1a\n", ".jpg": b"\xff\xd8\xff", ".jpeg": b"\xff\xd8\xff",
            ".gif": b"GIF89a", ".webp": b"RIFF0000WEBP", ".pdf": b"%PDF-", ".wav": b"RIFF0000WAVE",
        }

        def compare(path, native, decision):
            args = {"Path": "", "AbsolutePath": f" {path}\t"}
            data = {**self.step, "toolCall": {"name": "read_file", "args": args}}
            case = ("agy-hook", "pre-tool", data)
            before = self.snapshot()
            expected = self.invoke(*case, backend="python")
            self.assertEqual(decision, json.loads(expected[1])["decision"])
            self.assertEqual(before, self.snapshot())
            if native:
                actual = self.invoke(*case, PATH=str(self.trap))
                self.assertEqual((0, b'{"decision": "allow"}\n', b""), actual)
            else:
                self.replay(*case)
                actual = self.invoke(*case)
            self.assertEqual(expected, actual)
            self.assertEqual(before, self.snapshot())

        for ext in sorted(_MEDIA_READ_EXTENSIONS):
            with self.subTest(ext=ext):
                path = self.project / ("예시" + ext.upper())
                path.write_bytes(headers.get(ext, b"x"))
                compare(path, True, "allow")
                if ext in headers:
                    path.write_bytes(headers[ext][:-1])
                    compare(path, False, "deny")
        empty = self.project / "empty.mp3"
        empty.touch()
        compare(empty, False, "deny")
        compare(self.project / "absent.zip", False, "deny")
        compare(self.project / "absent.jpeg", True, "allow")
        compare("relative.png", False, "allow")
        link = self.project / "link.gif"
        link.symlink_to(self.project / "예시.GIF")
        compare(link, False, "deny")

    def test_pending_delivery_and_quota_effects_match_python(self):
        pending = self.grok / "sid.pending"
        quota = self.grok / "rate-limit.json"
        digest = self.grok / "sid.route.digest"
        for event, payload in [("pre-tool", self.read), ("stop", {"backgroundTasks": [{}]})]:
            results = []
            for backend in ("python", "auto"):
                quota.write_text('{"at":1}')
                if event == "pre-tool":
                    pending.write_text("synthetic guidance")
                self.replay("grok-hook", event, payload)
                output = self.invoke("grok-hook", event, payload, backend)
                results.append((output, self.snapshot()))
                self.assertFalse(quota.exists())
                if event == "pre-tool":
                    self.assertIn(b"synthetic guidance", output[1])
                    self.assertFalse(pending.exists())
                    self.assertTrue(digest.is_file())
                    digest.unlink()
            self.assertEqual(*results)
        quota.write_text('{"at":1}')
        self.replay("grok-hook", "pre-tool", self.read)
        quota.unlink()
        pending.write_text("pending alone")
        self.replay("grok-hook", "pre-tool", self.read)
        self.replay("grok-hook", "pre-tool", {"tool_name": "grep"}, GROK_SESSION_ID="sid")

    def command(self, text="git status --short", **args):
        return {**self.step, "hookEventName": "PreToolUse",
                "toolCall": {"name": "run_command", "args": {"CommandLine": text, **args}}}

    def test_agy_command_uses_first_workspace_and_leaves_delivery_to_its_event(self):
        (self.project / "notes").write_text("synthetic\n")
        state = self.project / ".moru"
        inbox = state / "agent-mailbox/inbox/antigravity"
        inbox.mkdir(parents=True)
        (inbox / "pending.json").write_text('{"message":"pending"}')
        (state / "run-registry.json").write_text(json.dumps({
            "schema_version": 1, "runs": [{"state": "running", "evidence_name": "preflight.json"}],
        }))
        (state / "preflight.json").write_text(json.dumps({
            "project": str(self.project), "rules": str(self.project),
            "runtime_session": {"runtime": "antigravity", "session_id": "sid"},
            "route": {"required_docs": ["guide.md"]},
        }))
        (self.project / "guide.md").write_text("unread\n")
        other = self.base / "other"
        other.mkdir()
        before = self.snapshot()
        for text in ("pwd", "git status --short", "cat notes | head -2", "ls && echo 한글"):
            with self.subTest(text=text):
                payload = self.command(text, IsDaemon=False, WaitMsBeforeAsync=100)
                payload["workspacePaths"] = [str(self.project), str(other)]
                case = ("agy-hook", "pre-tool", payload)
                expected = self.invoke(*case, backend="python")
                self.assertEqual((0, b'{"decision": "allow"}\n', b""), expected)
                self.assertEqual(before, self.snapshot())
                self.assertEqual(expected, self.invoke(*case, PATH=str(self.trap)))
                self.assertEqual(before, self.snapshot())
        self.assertFalse((self.base / "home/calls").exists())
        self.replay("agy-hook", "pre-invocation", self.step)
        self.replay("agy-hook", "pre-tool", self.command("moru-hook finish"))

    def test_agy_command_uses_nearest_running_leader(self):
        owner = self.project / ".moru/hq/owner.json"
        owner.parent.mkdir(parents=True)
        owner.write_text('{"schema":1,"kind":"leader","state":"running","sessionId":"leader"}')
        case = ("agy-hook", "pre-tool", self.command("pwd"))
        self.env["MORU_SESSION_ID"] = "worker"
        self.assertEqual(self.invoke(*case, backend="python"), self.invoke(*case, PATH=str(self.trap)))
        self.assertFalse((self.base / "home/calls").exists())
        self.replay(*case, MORU_SESSION_ID=" leader ")
        owner.write_text('{"sessionId":"leader"}')
        self.replay(*case)

    def test_agy_shared_reader_parity(self):
        from native_pretool_compounds import INSPECTIONS, INSPECTION_TRAPS

        other = self.base / "other"
        other.mkdir()
        (self.project / "notes").write_text("here only")
        (other / "src").mkdir()
        (other / "src/notes").write_text("reader fixture")
        (other / "linked").symlink_to(other / "src")
        os.mkfifo(other / "fifo")

        def case(text):
            payload = self.command(text)
            payload["workspacePaths"] = [str(other), str(self.project)]
            return "agy-hook", "pre-tool", payload

        # The first workspace has no notes file. A literal missing leaf is
        # still a read, even when another workspace contains that name.
        before = self.snapshot()
        for text in ("cat notes", "head -c 3 notes", "tail -c 2 src/notes", "cat a+b",
                     "cat ../project/notes", "cat ../project/missing",
                     "git -C ../missing status", "git -C src log -1", *INSPECTIONS):
            with self.subTest(text=text):
                expected = self.invoke(*case(text), backend="python")
                self.assertEqual((0, b'{"decision": "allow"}\n', b""), expected)
                self.assertEqual(before, self.snapshot())
                self.assertEqual(expected, self.invoke(*case(text), PATH=str(self.trap)))
                self.assertEqual(before, self.snapshot())
        self.assertFalse((self.base / "home/calls").exists())

        for text in ("cat linked/notes", "cat fifo", "cat notes >out", "cat state.json",
                     "head -c 3 linked/notes", "tail -c 2 fifo", "cat '+a'", "cat src/notes/child",
                     "cat ../project/../notes", "git -C linked status",
                     "git -C src/notes log -1", *INSPECTION_TRAPS):
            with self.subTest(text=text):
                self.replay(*case(text))
                self.assertEqual(self.invoke(*case(text), backend="python"), self.invoke(*case(text)))

    def test_agy_command_replays_uncertain_or_effectful_requests_once(self):
        other = self.base / "other"
        other.mkdir()
        (self.project / "notes").write_text("here only")
        for payload in (
            self.command("touch notes"), self.command("git diff --output=notes"),
            self.command("pwd && touch notes"), self.command("pwd", IsDaemon=True),
            self.command("pwd", IsDaemon="false"), self.command("pwd", Cwd=str(other)),
            self.command(["pwd"]), {**self.command(), "hookEventName": "Stop"},
            {**self.command(), "workspacePaths": ["relative"]},
            {**self.command(), "conversationId": ""},
            encode(self.command()).ljust(128 * 1024 + 1),
        ):
            self.replay("agy-hook", "pre-tool", payload)
        self.replay("agy-hook", "pre-tool", self.command("echo sh start"),
                    MORU_HARNESS_MODE="injected")
        (self.project / "git").symlink_to(self.entry)
        self.replay("agy-hook", "pre-tool", self.command())

    def test_agy_command_denial_and_advisory_match_python(self):
        (self.project / ".env").touch()
        (self.project / "job.sh").write_text("codex exec job\n")
        other = self.base / "other"
        other.mkdir()
        owner = self.project / ".moru/hq/owner.json"
        owner.parent.mkdir(parents=True)
        owner.write_text('{"schema":1,"kind":"leader","state":"running","sessionId":"leader"}')
        for payload, decision, env in (
            (self.command("touch notes"), "deny", {"MORU_SESSION_ID": "leader"}),
            (self.command(f"git -C {other} reset --hard"), "deny", {"MORU_SESSION_ID": "leader"}),
            (self.command("echo sh job.sh"), "deny", {"MORU_HARNESS_MODE": "injected"}),
            (self.command("cat .env"), "deny", {"MORU_SCOPE_FIREWALL": "1"}),
            (self.command("cat .env"), "allow", {"MORU_SCOPE_FIREWALL": "1", "MORU_AGY_GATE": "advisory"}),
            (self.command("codex exec job", IsDaemon=True), "deny",
             {"MORU_SESSION_ID": "worker", "MORU_ADE_BIN": "fixture", "MORU_AGY_GATE": "advisory"}),
        ):
            case = ("agy-hook", "pre-tool", payload)
            self.replay(*case, **env)
            expected = self.invoke(*case, backend="python", **env)
            verdict = json.loads(expected[1])
            self.assertEqual(decision, verdict["decision"])
            self.assertTrue(verdict["reason"])
            self.assertEqual(expected, self.invoke(*case, **env))

    def agy_bound_checkout(self):
        from unittest.mock import patch
        from agent_run_registry import register_run
        from test_native_pretool_edits import write

        subprocess.run(["git", "init", "-q", "-b", "topic/edit"], cwd=self.project, env=self.env, check=True)
        (self.project / "AGENTS.md").write_text("uses moru-hook\n")
        (self.project / "notes").write_text("synthetic\n")
        # Stop checks pending publication in a thread pool for multiple checkouts.
        peer = self.base / "peer"
        write(peer / ".moru/run-registry.json", dict(schema_version=1, runs=[]))
        link = self.project / ".git/worktrees/peer/gitdir"
        link.parent.mkdir(parents=True)
        link.write_text(str(peer / ".git") + "\n")
        state = self.project / ".moru"
        evidence = state / "runs" / ("a" * 32) / "preflight.json"
        evidence.parent.mkdir(parents=True)
        intent = dict(authority="envelope", schema_valid=True, envelope_present=True,
                      effective_effect="local_write", failures=[])
        route = dict(command="bugfix", blocking=[], missing=[], required_docs=[],
                     request_classification={"intent_envelope": intent})
        with patch.dict(os.environ, dict(self.env, MORU_LAUNCHER_BACKEND="python"), clear=True):
            run = register_run(self.project, evidence, route, {"request": "Synthetic change"})
        write(evidence, dict(project=str(self.project), rules=str(self.project), route=route,
                             execution_snapshot={k: run[k] for k in ("request_fingerprint", "route_fingerprint")},
                             runtime_session=dict(runtime="antigravity", session_id="sid"),
                             agent_run_id=run["run_id"], execution_mode=dict(read_only=False)))
        write(evidence.with_name("required-docs-delivered.json"),
              dict(transcript_bytes=0, redeliveries=0, delivered=[]))
        return state, self.base / "state", self.agy, peer

    def test_agy_replayed_gates_do_not_start_nested_probes(self):
        roots = self.agy_bound_checkout()
        binary = self.entry.with_name("moru-hook-native")
        binary.rename(self.base / "native")
        binary.write_text(
            '#!/bin/sh\ncase "$2" in\n  agy-hook) printf N >> "$HOME/calls";;\n'
            '  *) printf X >> "$HOME/calls";;\nesac\nexec "$HOME/../native" "$@"\n'
        )
        binary.chmod(0o755)
        (self.trap / "python3").write_text(
            '#!/bin/sh\nprintf P >> "$HOME/calls"\nexec "$INTERPRETER" "$@"\n'
        )
        calls = self.base / "home/calls"
        env = dict(PATH=str(self.trap) + os.pathsep + self.env["PATH"], INTERPRETER=sys.executable)
        for root in roots:
            if root.exists():
                shutil.copytree(root, self.base / "backup" / root.name)
        for event, payload, decision in (
            ("pre-tool", self.command("touch notes"), "allow"),
            ("pre-tool", self.command("python3 -m unittest discover -s tests"), "deny"),
            ("pre-tool", {**self.step, "toolCall": {"name": "edit_file", "args": {"Path": "notes"}}}, "allow"),
            ("stop", {**self.step, "hookEventName": "Stop"}, None),
        ):
            with self.subTest(event=event, tool=payload.get("toolCall", {}).get("name"), decision=decision):
                results = []
                for backend, child in (("python", "0"), ("auto", "0"), ("auto", "1")):
                    for root in roots:
                        if root.exists():
                            shutil.rmtree(root)
                        backup = self.base / "backup" / root.name
                        if backup.exists():
                            shutil.copytree(backup, root)
                    calls.write_bytes(b"")
                    output = self.invoke("agy-hook", event, payload, backend, MORU_ADAPTER_SUBPROCESS=child, **env)
                    self.assertEqual(b"P" if backend == "python" else b"NP", calls.read_bytes())
                    self.assertEqual((0, b""), (output[0], output[2]))
                    self.assertEqual(decision, json.loads(output[1]).get("decision"), output[1][:200])
                    peer_files = {p: p.read_bytes() for p in (self.base / "peer").rglob("*") if p.is_file()}
                    results.append((output, self.snapshot(), peer_files))
                self.assertEqual(results[0], results[1])
                self.assertEqual(results[0], results[2])

    def wait_steps(self):
        plan = {"step_index": 1, "type": "PLANNER_RESPONSE",
                "tool_calls": [self.command("sleep 30")["toolCall"]]}
        task = {"step_index": 2, "type": "GENERIC", "source": "MODEL", "status": "RUNNING",
                "content": "queued\nTool is running as a background task with task id: sid/task-2"}
        return plan, task

    def test_agy_stop_only_waits_while_the_task_is_running(self):
        from native_stop_support import markers
        markers(self.project, "sid", closed=False)
        case = ("agy-hook", "stop", {**self.step, "hookEventName": "Stop"})
        plan, task = self.wait_steps()
        before = self.snapshot()
        for steps in ([plan, task], [plan, task, {"step_index": 3, "type": "PLANNER_RESPONSE"}]):
            self.transcript.write_text("".join(json.dumps(row) + "\n" for row in steps))
            expected = self.invoke(*case, backend="python")
            self.assertEqual((0, b"{}\n", b""), expected)
            self.assertEqual(before, self.snapshot())
            self.assertEqual(expected, self.invoke(*case, PATH=str(self.trap)))
            self.assertEqual(before, self.snapshot())
        self.assertFalse((self.base / "home/calls").exists())
        done = {"step_index": 4, "type": "SYSTEM_MESSAGE",
                "content": 'Task id "sid/task-2" finished with result: ok'}
        with self.transcript.open("a") as handle:
            handle.write(json.dumps(done) + "\n")
        self.replay(*case)
        results = []
        for backend in ("python", "auto"):
            output = self.invoke(*case, backend=backend)
            self.assertEqual("continue", json.loads(output[1])["decision"])
            count = self.agy / "sid.stop.json"
            counter = json.loads(count.read_text())
            self.assertGreater(counter.pop("at"), 0)
            self.assertEqual(1, counter["continuations"])
            count.unlink()
            results.append((output, counter, self.snapshot()))
            (self.project / ".moru").rename(self.base / f"stop-{backend}")
            markers(self.project, "sid", closed=False)
        self.assertEqual(*results)

    def test_agy_stop_replays_daemons_revisions_and_possible_settlements(self):
        plan, task = self.wait_steps()
        daemon = self.command("sleep 30", IsDaemon=True)["toolCall"]
        for steps in (
            [{**plan, "tool_calls": [daemon]}, task],
            [{**plan, "tool_calls": [*plan["tool_calls"], daemon]}, task],
            [plan, {**task, "source": "SYSTEM"}], [plan, {**task, "status": "DONE"}],
            [plan, {**task, "content": "quoted " + task["content"].splitlines()[1]}],
            [task, plan, task], [plan, task, {**task, "status": "DONE"}],
            [plan, task, {"step_index": 3, "type": "GENERIC", "content": 'Task "sid/task-2" canceled.'}],
            [plan, task, {"step_index": 3, "type": "SYSTEM_MESSAGE",
                          "content": "[Notice] All your subagents and background tasks have been stopped"}],
        ):
            self.transcript.write_text("".join(json.dumps(row) + "\n" for row in steps))
            self.replay("agy-hook", "stop", self.step)
        self.transcript.write_text(json.dumps(plan) + "\n" + json.dumps(task))
        self.replay("agy-hook", "stop", {**self.step, "error": "rate_limit"})
        self.replay("agy-hook", "stop", {**self.step, "hookEventName": "PreToolUse"})
        self.replay("agy-hook", "stop", self.step, PYTHONWARNINGS="default")
        self.transcript.write_text(" " * (4 * 1024 * 1024) + self.transcript.read_text())
        self.replay("agy-hook", "stop", self.step)

    def test_process_record_created_by_python_then_reused_by_same_parent(self):
        # A replay keeps the local binary alive as a named parent across both
        # callbacks. Relocated system executables cannot run on macOS.
        sid_dir = self.base / "sid"
        sid_dir.mkdir()
        transcript = sid_dir / "steps.jsonl"
        transcript.write_text("{}\n")
        agy = {**self.step, "transcriptPath": str(transcript)}
        command = {**self.command("pwd"), "transcriptPath": str(transcript)}
        for runtime, event, payload in [("agy", "pre-invocation", agy), ("grok", "pre-tool", self.read),
                                        ("agy", "pre-tool", command),
                                        ("agy", "pre-tool", dict(agy, toolCall=dict(name="update_steps", args={})))]:
            with self.subTest(runtime=runtime, event=event):
                # macOS may kill a rewritten executable: its signature stays cached per inode.
                (self.base / runtime).unlink(missing_ok=True)
                parent = shutil.copyfile(self.entry.with_name("moru-hook-native"), self.base / runtime)
                parent.chmod(0o755)
                request = self.base / "request"
                request.write_bytes(encode(payload))
                driver = self.base / "python3"
                driver.write_text("""#!/bin/sh
                    PATH="$ORIGINAL_PATH"
                    PATH="$TRAP" "$@" < "$REQUEST"
                    [ "$?" = 91 ] && [ ! -e "$RECORDS" ] || exit 11
                    MORU_LAUNCHER_BACKEND=python "$@" < "$REQUEST" || exit 12
                    /usr/bin/touch "$STAMP"
                    PATH="$TRAP" "$@" < "$REQUEST" || exit 13
                    if [ "$2 $3" = "agy-hook pre-tool" ]; then
                        for mark in "$RECORDS"/*/sid; do
                            [ ! "$STAMP" -nt "$mark" ] || exit 17
                            /usr/bin/touch -r "$mark" "$STAMP"
                            /usr/bin/touch -t 200001010000 "$mark.expired"
                        done
                        PATH="$TRAP" "$@" < "$REQUEST"
                        [ "$?" = 91 ] && [ -f "$mark.expired" ] && [ ! "$mark" -nt "$STAMP" ] || exit 14
                        "$@" < "$REQUEST" || exit 15
                        [ ! -e "$mark.expired" ] || exit 16
                    fi
                """)
                driver.chmod(0o755)
                records = self.state / f"{runtime}-hook/process"
                stamp = self.base / "stamp"
                done = subprocess.run(
                    [parent, self.entry, f"{runtime}-hook", event], input=b"{broken",
                    cwd=self.project, env={**self.env, "PATH": str(self.base), "ORIGINAL_PATH": self.env["PATH"],
                                           "REQUEST": str(request), "RECORDS": str(records),
                                           "TRAP": str(self.trap), "STAMP": str(stamp)},
                    capture_output=True, timeout=20,
                )
                allow = b'{"decision": "allow"}\n'
                output = encode(payload) + b"{}\n{}\n"
                if runtime == "agy" and event == "pre-tool":
                    output = encode(payload) + allow * 2 + encode(payload) + allow
                self.assertEqual((0, output, b""), result(done))
                mark, = [p for p in records.rglob("*") if p.is_file()]
                self.assertEqual("" if runtime == "agy" else "sid", mark.read_text())
                if runtime == "agy":
                    self.assertGreaterEqual(mark.stat().st_mtime_ns, stamp.stat().st_mtime_ns)
                    records.rename(self.base / f"records-{event}-{payload.get('toolCall', {}).get('name')}")
