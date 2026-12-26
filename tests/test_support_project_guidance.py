import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from support.project_guidance import refresh_project_guidance
from support.setup_config_files import SetupConfigError

OLD = '''For a Codex leaf, use `dispatch --execute`
only when the selected model, reasoning effort, sandbox, or required isolation
differs from the parent. When the selected profile and sandbox match and
isolation is unnecessary, stay in the current process or use a native worker
instead of launching a fresh Codex process.'''
CURRENT = ('Use Codex `dispatch --execute` only when isolation is explicitly required; '
           'matching or unavailable parent profile information stays in-process or uses a native worker.')


class ProjectGuidanceTests(unittest.TestCase):
    def test_refresh_is_scoped_backed_up_and_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            target = project / 'AGENTS.md'
            original = 'user before\n<!-- BEGIN MANAGED MORU CORE ROUTING -->\n' + OLD + '\n<!-- END MANAGED MORU CORE ROUTING -->\nuser after\n' + OLD
            target.write_text(original)
            self.assertEqual('missing', refresh_project_guidance(project, ROOT, dry_run=True)['status'])
            self.assertEqual(original, target.read_text())
            self.assertEqual('installed', refresh_project_guidance(project, ROOT, dry_run=False)['status'])
            updated = target.read_text()
            self.assertEqual(original.replace(OLD, CURRENT, 1), updated)
            self.assertIn('only when isolation is explicitly required', updated)
            self.assertTrue(updated.endswith('user after\n' + OLD))
            self.assertEqual(original, target.with_name('AGENTS.md.moru-backup').read_text())
            self.assertEqual('ok', refresh_project_guidance(project, ROOT, dry_run=False)['status'])
            self.assertEqual(updated, target.read_text())
            self.assertEqual(original, target.with_name('AGENTS.md.moru-backup').read_text())

    def _git_project(self, tmp: str, original: str) -> Path:
        project = Path(tmp)
        (project / 'AGENTS.md').write_text(original)
        for args in (('init', '-q'), ('add', 'AGENTS.md'),
                     ('-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                      '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', 'init')):
            subprocess.run(['git', '-C', str(project), *args], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return project

    def test_tracked_clean_guidance_is_not_backed_up(self):
        original = '<!-- BEGIN MANAGED MORU CORE ROUTING -->\n' + OLD + '\n<!-- END MANAGED MORU CORE ROUTING -->\n'
        with tempfile.TemporaryDirectory() as tmp:
            project = self._git_project(tmp, original)
            self.assertEqual('installed', refresh_project_guidance(project, ROOT, dry_run=False)['status'])
            self.assertNotEqual(original, (project / 'AGENTS.md').read_text())
            self.assertFalse((project / 'AGENTS.md.moru-backup').exists())

    def test_tracked_dirty_guidance_keeps_its_backup(self):
        original = '<!-- BEGIN MANAGED MORU CORE ROUTING -->\n' + OLD + '\n<!-- END MANAGED MORU CORE ROUTING -->\n'
        with tempfile.TemporaryDirectory() as tmp:
            project = self._git_project(tmp, original)
            dirty = 'local edit\n' + original
            (project / 'AGENTS.md').write_text(dirty)
            self.assertEqual('installed', refresh_project_guidance(project, ROOT, dry_run=False)['status'])
            self.assertEqual(dirty, (project / 'AGENTS.md.moru-backup').read_text())

    def test_missing_or_duplicate_template_rule_leaves_guidance_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            target = project / 'AGENTS.md'
            original = '<!-- BEGIN MANAGED MORU CORE ROUTING -->\n' + OLD + '\n<!-- END MANAGED MORU CORE ROUTING -->\n'
            target.write_text(original)
            template = project / 'templates/repo-agents-routing.md'
            template.parent.mkdir()
            for content in ('unrelated guidance', CURRENT + '\n' + CURRENT):
                with self.subTest(template=content):
                    template.write_text(content)
                    with self.assertRaisesRegex(SetupConfigError, 'expected one dispatch rule'):
                        refresh_project_guidance(project, project, dry_run=False)
                    self.assertEqual(original, target.read_text())
                    self.assertFalse((project / 'AGENTS.md.moru-backup').exists())

    def test_unmanaged_or_unknown_content_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            target = project / 'AGENTS.md'
            for original in ('user instructions', '<!-- BEGIN MANAGED MORU CORE ROUTING -->custom<!-- END MANAGED MORU CORE ROUTING -->'):
                target.write_text(original)
                with self.assertRaises(SetupConfigError):
                    refresh_project_guidance(project, ROOT, dry_run=False)
                self.assertEqual(original, target.read_text())
