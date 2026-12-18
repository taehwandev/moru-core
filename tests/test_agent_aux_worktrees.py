import os
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from agent_aux_worktrees import reclaim, record_owner


class AuxiliaryWorktreeTests(unittest.TestCase):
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
