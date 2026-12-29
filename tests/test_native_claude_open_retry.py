"""Darwin-only interruption and replay comparison for active Claude edit openings."""
import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest

from native_pretool_support import PROJECT, environment, result
from test_native_claude_open import Opening, SESSION, SILENT, state, write

POINTS = ("compaction-user-words.json", SESSION + ".newfiles", ".mutation-baseline.json",
          "continuation.json", SESSION + ".edited", SESSION)

# Stop only after the real Python owner completed the respective write.
INTERRUPT = """
import sys,os,signal
sys.path.insert(0,sys.argv[1])
import claude_pretool_gate as gate
import agent_compaction_user_words as words
import agent_continuation_checkpoint as checkpoint
owner, key = [(words, '_save'), (gate, 'record_new_file'),
              (checkpoint, 'atomic_write_json'), (checkpoint, 'write_continuation_packet'),
              (gate, 'record_edit_activity'), (gate, 'record_session_project')][int(sys.argv[2])]
real = getattr(owner,key)
def stop(*a, **kw):
    real(*a, **kw)
    os.kill(os.getpid(),signal.SIGKILL)
setattr(owner,key,stop)
sys.exit(gate.main())
"""

# The native parent is still waiting for the retry at this point. Test
# nonblocking acquisition in the retry process, then run the real launcher.
RETRY = """
import fcntl,os,sys,io,runpy
from pathlib import Path
base=Path(os.environ['HOME'])
payload=sys.stdin.buffer.read()
with (base/'calls').open('ab') as log:
    log.write(payload)
for lock in Path('.moru').rglob('*.lock'):
    with lock.open('a+b') as fd:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
if 'COMPACT_ON_RETRY' in os.environ:
    with Path(os.environ['COMPACT_ON_RETRY']).open('ab') as transcript:
        transcript.write(b'{"type":"system","subtype":"compact_boundary"}\\n')
sys.stdin=io.TextIOWrapper(io.BytesIO(payload))
sys.argv=sys.argv[1:]
runpy.run_path(sys.argv[0],run_name='__main__')
"""


@unittest.skipUnless(sys.platform == "darwin", "Darwin loader interposition")
class OpeningRetry(Opening):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.library = Path(tmp.name).resolve() / "interrupt.dylib"
        source = Path(__file__).parent / "fixtures/pretool_patch_interrupt.c"
        subprocess.run(["cc", "-dynamiclib", "-Wall", "-Werror", source, "-o", cls.library],
                       check=True, timeout=30)

    def start(self, layout):
        c = self.prepare(layout, 12, True)
        c.activity.mkdir(exist_ok=True)
        c.edited.touch()
        helper = c.base / "retry.py"
        helper.write_text(RETRY)
        (c.base / "python3").write_text(f'#!/bin/sh\nexec "{sys.executable}" -B "{helper}" "$@"\n')
        self.original = self.save()
        self.python_env = dict(environment(c.base), MORU_AUTO_WORK_START="0", MORU_LAUNCHER_BACKEND="python",
                               **self.worker_env)
        return c

    def native(self, **inject):
        c = self.c
        env = dict(environment(c.base), **self.env, **inject, DYLD_INSERT_LIBRARIES=str(self.library))
        return result(subprocess.run([c.launcher.with_name("moru-hook-native"), c.launcher, c.alias],
                                     cwd=c.project, env=env, input=self.raw, capture_output=True, timeout=30))

    def interrupt(self, point):
        c = self.c
        child = subprocess.run([sys.executable, "-B", "-c", INTERRUPT, str(PROJECT / "scripts"), str(point)],
                               cwd=c.project, env=self.python_env, input=self.raw, capture_output=True, timeout=30)
        self.assertEqual((-signal.SIGKILL, b"", b""), result(child))

    def retry(self):
        return self.c.call(self.raw, backend="python", MORU_AUTO_WORK_START="0", **self.worker_env)

    def compare_retry(self, layout, action):
        c = self.start(layout)
        for step, name in enumerate(POINTS):
            with self.subTest(step=name):
                self.original()
                self.interrupt(step)
                changes = dict(OPEN_AFTER=name)
                if action == "error":
                    changes["OPEN_ERROR"] = "1"
                else:
                    data = json.loads(c.registry.read_bytes())
                    if action == "owner":
                        data["runs"][0]["resume_generation"] += 1
                    else:
                        data["runs"][-1]["state"] = "completed"
                    write(c.registry, data)
                    write(c.base / "replacement", data)
                    (c.base / "replacement").chmod(c.registry.stat().st_mode & 0o777)
                    changes["OPEN_REGISTRY"] = str(c.base / "replacement")
                expected = self.retry()
                reference = state(c)
                self.original()
                c.calls.write_bytes(b"")
                actual = self.native(**changes)
                self.assertEqual(self.raw if action != "peer" else b"", c.calls.read_bytes())
                self.assertEqual(expected, actual)
                if action == "owner":
                    self.assertIn(b'"deny"', actual[1])
                self.assertEqual(reference, state(c))

    def test_primary_error(self):
        self.compare_retry(False, "error")

    def test_linked_error(self):
        self.compare_retry(True, "error")

    def test_primary_owner_change(self):
        self.compare_retry(False, "owner")

    def test_linked_owner_change(self):
        self.compare_retry(True, "owner")

    def test_primary_peer_progress(self):
        self.compare_retry(False, "peer")

    def test_linked_peer_progress(self):
        self.compare_retry(True, "peer")

    def test_protected_after_offset(self):
        c = self.start(True)
        before = c.policy.read_bytes()
        changed = json.loads(before)
        changed["protected_branches"].append("topic/edit")
        self.interrupt(0)
        write(c.policy, changed)
        expected = self.retry()
        self.assertIn(b'"deny"', expected[1])
        reference = state(c)
        self.original()
        replacement = c.base / "policy"
        c.policy.rename(replacement)
        c.policy.write_bytes(before)
        subprocess.run(["git", "update-index", "--refresh"], cwd=c.project,
                       env=self.python_env, check=True, timeout=10)
        actual = self.native(OPEN_AFTER=POINTS[0], OPEN_POLICY=str(replacement))
        self.assertEqual(self.raw, c.calls.read_bytes())
        self.assertEqual(expected, actual)
        self.assertEqual(reference, state(c))
        self.assertFalse(c.budget.exists() or self.sidecar.exists())

    def test_note_only_from_python_once(self):
        c = self.start(False)
        original = c.transcript.read_bytes()
        c.words.write_text(json.dumps(dict(offset=0, boundaries=0, answered=0,
                                          words=["test words"], before=[])))
        reset = self.save()
        self.interrupt(0)
        c.transcript.write_bytes(original + b'{"type":"system","subtype":"compact_boundary"}\n')
        expected = self.retry()
        self.assertEqual(1, expected[1].count(b"test words"))
        reference = state(c)
        reset()
        c.transcript.write_bytes(original)
        answer = self.native(OPEN_AFTER=POINTS[0], OPEN_ERROR="1",
                             COMPACT_ON_RETRY=str(c.transcript))
        self.assertEqual(self.raw, c.calls.read_bytes())
        self.assertEqual(expected, answer)
        self.assertEqual(reference, state(c))
        self.assertEqual(SILENT, self.retry())
        self.assertEqual(1, json.loads(c.words.read_bytes())["answered"])

    def crash(self, layout):
        c = self.start(layout)
        for step, name in enumerate(POINTS):
            with self.subTest(step=name):
                self.original()
                self.interrupt(step)
                interrupted = state(c)
                expected = self.retry()
                reference = state(c)
                self.original()
                self.assertEqual((-signal.SIGKILL, b"", b""), self.native(OPEN_AFTER=name, OPEN_KILL="1"))
                self.assertEqual(interrupted, state(c))
                self.assertEqual(expected, self.retry())
                self.assertEqual(reference, state(c))

    def test_primary_crash(self):
        self.crash(False)

    def test_linked_crash(self):
        self.crash(True)

    def torn_write(self, layout, fresh=False):
        c = self.start(layout)
        if fresh:
            c.edited.unlink()
            c.activity.rmdir()
            self.original = self.save()
        self.assertEqual(SILENT, self.retry())
        reference = state(c)
        # Words create/write/replace, budget create/write, baseline
        # create/write/chmod/replace, directory chmod, packet create/write/
        # fsync/replace/directory fsync, activity truncate, index mkdir x2,
        # index create/write. A final sentinel proves the exact count.
        # First use also creates the activity directory and marker.
        count = 22 if fresh else 20
        for step in range(1, count + 2):
            with self.subTest(step=step):
                self.original()
                c.calls.write_bytes(b"")
                rc, out, err = self.native(POST_CRASH="1", OPEN_CRASH="1", PATCH_CRASH_STEP=str(step))
                self.assertEqual((b"", b"", b""), (out, err, c.calls.read_bytes()))
                self.assertEqual(-signal.SIGKILL if step <= count else 0, rc)
                self.assertEqual(SILENT, self.retry())
                actual = state(c)
                # Interrupting the private random-name temporary can leave
                # it behind. It must never become a packet or change recovery.
                for path in actual.keys() - reference.keys():
                    self.assertRegex(path.name, r"^\.(mutation-baseline|continuation)\.json\.[0-9a-f]{32}\.tmp$")
                    del actual[path]
                self.assertEqual(reference, actual)

    def test_primary_torn_write(self):
        self.torn_write(False)

    def test_linked_torn_write(self):
        self.torn_write(True)

    def test_first_use_torn_write(self):
        self.torn_write(False, fresh=True)
