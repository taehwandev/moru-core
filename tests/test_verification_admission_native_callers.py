"""Observe verification command admission without launching a test process."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agent_verification_hook import unittest_command
from support.native_probe_transport import NativeProbe


class VerificationAdmissionNativeCallersTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve()
        self.directory = self.project / "tests"
        self.directory.mkdir()
        self.args = SimpleNamespace(project=self.project, test_directory="tests",
                                    test_pattern="test_*.py", test_selector=[], verify_timeout=10)

    def test_discovery_applies_local_directory_and_glob_checks_before_launch(self):
        with patch.object(NativeProbe, "request", side_effect=AssertionError):
            self.assertEqual(unittest_command(self.args)[-2:], [str(self.directory), "test_*.py"])
            for pattern in ("", "tests", "../bad.py", "dir\\bad.py", "bad\nname.py"):
                self.args.test_pattern = pattern
                with self.assertRaisesRegex(ValueError, "Python filename glob"):
                    unittest_command(self.args)
            (self.project / "escape").symlink_to(self.project.parent)
            for directory in ("..", "missing", "escape"):
                self.args.test_directory = directory
                with self.assertRaisesRegex(ValueError, "inside the project"):
                    unittest_command(self.args)

    def test_named_selection_probes_without_importing_and_preserves_child_format(self):
        (self.directory / "test_flat.py").write_text("raise RuntimeError('imports are not admitted yet')\n")
        names = ["test_flat.Case.test_it", "test_flat.Case.test_it"]
        self.args.test_selector = names
        expected = "@selectors:" + json.dumps(names[:1], separators=(",", ":"))
        with patch.object(NativeProbe, "request", return_value={"valid": True}) as probe:
            self.assertEqual(unittest_command(self.args)[-1], expected)
            protocol, operation, fields = probe.call_args.args
            self.assertEqual((protocol, operation), ("--completion-probe", "unittest-named-validate"))
            self.assertEqual(fields["directory"], str(self.directory))
            self.assertEqual(fields["selectors"], names)
            probe.return_value = None
            self.assertEqual(unittest_command(self.args)[-1], expected)
            self.args.test_selector = ["test_missing.Case.test_it"]
            with self.assertRaisesRegex(ValueError, "resolve inside the selected test directory"):
                unittest_command(self.args)
