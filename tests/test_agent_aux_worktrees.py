import os
import json
import runpy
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
    def _tracked_state_checkout(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        repo = Path(temp.name).resolve()
        state = repo / '.moru'
        state.mkdir()
        (state / '.gitignore').write_text('/*\n')
        work = state / 'worktrees' / 'base'
        work.parent.mkdir()
        for args in [
                ['init', '-b', 'main'],
                ['add', '-f', '.moru/.gitignore'],
                ['-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test',
                 'commit', '-m', 'tracked state directory'],
                ['worktree', 'add', '--detach', str(work), 'main']]:
            subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True)
        (state / 'run-registry.json').write_text(json.dumps({'runs': [
            {'run_id': 'done', 'state': 'completed'}]}))
        record_owner(work, repo, 'done')
        return repo, work

    def test_preview_twice_then_remove_leaves_no_registry_locks(self):
        repo, work = self._tracked_state_checkout()
        with patch('agent_registry_read._request', return_value=None), \
                patch.object(aux, '_cwd_paths', return_value=[]):
            for _ in range(2):
                self.assertEqual('eligible', reclaim(repo, only='base', dry_run=True)[0]['kept'])
                self.assertEqual(['.gitignore'], [p.name for p in (work / '.moru').iterdir()])
            self.assertTrue(reclaim(repo, only='base')[0]['removed'])
        self.assertFalse(work.exists())
        self.assertNotIn(str(work), aux._git(repo, 'worktree', 'list', '--porcelain'))

    def test_existing_lock_and_ignored_data_arriving_during_scan_are_retained(self):
        repo, work = self._tracked_state_checkout()
        lock = work / '.moru/.state.lock.lock'
        lock.touch()
        self.assertEqual('dirty or ignored files', reclaim(repo, only='base')[0]['kept'])
        self.assertTrue(lock.is_file())
        lock.unlink()
        new = work / '.moru/run-registry.json'

        def start_work():
            new.write_text('{"runs":[{"state":"running"}]}')
            return []

        with patch.object(aux, '_cwd_paths', side_effect=start_work):
            self.assertEqual('dirty or ignored files', reclaim(repo, only='base')[0]['kept'])
        self.assertIn('running', new.read_text())

    def test_checkout_switches_during_process_scan_are_retained(self):
        for change in ('branch', 'commit', 'locked', 'owner'):
            with self.subTest(change=change):
                repo, work = self._tracked_state_checkout()
                initial = aux._git(work, 'rev-parse', 'HEAD')

                def switch():
                    if change == 'branch':
                        aux._git(work, 'switch', '-c', 'started-work')
                    elif change == 'commit':
                        (work / 'progress').write_text('keep')
                        aux._git(work, 'add', 'progress')
                        aux._git(work, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test',
                                 'commit', '-m', 'unmerged work')
                    elif change == 'locked':
                        aux._git(repo, 'worktree', 'lock', str(work))
                    else:
                        (repo / '.moru/run-registry.json').write_text(json.dumps(
                            {'runs': [{'run_id': 'done', 'state': 'running'}]}))
                    return []

                with patch.object(aux, '_cwd_paths', side_effect=switch), \
                        patch.object(aux, 'integration_evidence', wraps=aux.integration_evidence) as proof:
                    row = reclaim(repo, only='base')[0]
                self.assertEqual(initial, proof.call_args.args[1])
                self.assertFalse(row['removed'])
                self.assertIn('changed during inspection', row['kept'])
                self.assertIn(str(work), aux._git(repo, 'worktree', 'list', '--porcelain'))
                if change == 'commit':
                    self.assertNotEqual(initial, aux._git(work, 'rev-parse', 'HEAD'))
                    self.assertEqual('keep', (work / 'progress').read_text())
                if change == 'branch':
                    self.assertEqual('started-work', aux._git(work, 'branch', '--show-current'))

    def test_last_log_write_cannot_hide_ignored_files_or_a_replaced_git_pointer(self):
        for change in ('ignored', 'pointer'):
            with self.subTest(change=change):
                repo, work = self._tracked_state_checkout()
                lock = work / '.moru/.state.lock.lock'
                pointer = work / '.git'
                log = aux.record_removal_attempt

                def record(*args):
                    log(*args)
                    if change == 'ignored':
                        lock.write_text('keep')
                    else:
                        replacement = work / 'new-pointer'
                        replacement.write_bytes(pointer.read_bytes())
                        replacement.replace(pointer)

                with patch.object(aux, '_cwd_paths', return_value=[]), \
                        patch.object(aux, 'record_removal_attempt', side_effect=record):
                    row = reclaim(repo, only='base')[0]
                self.assertFalse(row['removed'])
                self.assertTrue(pointer.is_file())
                if change == 'ignored':
                    self.assertEqual('dirty or ignored files', row['kept'])
                    self.assertEqual('keep', lock.read_text())
                else:
                    self.assertEqual('checkout changed during inspection', row['kept'])

    def test_owner_must_stay_settled_and_identical_through_retirement_logging(self):
        for change in ('resume', 'new owner', 'marker lost', 'legacy claimed'):
            with self.subTest(change=change):
                repo, work = self._tracked_state_checkout()
                registry = repo / '.moru/run-registry.json'
                marker = aux._marker(work)
                if change == 'legacy claimed':
                    marker.unlink()
                log = aux.record_removal_attempt

                def record(*args):
                    log(*args)
                    if change == 'resume':
                        registry.write_text(json.dumps({'runs': [{'run_id': 'done', 'state': 'running'}]}))
                    elif change == 'marker lost':
                        marker.unlink()
                    else:
                        registry.write_text(json.dumps({'runs': [{'run_id': 'new', 'state': 'completed'}]}))
                        record_owner(work, repo, 'new')

                with patch.object(aux, '_cwd_paths', return_value=[]), \
                        patch.object(aux, 'record_removal_attempt', side_effect=record) as attempt:
                    row = reclaim(repo, only='base', minimum_age=0)[0]
                attempt.assert_called_once()
                self.assertFalse(row['removed'])
                self.assertEqual('owning run changed during inspection', row['kept'])
                self.assertTrue(work.is_dir())

    def test_archived_owner_requires_one_proven_sibling_and_settled_run(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(aux, '_marker') as marker:
            root = Path(temp).resolve() / '.moru'
            work = root / 'worktrees' / 'base'
            work.mkdir(parents=True)
            owner = work.parent / 'owner'
            archive = root / 'cleanup-archives' / 'owner-abcdefgh'
            archive.mkdir(parents=True)
            marker.return_value = work / 'owner.json'
            record_owner(work, owner, 'id')
            provenance = archive / aux.PROVENANCE
            registry = archive / 'run-registry.json'
            done = {'run_id': 'id', 'state': 'completed'}
            registry.write_text(json.dumps({'runs': [done]}))
            proof = {'source': owner.name, 'tip': 'a' * 40}
            provenance.write_text(json.dumps({**proof, 'source': 'other'}))
            with self.assertRaises(ValueError):
                aux._settled_owner(work)
            provenance.write_text(json.dumps(proof))
            self.assertEqual((str(owner), 'id'), aux._settled_owner(work))
            for runs in [[done, done], [{**done, 'run_id': 'other'}], [{**done, 'state': 'running'}]]:
                registry.write_text(json.dumps({'runs': runs}))
                self.assertFalse(aux._settled_owner(work))
            registry.write_text(json.dumps({'runs': [done]}))
            record_owner(work, root / owner.name, 'id')
            with self.assertRaises(ValueError):
                aux._settled_owner(work)
            record_owner(work, owner, 'id')
            other = archive.with_name('owner-ijklmnop')
            other.mkdir()
            (other / aux.PROVENANCE).write_text(json.dumps(proof))
            with self.assertRaises(ValueError):
                aux._settled_owner(work)
            (other / aux.PROVENANCE).write_text(json.dumps({**proof, 'source': 'other'}))
            registry.symlink_to(registry.rename(archive / 'saved'))
            with self.assertRaises(ValueError):
                aux._settled_owner(work)
            (owner / '.moru').mkdir(parents=True)
            (owner / '.moru/run-registry.json').write_text(json.dumps({'runs': [{**done, 'state': 'running'}]}))
            self.assertFalse(aux._settled_owner(work))

    def test_only_never_reclaims_another_checkout_or_retires_archives(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp).resolve()
            base = repo / '.moru/worktrees/base'
            base.mkdir(parents=True)
            listing = ''.join(f'worktree {base.with_name(name)}\0HEAD {"a"*40}\0detached\0\0'
                              for name in ('base', 'base-2'))
            with patch.object(aux, '_git', return_value=listing), patch.object(aux, '_inspect', return_value=('', None)):
                self.assertEqual([str(base)], [r['path'] for r in reclaim(repo, only='base', dry_run=True)])
                self.assertEqual([], reclaim(repo, only='missing'))
            with patch.object(sys, 'argv', [aux.__file__, str(repo), '--only', 'missing']), \
                    patch('agent_retire_archives.retire_archives') as retire, \
                    patch('subprocess.check_output', return_value=listing), patch('builtins.print') as output:
                runpy.run_path(aux.__file__, run_name='__main__')
                output.assert_called_once_with('[]')
                retire.assert_not_called()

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

            listing = f'worktree {work}\0HEAD {"a"*40}\0detached\0\0'
            with patch.object(aux, '_git', side_effect=lambda _, cmd, *args: listing if cmd == 'worktree' else ''), \
                    patch.object(aux, 'checkout_removal_hazard', return_value=None), \
                    patch.object(aux, 'default_integration_ref', return_value='main'), \
                    patch.object(aux, 'integration_evidence', return_value='merged'), \
                    patch.object(aux, '_settled_owner', return_value=None), \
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
