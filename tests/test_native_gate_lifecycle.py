"""Compare the native gate launcher with a real temporary Python run."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import fcntl
import hashlib
import json
import os
import re
import resource
import signal
import stat
from datetime import datetime, timedelta, timezone
from statistics import median
from time import perf_counter, sleep
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from native_launcher_support import require_launcher_binary

HOOK = ROOT / "scripts/agent-hook.py"
try:
    BIN = require_launcher_binary("MORU_TEST_NATIVE_LAUNCHER" if os.environ.get("MORU_TEST_NATIVE_LAUNCHER")
                                  else "MORU_GATE_BINARY")
except unittest.SkipTest:
    BIN = None
SESSION = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
GATE = ["gate", "--gate-name", "tests", "--status", "SUCCESS", "--gate-evidence", "Parser examples passed",
        "--field", "check=python3 -m unittest tests.test_parser", "--field", "result=4 tests passed, exit 0"]
BATCH = ["gate-batch", "--gate-record", json.dumps({
    "gate": "tests", "status": "SUCCESS", "evidence": GATE[6],
    "fields": dict(item.split("=", 1) for item in GATE[8::2])})]


@unittest.skipUnless(sys.platform == "darwin" and BIN is not None, "requires a macOS gate launcher")
class NativeGate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.project = home / "project"
        self.project.mkdir()
        self.env = dict(HOME=str(home), PATH=os.environ["PATH"], CODEX_THREAD_ID=SESSION)
        if self._testMethodName.startswith(("test_claude", "test_agy")):
            key = ("CLAUDE_CODE_SESSION_ID" if self._testMethodName.startswith("test_claude")
                   else "ANTIGRAVITY_CONVERSATION_ID")
            self.env[key] = self.env.pop("CODEX_THREAD_ID")
        self.state = self.project / ".moru"
        self.launcher = home / ".moru/bin/moru-hook.py"
        self.launcher.parent.mkdir(parents=True)
        self.launcher.touch()
        (home / "bin").mkdir()
        for name in ("git", "ps"):
            (home / "bin" / name).symlink_to(shutil.which(name))
        self.path = str(home / "bin")
        (home / ".moru/moru-root").write_text(str(ROOT))
        (self.project / ".gitignore").write_text(".moru/\n.env\n.env.*\n!.env.example\n!.env.sample\n")
        for args in (["init", "-q"], ["add", ".gitignore"],
                     ["-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "init"]):
            subprocess.run(["git", *args], cwd=self.project, env=self.env, check=True)
        route = {"test_plain": "webperf", "test_cleanup": "cleanup", "test_review": "review"}.get(
            self._testMethodName, "feature")
        effect = ["--requested-effect", "destructive", "--approved-effect", "destructive"] if route == "cleanup" else []
        self.reference(["start", "--command", route, "--request", "Implement a local parser and test it",
                        "--intent", "local-parser", "--target-summary", "local parser", *effect])
        self.run_dir = next((self.state / "runs").iterdir())
        self.original = home / "original"
        shutil.copytree(self.state, self.original)

    def reference(self, args):
        result = subprocess.run([sys.executable, HOOK, *args, "--rules", ROOT, "--project", self.project],
                                cwd=self.project, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def native(self, args, **env):
        return subprocess.run([BIN, self.launcher, *args, "--rules", ROOT, "--project", self.project],
                              cwd=self.project, env={**self.env, "PATH": self.path, **env},
                              capture_output=True, text=True, timeout=10)

    def restore(self):
        shutil.rmtree(self.state)
        shutil.copytree(self.original, self.state)

    def snapshot(self, normalize=False):
        result = {}
        for file in self.state.rglob("*"):
            if not file.is_file():
                continue
            raw = file.read_bytes()
            if normalize:
                raw = re.sub(rb'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?\+00:00', b'UTC', raw)
                raw = re.sub(rb'"hook_total": \d+', b'"hook_total": 0', raw)
            result[file.relative_to(self.state)] = (stat.S_IMODE(file.stat().st_mode), raw)
        return result

    def test_parity(self):
        self.maxDiff = 2000
        elapsed = {self.native: [], self.reference: []}
        for index, args in enumerate([GATE, BATCH, GATE, BATCH]):
            if index == 2:
                registry = self.original / "run-registry.json"
                data = json.loads(registry.read_text())
                data["runs"][0]["updated_at"] = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
                registry.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
            if index % 2:
                args = args + ["--evidence", self.run_dir / "preflight.json"]
            outputs = []
            for runner in (self.reference, self.native):
                self.restore()
                start = perf_counter()
                proc = runner(args)
                elapsed[runner].append((perf_counter() - start) * 1000)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                outputs.append((proc.stdout, proc.stderr, proc.returncode, self.snapshot(True)))
            self.assertEqual(outputs[0][:3], outputs[1][:3])
            self.assertEqual(outputs[0][3].keys(), outputs[1][3].keys())
            for name, value in outputs[0][3].items():
                self.assertEqual(value, outputs[1][3][name], str(name))
        print({runner.__name__: median(values) for runner, values in elapsed.items()})
        self.declined(self.batch({"gate": "retrospective check",
                                  "fields": {"outcome": "no_reusable_gap", "observation": "not_needed",
                                             "skills_checked": "unknown_skill", "memory_decision": "not_needed"}}))
        self.compare(["gate-batch", "--gate-record", json.dumps({"gate": "retrospective check",
            "evidence": "Fixture lifecycle verifies the existing gate contract",
            "fields": {"skills_checked": "agent_operating_skill", "outcome": "no_reusable_gap",
                       "observation": "not_needed", "alignment_evidence": "Isolated fixture matches target",
                       "causal_assessment": "Observed ledger contents in a temporary project",
                       "learning_decision": "Keep existing ledger checks", "memory_decision": "not_needed",
                       "memory_reason": "Synthetic test fixture has no durable project guidance"}})])
        self.reference(["review", "--review-scope", "no-change", "--review-outcome", "pass",
                        "--code-review-evidence", "No project changes after the isolated ledger comparison",
                        "--docs-freshness-evidence", "No source or documentation changes in this fixture"])
        self.reference(["finish"])
        registry = json.loads((self.state / "run-registry.json").read_text())
        self.assertEqual("completed", registry["runs"][0]["state"])

    def compare(self, args):
        frozen = self.project.parent / "frozen"
        shutil.copytree(self.state, frozen)
        expected = self.reference(args)
        before = self.snapshot(True)
        shutil.rmtree(self.state)
        shutil.copytree(frozen, self.state)
        shutil.rmtree(frozen)
        actual = self.native(args)
        self.assertEqual((expected.returncode, expected.stdout, expected.stderr),
                         (actual.returncode, actual.stdout, actual.stderr))
        self.assertEqual(before.keys(), self.snapshot(True).keys())
        for name, data in self.snapshot(True).items():
            self.assertEqual(before[name], data, str(name))

    def test_claude_parity(self):
        self.test_parity()

    def test_agy_parity(self):
        self.test_parity()

    def test_claude_publication(self):
        self.test_publication_windows()

    def test_agy_publication(self):
        self.test_publication_windows()

    def test_claude_identity(self):
        # An outer agent's process would outrank the inherited IDs under test.
        if not self.named_parent("detached", detached=True):
            return
        sys.path.insert(0, str(ROOT / "scripts"))
        import agent_run_owner
        self.assertEqual(agent_run_owner.runtime_ancestor(), ("", ""))
        self.compare(GATE)
        self.declined(CLAUDE_CODE_SESSION_ID="foreign")
        self.declined(CODEX_THREAD_ID="foreign")
        self.declined(ANTIGRAVITY_CONVERSATION_ID="foreign")
        self.declined(ANTIGRAVITY_AGENT="1")
        self.env.update(MORU_AI_TOOL="Claude", CODEX_THREAD_ID="parent")
        self.compare(BATCH)
        self.declined(MORU_AI_TOOL="codex")
        self.declined(MORU_WORKER_EVIDENCE=str(self.run_dir / "preflight.json"))

    def test_claude_parent(self):
        if not self.named_parent("claude"):
            return
        sys.path.insert(0, str(ROOT / "scripts"))
        import agent_run_owner
        self.assertEqual(agent_run_owner.runtime_ancestor()[0], "claude")
        self.declined(CLAUDE_CODE_SESSION_ID="foreign")
        self.declined(MORU_AI_TOOL="codex", CODEX_THREAD_ID="foreign")
        # The Claude process outranks IDs a child shell inherited from another runtime.
        for key in ("CODEX_THREAD_ID", "ANTIGRAVITY_CONVERSATION_ID"):
            with self.subTest(key=key):
                self.restore()
                self.env[key] = "foreign"
                self.compare(GATE)
                del self.env[key]

    def test_agy_identity(self):
        self.declined(ANTIGRAVITY_CONVERSATION_ID="foreign")
        self.declined(ANTIGRAVITY_CONVERSATION_ID="", ANTIGRAVITY_AGENT="1")
        self.env.update(MORU_AI_TOOL="agy", CLAUDE_CODE_SESSION_ID="parent")
        self.compare(BATCH)
        self.declined(MORU_AI_TOOL="claude")
        self.declined(MORU_PARENT_EVIDENCE_READONLY="1")

    def test_environment(self):
        for name in ("GIT_PAGER MORU_CLI_LAUNCHED MORU_CLI_SESSION_ID MORU_HARNESS_MODE MORU_PROJECT_ROOT "
                     "MORU_AGY_HARNESS_PROMPT MORU_SESSION_ID MORU_PROJECT_ID MORU_TASK_ID MORU_RUN_ID "
                     "MORU_HISTFILE MORU_USER_ZDOTDIR MORU_STARTUP_COMMAND MORU_ADE_BIN MORU_ADE_CATALOG_PATH "
                     "MORU_HQ_PROJECT_ID MORU_HQ_TASK_ID MORU_HQ_RUN_ID MORU_HQ_ATTEMPT_RUN_ID "
                     "MORU_HQ_SUB_REQUEST_ID MORU_HQ_REQUESTING_PROJECT MORU_HQ_TARGET_REPO "
                     "MORU_HQ_APPROVED_EFFECT").split():
            with self.subTest(name=name):
                self.restore()
                self.env[name] = "fixture"
                self.compare(GATE)
                del self.env[name]
        for name in ("GIT_DIR", "GIT_UNKNOWN", "MORU_UNKNOWN", "MORU_SUB_RUN_SESSION_ID", "MORU_CORE_RUN_ID"):
            self.declined(**{name: "fixture"})

    def test_hq_binding(self):
        from native_session_profiles import APP, HQ
        self.env.update(dict.fromkeys([*APP, *HQ], "fixture"))
        path = self.run_dir / "preflight.json"
        self.env.update(MORU_AI_TOOL="codex", MORU_SUB_RUN_EVIDENCE=str(path),
                        MORU_SUB_RUN_SESSION_ID=SESSION, MORU_CORE_RUN_ID=self.run_dir.name)
        self.declined()
        marker = self.run_dir / "sub-run-binding.json"
        marker.write_text(json.dumps(dict(schema=1, runtime="codex", placeholderSessionId=SESSION,
                                          workDir=str(self.project), rebind=False)))
        self.declined()
        claim = self.run_dir / "sub-run-owner.claim"
        claim.write_text(json.dumps(dict(sessionId="foreign")))
        self.declined()
        claim.write_text(json.dumps(dict(sessionId=SESSION)))
        (self.run_dir / ".sub-run-owner.claim.lock").touch(mode=0o600)
        self.compare(BATCH)
        self.declined(MORU_SUB_RUN_SESSION_ID="other")
        self.declined(MORU_CORE_RUN_ID="other")
        self.declined(MORU_SUB_RUN_EVIDENCE=str(self.project / "preflight.json"))

    def test_rebound(self):
        path = self.run_dir / "preflight.json"
        self.env.update(MORU_AI_TOOL="codex", MORU_SUB_RUN_EVIDENCE=str(path),
                        MORU_SUB_RUN_SESSION_ID=SESSION, MORU_CORE_RUN_ID=self.run_dir.name,
                        CODEX_THREAD_ID="bbbbbbbb-bbbb-cccc-dddd-eeeeeeeeeeee")
        marker = self.run_dir / "sub-run-binding.json"
        marker.write_text(json.dumps(dict(schema=1, runtime="codex", placeholderSessionId=SESSION,
                                          workDir=str(self.project), rebind=True)))
        self.declined()
        self.reference(GATE)
        self.assertEqual(json.loads(path.read_text())["sub_run_rebind"]["from"], SESSION)
        self.compare(BATCH)
        (self.run_dir / "sub-run-rebind.claim").write_text(json.dumps(dict(sessionId="foreign")))
        self.declined()

    def named_parent(self, name, detached=False):
        # Run the fixture under a real named process so both resolvers see the same birth token.
        # Detached, that process is reparented to init and no outer runtime stays above it.
        if os.environ.get("GATE_PARENT_FIXTURE") != name:
            parent = self.project.parent / name
            stub = """#include <unistd.h>
#include <sys/wait.h>
static int run(char **argv) {
    int status;
    pid_t child = fork();
    if (!child) { execv(argv[1], argv + 1); _exit(127); }
    return child < 0 || waitpid(child, &status, 0) != child || !WIFEXITED(status) || WEXITSTATUS(status);
}
int main(int argc, char **argv) {
#ifdef DETACHED
    int report[2];
    char failed = 1;
    if (pipe(report)) return 1;
    pid_t middle = fork();
    if (!middle) {
        if (fork()) _exit(0);
        close(report[0]);
        while (getppid() != 1) usleep(1000);
        failed = run(argv);
        _exit(write(report[1], &failed, 1) != 1);
    }
    close(report[1]);
    return middle < 0 || waitpid(middle, 0, 0) != middle || read(report[0], &failed, 1) != 1 || failed;
#else
    return run(argv);
#endif
}
"""
            flags = ["-DDETACHED"] if detached else []
            subprocess.run(["cc", *flags, "-x", "c", "-", "-o", parent], input=stub, text=True, check=True)
            subprocess.run([parent, sys.executable, __file__,
                            "NativeGate." + self._testMethodName], check=True,
                           env={**self.env, "GATE_PARENT_FIXTURE": name, "MORU_TEST_NATIVE_LAUNCHER": str(BIN)})
            return False
        return True

    def test_muse_parent(self):
        if self.named_parent("muse"):
            self.declined()
            self.env["MORU_AI_TOOL"] = "codex"
            self.compare(GATE)

    def test_agy_parent(self):
        if not self.named_parent("agy"):
            return
        sys.path.insert(0, str(ROOT / "scripts"))
        import agent_run_owner
        runtime, identity = agent_run_owner.runtime_ancestor()
        self.assertEqual(runtime, "antigravity")
        del self.env["ANTIGRAVITY_CONVERSATION_ID"]
        self.env["CODEX_THREAD_ID"] = "parent"
        marks = Path(self.env["HOME"]) / ".moru/agy-hook/process" / identity
        marks.mkdir(parents=True)
        self.declined()
        (marks / "foreign").touch()
        self.declined()
        (marks / SESSION).touch()
        self.declined()
        os.utime(marks / "foreign", (1, 1))
        (marks / "alias").symlink_to(marks / SESSION)
        self.compare(GATE)

    def test_preview_rules(self):
        def git(*args):
            subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *args],
                           cwd=self.project, env=self.env, check=True, capture_output=True)

        def check(case, warning=None):
            for markdown in (False, True):
                with self.subTest(case=case, markdown=markdown):
                    self.restore()
                    if case == "invalid-local":
                        (self.state / "structure-rules.json").write_text("{")
                    if markdown:
                        (self.project / "guide.md").write_text("notes")
                    if warning:
                        self.declined()
                        self.assertIn(warning, self.reference(GATE).stdout)
                    else:
                        self.compare(GATE)
            (self.project / "guide.md").unlink(missing_ok=True)
            self.restore()

        git("branch", "-M", "main")
        check("none")
        check("invalid-local", "is not valid JSON")
        rules = self.project / ".agents/structure-rules.json"
        rules.parent.mkdir()
        git("checkout", "-qb", "added")
        rules.write_text('{"limits": {}}')
        git("add", ".agents")
        git("commit", "-qm", "add policy")
        check("added", "changed relative to base")
        git("branch", "-f", "main", "HEAD")
        check("same")
        git("checkout", "-q", "main")
        check("fallback", "HEAD fallback")
        git("checkout", "-q", "added")
        rules.write_text('{"limits": {}, "exclude_paths": []}')
        git("commit", "-qam", "change policy")
        check("changed", "changed relative to base")
        rules.unlink()
        git("commit", "-qam", "delete policy")
        check("deleted", "changed relative to base")
        git("update-ref", "refs/remotes/origin/custom", "HEAD")
        git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/custom")
        check("remote default wins")
        rules.parent.mkdir(exist_ok=True)
        rules.write_text("{")
        git("add", ".agents")
        git("commit", "-qm", "invalid policy")
        git("update-ref", "refs/remotes/origin/custom", "HEAD")
        check("invalid-base", "is not valid JSON")

    def test_preview(self):
        (self.project / "guide.md").write_text("Notes")
        self.compare(GATE)
        (self.project / "code.py").write_text("pass")
        self.declined()
        (self.project / "code.py").rename(self.project / "notes.mdx")
        for index in range(24):
            (self.project / f"file{index}.md").touch()
        self.declined()

    def test_unicode(self):
        text = "한글 e\u0301 😀 \t\n\r\b\f\x01\x1f\x7f \"\\ 끝"
        self.compare([*GATE[:6], text, *GATE[7:-1], "result=4 tests passed " + text])
        self.compare(self.batch(dict(gate="tests", evidence=text + "\0",
                                     fields=dict(check="python3 tests.py", result="4 tests passed"))))
        self.compare([*GATE[:6], "한" * 8192, *GATE[7:]])
        self.declined([*GATE[:6], "한" * 8193, *GATE[7:]])
        self.declined([*GATE[:-1], "result=\x1c0 tests passed"])
        self.declined([*GATE[:-1], "result=0 tests passed 한글"])

    def test_effects(self):
        for effect in ("read", "external_write", "destructive", "git_write"):
            self.restore()
            path = self.run_dir / "preflight.json"
            old = hashlib.sha256(path.read_bytes()).hexdigest()
            data = json.loads(path.read_bytes())
            data["execution_mode"]["read_only"] = effect == "read"
            data["route"]["request_classification"]["intent_envelope"]["effective_effect"] = effect
            raw = json.dumps(data).encode()
            path.write_bytes(raw)
            for name in ("gate-evidence.json", "continuation.json"):
                dep = self.run_dir / name
                dep.write_text(dep.read_text().replace(old, hashlib.sha256(raw).hexdigest()))
            self.compare(GATE)
            self.assertEqual(path.read_bytes(), raw)

    def test_existing(self):
        registry = self.state / "run-registry.json"
        data = json.loads(registry.read_bytes())
        prior = dict(data["runs"][0], run_id="b"*32, evidence_key="d"*64, state="completed")
        data["runs"].insert(0, prior)
        registry.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
        self.reference(GATE)
        refreshed = json.loads(registry.read_bytes())
        refreshed["runs"][1]["updated_at"] = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
        registry.write_text(json.dumps(refreshed, indent=2, sort_keys=True) + "\n")
        before = registry.read_bytes().split(b"    },\n    {\n")[0]
        self.compare(BATCH)
        self.assertEqual(before, registry.read_bytes().split(b"    },\n    {\n")[0])
        self.assertEqual(json.loads(registry.read_bytes())["runs"][0], prior)

    def batch(self, *records):
        return ["gate-batch", *(arg for record in records for arg in ("--gate-record", json.dumps(record)))]

    def source_docs(self):
        return {"gate": "source docs", "fields": {"source": "Project README and workflow cards",
                "takeaway": "Inspect local branch state before any delivery", "required_docs": "ignored"}}

    def test_cleanup(self):
        packet = self.run_dir / "continuation.json"
        data = json.loads(packet.read_bytes())
        data["work"]["objective"] = "로컬 브랜치와 작업 트리 상태 확인"
        packet.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        (self.project / "local.txt").write_text("untracked edit")
        self.compare(["gate", "--gate-name", "ownership", "--status", "SUCCESS",
                      "--field", "evidence=Owner confirmed from registry"])
        self.compare(self.batch(self.source_docs(), *({"gate": gate, "fields": {"evidence": "Compared branch and worktree inventory"}}
                                  for gate in ("protected branches", "merge judgment", "worktree state", "cleanup report"))))
        self.declined(self.batch({"gate": "cleanup report", "evidence": "Reviewed inventory"},
                                 {"gate": "retrospective check", "fields": {"outcome": "reusable_gap"}}))
        self.declined(self.batch({"gate": "ownership", "evidence": "gate skipped"}))

    def test_review(self):
        self.compare(["gate", "--gate-name", "diff review", "--status", "SUCCESS",
                      "--gate-evidence", "Compared tracked files against HEAD"])
        self.declined(self.batch({"gate": "source docs", "fields": {"source": "README"}}))
        self.compare(self.batch(self.source_docs(), {"gate": "risk review", "evidence": "No unresolved issues"},
                                {"gate": "verification", "evidence": "Checked parser tests"}))

    def test_plain(self):
        text = "Measured the parser baseline over 30 local samples"
        first = {"gate": "baseline", "status": "SUCCESS", "evidence": text}
        second = {"gate": "measure", "status": "SUCCESS", "evidence": "Median 35 ms across 30 samples"}
        single = ["gate", "--gate-name", "baseline", "--status", "SUCCESS", "--gate-evidence", text]
        batch = ["gate-batch", "--gate-record", json.dumps(first), "--gate-record", json.dumps(second)]
        self.declined(batch[:-1] + [json.dumps(dict(second, status="FAIL"))])
        self.declined(batch[:-1] + [json.dumps(dict(second, gate="retrospective check"))])
        for args in (single, batch):
            self.restore()
            expected = self.reference(args)
            before = self.snapshot(True)
            self.restore()
            actual = self.native(args)
            self.assertEqual((expected.returncode, expected.stdout, expected.stderr),
                             (actual.returncode, actual.stdout, actual.stderr))
            self.assertEqual(before, self.snapshot(True))

    def declined(self, args=GATE, **env):
        before = self.snapshot()
        result = self.native(args, **env)
        self.assertEqual(result.returncode, 127, result.stdout + result.stderr)
        self.assertIn("failed to exec python3", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(before, self.snapshot())

    def test_refusals(self):
        for gate in ("unknown", "review hook", "retrospective check", "repair"):
            self.declined([*GATE[:2], gate, *GATE[3:]])
        self.declined([*GATE[:4], "FAIL", *GATE[5:]])
        self.declined([*GATE, "--repair-cycle", "1"])
        self.declined([*GATE[:7]])
        self.declined([*GATE[:-1], "result=0 tests passed"])
        self.declined(BATCH[:2] + [BATCH[2].replace("SUCCESS", "FAIL")])
        self.declined(GATE, CODEX_THREAD_ID="foreign")
        self.declined(BATCH, MORU_PARENT_EVIDENCE_READONLY="1")
        for filename, keys, value in [
            ("preflight.json", ["execution_mode", "read_only"], "invalid"),
            ("continuation.json", ["work", "requirements"], []),
            ("continuation.json", ["generation"], 2**53),
            ("continuation.json", ["work", "objective"], "x" * 281),
            ("continuation.json", ["drift", "rules", "head"], "bad"),
            ("run-registry.json", ["runs", 0, "run_id"], "0" * 32),
            ("run-registry.json", ["runs", 0, "resume_generation"], 1),
            ("gate-evidence.json", ["preflight_evidence_sha256"], "0" * 64),
            ("run-registry.json", ["runs", 0, "owner", "pid"], 99999999),
            ("run-registry.json", ["runs", 0, "state"], "completed"),
            ("run-registry.json", ["runs", 0, "updated_at"], "2020-01-01T00:00:00+00:00"),
        ]:
            self.restore()
            path = next(self.state.rglob(filename))
            data = target = json.loads(path.read_text())
            for key in keys[:-1]:
                target = target[key]
            target[keys[-1]] = value
            path.write_text(json.dumps(data, sort_keys=True, separators=(",", ":")))
            if filename == "preflight.json":
                # Keep both dependent bindings valid so only the invalid mode guard can reject it.
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                ledger = self.run_dir / "gate-evidence.json"
                packet = self.run_dir / "continuation.json"
                previous = json.loads(ledger.read_text())["preflight_evidence_sha256"]
                for dependent in (ledger, packet):
                    dependent.write_text(dependent.read_text().replace(previous, digest))
            self.declined()
        self.restore()
        self.declined([*GATE, "--evidence", self.project / "other/preflight.json"])
        for lock in (self.state / ".state.lock.lock", self.state / ".run-registry.json.lock",
                     self.run_dir / ".gate-evidence.json.lock", self.run_dir / ".checkpoint-transaction.lock"):
            with lock.open("rb") as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                self.declined()
        (self.project / "drift.txt").write_text("unobserved work")
        self.declined()

    def test_publication_windows(self):
        # Queue behind the initial native lock holder during its Git capture.
        # Python refreshes before capture, so observe the heartbeat directly.
        marker = self.project.parent / "capture"
        git = Path(self.path) / "git"
        wrapper = git.with_suffix(".sh")
        wrapper.write_text(f'#!/bin/sh\ncase " $* " in *" rev-parse "*|*" status "*) : > "{marker}";; esac\n'
                           f'exec "{git.resolve()}" "$@"\n')
        wrapper.chmod(0o700)
        wrapper.replace(git)
        for window in ("heartbeat", "ledger", "checkpoint"):
            actions = ["peer", "state", "registry", "gate", "checkpoint", "superseded", "resumed", "owner"]
            if window == "ledger":
                actions.append("missing")
            for action in actions:
                with self.subTest(window=window, action=action):
                    expected = self.race(window, action, marker, False)
                    actual = self.race(window, action, marker, True)
                    self.assertEqual(expected[:3], actual[:3])
                    self.assertEqual(expected[3].keys(), actual[3].keys())
                    for path, data in expected[3].items():
                        self.assertEqual(data, actual[3][path], str(path))

    def race(self, window, action, marker, native):
        self.restore()
        marker.unlink(missing_ok=True)
        registry = self.state / "run-registry.json"
        ledger = self.run_dir / "gate-evidence.json"
        locks = dict(state=self.state / ".state.lock.lock", registry=self.state / ".run-registry.json.lock",
                     gate=self.run_dir / ".gate-evidence.json.lock", checkpoint=self.run_dir / ".checkpoint-transaction.lock")
        data = json.loads(registry.read_bytes())
        row = data["runs"][0]
        row["updated_at"] = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
        data["runs"].insert(0, dict(row, run_id="b" * 32, evidence_key="d" * 64))
        registry.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
        initial, original = registry.stat().st_ino, ledger.stat().st_ino

        def peer():
            end = perf_counter() + 8

            def wait_until(condition):
                while not condition():
                    self.assertLess(perf_counter(), end)
                    sleep(.001)

            with ExitStack() as stack:
                def hold(name):
                    handle = stack.enter_context(locks[name].open("rb"))
                    fcntl.flock(handle, fcntl.LOCK_EX)
                    return handle

                if native:
                    wait_until(marker.exists)
                else:
                    wait_until(lambda: registry.stat().st_ino != initial)
                if window == "heartbeat":
                    barrier = hold("checkpoint" if action == "checkpoint" else "state")
                    wait_until(lambda: registry.stat().st_ino != initial)
                    self.assertEqual(ledger.stat().st_ino, original)
                else:
                    checkpoint = hold("checkpoint")
                    wait_until(lambda: ledger.stat().st_ino != original)
                    if action == "missing":
                        (self.run_dir / "continuation.json").rename(self.run_dir / "previous.json")
                        return
                    if window == "checkpoint":
                        checkpoint.close()
                        # Python can also invoke Git for its gate summary before
                        # entering the checkpoint. Only observe capture inside it.
                        def transaction_started():
                            with locks["checkpoint"].open("rb") as probe:
                                try:
                                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                                except BlockingIOError:
                                    return True
                            return False

                        wait_until(transaction_started)
                        marker.unlink(missing_ok=True)
                        wait_until(marker.exists)
                if action in locks:
                    if not (action in ("state", "checkpoint") and window == "heartbeat" or
                            action == "checkpoint" and window == "ledger"):
                        hold(action)
                    if window == "heartbeat" and action not in ("state", "checkpoint"):
                        barrier.close()
                    if window == "ledger" and action != "checkpoint":
                        checkpoint.close()
                    sleep(.4)
                    return
                hold("registry")
                current = json.loads(registry.read_bytes())
                own = current["runs"][1]
                if action == "peer":
                    current["runs"][0]["updated_at"] = "2026-12-29T00:00:00+00:00"
                elif action == "superseded":
                    own["state"] = "cancelled"
                elif action == "owner":
                    own["owner"]["pid"] = 99999999
                else:
                    own["resume_generation"] += 1
                tmp = registry.with_suffix(".tmp")
                tmp.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n")
                tmp.replace(registry)

        head = [BIN, self.launcher] if native else [sys.executable, HOOK]
        with ThreadPoolExecutor(1) as pool:
            update = pool.submit(peer)
            result = subprocess.run([*head, *GATE, "--rules", ROOT, "--project", self.project],
                                    cwd=self.project, env={**self.env, "PATH": self.path if native else self.path + ":" + self.env["PATH"]},
                                    capture_output=True, text=True, timeout=20)
            update.result()
        if action == "peer":
            self.assertEqual(json.loads(registry.read_bytes())["runs"][0]["updated_at"], "2026-12-29T00:00:00+00:00")
        return result.returncode, result.stdout, result.stderr, self.snapshot(True)

    def test_no_replay_after_heartbeat(self):
        registry = self.state / "run-registry.json"
        data = json.loads(registry.read_text())
        data["runs"][0]["updated_at"] = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
        registry.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
        before = self.snapshot()

        def limit():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (1200, 1200))

        result = subprocess.run([BIN, self.launcher, *GATE, "--rules", ROOT, "--project", self.project],
                                cwd=self.project, env={**self.env, "PATH": self.path},
                                preexec_fn=limit, capture_output=True, text=True, timeout=10)
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertIn("gate lifecycle write failed", result.stderr)
        after = self.snapshot()
        key = Path(registry.name)
        self.assertNotEqual(before.pop(key), after.pop(key))
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
