"""Generated pretool callbacks using a queued debug or release launcher and isolated state."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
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
        for profile in ("debug", "release"):
            candidate = target / profile / "moru-native-launcher"
            if not candidate.is_file():
                continue
            self.launcher.write_text(_launcher_script_text(native=True))
            if binary.exists():
                binary.rename(self.base / "unused-launcher")
            binary.symlink_to(candidate.resolve())
            break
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
        self.activity = self.state / "claude-pretool-gate"
        self.edited = self.activity / f"{SESSION}.edited"
        self.budget = self.activity / f"{SESSION}.newfiles"
        self.index = self.base / "state/claude-session-projects" / SESSION
        self.transcript = self.base / "synthetic.jsonl"

    def admit(self, runtime="claude", *, delivered=True):
        from agent_run_registry import register_run

        self.alias = f"{runtime}-pretool-gate"
        self.registry = self.state / "run-registry.json"
        self.evidence = self.state / "runs" / ("a" * 32) / "preflight.json"
        self.words = self.evidence.with_name("compaction-user-words.json")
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
        markers = [p for p in (self.edited, self.words, self.budget, self.index) if p.is_file()]
        stats = [p.stat().st_mtime_ns for p in markers]
        self.calls.write_bytes(b"")
        actual = self.call(raw, PATH=str(self.base), **env)
        self.assertEqual((SILENT, b"") if native else ((73, raw, b""), b"x"),
                         (actual, self.calls.read_bytes()))
        self.assertEqual(before, self.snapshot())
        self.assertEqual(stats, [p.stat().st_mtime_ns for p in markers])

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

    def required(self, **extra):
        write(self.policy, dict(self.policy_data, require_workflow_entry=True, **extra))

    def effects(self, event, *, note=None, **env):
        # Run both backends from identical bytes at identical absolute paths.
        if note:
            self.check_path(event, **env)
        with tempfile.TemporaryDirectory(dir=self.base) as backup:
            roots = self.state, self.base / "state"
            for root in roots:
                if root.exists():
                    shutil.copytree(root, Path(backup) / root.name)
            expected = self.call(event, backend="python", **env)
            if note:
                self.assertIn(note, expected[1])
            else:
                self.assertEqual(SILENT, expected)
            files = self.snapshot()
            for root in roots:
                if root.exists():
                    root.rename(Path(backup) / ("after-" + root.name))
                saved = Path(backup) / root.name
                if saved.exists():
                    saved.rename(root)
            self.calls.write_bytes(b"")
            previous = self.words.stat().st_ino if self.words.exists() else None
            actual = self.call(event, **env) if note else self.call(event, PATH=str(self.base), **env)
            self.assertEqual(expected, actual)
            if previous is not None and "transcript_path" in event:
                self.assertNotEqual(previous, self.words.stat().st_ino)
            self.assertEqual(b"", self.calls.read_bytes())
            self.assertEqual(files, self.snapshot())

    def test_explicit_firewall_root(self):
        self.admit()
        flags = dict(MORU_SCOPE_FIREWALL="1", MORU_PROJECT_ROOT=str(self.project),
                     MORU_OWNED_SCOPE="docs,src/*")
        self.parity(self.event(), native=True, **flags)
        self.parity(self.event(), deny=True, MORU_FORBIDDEN_SCOPE="src/[a-z]*", **flags)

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
        self.required(require_linked_worktree=True)
        self.transcript.write_bytes(b"{}\n")
        self.effects(self.event(transcript_path=str(self.transcript)))
        self.effects(self.event("Write", "src/other.rs", transcript_path=str(self.transcript)))
        (git / "HEAD").write_text("ref: refs/heads/stable\n")
        self.parity(self.event(), deny=True)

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
        self.required()
        self.data["execution_mode"]["read_only"] = True
        write(self.evidence, self.data)
        self.parity(self.event(), deny=True)
        flags = dict(MORU_SCOPE_FIREWALL="1", MORU_PROJECT_ROOT=str(self.project),
                     MORU_FORBIDDEN_SCOPE="src/*")
        self.parity(self.event(), deny=True, **flags)
        self.assertNotIn(b"forbidden_scope", self.call(self.event(), **flags)[1])
        self.data["execution_mode"]["read_only"] = False
        write(self.evidence, self.data)
        self.parity(self.event("Write", ".env"), deny=True, MORU_SCOPE_FIREWALL="1")
        self.parity(self.event(), deny=True, MORU_SCOPE_FIREWALL="1", MORU_FORBIDDEN_SCOPE="src/*")
        self.head.write_text("ref: refs/heads/main\n")
        self.parity(self.event(), deny=True)

    def test_nearest_hq_owner_for_reads_and_edits(self):
        self.admit()
        owner = self.state / "hq/owner.json"
        other = dict(schema=1, kind="leader", state="running", sessionId="other")
        same = dict(other, sessionId=SESSION)
        outer = self.base / ".moru/hq/owner.json"
        write(outer, same)

        def compare(label, *, native=False, deny=False, session=SESSION):
            for event in (request(self.project, "ls"), self.event()):
                with self.subTest(case=label, tool=event["tool_name"]):
                    # The running leader's proven read is native, its edit is not.
                    read = deny and event["tool_name"] == "Bash"
                    self.parity(event, native=native or read, deny=deny and event["tool_name"] == "Edit",
                                MORU_SESSION_ID=session)

        write(owner, other)
        compare("nearest differs", native=True)
        compare("stripped different", native=True, session="\x1c" + SESSION + "\u3000")
        write(outer, other)
        write(owner, same)
        compare("nearest matches", deny=True)
        compare("stripped same", deny=True, session="\x1c" + SESSION + "\u3000")
        for label, fields in (("state", dict(state="paused")), ("schema", dict(schema=2)),
                              ("kind", dict(kind="worker")), ("missing", {}),
                              ("type", dict(sessionId=42)), ("blank", dict(sessionId=" ")),
                              ("padded owner", dict(sessionId=" " + SESSION))):
            data = dict(other, **fields)
            if not fields:
                del data["sessionId"]
            write(owner, data)
            compare(label)
        owner.write_text("{")
        compare("broken")
        owner.write_text(json.dumps(other).ljust(16384))
        compare("limit", native=True)
        owner.write_text(json.dumps(other).ljust(16385))
        compare("oversize")
        owner.unlink()
        outer.chmod(0)
        try:
            compare("unreadable")
        finally:
            outer.chmod(0o600)
        owner.symlink_to(outer)
        compare("file link")
        owner.unlink()
        owner.parent.rmdir()
        owner.parent.symlink_to(outer.parent)
        compare("folder link")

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
        self.required()
        event = self.event()
        self.effects(event)
        self.assertEqual(b"", self.edited.read_bytes())
        self.assertEqual(str(self.project) + "\n", self.index.read_text())
        os.utime(self.edited, (1, 1))
        self.effects(self.event("Write"))
        self.assertGreater(self.edited.stat().st_mtime, 1)
        self.assertFalse(self.budget.exists())
        write(self.registry, dict(schema_version=1, runs=[]))
        self.parity(event, deny=True)

    def test_new_file_accounting(self):
        self.admit("codex")
        self.required()
        self.index.parent.mkdir(parents=True)
        self.index.write_bytes(b"/synthetic/sibling\r\n")
        self.effects(self.event("Write", "notes.md"))
        self.effects(self.event("Write", "src/core.rs"), MORU_WORKFLOW_PROFILE="core")
        self.assertFalse(self.budget.exists())
        for name in ("src/one.py", "src/one.py", "src/two.rs"):
            self.effects(self.event("Write", name))
        self.assertEqual(f"{self.project}/src/one.py\n{self.project}/src/two.rs\n", self.budget.read_text())
        self.assertEqual(f"/synthetic/sibling\r\n{self.project}\n".encode(), self.index.read_bytes())

    def test_project_in_state_directory(self):
        # Mirror the usual managed project path without creating a real worktree.
        nested = self.base / "primary/.moru/worktrees/task"
        nested.parent.mkdir(parents=True)
        self.project.rename(nested)
        self.project = nested
        self.state = nested / ".moru"
        self.policy = nested / ".agents/shared/worktree-policy.json"
        self.admit("codex")
        self.required()
        self.effects(self.event("Write", "src/add.py"))
        self.assertTrue((self.state / "claude-pretool-gate" / f"{SESSION}.edited").exists())
        self.assertFalse((self.state / "claude-pretool-gate" / f"{SESSION}.newfiles").exists())

    def test_entry_denials(self):
        self.admit("codex")
        write(self.policy, [1, False, ["main"], True])
        self.parity(self.event(), deny=True)
        self.required(require_linked_worktree=True)
        self.parity(self.event(), deny=True)
        self.required(require_ticketed_product_branch=True, ticket_key_pattern=r"TASK-\d+",
                      product_path_prefixes=["src/"], product_file_names=["model.rs"], product_suffixes=[".rs"])
        self.parity(self.event(), deny=True)
        self.required()
        self.parity(dict(self.event(), session_id="other"), deny=True)
        self.activity.mkdir(exist_ok=True)
        self.budget.write_text("".join(f"file{i}.py\n" for i in range(20)))
        # A resolved HEAD keeps the initial-build exception out of this test.
        ref = self.project / ".git/refs/heads/topic/edit"
        ref.parent.mkdir(parents=True)
        ref.write_text("a" * 40 + "\n")
        self.parity(self.event("Write", "src/overflow.py"), deny=True)
        os.utime(self.evidence, (1, 1))
        self.parity(self.event(), deny=True)

    def test_standard_transcript(self):
        self.admit()
        self.transcript.write_bytes(b'{"type":"assistant"}\n')
        event = self.event(transcript_path=str(self.transcript))
        self.effects(event)
        prior = self.transcript.stat().st_size
        write(self.evidence.with_name("required-docs-delivered.json"),
              dict(transcript_bytes=prior, redeliveries=1, delivered=["synthetic.md"]))
        state = dict(offset=prior, boundaries=1, answered=1, words=["한글", "synthetic"], before=[])
        write(self.words, state)
        self.check_path(event)
        self.words.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        with self.transcript.open("ab") as output:
            output.write(b'{"type":"user","message":{"content":[{"type":"tool_result"}]}}\n')
        self.effects(event)
        self.assertEqual(self.transcript.stat().st_size, json.loads(self.words.read_text())["offset"])
        self.required()
        # The Claude pre-mutation checkpoint can veto an otherwise admitted edit.
        self.check_path(event)
        self.check_path(self.event("Write", "src/one.py", transcript_path=str(self.transcript)))

    def test_no_partial_delivery_or_activity(self):
        self.admit("codex")
        self.required()
        event = self.event("Write", "src/new.py", transcript_path=str(self.transcript))
        self.check_path(event)
        for tail in (b'{"type":"compacted"}\n', b'{"type":"user"}\n', b'{"type":"CHECKPOINT"}\n', b'{}'):
            self.transcript.write_bytes(tail)
            self.check_path(event)
        self.transcript.write_bytes(b"{}\n")
        with self.evidence.with_name("required-docs-delivered.json.lock").open() as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.check_path(event)
        write(self.words, dict(offset=0, boundaries=1, answered=0, words=[], before=["synthetic"]))
        self.check_path(event)
        self.words.write_bytes(b"{")
        self.check_path(event)
        self.words.rename(self.base / "malformed")
        self.words.with_suffix(".json.tmp").touch()
        self.check_path(event)

    def test_pending_note(self):
        self.admit("codex")
        self.required()
        self.transcript.write_bytes(b'{"type":"compacted"}\n')
        event = self.event(transcript_path=str(self.transcript))
        write(self.words, dict(offset=0, boundaries=0, answered=0, words=["synthetic"], before=[]))
        self.effects(event, note=b"compacted")
        self.assertTrue(self.edited.exists())

    def test_unsettled_entry_with_transcript(self):
        self.admit("codex")
        self.required()
        self.transcript.write_bytes(b"{}\n")
        event = self.event("Write", "src/add.py", transcript_path=str(self.transcript))
        with (self.state / ".run-registry.json.lock").open() as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.check_path(event)
        logical = self.state / ".state.lock"
        logical.symlink_to(self.base / "other")
        self.check_path(event)
        logical.rename(self.base / "logical-link")
        self.source.with_name("alias.rs").symlink_to(self.source)
        for path in ("src/alias.rs", "src/template.py", ".env", "../other.rs"):
            self.check_path(self.event("Write", path, transcript_path=str(self.transcript)))
        marker = self.evidence.with_name("required-docs-delivered.json")
        marker.rename(self.base / "initial")
        self.check_path(event)
        write(marker, dict(transcript_bytes=100, redeliveries=0, delivered=[]))
        self.check_path(event)
        marker.write_bytes(b"{")
        self.check_path(event)

    def test_disposable_checkout(self):
        self.admit("codex")
        self.required()
        with (self.project / ".git/config").open("a") as config:
            config.write('[remote "synthetic"]\n\turl = https://example.invalid/synthetic.git\n')
        self.parity(self.event())

    def test_unsafe_records_and_claims(self):
        self.admit("codex")
        self.required()
        self.transcript.write_bytes(b"{}\n")
        event = self.event("Write", "src/new.py", transcript_path=str(self.transcript))
        self.activity.mkdir()
        self.index.parent.mkdir(parents=True)
        for i, path in enumerate((self.words, self.edited, self.budget, self.index)):
            path.symlink_to(self.source)
            self.check_path(event)
            path.rename(self.base / f"link-{i}")
        os.link(self.source, self.edited)
        self.check_path(event)
        self.edited.rename(self.base / "hardlink")
        self.assertEqual("before\n", self.source.read_text())
        claim = hashlib.sha1(b"src").hexdigest() + ".json"
        write(self.state / "claims" / claim, dict(path="src", holder="other",
              since="2026-01-01T00:00:00Z", expires="2099-01-01T00:00:00Z"))
        self.check_path(event)

    def test_late_decline_preserves_records(self):
        self.admit("codex")
        self.required()
        self.transcript.write_bytes(b"{}\n")
        event = self.event("Write", "src/add.py", transcript_path=str(self.transcript))
        self.effects(event)
        self.transcript.write_bytes(b'{}\n{"type":"compacted"}\n')
        self.check_path(event)
        self.transcript.write_bytes(b"{}\n")
        self.check_path(event, MORU_CODEX_GATE_NEW_FILE_BUDGET="1")
        self.check_path(dict(event, agent_id="synthetic-worker"))
        self.check_path(event, MORU_WORKFLOW_PROFILE="unknown")
        (self.activity / f"{SESSION}.sprawl-ack").touch()
        self.check_path(event)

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
        self.admit("codex")
        self.required()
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
            if runtime == "codex":
                case.required()
            case.transcript.write_bytes(b'{"type":"assistant"}\n')
            for tool in ("Edit", "Write"):
                target = "src/new.py" if tool == "Write" else case.source
                payload = case.event(tool, target, transcript_path=str(case.transcript))
                case.effects(payload)
                samples = {"auto": [], "python": []}
                for i in range(12):
                    for backend in (list(samples) if i % 2 == 0 else reversed(samples)):
                        # Each new-file sample must append its own budget record.
                        if case.budget.exists():
                            case.budget.rename(case.base / f"budget-{i}-{backend}")
                        start = time.perf_counter_ns()
                        outcome = case.call(payload, backend=backend)
                        samples[backend].append((time.perf_counter_ns() - start) / 1e6)
                        case.assertEqual(SILENT, outcome)
                        if runtime == "codex" and tool == "Write":
                            case.assertEqual(f"{case.project}/{target}\n", case.budget.read_text())
                print(runtime, "entry" if runtime == "codex" else "waiver", tool, "12 pairs median ms",
                      {k: round(statistics.median(v), 3) for k, v in samples.items()}, flush=True)
        finally:
            case.doCleanups()


if __name__ == "__main__":
    if sys.argv[1:] == ["--benchmark"]:
        benchmark()
    else:
        unittest.main()
