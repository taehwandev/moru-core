"""Real repository parity for the registered HQ checkout and its branch policy."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

import agent_checkout_judgment as policy
import agent_linked_checkout as checkout
import test_native_hq_preflight as preflight


@unittest.skipUnless(preflight.BINARY.is_file(), "requires release moru-native-launcher")
class Linked(unittest.TestCase):
    pair = preflight.Parity.pair

    def git(self, *args, cwd=None):
        return subprocess.check_output(["git", *args], cwd=cwd or self.target, text=True,
                                       stderr=subprocess.PIPE).strip()

    def setUp(self):
        preflight.Parity.setUp(self)
        self.backend = "native"
        clean = patch.dict(os.environ, {"PATH": os.environ["PATH"], "HOME": str(self.home)}, clear=True)
        clean.start()
        self.addCleanup(clean.stop)
        self.target = self.home / "target"
        self.target.mkdir()
        self.git("init", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("commit", "--allow-empty", "-m", "one")
        self.work = self.target / ".moru/worktrees/hq-r"
        self.git("worktree", "add", "-b", "owner/task", self.work)
        self.args[3], self.args[5], self.args[9] = self.target, self.work, "worktree"

    def native(self):
        entry = self.home / ".moru/bin/moru-hook"
        done = subprocess.run([preflight.BINARY, entry, "--completion-probe", "hq-checkout-judgment"],
                              env={k:v for k,v in dict(os.environ, HOME=str(self.home),
                                   MORU_HOME=str(preflight.ROOT)).items() if not k.startswith("PYTHON")},
                              input=json.dumps(dict(target=str(self.target),work=str(self.work))).encode(),
                              capture_output=True)
        if done.returncode == 125:
            self.assertEqual((done.stdout,done.stderr),(b"",b""))
            return None
        self.assertEqual(done.returncode,0,done.stderr)
        return json.loads(done.stdout)["result"]

    def compare(self):
        branch, head = checkout.registered_task(self.target,self.work)
        base = policy.default_integration_ref(self.target)
        self.assertIsNotNone(base)
        self.assertEqual(self.native(),dict(branch=branch,head=head,base=base,
                         protected=policy.protected_branch(self.target,branch,base),
                         requiresOwner=self.work.parent != self.target / ".moru/worktrees"))

    def refuse(self):
        with self.assertRaises((ValueError,OSError,subprocess.SubprocessError)):
            checkout.registered_task(self.target,self.work)
        self.assertIsNone(self.native())

    def test_shells(self):
        for runtime, shell in preflight.SHELLS.items():
            self.shell = shell
            self.pair(runtime=runtime)
            with patch.dict(os.environ, shell):
                self.compare()
            self.shell = dict(shell, GIT_CONFIG_COUNT="0")
            self.backend = "direct"
            self.pair(runtime=runtime, native=False)
            self.backend = "native"
        self.shell = dict(GIT_EDITOR="true", GIT_SEQUENCE_EDITOR="true", GIT_PAGER="cat",
                          GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", GIT_ASKPASS="false")
        self.pair()
        for key in ("GIT_CONFIG_COUNT", "GIT_CONFIG_GLOBAL", "GIT_NAMESPACE", "GIT_CEILING_DIRECTORIES",
                    "GIT_OBJECT_DIRECTORY", "GIT_UNKNOWN"):
            with self.subTest(key=key), patch.dict(os.environ, {key: "0"}):
                self.assertIsNone(self.native())

    def test_branch_and_remote(self):
        self.compare()
        self.git("branch","-m","owner/renamed",cwd=self.work)
        self.compare()
        self.git("remote","add","origin",str(self.home/"offline"))
        self.assertIsNone(policy.default_integration_ref(self.target))
        self.assertIsNone(self.native())
        self.pair(native=False)
        self.git("update-ref","refs/remotes/origin/main","HEAD")
        self.compare()
        self.git("update-ref","refs/remotes/origin/owner/renamed","HEAD")
        self.git("symbolic-ref","refs/remotes/origin/HEAD","refs/remotes/origin/owner/renamed")
        self.compare()
        self.pair(count=0)

    def test_policy(self):
        path=self.target/".agents/shared/worktree-policy.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(schema_version=1,require_linked_worktree=True,
                                       protected_branches=["owner/task"])))
        self.compare()
        self.pair(count=0)
        self.git("branch","-m","release/topic",cwd=self.work)
        self.pair(count=0)

    def test_lock_detach_prunable(self):
        self.git("worktree","lock",self.work)
        self.refuse()
        self.pair(count=0)
        self.git("worktree","unlock",self.work)
        self.git("checkout","--detach",cwd=self.work)
        self.refuse()
        self.work.rename(self.home/"retired")
        self.refuse()

    def test_redirects_alias_duplicate(self):
        for key in ("GIT_DIR","GIT_WORK_TREE","GIT_COMMON_DIR","GIT_INDEX_FILE"):
            with patch.dict(os.environ,{key:str(self.home)}):
                self.refuse()
        original=self.work
        self.work=self.home/"alias"
        self.work.symlink_to(original)
        self.refuse()
        self.work=original
        self.git("worktree","add","--force",self.home/"duplicate","owner/task")
        self.refuse()

    def test_moved_owner(self):
        moved=self.home/"external"
        self.git("worktree","move",self.work,moved)
        self.refuse()
        self.work=moved
        self.compare()
        with patch.object(checkout,"authenticated_owner",return_value="other"):
            with self.assertRaises(ValueError):
                checkout.require_owned(self.target,"owner/task")
        self.assertTrue(self.native()["requiresOwner"])

    def test_changed_tip(self):
        before=self.git("rev-parse","HEAD")
        self.git("commit","--allow-empty","-m","two")
        git=shutil.which("git")
        shim=self.home/"git"
        shim.write_text(f'''#!/bin/sh
if [ "$4" = worktree ] && [ "$5" = list ]; then
  "{git}" "$@" || exit 1
  exec "{git}" -C "$3" update-ref refs/heads/owner/task HEAD
fi
exec "{git}" "$@"
''')
        shim.chmod(0o700)
        with patch.dict(os.environ,PATH=str(self.home)+":"+os.environ["PATH"]):
            with self.assertRaises(ValueError):
                checkout.registered_task(self.target,self.work)
            self.git("update-ref","refs/heads/owner/task",before)
            self.assertIsNone(self.native())
            self.assertNotEqual(before,self.git("rev-parse","owner/task"))

    def test_profiles(self):
        # Distinct profiles in the retired HQ snapshot. No historical registration is inferred.
        for runtime, rebind, profiles in (
            ("agy", True, "git_write:bugfix git_write:feature local_write:feature local_write:writing read:analysis"),
            ("agy", False, "local_write:feature"),
            ("claude", False, "git_write:bugfix git_write:feature local_write:feature local_write:small-change "
                              "local_write:writing read:analysis"),
            ("codex", False, "git_write:feature local_write:feature"),
            ("codex", True, "git_write:bugfix git_write:feature git_write:small-change local_write:bugfix "
                            "local_write:feature local_write:review local_write:small-change local_write:test read:analysis"),
        ):
            for profile in profiles.split():
                effect, route = profile.split(":")
                flags = ["--requested-effect", effect, "--approved-effect", effect, "--command", route]
                if rebind:
                    flags.append("--rebind-to-runtime-session")
                self.pair(*flags, runtime=runtime, text="검증"*2200)
                self.pair(*flags, "--req-id", "mismatch", runtime=runtime, count=0)
        self.pair("--requested-effect", "git_write", count=0)
        self.pair("--approved-effect", "git_write", count=0)
        self.pair("--requested-effect", "external_write", "--approved-effect", "external_write",
                  native=False, case="failure")
        self.pair("--requested-effect", "destructive", "--approved-effect", "destructive",
                  native=False, case="failure")
        print("worktree reference/native ms", self.pair())
