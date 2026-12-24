"""The judge itself has to be provable, since it is what proves everything else.

Three verdicts matter and each has a way of being wrong. A mutant a test catches
must read KILLED even when the module cannot import -- that is the case counting
`FAIL:` lines got backwards. A mutant nothing catches must read SURVIVED, or the
tool reports coverage it does not have. A mutant whose `old` text is absent must
read NOT APPLIED rather than SURVIVED, which would be a false negative dressed
as a finding.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from native_launcher_support import install

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "mutation_check", SCRIPTS / "mutation-check.py"
)
mutation_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mutation_check)


SUBJECT = "VALUE = 1\n"
SPEC_ONLY_CASES = (
    ([], 0, "check: python3 -m unittest test_subject\n0/0 killed\n"),
    ({}, 2, "unusable spec: spec must be a list of mutants\n"),
    ([{"label": "a"}], 2, "unusable spec: mutant 0 is missing file\n"),
)


class ApplyMutantTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.target = self.root / "subject.py"
        self.target.write_text(SUBJECT, encoding="utf-8")

    def test_one_match_is_replaced_and_the_original_returned(self) -> None:
        original = mutation_check.apply_mutant(self.target, "VALUE = 1", "VALUE = 2")

        self.assertEqual(SUBJECT, original)
        self.assertEqual("VALUE = 2\n", self.target.read_text(encoding="utf-8"))

    def test_no_match_changes_nothing(self) -> None:
        self.assertIsNone(mutation_check.apply_mutant(self.target, "absent", "x"))
        self.assertEqual(SUBJECT, self.target.read_text(encoding="utf-8"))

    def test_two_matches_change_nothing(self) -> None:
        # Two matches would test two things at once and report one verdict.
        self.target.write_text("a = 1\nb = 1\n", encoding="utf-8")

        self.assertIsNone(mutation_check.apply_mutant(self.target, "= 1", "= 2"))
        self.assertEqual("a = 1\nb = 1\n", self.target.read_text(encoding="utf-8"))


class JudgeTests(unittest.TestCase):
    """Each verdict is driven by a real subprocess, not by a stubbed exit code."""

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / "subject.py").write_text(SUBJECT, encoding="utf-8")

    def _check(self, script: str) -> list[str]:
        (self.root / "check.py").write_text(script, encoding="utf-8")
        return [sys.executable, "check.py"]

    def _mutant(self, old: str, new: str) -> dict[str, str]:
        return {"label": "m", "file": "subject.py", "old": old, "new": new}

    def test_a_mutant_the_check_catches_is_killed(self) -> None:
        check = self._check(
            "import subject, sys; sys.exit(0 if subject.VALUE == 1 else 1)"
        )

        verdict = mutation_check.judge(self._mutant("1", "2"), check, self.root)

        self.assertEqual(mutation_check.KILLED, verdict)

    def test_a_mutant_that_breaks_the_import_is_killed(self) -> None:
        """The case that made counting FAIL lines wrong.

        A module that cannot be imported prints a traceback and no FAIL line, so
        a grep-based judge reported it as a survivor. The exit code is non-zero
        either way.
        """

        check = self._check("import subject, sys; sys.exit(0)")

        verdict = mutation_check.judge(
            self._mutant("VALUE = 1", "def ("), check, self.root
        )

        self.assertEqual(mutation_check.KILLED, verdict)

    def test_a_mutant_nothing_checks_survives(self) -> None:
        check = self._check("import sys; sys.exit(0)")

        verdict = mutation_check.judge(self._mutant("1", "2"), check, self.root)

        self.assertEqual(mutation_check.SURVIVED, verdict)

    def test_an_absent_mutant_is_not_a_survivor(self) -> None:
        # Reporting SURVIVED here would be a false negative dressed as a
        # finding: the mutant never existed to be caught.
        check = self._check("import sys; sys.exit(0)")

        verdict = mutation_check.judge(
            self._mutant("never-present", "x"), check, self.root
        )

        self.assertEqual(mutation_check.UNAPPLIED, verdict)

    def test_the_target_is_restored_after_every_verdict(self) -> None:
        check = self._check("import sys; sys.exit(0)")

        for old, new in (("1", "2"), ("VALUE = 1", "def ("), ("absent", "x")):
            with self.subTest(old=old):
                mutation_check.judge(self._mutant(old, new), check, self.root)
                self.assertEqual(
                    SUBJECT, (self.root / "subject.py").read_text(encoding="utf-8")
                )

    def test_the_target_is_restored_when_the_run_raises(self) -> None:
        """A mutant left in the tree is a defect this tool introduced."""

        def explode(command: list[str], cwd: Path) -> int:
            raise OSError("no such executable")

        original_run = mutation_check.run_check
        mutation_check.run_check = explode
        try:
            with self.assertRaises(OSError):
                mutation_check.judge(self._mutant("1", "2"), ["x"], self.root)
        finally:
            mutation_check.run_check = original_run

        self.assertEqual(
            SUBJECT, (self.root / "subject.py").read_text(encoding="utf-8")
        )


class LoadSpecTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "spec.json"

    def _write(self, payload: object) -> Path:
        self.path.write_text(json.dumps(payload), encoding="utf-8")
        return self.path

    def test_a_well_formed_spec_loads(self) -> None:
        spec = [{"label": "a", "file": "x.py", "old": "1", "new": "2"}]

        self.assertEqual(spec, mutation_check.load_spec(self._write(spec)))

    def test_first_syntax_error_retains_position_with_nested_or_quoted_commas(self):
        for source in ('[{"label":",]","값":}]', '[bad, [1,]]', '[1, \r\n]', '[{"한":1,}]'):
            with self.subTest(source=source):
                self.path.write_bytes(source.encode())
                with self.assertRaises(json.JSONDecodeError) as ref:
                    json.loads(source.replace('\r\n', '\n'))
                with self.assertRaises(json.JSONDecodeError) as actual:
                    mutation_check.load_spec(self.path)
                self.assertEqual(str(ref.exception), str(actual.exception))

    def test_spec_only_results_do_not_need_a_target_root(self) -> None:
        for payload, code, output in SPEC_ONLY_CASES:
            with self.subTest(payload=payload), redirect_stdout(io.StringIO()) as stdout:
                args = ["--spec", str(self._write(payload)), "--test", "test_subject",
                        "--root", str(self.path.parent / "missing")]
                self.assertEqual(code, mutation_check.main(args, display_python="python3"))
                self.assertEqual(output, stdout.getvalue())

    def test_a_missing_field_is_refused(self) -> None:
        for payload in (
            {"label": "a", "file": "x.py", "old": "1"},
            {"label": "", "file": "x.py", "old": "1", "new": "2"},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    mutation_check.load_spec(self._write([payload]))

    def test_a_non_list_is_refused(self) -> None:
        """A dict is caught by the next guard; a number is caught by no other.

        Asserted with a dict alone at first, and the tool's own self-check found
        it: removing the list guard still raised, because iterating a dict
        yields strings and the per-mutant guard rejects those. A number is where
        the two differ -- without the list guard it raises TypeError, which is
        not the refusal this promises.
        """

        for payload in ({"label": "a"}, 5, "not-a-list"):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    mutation_check.load_spec(self._write(payload))


class NativeMutationCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.launcher = ROOT / ".moru/native/bin/moru-native-launcher"
        if not self.launcher.is_file():
            self.skipTest("native test artifact unavailable")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.target = self.root / "subject.py"
        self.original = b"VALUE = 1\nCOMMENT = 'same same'\n"
        self.target.write_bytes(self.original)
        (self.root / "test_subject.py").write_text(
            "import pathlib, subject, unittest\n"
            "class SubjectTest(unittest.TestCase):\n"
            "    def test_value(self):\n"
            "        with pathlib.Path('calls').open('a') as log:\n"
            "            log.write(str(subject.VALUE) + '\\n')\n"
            "        self.assertEqual(subject.VALUE, 1)\n",
        )
        self.spec = self.root / "spec.json"
        self.script = SCRIPTS / "mutation-check.py"
        self.args = ["--spec", str(self.spec), "--test", "test_subject", "--root", str(self.root)]
        self.env = {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}

    def _spec(self, *changes):
        self.spec.write_text(json.dumps([
            {"label": label, "file": "subject.py", "old": old, "new": new}
            for label, old, new in changes
        ]))

    def _native(self, python):
        return subprocess.run([str(self.launcher), str(self.script), "--mutation-check",
                               python, str(self.spec), str(self.root), "test_subject", *self.args],
                              cwd=self.root, env=self.env, capture_output=True, timeout=10)

    def test_native_and_direct_cli_preserve_verdicts_and_restore_between_mutations(self):
        self._spec(("caught", "VALUE = 1", "VALUE = 20"),
                   ("ignored", "'same same'", "'different'"),
                   ("absent", "VALUE = 20", "VALUE = 3"), ("duplicate", "same", "changed"))
        reference = subprocess.run([sys.executable, str(self.script), *self.args], cwd=self.root,
                                   env={**self.env, "MORU_LAUNCHER_BACKEND": "python"},
                                   capture_output=True, timeout=10)
        self.assertEqual(1, reference.returncode)
        self.assertIn(b"KILLED  caught", reference.stdout)
        self.assertIn(b"SURVIVED  ignored", reference.stdout)
        self.assertEqual(2, reference.stdout.count(b"NOT APPLIED"))
        commands = (
            lambda: self._native(sys.executable),
            lambda: subprocess.run([sys.executable, str(self.script), *self.args], cwd=self.root,
                                   env={**self.env, "MORU_LAUNCHER_BACKEND": "auto"},
                                   capture_output=True, timeout=10),
        )
        for run in commands:
            calls = self.root / "calls"
            calls.unlink()
            actual = run()
            self.assertEqual((reference.returncode, reference.stdout, reference.stderr),
                             (actual.returncode, actual.stdout, actual.stderr))
            self.assertEqual("20\n1\n", calls.read_text())
            self.assertEqual(self.original, self.target.read_bytes())

    def test_spawn_failure_restores_without_python_replay(self):
        self._spec(("caught", "VALUE = 1", "VALUE = 20"))
        actual = self._native(str(self.root / "missing-python"))
        self.assertEqual(1, actual.returncode)
        self.assertIn(b"check: ", actual.stdout)
        self.assertIn(b"mutation check failed:", actual.stderr)
        self.assertNotIn(b"fallback", actual.stderr)
        self.assertEqual(self.original, self.target.read_bytes())

    def test_newline_matching_restores_crlf_and_lone_cr_bytes(self):
        (self.root / "test_subject.py").write_text(
            "import pathlib, subject, unittest\n"
            "class SubjectTest(unittest.TestCase):\n"
            "    def test_value(self):\n"
            "        pathlib.Path('observed').write_bytes(pathlib.Path('subject.py').read_bytes())\n"
            "        self.assertEqual(subject.VALUE, 1)\n",
        )
        for first, second in ((b"\r\n", b"\r\n"), (b"\r", b"\r"), (b"\r\n", b"\r")):
            original = b"VALUE = 1" + first + b"COMMENT = 'same same'" + second + "# 한".encode()
            with self.subTest(first=first, second=second):
                self.target.write_bytes(original)
                self._spec(("caught", "VALUE = 1\nCOMMENT", "VALUE = 20\nCOMMENT"),
                           ("duplicate", "same", "changed"), ("absent", "missing", "changed"))
                expected = self._reference()
                self.assertEqual(original, self.target.read_bytes())
                self.assertEqual(b"VALUE = 20\nCOMMENT = 'same same'\n" + "# 한".encode(),
                                 (self.root / "observed").read_bytes())
                (self.root / "observed").unlink()
                actual = self._native(sys.executable)
                self.assertEqual((expected.returncode, expected.stdout, expected.stderr),
                                 (actual.returncode, actual.stdout, actual.stderr))
                self.assertIn(b"KILLED  caught", actual.stdout)
                self.assertEqual(2, actual.stdout.count(b"NOT APPLIED"))
                self.assertTrue((self.root / "observed").is_file())
                self.assertEqual(original, self.target.read_bytes())
                failure = self._native(str(self.root / "missing-python"))
                self.assertIn(b"mutation check failed:", failure.stderr)
                self.assertNotIn(b"fallback", failure.stderr)
                self.assertEqual(original, self.target.read_bytes())

    def test_deleted_target_is_restored_before_the_next_mutation(self):
        (self.root / "test_subject.py").write_text(
            "import pathlib, unittest\n"
            "class SubjectTest(unittest.TestCase):\n"
            "    def test_cleanup(self):\n"
            "        pathlib.Path('subject.py').unlink()\n"
            "        self.fail('fixture cleanup')\n",
        )
        self._spec(("first", "VALUE = 1", "VALUE = 20"), ("second", "VALUE = 1", "VALUE = 30"))
        actual = self._native(sys.executable)
        self.assertEqual(0, actual.returncode, actual.stderr)
        self.assertIn(b"2/2 killed", actual.stdout)
        self.assertEqual(self.original, self.target.read_bytes())

    def _reference(self):
        return subprocess.run([sys.executable, str(self.script), *self.args], cwd=self.root,
                              env={**self.env, "MORU_LAUNCHER_BACKEND": "python"},
                              capture_output=True, timeout=10)

    def test_native_spec_errors_match_python_before_any_interpreter_or_target_access(self):
        valid = b'{"label":"fixture","file":"subject.py","old":"VALUE = 1","new":"VALUE = 20"}'
        cases = (None, b'{"label":"fixture"}', b'[false]', b'[{"label":"fixture","label":""}]',
                 b'[' + valid + b',{"label":"later"}]', b'[\r\n{"label":"\xed\x95\x9c"}\r\n x]',
                 b'\xef\xbb\xbf[]', b'["\xff"]', b'')
        for data in cases:
            with self.subTest(data=data):
                if data is not None:
                    self.spec.write_bytes(data)
                reference = self._reference()
                native = self._native(str(self.root / "missing-python"))
                self.assertEqual(2, reference.returncode)
                self.assertEqual((reference.returncode, reference.stdout, reference.stderr),
                                 (native.returncode, native.stdout, native.stderr))
                self.assertEqual(self.original, self.target.read_bytes())
                self.assertFalse((self.root / "calls").exists())

    def test_spec_syntax_with_version_dependent_diagnostics_replays_before_effects(self):
        self.spec.write_bytes(b'[{},]')
        reference = self._reference()
        native = self._native(sys.executable)
        self.assertEqual(2, reference.returncode)
        self.assertEqual((reference.returncode, reference.stdout, reference.stderr),
                         (native.returncode, native.stdout, native.stderr))
        self.assertIn(b"fallback failed", self._native(str(self.root / "missing-python")).stderr)
        self.assertEqual(self.original, self.target.read_bytes())

    def test_public_launcher_without_python_only_accepts_spec_only_results(self):
        home = self.root / "home"
        home.mkdir()
        install(home, ROOT)
        launcher = home / ".moru/bin/moru-hook"
        env = {"HOME": str(home), "PATH": "", "PYTHONUTF8": "1", "MORU_LAUNCHER_BACKEND": "auto"}

        def invoke(root, soft="0"):
            return subprocess.run([str(launcher), "mutation-check", *self.args[:-1], str(root)],
                                  cwd=self.root, env={**env, "MORU_HOOK_SOFT_FAIL": soft},
                                  capture_output=True, timeout=10)

        for payload, code, output in SPEC_ONLY_CASES:
            self.spec.write_text(json.dumps(payload))
            for soft in ("0", "1"):
                with self.subTest(payload=payload, soft=soft):
                    result = invoke(self.root / "missing", soft)
                    self.assertEqual((code if soft == "0" else 0, output.encode(), b""),
                                     (result.returncode, result.stdout, result.stderr))

        self._spec(("caught", "VALUE = 1", "VALUE = 20"))
        before = self.target.stat().st_mtime_ns
        for spec in (self.spec.read_bytes(), b"[{},]"):
            with self.subTest(spec=spec):
                self.spec.write_bytes(spec)
                result = invoke(self.root)
                self.assertEqual((127, b""), (result.returncode, result.stdout))
                self.assertIn(b"failed to exec python3", result.stderr)
                self.assertEqual(before, self.target.stat().st_mtime_ns)
                self.assertEqual(self.original, self.target.read_bytes())
                self.assertFalse((self.root / "calls").exists())

    def test_public_launcher_arguments_soft_fail_and_no_python_bootstrap(self):
        home = self.root / "separate home"
        home.mkdir()
        install(home, ROOT)
        launcher = home / ".moru/bin/moru-hook"
        tools = self.root / "interpreter bin"
        tools.mkdir()
        python = tools / "python3"
        python.symlink_to(sys.executable)
        env = {key: value for key, value in self.env.items()
               if not key.startswith(("PYTHON", "_PYTHON", "MORU_"))}
        env.update(HOME=str(home), PATH=str(tools), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")

        def invoke(args, backend="auto", soft="0"):
            return subprocess.run([str(launcher), "mutation-check", *args], cwd=self.root,
                                  env={**env, "MORU_LAUNCHER_BACKEND": backend, "MORU_HOOK_SOFT_FAIL": soft},
                                  capture_output=True, timeout=10)

        self._spec(("caught", "VALUE = 1", "VALUE = 20"), ("ignored", "'same same'", "'different'"))
        ordinary = ["--spec=unused.json", f"--spec={self.spec.name}", "--test=test_subject", "--root=."]
        abbreviated = [f"--sp={self.spec.name}", "--te=test_subject", "--r=."]
        diagnostics = (
            (["--help"], "0"), (["-h"], "0"), (["--unknown", "--he"], "0"),
            (["--he=explicit"], "0"), (["--spec"], "0"), (["--unknown"], "0"),
            (["--spec", "--", "--test", "test_subject"], "0"),
            ([*ordinary, "--", "--root", "other"], "0"),
            ([*ordinary, "--unknown"], "1"), (["--", *ordinary], "0"),
        )
        references = []
        for args, soft in ((ordinary, "0"), (ordinary, "1"), (abbreviated, "0"), *diagnostics,
                           (["--spec", "missing", "--test", "test_subject"], "1")):
            with self.subTest(args=args, soft=soft):
                reference = invoke(args, "python", soft)
                actual = invoke(args, "auto", soft)
                self.assertEqual((reference.returncode, reference.stdout, reference.stderr),
                                 (actual.returncode, actual.stdout, actual.stderr))
                self.assertEqual(self.original, self.target.read_bytes())
                if (args, soft) in diagnostics:
                    references.append((args, soft, reference))

        python.unlink()
        python.write_text("#!/bin/sh\n"
                          "if [ \"$1\" != -m ]; then echo bootstrap >&2; exit 99; fi\n"
                          f"exec {shlex.quote(sys.executable)} \"$@\"\n")
        python.chmod(0o755)
        actual = invoke(ordinary)
        self.assertEqual(1, actual.returncode)
        self.assertEqual(b"", actual.stderr)
        self.assertTrue(actual.stdout.startswith(b"check: python3 -m unittest test_subject\n"))
        self.assertIn(b"1/2 killed", actual.stdout)
        self.assertEqual(self.original, self.target.read_bytes())
        calls = (self.root / "calls").read_bytes()
        for args, soft, reference in references:
            with self.subTest(native_diagnostic=args):
                actual = invoke(args, soft=soft)
                self.assertEqual((reference.returncode, reference.stdout, reference.stderr),
                                 (actual.returncode, actual.stdout, actual.stderr))
        self.assertEqual(calls, (self.root / "calls").read_bytes())
        self._spec()
        empty = invoke([f"--spec={self.spec.name}", "--test=test_subject"])
        self.assertEqual((0, b""), (empty.returncode, empty.stderr))
        self.assertIn(b"0/0 killed", empty.stdout)


class ExitCodeTests(unittest.TestCase):
    """The command's own exit code, so a caller can gate on it."""

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / "subject.py").write_text(SUBJECT, encoding="utf-8")
        self.spec = self.root / "spec.json"

    def _run(self, mutants: list[dict[str, str]], script: str) -> int:
        (self.root / "check.py").write_text(script, encoding="utf-8")
        self.spec.write_text(json.dumps(mutants), encoding="utf-8")
        original = mutation_check.check_command
        mutation_check.check_command = lambda _test: [sys.executable, "check.py"]
        try:
            return mutation_check.main(
                ["--spec", str(self.spec), "--test", "ignored", "--root", str(self.root)]
            )
        finally:
            mutation_check.check_command = original

    def test_all_killed_exits_zero(self) -> None:
        code = self._run(
            [{"label": "a", "file": "subject.py", "old": "1", "new": "2"}],
            "import subject, sys; sys.exit(0 if subject.VALUE == 1 else 1)",
        )

        self.assertEqual(0, code)

    def test_a_survivor_exits_non_zero(self) -> None:
        code = self._run(
            [{"label": "a", "file": "subject.py", "old": "1", "new": "2"}],
            "import sys; sys.exit(0)",
        )

        self.assertEqual(1, code)

    def test_an_unapplied_mutant_exits_non_zero(self) -> None:
        # Silence here would read as "no survivors" for a spec that ran nothing.
        code = self._run(
            [{"label": "a", "file": "subject.py", "old": "absent", "new": "x"}],
            "import sys; sys.exit(0)",
        )

        self.assertEqual(1, code)


if __name__ == "__main__":
    unittest.main()
