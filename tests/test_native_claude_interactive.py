"""Generated interactive claims and pending operations through the release launcher."""
import hashlib
import json
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import tempfile
import unittest

import test_native_claude_active as active
from native_pretool_support import encode, environment, invoke, result
from test_native_pretool_edits import SESSION, SILENT, write
from test_native_pretool_patch import PatchFixture, event


def bind(fixture, runtime, generation):
    c = fixture.case
    c.data["runtime_session"] = dict(runtime=runtime, session_id=SESSION)
    if generation:
        c.data["runtime_session"]["resume_generation"] = generation
    c.data["route"]["gates"] = ["tests", "review hook"]
    route = active.route_fingerprint(c.data["route"])
    c.data["execution_snapshot"]["route_fingerprint"] = route
    write(c.evidence, c.data)
    packet = json.loads(fixture.packet.read_bytes())
    packet["binding"]["file_sha256"] = hashlib.sha256(c.evidence.read_bytes()).hexdigest()
    write(fixture.packet, packet)
    write(c.evidence.with_name("gate-evidence.json"), dict(schema_version=1, entries=[], route_fingerprint=route))
    registry = json.loads(c.registry.read_bytes())
    own = registry["runs"][0]
    own["route_fingerprint"] = route
    own["resume_generation"] = generation
    for i, state in enumerate(("failed", "paused", "resuming", "running"), 1):
        rid = str(i) * 32
        pre = c.state / "runs" / rid / "preflight.json"
        key = hashlib.sha256(str(pre.relative_to(c.project)).encode()).hexdigest()
        registry["runs"].append(dict(own, run_id=rid, evidence_key=key, state=state, resume_generation=i))
        if state != "failed":
            binding = dict(runtime=runtime, session_id=f"other-{i}", resume_generation=i)
            write(pre, dict(c.data, agent_run_id=rid, runtime_session=binding))
    write(c.registry, registry)
    return pre


@unittest.skipUnless(sys.platform == "darwin", "Darwin process birth token")
class InteractiveEdits(PatchFixture):
    compare = active.ClaudeActive.compare
    decline = active.ClaudeActive.decline
    changed = active.ClaudeActive.changed

    def setUp(self):
        super().setUp()
        self.c, self.env = self.case, {}

    def begin(self, generation=0, count=1, same=False):
        c = self.c
        self.peer = bind(self, "claude", generation)
        c.alias = "claude-continuation-hook"
        self.posts = []
        for i in range(count):
            target = c.source if not i or same else c.source.with_name(f"other{i}.rs")
            tool = "Edit" if not i or same else "Write"
            req = dict(c.event(tool, target), tool_use_id=f"call-{i}")
            child = invoke(c.launcher, c.base, c.project, "claude-pretool-gate", req, backend="python")
            self.assertEqual(SILENT, result(child))
            self.assertTrue(self.sidecar.is_file())
            target.write_text(f"change {i}\n")
            self.posts.append(dict(req, hook_event_name="PostToolUse"))
        self.post = self.posts[0]

    def test_generation_zero_and_terminal_history(self):
        self.begin()
        self.compare()
        self.decline()

    def test_resumed_failure_linked(self):
        active.linked(self.c)
        self.begin(121)
        self.post.update(hook_event_name="PostToolUseFailure")
        self.compare()

    def test_concurrent_closes_out_of_order(self):
        self.begin(5, count=3)
        for i, index in enumerate((1, 0, 2)):
            self.post = self.posts[index]
            self.compare(pending=i < 2)
            self.decline()
        scope = json.loads(self.packet.read_bytes())["work"]["changed_scope"]
        self.assertEqual(["src/model.rs", "src/other1.rs", "src/other2.rs"], [r["path"] for r in scope])

    def test_generated_post_orders(self):
        for seed in (19, 20, 24):
            with self.subTest(seed=seed):
                f = InteractiveEdits()
                self.addCleanup(f.doCleanups)
                f.setUp()
                if seed % 2:
                    active.linked(f.c)
                rng = random.Random(seed)
                f.begin(rng.randrange(1000), count=rng.randint(2, 5))
                rng.shuffle(f.posts)
                for i, post in enumerate(f.posts):
                    f.post = post
                    f.compare(pending=i + 1 < len(f.posts))

    def test_two_operations_share_a_target(self):
        active.linked(self.c)
        self.c.source.write_text("dirty before the first edit\n")
        self.begin(1, count=2, same=True)
        self.compare(pending=True)
        self.post = self.posts[1]
        self.compare()

    def test_boundary_missing_from_original_states(self):
        self.begin(1, count=2, same=True)
        # The second pre adds a boundary for a path clean at the first pre.
        # The Python reader refuses this sidecar and leaves both ids pending.
        self.decline()
        before = self.c.snapshot()
        self.assertEqual(SILENT, self.c.call(self.post, backend="python"))
        self.assertEqual(before, self.c.snapshot())

    def test_unknown_operation_or_invalid_sibling(self):
        self.begin(2, count=2)
        for change in ({"outstanding": 3}, {"paths": ["src/model.rs", "../peer"]},
                       {"tool_use_ids": ["0" * 64] * 2}, {"paths": ["src/model.rs"] * 2}):
            self.changed(self.packet, lambda v: v["checkpoint"]["mutation_pending"].update(change))
        self.post = dict(self.post, tool_use_id="call-1")
        self.decline()
        self.post = self.posts[0]
        self.compare(pending=True)

    def reject_bindings(self, peer):
        for change in (dict(session_id=SESSION), dict(session_id=""), dict(resume_generation=5), dict(runtime=None)):
            self.changed(peer, lambda v: v["runtime_session"].update(change))
        for change in (dict(project="elsewhere"), dict(agent_run_id="a" * 32)):
            self.changed(peer, lambda v: v.update(change))
        for change in (dict(evidence_key="0" * 64), dict(state="claiming"), dict(project_id="0" * 64)):
            self.changed(self.c.registry, lambda v: v["runs"][-1].update(change))
        for change in (dict(owner={}), dict(resume_generation=9), dict(state="paused"), dict(hq_run_id="other")):
            self.changed(self.c.registry, lambda v: v["runs"][0].update(change))
        for name in ("sub-run-binding.json", "sub-run-owner.claim", "sub-run-rebind.claim"):
            file = self.c.evidence.with_name(name)
            file.touch()
            self.decline()
            file.unlink()
        self.decline(MORU_CORE_RUN_ID=self.c.evidence.parent.name)
        peer.rename(self.c.base / "held")
        self.decline()
        (self.c.base / "held").rename(peer)

    def test_bad_bindings_replay_before_close(self):
        self.begin(7)
        self.reject_bindings(self.peer)
        self.compare()

    def test_bad_bindings_replay_before_patch(self):
        peer = bind(self, "codex", 7)
        self.post = event(self.c)
        self.reject_bindings(peer)
        self.c.effects(self.post)

    def test_live_peers_on_linked_patch(self):
        active.linked(self.c)
        bind(self, "codex", 13)
        self.c.effects(event(self.c))

    def race(self, step, dest, data):
        c = self.c
        wrapper = c.base / "git"
        wrapper.write_text(
            '#!/bin/sh\n/usr/bin/git "$@"\nrc=$?\n'
            'echo x >> "$HOME/../count"\n'
            'if [ "$(wc -l < "$HOME/../count")" -eq "$WHEN" ]; then\n'
            '  /bin/cp "$HOME/../replacement" "$DEST"\nfi\nexit "$rc"\n')
        wrapper.chmod(0o700)
        (c.base / "count").write_text("")
        (c.base / "replacement").write_bytes(data)
        value = c.call(self.post, PATH=str(c.base) + ":" + os.environ["PATH"], WHEN=str(step), DEST=str(dest))
        self.assertEqual(data, dest.read_bytes())
        return value

    def test_final_claim_with_peer_progress(self):
        self.begin(2)
        registry = json.loads(self.c.registry.read_bytes())
        registry["runs"][-1]["state"] = "paused"
        self.assertEqual(SILENT, self.race(9, self.c.registry, json.dumps(registry).encode()))
        self.assertFalse(self.sidecar.exists())

    def test_final_claim_when_peer_becomes_ambiguous(self):
        self.begin(2)
        evidence = json.loads(self.peer.read_bytes())
        evidence["runtime_session"]["session_id"] = SESSION
        before = self.packet.read_bytes(), self.sidecar.read_bytes()
        self.assertEqual(73, self.race(9, self.peer, json.dumps(evidence).encode())[0])
        self.assertEqual(before, (self.packet.read_bytes(), self.sidecar.read_bytes()))

    def test_sibling_race_and_no_replay_after_baseline(self):
        self.begin(2, count=2)
        prior = self.packet.read_bytes(), self.sidecar.read_bytes()
        target = self.c.source.with_name("other1.rs")
        self.assertEqual(73, self.race(9, target, b"changed\n")[0])
        self.assertEqual(prior, (self.packet.read_bytes(), self.sidecar.read_bytes()))
        registry = json.loads(self.c.registry.read_bytes())
        registry["runs"][0]["resume_generation"] += 1
        self.assertEqual(SILENT, self.race(10, self.c.registry, json.dumps(registry).encode()))
        self.assertEqual(prior[0], self.packet.read_bytes())
        self.assertNotEqual(prior[1], self.sidecar.read_bytes())

    def test_peer_progress_after_baseline(self):
        self.begin(2, count=2)
        registry = json.loads(self.c.registry.read_bytes())
        registry["runs"][-1]["state"] = "completed"
        self.assertEqual(SILENT, self.race(10, self.c.registry, json.dumps(registry).encode()))
        packet = json.loads(self.packet.read_bytes())
        self.assertEqual(packet["generation"], json.loads(self.sidecar.read_bytes())["packet_generation"])
        self.assertEqual(1, len(packet["checkpoint"]["mutation_pending"]["tool_use_ids"]))


@unittest.skipUnless(sys.platform == "darwin", "Darwin loader interposition")
class InterruptedClose(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.library = Path(directory.name).resolve() / "interrupt.dylib"
        source = Path(__file__).parent / "fixtures/pretool_patch_interrupt.c"
        subprocess.run(["cc", "-dynamiclib", "-Wall", "-Werror", source, "-o", cls.library],
                       check=True, timeout=30)

    def test_final(self):
        self.interrupt(1)

    def test_shared(self):
        self.interrupt(2)

    def test_recheck_patch_at_delivery(self):
        f = InteractiveEdits()
        self.addCleanup(f.doCleanups)
        f.setUp()
        c = f.c
        bind(f, "codex", 3)
        c.transcript.write_bytes(b'{"fixture":1}\n')
        replacement = c.base / "registry"
        env = dict(environment(c.base), PATH=str(c.base), DYLD_INSERT_LIBRARIES=str(self.library),
                   PATCH_REPLACEMENT=str(replacement), PATCH_REGISTRY=str(c.registry))
        raw = encode(event(c))
        original = c.registry.read_bytes()
        for index in (0, -1):
            c.registry.write_bytes(original)
            registry = json.loads(original)
            registry["runs"][index]["state"] = "completed"
            write(replacement, registry)
            child = subprocess.run([c.launcher.with_name("moru-hook-native"), c.launcher, c.alias],
                                   env=env, cwd=c.project, input=raw, capture_output=True, timeout=25)
            self.assertEqual(registry, json.loads(c.registry.read_bytes()))
            self.assertEqual((73, raw, b"") if index == 0 else SILENT, result(child))
            for record in (c.words, c.edited, c.index):
                self.assertEqual(index != 0, record.exists())

    def interrupt(self, count):
        f = InteractiveEdits()
        self.addCleanup(f.doCleanups)
        f.setUp()
        c = f.c
        if count == 2:
            active.linked(c)
        f.begin(8, count=count)
        before = f.packet.read_bytes(), f.sidecar.read_bytes()
        self.assertEqual(SILENT, c.call(f.post, backend="python"))
        packet = f.packet.read_bytes()
        baseline = f.sidecar.read_bytes() if count == 2 else None
        # Shared baseline open, write, chmod, rename. Packet open, write,
        # fsync, rename, directory sync. Only a final close unlinks.
        prefix = 4 if count == 2 else 0
        steps = prefix + 5 + int(count == 1)
        for step in range(1, steps + 2):
            with self.subTest(step=step):
                for file, data in zip((f.packet, f.sidecar), before):
                    file.write_bytes(data)
                    file.chmod(0o600)
                c.calls.write_bytes(b"")
                env = dict(environment(c.base), PATH=str(c.base) + ":" + os.environ["PATH"],
                           DYLD_INSERT_LIBRARIES=str(self.library), POST_CRASH="1", PATCH_CRASH_STEP=str(step))
                child = subprocess.run([c.launcher.with_name("moru-hook-native"), c.launcher, c.alias],
                                       cwd=c.project, env=env, input=encode(f.post), capture_output=True, timeout=25)
                self.assertEqual((b"", b"", b""), (child.stdout, child.stderr, c.calls.read_bytes()))
                self.assertEqual(-signal.SIGKILL if step <= steps else 0, child.returncode)
                replaced = step >= prefix + 4
                actual = f.packet.read_bytes()
                if replaced:
                    stamp = json.loads(actual)["updated_at"].encode()
                    actual = actual.replace(stamp, json.loads(packet)["updated_at"].encode())
                self.assertEqual(packet if replaced else before[0], actual)
                kept = step >= (4 if count == 2 else 6)
                self.assertEqual(baseline if kept else before[1], f.sidecar.read_bytes() if f.sidecar.exists() else None)
                for path in (f.packet, f.sidecar):
                    if path.exists():
                        self.assertEqual(0o600, path.stat().st_mode & 0o777)
                interrupted = c.snapshot()
                self.assertEqual(SILENT, c.call(f.post, backend="python"))
                if replaced or kept:
                    self.assertEqual(interrupted, c.snapshot())
                else:
                    self.assertEqual(json.loads(packet)["checkpoint"], json.loads(f.packet.read_bytes())["checkpoint"])
