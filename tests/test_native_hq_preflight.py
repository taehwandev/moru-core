"""Compare the public Python preflight entry with a source-bound native transaction."""
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
BINARY = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / ".moru/cargo")) / "release/moru-native-launcher"
SHELLS = {
    "claude": dict(CLAUDECODE="1", CLAUDE_CODE_ENTRYPOINT="cli", CLAUDE_CODE_SESSION_ID="parent", GIT_EDITOR="true"),
    "codex": dict(CODEX_THREAD_ID="parent", CODEX_CI="1", CODEX_MANAGED_BY_NPM="1"),
}
DRIVER = """
import sys
from pathlib import Path
sys.path.insert(0,sys.argv.pop(1))
import agent_sub_run_preflight as p
from support.native_probe_transport import NativeProbe
sys.executable=sys.argv.pop(1)
backend=sys.argv.pop(1)
if backend=='reference':
    NativeProbe.available=staticmethod(lambda:False)
elif backend=='probe':
    p._NATIVE_ISOLATIONS={'readonly','worktree'}
elif backend=='direct':
    def unexpected(payload):
        raise AssertionError('unexpected native attempt')
    p._native_preflight=unexpected
original=p._start_bound_run
def spy(*a,**kw):
    Path('fallback').touch()
    return original(*a,**kw)
p._start_bound_run=spy
sys.exit(p.main())
"""
FAKE = """
import json,os,sys,time
from pathlib import Path
with open('calls','a') as f:
    print(json.dumps([sys.argv[1:],dict(os.environ)],sort_keys=True),file=f)
mode=os.environ['CASE']
if mode=='timeout': time.sleep(4)
if mode=='failure': sys.exit('오류'*220)
if mode=='missing': sys.exit()
if mode=='peer':
    import fcntl
    Path('.moru').mkdir(exist_ok=True)
    with open('.moru/.run-registry.json.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        Path('.moru/run-registry.json').write_text('{"runs":[{"run_id":"peer","state":"running"}]}')
        time.sleep(.05)
base=Path.cwd()
file=base/('.moru/runs/id' if mode!='outside' else 'outside')/'preflight.json'
file.parent.mkdir(parents=True,exist_ok=True)
data=dict(project=str(base) if mode!='project' else '/',runtime_session=dict(session_id='s' if mode!='session' else 'x'))
file.write_text(json.dumps(data) if mode!='malformed' else '{oops')
print('- run id: id')
print('- evidence:',file)
"""


@unittest.skipUnless(BINARY.is_file(), "requires release moru-native-launcher")
class Parity(unittest.TestCase):
    def setUp(self):
        self.shell = {}
        self.backend = "probe"
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.work = self.home / "한글"
        self.work.mkdir()
        folder = self.home / ".moru/bin"
        folder.mkdir(parents=True)
        (folder.parent / "moru-root").write_text(str(ROOT))
        (folder / "moru-hook").touch()
        (folder / "moru-hook-native").symlink_to(BINARY.resolve())
        self.child = self.home / "child"
        self.child.write_text(f"#!{sys.executable}\n" + FAKE)
        self.child.chmod(0o700)
        self.args = ["--requesting-project", self.home, "--target", self.work, "--work-dir", self.work,
                     "--rules", ROOT, "--isolation", "readonly", "--session-id", "s", "--brief-file", "-",
                     "--req-id", "r", "--hq-run-id", "hq"]

    def pair(self, *args, case="success", text="점검", runtime="codex", native=True, count=1):
        env = dict(PATH=os.environ["PATH"], HOME=str(self.home), CASE=case, MORU_SUB_RUN_START_TIMEOUT_SECONDS="1",
                   CODEX_THREAD_ID="parent", CLAUDE_CODE_SESSION_ID="parent", MORU_SESSION_ID="parent",
                   MORU_RUN_ID="parent", MORU_RAW_AGENTS_GRANT="parent", MORU_HQ_APPROVED_EFFECT="destructive")
        if self.shell:
            del env["CODEX_THREAD_ID"], env["CLAUDE_CODE_SESSION_ID"]
            env.update(self.shell)
            env[runtime.upper() + "_PROJECT_DIR"] = str(self.home)
        results, times = [], []
        for backend in ("reference", self.backend):
            start = time.monotonic()
            done = subprocess.run([sys.executable, "-B", "-c", DRIVER, ROOT / "scripts", self.child, backend,
                                   *self.args, "--runtime", runtime, *args], cwd=self.work, env=env,
                                  input=text.encode(), capture_output=True, timeout=12)
            times.append(round((time.monotonic()-start)*1000, 2))
            fallback = self.work / "fallback"
            if backend != "reference" and count:
                self.assertEqual(fallback.exists(), not native, done.stderr[:200])
            fallback.unlink(missing_ok=True)
            files = {str(f.relative_to(self.work)): f.read_bytes() for f in self.work.rglob("*")
                     if f.is_file() and ".git" not in f.parts}
            self.assertEqual(len(files.get("calls", b"").splitlines()), count, done.stderr[:200])
            results.append((done.returncode, done.stdout, done.stderr, files))
            for path in ("outside", ".moru/runs"):
                if (self.work / path).exists():
                    shutil.rmtree(self.work / path)
            (self.work / "calls").unlink(missing_ok=True)
        self.assertEqual(*results)
        self.assertEqual(results[0][0], 75 if case == "timeout" else 0 if case in ("success","peer") and count else 1)
        return times

    def test_readonly_shells(self):
        for runtime, shell in SHELLS.items():
            self.shell = shell
            self.backend = "probe"
            self.pair(runtime=runtime)
            self.backend = "direct"
            self.pair(runtime=runtime, native=False)

    def test_profiles(self):
        for runtime in ("codex", "agy", "claude", "grok", "antigravity"):
            for flags in ([], ["--rebind-to-runtime-session"]):
                for route in ("review", "analysis", "triage"):
                    self.pair(*flags, "--command", route, runtime=runtime)
                    self.pair(*flags, "--command", route, "--approved-effect", "git_write", runtime=runtime, count=0)
        print("readonly reference/native ms", self.pair())

    def test_failures(self):
        for case in ("outside", "project", "session", "malformed", "missing", "failure", "timeout"):
            self.pair(case=case)
        for flags in (["--approved-path", "/bad"], ["--approved-discard", "/bad", "id"],
                      ["--requested-effect", "external_write"], ["--requested-effect", "destructive"]):
            self.pair(*flags, count=0)
        self.pair(case="peer")
        self.pair("--approved-path", "", count=0)
        self.pair(text="[live-check:runtime] check", native=False)
        self.pair("--raw-agents-ttl-seconds", "5", native=False)
        self.pair("--raw-agents-ttl-seconds", "5", case="failure", native=False)
        self.pair("--allow-raw-agents", case="failure", native=False)
        folder = self.home / ".moru/hq/sub-requests"
        folder.mkdir(parents=True)
        (folder / "r.json").write_text('{"reqId":"r","approvedDiscard":["/bad"]}')
        self.pair(count=0)

    def test_text(self):
        for n in (395, 396, 397, 398, 399, 400, 401, 3000):
            self.pair(text="한"*n + "\r\n둘\r\n셋\r\n넷")
        rng = random.Random(7601)
        for _ in range(int(os.environ.get("HQ_RANDOM", 5))):
            self.pair(text="글"*rng.randrange(405) + "".join(rng.choices("한a\r\n😀\u2028", k=rng.randrange(1,5000))),
                      runtime=rng.choice(["codex", "agy", "claude"]))

    def test_importing_caller_and_lost_reply(self):
        driver = DRIVER.replace("sys.exit(p.main())", "import agent_sub_run; sys.exit(agent_sub_run.main())")
        argv = [sys.executable, "-B", "-c", driver, ROOT / "scripts", self.child, "probe",
                "--project", self.home, "preflight", *self.args[2:], "--runtime", "codex"]

        def invoke():
            return subprocess.run(argv, input=b"Audit", cwd=self.work, capture_output=True, timeout=10,
                                  env=dict(PATH=os.environ["PATH"], HOME=str(self.home), CASE="success"))

        done = invoke()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["approvedEffect"], "read")
        self.assertFalse((self.work / "fallback").exists())
        entry = self.home / ".moru/bin/moru-hook-native"
        entry.unlink()
        entry.write_text(f'#!/bin/sh\n"{BINARY.resolve()}" "$@" >/dev/null\nexit 1\n')
        entry.chmod(0o700)
        self.assertIn(b"outcome unknown", invoke().stderr)
        self.assertFalse((self.work / "fallback").exists())
        self.assertEqual(len((self.work / "calls").read_text().splitlines()), 2)
