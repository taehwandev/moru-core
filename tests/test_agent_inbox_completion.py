"""Synthetic lead inbox and Control receipt contract."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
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

    def link_fixture(self):
        env = patch.dict(os.environ, MORU_SESSION_ID="leader")
        env.start()
        self.addCleanup(env.stop)
        sub._write_atomic(self.hq / "owner.json", dict(schema=1, state="running", kind="leader", sessionId="leader"))
        sub._git(self.project, "init", "-q", "-b", "main")
        sub._git(self.project, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgSign=false", "-c", "core.hooksPath=/dev/null", "commit", "--allow-empty", "-qm", "test")
        self.tip = sub._git(self.project, "rev-parse", "HEAD").decode().strip()
        effect = dict(approvedEffect="local_write", requestedEffect="local_write")
        self.update(self.first[0], prompt="check terminal recovery", isolation="worktree", **effect)
        self.update(self.first[1], closeout="unverified", coreFinish={"verified": False}, **effect)
        self.failure = self.folder / "subreq-f.failed.json"
        sub._write_atomic(self.failure, dict(reqId="subreq-f", previousRunId="hqrun-a", inboxId=self.item,
                          error="missing checkout", failedAt="2026-12-20", prompt="retry", isolation="worktree",
                          targetRepo=str(self.project), requestingProject=str(self.project), **effect))
        files = [self.inbox / f"{self.item}.json", self.first[0], self.failure]
        inputs = "\n".join(hashlib.sha256(p.read_bytes()).hexdigest() for p in files)
        scope = hashlib.sha256(inputs.encode()).hexdigest()
        prompt = f"Revalidate {self.item} hqrun-a {self.tip} {scope} subreq-f\nCheck terminal recovery"
        self.second = self.worker("b", prompt=prompt, **effect)
        self.update(self.second[0], isolation="worktree")
        self.update(self.second[1], verifiedTip=self.tip, **effect)
        self.update(self.second[2], schema_version=1, project=str(self.project), failures=[], missed_gates=[],
                    request_intake={"request": prompt})
        self.confirm("a", "b")
        self.link = f"hqrun-a:hqrun-b:{self.tip}:{scope}:subreq-f"
        self.pin = self.inbox / f".{self.item}.revalidation.json"

    def rejected_link(self, link=None, action="inbox-revalidate"):
        with redirect_stderr(io.StringIO()):
            self.assertEqual(1, sub.main(["--project", str(self.project), action, "--id", self.item,
                                         "--link", link or self.link]))
        self.assertFalse(self.done.exists())

    def test_link_only_and_replay(self):
        self.link_fixture()
        before = [p.read_bytes() for p in (*self.first, self.failure)]
        result = self.cli("inbox-revalidate", "--link", self.link)
        self.assertTrue(result["linkVerified"])
        self.assertFalse(result["eligible"] or result["done"])
        self.assertEqual(result, self.cli("inbox-verify-link", "--link", self.link))
        self.assertEqual(["subreq-f"], result["link"]["failedReqIds"])
        self.assertEqual(hashlib.sha256(self.pin.read_bytes()).hexdigest(), result["linkSha256"])
        self.assertEqual({"inbox", "goals", "subreq-a", "subreq-b", "subreq-f", "hqrun-a", "hqrun-b", "finish"},
                         set(result["link"]["hashes"]))
        self.assertEqual(before, [p.read_bytes() for p in (*self.first, self.failure)])
        self.held()
        with self.assertRaises(ValueError):
            self.replace()
        self.rejected_link()
        self.second[2].write_bytes(self.second[2].read_bytes() + b" ")
        self.rejected_link(action="inbox-verify-link")
        self.second[2].write_bytes(self.second[2].read_bytes().rstrip())
        self.update(self.pin, failedReqIds=[])
        self.rejected_link(action="inbox-verify-link")

    def pinned(self):
        self.link_fixture()
        self.digest = self.cli("inbox-revalidate", "--link", self.link)["linkSha256"]
        self.flags = ("--revalidation-sha256", self.digest)

    def denied(self, *flags):
        flags = flags or self.flags
        self.assertFalse(self.cli("inbox-eligibility", *flags)["eligible"])
        self.assertFalse(self.cli("inbox-auto-done", "--summary", "verified", *flags)["done"])
        self.assertFalse(self.done.exists())

    def test_explicit_link_receipt_is_exclusive_and_preserves_evidence(self):
        self.pinned()
        files = [*self.first, *self.second, self.failure, self.pin, self.inbox / f".{self.item}.goals.json"]
        before = [p.read_bytes() for p in files]
        self.held()
        self.assertTrue(self.cli("inbox-eligibility", *self.flags)["eligible"])
        self.assertFalse(self.done.exists())
        self.assertFalse(self.auto()["done"])
        args = sub._build_parser().parse_args(["inbox-auto-done", "--id", self.item, "--summary", "ok", *self.flags])
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: completion.handle(self.project, args), range(2)))
        self.assertCountEqual([False, True], [r["alreadyClosed"] for r in results])
        self.assertTrue(all(r["done"] for r in results))
        receipt = sub._read(self.done)
        self.assertEqual(dict(linkSha256=self.digest, originalRunId="hqrun-a", successorRunId="hqrun-b"),
                         receipt["revalidation"])
        self.assertCountEqual(["hqrun-a", "hqrun-b"], receipt["delegation"]["runs"])
        self.assertNotIn("unfinished", receipt)
        self.assertEqual(before, [p.read_bytes() for p in files])

    def test_explicit_link_rejects_forgery_and_foreign_request(self):
        self.pinned()
        for digest in ("", "0" * 64, self.digest.upper()):
            self.denied(self.flags[0], digest)
        self.denied(*self.flags, *self.flags)
        original = self.pin.read_bytes()
        for change in (dict(id="leadreq-other"), dict(schema=True), dict(failedReqIds=[]),
                       dict(originalRunId="hqrun-c"), dict(mainSha="0" * 40), dict(hashes={})):
            self.update(self.pin, **change)
            self.denied(self.flags[0], hashlib.sha256(self.pin.read_bytes()).hexdigest())
            self.pin.write_bytes(original)
        self.update(self.failure, inboxId="leadreq-other")
        self.denied()

    def test_explicit_link_rechecks_leader_and_holds(self):
        self.pinned()
        with patch.dict(os.environ, MORU_SESSION_ID="dispatcher"):
            self.denied()
            self.update(self.hq / "owner.json", sessionId="dispatcher")
            self.denied()
        self.update(self.hq / "owner.json", sessionId="leader")
        assignment = self.inbox / f".{self.item}.hq.json"
        sub._write_atomic(assignment, dict(sessionId="other"))
        self.denied()
        self.update(assignment, sessionId="leader")
        permission = self.first[1].with_name("permission.json")
        sub._write_atomic(permission, dict(state="waiting"))
        self.denied()
        self.update(permission, state="resolved")
        self.cli("inbox-wait", "--question", "confirm")
        self.denied()
        self.cli("inbox-wait", "--cancel")
        sub._write_atomic(self.inbox / f".{self.item}.hand-other.json", dict(sessionId="other"))
        self.denied()
        sub._write_atomic(self.inbox / f".{self.item}.report-other.json", dict(summary="ok"))
        self.assertTrue(self.cli("inbox-eligibility", *self.flags)["eligible"])
        self.cli("inbox-goals", "--more-planned")
        self.denied()
        self.confirm("a", "b")
        sub._write_atomic(self.folder / "subreq-g.failed.json", dict(sub._read(self.failure), reqId="subreq-g"))
        self.denied()

    def test_explicit_link_cannot_settle_an_independent_failure(self):
        self.link_fixture()
        third = self.worker("c")
        self.confirm("a", "b", "c")
        self.flags = ("--revalidation-sha256", self.cli("inbox-revalidate", "--link", self.link)["linkSha256"])
        self.assertTrue(self.cli("inbox-eligibility", *self.flags)["eligible"])
        self.update(third[2], verdict="failed")
        self.denied()
        self.update(third[2], verdict="passed")
        self.update(third[1], closeout="unverified", coreFinish={"verified": False})
        self.denied()

    def test_explicit_link_rejects_corrupt_holds_and_foreign_delegation(self):
        self.pinned()
        permission = self.second[1].with_name("permission.json")
        permission.write_text('{"state":"waiting","state":"resolved"}')
        self.denied()
        sub._write_atomic(permission, dict(state="resolved"))
        wait = self.cli("inbox-wait", "--question", "approve")["waitId"]
        resolution = self.hq / "owner-waits" / f"{wait}.resolved.json"
        sub._write_atomic(resolution, dict(id="other"))
        self.denied()
        self.update(resolution, id=wait, cancelled=True)
        delegated = self.hq / "delegations/delreq-one.processed.json"
        sub._write_atomic(delegated, dict(parentInboxId=self.item))
        receipt = delegated.with_name("delreq-one.done.json")
        sub._write_atomic(receipt, dict(parentInboxId="leadreq-other", state="done"))
        self.denied()
        self.update(receipt, parentInboxId=self.item)
        self.assertTrue(self.cli("inbox-eligibility", *self.flags)["eligible"])
        (self.folder / "subreq-unreadable.failed.json").write_text("{")
        self.denied()

    def test_explicit_link_race_and_main_drift(self):
        self.pinned()
        prepare = completion._prepare
        def race(*args):
            result = prepare(*args)
            self.update(self.second[2], verdict="failed")
            return result
        with patch.object(completion, "_prepare", race):
            self.assertFalse(self.cli("inbox-auto-done", "--summary", "ok", *self.flags)["done"])
        self.update(self.second[2], verdict="passed")
        self.assertTrue(self.cli("inbox-eligibility", *self.flags)["eligible"])
        sub._git(self.project, "branch", "-m", "other")
        self.denied()

    def test_link_rejects_wrong_or_missing_proof(self):
        self.link_fixture()
        for link in (self.link.replace("hqrun-b", "hqrun-a"), self.link + ":subreq-f",
                     self.link.rsplit(":", 1)[0], self.link.replace(self.tip, "0" * 40)):
            self.rejected_link(link)
        row, status, receipt = self.second
        for path, fields in (
            (row, dict(inboxId="leadreq-other")), (status, dict(targetRepo="/other")),
            (row, dict(prompt="independent success")), (row, dict(ownerOverride=True)),
            (status, dict(verifiedTip="0" * 40)), (status, dict(state="running")),
            (status, dict(continuedBy="hqrun-a")), (self.first[1], dict(continuedBy="hqrun-b")),
            (self.failure, dict(previousRunId="hqrun-b")), (self.failure, dict(runId="hqrun-x")),
            (receipt, dict(hq_run_id="hqrun-a")), (receipt, dict(missed_gates=["tests"])),
            (receipt, dict(request_intake={"request": "other"})), (receipt, dict(verdict="failed")),
            (self.first[0], dict(prompt="different goal")), (self.hq / "owner.json", dict(state="stopped"))):
            with self.subTest(path=path, fields=fields):
                saved = path.read_bytes()
                self.update(path, **fields)
                self.rejected_link()
                path.write_bytes(saved)
        with patch.dict(os.environ, MORU_SESSION_ID="worker"):
            self.rejected_link()
        self.update(row, approvedEffect="git_write")
        self.update(status, approvedEffect="git_write")
        self.rejected_link()
        self.assertFalse(self.pin.exists())

    def test_link_without_failed_followup(self):
        self.link_fixture()
        self.failure.rename(self.project / "unrelated.json")
        inputs = "\n".join(hashlib.sha256(p.read_bytes()).hexdigest()
                           for p in (self.inbox / f"{self.item}.json", self.first[0]))
        scope = hashlib.sha256(inputs.encode()).hexdigest()
        prompt = f"Revalidate {self.item} hqrun-a {self.tip} {scope}\nCheck terminal recovery"
        self.update(self.second[0], prompt=prompt)
        self.update(self.second[2], request_intake={"request": prompt})
        result = self.cli("inbox-revalidate", "--link", f"hqrun-a:hqrun-b:{self.tip}:{scope}")
        self.assertEqual([], result["link"]["failedReqIds"])
        self.held()

    def test_link_keeps_holds(self):
        self.link_fixture()
        with patch.object(sub, "_handoff_rows", return_value=[{"sessionId": "silent"}]):
            self.rejected_link()
        self.cli("inbox-goals", "--more-planned")
        self.rejected_link()
        self.confirm("a", "b")
        permission = self.second[1].with_name("permission.json")
        sub._write_atomic(permission, dict(state="waiting"))
        self.rejected_link()
        sub._write_atomic(permission, dict(state="resolved"))
        extra = self.worker("c", "running")
        self.rejected_link()
        self.confirm("a", "b", "c")
        self.rejected_link()
        self.update(extra[1], state="done")
        sub._write_atomic(self.folder / "subreq-g.failed.json", dict(sub._read(self.failure), reqId="subreq-g"))
        self.rejected_link()
        self.assertFalse(self.pin.exists())

    def test_link_race_and_main(self):
        import agent_inbox_revalidation as links
        self.link_fixture()
        snapshot = links._snapshot

        def changed(*args):
            result = snapshot(*args)
            self.update(self.second[1], updatedAt="changed")
            return result

        with patch.object(links, "_snapshot", changed):
            self.rejected_link()
        sub._git(self.project, "branch", "-m", "other")
        self.rejected_link()
        sub._git(self.project, "checkout", "--orphan", "main")
        sub._git(self.project, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgSign=false", "-c", "core.hooksPath=/dev/null", "commit", "--allow-empty", "-qm", "other")
        self.rejected_link()
        self.assertFalse(self.pin.exists())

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
        (self.project / ".git/info/exclude").write_text("/.moru/\n")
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
        retired = sub.retire_finished_checkout(self.project, "hqrun-a")
        self.assertTrue(retired["worktreeRemoved"], retired)
        self.assertFalse(work.exists())
        pin = status.with_name("retired-finish.json")
        binding = sub._read(pin)
        archive = self.project / ".moru/cleanup-archives" / binding["archive"]
        saved = archive / "runs" / core / "finish.json"
        original = saved.read_bytes()
        self.assertTrue(self.cli("inbox-eligibility")["eligible"])
        pin.rename(pin.with_suffix(".missing"))
        self.held()
        pin.with_suffix(".missing").rename(pin)
        saved.rename(saved.with_suffix(".missing"))
        self.held()
        saved.symlink_to(saved.with_suffix(".missing"))
        self.held()
        saved.unlink()
        saved.write_bytes(original + b" ")
        self.held()
        for change in (dict(run_id="b" * 32), dict(hq_run_id="hqrun-b"),
                       dict(project=str(self.project)), dict(verdict="failed"), dict(failures=["test"])):
            with self.subTest(change=change):
                sub._write_atomic(saved, {**json.loads(original), **change})
                self.update(pin, sha256=hashlib.sha256(saved.read_bytes()).hexdigest())
                self.held()
        saved.write_bytes(original)
        sub._write_atomic(pin, binding)
        self.update(pin, archive="../" + binding["archive"])
        self.held()
        sub._write_atomic(pin, binding)
        self.update(row, approvedMainIntegration=False)
        self.held()
        self.update(row, approvedMainIntegration=True)
        with patch.object(sub, "_target_main_ref", return_value=("refs/remotes/origin/main", tip)):
            self.held()
        result = self.auto()
        self.assertTrue(result["done"], result)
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

    def test_unconfirmed_candidates_are_local_original_runs_only(self):
        self.worker("b", previousRunId="hqrun-a")
        self.update(self.first[1], continuedBy="hqrun-b")
        self.worker("c")
        self.update(self.worker("d")[0], inboxId="leadreq-other")
        sub._write_atomic(self.folder / "subreq-pending.json", {"inboxId": self.item})
        before = {path: path.read_bytes() for path in self.hq.rglob("*") if path.is_file()}
        result = self.cli("inbox-eligibility")
        self.assertEqual("goals not confirmed", result["reason"])
        self.assertEqual(["hqrun-a", "hqrun-c"], result["candidateRootRunIds"])
        self.assertEqual(before, {path: path.read_bytes() for path in self.hq.rglob("*") if path.is_file()})

    def refuse_failure(self, reason):
        with self.assertRaisesRegex(ValueError, reason):
            sub.mark_inbox_done(self.project, self.item, state="failed", summary="blocked", record_only=True)
        self.assertFalse(self.done.exists())

    def test_wait_blocks_until_resolved_or_cancelled(self):
        import agent_owner_wait as waits
        self.confirm("a")
        for kind in ("action", "decision"):
            wait = self.cli("inbox-wait", "--question", kind, "--kind", kind)
            self.assertEqual("owner wait pending", self.cli("inbox-eligibility")["reason"])
            self.held()
            self.refuse_failure("owner wait pending")
            if kind == "action":
                waits.resolve(self.project, wait["waitId"], "yes")
            else:
                self.cli("inbox-wait", "--cancel")
            self.assertTrue(self.cli("inbox-eligibility")["eligible"])
        sub._write_atomic(self.inbox / "leadreq-other.json", {"id": "leadreq-other"})
        waits.wait(self.project, "leadreq-other", "unrelated")
        self.assertTrue(self.auto()["done"])

    def test_plans_and_unreported_work_require_explicit_final_failure(self):
        self.cli("inbox-goals", "--more-planned")
        self.assertEqual("more work planned", self.cli("inbox-eligibility")["reason"])
        self.refuse_failure("more work planned")
        self.confirm("a")
        for state in ("decision_needed", "permission_needed", "running", None):
            self.update(self.first[1], state=state)
            self.refuse_failure("hqrun-a")
        self.update(self.first[1], state="done")
        sub._write_atomic(self.inbox / f".{self.item}.hand-other.json", {"sessionId": "other"})
        self.refuse_failure("missing report")
        self.cli("inbox-done", "--record-only", "--state", "failed", "--summary", "blocked",
                 "--accept-unfinished", "work cancelled")
        self.assertIn("work cancelled", sub._read(self.done)["summary"])
        self.assertEqual("failed", self.auto()["state"])

    def test_waiting_permission_on_current_tail_only(self):
        self.confirm("a")
        sub._write_atomic(self.first[1].with_name("permission.json"), {"state": "waiting"})
        self.refuse_failure("approval pending")
        self.assertEqual("approval pending", self.cli("inbox-eligibility")["reason"])
        self.held()
        self.update(self.first[1], state="failed", continuedBy="hqrun-b")
        self.worker("b", replacesRunId="hqrun-a")
        self.assertTrue(self.auto()["done"])

    def test_pending_dispatch_and_project_block_failure(self):
        sub._write_atomic(self.folder / "subreq-pending.json", {"inboxId": self.item})
        self.refuse_failure("subreq-pending")
        sub._write_atomic(self.hq / "delegations/delreq-one.json", {"parentInboxId": self.item})
        self.refuse_failure("delegation pending")

    def test_failed_manual_receipt_preserved(self):
        sub.mark_inbox_done(self.project, self.item, state="failed", summary="blocked")
        before = self.done.read_bytes()
        result = self.auto()
        self.assertTrue(result["alreadyClosed"])
        self.assertFalse(result["done"])
        self.assertEqual(before, self.done.read_bytes())
