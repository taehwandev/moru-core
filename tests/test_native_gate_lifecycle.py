"""Compare the native gate launcher with a real temporary Python run."""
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
from time import perf_counter
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "scripts/agent-hook.py"
BIN = Path(os.environ.get("MORU_TEST_NATIVE_LAUNCHER") or os.environ.get("MORU_GATE_BINARY")
           or ROOT / ".moru/native-gate-target/release/moru-native-launcher").resolve()
SESSION = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
GATE = ["gate", "--gate-name", "tests", "--status", "SUCCESS", "--gate-evidence", "Parser examples passed",
        "--field", "check=python3 -m unittest tests.test_parser", "--field", "result=4 tests passed, exit 0"]
BATCH = ["gate-batch", "--gate-record", json.dumps({
    "gate": "tests", "status": "SUCCESS", "evidence": GATE[6],
    "fields": dict(item.split("=", 1) for item in GATE[8::2])})]


@unittest.skipUnless(sys.platform == "darwin" and BIN.is_file(), "requires a macOS gate launcher")
class NativeGate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.project = home / "project"
        self.project.mkdir()
        self.env = dict(HOME=str(home), PATH=os.environ["PATH"], CODEX_THREAD_ID=SESSION)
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
