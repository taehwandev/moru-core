import tempfile
from unittest.mock import patch
import unittest
from pathlib import Path

import test_agent_gate_reuse as fixture
from agent_verification_command import resolve_verification_target, verification_target_is_changed


class VerificationTargetTests(unittest.TestCase):
    def test_new_target_binds_candidate_owner_and_ignores_external_paths(self):
        import agent_verification_command as subject

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "project"
            project.mkdir()
            expected = (project / "new/doc.md", "project", "new/doc.md", project)
            for reply in ({"found": 0}, {"index": 0, "owner": "project"}, {"index": 0, "owner": "rules"},
                          {"index": True, "owner": "rules"},
                          {"found": True, "resolved": "/outside", "relative": "../outside",
                           "scope": "rules", "root": "/"}):
                with (patch.object(subject.NativeProbe, "available", return_value=True),
                      patch.object(subject.NativeProbe, "request", return_value=reply) as request):
                    self.assertEqual(expected, subject.resolve_skill_bundle_target(project, root, "new/doc.md"))
                    self.assertTrue(request.call_args.args[2]["candidate_owner"])
                    self.assertIsNone(subject.resolve_skill_bundle_target(project, root, "../absent"))

    def test_unverified_linked_checkout_and_existing_or_dangling_symlinks_are_not_new_files(self):
        import agent_verification_command as subject

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root = base / "rules"
            root.mkdir()
            other = base / "outside"
            other.write_text("existing")
            (root / "link").symlink_to(other)
            (root / "missing").symlink_to(base / "absent")
            for reply in (None, {"root": str(base)}, {"index": 0, "owner": "rules"}):
                with (patch.object(subject.NativeProbe, "available", return_value=True),
                      patch.object(subject.NativeProbe, "request", return_value=reply)):
                    for target in (str(other), "link", "missing", "missing/doc.md", str(base / "new.md")):
                        self.assertIsNone(subject.resolve_skill_bundle_target(root, root, target), target)

    def test_linked_hint_requires_common_dir_and_stops_at_nested_repository(self):
        import agent_verification_command as subject
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as directory:
            rules = Path(directory).resolve()
            outer = rules / "outer"
            nested = outer / "nested"
            nested.mkdir(parents=True)
            (outer / ".git").write_text("gitdir: placeholder")
            def identity(command, **kwargs):
                return SimpleNamespace(returncode=0, stdout=f"{command[2]}\n{rules / '.git'}\n")
            with (patch.object(subject.NativeProbe, "available", return_value=True),
                  patch.object(subject.NativeProbe, "request", return_value={"root": str(outer)}),
                  patch("support.bounded_git.run_git", side_effect=identity) as git):
                self.assertEqual(subject._linked_rules_worktree_root(nested, rules), outer)
                self.assertEqual(git.call_count, 2)
                (nested / ".git").mkdir()
                self.assertIsNone(subject._linked_rules_worktree_root(nested, rules))
                self.assertEqual(git.call_count, 2)

    def test_nested_project_change_is_checked_in_its_own_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            rules = Path(directory).resolve()
            project = rules / '.moru' / 'worktrees' / 'task'
            project.mkdir(parents=True)
            git = fixture.GateEvidenceReuseTests.git
            for root in (rules, project):
                git(root, 'init', '-q')
                (root / '.gitignore').write_text('.moru/\n')
            target = project / 'owner.py'
            target.write_text('VALUE = 1\n')
            resolved = resolve_verification_target(project, rules, 'owner.py')
            self.assertEqual((target, 'project', 'owner.py', project), resolved)
            self.assertTrue(verification_target_is_changed(project, target))
            self.assertFalse(verification_target_is_changed(rules, target))

    def test_same_root_keeps_rules_ownership(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / 'owner.py').write_text('VALUE = 1\n')
            self.assertEqual('rules', resolve_verification_target(root, root, 'owner.py')[1])
