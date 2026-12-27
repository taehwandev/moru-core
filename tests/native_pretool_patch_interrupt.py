"""Explicit macOS release check. Build a private test library and kill only our own child."""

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
        self.interrupt(10)

    def test_repeated_patch(self):
        c = self.case
        self.assertEqual(gate.edits.SILENT, c.call(gate.event(c), backend="python"))
        with c.transcript.open("ab") as out:
            out.write(b"{}\n")
        self.interrupt(4)  # Offset replacement and marker truncate only.

    def interrupt(self, effects):
        c = self.case
        request = gate.event(c)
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
