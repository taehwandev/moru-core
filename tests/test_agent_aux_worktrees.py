import os
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import agent_aux_worktrees as aux
from agent_aux_worktrees import reclaim, record_owner


class AuxiliaryWorktreeTests(unittest.TestCase):
    def test_preview_mtime_skips_python_tail_and_respects_cutoff(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp).resolve()
            work = repo / '.moru/worktrees/old'
            work.mkdir(parents=True)
            (work / 'first').touch()
            os.utime(work / 'first', (1, 1))

            def walk(*args, **kwargs):
                yield work, [], ['first']
                self.fail('preview should have completed in one probe')

            listing = f'worktree {work}\0detached\0\0'
            with patch.object(aux, '_git', side_effect=lambda _, cmd, *args: listing if cmd == 'worktree' else ''), \
                    patch.object(aux, 'checkout_removal_hazard', return_value=None), \
                    patch.object(aux, 'default_integration_ref', return_value='main'), \
                    patch.object(aux, 'integration_evidence', return_value='merged'), \
                    patch.object(aux, '_owner_finished', return_value=None), \
                    patch.object(aux, '_cwd_paths', return_value=[]), \
                    patch.object(aux, '_PREVIEW_THRESHOLD', 1), patch.object(aux.os, 'walk', walk), \
                    patch.object(aux.time, 'time', return_value=101), patch.object(aux.NativeProbe, 'request') as probe:
                for ns, reason in ((500_000_000, 'eligible'), (500_000_001, 'recent modification')):
                    probe.return_value = {'root': str(work), 'seconds': 100, 'nanoseconds': ns}
                    self.assertEqual(reclaim(repo, minimum_age=0.5, dry_run=True),
                                     [{'path': str(work), 'removed': False, 'kept': reason}])
                    probe.assert_called_once_with('--completion-probe', 'checkout-retirement',
                                                  {'preview_mtime_root': str(work)})
                    probe.reset_mock()

    def test_preview_mtime_decline_continues_walk_once(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp).resolve()
            nested = work / 'child'
            nested.mkdir()
            (nested / 'new').touch()
            os.utime(nested, (1, 1))
            os.utime(work, (1, 1))
            valid = {'root': str(work), 'seconds': 1, 'nanoseconds': 0}
            with patch.object(aux, '_PREVIEW_THRESHOLD', 1), patch.object(aux.NativeProbe, 'request') as probe:
                for invalid in (None, {}, {'value': 'absent'}, {**valid, 'root': 'other'}, {**valid, 'extra': 1},
                                {**valid, 'seconds': True}, {**valid, 'seconds': 1 << 63},
                                {**valid, 'nanoseconds': False}, {**valid, 'nanoseconds': 1_000_000_000}):
                    probe.return_value = invalid
                    self.assertTrue(aux._recent(work, 10, dry_run=True))
                    probe.assert_called_once()
                    probe.reset_mock()

    def test_small_preview_and_actual_walk_never_probe(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(aux.NativeProbe, 'request') as probe:
            work = Path(temp)
            (work / 'old').touch()
            self.assertFalse(aux._recent(work, time.time() + 60, dry_run=True))
            with patch.object(aux, '_PREVIEW_THRESHOLD', 1):
                self.assertFalse(aux._recent(work, time.time() + 60))
                self.assertTrue(aux._recent(work, 0, dry_run=True))
            probe.assert_not_called()

    def test_dispatch_reclaims_only_old_clean_unused_checkout(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp).resolve()

            def git(*args):
                subprocess.run(['git', '-C', str(repo), *args], check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            git('init', '-b', 'main')
            git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test',
                'commit', '--allow-empty', '-m', 'initial')
            root = repo / '.moru' / 'worktrees'
            root.mkdir(parents=True)
            for name in ['old', 'dirty', 'recent', 'hsf-base', 'owned-active', 'owned-done']:
                work = root / name
                git('worktree', 'add', '--detach', str(work), 'main')
                if name == 'dirty':
                    (work / 'modified').write_text('keep')
                if name != 'recent':
                    old = time.time() - 10800
                    for path in [*work.iterdir(), work]:
                        os.utime(path, (old, old))
            (repo / '.moru' / 'run-registry.json').write_text(json.dumps({'runs': [
                {'run_id': 'active', 'state': 'running'},
                {'run_id': 'done', 'state': 'completed'},
            ]}))
            record_owner(root / 'owned-active', repo, 'active')
            record_owner(root / 'owned-done', repo, 'done')
            os.utime(root / 'owned-done', None)
            process = subprocess.Popen(['sleep', '60'], cwd=root / 'hsf-base')
            try:
                report = {Path(row['path']).name: row for row in reclaim(repo)}
                self.assertTrue(report['old']['removed'], report)
                self.assertEqual(report['dirty']['kept'], 'dirty or ignored files')
                self.assertEqual(report['recent']['kept'], 'recent modification')
                self.assertEqual(report['hsf-base']['kept'], 'process cwd in use')
                self.assertEqual(report['owned-active']['kept'], 'owning run is unsettled')
                self.assertTrue(report['owned-done']['removed'], report)
                self.assertTrue((root / 'hsf-base').is_dir())
            finally:
                process.terminate()
                process.wait()
