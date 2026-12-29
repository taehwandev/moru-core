"""Real Codex patch admissions after worker handoff and on new target shapes."""
import fcntl
import hashlib
import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest

import test_native_claude_active as active
from native_pretool_support import encode, environment, result
from test_native_pretool_edits import SESSION, SILENT, write
from test_native_pretool_patch import ADD, BODY, PAIR, PatchFixture, event

ASSET = ADD.replace("new.py", "new.shader").replace(
    "*** End Patch", "*** Add File: src/new.shader.meta\n+metadata\n*** End Patch")
CONTEXT = BODY.replace("@@", "@@ class Model\n@@ method")


class PatchPaths(PatchFixture):
    def test_header_and_extensions(self):
        c = self.case
        c.effects(event(c, BODY.replace("@@", "@@\n context\n@@")))
        c.check_path(event(c, BODY.replace("@@", "@@\n  \n@@")))
        for ext in (".cs", ".shader", ".rb"):
            target = c.source.with_suffix(ext)
            target.write_bytes(c.source.read_bytes())
            c.effects(event(c, CONTEXT.replace("src/model.rs", str(target))))
            c.effects(event(c, BODY.replace("src/model.rs", f"src/model{ext}")))
        for change in ("@@\n@@ next", "@@  \n@@ next", "@@ name\n@@\n@@", "@@ *** Update File: next"):
            c.check_path(event(c, BODY.replace("@@", change)))
        c.check_path(event(c, BODY.replace("-before\n+after", "@@ name")))
        c.check_path(event(c, BODY.replace("src/model.rs", str(c.base / "other.rb"))))
        (c.project / "src/second.py").write_bytes(c.source.read_bytes())
        c.check_path(event(c, PAIR.replace("src/model.rs", str(c.source))))
        c.check_path(event(c, PAIR.replace("src/second.py", str(c.source))))
        target.unlink()
        target.symlink_to(c.source)
        c.check_path(event(c, BODY.replace("src/model.rs", str(target))))

    def test_paired_add(self):
        c = self.case
        c.effects(event(c, ASSET))
        for change in ("src/other.shader.meta", "src/new.shader", "src/other.py", "src/new.shader.META"):
            c.check_path(event(c, ASSET.replace("src/new.shader.meta", change)))
        c.check_path(event(c, ASSET.replace("new.shader", "new.py")))
        c.check_path(event(c, ASSET.replace("*** End Patch\n", BODY.split("\n", 1)[1])))
        for name in ("new.shader", "new.shader.meta"):
            target = c.source.with_name(name)
            self.assertFalse(target.exists())
            target.touch()
            c.check_path(event(c, ASSET))
            target.unlink()
            target.symlink_to(c.source)
            c.check_path(event(c, ASSET))
            target.unlink()


@unittest.skipUnless(sys.platform == "darwin", "Darwin process birth token")
class Handoff(PatchFixture):
    def setUp(self):
        super().setUp()
        c = self.case
        self.env = active.adopt(c, "codex")
        self.marker = c.evidence.with_name("sub-run-binding.json")
        self.receipt = c.evidence.with_name("sub-run-rebind.claim")
        self.owner = c.evidence.with_name("sub-run-owner.claim")
        placeholder = self.env["MORU_SUB_RUN_SESSION_ID"] = "placeholder"
        write(self.marker, dict(json.loads(self.marker.read_bytes()), rebind=True, placeholderSessionId=placeholder))
        self.receipt.write_bytes(self.owner.read_bytes())
        c.data["sub_run_rebind"] = {"from": placeholder, "to": SESSION}
        self.bind(c.data)
        history = json.loads(c.registry.read_bytes())
        old = "f" * 32
        key = hashlib.sha256(f".moru/runs/{old}/preflight.json".encode()).hexdigest()
        history["runs"].append(dict(history["runs"][0], state="failed", run_id=old, evidence_key=key))
        write(c.registry, history)

    def bind(self, data):
        c = self.case
        write(c.evidence, data)
        packet = json.loads(self.packet.read_bytes())
        packet["binding"]["file_sha256"] = hashlib.sha256(c.evidence.read_bytes()).hexdigest()
        write(self.packet, packet)

    def test_two_receipts(self):
        c = self.case
        c.effects(event(c, CONTEXT), **self.env)
        c.policy.unlink()
        c.check_path(event(c), **self.env)
        active.linked(c)
        c.effects(event(c, ASSET), **self.env)
        (c.base / "primary/.git/worktrees/linked/HEAD").write_text("ref: refs/heads/main\n")
        c.check_path(event(c), **self.env)

    def test_inconsistent_receipts(self):
        c = self.case
        for name in (self.owner, self.receipt, self.marker):
            original = name.read_bytes()
            name.unlink()
            c.check_path(event(c), **self.env)
            changes = ({"rebind": False}, {"runtime": "claude"}, {"workDir": "/"},
                       {"placeholderSessionId": SESSION}) if name == self.marker else (
                           {"sessionId": "unrelated"}, {"at": "bad"}, {"extra": True})
            for fields in changes:
                write(name, dict(json.loads(original), **fields))
                c.check_path(event(c), **self.env)
            name.write_bytes(original)
        for change in ({"from": "wrong", "to": SESSION}, {"from": "placeholder", "to": "other"}, None):
            self.bind(dict(c.data, sub_run_rebind=change))
            c.check_path(event(c), **self.env)
        self.bind(c.data)
        for lock in (".sub-run-owner.claim.lock", ".checkpoint-transaction.lock"):
            with c.evidence.with_name(lock).open() as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                c.check_path(event(c), **self.env)
        for state in ("running", "blocked", "resuming", "unknown"):
            rows = json.loads(c.registry.read_bytes())
            rows["runs"][-1]["state"] = state
            write(c.registry, rows)
            c.check_path(event(c), **self.env)

    def launch(self, body, **inject):
        c = self.case
        env = dict(environment(c.base), PATH=str(c.base), DYLD_INSERT_LIBRARIES=str(self.library),
                   **self.env, **inject)
        return result(subprocess.run([c.launcher.with_name("moru-hook-native"), c.launcher, c.alias],
                                     env=env, cwd=c.project, input=encode(event(c, body)),
                                     capture_output=True, timeout=30))

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.library = Path(tmp.name).resolve() / "interrupt.dylib"
        source = Path(__file__).parent / "fixtures/pretool_patch_interrupt.c"
        subprocess.run(["cc", "-dynamiclib", "-Wall", "-Werror", source, "-o", cls.library],
                       check=True, timeout=30)

    def test_changed_at_delivery(self):
        c = self.case
        c.transcript.write_bytes(b'{"fixture":1}' + b"\n")
        source = c.base / "replacement"
        for target in (self.receipt, self.owner, c.project / "src/new.shader.meta", c.registry):
            prior = target.read_bytes() if target.exists() else None
            if target == c.registry:
                rows = json.loads(prior)
                rows["runs"][0]["state"] = "completed"
                write(source, rows)
            else:
                write(source, dict(sessionId=SESSION, at="2026-12-01T12:00:01+00:00"))
            actual = self.launch(ASSET, PATCH_REPLACEMENT=str(source), PATCH_REGISTRY=str(target))
            self.assertEqual((73, encode(event(c, ASSET)), b""), actual)
            self.assertFalse(source.exists() or c.words.exists() or c.edited.exists() or c.index.exists())
            if prior is None:
                target.unlink()
            else:
                target.write_bytes(prior)

    def test_no_replay_after_publication(self):
        c = self.case
        for layout in (False, True):
            if layout:
                active.linked(c)
            for name in (c.words.name, c.edited.name, c.index.name):
                for failure in ("OPEN_KILL", "OPEN_ERROR"):
                    with self.subTest(layout=layout, name=name, failure=failure):
                        for path in (c.words, c.edited, c.index):
                            path.unlink(missing_ok=True)
                        self.assertEqual(SILENT, c.call(event(c, ASSET), backend="python", **self.env))
                        expected = active.files(c)
                        for path in (c.words, c.edited, c.index):
                            path.unlink()
                        c.calls.write_bytes(b"")
                        answer = self.launch(ASSET, OPEN_AFTER=name, **{failure: "1"})
                        self.assertEqual(b"", c.calls.read_bytes())
                        if failure == "OPEN_KILL":
                            self.assertEqual((-signal.SIGKILL, b"", b""), answer)
                            self.assertEqual(SILENT, c.call(event(c, ASSET), backend="python", **self.env))
                        else:
                            self.assertEqual(SILENT, answer)
                        self.assertEqual(expected, active.files(c))
