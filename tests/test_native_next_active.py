"""Active next advice through the real launcher, with no interpreter available."""
import fcntl
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from native_next_support import invoke_next, prepare_next, seed
from native_pretool_support import result


class NativeNextActiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="native-next-active-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.launcher, self.project = prepare_next(self.base)
        self.evidence = seed(self.project, "running")
        self.git_only = self.base / "git-only"
        self.git_only.mkdir()
        (self.git_only / "git").symlink_to(shutil.which("git"))

    def call(self, output="json", backend="auto", no_python=False):
        return invoke_next(self.launcher, self.base, self.project,
            ["--project", str(self.project), "--evidence", str(self.evidence),
             "--format", output], backend=backend,
            **({"PATH": str(self.git_only)} if no_python else {}))

    def snapshot(self):
        return {str(p.relative_to(self.project)): p.read_bytes()
                for p in (self.project / ".moru").rglob("*") if p.is_file()}

    def test_large_first_batch_without_python_then_reconcile_real_execution(self):
        from test_agent_verification_receipts import ReceiptFixture
        self.project = self.base / "first batch 한글"
        self.project.mkdir()
        run = ReceiptFixture(self.project, gates=["tests", "review hook"])
        self.evidence = run.path
        selectors = [f"test_target_{i:02}" for i in range(68)]
        for name in selectors:
            (self.project / "tests" / f"{name}.py").write_text(
                "import unittest\nclass Case(unittest.TestCase):\n    def test_ok(self): pass\n")
        ledger = self.evidence.with_name("gate-evidence.json")
        self.assertFalse(ledger.exists())
        for first in (True, False):
            if not first:
                self.assertEqual(0, run.run(selectors[:64]))
                self.assertTrue(ledger.is_file())
            before = self.snapshot()
            for output in ("json", "markdown"):
                with self.subTest(first=first, output=output):
                    reference = self.call(output, backend="python")
                    self.assertEqual(0, reference.returncode, reference.stderr)
                    if output == "json":
                        value = json.loads(reference.stdout)
                        self.assertEqual(value["next_step"], "verify")
                        self.assertEqual(value["verification"]["next_verify_batch"],
                                         selectors[:64] if first else selectors[64:])
                        self.assertEqual(value["verification"]["remaining_test_selectors"],
                                         selectors[64:] if first else [])
                    self.assertEqual(result(reference), result(self.call(output)))
                    native = self.call(output, no_python=True)
                    if first:
                        self.assertEqual(result(reference), result(native))
                    else:
                        self.assertEqual(127, native.returncode)
            self.assertEqual(before, self.snapshot())

    def test_large_batch_declines_ambiguous_history_even_without_passed_gates(self):
        tests = self.project / "tests"
        tests.mkdir()
        for index in range(65):
            (tests / f"test_case_{index:02}.py").touch()
        ledger = self.evidence.with_name("gate-evidence.json")
        for contents in (None, "{}", "{", '{"entries":[{"gate":"tests","status":"FAIL"}]}'):
            with self.subTest(contents=contents):
                if contents is None:
                    ledger.symlink_to("missing-ledger")
                else:
                    ledger.write_text(contents)
                before = self.snapshot()
                self.assertEqual(result(self.call(backend="python")), result(self.call()))
                self.assertEqual(127, self.call(no_python=True).returncode)
                self.assertEqual(before, self.snapshot())
                ledger.unlink()
        alias = self.evidence.with_name("alias.json")
        alias.symlink_to(self.evidence)
        self.evidence = alias
        self.assertEqual(result(self.call(backend="python")), result(self.call()))
        self.assertEqual(127, self.call(no_python=True).returncode)

    def test_large_explicit_batch_requires_both_available_locks_and_resolvable_rules(self):
        tests = self.project / "tests"
        tests.mkdir()
        for index in range(65):
            (tests / f"test_case_{index:02}.py").touch()
        self.assertEqual(0, self.call(no_python=True).returncode)
        for name in (".state.lock.lock", ".run-registry.json.lock"):
            lock = self.project / ".moru" / name
            with self.subTest(lock=name), lock.open("rb") as stream:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(127, self.call(no_python=True).returncode)
            lock.unlink()
            self.assertEqual(127, self.call(no_python=True).returncode)
            self.assertFalse(lock.exists())
            lock.symlink_to(self.evidence)
            self.assertEqual(127, self.call(no_python=True).returncode)
            lock.unlink()
            lock.touch()
        preflight = json.loads(self.evidence.read_text())
        for rules in ("bad\x00path", {"invalid": 1}, str(self.base / "missing")):
            with self.subTest(rules=rules):
                self.evidence.write_text(json.dumps(dict(preflight, rules=rules)))
                self.assertEqual(127, self.call(no_python=True).returncode)
                self.assertEqual(result(self.call(backend="python")), result(self.call()))
        self.evidence.write_text(json.dumps(dict(preflight, rules=str(self.project))))
        self.assertEqual(result(self.call(backend="python")), result(self.call(no_python=True)))

    def test_initial_active_advice_all_decision_branches_without_python(self):
        cases = [
            (["tests", "review hook", "retrospective check"], "record_pre_review_gates"),
            (["review hook", "retrospective check"], "review"),
            (["tests", "retrospective check"], "record_closeout_gates"),
            (["retrospective check"], "record_closeout_gates"),
            (["commit readiness"], "finish"),
            (["custom 한글 gate"], "record_closeout_gates"),
            ([], "finish"),
        ]
        for gates, step in cases:
            preflight = json.loads(self.evidence.read_text())
            preflight["route"]["gates"] = gates
            self.evidence.write_text(json.dumps(preflight))
            before = self.snapshot()
            for output in ("json", "markdown"):
                with self.subTest(gates=gates, output=output):
                    reference = self.call(output, backend="python")
                    self.assertEqual(0, reference.returncode, reference.stderr)
                    if output == "json":
                        self.assertEqual(step, json.loads(reference.stdout)["next_step"])
                    self.assertEqual(result(reference), result(self.call(output, no_python=True)))
            self.assertEqual(before, self.snapshot(), "advice must not mutate run state")

    def test_empty_or_invalid_ledger_preserves_reference_advice(self):
        ledger = self.evidence.with_name("gate-evidence.json")
        for content in ("{}", "{", '{"entries":[]}'):
            with self.subTest(content=content):
                ledger.write_text(content)
                before = self.snapshot()
                self.assertEqual(result(self.call(backend="python")), result(self.call()))
                self.assertEqual(result(self.call(backend="python")), result(self.call(no_python=True)))
                self.assertEqual(before, self.snapshot())

    def test_gate_templates_and_skill_aliases_match_canonical_owners(self):
        from agent_gate_evidence import FIELD_REQUIREMENTS
        preflight = json.loads(self.evidence.read_text())
        preflight["route"]["gates"] = list(FIELD_REQUIREMENTS)
        preflight["route"]["required_docs"] = [
            "common/skills/agent-operating-skill/SKILL.md",
            "workflows/skills/feature-implementation/references/current-guidance.md",
            "common/skills/testing/SKILL.md",
        ]
        self.evidence.write_text(json.dumps(preflight))
        for output in ("json", "markdown"):
            reference = self.call(output, backend="python")
            self.assertEqual(0, reference.returncode, reference.stderr)
            self.assertEqual(result(reference), result(self.call(output, no_python=True)))

    def test_invalid_preflight_does_not_invent_finish_advice(self):
        for content in ("[]", "null", '{"route":{"gates":{}}}'):
            with self.subTest(content=content):
                self.evidence.write_text(content)
                self.assertEqual(result(self.call(backend="python")), result(self.call()))
                self.assertEqual(127, self.call(no_python=True).returncode)

    def test_invalid_json_preflight_explains_failure_without_python(self):
        for content in (b"{", b'{\r\n  "x": }'):
            self.evidence.write_bytes(content)
            before = self.snapshot()
            for output in ("json", "markdown"):
                with self.subTest(content=content, output=output):
                    reference = self.call(output, backend="python")
                    self.assertEqual(0, reference.returncode, reference.stderr)
                    actual = self.call(output, no_python=True)
                    self.assertEqual(result(reference), result(actual))
                    if output == "json":
                        self.assertEqual("unreadable_preflight", json.loads(actual.stdout)["status"])
            self.assertEqual(before, self.snapshot())

    def test_preflight_decoding_error_preserves_byte_offsets_without_python(self):
        content = b'{"x":\r\n"\xe2\x82A"}'
        self.evidence.write_bytes(content)
        for output in ("json", "markdown"):
            with self.subTest(output=output):
                reference = self.call(output, backend="python")
                actual = self.call(output, no_python=True)
                self.assertEqual(0, reference.returncode, reference.stderr)
                self.assertEqual(result(reference), result(actual))
                if output == "json":
                    with self.assertRaises(UnicodeDecodeError) as error:
                        content.decode("utf-8")
                    self.assertEqual(str(error.exception), json.loads(actual.stdout)["error"])

    def test_dash_prefixed_separate_argument_keeps_argparse_error(self):
        (self.project / "-preflight.json").write_bytes(self.evidence.read_bytes())
        args = ["--project", str(self.project), "--evidence", "-preflight.json", "--format", "json"]
        reference = invoke_next(self.launcher, self.base, self.project, args, backend="python")
        self.assertEqual(2, reference.returncode)
        self.assertEqual(result(reference), result(invoke_next(self.launcher, self.base, self.project, args)))
        self.assertEqual(result(reference), result(invoke_next(self.launcher, self.base, self.project, args,
                                         PATH=str(self.git_only))))

    def test_trailing_dot_evidence_keeps_python_ledger_naming(self):
        trailing = self.evidence.with_name("run.")
        trailing.write_bytes(self.evidence.read_bytes())
        self.evidence = trailing
        self.evidence.with_name(self.evidence.stem + "-gate-evidence.json").write_text("{}")
        self.assertEqual(result(self.call(backend="python")), result(self.call()))
        self.assertEqual(result(self.call(backend="python")), result(self.call(no_python=True)))


if __name__ == "__main__":
    unittest.main()
