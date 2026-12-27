"""A start may share Git's answer only inside a single checkpoint lock window."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import agent_continuation_store as store
from agent_continuation_packet import ContinuationPacketError
from test_agent_continuation_checkpoint import Fixture, initialize_git


class StartIgnoreChecks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.fixture = fixture = Fixture(str(Path(temp.name).resolve()))
        self.project = fixture.project
        for root in (fixture.project, fixture.rules):
            initialize_git(root)
        self.packet = store.continuation_path(self.project, fixture.run_id)
        self.ignore = self.project / ".gitignore"

    def start(self, kind="initial"):
        with store.checkpoint_ignore_scope(start=True):
            store.read_continuation_packet(self.project, self.packet)
            return self.fixture.checkpoint(kind)

    def test_predecessor_and_replacement_share_one_locked_answer(self):
        with patch.object(store, "_check_ignore", wraps=store._check_ignore) as check:
            self.start()
            self.assertEqual(3, check.call_count)
            check.reset_mock()
            self.start("lifecycle")
            self.assertEqual(4, check.call_count)
        self.assertEqual(1, self.fixture.packet()["generation"])

    def test_rule_change_while_capturing_drift_prevents_initial_write(self):
        import agent_continuation_checkpoint as checkpoint

        original = checkpoint.capture_drift_state

        def change(*args, **kwargs):
            result = original(*args, **kwargs)
            self.ignore.write_text("")
            return result

        with patch.object(checkpoint, "capture_drift_state", change):
            with self.assertRaises(ContinuationPacketError):
                self.start()
        self.assertFalse(self.packet.exists())

    def test_recheck_after_private_open_preserves_previous_generation(self):
        self.start()
        before = self.packet.read_bytes()
        original = store._open_private_run_directory

        def change(*args):
            fd = original(*args)
            self.ignore.write_text("")
            return fd

        with patch.object(store, "_open_private_run_directory", change):
            with self.assertRaises(ContinuationPacketError):
                self.start("lifecycle")
        self.assertEqual(before, self.packet.read_bytes())

    def test_uncertain_reply_is_not_reused_and_scopes_do_not_leak(self):
        with patch.object(store, "_check_ignore", side_effect=[store._IndefiniteIgnore(), True, False]) as check:
            with store.checkpoint_ignore_scope(start=True):
                self.assertFalse(store._git_ignores(self.project, self.packet))
                self.assertTrue(store._git_ignores(self.project, self.packet))
                self.assertTrue(store._git_ignores(self.project, self.packet))
            self.assertFalse(store._git_ignores(self.project, self.packet))
            self.assertEqual(3, check.call_count)
