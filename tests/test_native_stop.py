"""Native quiet Stop parity, including the exact active turn boundary."""
import fcntl
import json
import os
import re
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from native_pretool_support import environment, result
from native_mailbox_support import reference, restore, snapshot, warm
from native_stop_support import invoke, markers, prepare_stop, stable_state
from test_agent_run_interruption import Run
from agent_continuation_checkpoint import write_continuation_checkpoint


class NativeStopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="native-stop-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.launcher, self.project = prepare_stop(self.base)
        scoped = patch.dict(os.environ, environment(self.base), clear=True)
        scoped.start()
        self.addCleanup(scoped.stop)
        self.bin = self.base / "git-only"
        self.bin.mkdir()
        (self.bin / "git").symlink_to(shutil.which("git"))

    def hook(self, runtime="claude", project=None, **kwargs):
        return invoke(self.launcher, self.base, project or self.project, runtime, **kwargs)

    def parity(self, runtime="claude", project=None, **kwargs):
        project = project or self.project
        before = snapshot(self.base, project)
        metadata = {path: (stat.S_IMODE((self.base / path).stat().st_mode),
                           (self.base / path).stat().st_mtime_ns)
                    for path, (kind, _) in before.items() if kind != "link"}
        expected = self.hook(runtime, project, backend="python", **kwargs)
        after = stable_state(snapshot(self.base, project))
        restore(self.base, project, before)
        for path, (mode, stamp) in metadata.items():
            os.chmod(self.base / path, mode)
            os.utime(self.base / path, ns=(stamp, stamp))
        actual = self.hook(runtime, project, **kwargs)
        self.assertEqual(result(expected), result(actual))
        # The native progress advisor has its own explicitly tested metadata;
        # compare all delivery/authority state while retaining that boundary.
        def delivery_state(data):
            return {path: value for path, value in data.items()
                    if not re.fullmatch(r"\.?completion-progress-[0-9a-f]{24}\.json(?:\.lock)?", Path(path).name)}
        self.assertEqual(delivery_state(after), delivery_state(stable_state(snapshot(self.base, project))))
        return actual

    def fallback(self, runtime="claude", project=None, **kwargs):
        project = project or self.project
        before = snapshot(self.base, project)
        self.assertEqual(127, self.hook(runtime, project, PATH=str(self.bin), **kwargs).returncode)
        self.assertEqual(before, snapshot(self.base, project))
        return self.parity(runtime, project, **kwargs)

    def fixture(self, runtime="codex", *, version=2, remaining=True, phase="acting"):
        directory = self.base / ("run-" + runtime + str(len(list(self.base.glob("run-*")))))
        directory.mkdir()
        run = Run(str(directory), runtime, version=version, packet=True, writable=True)
        if version == 2:
            write_continuation_checkpoint(project=run.project, rules=run.project, run_id=run.run["run_id"],
                binding_path=run.evidence, kind="initial", phase=phase,
                work={"objective": "Deliver the complete approved fixture", "acceptance_criteria": ["All fixture outputs exist"],
                      "remaining_work": [{"checkpoint": "delivery", "action": "Finish approved outputs"}] if remaining else [],
                      "blockers": ["Waiting on user decision"] if phase == "blocked" else []})
        warm(self.launcher, self.base, run.project, runtime)
        return run

    def prepare_task_locks(self):
        # Warming an empty reference store need not create a checkout mailbox.
        directory = self.project / ".moru/agent-mailbox/task-continuation"
        directory.mkdir(parents=True, exist_ok=True)
        (directory.parent / ".mailbox.lock").touch()
        (directory / ".tasks.lock").touch()
        return directory

    def test_stop_only_skips_inactive_history_under_lock(self):
        directory = self.prepare_task_locks()
        lock = directory / ".tasks.lock"
        key = "a" * 32
        path = directory / (key + ".json")
        for runtime in ("claude", "codex"):
            record = {"identity": {"runtime": runtime, "session_id": "synthetic-stop"},
                      "packet": {"message_id": key, "recipient": runtime, "kind": "task"},
                      "binding": {"evidence": "runs/example/preflight.json",
                                  "request": "b" * 64, "capsule": "c" * 64}}
            for status in ("paused", "continued", "completed"):
                path.write_text(json.dumps(dict(record, status=status)))
                before = snapshot(self.base, self.project)
                self.assertEqual((0, b"", b""), result(self.hook(runtime, PATH=str(self.bin))))
                self.assertEqual(before, snapshot(self.base, self.project))
                self.parity(runtime)
            for status in ("armed", "unknown"):
                path.write_text(json.dumps(dict(record, status=status)))
                self.fallback(runtime)
        path.write_text("{")
        self.fallback()
        path.write_text(json.dumps(dict(record, status="paused")))
        budget = directory / ("d" * 64 + ".budget")
        budget.touch()
        self.fallback()
        budget.unlink()
        with lock.open() as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertEqual(127, self.hook(PATH=str(self.bin)).returncode)
        for number in range(64):
            message = f"{number:032x}"
            record["packet"]["message_id"] = message
            (directory / (message + ".json")).write_text(json.dumps(dict(record, status="completed")))
        self.fallback()

    def test_spent_budget_is_idle_only_for_stop_and_reset_by_the_next_prompt(self):
        from agent_execution_capsule_state import atomic_write_json
        from agent_mailbox_task import TaskContinuation
        from native_mailbox_support import invoke as mailbox

        key = "b" * 32
        for runtime in ("claude", "codex"):
            identity = {"runtime": runtime, "session_id": "synthetic-stop"}
            tasks = TaskContinuation(self.project, identity)
            self.prepare_task_locks()
            payload = {"session_id": identity["session_id"], "cwd": str(self.project)}
            mailbox(self.launcher, self.base, self.project, runtime, payload=payload, backend="python")
            atomic_write_json(tasks.budget, {"message_id": key})
            for status in ("continued", "completed"):
                atomic_write_json(tasks.path(key), {"identity": identity, "status": status, "binding": {},
                                  "packet": {"message_id": key, "recipient": runtime, "kind": "task"}})
                before = snapshot(self.base, self.project)
                self.assertEqual((0, b"", b""), result(self.hook(runtime, PATH=str(self.bin))))
                self.assertEqual(before, snapshot(self.base, self.project))
                self.parity(runtime)
            self.assertEqual(127, mailbox(self.launcher, self.base, self.project, runtime,
                                          payload=payload, PATH=str(self.bin)).returncode)
            self.assertTrue(tasks.budget.exists())
            self.assertEqual((0, b"", b""), result(mailbox(self.launcher, self.base, self.project,
                                                          runtime, payload=payload)))
            self.assertFalse(tasks.budget.exists())

    def test_spent_budget_requires_exact_owner_record_and_regular_file(self):
        from agent_mailbox_task import TaskContinuation

        identity = {"runtime": "claude", "session_id": "synthetic-stop"}
        tasks = TaskContinuation(self.project, identity)
        self.prepare_task_locks()
        key = "b" * 32
        record = {"identity": identity, "status": "continued", "binding": {},
                  "packet": {"message_id": key, "recipient": "claude", "kind": "task"}}
        budget = json.dumps({"message_id": key})
        tasks.budget.write_text(budget)
        self.fallback()  # No record yet.
        for change in ({"status": "paused"}, {"status": "armed"},
                       {"identity": dict(identity, session_id="other")}, {"identity": dict(identity, extra=1)}):
            tasks.path(key).write_text(json.dumps({**record, **change}))
            self.assertEqual(127, self.hook(PATH=str(self.bin)).returncode)
        tasks.path(key).write_text(json.dumps(record))
        for invalid in (json.dumps({"message_id": "c" * 32}), json.dumps({"message_id": key, "extra": 1}),
                        json.dumps([key]), " " * 1024 + budget, "{"):
            tasks.budget.write_text(invalid)
            self.assertEqual(127, self.hook(PATH=str(self.bin)).returncode)
        tasks.budget.write_text(budget)
        other = TaskContinuation(self.project, dict(identity, session_id="other")).budget
        tasks.budget.rename(other)
        self.fallback()
        outside = self.base / "budget"
        other.rename(outside)
        tasks.budget.symlink_to(outside)
        self.assertEqual(127, self.hook(PATH=str(self.bin)).returncode)

    def test_claude_runtime_override_cannot_silence_another_mailbox(self):
        for override in ("agy", "codex", "unknown"):
            self.fallback(MORU_STOP_RUNTIME=override, MORU_CLAUDE_STOP_GATE="0")
        self.assertEqual((0, b"", b""), result(self.hook(PATH=str(self.bin), MORU_STOP_RUNTIME=" Claude ")))

    def test_checkout_rejection_skips_git_and_rechecks_after_mailbox_lookup(self):
        wrapper = self.base / "observed-bin"
        wrapper.mkdir()
        git = wrapper / "git"
        peers = self.project / ".git/worktrees"
        peers.mkdir()
        peer = peers / "synthetic"
        # Temporarily omit HEAD so identity needs Git even with a metadata
        # shortcut. Restore it during lookup as a peer checkout appears.
        head = self.project / ".git/HEAD"
        saved = self.base / "fixture-head"
        git.write_text(
            "#!/bin/sh\n"
            f"/bin/mv {shlex.quote(str(saved))} {shlex.quote(str(head))} || exit 1\n"
            f"echo git >> {shlex.quote(str(peer))}\n"
            f"exec {shlex.quote(shutil.which('git'))} \"$@\"\n"
        )
        git.chmod(0o700)
        for runtime in ("claude", "codex"):
            with self.subTest(runtime=runtime):
                peer.unlink(missing_ok=True)
                # Initial check passes, but the locked check must now replay.
                head.rename(saved)
                self.assertEqual(127, self.hook(runtime, PATH=str(wrapper)).returncode)
                self.assertTrue(head.is_file())
                calls = peer.read_text()
                self.assertTrue(calls)
                head.rename(saved)
                self.assertEqual(127, self.hook(runtime, PATH=str(wrapper)).returncode)
                self.assertTrue(saved.exists())
                self.assertEqual(calls, peer.read_text())
                disabled = {"MORU_" + runtime.upper() + "_STOP_GATE": " 0 "}
                self.assertEqual((0, b"", b""), result(self.hook(runtime, PATH=str(wrapper), **disabled)))
                self.assertTrue(head.is_file())
                self.assertGreater(len(peer.read_text()), len(calls))
                self.parity(runtime, **disabled)

    def test_registered_worktrees_prevent_silencing_delivery(self):
        from test_finished_worktree_integration import FinishedWorktreeIntegrationGateTests
        from native_stop_support import seed_stop
        for runtime in ("claude", "codex"):
            case = FinishedWorktreeIntegrationGateTests()
            self.addCleanup(case.doCleanups)
            case.setUp()
            seed_stop(self.launcher, self.base, case.main)
            branch = "tester/refactor/stop-check"
            case.git(case.worktree, "branch", "-m", branch)
            sha = case.finish_the_slice(runtime=runtime)
            case.git(case.main, "merge", "--ff-only", sha)
            payload = {"cwd": str(case.main), "session_id": case.SESSION}
            self.assertEqual(127, self.hook(runtime, case.main, payload=payload, PATH=str(self.bin)).returncode)
            notice = json.loads(self.hook(runtime, case.main, payload=payload).stdout)
            self.assertEqual("block", notice["decision"])
            self.assertIn(sha, notice["reason"])
            self.assertEqual((0, b"", b""), result(self.hook(runtime, case.main, payload=payload)))
            self.assertTrue(case.worktree.is_dir())

    def test_completed_same_session_requires_delivery_lookup(self):
        evidence = self.project / ".moru/preflight.json"
        for runtime in ("claude", "codex"):
            evidence.write_text(json.dumps({"runtime_session": {"runtime": runtime, "session_id": "other"}}))
            self.assertEqual((0, b"", b""), result(self.hook(runtime, PATH=str(self.bin))))
            evidence.write_text(json.dumps({"runtime_session": {"runtime": runtime, "session_id": "synthetic-stop"}}))
            self.fallback(runtime)

    def completed(self, runtime, *, remaining=False):
        from agent_run_registry import transition_run

        run = self.fixture(runtime, remaining=remaining)
        transition_run(run.project, run.evidence, "completed")
        write_continuation_checkpoint(project=run.project, rules=run.project, run_id=run.run["run_id"],
            binding_path=run.evidence, kind="lifecycle", phase="done", finalize_completed=True)
        return run

    def assert_native_stop(self, runtime, project, *peers):
        payload = {"cwd": str(project), "session_id": "bound-session", "hook_event_name": "Stop"}
        roots = [project, *peers]
        before = [snapshot(self.base, path) for path in roots]
        for options in ({"PATH": str(self.bin)}, {"backend": "python"}, {}):
            done = self.hook(runtime, project, payload=payload, **options)
            self.assertEqual((0, b"", b""), result(done))
            self.assertEqual(before, [snapshot(self.base, path) for path in roots])

    def linked_project(self, run):
        from agent_run_registry import register_run, transition_run

        path = run.project.parent / "linked"
        subprocess.run(["git", "-C", str(run.project), "worktree", "add", "-q", "--detach", str(path)],
                       capture_output=True, check=True, timeout=30)
        evidence = path / ".moru/preflight.json"
        register_run(path, evidence, run.route, run.intake)
        transition_run(path, evidence, "completed")
        # Warm only this checkout's mailbox. Both roots share the reference store.
        self.assertEqual((0, b"", b""), result(self.hook(run.session["runtime"], path, backend="python")))
        return path

    def test_finished_and_edited_exact_session_do_not_launch_python(self):
        for runtime in ("claude", "codex"):
            run = self.completed(runtime)
            self.assert_native_stop(runtime, run.project)
            markers(run.project, "bound-session")
            self.assert_native_stop(runtime, run.project)
            (run.project / ".moru/claude-pretool-gate/bound-session.finished").unlink()
            shared = run.project / ".moru/finish.json"
            shared.write_text(json.dumps({"runtime_session": run.session}))
            self.assert_native_stop(runtime, run.project)
            if runtime == "claude":
                shared.write_text(json.dumps({"runtime_session": {"session_id": "other"}}))
                payload = {"cwd": str(run.project), "session_id": "bound-session"}
                self.assertEqual("block", json.loads(self.fallback(runtime, run.project, payload=payload).stdout)["decision"])

    def test_active_peer_is_not_a_local_claim_but_its_lock_still_matters(self):
        for runtime in ("claude", "codex"):
            run = self.fixture(runtime, remaining=False)
            linked = self.linked_project(run)
            self.assert_native_stop(runtime, linked, run.project)
            self.assertEqual("running", run.state())
            payload = {"cwd": str(linked), "session_id": "bound-session"}
            with (run.project / ".moru/.run-registry.json.lock").open() as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.assertEqual(127, self.hook(runtime, linked, PATH=str(self.bin), payload=payload).returncode)
            # Removing this peer from the scan would hide its publication debt.
            backlink = next((run.project / ".git/worktrees").glob("*/gitdir"))
            backlink.write_text("relative/.git\n")
            self.fallback(runtime, linked, payload=payload)

    def test_missing_receipt_does_not_clear_declared_publication(self):
        from agent_run_registry import transition_run

        for runtime in ("claude", "codex"):
            directory = self.base / runtime
            directory.mkdir()
            run = Run(str(directory), runtime, packet=True, writable=True, command="commit",
                      effect="git_write", authority="envelope")
            warm(self.launcher, self.base, run.project, runtime)
            write_continuation_checkpoint(project=run.project, rules=run.project, run_id=run.run["run_id"],
                binding_path=run.evidence, kind="initial", phase="acting",
                work={"objective": "Commit synthetic changes", "remaining_work": [
                    {"checkpoint": "publication.commit", "action": "Commit reviewed changes"}]})
            transition_run(run.project, run.evidence, "completed")
            write_continuation_checkpoint(project=run.project, rules=run.project, run_id=run.run["run_id"],
                binding_path=run.evidence, kind="lifecycle", phase="done", finalize_completed=True)
            payload = {"cwd": str(run.project), "session_id": "bound-session"}
            done = self.fallback(runtime, run.project, payload=payload)
            self.assertIn("publication.commit", json.loads(done.stdout)["reason"])

    def test_peer_and_local_publication_debt_replay_before_any_output(self):
        import hashlib

        for runtime in ("claude", "codex"):
            run = self.completed(runtime)
            linked = self.linked_project(run)
            self.assert_native_stop(runtime, run.project, linked)
            self.assert_native_stop(runtime, linked, run.project)
            receipt = run.evidence.with_name("pending-publication.json")
            receipt.write_text(json.dumps({"schema_version": 1, "run_id": run.run["run_id"],
                "evidence_sha256": hashlib.sha256(run.evidence.read_bytes()).hexdigest(), "base_head": "a"*40,
                "items": [{"checkpoint": "publication.push", "state": "pending"}]}))
            for root in (linked, run.project):
                payload = {"cwd": str(root), "session_id": "bound-session"}
                before = snapshot(self.base, run.project)
                done = self.fallback(runtime, root, payload=payload)
                self.assertIn("publication.push", json.loads(done.stdout)["reason"])
                self.assertEqual(before, snapshot(self.base, run.project))

    def test_approval_incomplete_delivery_and_uncertain_state_replay(self):
        for runtime in ("claude", "codex"):
            run = self.completed(runtime)
            payload = {"cwd": str(run.project), "session_id": "bound-session"}
            for key in ("approval_pending", "waiting_for_approval"):
                self.fallback(runtime, run.project, payload={**payload, key: True})
            self.fallback(runtime, run.project, payload=dict(payload, stop_reason="approval_pending"))
            self.fallback(runtime, run.project, payload=payload, MORU_SUB_RUN_EVIDENCE="synthetic")
            review = self.base / "state/codex-operator-review"
            review.mkdir()
            record = review / "pending.json"
            record.write_text(json.dumps({"session_id": "bound-session", "status": "pending", "expires_at": 4102444800}))
            self.fallback(runtime, run.project, payload=payload)
            record.write_text(json.dumps({"session_id": "bound-session", "status": "consumed"}))
            self.assert_native_stop(runtime, run.project)
            record.write_text(json.dumps({"session_id": "other", "status": "pending", "expires_at": 4102444800}))
            self.assert_native_stop(runtime, run.project)
            record.unlink()
            review.rmdir()
            packet = run.evidence.with_name("continuation.json")
            packet.chmod(0o644)
            self.fallback(runtime, run.project, payload=payload)
            packet.chmod(0o600)
            original = json.loads(packet.read_bytes())
            for content in ("{", json.dumps(dict(original, run_id="a"*32)), json.dumps(dict(original, phase="blocked"))):
                packet.write_text(content)
                self.fallback(runtime, run.project, payload=payload)
            unfinished = self.completed(runtime, remaining=True)
            self.fallback(runtime, unfinished.project, payload=dict(payload, cwd=str(unfinished.project)))

    def test_empty_mailbox_still_observes_claude_leader_quota(self):
        import time
        from native_mailbox_support import invoke as mailbox
        hq = self.project / ".moru/hq"
        hq.mkdir(parents=True, exist_ok=True)
        owner = {"schema": 1, "kind": "leader", "state": "running",
                 "sessionId": "desktop", "runtime": "claude"}
        (hq / "owner.json").write_text(json.dumps(owner))
        marker = hq / "leader-limit.json"
        child = self.project / "child"
        child.mkdir()
        reset = int(time.time()) + 3600
        payload = {"cwd": str(child), "session_id": "synthetic-stop", "error": "rate_limit",
                   "quotaLimits": {"resetsAt": reset}, "hook_event_name": "StopFailure"}
        env = {"MORU_SESSION_ID": "desktop", "payload": payload}
        self.assertEqual(127, self.hook(PATH=str(self.bin), **env).returncode)
        self.assertFalse(marker.exists())
        self.assertEqual(0, self.hook(**env).returncode)
        self.assertEqual(reset * 1000, json.loads(marker.read_text())["resumeAt"])
        marker.unlink()
        self.assertEqual(0, mailbox(self.launcher, self.base, self.project, action="ack", **env).returncode)
        self.assertEqual(reset * 1000, json.loads(marker.read_text())["resumeAt"])

    def test_targeted_stop_checks_run_bound_inboxes(self):
        from native_mailbox_support import enqueue_run_message
        for runtime in ("claude", "codex"):
            packet = enqueue_run_message(self.project, runtime, target="synthetic-stop")
            self.assertEqual(127, self.hook(runtime, MORU_SESSION_ID="synthetic-stop",
                                           PATH=str(self.bin)).returncode)
            done = self.hook(runtime, MORU_SESSION_ID="synthetic-stop")
            self.assertIn(packet["message_id"].encode(), done.stdout)

    def test_targeted_stop_checks_workspace_siblings(self):
        from native_mailbox_support import reference
        sibling = self.base / "sibling"
        sibling.mkdir()
        registry = self.base / "home/.moru/projects.json"
        registry.write_text(json.dumps({"workspace_groups": [{"id": "team", "members": [
            {"root": str(self.project)}, {"root": str(sibling)}]}]}))
        for runtime in ("claude", "codex"):
            packet = reference(self.base, sibling).enqueue(
                sender="grok", recipient=runtime, kind="task", body="Targeted sibling",
                ttl_seconds=3600, moru_session_id="synthetic-stop")
            self.assertEqual(127, self.hook(runtime, MORU_SESSION_ID="synthetic-stop",
                                           PATH=str(self.bin)).returncode)
            done = self.hook(runtime, MORU_SESSION_ID="synthetic-stop")
            self.assertIn(packet["message_id"].encode(), done.stdout)

    def test_targeted_stop_stays_native_outside_registered_groups(self):
        other = self.base / "other"
        other.mkdir()
        registry = self.base / "home/.moru/projects.json"
        registry.write_text(json.dumps({"workspace_groups": [{"id": "team", "members": [{"root": str(other)}]}]}))
        for runtime in ("claude", "codex"):
            self.assertEqual((0, b"", b""), result(self.hook(
                runtime, MORU_SESSION_ID="synthetic-stop", PATH=str(self.bin))))
            self.parity(runtime, MORU_SESSION_ID="synthetic-stop")

    def test_direct_stop_failure_replays_to_reopen_sibling_without_leader(self):
        from agent_mailbox_delivery import SessionDelivery
        sibling = self.base / "sibling"
        sibling.mkdir()
        registry = self.base / "home/.moru/projects.json"
        registry.write_text(json.dumps({"workspace_groups": {"team": {
            "members": [{"root": str(self.project)}, {"root": str(sibling)}]}}}))
        store = reference(self.base, sibling)
        packet = store.enqueue(sender="codex", recipient="claude", kind="task",
                               body="Unread prompt", ttl_seconds=3600)
        delivery = SessionDelivery(sibling, "claude", "synthetic-stop")
        self.assertEqual([packet["message_id"]], [p["message_id"] for p in delivery.claim()])
        delivery.mark_delivered([packet["message_id"]])
        lease = store.lease_dir("claude") / (packet["message_id"] + ".json")
        failure = {"cwd": str(self.project), "session_id": "synthetic-stop",
                   "hook_event_name": "StopFailure", "error": "rate_limit"}
        for enabled in ("0", "1"):
            self.assertEqual(127, self.hook(payload=failure, PATH=str(self.bin),
                                           MORU_CLAUDE_STOP_GATE=enabled).returncode)
            self.assertEqual("delivered", json.loads(lease.read_text())["state"])
        self.parity(payload=failure, MORU_CLAUDE_STOP_GATE="0")
        self.assertEqual("claimed", json.loads(lease.read_text())["state"])
        self.assertEqual(0, store.status("claude")["acked"])

    def test_no_work_and_terminal_history_are_native_for_both_runtimes(self):
        for runtime in ("claude", "codex"):
            self.assertEqual((0, b"", b""), result(self.hook(runtime, PATH=str(self.bin))))
            self.parity(runtime)
        (self.project / ".moru/run-registry.json").unlink()
        for runtime in ("claude", "codex"):
            self.assertEqual((0, b"", b""), result(self.hook(runtime, PATH=str(self.bin))))
            self.parity(runtime)

    def test_settled_and_previously_reported_legacy_edits_are_native(self):
        markers(self.project)
        self.assertEqual((0, b"", b""), result(self.hook(PATH=str(self.bin))))
        self.parity()
        directory = self.project / ".moru/claude-pretool-gate"
        (directory / "synthetic-stop.finished").rename(directory / "synthetic-stop.settled")
        self.assertEqual((0, b"", b""), result(self.hook(PATH=str(self.bin))))
        (directory / "synthetic-stop.settled").rename(directory / "synthetic-stop.stop-blocked")
        self.assertEqual((0, b"", b""), result(self.hook(PATH=str(self.bin))))

    def test_unreported_or_newer_edits_keep_legacy_block_and_marker(self):
        markers(self.project, closed=False)
        done = self.fallback()
        self.assertEqual("block", json.loads(done.stdout)["decision"])
        directory = self.project / ".moru/claude-pretool-gate"
        self.assertTrue((directory / "synthetic-stop.stop-blocked").exists())
        markers(self.project)
        (directory / "synthetic-stop.stop-blocked").unlink()
        os.utime(directory / "synthetic-stop.edited", ns=(300000000000, 300000000000))
        self.assertEqual("block", json.loads(self.fallback().stdout)["decision"])

    def test_only_exact_repeated_claude_stop_skips_unreported_legacy_edits(self):
        markers(self.project, closed=False)
        base = {"cwd": str(self.project), "session_id": "synthetic-stop"}
        repeat = dict(base, hook_event_name="Stop", stop_hook_active=True)
        before = snapshot(self.base, self.project)
        self.assertEqual((0, b"", b""), result(self.hook(payload=repeat, PATH=str(self.bin))))
        self.assertEqual(before, snapshot(self.base, self.project))
        self.parity(payload=repeat)
        for payload in (dict(base, stop_hook_active=True), dict(repeat, hook_event_name="StopFailure"),
                        dict(repeat, hook_event_name="stop"), dict(repeat, stop_hook_active=1),
                        dict(repeat, stop_hook_active="true")):
            with self.subTest(payload=payload):
                self.assertEqual(127, self.hook(payload=payload, PATH=str(self.bin)).returncode)
        self.assertEqual(127, self.hook(payload=repeat, MORU_STOP_RUNTIME="codex", PATH=str(self.bin)).returncode)
        blocked = self.project / ".moru/claude-pretool-gate/synthetic-stop.stop-blocked"
        self.assertFalse(blocked.exists())
        done = self.fallback(payload=dict(repeat, stop_hook_active=False))
        self.assertEqual("block", json.loads(done.stdout)["decision"])
        self.assertTrue(blocked.is_file())

    def test_repeat_stop_still_checks_markers_delivery_and_acknowledgement(self):
        from agent_mailbox_delivery import SessionDelivery

        markers(self.project, closed=False)
        payload = {"cwd": str(self.project), "session_id": "synthetic-stop",
                   "hook_event_name": "Stop", "stop_hook_active": True}
        linked = self.project / ".moru/claude-pretool-gate/synthetic-stop.finished"
        linked.symlink_to(self.base / "absent")
        self.assertEqual(127, self.hook(payload=payload, PATH=str(self.bin)).returncode)
        linked.unlink()
        evidence = self.project / ".moru/preflight.json"
        evidence.write_text(json.dumps({"runtime_session": {"runtime": "claude", "session_id": "synthetic-stop"}}))
        self.assertEqual(127, self.hook(payload=payload, PATH=str(self.bin)).returncode)
        evidence.unlink()
        self.assertEqual(0, self.hook(payload=payload, PATH=str(self.bin)).returncode)
        store = reference(self.base, self.project)
        packet = store.enqueue(sender="codex", recipient="claude", kind="task", body="Shown task", ttl_seconds=3600)
        delivery = SessionDelivery(self.project, "claude", "synthetic-stop")
        delivery.claim()
        delivery.mark_delivered([packet["message_id"]])
        self.fallback(payload=payload)
        self.assertTrue((store.root / "acked/claude" / (packet["message_id"] + ".json")).is_file())

    def test_repeat_stop_acknowledges_delivered_reference_under_payload_casing(self):
        from agent_mailbox_delivery import SessionDelivery

        alias = self.project.with_name(self.project.name.swapcase())
        if not alias.is_dir() or not alias.samefile(self.project):
            self.skipTest("filesystem is case sensitive")
        markers(self.project, closed=False)
        payload = {"cwd": str(alias), "session_id": "synthetic-stop",
                   "hook_event_name": "Stop", "stop_hook_active": True}
        store = reference(self.base, alias)
        self.assertNotEqual(reference(self.base, self.project).root, store.root)
        self.assertEqual(0, self.hook(payload=payload, PATH=str(self.bin)).returncode)
        packet = store.enqueue(sender="codex", recipient="claude", kind="task",
                               body="Shown using the supplied spelling", ttl_seconds=3600)
        delivery = SessionDelivery(alias, "claude", "synthetic-stop")
        delivery.claim()
        delivery.mark_delivered([packet["message_id"]])
        self.fallback(payload=payload)
        self.assertTrue((store.root / "acked/claude" / (packet["message_id"] + ".json")).is_file())

    def test_active_remaining_work_keeps_current_continuation_for_both_runtimes(self):
        for runtime in ("claude", "codex"):
            run = self.fixture(runtime)
            done = self.fallback(runtime, run.project,
                payload={"cwd": str(run.project), "session_id": "bound-session"})
            self.assertEqual("block", json.loads(done.stdout)["decision"])
            self.assertEqual("running", run.state())
            self.assertFalse(list((run.project / ".moru").rglob("finish.json")))

    def test_approval_stop_flags_and_global_blockers_preserve_interruption(self):
        for runtime in ("claude", "codex"):
            for flags in ({"approval_pending": True}, {"user_interrupted": True},
                          {"stop_hook_active": True}, {"stop_hook_active": True, "hook_event_name": "Stop"},
                          {"stop_reason": "cancelled"}):
                run = self.fixture(runtime)
                done = self.fallback(runtime, run.project,
                    payload={"cwd": str(run.project), "session_id": "bound-session", **flags})
                self.assertEqual((0, b"", b""), result(done))
                self.assertNotEqual("completed", run.state())
            run = self.fixture(runtime, phase="blocked")
            done = self.fallback(runtime, run.project,
                payload={"cwd": str(run.project), "session_id": "bound-session"})
            self.assertEqual((0, b"", b""), result(done))

    def test_active_v2_boundary_and_legacy_closeout_never_become_native_noops(self):
        for runtime in ("claude", "codex"):
            run = self.fixture(runtime, remaining=False)
            self.parity(runtime, run.project, payload={"cwd": str(run.project), "session_id": "bound-session"})
            self.assertEqual("interrupted", run.state())
            run = self.fixture(runtime, version=1)
            markers(run.project, "bound-session", closed=False)
            done = self.fallback(runtime, run.project, payload={"cwd": str(run.project), "session_id": "bound-session"})
            self.assertEqual("block", json.loads(done.stdout)["decision"])

    def test_mailbox_ack_still_commits_shown_messages_even_with_gate_disabled(self):
        from agent_mailbox_delivery import SessionDelivery
        for runtime in ("claude", "codex"):
            store = reference(self.base, self.project)
            packet = store.enqueue(sender="codex", recipient=runtime, kind="task", body="Synthetic shown reference.", ttl_seconds=3600)
            delivery = SessionDelivery(self.project, runtime, "synthetic-stop")
            delivery.claim()
            delivery.mark_delivered([packet["message_id"]])
            self.fallback(runtime, **{"MORU_" + runtime.upper() + "_STOP_GATE": "0"})
            self.assertTrue((store.root / "acked" / runtime / (packet["message_id"] + ".json")).is_file())

    def test_unknown_registry_shapes_and_states_select_python(self):
        path = self.project / ".moru/run-registry.json"
        for content in ("{broken", "[]", '{"schema_version":2,"runs":[]}',
                        *[json.dumps({"schema_version":1,"runs":[{"state": state}]})
                          for state in ("running", "paused", "resuming", "claiming", "blocked", "interrupted", "reconcile_required", "unknown")]):
            path.write_text(content)
            for runtime in ("claude", "codex"): self.fallback(runtime)

    def test_registered_other_project_edits_are_not_silenced(self):
        other = self.base / "other"
        other.mkdir()
        (other / ".moru").mkdir()
        markers(other, closed=False)
        (other / ".moru/claude-pretool-gate/synthetic-stop.edited").touch()
        index = self.base / "state/claude-session-projects/synthetic-stop"
        index.parent.mkdir(parents=True)
        index.write_text(str(other) + "\n")
        self.assertEqual("block", json.loads(self.fallback(project=other,
            payload={"cwd": str(self.project), "session_id": "synthetic-stop"}).stdout)["decision"])

    def test_missing_busy_and_symlinked_locks_require_compatibility(self):
        path = self.project / ".moru/.state.lock.lock"
        path.unlink()
        self.fallback()
        outside = self.base / "lock"
        path.replace(outside)
        path.symlink_to(outside)
        self.fallback()
        path.unlink()
        outside.replace(path)
        with path.open("rb") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            self.assertEqual(127, self.hook(PATH=str(self.bin)).returncode)

    def test_unknown_arguments_payloads_and_python_environment_replay(self):
        self.fallback(extra=("--compat-control",))
        self.fallback(PYTHONPATH="synthetic")
        for payload in (b"{broken", b"[]", {}, {"cwd": str(self.project), "session_id": "id/unsafe"}):
            for runtime in ("claude", "codex"): self.fallback(runtime, payload=payload)
