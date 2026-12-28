"""Synthetic lead inbox and Control receipt contract."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_sub_run as sub
import agent_inbox_completion as completion


class InboxCompletionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        self.hq = sub._hq(self.project)
        self.inbox = self.hq / "lead-inbox"
        self.folder = self.hq / "sub-requests"
        self.item = "leadreq-one"
        self.done = self.inbox / f"{self.item}.done.json"
        sub._write_atomic(self.inbox / f"{self.item}.json", {"id": self.item, "request": "test"})
        self.first = self.worker("a")

    def worker(self, key, state="done", **fields):
        core = key * 32
        run, req = f"hqrun-{key}", f"subreq-{key}"
        path = self.folder / f"{req}.processed.json"
        status = self.hq / "runs" / run / "status.json"
        receipt = self.project / ".moru/runs" / core / "finish.json"
        row = dict(reqId=req, runId=run, inboxId=self.item, requestingProject=str(self.project),
                   targetRepo=str(self.project), coreRunId=core, isolation="readonly", **fields)
        sub._write_atomic(path, row)
        sub._write_atomic(status, dict(runId=run, inboxId=self.item, state=state, origin="lead_sub",
                          targetRepo=str(self.project), coreRunId=core, coreFinish={"verified": True},
                          closeout="finished", hqTaskId=req, previousRunId=fields.get("previousRunId") or
                          fields.get("replacesRunId")))
        sub._write_atomic(receipt, dict(run_id=core, hq_run_id=run, verdict="passed"))
        return path, status, receipt

    def update(self, path, **fields):
        sub._write_atomic(path, {**sub._read(path), **fields})

    def cli(self, action, *flags):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0, sub.main(["--project", str(self.project), action, "--id", self.item, *flags]))
        return json.loads(out.getvalue())

    def confirm(self, *keys):
        self.cli("inbox-goals", "--complete", *(arg for k in keys for arg in ("--root", "hqrun-" + k)))

    def auto(self):
        return self.cli("inbox-auto-done", "--summary", "verified")

    def held(self):
        self.assertFalse(self.cli("inbox-eligibility")["eligible"])
        self.assertFalse(self.auto()["done"])
        self.assertFalse(self.done.exists())

    def replace(self):
        return sub.request_sub_run(self.project, "codex", "retry", inbox_id=self.item, replaces="hqrun-a",
                                   environ={}, wait_seconds=0)

    def test_fresh_retry_cli_does_not_copy_authority(self):
        self.update(self.first[1], state="stopped")
        authority = dict(approvedEffect="destructive", requestedEffect="destructive", approvedMainIntegration=True,
                         approvedDiscard=["x"], approvedPath="x", allowRawAgents=True, ownerOverride=True)
        self.update(self.first[0], **authority)
        with patch.object(sys, "stdin", io.StringIO("retry")), redirect_stdout(io.StringIO()):
            self.assertEqual(0, sub.main(["--project", str(self.project), "start", "--for", self.item,
                                         "--runtime", "codex", "--brief-file", "-", "--wait", "0",
                                         "--replaces", "hqrun-a"]))
        row = sub._read(next(p for p in self.folder.glob("*.json") if p != self.first[0]))
        self.assertEqual("hqrun-a", row["replacesRunId"])
        self.assertFalse(set(row).intersection(authority) or "previousRunId" in row)
        with self.assertRaises(ValueError):
            self.replace()

    def test_replacement_preconditions(self):
        with self.assertRaises(ValueError):
            sub.request_sub_run(self.project, "codex", "retry", replaces="hqrun-a", wait_seconds=0)
        for change in (dict(state="running"), dict(state="done"), dict(state="decision_needed"),
                       dict(inboxId="leadreq-other"), dict(cwd="/other"), dict(targetRepo="/other"),
                       dict(continuedBy="hqrun-b"), dict(origin="hq")):
            self.worker("a", "failed")
            self.update(self.first[1], **change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.replace()
        self.worker("a", "failed")
        self.update(self.first[0], requestingProject="/other")
        with self.assertRaises(ValueError):
            self.replace()
        self.worker("a", "failed")
        sub._write_atomic(self.folder / ".hqrun-a.successor", {})
        with self.assertRaises(ValueError):
            self.replace()

    def test_concurrent_replacements(self):
        self.update(self.first[1], state="superseded")
        def attempt(_):
            try:
                return self.replace()["state"]
            except ValueError:
                return "held"
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(["held", "queued"], pool.map(attempt, range(2)))

    def test_exact_goals_and_idempotence(self):
        self.held()
        self.confirm("a", "b")
        self.held()
        self.worker("b")
        self.confirm("a")
        self.held()
        self.cli("inbox-goals", "--more-planned")
        self.held()
        self.confirm("a", "b")
        self.assertTrue(self.cli("inbox-eligibility")["eligible"])
        self.assertFalse(self.done.exists())
        self.update(self.inbox / f"{self.item}.json", request="additional work")
        self.held()
        self.confirm("a", "b")
        self.assertTrue(self.auto()["done"])
        before = self.done.read_bytes()
        self.assertTrue(self.auto()["alreadyClosed"])
        self.assertEqual(before, self.done.read_bytes())
        self.assertCountEqual(["hqrun-a", "hqrun-b"], sub._read(self.done)["delegation"]["runs"])

    def test_unrelated_success_and_open_states(self):
        self.worker("b")
        self.confirm("a", "b")
        for state in ("failed", "stopped", "superseded", "permission_needed", "decision_needed", "running", "other"):
            self.update(self.first[1], state=state)
            with self.subTest(state=state):
                self.held()

    def test_only_reciprocal_retries_close(self):
        self.confirm("a")
        self.update(self.first[1], state="failed")
        second = self.worker("b", "stopped", replacesRunId="hqrun-a")
        self.worker("c", previousRunId="hqrun-b")
        self.update(second[1], continuedBy="hqrun-c")
        self.held()
        self.update(self.first[1], continuedBy="hqrun-b")
        self.update(second[1], previousRunId="hqrun-d")
        self.held()
        self.update(second[1], previousRunId="hqrun-a")
        self.assertTrue(self.auto()["done"])

    def test_pending_handoff_and_delegation(self):
        self.confirm("a")
        sub._write_atomic(self.inbox / f".{self.item}.hand-other.json", {"sessionId": "other"})
        self.held()
        sub._write_atomic(self.inbox / f".{self.item}.report-other.json", {"sessionId": "other", "summary": "done"})
        path = self.hq / "delegations/delreq-one.done.json"
        for state in ("decision_needed", "failed", "stopped", "running"):
            sub._write_atomic(path, {"parentInboxId": self.item, "state": state})
            self.held()
        self.update(path, state="done", serviceId="test")
        self.assertTrue(self.cli("inbox-eligibility")["eligible"])
        sub._write_atomic(self.folder / "subreq-pending.json", {"inboxId": self.item})
        self.held()

    def test_read_only_receipt_and_required_main(self):
        self.confirm("a")
        for change in (dict(verdict="failed"), dict(hq_run_id="hqrun-b"), dict(run_id="bad"), dict(closeout="open")):
            self.worker("a")
            self.update(self.first[2], **change)
            self.held()
        self.worker("a")
        self.update(self.first[1], closeout="unverified")
        self.held()
        self.worker("a", approvedMainIntegration=True, approvedEffect="git_write")
        self.held()

    def test_changed_during_preparation(self):
        self.confirm("a")
        prepare = sub._prepare_inbox_done
        def race(*args, **kwargs):
            record = prepare(*args, **kwargs)
            self.update(self.first[2], verdict="failed")
            return record
        with patch.object(sub, "_prepare_inbox_done", race):
            self.assertFalse(self.auto()["done"])
        self.assertFalse(self.done.exists())

    def test_concurrent_auto_close_writes_once(self):
        self.confirm("a")
        args = sub._build_parser().parse_args(["inbox-auto-done", "--id", self.item, "--summary", "checked"])
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: completion.handle(self.project, args), range(2)))
        self.assertCountEqual([False, True], [result["alreadyClosed"] for result in results])
        self.assertTrue(all(result["done"] for result in results))

    def test_worktree_receipts_require_verified_local_main(self):
        def git(*args):
            return subprocess.check_output(
                ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgSign=false", "-c", "core.hooksPath=/dev/null", *args],
                cwd=self.project, text=True, timeout=10).strip()

        git("init", "-q", "-b", "main")
        git("commit", "-qm", "base", "--allow-empty")
        work = self.project / ".moru/worktrees/hq-subreq-a"
        branch = "test/feat/hq-subreq-a"
        git("worktree", "add", "-q", "-b", branch, str(work))
        git("-C", str(work), "commit", "-qm", "reviewed", "--allow-empty")
        tip = git("rev-parse", branch)
        row, status, _ = self.first
        core = "a" * 32
        base = work / ".moru/runs" / core
        shared = dict(schema=1, workDir=str(work), coreEvidence=str(base / "preflight.json"),
                      approvedEffect="git_write")
        self.update(row, **shared, branch=branch, isolation="worktree", requestedEffect="git_write",
                    approvedMainIntegration=True)
        finish = dict(verified=True, coreRunId=core, finishStatus="completed")
        self.update(status, **shared, cwd=str(self.project), coreFinish=finish, verifiedTip=tip)
        receipt = base / "finish.json"
        sub._write_atomic(receipt, dict(schema_version=1, project=str(work), run_id=core,
                                        hq_run_id="hqrun-a", verdict="passed", failures=[]))
        self.confirm("a")
        self.held()
        self.update(row, approvedMainIntegration="true")
        self.held()
        self.update(row, approvedMainIntegration=True)
        git("merge", "-q", "--ff-only", tip)
        self.update(status, verifiedTip=None)
        self.held()
        self.update(status, verifiedTip=tip)
        for state in ("failed", "decision_needed", "running"):
            self.update(status, state=state)
            self.held()
        self.update(status, state="done")
        self.update(receipt, verdict="failed")
        self.held()
        self.update(receipt, verdict="passed")
        self.assertTrue(self.cli("inbox-eligibility")["eligible"])
        self.assertFalse(self.done.exists())
        self.assertTrue(self.auto()["done"])
        delivery, = sub._read(self.done)["deliveries"]
        self.assertEqual(("main-integrated", "refs/heads/main", tip, tip),
                         tuple(delivery[k] for k in ("state", "mainRef", "mainSha", "reviewedSha")))

    def test_required_main_rejects_remote_only(self):
        self.confirm("a")
        self.update(self.first[0], approvedMainIntegration=True, approvedEffect="git_write", isolation="worktree")
        self.update(self.first[1], verifiedTip="1" * 40)
        with patch.object(sub, "_git", return_value=b""):
            with patch.object(sub, "_target_main_ref", return_value=("refs/remotes/origin/main", "2" * 40)):
                self.held()
            with patch.object(sub, "_target_main_ref", return_value=("refs/heads/main", "2" * 40)):
                self.assertTrue(self.auto()["done"])
        self.assertEqual("main-integrated", sub._read(self.done)["deliveries"][0]["state"])

    def test_changed_approval_and_foreign_retry(self):
        self.confirm("a")
        self.update(self.first[1], state="failed", continuedBy="hqrun-b")
        second = self.worker("b", replacesRunId="hqrun-a")
        self.update(second[1], targetRepo="/other")
        self.held()
        self.update(second[1], targetRepo=str(self.project))
        self.update(self.first[0], approvedMainIntegration=True, approvedEffect="git_write")
        self.held()

    def test_failed_manual_receipt_preserved(self):
        sub.mark_inbox_done(self.project, self.item, state="failed", summary="blocked")
        before = self.done.read_bytes()
        result = self.auto()
        self.assertTrue(result["alreadyClosed"])
        self.assertFalse(result["done"])
        self.assertEqual(before, self.done.read_bytes())
