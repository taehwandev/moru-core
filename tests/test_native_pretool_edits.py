"""Generated pretool callbacks using a queued debug launcher and isolated state."""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from native_pretool_support import PROJECT, environment, invoke, prepare, request, result
from support.stable_launcher import _launcher_script_text

RUNTIMES = ("claude", "codex")
SESSION = "synthetic-pretool"
SILENT = (0, b"", b"")


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


class NativePretoolEdits(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="pretool-edits-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.launcher, self.project = prepare(self.base)
        binary = self.launcher.with_name("moru-hook-native")
        target = Path(os.environ.get("CARGO_TARGET_DIR", PROJECT / ".moru/cargo"))
        debug = target / "debug/moru-native-launcher"
        if debug.is_file():
            self.launcher.write_text(_launcher_script_text(native=True))
            if binary.exists():
                binary.rename(self.base / "unused-launcher")
            binary.symlink_to(debug.resolve())
        if not binary.is_file():
            self.skipTest("build the pretool_replay integration test first")
        trap = self.base / "python3"
        trap.write_text('#!/bin/sh\nprintf x >> "$HOME/calls"\n/bin/cat\nexit 73\n')
        trap.chmod(0o700)
        self.calls = self.base / "home/calls"
        self.state = self.project / ".moru"
        self.policy = self.project / ".agents/shared/worktree-policy.json"
        self.policy_data = dict(schema_version=1, require_linked_worktree=False,
                                protected_branches=["main", "develop", "stable"])
        write(self.policy, self.policy_data)
        self.head = self.project / ".git/HEAD"
        self.head.write_text("ref: refs/heads/topic/edit\n")
        self.source = self.project / "src/model.rs"
        self.source.parent.mkdir()
        self.source.write_text("before\n")

    def admit(self, runtime="claude", *, delivered=True):
        from agent_run_registry import register_run

        self.alias = f"{runtime}-pretool-gate"
        self.registry = self.state / "run-registry.json"
        self.evidence = self.state / "runs" / ("a" * 32) / "preflight.json"
        self.evidence.parent.mkdir(parents=True, exist_ok=True)
        intent = dict(authority="envelope", schema_valid=True, envelope_present=True,
                      effective_effect="local_write", failures=[])
        route = dict(command="bugfix", blocking=[], missing=[], required_docs=[],
                     request_classification={"intent_envelope": intent})
        with patch.dict(os.environ, environment(self.base), clear=True):
            run = register_run(self.project, self.evidence, route, {"request": "Synthetic change"})
        snapshot = {key: run[key] for key in ("request_fingerprint", "route_fingerprint")}
        self.data = dict(project=str(self.project), rules=str(PROJECT), agent_run_id=run["run_id"],
                         route=route, execution_mode={"read_only": False}, execution_snapshot=snapshot,
                         runtime_session={"runtime": runtime, "session_id": SESSION})
        write(self.evidence, self.data)
        if delivered:
            marker = self.evidence.with_name("required-docs-delivered.json")
            write(marker, dict(transcript_bytes=0, redeliveries=0, delivered=[]))
            marker.with_suffix(".json.lock").touch()

    def event(self, tool="Edit", path=None, **fields):
        body = dict(file_path=str(path or self.source))
        if tool == "Write":
            body.update(content="after\n")
        else:
            body.update(old_string="before", new_string="after", replace_all=False)
        return request(self.project, tool_name=tool, tool_input=body, hook_event_name="PreToolUse",
                       tool_use_id="synthetic-call", **fields)

    def call(self, event, **env):
        return result(invoke(self.launcher, self.base, self.project, self.alias, event, **env))

    def snapshot(self):
        return {str(p.relative_to(self.base)): p.read_bytes() if p.is_file() else None
                for root in (self.state, self.base / "state", self.base / "home/.moru")
                for p in root.rglob("*") if not p.is_symlink()}

    def check_path(self, event, *, native=False, **env):
        raw = b" \n" + json.dumps(event).encode() + b"\t" if isinstance(event, dict) else event
        before = self.snapshot()
        self.calls.write_bytes(b"")
        actual = self.call(raw, PATH=str(self.base), **env)
        self.assertEqual((SILENT, b"") if native else ((73, raw, b""), b"x"),
                         (actual, self.calls.read_bytes()))
        self.assertEqual(before, self.snapshot())

    def parity(self, event, *, native=False, deny=False, warning=None, **env):
        self.check_path(event, native=native, **env)
        if deny or warning:
            # Repeated denials and JSON errors share a per-window lesson. The
            # first occurrence writes a timestamp, then the files must be stable.
            self.call(event, backend="python", **env)
        before = self.snapshot()
        reference = self.call(event, backend="python", **env)
        self.assertEqual(before, self.snapshot())
        if deny:
            self.assertEqual("deny", json.loads(reference[1])["hookSpecificOutput"]["permissionDecision"])
        if warning:
            self.assertIn(warning, reference[1])
        if native:
            self.assertEqual(SILENT, reference)
        self.assertEqual(reference, self.call(event, **env))
        self.assertEqual(before, self.snapshot())

    def test_claude(self):
        self.admit()
        self.parity(self.event(), native=True)
        self.parity(self.event("Write", "src/model.rs"), native=True)
        self.parity(self.event("Write", "src/new.py"), native=True)

    def test_codex_linked(self):
        # Synthetic linked metadata in the fixture, no Git worktree operations.
        common = self.base / "common"
        (self.project / ".git").rename(common)
        git = common / "worktrees/topic"
        git.mkdir(parents=True)
        marker = self.project / ".git"
        marker.write_text(f"gitdir: {git}\n")
        (git / "commondir").write_text("../..\n")
        (git / "gitdir").write_text(f"{marker}\n")
        (git / "HEAD").write_text("ref: refs/heads/topic/edit\n")
        write(self.policy, dict(self.policy_data, require_linked_worktree=True))
        self.admit("codex")
        self.parity(self.event(path="src/model.rs"), native=True)
        self.parity(self.event("Write"), native=True)
        (git / "HEAD").write_text("ref: refs/heads/stable\n")
        self.check_path(self.event())

    def test_core_profile_with_transcript(self):
        from support.core_profile_setup import _render_core_checklist_block

        self.admit("codex", delivered=False)
        transcript = self.base / "synthetic.jsonl"
        transcript.write_text("{}\n")
        event = self.event(transcript_path=str(transcript))
        self.parity(event, native=True, MORU_WORKFLOW_PROFILE="core")
        self.check_path(event)
        (self.project / "AGENTS.md").write_text(_render_core_checklist_block(PROJECT))
        self.parity(event, native=True)
        self.check_path(event, MORU_WORKFLOW_PROFILE="standard")
        self.check_path(dict(event, transcript_path=[]))

    def test_first_delivery_is_replayed_before_any_effect(self):
        self.admit(delivered=False)
        event = self.event()
        self.check_path(event)
        reference = self.call(event, backend="python")
        expected = self.snapshot()
        for name in ("required-docs-delivered.json", "required-docs-delivered.json.lock"):
            self.evidence.with_name(name).rename(self.base / name)
        self.assertEqual(reference, self.call(event))
        self.assertEqual(expected, self.snapshot())
        self.check_path(event, native=True)

    def test_denials(self):
        self.admit("codex")
        self.data["execution_mode"]["read_only"] = True
        write(self.evidence, self.data)
        self.parity(self.event(), deny=True)
        self.data["execution_mode"]["read_only"] = False
        write(self.evidence, self.data)
        self.parity(self.event("Write", ".env"), deny=True, MORU_SCOPE_FIREWALL="1")
        self.parity(self.event(), deny=True, MORU_SCOPE_FIREWALL="1", MORU_FORBIDDEN_SCOPE="src/*")
        self.head.write_text("ref: refs/heads/main\n")
        self.parity(self.event(), deny=True)

    def test_claude_read_route_and_leader_replay(self):
        self.admit()
        write(self.state / "hq/owner.json", dict(schema=1, kind="leader", state="running",
                                                 sessionId="synthetic-leader"))
        self.parity(self.event(), deny=True, MORU_SESSION_ID="synthetic-leader")
        self.data["route"]["command"] = "analysis"
        write(self.evidence, self.data)
        registry = json.loads(self.registry.read_text())
        registry["runs"][0]["command"] = "analysis"
        write(self.registry, registry)
        self.parity(self.event(), deny=True)

    def test_entry_required_activity_and_missing_run(self):
        self.admit("codex")
        write(self.policy, dict(self.policy_data, require_workflow_entry=True))
        event = self.event()
        self.check_path(event)
        reference = self.call(event, backend="python")
        self.assertEqual(SILENT, reference)
        expected = self.snapshot()
        activity = self.state / "claude-pretool-gate"
        index = self.base / "state/claude-session-projects"
        self.assertEqual(b"", (activity / f"{SESSION}.edited").read_bytes())
        self.assertEqual(str(self.project) + "\n", (index / SESSION).read_text())
        activity.rename(self.base / "activity")
        index.rename(self.base / "index")
        self.assertEqual(reference, self.call(event))
        self.assertEqual(expected, self.snapshot())
        write(self.registry, dict(schema_version=1, runs=[]))
        self.parity(event, deny=True)

    def test_malformed_and_unsupported(self):
        self.admit()
        self.parity(b"{bad", warning=b"JSONDecodeError")
        for event in [b"[]", b"\n", dict(self.event(), tool_input=None)]:
            self.parity(event)
        for tool in ("MultiEdit", "NotebookEdit", "apply_patch", "Agent", "Task", "Workflow"):
            self.check_path(self.event(tool))

    def test_paths_and_claims(self):
        self.admit()
        (self.project / "link.rs").symlink_to(self.source)
        (self.project / "alias").symlink_to(self.source.parent)
        for path in (".env", ".env.example", "secrets.py", "template.ts", "src/../other.rs",
                     "../outside.rs", "link.rs", "alias/model.rs", ".moru/state.py"):
            with self.subTest(path=path):
                self.check_path(self.event("Write", path))
        write(self.state / "claims/foreign.json", dict(path="src", holder="other",
              since="2026-01-01T00:00:00Z", expires="2099-01-01T00:00:00Z"))
        self.parity(self.event())

    def test_nested_and_symlinked_state(self):
        self.admit()
        (self.source.parent / ".git").mkdir()
        self.check_path(self.event())
        self.evidence.rename(self.base / "evidence")
        self.evidence.symlink_to(self.base / "evidence")
        self.check_path(self.event("Write", "notes.md"))

    def test_unsettled_state(self):
        self.admit()
        event = self.event()
        original = json.loads(self.registry.read_text())
        run = original["runs"][0]
        for rows in [[], [run, run], [dict(run, state="paused")], [dict(run, resume_generation=1)],
                     [dict(run, evidence_key="0" * 64)], [dict(run, project_id="0" * 64)]]:
            write(self.registry, dict(original, runs=rows))
            self.check_path(event)
        write(self.registry, original)
        with (self.state / ".state.lock.lock").open() as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.check_path(event)
        for data in [dict(self.data, runtime_session={"runtime": "claude", "session_id": "other"}),
                     dict(self.data, route=dict(self.data["route"], command="analysis")),
                     dict(self.data, route=dict(self.data["route"], blocking=["unresolved"])),
                     dict(self.data, execution_snapshot={})]:
            write(self.evidence, data)
            self.check_path(event)
        write(self.evidence, self.data)
        os.utime(self.evidence, (1, 1))
        self.check_path(event)
        self.evidence.write_bytes(b"{")
        self.check_path(event)

    def test_policy_and_environment(self):
        self.admit()
        for env in (dict(MORU_WORKER_EVIDENCE="other"), dict(MORU_CLAUDE_GATE="0"),
                    dict(MORU_CLAUDE_GATE_MAX_AGE_SECONDS="0"), dict(MORU_PRETOOL_RUNTIME="codex")):
            self.check_path(self.event(), **env)
        for extra in (dict(require_linked_worktree=True), dict(require_workflow_entry=True),
                      dict(require_ticketed_product_branch=True), dict(protected_branches=["topic/edit"]),
                      dict(protected_branches=["\x1c"]), dict(schema_version=2)):
            write(self.policy, dict(self.policy_data, **extra))
            self.check_path(self.event())


def benchmark():
    for runtime in RUNTIMES:
        case = NativePretoolEdits()
        try:
            case.setUp()
            case.admit(runtime)
            for tool in ("Edit", "Write"):
                payload = case.event(tool)
                case.parity(payload, native=True)
                samples = {"auto": [], "python": []}
                for i in range(12):
                    for backend in (list(samples) if i % 2 == 0 else reversed(samples)):
                        start = time.perf_counter_ns()
                        outcome = case.call(payload, backend=backend)
                        samples[backend].append((time.perf_counter_ns() - start) / 1e6)
                        case.assertEqual(SILENT, outcome)
                print(runtime, tool, "median ms", {k: round(statistics.median(v), 3)
                                                    for k, v in samples.items()}, flush=True)
        finally:
            case.doCleanups()


if __name__ == "__main__":
    if sys.argv[1:] == ["--benchmark"]:
        benchmark()
    else:
        unittest.main()
