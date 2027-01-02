"""Isolated positive and negative tests for sequential requirement metadata, predecessor gating, and goals.items."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import agent_sub_run as sub
import claude_hq_lead_command as lead_cmd


class GoalRequirementsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        self.hq = sub._hq(self.project)
        self.inbox = self.hq / "lead-inbox"
        self.folder = self.hq / "sub-requests"
        self.item = "leadreq-seq-1"
        self.done = self.inbox / f"{self.item}.done.json"
        self.goals_path = self.inbox / f".{self.item}.goals.json"
        sub._write_atomic(
            self.inbox / f"{self.item}.json",
            {"schema": 1, "id": self.item, "request": "1. 스키마 추가\n2. 투영 연결\n3. 회귀 테스트"},
        )

    def worker(self, key: str, state: str = "done", *, item: str | None = None,
               session_id: str | None = "sess-1", isolation: str = "readonly", **fields):
        inbox_id = item or self.item
        core = (key.replace("-", "") * 32)[:32]
        run, req = f"hqrun-{key}", f"subreq-{key}"
        path = self.folder / f"{req}.processed.json"
        status_path = self.hq / "runs" / run / "status.json"
        receipt_path = self.project / ".moru/runs" / core / "finish.json"
        row = dict(
            schema=1, reqId=req, runId=run, inboxId=inbox_id,
            requestingProject=str(self.project), targetRepo=str(self.project),
            coreRunId=core, isolation=isolation, runtime="codex", prompt=f"work {key}", **fields,
        )
        sub._write_atomic(path, row)
        status = dict(
            runId=run, inboxId=inbox_id, state=state, origin="lead_sub", runtime="codex",
            targetRepo=str(self.project), coreRunId=core,
            coreFinish={"verified": True, "finishStatus": "completed"},
            closeout="finished", hqTaskId=req,
            previousRunId=fields.get("previousRunId") or fields.get("replacesRunId"),
        )
        if session_id is not None:
            status["sessionId"] = session_id
        sub._write_atomic(status_path, status)
        sub._write_atomic(receipt_path, dict(run_id=core, hq_run_id=run, verdict="passed", failures=[]))
        return path, status_path, receipt_path

    def update(self, path: Path, **fields):
        sub._write_atomic(path, {**sub._read(path), **fields})

    def cli(self, *argv: str, stdin: str | None = None, expect_code: int = 0):
        out, err = io.StringIO(), io.StringIO()
        patcher = patch.object(sys, "stdin", io.StringIO(stdin)) if stdin is not None else patch.object(sys, "stdin", sys.stdin)
        with patcher, redirect_stdout(out), redirect_stderr(err):
            code = sub.main(["--project", str(self.project), *argv])
        self.assertEqual(expect_code, code, f"stderr={err.getvalue()} stdout={out.getvalue()}")
        return json.loads(out.getvalue()) if expect_code == 0 else err.getvalue()

    def git_repo_with_worktree(self, key: str, *, merge_to_main: bool = False):
        def git(*args):
            return subprocess.check_output(
                ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgSign=false", "-c", "core.hooksPath=/dev/null", *args],
                cwd=self.project, text=True, timeout=10,
            ).strip()

        if not (self.project / ".git").exists():
            git("init", "-q", "-b", "main")
            (self.project / ".git/info/exclude").write_text("/.moru/\n")
            git("commit", "-qm", "base", "--allow-empty")
        work = self.project / ".moru/worktrees" / f"hq-subreq-{key}"
        branch = f"test/feat/hq-subreq-{key}"
        git("worktree", "add", "-q", "-b", branch, str(work))
        git("-C", str(work), "commit", "-qm", f"reviewed {key}", "--allow-empty")
        tip = git("rev-parse", branch)
        row, status_path, _ = self.worker(key)
        core = (key.replace("-", "") * 32)[:32]
        base = work / ".moru/runs" / core
        shared = dict(schema=1, workDir=str(work), coreEvidence=str(base / "preflight.json"),
                      approvedEffect="git_write")
        self.update(row, **shared, branch=branch, isolation="worktree", requestedEffect="git_write",
                    approvedMainIntegration=True)
        self.update(status_path, **shared, cwd=str(self.project), verifiedTip=tip,
                    coreFinish={"verified": True, "coreRunId": core, "finishStatus": "completed"})
        receipt = base / "finish.json"
        sub._write_atomic(receipt, dict(schema_version=1, project=str(work), run_id=core,
                                        hq_run_id=f"hqrun-{key}", verdict="passed", failures=[]))
        if merge_to_main:
            git("merge", "-q", "--ff-only", tip)
        return git, work, tip, row, status_path, receipt

    def test_start_records_optional_metadata_and_keeps_legacy_compatible(self):
        # Legacy start without metadata writes no new keys
        legacy = self.cli("start", "--for", self.item, "--runtime", "codex",
                          "--brief-file", "-", "--wait", "0", stdin="plain work")
        legacy_doc = sub._read(self.folder / f"{legacy['reqId']}.json")
        self.assertFalse({"requirementOrder", "label", "dependsOnRunId"} & set(legacy_doc))

        # Step 1 with requirementOrder + label (normalizes extra whitespace)
        step1 = self.cli("start", "--for", self.item, "--runtime", "codex",
                         "--requirement-order", "1", "--label", "  1단계   스키마 추가  ",
                         "--brief-file", "-", "--wait", "0", stdin="step 1 brief")
        step1_doc = sub._read(self.folder / f"{step1['reqId']}.json")
        self.assertEqual(1, step1_doc["requirementOrder"])
        self.assertEqual("1단계 스키마 추가", step1_doc["label"])
        self.assertNotIn("dependsOnRunId", step1_doc)

        # Once verified predecessor hqrun-a exists, Step 2 with --depends-on succeeds
        self.worker("a", requirementOrder=1, label="1단계 스키마 추가")
        step2 = self.cli("start", "--for", self.item, "--runtime", "codex",
                         "--requirement-order", "2", "--label", "2단계 투영 연결",
                         "--depends-on", "hqrun-a", "--brief-file", "-", "--wait", "0", stdin="step 2 brief")
        step2_doc = sub._read(self.folder / f"{step2['reqId']}.json")
        self.assertEqual(2, step2_doc["requirementOrder"])
        self.assertEqual("2단계 투영 연결", step2_doc["label"])
        self.assertEqual("hqrun-a", step2_doc["dependsOnRunId"])

    def test_start_depends_on_allows_verified_successor_chains(self):
        # 1) --replaces verified successor chain (hqrun-a failed -> hqrun-b verified done)
        a_row, a_status, _ = self.worker("a", "failed", requirementOrder=1, label="1단계")
        self.update(a_status, continuedBy="hqrun-b")
        self.worker("b", "done", replacesRunId="hqrun-a", requirementOrder=1, label="1단계")
        # Both root id (hqrun-a) and verified tail id (hqrun-b) are accepted
        for dep in ("hqrun-a", "hqrun-b"):
            res = self.cli("start", "--for", self.item, "--runtime", "codex",
                           "--requirement-order", "2", "--label", "2단계", "--depends-on", dep,
                           "--brief-file", "-", "--wait", "0", stdin=f"after {dep}")
            doc = sub._read(self.folder / f"{res['reqId']}.json")
            self.assertEqual(dep, doc["dependsOnRunId"])

        # 2) Multi-hop followup + replaces chain (hqrun-c unverified -> hqrun-d stopped -> hqrun-e verified done)
        _, c_status, _ = self.worker("c", "done")
        self.update(c_status, closeout="unverified", coreFinish={"verified": False}, continuedBy="hqrun-d")
        _, d_status, _ = self.worker("d", "stopped", previousRunId="hqrun-c")
        self.update(d_status, continuedBy="hqrun-e")
        self.worker("e", "done", replacesRunId="hqrun-d")
        res = self.cli("start", "--for", self.item, "--runtime", "codex",
                       "--depends-on", "hqrun-c", "--brief-file", "-", "--wait", "0", stdin="after chain")
        self.assertEqual("hqrun-c", sub._read(self.folder / f"{res['reqId']}.json")["dependsOnRunId"])

    def test_start_depends_on_rejects_unverified_fake_done_missing_foreign_and_pending(self):
        # Foreign request run (even though verified done!)
        other = "leadreq-other"
        sub._write_atomic(self.inbox / f"{other}.json", {"schema": 1, "id": other, "request": "other"})
        self.worker("foreign", "done", item=other)

        # Pending unstarted request and orphan status.json without processed receipt
        sub._write_atomic(self.folder / "subreq-pending.json", {"reqId": "subreq-pending", "inboxId": self.item})
        sub._write_atomic(self.hq / "runs/hqrun-orphan/status.json", {
            "runId": "hqrun-orphan", "inboxId": self.item, "state": "done", "origin": "lead_sub",
            "closeout": "finished", "coreFinish": {"verified": True},
        })

        before_files = sorted(p.name for p in self.folder.iterdir())
        for bad_dep in ("hqrun-missing", "hqrun-foreign", "hqrun-orphan", "subreq-pending"):
            with self.subTest(bad_dep=bad_dep):
                self.cli("start", "--for", self.item, "--runtime", "codex",
                         "--depends-on", bad_dep, "--brief-file", "-", "--wait", "0",
                         stdin="blocked", expect_code=1)
        self.assertEqual(before_files, sorted(p.name for p in self.folder.iterdir()))

        # Fake done, unverified closeout, blocked finish, NOT FINISHED, failed, running, permission_needed, etc.
        a_row, a_status, a_receipt = self.worker("a", "done")
        saved_status = a_status.read_bytes()
        saved_receipt = a_receipt.read_bytes()
        bad_status_mutations = [
            dict(state="running"),
            dict(state="starting"),
            dict(state="queued"),
            dict(state="paused"),
            dict(state="failed"),
            dict(state="stopped"),
            dict(state="superseded"),
            dict(state="permission_needed"),
            dict(state="decision_needed"),
            dict(closeout=None, coreFinish=None),  # plain fake done!
            dict(closeout="unverified"),
            dict(closeout="not_finished"),
            dict(coreFinish={"verified": False}),
            dict(coreFinish={"verified": True, "finishStatus": "blocked"}),
            dict(coreFinish={"verified": True, "finishStatus": "interrupted"}),
            dict(summary="NOT FINISHED: partial work only"),
        ]
        for mutation in bad_status_mutations:
            with self.subTest(mutation=mutation):
                self.update(a_status, **mutation)
                self.cli("start", "--for", self.item, "--runtime", "codex",
                         "--depends-on", "hqrun-a", "--brief-file", "-", "--wait", "0",
                         stdin="should refuse", expect_code=1)
                a_status.write_bytes(saved_status)

        # final.json starting with NOT FINISHED
        final_path = a_status.with_name("final.json")
        sub._write_atomic(final_path, {"runId": "hqrun-a", "answer": "  NOT FINISHED: tests skipped"})
        self.cli("start", "--for", self.item, "--runtime", "codex",
                 "--depends-on", "hqrun-a", "--brief-file", "-", "--wait", "0", stdin="x", expect_code=1)
        final_path.unlink()

        # Tampered finish.json (verdict, failures, missed_gates, mismatched ids)
        for mutation in (dict(verdict="failed"), dict(failures=["lint"]), dict(missed_gates=["tests"]),
                         dict(hq_run_id="hqrun-other"), dict(run_id="b" * 32)):
            with self.subTest(receipt_mutation=mutation):
                self.update(a_receipt, **mutation)
                self.cli("start", "--for", self.item, "--runtime", "codex",
                         "--depends-on", "hqrun-a", "--brief-file", "-", "--wait", "0", stdin="x", expect_code=1)
                a_receipt.write_bytes(saved_receipt)

        # Pending permission wait (approval bypass) and corrupt permission.json
        perm_path = a_status.with_name("permission.json")
        sub._write_atomic(perm_path, {"id": "p1", "state": "waiting"})
        self.cli("start", "--for", self.item, "--runtime", "codex",
                 "--depends-on", "hqrun-a", "--brief-file", "-", "--wait", "0", stdin="x", expect_code=1)
        perm_path.write_text("{corrupt")
        self.cli("start", "--for", self.item, "--runtime", "codex",
                 "--depends-on", "hqrun-a", "--brief-file", "-", "--wait", "0", stdin="x", expect_code=1)
        perm_path.unlink()

        # Pending successor reservation or pending followup request
        succ = self.folder / ".hqrun-a.successor"
        sub._write_atomic(succ, {})
        self.cli("start", "--for", self.item, "--runtime", "codex",
                 "--depends-on", "hqrun-a", "--brief-file", "-", "--wait", "0", stdin="x", expect_code=1)
        succ.unlink()
        pend = self.folder / "subreq-follow-pending.json"
        sub._write_atomic(pend, {"reqId": "subreq-follow-pending", "inboxId": self.item, "previousRunId": "hqrun-a"})
        self.cli("start", "--for", self.item, "--runtime", "codex",
                 "--depends-on", "hqrun-a", "--brief-file", "-", "--wait", "0", stdin="x", expect_code=1)
        pend.unlink()

        # Failed predecessor with running/unverified successor still refused
        self.update(a_status, state="failed", continuedBy="hqrun-b")
        _, b_status, _ = self.worker("b", "running", replacesRunId="hqrun-a")
        self.cli("start", "--for", self.item, "--runtime", "codex",
                 "--depends-on", "hqrun-a", "--brief-file", "-", "--wait", "0", stdin="x", expect_code=1)
        self.update(b_status, state="done", closeout="unverified", coreFinish={"verified": False})
        self.cli("start", "--for", self.item, "--runtime", "codex",
                 "--depends-on", "hqrun-a", "--brief-file", "-", "--wait", "0", stdin="x", expect_code=1)
        # Once successor verifies, it succeeds
        self.update(b_status, state="done", closeout="finished", coreFinish={"verified": True, "finishStatus": "completed"})
        res = self.cli("start", "--for", self.item, "--runtime", "codex",
                       "--depends-on", "hqrun-a", "--brief-file", "-", "--wait", "0", stdin="ok now")
        self.assertEqual("hqrun-a", sub._read(self.folder / f"{res['reqId']}.json")["dependsOnRunId"])

    def test_approved_main_integration_gate_and_no_authority_inheritance(self):
        git, work, tip, row, status_path, _ = self.git_repo_with_worktree("a", merge_to_main=False)
        # Predecessor approved for main integration but NOT yet merged -> refused!
        self.cli("start", "--for", self.item, "--runtime", "codex",
                 "--depends-on", "hqrun-a", "--brief-file", "-", "--wait", "0", stdin="too early", expect_code=1)
        # Remote-only origin/main fallback -> still refused!
        with patch.object(sub, "_target_main_ref", return_value=("refs/remotes/origin/main", tip)):
            self.cli("start", "--for", self.item, "--runtime", "codex",
                     "--depends-on", "hqrun-a", "--brief-file", "-", "--wait", "0", stdin="remote only", expect_code=1)
        # Non-bool approvedMainIntegration tampering -> refused!
        self.update(row, approvedMainIntegration="true")
        self.cli("start", "--for", self.item, "--runtime", "codex",
                 "--depends-on", "hqrun-a", "--brief-file", "-", "--wait", "0", stdin="tampered", expect_code=1)
        self.update(row, approvedMainIntegration=True)

        # Merge to local refs/heads/main -> now allowed, and dependent NEVER inherits authority!
        git("merge", "-q", "--ff-only", tip)
        res = self.cli("start", "--for", self.item, "--runtime", "codex",
                       "--requirement-order", "2", "--label", "2단계", "--depends-on", "hqrun-a",
                       "--brief-file", "-", "--wait", "0", stdin="after main merge")
        doc = sub._read(self.folder / f"{res['reqId']}.json")
        self.assertEqual("hqrun-a", doc["dependsOnRunId"])
        for forbidden in ("approvedEffect", "requestedEffect", "approvedMainIntegration",
                          "approvedPath", "approvedDiscard", "allowRawAgents", "ownerOverride"):
            self.assertNotIn(forbidden, doc)

        # Also works after worktree retirement with pinned retired-finish.json!
        retired = sub.retire_finished_checkout(self.project, "hqrun-a")
        self.assertTrue(retired["worktreeRemoved"])
        self.assertFalse(work.exists())
        res2 = self.cli("start", "--for", self.item, "--runtime", "codex",
                        "--depends-on", "hqrun-a", "--brief-file", "-", "--wait", "0", stdin="after retirement")
        self.assertEqual("hqrun-a", sub._read(self.folder / f"{res2['reqId']}.json")["dependsOnRunId"])

    def test_replaces_and_followup_preserve_metadata_and_block_cycles_and_authority_copy(self):
        self.worker("a", "done", requirementOrder=1, label="1단계")
        authority = dict(approvedEffect="destructive", requestedEffect="destructive",
                         approvedMainIntegration=True, approvedDiscard=["x"], approvedPath="/tmp/x",
                         allowRawAgents=True, ownerOverride=True)
        b_row, b_status, _ = self.worker("b", "failed", isolation="worktree", requirementOrder=2, label="2단계",
                                         dependsOnRunId="hqrun-a", **authority)

        # 1) --replaces preserves requirementOrder/label/dependsOnRunId without copying any authority!
        rep = self.cli("start", "--for", self.item, "--replaces", "hqrun-b", "--runtime", "codex",
                       "--brief-file", "-", "--wait", "0", stdin="retry 2")
        rep_path = self.folder / f"{rep['reqId']}.json"
        rep_doc = sub._read(rep_path)
        self.assertEqual(("hqrun-b", 2, "2단계", "hqrun-a"),
                         (rep_doc["replacesRunId"], rep_doc["requirementOrder"], rep_doc["label"], rep_doc["dependsOnRunId"]))
        self.assertFalse(set(rep_doc) & set(authority))
        rep_path.unlink()

        # 2) --replaces can override label while preserving requirementOrder & dependsOnRunId, and blocks self-cycle
        self.cli("start", "--for", self.item, "--replaces", "hqrun-b", "--depends-on", "hqrun-b",
                 "--runtime", "codex", "--brief-file", "-", "--wait", "0", stdin="self cycle", expect_code=1)
        rep2 = self.cli("start", "--for", self.item, "--replaces", "hqrun-b", "--label", "2단계 재시도",
                        "--runtime", "codex", "--brief-file", "-", "--wait", "0", stdin="retry 2b")
        rep2_path = self.folder / f"{rep2['reqId']}.json"
        rep2_doc = sub._read(rep2_path)
        self.assertEqual((2, "2단계 재시도", "hqrun-a"),
                         (rep2_doc["requirementOrder"], rep2_doc["label"], rep2_doc["dependsOnRunId"]))
        rep2_path.unlink()

        # 3) followup preserves metadata, allows override, blocks self-cycle without closing decision_needed!
        self.update(b_status, state="decision_needed")
        self.cli("followup", "--run", "hqrun-b", "--depends-on", "hqrun-b",
                 "--brief-file", "-", "--wait", "0", stdin="self dep", expect_code=1)
        self.assertEqual("decision_needed", sub._read(b_status)["state"], "refused followup must not close decision")

        # Transitive cycle via followup (a depends on b? try making a's followup depend on b while b depends on a!)
        self.update(b_status, state="done")
        self.cli("followup", "--run", "hqrun-a", "--depends-on", "hqrun-b",
                 "--brief-file", "-", "--wait", "0", stdin="cycle a->b->a", expect_code=1)

        # Valid followup preserves requirementOrder/label/dependsOnRunId and overrides label
        foll = self.cli("followup", "--run", "hqrun-b", "--label", "2단계 후속",
                        "--brief-file", "-", "--wait", "0", stdin="continue")
        foll_path = self.folder / f"{foll['reqId']}.json"
        foll_doc = sub._read(foll_path)
        self.assertEqual((2, "2단계 후속", "hqrun-a"),
                         (foll_doc["requirementOrder"], foll_doc["label"], foll_doc["dependsOnRunId"]))
        self.assertFalse(set(foll_doc) & set(authority))
        foll_path.unlink()

        # Inherited dependsOnRunId is re-verified on followup: if predecessor breaks, followup refuses!
        a_status = self.hq / "runs/hqrun-a/status.json"
        self.update(a_status, closeout="unverified", coreFinish={"verified": False})
        self.cli("followup", "--run", "hqrun-b", "--brief-file", "-", "--wait", "0",
                 stdin="inherited broken dep", expect_code=1)

    def test_inbox_goals_multi_root_retries_plan_updates_and_no_arbitrary_matching(self):
        # Step 1 root failed -> retried by hqrun-a2 (verified done)
        _, a_status, _ = self.worker("a", "failed", requirementOrder=1, label="초기 1단계")
        self.update(a_status, continuedBy="hqrun-a2")
        self.worker("a2", "done", replacesRunId="hqrun-a", requirementOrder=1, label="1단계 스키마")

        # Update plan incrementally with --more-planned (carries explicit sub-request metadata automatically)
        plan1 = self.cli("inbox-goals", "--id", self.item, "--root", "hqrun-a", "--more-planned")
        self.assertEqual(["hqrun-a"], plan1["rootRunIds"])
        self.assertTrue(plan1["morePlanned"])
        self.assertEqual([{"rootRunId": "hqrun-a", "requirementOrder": 1, "label": "1단계 스키마"}], plan1["items"])

        # Step 2 started depending on hqrun-a (verified via hqrun-a2!), Step 3 unannotated (NO arbitrary matching!)
        self.worker("b", "running", requirementOrder=2, label="2단계 투영", dependsOnRunId="hqrun-a")
        self.worker("c", "done")

        # Multi-root plan update: update label on hqrun-a, keep hqrun-b from sub-requests, leave hqrun-c unmapped!
        plan2 = self.cli(
            "inbox-goals", "--id", self.item,
            "--root", "hqrun-a", "--label", "1단계 스키마 확정",
            "--root", "hqrun-b",
            "--root", "hqrun-c",
            "--complete",
        )
        self.assertEqual(["hqrun-a", "hqrun-b", "hqrun-c"], plan2["rootRunIds"])
        self.assertEqual([
            {"rootRunId": "hqrun-a", "requirementOrder": 1, "label": "1단계 스키마 확정"},
            {"rootRunId": "hqrun-b", "requirementOrder": 2, "label": "2단계 투영", "dependsOnRunId": "hqrun-a"},
            {"rootRunId": "hqrun-c"},
        ], plan2["items"])
        # While hqrun-b is still running, eligibility is held
        self.assertFalse(self.cli("inbox-eligibility", "--id", self.item)["eligible"])

        # Once hqrun-b finishes verified, eligibility and auto-done succeed!
        self.update(self.hq / "runs/hqrun-b/status.json", state="done")
        self.assertTrue(self.cli("inbox-eligibility", "--id", self.item)["eligible"])
        closed = self.cli("inbox-auto-done", "--id", self.item, "--summary", "all verified")
        self.assertTrue(closed["done"])

        # Confirm exact Control ee25112 contract fields remain intact on .goals.json
        saved_plan = sub._read(self.goals_path)
        self.assertEqual(plan2, saved_plan)

    def test_inbox_goals_rejects_cycles_foreign_missing_fake_done_and_tampering(self):
        other = "leadreq-other"
        sub._write_atomic(self.inbox / f"{other}.json", {"schema": 1, "id": other, "request": "other"})
        self.worker("foreign", "done", item=other)
        self.worker("a", "done")
        self.worker("b", "done")
        self.worker("c", "done")

        # Self-cycle, 2-hop cycle, 3-hop cycle, cross-retry-chain cycle, missing dep, foreign dep, foreign root
        for bad_args in (
            ("--root", "hqrun-a", "--depends-on", "hqrun-a", "--complete"),
            ("--root", "hqrun-a", "--depends-on", "hqrun-b", "--root", "hqrun-b", "--depends-on", "hqrun-a", "--complete"),
            ("--root", "hqrun-a", "--depends-on", "hqrun-c", "--root", "hqrun-b", "--depends-on", "hqrun-a",
             "--root", "hqrun-c", "--depends-on", "hqrun-b", "--complete"),
            ("--root", "hqrun-a", "--depends-on", "hqrun-missing", "--complete"),
            ("--root", "hqrun-a", "--depends-on", "hqrun-foreign", "--complete"),
            ("--root", "hqrun-foreign", "--complete"),
            ("--root", "hqrun-missing", "--requirement-order", "1", "--complete"),
            ("--root", "hqrun-b", "--depends-on", "hqrun-a", "--complete"),  # dep root omitted from --complete
            ("--requirement-order", "1", "--more-planned"),  # metadata without --root
            ("--requirement-order", "1", "--root", "hqrun-a", "--root", "hqrun-b", "--complete"),  # ambiguous leading meta
            ("--root", "hqrun-a", "--requirement-order", "0", "--complete"),
            ("--root", "hqrun-a", "--requirement-order", "100", "--complete"),
            ("--root", "hqrun-a", "--label", "   ", "--complete"),
            ("--root", "hqrun-a", "--label", "TOKEN=secret", "--complete"),
            ("--root", "hqrun-a", "--label", "x" * 101, "--complete"),
            ("--root", "hqrun-a", "--requirement-order", "1", "--requirement-order", "2", "--complete"),
        ):
            with self.subTest(bad_args=bad_args):
                self.cli("inbox-goals", "--id", self.item, *bad_args, expect_code=1)

        # Cycle across retry chains: a1->a2 depends on b2, b1->b2 depends on a2
        self.update(self.hq / "runs/hqrun-a/status.json", state="failed", continuedBy="hqrun-a2")
        self.worker("a2", "done", replacesRunId="hqrun-a")
        self.update(self.hq / "runs/hqrun-b/status.json", state="failed", continuedBy="hqrun-b2")
        self.worker("b2", "done", replacesRunId="hqrun-b")
        self.cli(
            "inbox-goals", "--id", self.item,
            "--root", "hqrun-a", "--depends-on", "hqrun-b2",
            "--root", "hqrun-b", "--depends-on", "hqrun-a2",
            "--complete", expect_code=1,
        )

        # Multi-root explicit single-command binding + post-hoc tampering rejected by eligibility/auto-done/inbox-done
        self.cli(
            "inbox-goals", "--id", self.item,
            "--root", "hqrun-a", "--requirement-order", "1", "--label", "1단계",
            "--root", "hqrun-b", "--requirement-order", "2", "--label", "2단계", "--depends-on", "hqrun-a2",
            "--root", "hqrun-c", "--requirement-order", "2", "--label", "2단계 병렬",
            "--complete",
        )
        self.assertTrue(self.cli("inbox-eligibility", "--id", self.item)["eligible"])

        saved_plan = self.goals_path.read_bytes()
        for bad_items in (
            [{"rootRunId": "hqrun-a", "dependsOnRunId": "hqrun-b"},
             {"rootRunId": "hqrun-b", "dependsOnRunId": "hqrun-a"}],
            [{"rootRunId": "hqrun-a", "requirementOrder": True}],
            [{"rootRunId": "hqrun-a", "extra": 1}],
            [{"rootRunId": "hqrun-a", "dependsOnRunId": "hqrun-foreign"}],
            [{"rootRunId": "hqrun-unknown", "requirementOrder": 1}],
            "not-a-list",
        ):
            with self.subTest(bad_items=bad_items):
                self.update(self.goals_path, items=bad_items)
                self.assertFalse(self.cli("inbox-eligibility", "--id", self.item)["eligible"])
                self.assertFalse(self.cli("inbox-auto-done", "--id", self.item, "--summary", "ok")["done"])
                with self.assertRaises(ValueError):
                    sub.mark_inbox_done(self.project, self.item, summary="manual", record_only=True)
                self.goals_path.write_bytes(saved_plan)

        # Legacy inbox-goals without any metadata omits "items"
        self.goals_path.unlink()
        legacy_plan = self.cli("inbox-goals", "--id", self.item, "--root", "hqrun-a", "--root", "hqrun-b",
                               "--root", "hqrun-c", "--complete")
        self.assertNotIn("items", legacy_plan)
        self.assertTrue(self.cli("inbox-eligibility", "--id", self.item)["eligible"])

    def test_pretool_leader_command_admission_positive_and_negative(self):
        from test_claude_pretool_gate import _opt_in_project, _require_linked_worktree

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = _opt_in_project(base / "lead-repo")
            _require_linked_worktree(target)
            hq = target / ".moru/hq"
            hq.mkdir()
            (hq / "owner.json").write_text(json.dumps(
                {"schema": 1, "kind": "leader", "state": "running", "sessionId": "lead-seq"}
            ))
            registry = base / "projects.json"
            registry.write_text(json.dumps({"projects": [{"root": str(target)}]}))
            cli = ROOT / "scripts/agent_sub_run.py"
            prefix = shlex.join(["python3", str(cli), "--project", str(target)])

            allowed = (
                f"{prefix} start --for leadreq-1 --runtime codex --requirement-order 1 "
                "--label '1단계 스키마' --brief-file - <<'EOF'\nstep 1\nEOF",
                f"{prefix} start --for leadreq-1 --runtime codex --requirement-order 2 "
                "--label '2단계 투영' --depends-on hqrun-1a --brief-file - <<'EOF'\nstep 2\nEOF",
                f"{prefix} followup --run hqrun-2a --requirement-order 2 --label '2단계 재시도' "
                "--depends-on hqrun-1a --brief-file - <<'EOF'\nretry\nEOF",
                f"{prefix} inbox-goals --id leadreq-1 --root hqrun-1a --requirement-order 1 --label '1단계' --more-planned",
                f"{prefix} inbox-goals --id leadreq-1 --root hqrun-1a --requirement-order 1 --label '1단계' "
                "--root hqrun-2a --requirement-order 2 --label '2단계' --depends-on hqrun-1a --complete",
            )
            rejected = (
                f"{prefix} start --runtime codex --requirement-order 1 --brief-file - <<'EOF'\nno for\nEOF",
                f"{prefix} start --for leadreq-1 --runtime codex --requirement-order 0 --brief-file - <<'EOF'\nzero\nEOF",
                f"{prefix} start --for leadreq-1 --runtime codex --requirement-order 100 --brief-file - <<'EOF'\nbig\nEOF",
                f"{prefix} start --for leadreq-1 --runtime codex --depends-on ../bad --brief-file - <<'EOF'\nbad\nEOF",
                f"{prefix} start --for leadreq-1 --runtime codex --label 'API_KEY=secret' --brief-file - <<'EOF'\nsec\nEOF",
                f"{prefix} start --for leadreq-1 --runtime codex --label \"$(touch x)\" --brief-file - <<'EOF'\nexp\nEOF",
                f"{prefix} start --for leadreq-1 --runtime codex --allow-raw-agents --requirement-order 1 --brief-file - <<'EOF'\nraw\nEOF",
                f"{prefix} followup --run hqrun-1a --depends-on hqrun-1a --brief-file - <<'EOF'\nself\nEOF",
                f"{prefix} inbox-eligibility --id leadreq-1 --requirement-order 1",
                f"{prefix} inbox-goals --id leadreq-1 --requirement-order 1 --root hqrun-1a --root hqrun-2a --complete",
                f"{prefix} inbox-goals --id leadreq-1 --root hqrun-1a --depends-on hqrun-1a --complete",
                f"{prefix} inbox-goals --id leadreq-1 --root hqrun-1a --label 'TOKEN=abc' --complete",
                f"{prefix} inbox-goals --id leadreq-1 --root hqrun-1a --approved-effect git_write --complete",
                f"{prefix} inbox-goals --id leadreq-1 --root hqrun-1a --label --complete",
            )
            with patch.dict(os.environ, {"MORU_PROJECT_REGISTRY": str(registry), "MORU_SESSION_ID": "lead-seq"}):
                for cmd in allowed:
                    with self.subTest(allowed=cmd):
                        self.assertEqual(("hq_lead_control", target.resolve()), lead_cmd.hq_lead_effect(cmd, cwd=target))
                for cmd in rejected:
                    with self.subTest(rejected=cmd):
                        self.assertIsNone(lead_cmd.hq_lead_effect(cmd, cwd=target))


if __name__ == "__main__":
    unittest.main()
