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
from native_launcher_support import NATIVE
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
        binary = Path(os.environ.get("MORU_TEST_NATIVE_LAUNCHER", NATIVE)).resolve(strict=True)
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
                for root in (self.agy, self.grok, self.project, self.base / "state")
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

    def test_process_record_created_by_python_then_reused_by_same_parent(self):
        # A replay keeps the local binary alive as a named parent across both
        # callbacks. Relocated system executables cannot run on macOS.
        sid_dir = self.base / "sid"
        sid_dir.mkdir()
        transcript = sid_dir / "steps.jsonl"
        transcript.write_text("{}\n")
        agy = {**self.step, "transcriptPath": str(transcript)}
        for runtime, event, payload in [("agy", "pre-invocation", agy), ("grok", "pre-tool", self.read)]:
            with self.subTest(runtime=runtime):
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
                self.assertEqual((0, encode(payload) + b"{}\n{}\n", b""), result(done))
                mark, = [p for p in records.rglob("*") if p.is_file()]
                self.assertEqual("" if runtime == "agy" else "sid", mark.read_text())
                if runtime == "agy":
                    self.assertGreaterEqual(mark.stat().st_mtime_ns, stamp.stat().st_mtime_ns)
