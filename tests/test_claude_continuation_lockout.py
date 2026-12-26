"""The continuation adapter must never leave a session unable to edit.

Every case here failed as a hard denial of every subsequent edit before the
fix. They are grouped because they share one rule rather than one code path:
blocking a mutation is how the protocol stops a tool from running against a
checkpoint that would misdescribe it, so it is justified only when such a
checkpoint exists. A setup condition, a missing module, or a tool that never
ran produce no checkpoint to be wrong, and denying there costs the user the
editor they would need to fix it.

The suite's own history is the reason these run against a real `git init`
checkout driven through the real gate: the existing continuation tests use
non-git workspaces or hand-write `.gitignore` themselves, so all of them stayed
green while a fresh repository denied every edit.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _moru_test_support import ROOT, TemplateRepository, fake_vibeguard_environment

import claude_pretool_gate as gate
from agent_route_state import request_fingerprint
from support.global_state import STATE_HOME_ENV, UNDER_TEST_ENV

SESSION_ID = "lockout-session"

# The gate records every project it clears in the session-project index under
# the global state home. Without an override these cases appended temporary
# project paths to the developer's own index on every run -- this session id's
# file there had grown past 280 KB of directories that no longer exist.
_FIXTURE = contextlib.ExitStack()


def _build_fresh_repository(project: Path) -> None:
    (project / "module.py").write_text("value = 1\n", encoding="utf-8")
    for command in (
        ["git", "init", "-q"],
        ["git", "add", "-A"],
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t",
         "commit", "-q", "-m", "init"],
    ):
        subprocess.run(command, cwd=project, check=True)


_FRESH_REPOSITORY = TemplateRepository(_build_fresh_repository)


def setUpModule() -> None:
    home = _FIXTURE.enter_context(tempfile.TemporaryDirectory())
    # The real start subprocess and the in-process gate must agree on both
    # runtime and session, even when the test runner is a different agent.
    _FIXTURE.enter_context(patch.dict(os.environ, {
        "PATH": os.environ["PATH"],
        "HOME": home,
        STATE_HOME_ENV: str(Path(home) / ".moru"),
        UNDER_TEST_ENV: "1",
        "MORU_AI_TOOL": "claude",
        "CLAUDE_CODE_SESSION_ID": SESSION_ID,
    }, clear=True))
    _FIXTURE.enter_context(fake_vibeguard_environment())


def tearDownModule() -> None:
    _FRESH_REPOSITORY.cleanup()
    _FIXTURE.close()


def _decide(payload: dict) -> tuple[bool, str]:
    """Run the gate and report (allowed, reason). Silence is an allow."""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        gate.decide(payload)
    raw = buffer.getvalue().strip()
    if not raw:
        return True, ""
    decision = json.loads(raw)["hookSpecificOutput"]
    # Both legacy asks and deterministic refusals stop the tool.  The gate's
    # contract now uses only the latter so ordinary work never becomes a stream
    # of operator prompts.
    allowed = decision.get("permissionDecision") not in ("ask", "deny")
    return allowed, decision.get("permissionDecisionReason", "")


class ContinuationLockoutTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.project = Path(self._temp.name).resolve()
        self.target = self.project / "module.py"
        _FRESH_REPOSITORY.copy_to(self.project)
        # The fixture is a governed main checkout; the lockout is the subject
        # here, not the default isolation boundary it would otherwise meet.
        override = patch.dict(os.environ, {"MORU_ALLOW_MAIN_CHECKOUT_EDIT": "1"})
        override.start()
        self.addCleanup(override.stop)

        request = "clear-exact: fix one named parser bug in module.py; blockers resolved"
        envelope = {
            "schema_version": 1,
            "request_fingerprint": request_fingerprint({"request": request}),
            "runtime_session_id": SESSION_ID,
            "mode": "work",
            "intent": "repair",
            "target_summary": "the named parser bug in module.py",
            "requested_effects": ["local_write"],
            "ambiguity": "resolved",
        }
        started = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "agent-hook.py"), "start",
             "--project", str(self.project), "--rules", str(ROOT),
             "--command", "bugfix", "--request", request,
             "--intent-envelope", json.dumps(envelope),
             "--runtime-session-id", SESSION_ID],
            capture_output=True, text=True,
        )
        self.assertEqual(0, started.returncode, started.stdout + started.stderr)

    def _payload(self, *, tool: str = "Edit", key: str = "file_path") -> dict:
        return {
            "session_id": SESSION_ID,
            "cwd": str(self.project),
            "tool_name": tool,
            "tool_input": {key: str(self.target)},
        }

    def test_start_makes_the_state_directory_local_only(self) -> None:
        # The storage layer proves local-only status by asking Git. Nothing used
        # to create this file, so `check-ignore` answered "no" in every checkout
        # that had not been set up by hand.
        ignore = self.project / ".moru" / ".gitignore"
        self.assertTrue(ignore.is_file(), "start must establish the ignore rule")
        probe = subprocess.run(
            ["git", "check-ignore", "-q", str(self.project / ".moru" / "runs")],
            cwd=self.project, check=False,
        )
        self.assertEqual(0, probe.returncode, "the state root must be ignored")

    def test_fresh_repository_allows_the_first_edit(self) -> None:
        allowed, reason = _decide(self._payload())
        self.assertTrue(allowed, reason)

    def test_the_same_id_in_another_runtime_cannot_reuse_the_start(self) -> None:
        self.assertEqual(self._run_evidence_dir() / "preflight.json", gate.session_evidence(self.project, SESSION_ID))
        with patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": "codex"}):
            self.assertIsNone(gate.session_evidence(self.project, SESSION_ID))

    def test_existing_ignore_rules_are_not_replaced(self) -> None:
        # A project that already declared rules for this directory -- tracking a
        # skills subtree, as this repository does -- must keep them.
        ignore = self.project / ".moru" / ".gitignore"
        ignore.write_text("/*\n!/keep-me\n", encoding="utf-8")
        subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "agent-hook.py"), "gate",
             "--project", str(self.project), "--rules", str(ROOT),
             "--gate-name", "reproduce", "--gate-evidence", "reproduced"],
            capture_output=True, text=True, check=False,
        )
        self.assertIn("!/keep-me", ignore.read_text(encoding="utf-8"))

    def test_state_the_packet_cannot_be_stored_in_still_allows_editing(self) -> None:
        # `start` leaves an existing ignore file alone, so a project whose own
        # rules do not cover the run directory keeps a state root the packet
        # cannot legally be written to. Storage that cannot exist is not a
        # mutation running against a wrong checkpoint; there is no checkpoint.
        ignore = self.project / ".moru" / ".gitignore"
        ignore.write_text("/vibeguard-cache.json\n", encoding="utf-8")
        probe = subprocess.run(
            ["git", "check-ignore", "-q", str(self.project / ".moru" / "runs")],
            cwd=self.project, check=False,
        )
        self.assertNotEqual(0, probe.returncode, "fixture must leave runs unignored")
        allowed, reason = _decide(self._payload())
        self.assertTrue(allowed, reason)

    def test_a_tool_that_never_ran_does_not_lock_out_later_edits(self) -> None:
        # A declined permission prompt leaves the pre-mutation checkpoint open,
        # because only PostToolUse clears it. Refusing forever on that basis
        # made one declined prompt end the session's ability to edit.
        allowed, reason = _decide(self._payload())
        self.assertTrue(allowed, reason)
        allowed, reason = _decide(self._payload())
        self.assertTrue(allowed, f"an unwritten pending must be superseded: {reason}")

    def test_a_moved_rules_checkout_does_not_lock_out_later_edits(self) -> None:
        # Observed: the operator edited the shared rules checkout after an edit
        # was refused, and every later edit then failed mutation_already_pending.
        # The pending names project paths; the rules moving is not proof it ran.
        from agent_continuation_checkpoint import _nothing_written_since

        pending = {"project": {"sha": "p1"}, "rules": {"sha": "r1"}}
        self.assertTrue(
            _nothing_written_since(pending, {"project": {"sha": "p1"}, "rules": {"sha": "r2"}})
        )
        self.assertFalse(
            _nothing_written_since(pending, {"project": {"sha": "p2"}, "rules": {"sha": "r1"}})
        )

    def test_an_open_pending_still_refuses_once_bytes_moved(self) -> None:
        # The negative control for the case above: same open pending, but the
        # tool did write. That needs reconciliation, not a fresh pending on top
        # -- once it is older than a parallel sibling could be.
        import agent_continuation_checkpoint

        allowed, reason = _decide(self._payload())
        self.assertTrue(allowed, reason)
        self.target.write_text("value = 2\n", encoding="utf-8")
        with patch.object(agent_continuation_checkpoint, "PARALLEL_MUTATION_WINDOW_SECONDS", -1):
            allowed, reason = _decide(self._payload())
        self.assertFalse(allowed, "a written-but-unclosed mutation must refuse")
        self.assertIn("mutation_already_pending", reason)

    def test_a_parallel_sibling_shares_the_open_pending(self) -> None:
        # Claude runs one response's tool calls together: the second Edit's
        # pre-mutation lands after the first wrote and before it closed.
        allowed, reason = _decide(self._payload())
        self.assertTrue(allowed, reason)
        self.target.write_text("value = 2\n", encoding="utf-8")
        allowed, reason = _decide(self._payload())
        self.assertTrue(allowed, reason)

    def test_notebook_edits_declare_their_target(self) -> None:
        # NotebookEdit names its target `notebook_path`. Reading only
        # `file_path` made every notebook edit look like a mutation with no
        # declared file, which the adapter refuses.
        notebook = self.project / "analysis.ipynb"
        notebook.write_text("{}\n", encoding="utf-8")
        self.target = notebook
        allowed, reason = _decide(
            self._payload(tool="NotebookEdit", key="notebook_path")
        )
        self.assertTrue(allowed, reason)

    def test_edits_outside_the_project_are_not_this_adapters_business(self) -> None:
        # Changed scope is project-local, so an edit elsewhere has no checkpoint
        # to contradict. Refusing it blocked every scratch file, runtime config,
        # and sibling checkout edited while a project run was open.
        outside = Path(self._temp.name).parent / "outside-the-project.txt"
        payload = self._payload()
        payload["tool_input"] = {"file_path": str(outside)}
        allowed, reason = _decide(payload)
        self.assertTrue(allowed, reason)

    def test_post_mutation_never_blocks_a_write_that_already_happened(self) -> None:
        # PostToolUse runs after the bytes landed, so a refusal cannot prevent
        # anything -- it only reports a successful write as a failed tool. An
        # unclosed bracket is already handled by resume refusing to treat those
        # bytes as verified progress.
        from claude_continuation_hook import ClaudeContinuationAdapter

        event = self._payload()
        event["hook_event_name"] = "PostToolUse"
        self.assertIsNone(
            ClaudeContinuationAdapter.run(event),
            "no pre-mutation bracket was opened, and post must still not block",
        )

    def test_a_missing_adapter_module_does_not_deny(self) -> None:
        # The gate promises never to fail to load. Denying every edit because an
        # import failed breaks that promise and removes the means of repair.
        with patch.object(gate, "ClaudeContinuationAdapter", None):
            allowed, reason = _decide(self._payload())
        self.assertTrue(allowed, reason)

    # The one denial the adapter keeps, and why it is the exception. Every case
    # above relaxes a refusal, so the boundary needs stating from the other side
    # too. Run evidence and the packet are the records the whole protocol
    # reasons from, and an agent rewriting them by hand is tampering with the
    # proof rather than doing work. This is also the one case where blocking
    # genuinely prevents something -- precisely what the relaxed cases lacked.

    def _run_evidence_dir(self) -> Path:
        return next((self.project / ".moru" / "runs").iterdir())

    def test_run_evidence_cannot_be_edited(self) -> None:
        self.target = self._run_evidence_dir() / "preflight.json"
        allowed, reason = _decide(self._payload())
        self.assertFalse(allowed)
        self.assertIn("project state", reason)

    def test_the_packet_cannot_be_edited(self) -> None:
        # Assert the reason, not just the refusal. Without the guard this path
        # still denies -- the packet write fails on its own once the adapter
        # tries to describe an edit to the packet -- so a bare assertFalse here
        # passes whether or not the boundary being tested exists at all.
        self.target = self._run_evidence_dir() / "continuation.json"
        allowed, reason = _decide(self._payload())
        self.assertFalse(allowed)
        self.assertIn("project state", reason)

    def test_a_symlink_into_project_state_is_resolved_first(self) -> None:
        # The check reads the resolved path, so an innocent name inside the
        # project cannot reach those records through the back door.
        link = self.project / "notes.py"
        link.symlink_to(self._run_evidence_dir() / "preflight.json")
        self.target = link
        allowed, reason = _decide(self._payload())
        self.assertFalse(allowed)
        self.assertIn("project state", reason)


if __name__ == "__main__":
    unittest.main()
