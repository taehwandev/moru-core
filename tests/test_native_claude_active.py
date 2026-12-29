"""Same-owner edit closes and patches through isolated stable launchers."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agent_route_state import route_fingerprint
from native_pretool_support import invoke, result
from test_native_pretool_edits import SESSION, SILENT, write
from test_native_pretool_patch import PatchFixture, event


def adopt(c, runtime):
    data = c.data
    data["runtime_session"].update(runtime=runtime, resume_generation=1)
    data["route"]["gates"] = ["tests", "review hook"]
    digest = route_fingerprint(data["route"])
    data["execution_snapshot"]["route_fingerprint"] = digest
    write(c.evidence, data)
    registry = json.loads(c.registry.read_bytes())
    registry["runs"][-1].update(resume_generation=1, route_fingerprint=digest)
    write(c.registry, registry)
    folder = c.evidence.parent
    write(folder / "gate-evidence.json", dict(schema_version=1, entries=[], route_fingerprint=digest))
    write(folder / "sub-run-binding.json", dict(schema=1, runtime=runtime, rebind=False,
          placeholderSessionId=SESSION, workDir=str(c.project)))
    write(folder / "sub-run-owner.claim", dict(sessionId=SESSION, at="2026-12-01T12:00:00+00:00"))
    (folder / ".sub-run-owner.claim.lock").touch()
    return dict(MORU_SUB_RUN_EVIDENCE=str(c.evidence), MORU_SUB_RUN_SESSION_ID=SESSION,
                MORU_CORE_RUN_ID=folder.name)


def files(c):
    return {p.relative_to(c.base): (p.lstat().st_mode, p.read_bytes() if p.is_file() else None)
            for root in (c.state, c.base / "state", c.base / "home/.moru")
            for p in root.rglob("*") if not p.is_symlink()}


def linked(c):
    # Move the private Git metadata only. This preserves absolute bindings,
    # the dirty files and the index from the earlier Python callback.
    common = c.base / "primary/.git"
    common.parent.mkdir()
    marker = c.project / ".git"
    marker.rename(common)
    git = common / "worktrees/linked"
    git.mkdir(parents=True)
    for name in ("HEAD", "index"):
        shutil.copy2(common / name, git / name)
    (git / "commondir").write_text("../..\n")
    (git / "gitdir").write_text(f"{marker}\n")
    marker.write_text(f"gitdir: {git}\n")
    out = subprocess.check_output(["git", "rev-parse", "--show-toplevel"], cwd=c.project)
    assert Path(out.decode().strip()) == c.project


@unittest.skipUnless(sys.platform == "darwin", "Darwin process birth token")
class ClaudeActive(PatchFixture):
    def setUp(self):
        super().setUp()
        self.c = self.case
        self.env = adopt(self.c, "claude")
        self.c.alias = "claude-continuation-hook"
        self.target = self.c.source.with_name("편집.rs")
        self.target.write_text("before\n")
        self.open()

    def open(self, tool="Edit"):
        c = self.c
        request = c.event(tool, self.target)
        out = invoke(c.launcher, c.base, c.project, "claude-pretool-gate", request,
                     backend="python", **self.env)
        self.assertEqual(SILENT, result(out))
        self.assertTrue(self.sidecar.exists())
        self.post = dict(request, hook_event_name="PostToolUse")
        self.target.write_text("after\n")

    def compare(self, *, pending=False):
        c = self.c
        prior = self.packet.read_bytes(), self.sidecar.read_bytes()
        actual = c.call(self.post, PATH=str(c.base) + os.pathsep + os.environ["PATH"], **self.env)
        self.assertEqual(SILENT, actual)
        self.assertEqual(pending, self.sidecar.exists())
        after = files(c)
        self.packet.write_bytes(prior[0])
        self.sidecar.write_bytes(prior[1])
        self.sidecar.chmod(0o600)
        self.assertEqual(actual, c.call(self.post, backend="python", **self.env))
        expected = files(c)
        # Both writers use wall-clock UTC. Fix just that field to the observed
        # native instant and compare every other byte including JSON framing.
        key = self.packet.relative_to(c.base)
        mode, raw = expected[key]
        stamp = json.loads(raw)["updated_at"]
        native = json.loads(after[key][1])["updated_at"]
        self.assertRegex(native, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{6})?\+00:00$")
        expected[key] = mode, raw.replace(stamp.encode(), native.encode())
        self.assertEqual(expected, after)

    def test_close(self):
        self.compare()

    def test_linked_close(self):
        linked(self.c)
        self.compare()

    def test_stat_only_refresh_replays_before_index_write(self):
        c = self.c
        index = c.project / ".git/index"
        file = c.project / ".gitignore"
        # Git compares whole seconds here. A rewrite in the second of the add is
        # clean and rightly closes in Rust, so move the timestamp explicitly.
        os.utime(file, (1, 1))
        before = index.stat().st_ino, index.read_bytes()
        self.decline()
        self.assertEqual(before, (index.stat().st_ino, index.read_bytes()))
        self.assertEqual(SILENT, c.call(self.post, backend="python", **self.env))
        self.assertFalse(self.sidecar.exists())

    def test_latest_gate_status(self):
        file = self.c.evidence.with_name("gate-evidence.json")
        ledger = json.loads(file.read_bytes())
        ledger["entries"] = [dict(gate="tests", status=s) for s in ("FAIL", "SUCCESS")]
        write(file, ledger)
        self.compare()
        self.assertEqual("review hook", json.loads(self.packet.read_bytes())["checkpoint"]["first_unfinished"])

    def test_failed_tool_and_repeat(self):
        self.post["hook_event_name"] = "PostToolUseFailure"
        self.target.write_text("before\n")
        self.compare()
        self.assertEqual([], json.loads(self.packet.read_bytes())["work"]["changed_scope"])
        self.decline()

    def test_new_write_and_staged_update(self):
        self.compare()
        self.target = self.c.project / "새파일.md"
        self.open("Write")
        self.compare()
        self.assertEqual("created", json.loads(self.packet.read_bytes())["work"]["changed_scope"][-1]["role"])
        self.target = self.c.source
        self.target.write_text("stage")
        subprocess.run(["git", "add", "src/model.rs"], cwd=self.c.project, check=True)
        self.target.write_text("unstaged")
        self.open()
        self.compare()

    def decline(self, **overrides):
        c = self.c
        git = c.base / "git"
        if not git.exists():
            git.symlink_to(shutil.which("git"))
        c.check_path(self.post, **{**self.env, **overrides})

    def changed(self, file, mutate):
        before = file.read_bytes()
        value = json.loads(before)
        mutate(value)
        try:
            file.write_bytes(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())
            self.decline()
        finally:
            file.write_bytes(before)

    def test_checkpoint_and_baseline_proofs(self):
        for key, value in (("paths", ["other"]), ("tool_use_ids", ["0" * 64]), ("kind", "delete"),
                           ("outstanding", 2), ("started_at", "unknown"), ("project", {})):
            with self.subTest(key=key):
                self.changed(self.packet, lambda v: v["checkpoint"]["mutation_pending"].update({key: value}))
        for key, value in (("schema_version", 2), ("extra", 1), ("generation", 17), ("phase", "done"),
                           ("run_id", "b" * 32), ("storage_class", "other"), ("updated_at", "bad")):
            with self.subTest(key=key):
                self.changed(self.packet, lambda v: v.update({key: value}))
        for key in ("file_sha256", "binding_sha256"):
            self.changed(self.packet, lambda v: v["binding"].update({key: "b" * 64}))
        for key, value in (("objective", ""), ("verification", [{}]), ("non_goals", ["one"]),
                           ("changed_scope", [{"role": "modified", "path": "../x"}])):
            self.changed(self.packet, lambda v: v["work"].update({key: value}))
        for key, value in (("packet_generation", 7), ("states", []), ("path_boundaries", {"bad": "x"})):
            self.changed(self.sidecar, lambda v: v.update({key: value}))
        self.changed(self.c.evidence.with_name("gate-evidence.json"),
                     lambda v: v.update(route_fingerprint="b" * 64))
        self.compare()

    def test_identity_and_handoff(self):
        c = self.c
        self.decline(MORU_SUB_RUN_SESSION_ID="peer")
        self.decline(MORU_CORE_RUN_ID="b" * 32)
        self.decline(MORU_CORE_RUN_ID=str(c.evidence.parent))
        self.decline(MORU_SUB_RUN_EVIDENCE=str(self.packet))
        self.decline(MORU_WORKER_EVIDENCE=str(c.evidence))
        self.decline(GIT_CONFIG_COUNT="0")
        self.decline(GIT_TRACE2_EVENT="1")
        self.decline(GIT_INDEX_FILE=str(c.project / ".git/index"))
        for key, value in (("resume_generation", 2), ("owner", {}), ("state", "completed"),
                           ("project_id", "b" * 64), ("evidence_key", "0" * 64)):
            self.changed(c.registry, lambda v: v["runs"][0].update({key: value}))
        self.changed(c.registry, lambda v: v["runs"].append(v["runs"][0]))
        self.changed(c.evidence.with_name("sub-run-owner.claim"), lambda v: v.update(sessionId="peer"))
        self.changed(c.evidence.with_name("sub-run-owner.claim"), lambda v: v.update(at="bad"))
        self.changed(c.evidence.with_name("sub-run-binding.json"), lambda v: v.update(rebind=True))
        self.changed(c.evidence, lambda v: v["runtime_session"].update(resume_generation=2))
        self.compare()

    def test_unborn_detached_and_linked_ref(self):
        c = self.c
        head = c.head.read_bytes()
        ref = c.project / ".git/refs/heads/topic/edit"
        for replacement in (b"ref: refs/heads/new\n", ref.read_bytes()):
            c.head.write_bytes(replacement)
            self.decline()
        c.head.write_bytes(head)
        saved = c.base / "original"
        ref.rename(saved)
        ref.symlink_to(saved)
        self.decline()
        ref.unlink()
        saved.rename(ref)
        self.compare()

    def test_unsupported_status(self):
        c = self.c
        source = c.source
        renamed = source.with_name("moved.rs")
        source.rename(renamed)
        self.decline()
        subprocess.run(["git", "add", "-A", "src"], cwd=c.project, check=True)
        self.decline()

    def test_locks_modes_links_and_scope(self):
        c = self.c
        for path in (c.state / ".state.lock.lock", c.state / ".run-registry.json.lock",
                     c.evidence.with_name(".sub-run-owner.claim.lock"),
                     c.evidence.with_name(".checkpoint-transaction.lock")):
            with path.open() as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                self.decline()
        for path in (self.packet, self.sidecar):
            path.chmod(0o644)
            self.decline()
            path.chmod(0o600)
        for path in (self.packet, self.sidecar, self.target, c.evidence, c.registry):
            other = c.base / "saved"
            path.rename(other)
            path.symlink_to(other)
            self.decline()
            path.unlink()
            other.rename(path)
        for path in (c.project / ".gitmodules", c.project / ".git/info/sparse-checkout",
                     c.project / ".git/index.lock", c.project / "peer.txt", c.state / "claims/other",
                     self.packet.with_name(".checkpoint-transaction"),
                     self.packet.with_name("sub-run-rebind.claim")):
            path.parent.mkdir(exist_ok=True)
            path.touch()
            self.decline()
            path.unlink()
        self.compare()

    def test_last_read_and_snapshot_races(self):
        c = self.c
        # The peer deliberately ignores the registry lock on read nine.
        # A closing implementation that checks only before Git misses it.
        wrapper = c.base / "git"
        log = c.base / "calls-git"
        wrapper.write_text(
            '#!/bin/sh\n/usr/bin/git "$@"\nrc=$?\n'
            'echo x >> "$HOME/../calls-git"\n'
            'if [ "$(wc -l < "$HOME/../calls-git")" -eq "$WHEN" ]; then\n'
            '  /bin/cp "$HOME/../replacement" "$DEST"\nfi\nexit "$rc"\n')
        wrapper.chmod(0o700)
        rows = json.loads(c.registry.read_bytes())
        rows["runs"][0]["resume_generation"] += 1
        for number, dest, data in ((9, c.registry, json.dumps(rows).encode()),
                                   (9, self.sidecar, b"{}"), (9, self.packet, b"{}"),
                                   (9, self.target, b"late edit\n"),
                                   (9, c.project / ".gitignore", b"# late change\n"),
                                   (9, c.project / ".git/index", b"racing index"),
                                   (9, c.project / ".git/refs/heads/topic/edit", b"1" * 40 + b"\n"),
                                   (4, self.target, b"peer\n"), (4, c.head, b"ref: refs/heads/other\n"),
                                   (4, c.project / ".gitignore", b"# stopped ignoring\n")):
            log.write_text("")
            original = dest.read_bytes()
            (c.base / "replacement").write_bytes(data)
            out = c.call(self.post, PATH=str(c.base) + ":" + os.environ["PATH"],
                         WHEN=str(number), DEST=str(dest), **self.env)
            self.assertEqual(73, out[0])
            self.assertEqual(data, dest.read_bytes())
            self.assertTrue(self.sidecar.exists())
            dest.write_bytes(original)
            if dest == c.project / ".gitignore":
                subprocess.run(["git", "add", ".gitignore"], cwd=c.project, check=True)
        # A change to unrelated terminal history must not veto our claim.
        rows = json.loads(c.registry.read_bytes())
        other = "c" * 32
        key = hashlib.sha256(f".moru/runs/{other}/preflight.json".encode()).hexdigest()
        rows["runs"].append(dict(rows["runs"][0], run_id=other, evidence_key=key, state="completed"))
        write(c.base / "replacement", rows)
        log.write_text("")
        self.env.update(WHEN="9", DEST=str(c.registry))
        self.compare()
        self.assertEqual(rows, json.loads(c.registry.read_bytes()))


@unittest.skipUnless(sys.platform == "darwin", "Darwin process birth token")
class AdoptedPatch(PatchFixture):
    def setUp(self):
        super().setUp()
        c = self.case
        self.env = adopt(c, "codex")
        packet = json.loads(self.packet.read_bytes())
        packet["binding"]["file_sha256"] = hashlib.sha256(c.evidence.read_bytes()).hexdigest()
        write(self.packet, packet)
        c.transcript.write_bytes(b'{"type":"assistant"}\n' * 30000)
        c.words.write_text(json.dumps(dict(offset=0, boundaries=2, answered=0, words=[], before=[])))

    def test_adopted_patch_effects(self):
        c = self.case
        c.effects(event(c), **self.env)
        c.effects(event(c), **self.env)
        self.assertTrue(all(stat.S_ISREG(p.stat().st_mode) for p in (c.edited, c.index, c.words)))

    def test_linked_patch(self):
        c = self.case
        linked(c)
        c.effects(event(c), **self.env)

    def test_no_partial_publication(self):
        c = self.case
        for key in self.env:
            c.check_path(event(c), **{**self.env, key: "other"})
        c.check_path(event(c), GIT_INDEX_FILE=str(c.project / ".git/index"), **self.env)
        for name in (".sub-run-owner.claim.lock", ".checkpoint-transaction.lock"):
            with c.evidence.with_name(name).open() as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                c.check_path(event(c), **self.env)
        for name, changes in (("sub-run-owner.claim", {"sessionId": "other"}),
                              ("sub-run-owner.claim", {"at": "bad"}),
                              ("sub-run-binding.json", {"rebind": True})):
            file = c.evidence.with_name(name)
            initial = file.read_bytes()
            write(file, {**json.loads(initial), **changes})
            c.check_path(event(c), **self.env)
            file.write_bytes(initial)
        initial = c.words.read_bytes()
        write(c.words, dict(offset=0, boundaries=2, answered=0, words=[], before=["needs delivery"]))
        c.check_path(event(c), **self.env)
        write(c.words, dict(offset=0, boundaries=1, answered=2, words=[], before=[]))
        c.check_path(event(c), **self.env)
        c.words.write_bytes(initial)
        before = c.registry.read_bytes()
        for field, value in (("owner", {}), ("resume_generation", 0), ("state", "completed")):
            data = json.loads(before)
            data["runs"][0][field] = value
            write(c.registry, data)
            c.check_path(event(c), **self.env)
        c.registry.write_bytes(before)
        c.effects(event(c), **self.env)


if __name__ == "__main__":
    unittest.main()
