"""Exercise idle HQ CLI dispatch and candidate preservation."""
import json
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import agent_aux_worktrees as aux


class AuxiliaryTickTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name).resolve()
        self.state = self.project / '.moru'

    def _tick(self, listing=''):
        with patch.object(sys, 'argv', [aux.__file__, str(self.project)]), \
                patch('subprocess.check_output', return_value=listing) as git, \
                patch('builtins.print') as output:
            try:
                runpy.run_path(aux.__file__, run_name='__main__')
            except SystemExit as exit_:
                self.assertEqual(0, exit_.code)
        output.assert_called_once()
        return output.call_args.args[0], git.call_count

    def test_idle_polls_do_not_import_checkout_or_archive_policy(self):
        with patch.dict(sys.modules, {'agent_checkout_archive': None, 'agent_retire_archives': None,
                                      'argparse': None}):
            self.assertEqual(('[]', 0), self._tick())
            (self.state / 'cleanup-archives').mkdir(parents=True)
            self.assertEqual(('[]', 0), self._tick())
            root = self.state / 'worktrees'
            root.mkdir()
            listing = f'worktree {self.project}\0HEAD {"a"*40}\0branch refs/heads/main\0\0'
            self.assertEqual(('[]', 1), self._tick(listing))
            (root / 'topic').mkdir()
            listing += f'worktree {root}/topic\0HEAD {"a"*40}\0branch refs/heads/topic\0\0'
            self.assertEqual(('[]', 1), self._tick(listing))

    def test_missing_detached_registration_still_has_a_row(self):
        root = self.state / 'worktrees'
        root.mkdir(parents=True)
        work = root / 'missing'
        for flag in ('locked', 'prunable', ''):
            with self.subTest(flag=flag):
                listing = f'worktree {work}\0HEAD {"a"*40}\0detached\0{flag}\0\0'
                output, calls = self._tick(listing)
                self.assertEqual(1, calls)
                self.assertEqual([{'path': str(work), 'removed': False,
                                   'kept': 'locked, missing or unsafe path'}], json.loads(output))

    def test_archives_and_recovery_are_visited_without_a_worktree_directory(self):
        archives = self.state / 'cleanup-archives'
        archives.mkdir(parents=True)
        for item in (archives / 'old', self.state / 'recovery-old'):
            with self.subTest(item=item), patch('agent_retire_archives.retire_archives') as retire:
                item.touch()
                self.assertEqual(('[]', 0), self._tick())
                retire.assert_called_once_with(str(self.project))
                item.unlink()

    def test_link_or_unreadable_inventory_uses_normal_path(self):
        self.state.mkdir()
        (self.state / 'cleanup-archives').symlink_to(self.project / 'unknown')
        with patch('agent_retire_archives.retire_archives') as retire:
            self.assertEqual(('[]', 0), self._tick())
            retire.assert_called_once_with(str(self.project))
        (self.state / 'cleanup-archives').unlink()
        with patch('agent_retire_archives.retire_archives') as retire, \
                patch('os.scandir', side_effect=PermissionError):
            self.assertEqual(('[]', 0), self._tick())
            retire.assert_called_once_with(str(self.project))

    def test_symlinked_worktree_root_does_not_trigger_git(self):
        self.state.mkdir()
        (self.state / 'worktrees').symlink_to(self.project)
        with patch('agent_retire_archives.retire_archives') as retire:
            self.assertEqual(('[]', 0), self._tick())
            retire.assert_called_once_with(str(self.project))

    def test_git_failure_is_not_an_empty_tick(self):
        (self.state / 'worktrees').mkdir(parents=True)
        with patch.object(sys, 'argv', [aux.__file__, str(self.project)]), \
                patch('subprocess.check_output', side_effect=OSError) as git, \
                patch('builtins.print') as output, self.assertRaises(OSError):
            runpy.run_path(aux.__file__, run_name='__main__')
        git.assert_called_once()
        output.assert_not_called()
