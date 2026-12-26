"""Exact Claude edit checkpoint parity through the generated launcher, in a private HOME."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_native_pretool_edits as edits
from native_pretool_support import encode, environment, result
from agent_continuation_checkpoint import write_continuation_checkpoint
from agent_continuation_packet import canonical_packet_bytes
from agent_execution_capsule_state import PREFLIGHT_SNAPSHOT_SCHEMA_VERSION
from test_agent_continuation_checkpoint import initialize_git

PRE = "claude-pretool-gate"
POST = "claude-continuation-hook"
CODEX = "codex-pretool-gate"
# No durations or random identifiers in these packets. The hashed tool id,
# generation, binding, worktree identities and every other byte must match.
TIMES = (("updated_at",), ("checkpoint", "mutation_pending", "started_at"))


class CheckpointImports(unittest.TestCase):
    def test_unbound_gate_read_skips_org_and_receipt_writer(self):
        # Start clean so earlier tests cannot mask either import.
        code = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from agent_continuation_checkpoint import first_unfinished_checkpoint
assert first_unfinished_checkpoint(Path("preflight.json")) == "verify"
assert "org_layer" not in sys.modules
assert "agent_execution_capsule_docs" not in sys.modules
"""
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "home").mkdir()
            edits.write(base / "preflight.json", {"route": {"gates": ["verify"]}})
            env = dict(environment(base), MORU_LAUNCHER_BACKEND="python")
            subprocess.run([sys.executable, "-I", "-B", "-c", code, str(edits.PROJECT / "scripts")],
                           cwd=base, env=env, check=True, timeout=30)


class ClaudeEditCheckpoint(unittest.TestCase):
    def setUp(self):
        case = self.case = edits.NativePretoolEdits()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.required()
        case.admit()
        case.data["rules"] = str(case.project)
        case.data["execution_snapshot"].update(schema_version=PREFLIGHT_SNAPSHOT_SCHEMA_VERSION, required_docs=[])
        edits.write(case.evidence, case.data)
        self.env = environment(case.base)
        with patch.dict(os.environ, dict(self.env, MORU_LAUNCHER_BACKEND="python"), clear=True):
            initialize_git(case.project)
            write_continuation_checkpoint(
                project=case.project, rules=case.project, run_id=case.evidence.parent.name,
                kind="initial", binding_path=case.evidence, work={"objective": "Synthetic edit"},
            )
        self.packet = case.evidence.with_name("continuation.json")
        self.baseline = case.evidence.with_name(".mutation-baseline.json")
        case.transcript.write_bytes(b'{"type":"assistant"}\n')
        self.event = case.event(transcript_path=str(case.transcript))
        # Pass through to the real binary. Count entry, Python replay, and
        # any nested native invocation without recording arguments or input.
        binary = case.launcher.with_name("moru-hook-native")
        binary.rename(case.base / "native")
        binary.write_text(
            '#!/bin/sh\ncase "$2" in\n'
            '  claude-pretool-gate|codex-pretool-gate|claude-continuation-hook) printf N >> "$HOME/entries";;\n'
            '  *) printf X >> "$HOME/entries";;\nesac\nexec "$HOME/../native" "$@"\n'
        )
        binary.chmod(0o700)
        self.calls = case.base / "home/entries"
        self.bin = case.base / "count"
        self.bin.mkdir()
        spy = self.bin / "python3"
        spy.write_text('#!/bin/sh\nprintf P >> "$HOME/entries"\nexec "$INTERPRETER" "$@"\n')
        spy.chmod(0o700)

    def normalized(self, raw):
        data = json.loads(raw)
        for path in TIMES:
            obj = data
            for key in path[:-1]:
                obj = obj[key]
            if obj is None:
                continue
            stamp = obj[path[-1]]
            self.assertRegex(stamp, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{6})?\+00:00$")
            self.assertEqual(datetime.fromisoformat(stamp).utcoffset(), timedelta())
            field = f'"{path[-1]}":"{stamp}"'.encode()
            self.assertEqual(1, raw.count(field))
            raw = raw.replace(field, f'"{path[-1]}":"UTC"'.encode())
        return raw

    def snapshot(self):
        case = self.case
        files = case.snapshot()
        key = str(self.packet.relative_to(case.base))
        files[key] = self.normalized(files[key])
        return {name: ((case.base / name).stat().st_mode, data) for name, data in files.items()}

    def invoke(self, alias, event, backend):
        case = self.case
        self.calls.write_bytes(b"")
        env = dict(self.env, MORU_LAUNCHER_BACKEND=backend,
                   INTERPRETER=sys.executable, PATH=str(self.bin) + os.pathsep + self.env["PATH"])
        done = subprocess.run([case.launcher, alias], cwd=case.project, env=env, timeout=60,
                              input=encode(event), capture_output=True)
        self.assertEqual(b"NP" if backend == "auto" else b"P", self.calls.read_bytes())
        return result(done)

    def parity(self, alias, event):
        case = self.case
        # Verify untouched raw replay before running the Python owner.
        case.alias = alias
        case.check_path(event)
        with tempfile.TemporaryDirectory(dir=case.base) as directory:
            roots = case.state, case.base / "state"
            for root in roots:
                if root.exists():
                    shutil.copytree(root, Path(directory) / root.name)
            expected = self.invoke(alias, event, "python")
            files = self.snapshot()
            for root in roots:
                if root.exists():
                    root.rename(Path(directory) / ("after-" + root.name))
                saved = Path(directory) / root.name
                if saved.exists():
                    saved.rename(root)
            self.assertEqual(expected, self.invoke(alias, event, "auto"))
            self.assertEqual(files, self.snapshot())
            return expected

    def test_edit_checkpoint(self):
        self.assertEqual(edits.SILENT, self.parity(PRE, self.event))
        packet = json.loads(self.packet.read_bytes())
        self.assertEqual(1, packet["generation"])
        pending = packet["checkpoint"]["mutation_pending"]
        self.assertEqual(("update", ["src/model.rs"]), (pending["kind"], pending["paths"]))
        self.assertEqual(1, json.loads(self.baseline.read_bytes())["packet_generation"])
        self.assertEqual(0o600, self.packet.stat().st_mode & 0o777)
        self.assertEqual(0o600, self.baseline.stat().st_mode & 0o777)
        self.assertTrue(self.case.edited.is_file())
        self.assertIn(str(self.case.project), self.case.index.read_text())
        # Duplicate tool ids are idempotent.
        before = self.packet.read_bytes()
        self.assertEqual(edits.SILENT, self.parity(PRE, self.event))
        self.assertEqual(before, self.packet.read_bytes())

    def test_write_checkpoint(self):
        event = self.case.event("Write", "src/new.py", transcript_path=str(self.case.transcript))
        self.assertEqual(edits.SILENT, self.parity(PRE, event))
        pending = json.loads(self.packet.read_bytes())["checkpoint"]["mutation_pending"]
        self.assertEqual(("create", ["src/new.py"]), (pending["kind"], pending["paths"]))
        self.assertEqual(f"{self.case.project}/src/new.py\n", self.case.budget.read_text())

    def test_untrusted_predecessor(self):
        bad = json.loads(self.packet.read_bytes())
        bad["checkpoint"]["mutation_count"] = -1
        self.packet.write_bytes(canonical_packet_bytes(bad))
        self.refused()

    def test_insecure_packet(self):
        self.packet.chmod(0o644)
        self.refused()

    def test_foreign_owner(self):
        registry = json.loads(self.case.registry.read_bytes())
        registry["runs"][0]["owner"] = {"pid": 0, "start_token": "synthetic"}
        edits.write(self.case.registry, registry)
        self.refused()

    def refused(self):
        # The first denial can write a timestamped lesson. Check the exact
        # repeated outcome and ensure neither attempt publishes a checkpoint.
        before = self.packet.read_bytes()
        first = self.invoke(PRE, self.event, "python")
        outcome = self.parity(PRE, self.event)
        self.assertEqual(first, outcome)
        self.assertEqual("deny", json.loads(outcome[1])["hookSpecificOutput"]["permissionDecision"])
        self.assertEqual(before, self.packet.read_bytes())
        self.assertFalse(self.baseline.exists())
        self.assertFalse(self.case.edited.exists())
        self.assertFalse(self.case.index.exists())

    def test_unignored_sidecar(self):
        (self.case.project / ".gitignore").write_text(".moru/runs/*/continuation.json\n")
        self.refused()

    def test_malformed_edit(self):
        self.event["tool_input"] = None
        self.refused()

    def codex_patch(self):
        self.case.data["runtime_session"]["runtime"] = "codex"
        edits.write(self.case.evidence, self.case.data)
        body = "*** Begin Patch\n*** Update File: src/model.rs\n@@\n-before\n+after\n*** End Patch\n"
        return dict(self.event, tool_name="apply_patch", tool_input={"input": body})

    def test_codex_patch_replay(self):
        event = self.codex_patch()
        packet = self.packet.read_bytes()
        for tool in ("apply_patch", "ApplyPatch"):
            with self.subTest(tool=tool):
                self.assertEqual(edits.SILENT, self.parity(CODEX, dict(event, tool_name=tool)))
                self.assertTrue(self.case.edited.is_file())
                self.assertEqual(packet, self.packet.read_bytes())

    def test_codex_read_only_replay(self):
        event = self.codex_patch()
        self.case.data["execution_mode"]["read_only"] = True
        edits.write(self.case.evidence, self.case.data)
        packet = self.packet.read_bytes()
        for request in (event, self.event, self.case.event("Write", "src/new.py")):
            with self.subTest(tool=request["tool_name"]):
                first = self.invoke(CODEX, request, "python")
                self.assertEqual(first, self.parity(CODEX, request))
                self.assertEqual("deny", json.loads(first[1])["hookSpecificOutput"]["permissionDecision"])
                self.assertEqual(packet, self.packet.read_bytes())
                self.assertFalse(self.case.edited.exists())
                self.assertFalse(self.case.budget.exists())

    def completed(self, event, target, role):
        original = json.loads(self.packet.read_bytes())
        original["work"]["verification"] = [
            dict(id="before_edit", kind="unit", result="success", evidence_sha256="a" * 64,
                 completed_at="2026-08-13T00:00:00+00:00")
        ]
        self.packet.write_bytes(canonical_packet_bytes(original))
        self.assertEqual(edits.SILENT, self.invoke(PRE, event, "auto"))
        pending = json.loads(self.packet.read_bytes())
        self.assertEqual(original["work"]["verification"], pending["work"]["verification"])
        self.assertTrue(self.baseline.is_file())
        target.write_text("after\n")
        post = dict(event, hook_event_name="PostToolUse")
        self.assertEqual(edits.SILENT, self.parity(POST, post))
        packet = json.loads(self.packet.read_bytes())
        self.assertEqual(2, packet["generation"])
        self.assertIsNone(packet["checkpoint"]["mutation_pending"])
        self.assertFalse(self.baseline.exists())
        self.assertEqual([], packet["work"]["verification"])
        self.assertNotEqual(pending["drift"]["project"]["worktree_fingerprint"],
                            packet["drift"]["project"]["worktree_fingerprint"])
        self.assertEqual([{"path": str(target.relative_to(self.case.project)), "role": role}],
                         packet["work"]["changed_scope"])

    def test_edit_completed(self):
        self.completed(self.event, self.case.source, "modified")

    def test_write_completed(self):
        event = self.case.event("Write", "src/new.py", transcript_path=str(self.case.transcript))
        self.completed(event, self.case.project / "src/new.py", "created")

    def test_refused_completion(self):
        # A tool that has already run is never blocked. Mismatches must
        # leave the pending edit intact for reconciliation.
        self.assertEqual(edits.SILENT, self.invoke(PRE, self.event, "auto"))
        self.case.source.write_text("after\n")
        post = dict(self.event, hook_event_name="PostToolUse")
        before = self.snapshot()
        for foreign in (dict(post, tool_use_id="other"), dict(post, tool_input=None)):
            self.assertEqual(edits.SILENT, self.parity(POST, foreign))
            self.assertEqual(before, self.snapshot())
        (self.case.source.parent / "unrelated.py").write_text("extra\n")
        self.assertEqual(edits.SILENT, self.parity(POST, post))
        self.assertEqual(before, self.snapshot())

    def test_missing_baseline(self):
        self.assertEqual(edits.SILENT, self.invoke(PRE, self.event, "auto"))
        self.case.source.write_text("after\n")
        self.baseline.rename(self.case.base / "saved")
        before = self.snapshot()
        self.assertEqual(edits.SILENT, self.parity(POST, dict(self.event, hook_event_name="PostToolUse")))
        self.assertEqual(before, self.snapshot())

    def test_failed_edit(self):
        self.assertEqual(edits.SILENT, self.invoke(PRE, self.event, "auto"))
        failed = dict(self.event, hook_event_name="PostToolUseFailure")
        self.assertEqual(edits.SILENT, self.parity(POST, failed))
        packet = json.loads(self.packet.read_bytes())
        self.assertIsNone(packet["checkpoint"]["mutation_pending"])
        self.assertEqual([], packet["work"]["changed_scope"])
        self.assertFalse(self.baseline.exists())


if __name__ == "__main__":
    unittest.main()
