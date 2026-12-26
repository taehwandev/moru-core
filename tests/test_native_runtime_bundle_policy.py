"""Offline bundle argument tests. Both artifact actions and the probe are mocked."""
import importlib.util
import io
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from support.native_probe_transport import NativeProbe, _process_environment

spec = importlib.util.spec_from_file_location("bundle_cli", ROOT / "scripts/native-runtime-bundle.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)


class BundleCliTests(unittest.TestCase):
    def setUp(self):
        def mocked(target, name, **kwargs):
            context = patch.object(target, name, **kwargs)
            self.addCleanup(context.stop)
            return context.start()

        self.pack = mocked(cli, "pack_bundle", return_value={"packed": True})
        self.install = mocked(cli, "install_bundle", return_value={"installed": True})
        self.probe = mocked(NativeProbe, "request")
        self.stdout = mocked(sys, "stdout", new=io.StringIO())
        self.stderr = mocked(sys, "stderr", new=io.StringIO())

    def test_isolation(self):
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE_KEY": "fixture"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", "native-bundle-cli-plan"),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})

    def test_exact_install_plan_with_repeated_options(self):
        argv = ["--bundle", "first", "install", "--root=repo", "--bundle=한 글.tar"]
        self.probe.return_value = dict(command="install", root="repo", bundle="한 글.tar")
        with patch.object(sys, "argv", ["bundle", *argv]):
            self.assertEqual(cli.main(), 0)
        self.probe.assert_called_once_with("--completion-probe", "native-bundle-cli-plan",
                                           {"argv": argv, "default_root": str(ROOT)})
        self.install.assert_called_once_with(Path("repo"), Path("한 글.tar"))
        self.pack.assert_not_called()
        self.assertEqual(self.stdout.getvalue(), '{"installed": true}\n')

    def test_decline_and_forgery_cannot_redirect_pack(self):
        plan = dict(command="pack", root=str(ROOT), bundle="out")
        for reply in (None, {}, dict(plan, command="install"), dict(plan, root="/other"),
                      dict(plan, bundle="elsewhere"), dict(plan, extra=True)):
            self.probe.return_value = reply
            self.pack.reset_mock()
            with patch.object(sys, "argv", ["bundle", "pack", "--bun", "./out"]):
                self.assertEqual(cli.main(), 0)
            self.pack.assert_called_once_with(ROOT, Path("out"))
            self.install.assert_not_called()

    def test_missing_bundle_rejected_before_dispatch(self):
        with patch.object(sys, "argv", ["bundle", "install"]), self.assertRaises(SystemExit) as error:
            cli.main()
        self.assertEqual(error.exception.code, 2)
        self.probe.assert_not_called()
        self.pack.assert_not_called()
        self.install.assert_not_called()
