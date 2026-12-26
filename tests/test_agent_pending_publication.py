"""Declared publication is deferred past finish only when admitted, and stays owed until Git shows it."""

import contextlib
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import agent_pending_publication as pending
import agent_continuation_store as continuation_store
import claude_stop_gate
import codex_stop_gate
from agent_continuation_checkpoint import write_continuation_checkpoint
from agent_finish_check_steps import read_preflight
from agent_run_registry import transition_run
from test_agent_publication_admission import _agent_hook
from test_agent_continuation_checkpoint import initialize_git
from test_agent_run_interruption import Run


def admitted(effect, command="commit"):
    return {"route": {"command": command, "request_classification": {"intent_envelope": {
        "authority": "envelope", "schema_valid": True, "failures": [], "effective_effect": effect}}}}


def git(project, *args):
    return subprocess.run(["git", "-C", str(project), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


class RetirementTests(unittest.TestCase):
    def test_stop_continues_once_only_after_local_integration(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            initialize_git(project)
            task = project / "task"
            git(project, "worktree", "add", "-b", "topic", str(task))
            evidence = task / ".moru" / "runs" / "abc" / "preflight.json"
            evidence.parent.mkdir(parents=True)
            evidence.write_text("{}")
            item = {"checkpoint": "publication.integrate/main", "state": "pending"}
            record = {"schema_version": 2, "source_branch": "topic", "items": [item],
                      "run_id": "abc", "base_head": git(task, "rev-parse", "HEAD"),
                      "evidence_sha256": pending._sha(evidence)}
            pending._path(evidence).write_text(json.dumps(record))
            self.assertFalse(pending._retirement_notice(task, evidence))
            item["state"] = "observed"
            pending._path(evidence).write_text(json.dumps(record))
            self.assertFalse(pending._retirement_notice(project, evidence))
            notice = pending._retirement_notice(task, evidence)
            self.assertIn("topic", notice)
            self.assertIn("--local-only", notice)
            self.assertFalse(pending._retirement_notice(task, evidence))


class DefaultPushCloseoutTests(unittest.TestCase):
    checkpoint = "publication.push/origin/main"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.root = base / "repo"
        self.root.mkdir()
        initialize_git(self.root)
        git(self.root, "branch", "-M", "main")
        remote = base / "remote"
        git(base, "init", "--bare", "--initial-branch=main", str(remote))
        git(self.root, "remote", "add", "origin", str(remote))
        git(self.root, "push", "origin", "main")
        self.work = self.root / ".moru/worktrees/task"
        git(self.root, "worktree", "add", "-b", "topic", str(self.work))
        self.evidence = self.work / ".moru/runs" / ("a" * 32) / "preflight.json"
        self.evidence.parent.mkdir(parents=True)
        self.evidence.write_text(json.dumps(admitted("external_write")))

    def commit(self, checkout, name):
        (checkout / name).write_text(name)
        git(checkout, "add", name)
        git(checkout, "commit", "-m", name)

    def prepare(self):
        self.commit(self.work, "task-change")
        self.assertEqual("", pending.record_pending(
            self.work, self.evidence, [{"checkpoint": self.checkpoint}]))

    def publish(self, rewritten=False):
        if rewritten:
            self.commit(self.root, "upstream-change")
            git(self.root, "push", "origin", "main")
        self.prepare()
        if rewritten:
            git(self.root, "cherry-pick", "topic")
            git(self.root, "push", "origin", "main")
        else:
            git(self.work, "push", "origin", "HEAD:main")
        self.assertEqual("", pending.settle(self.work, self.evidence, self.checkpoint))
        return pending._load(self.evidence)[0]

    def test_fast_forward_requires_closeout_and_retires_original_pair(self):
        record = self.publish()
        with patch("agent_runtime_session.completed_session_evidence", return_value=[self.evidence]):
            self.assertIn("topic", pending._pending_checkout_reason(self.work, {}))
        self.assertEqual("", pending._closeout(self.work, self.evidence, None))
        self.assertFalse(self.work.exists())
        self.assertEqual("main", git(self.root, "branch", "--format=%(refname:short)"))
        self.assertFalse(pending.retirement_debt(self.work, record))

    def test_rewritten_push_archives_correspondence_before_retiring(self):
        record = self.publish(rewritten=True)
        proof = record["default_push_retirement"]
        self.assertNotEqual(proof["source_tip"], proof["published_tip"])
        self.assertEqual("identical tree delta", proof["method"])
        self.assertEqual("", pending._closeout(self.work, self.evidence, None))
        archived, = (self.root / ".moru/cleanup-archives").glob("*/runs/*/pending-publication.json")
        self.assertEqual(proof, json.loads(archived.read_text())["default_push_retirement"])
        self.assertFalse(self.work.exists())

    def test_published_checkout_with_running_hq_attempt_is_kept(self):
        self.publish()
        status = self.root / ".moru/hq/runs/hqrun-1/status.json"
        status.parent.mkdir(parents=True)
        status.write_text(json.dumps({"state": "running", "workDir": str(self.work)}))
        self.assertIn("unsettled HQ run", pending._closeout(self.work, self.evidence, None))
        self.assertTrue(self.evidence.is_file())
        self.assertEqual("topic", git(self.work, "branch", "--show-current"))

    def test_unproven_rewrite_blocks_and_preserves_source(self):
        self.prepare()
        self.commit(self.root, "unrelated-change")
        git(self.root, "push", "origin", "main")
        self.assertIn("does not prove", pending.settle(self.work, self.evidence, self.checkpoint))
        self.assertIn("pending", pending._closeout(self.work, self.evidence, None))
        self.assertTrue(self.work.is_dir())

    def test_another_run_branch_cannot_use_this_proof(self):
        self.publish()
        git(self.work, "branch", "-m", "other-run")
        self.assertIn("mismatched", pending._closeout(self.work, self.evidence, None))
        self.assertEqual("other-run", git(self.work, "branch", "--show-current"))

    def test_foreign_repository_cannot_use_this_proof(self):
        self.publish()
        foreign = self.work.parent / "foreign"
        foreign.mkdir()
        initialize_git(foreign)
        self.assertIn("bound repository", pending._closeout(foreign, self.evidence, None))
        self.assertTrue(self.work.is_dir())
        self.assertTrue(foreign.is_dir())

    def test_dirty_source_requires_recorded_keep_reason(self):
        self.publish()
        (self.work / "untracked").write_text("work in progress")
        self.assertIn("uncommitted or untracked", pending._closeout(self.work, self.evidence, None))
        self.assertEqual("", pending._closeout(self.work, self.evidence, "Untracked work in progress"))
        record, _ = pending._load(self.evidence)
        self.assertFalse(pending.retirement_debt(self.work, record))
        with patch("agent_runtime_session.completed_session_evidence", return_value=[self.evidence]):
            self.assertEqual("", pending._pending_checkout_reason(self.work, {}))
        self.assertTrue(self.work.is_dir())


class SplitTests(unittest.TestCase):
    def test_native_status_treats_empty_project_as_current_directory(self):
        from native_launcher_support import NATIVE
        from native_pretool_support import environment, prepare

        if not NATIVE.is_file():
            self.skipTest("source-bound native fixture unavailable")
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            launcher, project = prepare(base)
            evidence = project / ".moru/runs" / ("a" * 32) / "preflight.json"
            evidence.parent.mkdir(parents=True)
            evidence.write_text("{}", encoding="utf-8")
            evidence.with_name("continuation.json").write_text(
                '{"work": {}}', encoding="utf-8"
            )
            empty_path = base / "empty-path"
            empty_path.mkdir()
            argv = [str(launcher), "pending-publication", "status", "--project=",
                    "--evidence", str(evidence)]
            env = environment(base)
            reference = subprocess.run(
                argv, cwd=project, env={**env, "MORU_LAUNCHER_BACKEND": "python"},
                capture_output=True, timeout=8,
            )
            native = subprocess.run(
                argv, cwd=project, env={**env, "PATH": str(empty_path)},
                capture_output=True, timeout=8,
            )
            self.assertEqual((0, b"no pending publication\n", b""),
                             (reference.returncode, reference.stdout, reference.stderr))
            self.assertEqual((reference.returncode, reference.stdout, reference.stderr),
                             (native.returncode, native.stdout, native.stderr))

    def test_only_an_admitted_exact_commit_route_checkpoint_defers(self):
        commit, push, pr = (
            {"checkpoint": "publication.commit"}, {"checkpoint": "publication.push"},
            {"checkpoint": "publication.pull-request"})
        blocking, deferred = pending.split_remaining(admitted("git_write"), [commit, push, pr])
        self.assertEqual([commit], deferred)
        self.assertEqual([push, pr], blocking)
        blocking, deferred = pending.split_remaining(admitted("external_write"), [commit, push, pr])
        self.assertEqual([commit, push], deferred)
        self.assertEqual([pr], blocking)  # no target: never deferred

    def test_pr_without_status_interface_can_prepare_but_stays_pending(self):
        pr = {"checkpoint": "publication.pull-request/develop", "action": "Create PR"}
        blocking, deferred = pending.split_remaining(admitted("external_write"), [pr])
        self.assertEqual([], blocking)
        self.assertEqual([pr], deferred)

    def test_other_routes_and_unadmitted_envelopes_never_defer(self):
        item = [{"checkpoint": "publication.commit"}]
        for command in ("task", "bugfix-debugging", ""):
            self.assertEqual((item, []), pending.split_remaining(admitted("external_write", command), item))
        weak = admitted("external_write")
        weak["route"]["request_classification"]["intent_envelope"]["authority"] = "assumed"
        self.assertEqual((item, []), pending.split_remaining(weak, item))
        self.assertEqual((item, []), pending.split_remaining({}, item))
        other = [{"checkpoint": "tests"}, {"checkpoint": "publication.commit-all"}, "x"]
        self.assertEqual((other, []), pending.split_remaining(admitted("external_write"), other))


STATUS_SCRIPT = (
    "import json, pathlib, sys\n"
    "state = pathlib.Path('pr-state.json')\n"
    "print(state.read_text() if state.exists() else json.dumps({'exists': False}))\n"
    "sys.exit(int(pathlib.Path('pr-fail').exists()))\n"
)


def declare_status_interface(project):
    """Commit a repo-owned read-only PR status script and its policy declaration."""
    (project / "tools").mkdir(exist_ok=True)
    (project / "tools" / "pr_status.py").write_text(STATUS_SCRIPT)
    policy = project / ".agents" / "shared" / "worktree-policy.json"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(json.dumps({
        "schema_version": 1, "require_linked_worktree": False, "protected_branches": [],
        "publication_commands": [{"argv_prefix": ["python3", "tools/create_pr.py"], "publishes": True}],
        "publication_status": {"argv": ["python3", "tools/pr_status.py", "--source", "{branch}",
                                        "--head", "{head}", "--dest", "{target}"]},
    }))
    git(project, "add", "tools", ".agents")
    git(project, "commit", "-qm", "declare pr status")


def attach_remote(project, root):
    remote = Path(root) / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    git(project, "remote", "add", "origin", str(remote))
    return git(project, "symbolic-ref", "--short", "HEAD")


class PullRequestSplitTests(unittest.TestCase):
    def test_pull_request_defers_with_target_even_without_provider_interface(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "p"
            project.mkdir()
            initialize_git(project)
            pr = {"checkpoint": "publication.pull-request/develop"}
            bare = {"checkpoint": "publication.pull-request"}
            effect = admitted("external_write")
            self.assertEqual(([], [pr]), pending.split_remaining(effect, [pr], project))
            self.assertEqual(([], [pr]), pending.split_remaining(effect, [pr]))
            declare_status_interface(project)
            self.assertEqual(([], [pr]), pending.split_remaining(effect, [pr], project))
            self.assertEqual(([bare], []), pending.split_remaining(effect, [bare], project))
            self.assertEqual(([pr], []), pending.split_remaining(admitted("git_write"), [pr], project))



class PublicationObservationTests(unittest.TestCase):
    """push and PR verification for a commit made before finish and for a commit made after it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = Run(self.tmp.name, packet=True, writable=True, command="commit",
                       effect="external_write", authority="envelope")
        self.project, self.evidence = self.run.project, self.run.evidence
        declare_status_interface(self.project)  # committed before finish: HEAD == base_head
        self.branch = attach_remote(self.project, self.tmp.name)
        self.pr = {"checkpoint": "publication.pull-request/develop"}
        self.push = {"checkpoint": "publication.push"}

    def pr_state(self, **overrides):
        answer = {"exists": True, "state": "OPEN", "source_branch": self.branch,
                  "source_commit": git(self.project, "rev-parse", "HEAD"), "target_branch": "develop"}
        (self.project / "pr-state.json").write_text(json.dumps({**answer, **overrides}))

    def test_preexisting_commit_push_and_pr_are_observed_at_the_reviewed_head(self):
        self.assertEqual("", pending.record_pending(self.project, self.evidence, [self.push, self.pr]))
        self.assertIn("upstream", pending.settle(self.project, self.evidence, "publication.push"))
        git(self.project, "push", "-q", "-u", "origin", self.branch)
        self.assertEqual("", pending.settle(self.project, self.evidence, "publication.push"))
        self.assertEqual(["publication.pull-request/develop"], pending.outstanding(self.project, self.evidence))
        refusal = pending.settle(self.project, self.evidence, "publication.pull-request/develop", self.project / "pr-state.json")
        self.assertIn("could not be read", refusal)  # an unchecked PR is never assumed
        self.pr_state()
        self.assertEqual("", pending.settle(self.project, self.evidence, "publication.pull-request/develop", self.project / "pr-state.json"))
        self.assertEqual([], pending.outstanding(self.project, self.evidence))

    def test_a_commit_made_after_finish_needs_its_declared_commit_item(self):
        pending.record_pending(self.project, self.evidence, [self.push])
        (self.project / "source.txt").write_text("late\n")
        git(self.project, "commit", "-qam", "unreviewed")
        git(self.project, "push", "-q", "-u", "origin", self.branch)
        self.assertIn("not the reviewed", pending.settle(self.project, self.evidence, "publication.push"))

    def test_merged_pr_can_settle_after_source_deletion_and_local_head_drift(self):
        project = self.project
        self.branch = "feature"
        git(project, "branch", "-m", self.branch)
        checkpoint = self.pr["checkpoint"]
        observation = project / "pr-state.json"
        reviewed = git(project, "rev-parse", "HEAD")
        self.assertEqual("", pending.record_pending(project, self.evidence, [self.push, self.pr]))
        git(project, "push", "-q", "-u", "origin", self.branch)
        self.assertEqual("", pending.settle(project, self.evidence, "publication.push"))
        git(project, "commit", "--allow-empty", "-qm", "PR source advanced")
        source = git(project, "rev-parse", "HEAD")
        git(project, "checkout", "-qb", "develop", reviewed)
        git(project, "merge", "--no-ff", "-qm", "merge PR", source)
        merged = git(project, "rev-parse", "HEAD")
        git(project, "push", "-q", "origin", "develop")
        git(project, "push", "-q", "origin", "--delete", self.branch)
        git(project, "checkout", "-q", self.branch)
        git(project, "commit", "--allow-empty", "-qm", "unpublished local change")

        self.pr_state(state="OPEN", source_commit=source, merge_commit=merged)
        self.assertTrue(pending.settle(project, self.evidence, checkpoint, observation))
        self.pr_state(state="MERGED", source_commit=source, merge_commit=merged, target_branch="main")
        self.assertTrue(pending.settle(project, self.evidence, checkpoint, observation))
        self.pr_state(state="MERGED", source_commit=source, merge_commit=source)
        self.assertIn("second parent", pending.settle(project, self.evidence, checkpoint, observation))
        local = git(project, "rev-parse", "HEAD")
        git(project, "checkout", "-qb", "different-target", merged)
        git(project, "merge", "--no-ff", "-qm", "unpublished merge", local)
        unpublished = git(project, "rev-parse", "HEAD")
        git(project, "checkout", "-q", self.branch)
        self.pr_state(state="MERGED", source_commit=local, merge_commit=unpublished)
        self.assertIn("remote PR target does not contain", pending.settle(project, self.evidence, checkpoint, observation))
        self.pr_state(state="MERGED", source_commit=source, merge_commit=merged)
        self.assertEqual("", pending.settle(project, self.evidence, checkpoint, observation))
        self.assertEqual([], pending.outstanding(project, self.evidence))

    def test_new_commit_case_with_declared_commit_push_and_pr(self):
        commit = {"checkpoint": "publication.commit"}
        pending.record_pending(self.project, self.evidence, [commit, self.push, self.pr])
        self.assertIn("not advanced", pending.settle(self.project, self.evidence, "publication.push"))
        (self.project / "source.txt").write_text("new\n")
        git(self.project, "commit", "-qam", "new")
        self.assertEqual("", pending.settle(self.project, self.evidence, "publication.commit"))
        self.assertIn("upstream", pending.settle(self.project, self.evidence, "publication.pull-request/develop", self.project / "pr-state.json"))
        git(self.project, "push", "-q", "-u", "origin", self.branch)
        self.pr_state()
        self.assertEqual("", pending.settle(self.project, self.evidence, "publication.push"))
        self.assertEqual("", pending.settle(self.project, self.evidence, "publication.pull-request/develop", self.project / "pr-state.json"))
        self.assertEqual([], pending.outstanding(self.project, self.evidence))

    def test_pr_identity_state_and_failures_are_fail_closed(self):
        pending.record_pending(self.project, self.evidence, [self.pr])
        git(self.project, "push", "-q", "-u", "origin", self.branch)
        for override in ({"source_commit": "0" * 40}, {"source_branch": "other"},
                         {"target_branch": "main"}, {"state": "DECLINED"}, {"exists": "yes"}):
            self.pr_state(**override)
            self.assertTrue(pending.settle(self.project, self.evidence, "publication.pull-request/develop", self.project / "pr-state.json"), override)
        self.pr_state()
        (self.project / "pr-state.json").unlink()
        self.assertIn("could not be read", pending.settle(self.project, self.evidence, "publication.pull-request/develop", self.project / "pr-state.json"))
        (self.project / "pr-state.json").write_text("not json")
        self.assertIn("could not be read", pending.settle(self.project, self.evidence, "publication.pull-request/develop", self.project / "pr-state.json"))
        self.assertEqual(["publication.pull-request/develop"], pending.outstanding(self.project, self.evidence))

    def test_pr_without_a_pushed_head_or_with_an_untracked_script_is_refused(self):
        pending.record_pending(self.project, self.evidence, [self.pr])
        self.pr_state()
        self.assertIn("upstream", pending.settle(self.project, self.evidence, "publication.pull-request/develop", self.project / "pr-state.json"))
        git(self.project, "push", "-q", "-u", "origin", self.branch)
        git(self.project, "rm", "-q", "--cached", "tools/pr_status.py")
        git(self.project, "commit", "-qm", "untrack")
        self.assertTrue(pending.settle(self.project, self.evidence, "publication.pull-request/develop", self.project / "pr-state.json"))


class InitialCommitPublicationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.run = Run(temp.name, writable=True, command="commit", effect="external_write", authority="envelope")
        self.project, self.evidence = self.run.project, self.run.evidence
        git(self.project, "init", "--quiet", "--initial-branch=develop")
        git(self.project, "config", "user.name", "test")
        git(self.project, "config", "user.email", "test@example.invalid")
        git(root, "init", "--bare", "--quiet", "remote")
        git(self.project, "remote", "add", "origin", str(root / "remote"))
        self.run.route["local_delivery_contract"] = pending.LocalDeliveryProof.CONTRACT
        self.evidence.write_text(json.dumps(self.run.binding))
        self.file = self.project / "source.txt"
        self.file.write_text("reviewed\n")
        git(self.project, "add", "source.txt")
        self.commit = {"checkpoint": "publication.commit"}
        self.push = {"checkpoint": "publication.push"}

    def prepare(self):
        self.assertEqual("", pending.record_pending(self.project, self.evidence, [self.commit, self.push]))
        transition_run(self.project, self.evidence, "completed")

    def test_parentless_commit_and_its_remote_ref_are_verified(self):
        self.prepare()
        self.assertTrue(pending.settle(self.project, self.evidence, "publication.commit"))
        git(self.project, "commit", "--quiet", "-m", "initial")
        self.assertEqual("", pending.settle(self.project, self.evidence, "publication.commit"))
        self.assertIn("upstream", pending.settle(self.project, self.evidence, "publication.push"))
        git(self.project, "push", "--quiet", "--set-upstream", "origin", "develop")
        self.assertEqual("", pending.settle(self.project, self.evidence, "publication.push"))
        self.assertEqual([], pending.outstanding(self.project, self.evidence))

    def test_delayed_push_observation_after_branch_advances_with_local_edits(self):
        self.prepare()
        git(self.project, "commit", "-qm", "initial")
        self.assertEqual("", pending.settle(self.project, self.evidence, "publication.commit"))
        git(self.project, "commit", "--allow-empty", "-qm", "later work")
        self.file.write_text("local edit")
        self.assertTrue(pending.settle(self.project, self.evidence, "publication.push"))
        git(self.project, "push", "-qu", "origin", "develop")
        self.assertEqual("", pending.settle(self.project, self.evidence, "publication.push"))

    def test_launcher_accepts_only_the_bound_observation_form(self):
        from claude_bash_readonly import RUNTIME_CONTROL_KIND, runtime_control_kind
        from support.stable_launcher import stable_launcher_path

        argv = [str(stable_launcher_path()), "pending-publication", "settle", "--run",
                self.evidence.parent.name, "--checkpoint", "publication.push"]
        self.assertEqual(RUNTIME_CONTROL_KIND, runtime_control_kind(argv))
        self.assertNotEqual(RUNTIME_CONTROL_KIND, runtime_control_kind(argv + ["--project", "/tmp"]))
        self.assertNotEqual(RUNTIME_CONTROL_KIND, runtime_control_kind(argv[:-1] + ["publication.commit"]))

    def test_run_selector_checks_session_and_declaration_before_remote_proof(self):
        self.prepare()
        git(self.project, "commit", "-qm", "initial")
        self.assertEqual("", pending.settle(self.project, self.evidence, "publication.commit"))
        git(self.project, "push", "-qu", "origin", "develop")
        argv = ["settle", "--run", self.evidence.parent.name, "--checkpoint", "publication.push"]
        with (patch.object(Path, "cwd", return_value=self.project),
              patch("agent_runtime_session.completed_session_evidence") as bound,
              patch.object(pending, "declared_deferrable") as declared,
              contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO())):
            bound.return_value = []
            with self.assertRaises(SystemExit):
                pending.main(argv)
            bound.return_value = [self.evidence]
            declared.return_value = []
            with self.assertRaises(SystemExit):
                pending.main(argv)
            declared.return_value = [self.push]
            self.assertEqual(0, pending.main(argv))

    def test_wrong_first_tree_never_satisfies_the_receipt(self):
        self.assertTrue(pending.record_pending(self.project, self.evidence, [self.push]))
        self.prepare()
        self.file.write_text("unreviewed\n")
        git(self.project, "commit", "--quiet", "-am", "different first")
        self.assertTrue(pending.settle(self.project, self.evidence, "publication.commit"))
        self.assertTrue(pending.settle(self.project, self.evidence, "publication.push"))

    def test_a_shallow_child_with_the_right_tree_does_not_count_as_the_first_commit(self):
        self.prepare()
        self.file.write_text("unreviewed\n")
        git(self.project, "commit", "--quiet", "-am", "different first")
        self.file.write_text("reviewed\n")
        git(self.project, "commit", "--quiet", "-am", "matching content, wrong ancestry")
        head = git(self.project, "rev-parse", "HEAD")
        (self.project / ".git" / "shallow").write_text(head + "\n")
        self.assertTrue(pending.settle(self.project, self.evidence, "publication.commit"))


class StatusProjectionTests(unittest.TestCase):
    def test_status_ignores_opaque_numbers_but_binds_exact_evidence_bytes(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(pending.NativeProbe, "request", return_value=None):
            root = Path(tmp).resolve()
            evidence = root / "preflight.json"
            raw = b"{\r\n}\r\n"
            evidence.write_bytes(raw)
            path = evidence.with_name("pending-publication.json")
            item = {"checkpoint": "publication.commit", "state": "pending", "opaque": float("nan")}
            record = {"schema_version": 2, "run_id": root.name, "base_head": "base",
                      "evidence_sha256": hashlib.sha256(raw).hexdigest(), "opaque": [1.5, 10**639],
                      "items": [item, {"checkpoint": "publication.push", "state": "observed"}, item]}
            path.write_text(json.dumps(record), encoding="utf-8")
            before = path.read_bytes()
            self.assertEqual(["publication.commit", "publication.commit"], pending.outstanding(root, evidence))
            evidence.write_bytes(raw.replace(b"\r\n", b"\n"))
            self.assertEqual(["receipt (foreign or malformed)"], pending.outstanding(root, evidence))
            self.assertEqual(before, path.read_bytes())


class ReceiptTests(unittest.TestCase):
    def test_other_source_branch_cannot_settle_any_publication_item(self):
        original = git(self.project, "symbolic-ref", "--short", "HEAD")
        self.assertEqual("", self.record())
        git(self.project, "checkout", "-qb", "other-branch")
        (self.project / "source.txt").write_text("wrong branch\n")
        git(self.project, "commit", "-qam", "other work")
        before = self.evidence.with_name("pending-publication.json").read_bytes()
        for checkpoint in ("publication.commit", "publication.push"):
            self.assertIn("source branch differs", pending.settle(self.project, self.evidence, checkpoint))
        self.assertEqual(before, self.evidence.with_name("pending-publication.json").read_bytes())
        git(self.project, "checkout", "-q", original)
        (self.project / "source.txt").write_text("right branch\n")
        git(self.project, "commit", "-qam", "right work")
        self.assertEqual("", pending.settle(self.project, self.evidence, "publication.commit"))

    def test_legacy_or_detached_branch_is_never_guessed_or_settled(self):
        self.assertEqual("", self.record())
        receipt = self.evidence.with_name("pending-publication.json")
        record = json.loads(receipt.read_text())
        del record["source_branch"]
        receipt.write_text(json.dumps(record))
        self.assertIn("not recorded", pending.settle(self.project, self.evidence, "publication.commit"))
        self.assertEqual(["publication.commit", "publication.push"], pending.outstanding(self.project, self.evidence))
        receipt.unlink()
        git(self.project, "checkout", "-q", "--detach")
        self.assertIn("source branch", self.record())
        self.assertFalse(receipt.exists())

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = Run(self.tmp.name, packet=True, writable=True, command="commit",
                       effect="external_write", authority="envelope")
        self.project, self.evidence = self.run.project, self.run.evidence
        self.deferred = [{"checkpoint": "publication.commit", "action": "commit"},
                         {"checkpoint": "publication.push", "action": "push"}]

    def record(self):
        return pending.record_pending(self.project, self.evidence, self.deferred)

    def test_store_failure_is_reported_never_swallowed(self):
        with patch.object(pending, "atomic_write_json", side_effect=OSError("disk")):
            self.assertIn("could not be written", self.record())
        with patch.object(pending, "_git", return_value=None):
            self.assertIn("HEAD", self.record())
        self.assertEqual(["publication.commit", "publication.push"],
                         pending.outstanding(self.project, self.evidence, self.deferred))

    def test_missing_corrupt_and_foreign_receipts_are_owed_not_complete(self):
        self.assertEqual([], pending.outstanding(self.project, self.evidence))  # nothing declared
        self.assertEqual(["publication.commit", "publication.push"],
                         pending.outstanding(self.project, self.evidence, self.deferred))
        self.assertEqual("", self.record())
        receipt = self.evidence.with_name("pending-publication.json")
        receipt.write_text("{not json")
        self.assertEqual(["receipt (unreadable)"], pending.outstanding(self.project, self.evidence))
        self.assertIn("unreadable", self.record())  # never overwritten silently
        self.assertEqual("{not json", receipt.read_text())
        receipt.unlink()
        self.assertEqual("", self.record())
        self.evidence.write_text(self.evidence.read_text() + " ")  # run changed after finish
        self.assertEqual(["receipt (foreign or malformed)"], pending.outstanding(self.project, self.evidence))
        self.assertTrue(pending.pending_reason(self.project, self.evidence))

    def test_status_fallback_keeps_a_declared_checkpoint_absent_from_receipt(self):
        self.assertEqual("", pending.record_pending(self.project, self.evidence, self.deferred[:1]))
        receipt = self.evidence.with_name("pending-publication.json")
        record = json.loads(receipt.read_text())
        record["items"][0]["state"] = "observed"
        receipt.write_text(json.dumps(record))
        with patch.object(pending.NativeProbe, "request", return_value=None):
            self.assertEqual(["publication.push"],
                             pending.outstanding(self.project, self.evidence, self.deferred))
            record["run_id"] = "foreign"
            receipt.write_text(json.dumps(record))
            self.assertEqual(["publication.commit", "publication.push"],
                             pending.outstanding(self.project, self.evidence, self.deferred))

    def test_status_reads_bound_packet_through_native_probe_with_exact_fallback(self):
        write_continuation_checkpoint(
            project=self.project, rules=self.project, run_id=self.evidence.parent.name,
            binding_path=self.evidence, kind="initial", phase="acting",
            work={"objective": "Deliver verified work", "remaining_work": self.deferred},
        )
        packet_path = self.evidence.with_name("continuation.json").resolve()
        packet_text = packet_path.read_text(encoding="utf-8")
        packet_operation = "pending-publication-packet-read"

        def packet_probe(text):
            return patch.object(pending.NativeProbe, "request", side_effect=lambda _, operation, payload:
                                {"text": text} if operation == packet_operation else None)

        with (patch.object(pending.NativeProbe, "request", return_value=None) as probe,
              patch.object(continuation_store, "_guarded_read",
                           wraps=continuation_store._guarded_read) as fallback):
            expected = pending.pending_reason(self.project, self.evidence)
            fallback.assert_called_once_with(packet_path)
            probe.assert_any_call("--completion-probe", packet_operation, {"path": str(packet_path)})
        self.assertIn("(publication.commit, publication.push)", expected)

        with (packet_probe(packet_text) as probe,
              patch.object(continuation_store, "_guarded_read") as fallback):
            self.assertEqual(expected, pending.pending_reason(self.project, self.evidence))
            fallback.assert_not_called()
            probe.assert_any_call("--completion-probe", "pending-publication-status", {
                "evidence": str(self.evidence), "declared": ["publication.commit", "publication.push"],
            })

        self.evidence.write_text(self.evidence.read_text() + " ")
        for text in (packet_text, "{invalid JSON"):
            with (self.subTest(text_is_valid_json=text == packet_text),
                  packet_probe(text),
                  patch.object(continuation_store, "_guarded_read") as fallback):
                self.assertEqual("", pending.pending_reason(self.project, self.evidence))
                fallback.assert_not_called()

    def test_text_is_not_proof_and_commit_is_observed_in_git(self):
        self.assertEqual("", self.record())
        self.assertEqual("", self.record())  # idempotent
        self.assertIn("not advanced", pending.settle(self.project, self.evidence, "publication.commit"))
        (self.project / "source.txt").write_text("after\n")
        git(self.project, "commit", "-qam", "work")
        self.assertEqual("", pending.settle(self.project, self.evidence, "publication.commit"))
        self.assertIn("not pending", pending.settle(self.project, self.evidence, "publication.commit"))
        self.assertEqual(["publication.push"], pending.outstanding(self.project, self.evidence))

    def test_dirty_tracked_tree_is_not_a_finished_commit(self):
        self.record()
        (self.project / "source.txt").write_text("c1\n")
        git(self.project, "commit", "-qam", "c1")
        (self.project / "source.txt").write_text("dirty\n")
        self.assertIn("uncommitted", pending.settle(self.project, self.evidence, "publication.commit"))

    def test_push_is_observed_on_the_upstream_remote(self):
        self.record()
        remote = Path(self.tmp.name) / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        branch = git(self.project, "symbolic-ref", "--short", "HEAD")
        git(self.project, "remote", "add", "origin", str(remote))
        (self.project / "source.txt").write_text("c1\n")
        git(self.project, "commit", "-qam", "c1")
        self.assertIn("upstream", pending.settle(self.project, self.evidence, "publication.push"))
        git(self.project, "push", "-q", "-u", "origin", branch)
        (self.project / "source.txt").write_text("c2\n")
        git(self.project, "commit", "-qam", "c2")  # local ahead of the remote
        self.assertIn("does not point", pending.settle(self.project, self.evidence, "publication.push"))
        git(self.project, "push", "-q")
        self.assertEqual("", pending.settle(self.project, self.evidence, "publication.push"))

    def test_cli_settle_refuses_without_git_proof(self):
        self.record()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = pending.main(["settle", "--project", str(self.project), "--evidence",
                                 str(self.evidence), "--checkpoint", "publication.commit"])
        self.assertEqual(2, code)
        self.assertIn("FAIL", output.getvalue())


class FinishBase(unittest.TestCase):
    """Shared fixture; its subclasses supply the tests (this base has none)."""

    RUNTIME = "claude"
    REMAINING = [{"checkpoint": "publication.commit", "action": "commit"}]

    def prepare(self):
        pass

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = Run(self.tmp.name, runtime=self.RUNTIME, packet=True, writable=True, command="commit",
                       effect="external_write", authority="envelope")
        self.project, self.evidence = self.run.project, self.run.evidence
        self.prepare()
        write_continuation_checkpoint(
            project=self.project, rules=self.project, run_id=self.run.run["run_id"],
            binding_path=self.evidence, kind="initial", phase="acting",
            work={"objective": "Implement then publish", "acceptance_criteria": ["committed"],
                  "remaining_work": self.REMAINING})

    def preflight_failures(self):
        out = []
        read_preflight(self.evidence, out, project=self.project)
        return out

    def finish(self):
        hook = _agent_hook()
        args = Namespace(project=self.project, rules=self.project, evidence=self.evidence,
                         allow_vibeguard_review="", output=None, repair_cycle=0)
        results = []
        with (patch.object(hook, "run_script_main", return_value={"returncode": 0, "stdout": "", "stderr": ""}),
              patch.object(hook, "_derive_finish_gates", return_value=[]),
              patch.object(hook, "runtime_session", return_value=self.run.session),
              patch.object(hook, "finish_with_result",
                           side_effect=lambda _h, ok, details, *a, **k: results.append((ok, details)) or (0 if ok else 1)),
              patch.object(hook, "record_lifecycle_checkpoint", return_value="checkpoint"),
              patch.object(hook, "context_nudge", return_value=""),
              contextlib.redirect_stdout(io.StringIO())):
            code = hook.finish_hook(args)
        return code, results

    def stop(self, **extra):
        payload = {"session_id": "bound-session", "cwd": str(self.project), **extra}
        out = io.StringIO()
        with (patch.object(codex_stop_gate, "gate_enabled", return_value=True),
              patch.object(codex_stop_gate, "find_project_root", return_value=self.project),
              patch.object(claude_stop_gate, "gate_enabled", return_value=True),
              patch.object(claude_stop_gate, "find_project_root", return_value=self.project),
              patch.object(claude_stop_gate, "session_projects", return_value=[self.project]),
              contextlib.redirect_stdout(out)):
            (codex_stop_gate if self.RUNTIME == "codex" else claude_stop_gate).decide(payload)
        return json.loads(out.getvalue()) if out.getvalue().strip() else {}


class FinishAndStopTests(FinishBase):
    def test_user_stop_and_approval_wait_preserve_debt_without_continuing(self):
        self.assertEqual(0, self.finish()[0])
        receipt = self.evidence.with_name("pending-publication.json").read_bytes()
        signals = [{key: True} for key in (
            "user_interrupted", "interrupted", "approval_pending", "waiting_for_approval")]
        signals += [{"stop_reason": reason} for reason in ("cancelled", "user_stop", "approval_denied", "unknown")]
        for signal in signals:
            with self.subTest(signal=signal):
                self.assertEqual({}, self.stop(**signal))
                self.assertEqual(["publication.commit"], pending.outstanding(self.project, self.evidence))
                self.assertEqual(receipt, self.evidence.with_name("pending-publication.json").read_bytes())
        self.assertEqual("block", self.stop()["decision"])

    def test_resumed_turn_user_stop_or_approval_wait_is_not_a_failed_completion(self):
        self.assertEqual(0, self.finish()[0])
        for signal in ({"user_interrupted": True}, {"approval_pending": True}, {"stop_reason": "user_stop"}):
            with self.subTest(signal=signal):
                self.assertEqual({}, self.stop(stop_hook_active=True, **signal))
        self.assertEqual(["publication.commit"], pending.outstanding(self.project, self.evidence))

    def test_operator_review_wait_also_preserves_publication_without_continuing(self):
        import time
        import agent_mailbox_task_binding as binding

        self.assertEqual(0, self.finish()[0])
        state = Path(self.tmp.name) / "global-state"
        review = state / "codex-operator-review" / "pending.json"
        review.parent.mkdir(parents=True)
        review.write_text(json.dumps({"session_id": "bound-session", "status": "pending",
                                      "expires_at": time.time() + 60}))
        with patch.object(binding, "global_state_dir", return_value=state):
            self.assertEqual({}, self.stop())
            for session, expires in (("other-session", time.time() + 60), ("bound-session", time.time() - 60)):
                review.write_text(json.dumps({"session_id": session, "status": "pending", "expires_at": expires}))
                self.assertEqual("block", self.stop()["decision"])
        self.assertEqual(["publication.commit"], pending.outstanding(self.project, self.evidence))
        self.assertEqual("block", self.stop()["decision"])

    def test_commit_route_defers_but_a_task_route_does_not(self):
        self.assertFalse([f for f in self.preflight_failures() if "remains unfinished" in f])
        other = Run(tempfile.mkdtemp(dir=self.tmp.name), packet=True, writable=True, effect="external_write", authority="envelope")
        write_continuation_checkpoint(
            project=other.project, rules=other.project, run_id=other.run["run_id"],
            binding_path=other.evidence, kind="initial", phase="acting",
            work={"objective": "x", "acceptance_criteria": ["y"],
                  "remaining_work": [{"checkpoint": "publication.commit", "action": "commit"}]})
        out = []
        read_preflight(other.evidence, out, project=other.project)
        self.assertTrue([f for f in out if "remains unfinished" in f])

    def test_finish_records_the_receipt_and_stop_gates_keep_it_owed(self):
        code, results = self.finish()
        self.assertEqual(0, code, results)
        self.assertTrue(self.evidence.with_name("pending-publication.json").is_file())
        self.assertTrue(self.evidence.with_name("publication.json").is_file())
        self.assertEqual("completed", self.run.state())
        self.assertIn("publication.commit", " ".join(results[0][1]))

        first = self.stop()
        self.assertEqual("block", first["decision"])
        self.assertIn("publication.commit", first["reason"])
        repeated = self.stop(stop_hook_active=True)
        if self.RUNTIME == "codex":
            self.assertIs(False, repeated["continue"])  # stopped, never reported complete
        self.assertEqual(first["reason"], self.stop()["reason"])  # interruption preserved it

        (self.project / "source.txt").write_text("after\n")
        git(self.project, "commit", "-qam", "work")
        self.assertEqual("", pending.settle(self.project, self.evidence, "publication.commit"))
        self.assertEqual({}, self.stop())

    def test_deleted_or_corrupt_receipt_after_finish_is_still_owed(self):
        self.assertEqual(0, self.finish()[0])
        receipt = self.evidence.with_name("pending-publication.json")
        receipt.write_text("[]")
        self.assertEqual("block", self.stop()["decision"])
        receipt.unlink()
        self.assertEqual("block", self.stop()["decision"])

    def test_finish_fails_closed_when_the_receipt_cannot_be_stored(self):
        with patch.object(pending, "atomic_write_json", side_effect=OSError("disk")):
            code, results = self.finish()
        self.assertEqual(3, code)
        self.assertEqual([], results)  # no success result was reported
        self.assertNotEqual("completed", self.run.state())
        self.assertFalse(self.evidence.with_name("pending-publication.json").exists())


class PublishToPullRequestTests(FinishBase):
    """Real finish -> real git push -> declared PR status, for a commit that existed before finish."""

    REMAINING = [{"checkpoint": "publication.push", "action": "push"},
                 {"checkpoint": "publication.pull-request/develop", "action": "pull request"}]

    def prepare(self):
        declare_status_interface(self.project)
        self.branch = attach_remote(self.project, self.tmp.name)

    def pr_state(self, **overrides):
        answer = {"exists": True, "state": "OPEN", "source_branch": self.branch,
                  "source_commit": git(self.project, "rev-parse", "HEAD"), "target_branch": "develop"}
        (self.project / "pr-state.json").write_text(json.dumps({**answer, **overrides}))

    def test_finish_is_not_blocked_by_the_pull_request_and_both_stay_owed(self):
        self.assertFalse([f for f in self.preflight_failures() if "remains unfinished" in f])
        code, results = self.finish()
        self.assertEqual(0, code, results)
        self.assertEqual("completed", self.run.state())
        items = json.loads(self.evidence.with_name("pending-publication.json").read_text())["items"]
        self.assertEqual([("publication.push", "pending"), ("publication.pull-request/develop", "pending")],
                         [(i["checkpoint"], i["state"]) for i in items])
        self.assertEqual("block", self.stop()["decision"])

    def test_push_then_pr_observation_release_the_stop_gate_only_when_verified(self):
        self.assertEqual(0, self.finish()[0])
        git(self.project, "push", "-q", "-u", "origin", self.branch)
        self.assertEqual("", pending.settle(self.project, self.evidence, "publication.push"))
        after_push = self.stop()
        self.assertEqual("block", after_push["decision"])
        self.assertIn("publication.pull-request/develop", after_push["reason"])
        self.assertNotIn("publication.push", after_push["reason"])
        self.assertIn("could not be read", pending.settle(self.project, self.evidence, "publication.pull-request/develop", self.project / "pr-state.json"))
        self.assertEqual("block", self.stop()["decision"])  # interrupted: still owed
        self.pr_state(source_commit="1" * 40)
        self.assertTrue(pending.settle(self.project, self.evidence, "publication.pull-request/develop", self.project / "pr-state.json"))
        self.assertEqual("block", self.stop()["decision"])  # wrong commit identity
        self.pr_state()
        self.assertEqual("", pending.settle(self.project, self.evidence, "publication.pull-request/develop", self.project / "pr-state.json"))
        self.assertEqual({}, self.stop())


class DirectPushSettlementTests(FinishBase):
    RUNTIME = "codex"
    CHECKPOINT = "publication.push/origin/develop"
    REMAINING = [{"checkpoint": CHECKPOINT, "action": "Push reviewed commit to develop"}]

    def prepare(self):
        attach_remote(self.project, self.tmp.name)

    def test_finished_push_is_settled_through_gate_without_source_upstream(self):
        import shlex

        from support.stable_launcher import stable_launcher_path
        from test_claude_pretool_gate import _decide

        argv = ["settle", "--project", str(self.project), "--evidence", str(self.evidence),
                "--checkpoint", self.CHECKPOINT]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(2, pending.main(argv))
        self.assertEqual(0, self.finish()[0])
        command = shlex.join([str(stable_launcher_path()), "pending-publication", *argv])
        self.assertEqual((0, ""), _decide({
            "tool_name": "Bash", "cwd": str(self.project),
            "session_id": "bound-session", "tool_input": {"command": command},
        }))
        self.assertEqual("block", self.stop()["decision"])
        git(self.project, "push", "-q", "origin", "HEAD:refs/heads/other")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(2, pending.main(argv))
        self.assertEqual("block", self.stop()["decision"])
        git(self.project, "push", "-q", "origin", "HEAD:refs/heads/develop")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0, pending.main(argv))
        self.assertEqual([], pending.outstanding(self.project, self.evidence))
        self.assertEqual({}, self.stop())

    def test_changed_push_url_cannot_settle_the_receipt(self):
        self.assertEqual(0, self.finish()[0])
        other = Path(self.tmp.name) / "other.git"
        subprocess.run(["git", "init", "-q", "--bare", str(other)], check=True)
        git(self.project, "remote", "set-url", "--push", "origin", str(other))
        git(self.project, "push", "-q", "origin", "HEAD:refs/heads/develop")
        self.assertIn("destination differs", pending.settle(self.project, self.evidence, self.CHECKPOINT))
        self.assertEqual([self.CHECKPOINT], pending.outstanding(self.project, self.evidence))


class PullRequestWithoutTargetTests(FinishBase):
    prepare = PublishToPullRequestTests.prepare
    REMAINING = [{"checkpoint": "publication.pull-request", "action": "pr"}]

    def test_finish_blocks_without_the_declared_target(self):
        self.assertTrue([f for f in self.preflight_failures() if "remains unfinished" in f])
        self.assertEqual((0, 1), (len(pending.split_remaining(
            admitted("external_write"), self.REMAINING, self.project)[1]),
            len(pending.split_remaining(admitted("external_write"), self.REMAINING, self.project)[0])))


class CodexFinishAndStopTests(FinishAndStopTests):
    RUNTIME = "codex"

    def test_external_block_cannot_waive_local_commit(self):
        self.assertEqual(0, self.finish()[0])
        self.assertTrue(pending.record_external_block(
            self.project, self.evidence, self.run.session, "remote denied access"))
        self.assertEqual("block", self.stop()["decision"])



class CodexPublishToPullRequestTests(PublishToPullRequestTests):
    RUNTIME = "codex"


    def test_external_block_preserves_debt_and_releases_only_bound_codex_stop(self):
        self.assertEqual(0, self.finish()[0])
        identity = self.run.session
        owed = pending.outstanding(self.project, self.evidence)
        receipt = pending._path(self.evidence).read_bytes()
        self.assertEqual("block", self.stop()["decision"])
        self.assertFalse(self.stop(stop_hook_active=True)["continue"])
        self.assertTrue(pending.record_external_block(self.project, self.evidence, identity, " "))
        self.assertTrue(pending.record_external_block(
            self.project, self.evidence, {**identity, "session_id": "other"}, "remote denied access"))
        self.assertEqual("block", self.stop()["decision"])
        self.assertEqual("", pending.record_external_block(
            self.project, self.evidence, identity, "remote denied access, administrator required"))
        self.assertEqual({}, self.stop())
        self.assertEqual({}, self.stop(stop_hook_active=True))
        self.assertEqual(owed, pending.outstanding(self.project, self.evidence))
        self.assertEqual(receipt, pending._path(self.evidence).read_bytes())
        self.assertTrue(pending.pending_reason(self.project, self.evidence))
        marker = self.evidence.with_name("publication-blocked.json")
        marker.write_text("{}")
        self.assertEqual("block", self.stop()["decision"])

class FinishedPretoolAdmissionTests(unittest.TestCase):
    """The deferred publication is admitted by the receipt's effect, never by its mere declaration."""

    def admitted(self, effect, command):
        import test_claude_pretool_gate as fixtures

        fixture = fixtures.FinishAuthorizesItsOwnPublicationTests()
        with tempfile.TemporaryDirectory() as tmp:
            project = fixture._finished_project(Path(tmp))
            evidence = fixtures.gate.finished_session_evidence(project, fixture.SESSION)
            fixture._declare_pr_command(project)  # before the receipt captures the bytes
            fixtures._attest_finished_publication(project, evidence, effect=effect)
            _code, out = fixture._decide(project, command)
        return "a successful finish" in fixtures._reason(out), fixtures._reason(out)

    def test_git_write_finish_admits_commit_but_neither_push_nor_bitbucket_pr(self):
        pr = "python3 tools/bitbucket_pr/create_pr.py --source work --dest develop --ticket CCE-1"
        self.assertTrue(self.admitted("git_write", "git commit -m subject")[0])
        for command in ("git push origin work", pr):
            ok, reason = self.admitted("git_write", command)
            self.assertFalse(ok, command)
            self.assertIn("needs external_write", reason)

    def test_external_write_finish_admits_push_and_the_declared_bitbucket_pr_command(self):
        pr = "python3 tools/bitbucket_pr/create_pr.py --source work --dest develop --ticket CCE-1"
        self.assertTrue(self.admitted("external_write", "git push origin work")[0])
        self.assertTrue(self.admitted("external_write", pr)[0])


if __name__ == "__main__":
    unittest.main()
