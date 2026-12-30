"""Claude's silent pre-mutation gate compared to the Python owner at the same paths."""
import fcntl
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

import test_native_claude_interactive as interactive
from native_pretool_support import encode, environment
from test_native_claude_active import files, linked
from test_native_pretool_edits import SESSION, SILENT, write
from test_native_pretool_patch import PatchFixture
from agent_continuation_checkpoint import binding_record


def canonical(path, obj):
    path.write_bytes(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())


def state(c):
    captured = files(c)
    for key, (mode, raw) in list(captured.items()):
        if raw and key.parts[0] == "state" and key.suffix == ".json":
            # A retry that denies records a lesson and updates its index.
            captured[key] = mode, re.sub(rb'"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{6})?\+00:00"',
                                         b'"UTC"', raw)
        if raw and key.name == "continuation.json":
            packet = json.loads(raw)
            for stamp in [packet["updated_at"], (packet["checkpoint"]["mutation_pending"] or {}).get("started_at")]:
                if stamp:
                    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{6})?\+00:00", stamp)
                    raw = raw.replace(stamp.encode(), b"UTC")
            captured[key] = mode, raw
    return captured


class Opening(PatchFixture):
    def prepare(self, layout=False, generation=0, create=False):
        c = self.c = self.case
        if layout:
            linked(c)
        self.peer = interactive.bind(self, "claude", generation)
        packet = json.loads(self.packet.read_bytes())
        packet["binding"] = binding_record(c.evidence, c.data)
        canonical(self.packet, packet)
        c.alias = "claude-pretool-gate"
        self.payload = c.event("Write" if create else "Edit",
                               c.source.with_name("new.py") if create else c.source,
                               transcript_path=str(c.transcript))
        self.raw = b" \n" + encode(self.payload) + b"\t"
        self.env = dict(PATH=str(c.base) + os.pathsep + os.environ["PATH"], MORU_AUTO_WORK_START="0")
        self.worker_env = {}
        return c

    def worker(self):
        c = self.c
        registry = json.loads(c.registry.read_bytes())
        for row in registry["runs"][1:]:
            row["state"] = "cancelled"
        write(c.registry, registry)
        self.worker_env = interactive.active.adopt(c, "claude")
        self.env.update(self.worker_env)
        return c

    def save(self):
        c = self.c
        roots = [c.state, c.base / "state"]
        temp = tempfile.TemporaryDirectory(dir=c.base)
        self.addCleanup(temp.cleanup)
        for path in roots:
            if path.exists():
                shutil.copytree(path, Path(temp.name) / path.name)

        def reset():
            for path in roots:
                if path.exists():
                    shutil.rmtree(path)
                source = Path(temp.name) / path.name
                if source.exists():
                    shutil.copytree(source, path)
        return reset

    def decline(self, payload=None, **env):
        c = self.c
        raw = self.raw if payload is None else encode(payload)
        before = files(c)
        c.calls.write_bytes(b"")
        answer = c.call(raw, **dict(self.env, **env))
        self.assertEqual((73, raw, b""), answer)
        self.assertEqual(b"x", c.calls.read_bytes())
        self.assertEqual(before, files(c))

    def compare(self):
        c = self.c
        reset = self.save()
        expected = c.call(self.raw, backend="python", **self.worker_env)
        self.assertEqual(SILENT, expected)
        reference = state(c)
        reset()
        self.assertEqual(expected, c.call(self.raw, **self.env))
        self.assertFalse(c.calls.exists())
        self.assertEqual(reference, state(c))
        self.assertTrue(self.sidecar.exists())
        self.assertTrue(c.edited.exists() and c.index.exists() and c.words.exists())
        self.assertEqual(0o600, self.packet.stat().st_mode & 0o777)
        self.assertEqual(0o600, self.sidecar.stat().st_mode & 0o777)

    def changed(self, path, mutate):
        before = path.read_bytes()
        value = json.loads(before)
        mutate(value)
        canonical(path, value)
        try:
            self.decline()
        finally:
            path.write_bytes(before)


@unittest.skipUnless(sys.platform == "darwin", "Darwin process birth token")
class ClaudeOpening(Opening):
    def test_worker_edit_under_another_leader(self):
        self.prepare(True, generation=1)
        c = self.worker()
        write(c.base / ".moru/hq/owner.json", dict(
            schema=1, kind="leader", state="running", sessionId="other"))
        self.env.update(MORU_SESSION_ID=SESSION)
        self.worker_env.update(MORU_SESSION_ID=SESSION)
        self.compare()

    def test_generated_openings(self):
        rng = random.Random(5147)
        for index in range(12):
            with self.subTest(index=index):
                f = Opening()
                try:
                    f.setUp()
                    c = f.prepare(bool(index % 2), 0 if index < 4 else rng.randrange(1000), bool(index & 2))
                    if index >= 4:
                        c.source.write_text(f"dirty {index}\n")
                        c.source.with_name("other.txt").write_text("untracked\n")
                        c.activity.mkdir(exist_ok=True)
                        c.edited.touch()
                        if index & 2:
                            c.budget.write_text("src/prior.py\n")
                        if index & 1:
                            c.index.parent.mkdir(parents=True, exist_ok=True)
                            c.index.write_text(str(c.project) + "\n")
                        c.transcript.write_bytes(b'{"type":"user","message":{"content":[{"type":"tool_result"}]}}\n')
                    f.compare()
                    self.assertEqual(bool(index & 2), c.budget.exists())
                    f.decline()  # Already pending. Python owns idempotent retries.
                finally:
                    f.doCleanups()

    def test_claim_and_envelope_siblings(self):
        c = self.prepare(generation=7)
        for change in (dict(owner={}), dict(state="paused"), dict(resume_generation=8),
                       dict(project_id="a"*64), dict(evidence_key="b"*64), dict(hq_run_id="hq")):
            self.changed(c.registry, lambda data: data["runs"][0].update(change))
        self.changed(self.peer, lambda data: data["runtime_session"].update(session_id=SESSION))
        self.changed(self.peer, lambda data: data["runtime_session"].update(resume_generation=1))
        self.changed(c.evidence, lambda data: data["execution_mode"].update(read_only=True))
        self.changed(c.evidence, lambda data: data["route"].update(blocking=["unknown"]))
        self.changed(c.evidence, lambda data: data["route"]["request_classification"]["intent_envelope"].update(
            effective_effect="read"))
        self.decline(MORU_CORE_RUN_ID="a"*32)
        self.decline(MORU_SUB_RUN_EVIDENCE=str(c.evidence))
        self.decline(MORU_SCOPE_FIREWALL="1", MORU_FORBIDDEN_SCOPE="src")
        self.decline(MORU_CLAUDE_GATE_MAX_AGE_SECONDS="0")
        self.decline(MORU_WORKFLOW_PROFILE="core")
        self.decline(GIT_INDEX_FILE=str(c.head.parent / "index"))
        self.decline(GIT_CONFIG_COUNT="0")
        self.decline(GIT_TRACE2_EVENT="1")
        self.decline(MORU_CLAUDE_GATE_NEW_FILE_BUDGET="1")
        self.decline(dict(self.payload, agent_id="worker"))
        self.decline(dict(self.payload, tool_use_id=""))
        self.decline(dict(self.payload, tool_input=dict(self.payload["tool_input"], new_string="*** Add File: x")))
        self.decline(dict(self.payload, hook_event_name="PostToolUse"))
        os.utime(c.evidence, (1, 1))
        self.decline()

    def test_new_source_in_hidden_directory(self):
        c = self.prepare(create=True)
        parent = c.source.parent / ".generated"
        parent.mkdir()
        self.payload["tool_input"]["file_path"] = str(parent / "module.py")
        self.raw = encode(self.payload)
        self.compare()
        self.assertEqual(str(parent / "module.py") + "\n", c.budget.read_text())

    def test_delivery_and_activity(self):
        c = self.prepare(create=True)
        marker = c.evidence.with_name("required-docs-delivered.json")
        self.changed(marker, lambda data: data.update(redeliveries=4))
        self.changed(marker, lambda data: data.update(transcript_bytes=4096))
        for raw in (b'{"type":"user","message":{"content":"hello"}}\n', b'{"type":"compact_boundary"}\n', b'{'):
            c.transcript.write_bytes(raw)
            self.decline()
        c.transcript.write_bytes(b'{}\n')
        c.activity.mkdir(exist_ok=True)
        c.budget.write_text("prior.py\n"*20)
        self.decline()
        c.budget.unlink()
        c.edited.symlink_to(c.source)
        self.decline()
        c.edited.unlink()
        c.words.with_suffix(".json.tmp").touch()
        self.decline()
        c.words.with_suffix(".json.tmp").unlink()
        c.words.write_text(json.dumps(dict(offset=0, boundaries=1, answered=0, words=[], before=["prior"])))
        self.decline()
        c.words.unlink()
        c.index.parent.mkdir(parents=True, exist_ok=True)
        c.index.symlink_to(c.source)
        self.decline()
        c.index.unlink()
        marker.unlink()
        self.decline()

    def test_target_branch_and_policy(self):
        c = self.prepare()
        for change in (dict(protected_branches=["topic/edit"]), dict(require_linked_worktree=True),
                       dict(require_ticketed_product_branch=True)):
            self.changed(c.policy, lambda data: data.update(change))
        for path in ("src/../src/model.rs", ".moru/inbox.py", ".git/index", "src/secret.py", "src/gone.rs"):
            self.decline(c.event(path=c.project / path, transcript_path=str(c.transcript)))
        for path in (".moru/file.py", ".MoRu/file.py", ".git/file.py", ".GIT/file.py"):
            self.decline(c.event("Write", c.project / path, transcript_path=str(c.transcript)))
        c.source.parent.joinpath(".git").mkdir()
        self.decline()
        c.source.parent.joinpath(".git").rmdir()
        c.source.rename(c.base / "target")
        c.source.symlink_to(c.base / "target")
        self.decline()
        c.source.unlink()
        (c.base / "target").rename(c.source)
        c.head.write_text("ref: refs/heads/main\n")
        self.decline()

    def test_packet_ledger_and_transaction(self):
        c = self.prepare(layout=True, generation=14)
        for change in (dict(schema_version=2), dict(phase="blocked"), dict(generation=2**53-1),
                       dict(run_id="b"*32), dict(storage_class="shared"), dict(extra=1)):
            self.changed(self.packet, lambda data: data.update(change))
        self.changed(self.packet, lambda p: p["binding"].update(file_sha256="0"*64))
        self.changed(self.packet, lambda p: p["work"].update(blockers=["unresolved"]))
        self.changed(self.packet, lambda p: p["checkpoint"].update(mutation_pending={}))
        self.changed(self.packet, lambda p: p["checkpoint"].update(mutation_count=2**53-1))
        self.changed(self.packet, lambda p: p["checkpoint"].pop("mutation_pending"))
        self.changed(self.packet, lambda p: p["checkpoint"].update(initial_head="not-a-commit"))
        self.changed(self.packet, lambda p: p["work"].update(objective="bad\nline"))
        self.changed(self.packet, lambda p: p["work"].update(changed_scope=[dict(path="../a", role="modified")]))
        self.changed(self.packet, lambda p: p["drift"]["project"].update(head="bad"))
        self.changed(self.packet.with_name("gate-evidence.json"), lambda p: p.update(route_fingerprint="invalid"))
        for lock in (c.state / ".state.lock.lock", c.state / ".run-registry.json.lock",
                     self.packet.with_name(".checkpoint-transaction.lock"),
                     self.packet.with_name("required-docs-delivered.json.lock")):
            with lock.open() as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                self.decline()
        self.sidecar.touch()
        self.decline()
        self.sidecar.unlink()
        self.packet.parent.chmod(0o755)
        self.decline()
        self.packet.parent.chmod(0o700)
        self.packet.chmod(0o644)
        self.decline()


@unittest.skipUnless(sys.platform == "darwin", "Darwin process birth token")
class OpeningGit(Opening):
    def begin(self, layout=False, generation=5):
        c = self.prepare(layout, generation)
        self.reset = self.save()
        wrapper = c.base / "git"
        wrapper.write_text(
            '#!/bin/sh\n/usr/bin/git "$@"\nrc=$?\n'
            'echo "$1" >> "$HOME/steps"\n'
            'if [ "$(wc -l < "$HOME/steps")" -eq "$STEP" ]; then\n'
            '  if [ "$DEST" = wait ]; then\n'
            '    touch "$HOME/ready"\n'
            '    while [ ! -f "$HOME/go" ]; do sleep 0.02; done\n'
            '  elif [ -n "$DEST" ]; then /bin/cp "$HOME/change" "$DEST" || exit 81\n'
            '  else exit 1; fi\n'
            'fi\nexit "$rc"\n')
        wrapper.chmod(0o700)
        self.home = c.base / "home"
        self.initial = self.packet.read_bytes()
        return c

    def race(self, step, target="", content=b"", *, accepted=False):
        self.reset()
        c = self.c
        (self.home / "steps").write_bytes(b"")
        (self.home / "change").write_bytes(content)
        c.calls.write_bytes(b"")
        answer = c.call(self.raw, **self.env, STEP=str(step), DEST=str(target))
        self.assertEqual(SILENT if accepted else (73, self.raw, b""), answer)
        self.assertEqual(b"" if accepted else b"x", c.calls.read_bytes())
        self.assertEqual(step, len((self.home / "steps").read_text().splitlines()))
        self.assertEqual(step > 4, c.words.exists())
        self.assertEqual(step == 11, self.sidecar.exists())
        if not accepted:
            self.assertEqual(self.initial, self.packet.read_bytes())
            self.assertFalse(c.edited.exists() or c.index.exists())

    def test_preview_and_all_four_live_ignore_checks(self):
        self.begin()
        # Preview ignores + status/diff/status, then Python's two packet
        # checks, fresh status/diff/status, protected pair and last packet.
        for step in range(1, 12):
            with self.subTest(step=step):
                self.race(step)
        self.assertEqual([1, 5, 6, 10, 11], [
            i for i, command in enumerate((self.home / "steps").read_text().splitlines(), 1)
            if command == "check-ignore"])

    def test_leader_changes_during_preview(self):
        c = self.begin()
        self.env.update(MORU_SESSION_ID=SESSION)
        owner = c.state / "hq/owner.json"
        row = dict(schema=1, kind="leader", state="running", sessionId="other")
        write(owner, row)
        self.reset = self.save()
        self.race(4, owner, encode(dict(row, sessionId=SESSION)))
        self.assertEqual(SESSION, json.loads(owner.read_bytes())["sessionId"])
        result = c.call(self.raw, backend="python", MORU_SESSION_ID=SESSION)
        self.assertEqual("deny", json.loads(result[1])["hookSpecificOutput"]["permissionDecision"])

    def test_final_git_read(self):
        c = self.begin(True)
        registry = json.loads(c.registry.read_bytes())
        for change in (dict(owner={}), dict(resume_generation=6)):
            self.race(11, c.registry, encode(dict(registry, runs=[
                dict(registry["runs"][0], **change), *registry["runs"][1:]])))
        registry["runs"][-1]["state"] = "completed"
        self.race(11, c.registry, encode(registry), accepted=True)

    def test_receipt_after_last_git(self):
        self.begin(True, generation=1)
        c = self.worker()
        self.reset = self.save()
        self.race(11, c.evidence.with_name("sub-run-owner.claim"),
                  encode(dict(sessionId=SESSION, at="2026-12-02T12:00:00+00:00")))

    def test_generation_and_git_inputs_move(self):
        c = self.begin()
        for path, value in [(c.policy, b"{}"), (c.head, b"ref: refs/heads/main\n"),
                            (c.head.parent / "index", b""), (c.project / ".gitignore", b""),
                            (c.evidence.parent / ".gitignore", b"!*"), (c.source, b"changed")]:
            with self.subTest(name=path.name):
                old = path.read_bytes() if path.exists() else None
                self.race(11, path, value)
                if old is None:
                    path.unlink()
                else:
                    path.write_bytes(old)
                # A restored tracked file has a new ctime. Refresh the
                # fixture so the next race reaches its intended Git call.
                subprocess.run(["git", "update-index", "--refresh"], cwd=c.project,
                               env=environment(c.base), check=True, timeout=10)
        newer = json.loads(self.initial)
        newer["generation"] += 1
        canonical(self.home / "newer", newer)
        self.initial = (self.home / "newer").read_bytes()
        self.race(10, self.packet, self.initial)

    def test_wait_for_peer_after_offset(self):
        c = self.begin()
        env = dict(environment(c.base), **self.env, STEP="5", DEST="wait")
        with subprocess.Popen([c.launcher, c.alias], cwd=c.project, env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            proc.stdin.write(self.raw)
            proc.stdin.close()
            proc.stdin = None
            try:
                end = time.monotonic() + 8
                while not (self.home / "ready").exists() and proc.poll() is None and time.monotonic() < end:
                    time.sleep(0.01)
                self.assertTrue((self.home / "ready").exists() and c.words.exists())
                with (c.state / ".run-registry.json.lock").open() as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    (self.home / "go").touch()
                    time.sleep(0.15)
                    self.assertIsNone(proc.poll())
                    registry = json.loads(c.registry.read_bytes())
                    registry["runs"][-1]["state"] = "completed"
                    write(c.registry, registry)
            finally:
                (self.home / "go").touch()
            self.assertEqual((b"", b""), proc.communicate(timeout=15))
            self.assertEqual(0, proc.returncode)
        self.assertFalse(c.calls.exists())
        self.assertTrue(self.sidecar.exists())
