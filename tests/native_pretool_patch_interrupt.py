"""Explicit macOS release check. Build a private test library and kill only our own child."""

import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile

import test_native_pretool_patch as gate
from native_pretool_support import encode, environment


class InterruptPatch(gate.PatchFixture):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.library = Path(directory.name).resolve() / "interrupt.dylib"
        source = Path(__file__).parent / "fixtures/pretool_patch_interrupt.c"
        subprocess.run(["cc", "-dynamiclib", "-Wall", "-Werror", source, "-o", cls.library],
                       check=True, timeout=30)

    def test_first_patch(self):
        # Offset temp open, write, rename. Local directory, marker open, truncate.
        # Global and index directories, index open, append.
        self.interrupt(10, gate.event(self.case))

    def test_repeated_patch(self):
        c = self.case
        self.assertEqual(gate.edits.SILENT, c.call(gate.event(c), backend="python"))
        with c.transcript.open("ab") as out:
            out.write(b"{}\n")
        self.interrupt(4, gate.event(c))  # Offset replacement and marker truncate only.

    def test_addition(self):
        self.interrupt(10, gate.event(self.case, gate.ADD))
        self.assertFalse((self.case.project / "src/new.py").exists())

    def test_second_link_fails_before_any_effect_then_recovers(self):
        c = self.case
        second = c.project / "src/second.py"
        second.write_text("before\n")
        self.fail_second_then_restore(gate.event(c, gate.PAIR), second)

    def test_add_then_bad_update_recovers(self):
        c = self.case
        (c.project / "src/second.py").write_text("before\n")
        self.fail_second_then_restore(gate.event(c, gate.MIXED), c.source)
        self.assertFalse((c.project / "src/new.py").exists())

    def fail_second_then_restore(self, request, second):
        c = self.case
        link = c.base / "alias"
        os.link(second, link)
        c.check_path(request)
        before = c.snapshot()
        # Only the second link count fails under lock. The interposer counts
        # writes to the replay pipe too. Kill the launcher on its first write:
        # any earlier effect would prevent the interpreter receiving the input.
        c.calls.write_bytes(b"")
        env = dict(environment(c.base), PATH=str(c.base), PATCH_CRASH_STEP="1",
                   DYLD_INSERT_LIBRARIES=str(self.library))
        raw = b" \t" + encode(request) + b"\n"
        child = subprocess.run([c.launcher.with_name("moru-hook-native"), c.launcher, c.alias],
                               env=env, cwd=c.project, input=raw, capture_output=True, timeout=25)
        self.assertEqual(-signal.SIGKILL, child.returncode)
        self.assertEqual((raw, b"", b"x"), (child.stdout, child.stderr, c.calls.read_bytes()))
        self.assertEqual(before, c.snapshot())
        link.unlink()
        self.interrupt(10, request)

    def interrupt(self, effects, request):
        c = self.case
        roots = c.state, c.base / "state"
        saved = c.base / "original"
        for root in roots:
            if root.exists():
                shutil.copytree(root, saved / root.name)
        self.assertEqual(gate.edits.SILENT, c.call(request, backend="python"))
        expected = c.snapshot()
        for step in range(1, effects + 2):
            with self.subTest(step=step):
                for root in roots:
                    if root.exists():
                        shutil.rmtree(root)
                    if (saved / root.name).exists():
                        shutil.copytree(saved / root.name, root)
                old = c.snapshot()
                c.calls.write_bytes(b"")
                env = dict(environment(c.base), PATH=str(c.base), PATCH_CRASH_STEP=str(step),
                           DYLD_INSERT_LIBRARIES=str(self.library))
                # Invoke the same private binary directly. The system shell
                # strips loader variables before executing a trampoline.
                child = subprocess.run([c.launcher.with_name("moru-hook-native"), c.launcher, c.alias],
                                       env=env, cwd=c.project, input=encode(request),
                                       capture_output=True, timeout=25)
                self.assertEqual((b"", b"", b""), (child.stdout, child.stderr, c.calls.read_bytes()))
                if step > effects:
                    self.assertEqual(0, child.returncode)
                    self.assertEqual(expected, c.snapshot())
                    continue
                self.assertEqual(-signal.SIGKILL, child.returncode)
                for path in (self.packet, c.registry, c.evidence):
                    self.assertEqual(old[str(path.relative_to(c.base))], path.read_bytes())
                self.assertFalse(self.sidecar.exists() or c.budget.exists())
                if c.index.exists():
                    self.assertIn(c.index.read_bytes(), (b"", f"{c.project}\n".encode()))
                if c.edited.exists():
                    self.assertEqual(b"", c.edited.read_bytes())
                if c.words.exists():
                    key = str(c.words.relative_to(c.base))
                    self.assertIn(c.words.read_bytes(), (old.get(key), expected[key]))
                # If a temporary file survived, Python owns recovery.
                for backend in ("auto", "python"):
                    self.assertEqual(gate.edits.SILENT, c.call(request, backend=backend))
                    self.assertEqual(expected, c.snapshot())
