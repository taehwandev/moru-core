"""Non-read Bash replay, activity and live authority under both hook profiles."""
import fcntl
import json
import os
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

import test_native_pretool_edits as edits
from native_pretool_support import environment
from native_session_profiles import profile
from test_native_pretool_active_bash import COMMAND, bash
from test_claude_pretool_gate import _decide, _decision_of, gate
from agent_state_lock import project_state_lock, state_lock
from agent_state_read import evidence_binding_key
from support.native_probe_transport import callback_scope
import claude_hq_lead_command as hq
import claude_pretool_publication as publication


def checkout(case, runtime, state="active"):
    g = edits.NativePretoolEdits()
    case.addCleanup(g.doCleanups)
    g.setUp()
    g.alias = runtime + "-pretool-gate"
    g.words = g.state / "absent"
    g.required(require_linked_worktree=state == "linked")
    if state == "linked":
        marker = g.project / ".git"
        common = g.base / "common"
        marker.rename(common)
        git = common / "worktrees/topic"
        git.mkdir(parents=True)
        marker.write_text(f"gitdir: {git}\n")
        (git / "commondir").write_text("../..\n")
        (git / "gitdir").write_text(f"{marker}\n")
        (git / "HEAD").write_text("ref: refs/heads/topic/probe\n")
    if state != "none":
        g.admit(runtime)
    script = g.project / "scripts/report.py"
    script.parent.mkdir()
    script.write_text("raise AssertionError('never run')\n")
    flags = profile(runtime + "-hook-app", g.project, edits.SESSION)
    flags.update(MORU_AUTO_WORK_START="0", MORU_HOOK_SOFT_FAIL="0", MORU_PRETOOL_RUNTIME=runtime)
    return g, flags


class NonreadBash(unittest.TestCase):
    def test_bootstrap_without_run_creates_only_registry_locks(self):
        for runtime in edits.RUNTIMES:
            with self.subTest(runtime=runtime):
                g, flags = checkout(self, runtime, "none")
                # A primary checkout that requires a linked worktree can
                # bootstrap it silently. An isolated one may emit approval.
                g.required(require_linked_worktree=True)
                event = bash(g, "git worktree add ../task origin/develop")
                g.check_path(event, **flags)
                before = g.snapshot()
                self.assertEqual(edits.SILENT, g.call(event, backend="python", **flags))
                expected = g.snapshot()
                for name in (".state.lock.lock", ".run-registry.json.lock"):
                    lock = g.state / name
                    self.assertEqual(b"", lock.read_bytes())
                    lock.rename(g.base / name)
                self.assertEqual(before, g.snapshot())
                self.assertEqual(edits.SILENT, g.call(event, **flags))
                self.assertEqual(expected, g.snapshot())
                g.check_path(bash(g, "git worktree remove ../task"), **flags)
                g.required()
                g.parity(event, warning=b"ordinary Git" if runtime == "claude" else None, **flags)

    def test_bound_calls_and_one_fact_siblings(self):
        for runtime in edits.RUNTIMES:
            for state in ("active", "linked"):
                with self.subTest(runtime=runtime, state=state):
                    g, flags = checkout(self, runtime, state)
                    event = bash(g, COMMAND + " --verbose")
                    before = g.snapshot()
                    self.assertEqual(edits.SILENT, g.call(event, backend="python", **flags))
                    expected = g.snapshot()
                    self.assertEqual(b"", g.edited.read_bytes())
                    self.assertEqual(str(g.project) + "\n", g.index.read_text())
                    self.assertFalse(g.budget.exists())
                    for marker in (g.edited, g.index):
                        marker.parent.rename(g.base / marker.parent.name)
                    self.assertEqual(before, g.snapshot())
                    g.calls.write_bytes(b"")
                    self.assertEqual(edits.SILENT, g.call(event, PATH=str(g.base), **flags))
                    self.assertEqual(b"", g.calls.read_bytes())
                    self.assertEqual(expected, g.snapshot())
                    g.effects(bash(g), **flags)
                    for name in (".state.lock.lock", ".run-registry.json.lock"):
                        with (g.state / name).open() as handle:
                            fcntl.flock(handle, fcntl.LOCK_EX)
                            g.check_path(bash(g), **flags)
                    g.required(require_linked_worktree=state == "linked",
                               publication_commands=[{"argv_prefix": COMMAND.split(), "publishes": True}])
                    g.parity(bash(g), deny=True, **flags)

    def test_interrupted_activity_can_resume_without_losing_a_peer_project(self):
        for runtime in edits.RUNTIMES:
            with self.subTest(runtime=runtime):
                g, flags = checkout(self, runtime, "linked")
                event = bash(g, COMMAND + " --메모")
                # Interrupt the reference between its two best-effort writes.
                original = type(g.index).open
                attempts = []

                def interrupt(path, mode="r", *args, **kwargs):
                    if path == g.index and mode == "a":
                        attempts.append(g.edited.read_bytes())
                        raise InterruptedError
                    return original(path, mode, *args, **kwargs)

                with callback_scope(), patch.dict(os.environ, {**environment(g.base), **flags}, clear=True), \
                        patch.object(type(g.index), "open", interrupt):
                    self.assertEqual((0, ""), _decide(event))
                self.assertEqual([b""], attempts)
                self.assertFalse(g.index.exists())
                peer = "/동료/프로젝트\n"
                g.index.parent.mkdir(parents=True, exist_ok=True)
                g.index.write_text(peer)
                g.effects(event, **flags)
                self.assertEqual(peer + str(g.project) + "\n", g.index.read_text())
                # A torn UTF-8 sequence must reach Python before another write.
                g.index.write_bytes(peer.encode()[:-2])
                g.check_path(bash(g), **flags)

    def test_missing_run_and_opaque_or_unsafe_siblings(self):
        for runtime in edits.RUNTIMES:
            with self.subTest(runtime=runtime):
                g, flags = checkout(self, runtime, "none")
                g.check_path(bash(g), **flags)
                g.parity(bash(g), deny=runtime == "codex",
                         warning=b"Moru policy note" if runtime == "claude" else None, **flags)
                self.assertFalse(g.edited.exists() or g.index.exists())
                g.admit(runtime)
                for tail in (" && git push", " && git tag local", " && rm old", " && cd ..",
                             " && git config core.hooksPath hooks", " && git credential approve",
                             " && cargo build", " $(git push)", " '"):
                    g.check_path(bash(g, COMMAND + tail), **flags)


class NonreadRegistry(unittest.TestCase):
    def test_peer_change_after_workflow_check(self):
        for runtime in edits.RUNTIMES:
            for revoke in (False, True):
                with self.subTest(runtime=runtime, revoke=revoke):
                    g, flags = checkout(self, runtime)
                    other = g.evidence.parent.parent / ("b" * 32) / "preflight.json"
                    edits.write(other, dict(g.data, agent_run_id=other.parent.name,
                                            runtime_session={"runtime": runtime, "session_id": "peer"}))
                    registry = json.loads(g.registry.read_bytes())
                    registry["runs"].append(dict(registry["runs"][0], run_id=other.parent.name,
                                                 evidence_key=evidence_binding_key(g.project, other)))
                    edits.write(g.registry, registry)
                    ready, release = Event(), Event()
                    jobs = []
                    original, flock = gate.workflow_entry_allows, fcntl.flock

                    def peer():
                        with project_state_lock(g.project), state_lock(g.registry):
                            ready.set()
                            if not release.wait(5):
                                raise TimeoutError("gate never waited on the held lock")
                            registry["runs"][0 if revoke else 1]["state"] = "cancelled"
                            edits.write(g.registry, registry)

                    def enter(*args, **kwargs):
                        allowed = original(*args, **kwargs)
                        jobs.append(pool.submit(peer))
                        self.assertTrue(ready.wait(5))
                        return allowed

                    def observe(fd, operation):
                        if ready.is_set() and operation == fcntl.LOCK_EX:
                            release.set()
                        return flock(fd, operation)

                    # A Python callback owns registry reads in process. A
                    # unittest main would otherwise delegate the lock to a child.
                    with callback_scope(), patch.dict(os.environ, {**environment(g.base), **flags}, clear=True), \
                            ThreadPoolExecutor(1) as pool, patch.object(gate, "workflow_entry_allows", enter), \
                            patch.object(fcntl, "flock", observe):
                        status, output = _decide(bash(g, COMMAND + " --verbose"))
                        jobs[0].result()
                    self.assertTrue(release.is_set())
                    self.assertEqual(0, status)
                    self.assertEqual("deny" if revoke else "allow", _decision_of(output))
                    self.assertEqual((not revoke, not revoke), (g.edited.exists(), g.index.exists()))


class NonreadScope(unittest.TestCase):
    def test_markers_and_host_exclusions_are_live(self):
        g, flags = checkout(self, "claude")
        with patch.dict(os.environ, {**environment(g.base), **flags}, clear=True):
            child = g.project / "src"
            with patch.object(gate, "marks_moru_project", wraps=gate.marks_moru_project) as markers:
                self.assertFalse(gate.opts_in(child))
                markers.assert_not_called()
            (child / "CODEX.md").write_text("moru")
            self.assertTrue(gate.opts_in(child))
            original = os.lstat

            def uncertain(path, *args, **kwargs):
                if path == child / ".moru":
                    raise PermissionError
                return original(path, *args, **kwargs)

            with patch.object(os, "lstat", uncertain):
                self.assertTrue(gate.opts_in(child))
            config = g.base / "home/.codex"
            edits.write(config / gate.WORKTREE_POLICY_PATH, g.policy_data)
            self.assertFalse(gate.opts_in(config))
            (config / ".git").touch()
            self.assertTrue(gate.opts_in(config))

    def test_missing_discovery_reader_does_not_authorize_another_checkout(self):
        g, flags = checkout(self, "codex")
        with patch.dict(os.environ, {**environment(g.base), **flags}, clear=True), \
                patch.dict(sys.modules, {"agent_project_search": None}), \
                patch.object(hq, "leader_project", return_value=g.project):
            self.assertEqual(g.project, hq._leader_root(str(g.project), g.project))
            self.assertIsNone(hq._leader_root(str(g.project), g.base))

    def test_one_scratch_check_and_live_git_hazards(self):
        g, flags = checkout(self, "codex", "linked")
        with callback_scope(), patch.dict(os.environ, {**environment(g.base), **flags}, clear=True), \
                patch.object(gate, "throwaway_checkout", wraps=gate.throwaway_checkout) as scratch, \
                patch.object(gate, "worktree_policy_satisfied", wraps=gate.worktree_policy_satisfied) as policy:
            self.assertEqual((0, ""), _decide(bash(g, COMMAND + " --verbose")))
            self.assertEqual(1, scratch.call_count)
            self.assertEqual(1, policy.call_count)
            policy.reset_mock()
            _decide(bash(g, "/usr/bin/git config core.hooksPath hooks"))
            self.assertEqual(2, policy.call_count)

    def test_plain_publication_skips_only_substitution_scan(self):
        with patch.object(publication, "read_substitutions", wraps=publication.read_substitutions) as scan:
            self.assertEqual("publishes", publication.publication_hold("echo ok && git push"))
            scan.assert_not_called()
            self.assertEqual("publishes", publication.publication_hold("echo $(git push)"))
            scan.assert_called_once()
            self.assertTrue(publication.open_run_publication_hold("echo `git push`"))
