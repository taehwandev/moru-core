"""A linked worktree session records HQ state and follows workers without reaching main-checkout source.

Both refusals named a path the command never writes to: `--project <main>` for the HQ helper, whose receipts live in
`<main>/.moru/hq`, and the worker CLI's own script inside the protected Moru checkout. The fixtures use real Git
worktrees because the admission depends on repository identity.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

from test_claude_pretool_gate import gate, _decide, _decision_of, _reason

import claude_bash_moru_scripts as moru_scripts

SUB_RUN = Path(gate.__file__).resolve().with_name("agent_sub_run.py")


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                   check=True, capture_output=True, timeout=20)


def _repository(root: Path, worktree: Path) -> None:
    """A protected primary checkout with one linked worktree."""
    policy = root / gate.WORKTREE_POLICY_PATH
    policy.parent.mkdir(parents=True)
    policy.write_text(json.dumps({"schema_version": 1, "require_linked_worktree": True,
                                  "protected_branches": ["main"]}))
    (root / "AGENTS.md").write_text("uses moru-hook\n")
    (root / "app").mkdir()
    (root / "app" / "a.kt").write_text("source\n")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    _git(root, "worktree", "add", "-q", "-b", "feat/ticket", str(worktree))
    (root / ".moru" / "hq").mkdir(parents=True)
    (worktree / ".moru").mkdir(exist_ok=True)


class WorktreeHqTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.main, self.ticket = self.base / "app main", self.base / "app-worktrees" / "ticket"
        self.other, self.other_ticket = self.base / "other", self.base / "other-worktrees" / "ticket"
        _repository(self.main, self.ticket)
        _repository(self.other, self.other_ticket)
        self.prefix = self._prefix(self.main)
        environment = patch.dict(os.environ, {"MORU_PROJECT_REGISTRY": str(self.base / "none.json"),
                                              "MORU_SESSION_ID": "ticket-worker"})
        environment.start()
        self.addCleanup(environment.stop)

    def _prefix(self, project: Path, script: Path = SUB_RUN) -> str:
        return shlex.join(["python3", str(script), "--project", str(project)])

    def _verdict(self, command: str, cwd: Path | None = None) -> tuple[str, str]:
        out = _decide({"tool_name": "Bash", "cwd": str(cwd or self.ticket), "session_id": "ticket-worker",
                       "tool_input": {"command": command}})[1]
        decision = _decision_of(out)
        return decision, "" if decision == "allow" else _reason(out)

    def _each(self, commands, check, cwd: Path | None = None) -> None:
        for runtime in ("claude", "codex"):
            with patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": runtime}):
                for command in commands:
                    with self.subTest(runtime=runtime, command=command):
                        check(*self._verdict(command, cwd))

    def _allowed(self, commands, cwd: Path | None = None) -> None:
        self._each(commands, lambda decision, reason: self.assertEqual("allow", decision, reason), cwd)

    def _denied(self, commands, cwd: Path | None = None) -> None:
        self._each(commands, lambda decision, _: self.assertEqual("deny", decision), cwd)

    def _never_approved(self, commands) -> None:
        """Codex refuses a line it cannot read; Claude hands it to the user's permission prompt, as for any chain."""
        for runtime, decisions in (("claude", {"deny", "defer"}), ("codex", {"deny"})):
            with patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": runtime}):
                for command in commands:
                    with self.subTest(runtime=runtime, command=command):
                        self.assertIn(self._verdict(command)[0], decisions)

    def _receipts(self) -> tuple[str, ...]:
        return (
            f'{self.prefix} inbox-done --id leadreq-1 --summary "done (checked); see a*b?\nsecond line"',
            f"{self.prefix} inbox-done --id leadreq-1 --record-only --summary 'done'",
            f"{self.prefix} inbox-done --id leadreq-1 --summary-file - <<'EOF'\n$(not run)\nEOF",
            f"{self.prefix} inbox-done --id leadreq-1 --direct 'answer' --state done",
            f"{self.prefix} inbox-wait --id leadreq-1 --question 'Which one?' --option a --option b --kind decision",
            f"{self.prefix} inbox-wait --id leadreq-1 --cancel",
            f"{self.prefix} status --run-id hqrun-1",
            f"{self.prefix} wait --run hqrun-1 --timeout 5",
            f"{self.prefix} report --for leadreq-1 --summary-file note.md",
            f"printf '%s' 'done' | {self.prefix} report --for leadreq-1 --summary-file=-",
        )

    def _reads(self) -> tuple[str, ...]:
        return (f"{self.prefix} inbox", f"{self.prefix} inbox show --id leadreq-1",
                f"{self.prefix} wait --for leadreq-1 --timeout 5")

    def test_worktree_session_reads_and_records_its_own_repository_hq_state(self) -> None:
        self._allowed((*self._reads(), *self._receipts()))
        self._allowed((self._reads()[0], self._receipts()[0]), self.ticket / "app")

    def test_checkout_changes_and_source_writes_stay_blocked(self) -> None:
        source = shlex.quote(str(self.main / "app" / "a.kt"))
        self._denied((
            *(f"{self.prefix} {action}" for action in (
                "land --run-id hqrun-1", "land --run-id hqrun-1 --commit", "retire --run-id hqrun-1",
                "start --runtime codex --brief-file note", "followup --run hqrun-1 --brief-file note",
                "delegate --for leadreq-1 --to web --brief-file note", "stop --run hqrun-1",
                "intake --request-file note", "kill --pid 1", "unstick --req-id subreq-1",
                "inbox-done --id leadreq-1 --summary x --force", "status --run-id hqrun-1 --unknown x",
                f"inbox --project {shlex.quote(str(self.other))}",
            )),
            f"touch {source}",
            f"cp note {source}",
            f"python3 tool.py --project {shlex.quote(str(self.main))} inbox",
        ))
        chained = (
            f"{self.prefix} inbox && echo x > {source}",
            f"{self._receipts()[1]} && echo x > {source}",
            f"{self._receipts()[1]}; touch {source}",
            f"{self._receipts()[1]} > {source}",
            f"{self.prefix} status --run-id hqrun-1 | tee {source}",
            f"{self.prefix} inbox-done --id leadreq-1 --summary-file - <<'EOF'\nx\nEOF\ntouch {source}",
            f'{self.prefix} inbox-done --id leadreq-1 --summary "$(touch {source})"',
            f'{self.prefix} inbox-done --id leadreq-1 --summary "`touch {source}`"',
        )
        for command in chained:
            self.assertIsNone(gate.hq_lead_effect(command, cwd=self.ticket), command)
        self._never_approved(chained)

    def test_admission_needs_a_real_worktree_of_the_same_repository_and_the_trusted_script(self) -> None:
        forged = self.ticket / "agent_sub_run.py"
        forged.write_text("pass\n")
        close = "inbox-done --id leadreq-1 --summary done"
        self._denied((f"{self._prefix(self.other)} {close}", f"{self._prefix(self.other)} inbox",
                      f"{self._prefix(self.main, forged)} {close}"))
        self._denied((f"{self.prefix} {close}",), self.other_ticket)
        for cwd in (None, self.main, self.base):
            self.assertIsNone(gate.hq_lead_effect(f"{self.prefix} {close}", cwd=cwd))
        # A worktree never stands in for the primary checkout that owns the HQ folder.
        self.assertIsNone(gate.hq_lead_effect(f"{self._prefix(self.ticket)} {close}", cwd=self.ticket))

    def test_a_read_only_run_still_refuses_receipts(self) -> None:
        evidence = self.base / "readonly.json"
        evidence.write_text(json.dumps({"route": {"command": "analysis"}, "execution_mode": {"read_only": True}}))
        with patch.object(gate, "session_evidence",
                          side_effect=lambda root, _: evidence if root == self.ticket else None):
            self._allowed(self._reads())
            self._denied(self._receipts())

    def _worker_cli(self) -> Path:
        """The worker CLI inside the protected primary checkout, trusted as the installed Moru root is."""
        scripts = self.main / "scripts"
        scripts.mkdir()
        cli = scripts / "agent_lab_worker.py"
        cli.write_text("pass\n")
        for name, value in (("trusted_moru_scripts_dirs", {scripts}), ("_is_under_temp_root", False)):
            patched = patch.object(moru_scripts, name, return_value=value)
            patched.start()
            self.addCleanup(patched.stop)
        return cli

    def test_worker_cli_in_the_protected_checkout_can_be_followed_from_a_worktree(self) -> None:
        worker = shlex.join(["python3", str(self._worker_cli())])
        source = shlex.quote(str(self.main / "app" / "a.kt"))
        self._allowed((f"{worker} wait --run bgw-1", f"{worker} wait --run bgw-1 --timeout 30",
                       f"{worker} status --run bgw-1"))
        # Starting is ordinary work in this worktree: its verdict no longer blames the script's own checkout.
        self._each((f"{worker} start --runtime agy --prompt-file note.md", f"{worker} send --run b --prompt-file n"),
                   lambda _, reason: self.assertNotIn("main checkout", reason))
        self._denied((f"{worker} start --runtime agy --prompt-file note.md --folder {shlex.quote(str(self.main))}",
                      f"{worker} wait --run bgw-1 --out {source}"))
        self._never_approved((f"{worker} wait --run bgw-1 > {source}", f"{worker} wait --run bgw-1 | tee {source}",
                              f"{worker} wait --run bgw-1 && echo x > {source}"))

    def test_a_forged_worker_cli_gets_no_exemption(self) -> None:
        self._worker_cli()
        forged = self.main / "app" / "agent_lab_worker.py"
        forged.write_text("pass\n")
        self._denied((shlex.join(["python3", str(forged), "wait", "--run", "bgw-1"]),))


if __name__ == "__main__":
    unittest.main()
