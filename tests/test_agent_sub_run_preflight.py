"""Tests for HQ sub-run target separation and session-bound Moru preflight."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agent_sub_run as sub  # noqa: E402
import agent_sub_run_preflight as preflight  # noqa: E402


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("# test\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


class SubRunTargetRequestTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.project = base / "requesting"
        self.target = base / "target"
        self.project.mkdir()
        self.target.mkdir()
        self.hq = self.project / ".moru" / "hq"

    def _accept_first(self, run_id="hqrun-1"):
        def worker():
            folder = self.hq / "sub-requests"
            for _ in range(200):
                reqs = [p for p in folder.glob("subreq-*.json")
                        if not p.name.endswith((".processed.json", ".failed.json"))] if folder.is_dir() else []
                if reqs:
                    stem = reqs[0].name[:-len(".json")]
                    (folder / f"{stem}.processed.json").write_text(
                        json.dumps({"runId": run_id, "targetRepo": str(self.target)}), encoding="utf-8"
                    )
                    return
                time.sleep(0.02)
        t = threading.Thread(target=worker)
        t.start()
        self.addCleanup(t.join)

    def test_request_sub_run_writes_requesting_project_and_target_separately(self):
        self._accept_first()
        res = sub.request_sub_run(
            self.project, "claude", "Update member repo.",
            target=self.target, requested_effect="local_write",
            environ={}, wait_seconds=3, poll=0.02,
        )
        self.assertEqual("accepted", res["state"])
        saved = json.loads((self.hq / "sub-requests" / f"{res['reqId']}.json").read_text(encoding="utf-8"))
        self.assertEqual(str(self.project), saved["requestingProject"])
        self.assertEqual(str(self.target), saved["targetRepo"])
        self.assertEqual("local_write", saved["requestedEffect"])
        self.assertNotIn("approvedEffect", saved)

    def test_lead_routes_approved_upload_as_new_isolated_request(self):
        self._accept_first()
        result = sub.request_sub_run(
            self.project, "codex", "Upload approved fixture build 42 to TestFlight only.",
            target=self.target, command="release", requested_effect="external_write",
            approved_effect="external_write", environ={}, wait_seconds=3, poll=0.02,
        )
        record = json.loads((self.hq / "sub-requests" / f"{result['reqId']}.json").read_text())
        self.assertEqual("release", record["moruCommand"])
        self.assertEqual("worktree", record["isolation"])
        self.assertEqual(str(self.target), record["targetRepo"])
        self.assertEqual("external_write", record["requestedEffect"])
        self.assertEqual("external_write", record["approvedEffect"])
        self.assertNotIn("previousRunId", record)

    def test_request_sub_run_refuses_unapproved_or_widened_effects(self):
        with self.assertRaisesRegex(ValueError, "readonly sub run cannot request"):
            sub.request_sub_run(self.project, "claude", "Check", isolation="readonly", requested_effect="local_write")
        with self.assertRaisesRegex(ValueError, "requires explicit --approved-effect"):
            sub.request_sub_run(self.project, "claude", "Commit", requested_effect="git_write")
        with self.assertRaisesRegex(ValueError, "cannot widen"):
            sub.request_sub_run(
                self.project, "claude", "Edit",
                requested_effect="local_write", approved_effect="git_write",
            )

    def test_followup_preserves_target_without_inheriting_prior_approved_effect(self):
        run_dir = self.hq / "runs" / "hqrun-prev"
        run_dir.mkdir(parents=True)
        (run_dir / "status.json").write_text(json.dumps({
            "runId": "hqrun-prev", "origin": "lead_sub", "runtime": "claude",
            "state": "done", "sessionId": "sess-1",
        }), encoding="utf-8")
        sub_dir = self.hq / "sub-requests"
        sub_dir.mkdir(parents=True)
        (sub_dir / "subreq-prev.processed.json").write_text(json.dumps({
            "reqId": "subreq-prev", "runId": "hqrun-prev", "runtime": "claude",
            "isolation": "worktree", "targetRepo": str(self.target),
            "requestedEffect": "git_write", "approvedEffect": "git_write",
        }), encoding="utf-8")
        self._accept_first(run_id="hqrun-next")
        brief = "Follow up check\r\n" + "한🙂" * 2000
        res = sub.request_followup(self.project, "hqrun-prev", brief, environ={}, wait_seconds=3, poll=0.02)
        saved = json.loads((sub_dir / f"{res['reqId']}.json").read_text(encoding="utf-8"))
        self.assertEqual({"originalBytes": len(brief.encode()), "injectedBytes": len(saved["prompt"].encode())},
                         saved["contextUsage"])
        self.assertLessEqual(saved["contextUsage"]["injectedBytes"], 8192)
        self.assertEqual(str(self.project), saved["requestingProject"])
        self.assertEqual(str(self.target), saved["targetRepo"])
        self.assertNotIn("approvedEffect", saved, "follow-up must never inherit approvedEffect from earlier run")
        self.assertNotIn("requestedEffect", saved)
        self.assertNotIn("allowRawAgents", saved)

    def test_request_sub_run_allow_raw_agents_from_owner_and_hq_runs(self):
        self._accept_first()
        res = sub.request_sub_run(
            self.project, "codex", "Benchmark Codex without Moru.",
            allow_raw_agents=True, environ={}, wait_seconds=3, poll=0.02,
        )
        self.assertEqual("accepted", res["state"])
        saved = json.loads((self.hq / "sub-requests" / f"{res['reqId']}.json").read_text(encoding="utf-8"))
        self.assertTrue(saved.get("allowRawAgents"))

        # An HQ-started run may grant it too (owner approved 2026-12-19).
        for env_key in ("MORU_HQ_ATTEMPT_RUN_ID", "MORU_HQ_SUB_REQUEST_ID"):
            with self.subTest(env_key=env_key):
                res = sub.request_sub_run(self.project, "codex", "Benchmark.", allow_raw_agents=True,
                                          environ={env_key: "hq-1"}, wait_seconds=0)
                saved = json.loads((self.hq / "sub-requests" / f"{res['reqId']}.json").read_text(encoding="utf-8"))
                self.assertTrue(saved.get("allowRawAgents"))

    def test_land_run_applies_patch_to_target_repo_when_worktree_lives_in_target(self):
        _init_git_repo(self.target)
        req_id = "subreq-land-target"
        work_dir = self.target / ".moru" / "worktrees" / f"hq-{req_id}"
        subprocess.run(
            ["git", "worktree", "add", "-b", f"hq/{req_id}", str(work_dir), "HEAD"],
            cwd=self.target, check=True, capture_output=True,
        )
        (work_dir / "hello.txt").write_text("from target worktree\n", encoding="utf-8")
        run_dir = self.hq / "runs" / "hqrun-land-1"
        run_dir.mkdir(parents=True)
        (run_dir / "status.json").write_text(json.dumps({
            "runId": "hqrun-land-1", "origin": "lead_sub", "runtime": "claude", "state": "done",
        }), encoding="utf-8")
        sub_dir = self.hq / "sub-requests"
        sub_dir.mkdir(parents=True)
        (sub_dir / f"{req_id}.processed.json").write_text(json.dumps({
            "reqId": req_id, "runId": "hqrun-land-1", "targetRepo": str(self.target),
            "workDir": str(work_dir), "branch": f"hq/{req_id}",
        }), encoding="utf-8")

        landed = sub.land_run(self.project, "hqrun-land-1", remove=True)
        self.assertTrue(landed["landed"])
        self.assertTrue(landed["worktreeRemoved"])
        self.assertEqual("from target worktree\n", (self.target / "hello.txt").read_text(encoding="utf-8"))
        self.assertFalse((self.project / "hello.txt").exists())


class SubRunRouteDefaultTests(unittest.TestCase):
    def test_readonly_analysis_keeps_read_ceiling(self):
        self.assertEqual(("analysis", "read", "read"),
                         preflight._resolve_effects("readonly", None, None, "analysis"))
        with self.assertRaisesRegex(ValueError, "cannot approve"):
            preflight._resolve_effects("readonly", None, "local_write", "analysis")

    def test_an_approved_deletion_starts_the_cleanup_route_and_other_writes_stay_feature(self):
        self.assertEqual(("cleanup", "destructive", "destructive"),
                         preflight._resolve_effects("worktree", "destructive", "destructive", None))
        self.assertEqual(("feature", "git_write", "git_write"),
                         preflight._resolve_effects("worktree", "git_write", "git_write", None))
        self.assertEqual(("feature", "local_write", "local_write"),
                         preflight._resolve_effects("shared", None, None, None))
        # A read-only request gets a route without a tests gate; an explicit route still wins.
        self.assertEqual(("analysis", "read", "read"),
                         preflight._resolve_effects("worktree", "read", "read", None))
        self.assertEqual(("feature", "read", "read"),
                         preflight._resolve_effects("shared", "read", None, "feature"))
        self.assertEqual(("commit", "destructive", "destructive"),
                         preflight._resolve_effects("shared", "destructive", "destructive", "commit"),
                         "an explicit route wins")
        with self.assertRaises(ValueError):
            preflight._resolve_effects("worktree", "destructive", None, None)


class SubRunPreflightTests(unittest.TestCase):
    def test_separate_release_binds_authorized_target_without_push_instructions(self):
        request = dict(requesting_project=self.requesting, target_repo=self.target,
                       work_dir=self.work_dir, rules=ROOT, runtime="codex", isolation="worktree",
                       req_id=self.req_id, command="release", requested_effect="external_write",
                       prompt="Owner approved TestFlight upload of synthetic app build 42 only, from fixture revision HEAD.",
                       session_id="release-fixture", base_env=dict(os.environ))
        with self.assertRaisesRegex(ValueError, "requires explicit approval"):
            preflight.prepare_sub_run_preflight(**request)
        request["approved_effect"] = "external_write"
        with self.assertRaisesRegex(ValueError, "target worktree"):
            preflight.prepare_sub_run_preflight(**dict(request, target_repo=self.requesting))
        bound = preflight.prepare_sub_run_preflight(**request)
        evidence = json.loads(Path(bound["evidencePath"]).read_text())
        self.assertEqual("release", evidence["route"]["command"])
        decision = evidence["route"]["request_classification"]["intent_envelope"]
        self.assertEqual("envelope", decision["authority"])
        self.assertTrue(decision["schema_valid"])
        self.assertEqual([], decision["failures"])
        self.assertEqual("external_write", decision["effective_effect"])
        self.assertEqual("release-fixture", evidence["runtime_session"]["session_id"])
        self.assertEqual(str(self.work_dir), evidence["project"])
        self.assertEqual("external_write", bound["approvedEffect"])
        self.assertIn("TestFlight", bound["prompt"])
        self.assertIn("bound release workflow", bound["prompt"])
        self.assertNotIn("--command commit", bound["prompt"])
        self.assertNotIn("publication.push", bound["prompt"])
        commit = preflight.format_worker_prompt("Commit only", dict(bound, route="commit"))
        self.assertIn("separate authorized release run", commit)

    def test_worker_header_shows_publication_sequence_only_with_external_write(self):
        handoff = dict(targetRepo="/repo", workDir="/worktree", coreRunId="abc",
                       evidencePath="/evidence/preflight.json", sessionId="xyz")
        prompt = preflight.format_worker_prompt("Publish the fix.", dict(handoff, approvedEffect="external_write"))
        steps = (
            'finish --project "<WORKTREE>" --rules "<MORU_ROOT>" --evidence "<FEATURE_EVIDENCE>"',
            '--command commit --continue-from "<FEATURE_RUN_ID>"',
            '"remaining_work":[{"checkpoint":"publication.commit"',
            '{"checkpoint":"publication.push/<REMOTE>/<BRANCH>"',
            'review --project "<WORKTREE>" --rules "<MORU_ROOT>" --evidence "<COMMIT_EVIDENCE>"',
            'finish --project "<WORKTREE>" --rules "<MORU_ROOT>" --evidence "<COMMIT_EVIDENCE>"',
            'git -C "<WORKTREE>" commit',
            'vibeguard audit . --strict',
            'git -C "<WORKTREE>" push "<REMOTE>" "HEAD:refs/heads/<BRANCH>"',
            'pending-publication settle --project "<WORKTREE>" --evidence "<COMMIT_EVIDENCE>"',
        )
        for step in steps:
            self.assertIn(step, prompt)
        positions = [prompt.index(step) for step in steps]
        self.assertEqual(sorted(positions), positions)
        for effect in ("read", "local_write", "git_write", "destructive"):
            with self.subTest(effect=effect):
                prompt = preflight.format_worker_prompt("Brief", dict(handoff, approvedEffect=effect))
                self.assertNotIn("publication.push", prompt)
                cleanup = preflight.format_worker_prompt(
                    "Brief", dict(handoff, route="cleanup", approvedEffect=effect))
                self.assertEqual(effect == "destructive", "worktree remove" in cleanup)
                self.assertEqual(effect == "destructive", "branch -d" in cleanup)
                self.assertEqual(effect == "git_write", "merge --ff-only" in prompt)
                if effect == "git_write":
                    self.assertIn("owner-approved local main integration", prompt)
                    self.assertIn("Never reuse another receipt", prompt)

    def test_read_only_worker_closes_only_its_bound_evidence_and_respects_plan_mode(self):
        base = dict(targetRepo="/repo", workDir="/repo", coreRunId="abc",
                    evidencePath="/evidence/preflight.json", sessionId="xyz", route="review")
        prompt = preflight.format_worker_prompt("Read only.", dict(base, approvedEffect="read"))
        self.assertIn("no diff", prompt)
        self.assertIn("only this run's Moru evidence", prompt)
        self.assertIn("plan mode", prompt)
        self.assertIn("do not request write access", prompt)
        self.assertNotIn("git -C", prompt)
        other = preflight.format_worker_prompt("Write.", dict(base, approvedEffect="local_write"))
        self.assertNotIn("plan mode", other)
        self.assertTrue(other.endswith("\n\nWrite."))

    def test_worker_header_reuses_target_only_for_same_directory(self):
        ops = dict(targetRepo="/repo", workDir="/repo", coreRunId="abc", evidencePath="/evidence",
                   sessionId="xyz", approvedEffect="local_write", route="test")
        self.assertIn("Do not create a worktree", preflight.format_worker_prompt("Stop server", ops))
        self.assertNotIn("Do not create a worktree", preflight.format_worker_prompt(
            "Implement", dict(ops, workDir="/repo/.moru/worktrees/job", route="feature")))
        handoff = dict(targetRepo="/repo", workDir="/repo", coreRunId="abc",
                       evidencePath="/evidence/preflight.json", sessionId="xyz",
                       rebind=True, approvedEffect="read")
        brief = "Keep the complete brief.\n한글"
        prompt = preflight.format_worker_prompt(brief, handoff)
        self.assertEqual(prompt.count("/repo"), 1)
        for value in ("cwd", "abc", "/evidence/preflight.json", "xyz", "placeholder",
                      "Approved effect: read", "review", "finish"):
            self.assertIn(value, prompt)
        self.assertTrue(prompt.endswith("\n\n" + brief))
        handoff["workDir"] = "/other"
        other = preflight.format_worker_prompt(brief, handoff)
        self.assertIn("/repo", other)
        self.assertIn("/other", other)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.requesting = base / "requesting"
        self.target = base / "target"
        self.requesting.mkdir()
        self.target.mkdir()
        _init_git_repo(self.target)
        self.req_id = "subreq-00000000-0000-4000-8000-000000000901"
        self.work_dir = self.target / ".moru" / "worktrees" / f"hq-{self.req_id}"
        subprocess.run(
            ["git", "worktree", "add", "-b", f"hq/{self.req_id}", str(self.work_dir), "HEAD"],
            cwd=self.target, check=True, capture_output=True,
        )

    def test_start_does_not_inherit_a_parent_report_destination(self):
        parent = {"MORU_HQ_RUN_ID": "parent", "MORU_HQ_ATTEMPT_RUN_ID": "prior",
                  "MORU_HQ_SUB_REQUEST_ID": "prior-request"}
        unbound = preflight._clean_start_env("codex", "new", None, None, parent)
        self.assertFalse(parent.keys() & unbound.keys())
        bound = preflight._clean_start_env("codex", "new", "child", "request", parent)
        self.assertNotIn("MORU_HQ_RUN_ID", bound)
        self.assertEqual("child", bound["MORU_HQ_ATTEMPT_RUN_ID"])
        self.assertEqual("request", bound["MORU_HQ_SUB_REQUEST_ID"])

    def test_prepare_sub_run_preflight_binds_session_target_and_strips_inherited_env(self):
        brief = "Add unit test coverage for target preflight.\nKeep this within the target checkout."
        poisoned_env = dict(os.environ)
        poisoned_env.update({
            "MORU_SESSION_ID": "inherited-parent-session",
            "MORU_RUN_ID": "inherited-parent-run",
            "CLAUDE_SESSION_ID": "inherited-claude-session",
            "MORU_WORKER_EVIDENCE": "/tmp/stale/preflight.json",
            "MORU_HQ_APPROVED_EFFECT": "destructive",
        })
        handoff = preflight.prepare_sub_run_preflight(
            requesting_project=self.requesting,
            target_repo=self.target,
            work_dir=self.work_dir,
            rules=ROOT,
            runtime="claude",
            prompt=brief,
            isolation="worktree",
            req_id=self.req_id,
            hq_run_id="hqrun-bind-1",
            session_id="sub-sess-exact-1",
            base_env=poisoned_env,
        )
        self.assertEqual("sub-sess-exact-1", handoff["sessionId"])
        self.assertEqual("local_write", handoff["approvedEffect"])
        self.assertEqual(str(self.work_dir), handoff["workDir"])
        evidence = Path(handoff["evidencePath"])
        self.assertTrue(evidence.is_file())
        self.assertIn((self.work_dir / ".moru" / "runs").resolve(), evidence.parents)
        self.assertEqual(str(evidence), handoff["env"]["MORU_SUB_RUN_EVIDENCE"])
        self.assertIn(str(evidence), handoff["prompt"])
        self.assertIn(handoff["coreRunId"], handoff["prompt"])

        payload = json.loads(evidence.read_text(encoding="utf-8"))
        self.assertEqual(brief, payload["request_intake"]["request"])
        self.assertEqual("sub-sess-exact-1", payload["runtime_session"]["session_id"])
        self.assertEqual("claude", payload["runtime_session"]["runtime"])
        self.assertEqual(str(self.work_dir), str(Path(payload["project"]).resolve()))

        registry = json.loads((self.work_dir / ".moru" / "run-registry.json").read_text(encoding="utf-8"))
        matching = [r for r in registry["runs"] if r.get("run_id") == handoff["coreRunId"]]
        self.assertEqual(1, len(matching))
        self.assertEqual("hqrun-bind-1", matching[0].get("hq_run_id"))

    def test_prepare_sub_run_preflight_readonly_starts_review_read_run(self):
        handoff = preflight.prepare_sub_run_preflight(
            requesting_project=self.requesting,
            target_repo=self.target,
            work_dir=self.target,
            rules=ROOT,
            runtime="codex",
            prompt="Audit configuration read-only.",
            isolation="readonly",
            req_id="subreq-ro-1",
            hq_run_id="hqrun-ro-1",
            session_id="sub-sess-ro-1",
        )
        self.assertEqual("read", handoff["requestedEffect"])
        self.assertEqual("read", handoff["approvedEffect"])
        self.assertEqual("review", handoff["route"])
        self.assertTrue(Path(handoff["evidencePath"]).is_file())

    def test_prepare_sub_run_preflight_negative_controls(self):
        # 1. work_dir disagrees with target_repo
        with self.assertRaisesRegex(ValueError, "work_dir.*disagrees with target worktree"):
            preflight.prepare_sub_run_preflight(
                requesting_project=self.requesting,
                target_repo=self.requesting,
                work_dir=self.work_dir,
                rules=ROOT,
                runtime="claude",
                prompt="Edit.",
                isolation="worktree",
                req_id=self.req_id,
            )
        # 2. readonly rejects mutating effect and writable route
        with self.assertRaisesRegex(ValueError, "readonly sub run cannot request"):
            preflight.prepare_sub_run_preflight(
                requesting_project=self.requesting,
                target_repo=self.target,
                work_dir=self.target,
                rules=ROOT,
                runtime="claude",
                prompt="Edit.",
                isolation="readonly",
                requested_effect="local_write",
            )
        with self.assertRaisesRegex(ValueError, "readonly sub run cannot use writable route"):
            preflight.prepare_sub_run_preflight(
                requesting_project=self.requesting,
                target_repo=self.target,
                work_dir=self.target,
                rules=ROOT,
                runtime="claude",
                prompt="Edit.",
                isolation="readonly",
                command="feature",
            )
        # 3. unapproved effect above local_write is refused
        with self.assertRaisesRegex(ValueError, "requires explicit approval"):
            preflight.prepare_sub_run_preflight(
                requesting_project=self.requesting,
                target_repo=self.target,
                work_dir=self.work_dir,
                rules=ROOT,
                runtime="claude",
                prompt="Commit.",
                isolation="worktree",
                req_id=self.req_id,
                requested_effect="git_write",
            )
        # 4. approved_effect cannot widen requested_effect
        with self.assertRaisesRegex(ValueError, "cannot widen"):
            preflight.prepare_sub_run_preflight(
                requesting_project=self.requesting,
                target_repo=self.target,
                work_dir=self.work_dir,
                rules=ROOT,
                runtime="claude",
                prompt="Edit.",
                isolation="worktree",
                req_id=self.req_id,
                requested_effect="local_write",
                approved_effect="git_write",
            )

    def test_prepare_sub_run_preflight_binds_hq_raw_agents_grant_without_stdout_token_exposure(self):
        import io
        import stat
        from contextlib import redirect_stdout
        from scripts.agent_raw_agents_grant import read_raw_agents_grant_token
        from scripts.moru_visible_workers import RAW_AGENTS_GRANT_ENV, denial as visible_denial

        brief_file = self.requesting.parent / "brief-raw.txt"
        brief_file.write_text("Run plain codex exec benchmark.", encoding="utf-8")
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = preflight.main([
                "--requesting-project", str(self.requesting),
                "--target", str(self.target),
                "--work-dir", str(self.work_dir),
                "--rules", str(ROOT),
                "--runtime", "codex",
                "--isolation", "worktree",
                "--req-id", self.req_id,
                "--hq-run-id", "hqrun-raw-1",
                "--session-id", "sub-sess-raw-1",
                "--brief-file", str(brief_file),
                "--allow-raw-agents",
            ])
        self.assertEqual(0, rc)
        raw_stdout = buf.getvalue()
        handoff = json.loads(raw_stdout)

        self.assertTrue(handoff.get("allowRawAgents"))
        self.assertNotIn(RAW_AGENTS_GRANT_ENV, handoff["env"])
        self.assertEqual("hqrun-raw-1", handoff["env"].get("MORU_HQ_ATTEMPT_RUN_ID"))

        grant_path = Path(handoff["rawAgentsGrantPath"])
        token_path = Path(handoff["rawAgentsGrantTokenFile"])
        self.assertTrue(grant_path.is_file())
        self.assertTrue(token_path.is_file())
        self.assertEqual(0o600, stat.S_IMODE(grant_path.stat().st_mode))
        self.assertEqual(0o600, stat.S_IMODE(token_path.stat().st_mode))
        # Both files live under requesting_project HQ state, outside work_dir.
        self.assertIn((self.requesting / ".moru" / "hq" / "runs" / "hqrun-raw-1").resolve(), grant_path.parents)
        self.assertNotIn(self.work_dir.resolve(), grant_path.parents)
        self.assertNotIn(self.work_dir.resolve(), token_path.parents)

        # Raw token is never emitted on preflight stdout JSON or in the handoff prompt.
        token = read_raw_agents_grant_token(token_path, consume=True)
        self.assertIsNotNone(token)
        self.assertEqual(64, len(token))
        self.assertFalse(token_path.exists())
        self.assertNotIn(token, raw_stdout)
        self.assertNotIn(token, handoff["prompt"])
        self.assertIn("Raw agent CLIs: allowed for this run", handoff["prompt"])

        # Grant record holds only digest, and worktree sub-run-binding.json carries no grant fields.
        grant_record = json.loads(grant_path.read_text(encoding="utf-8"))
        self.assertEqual(hashlib.sha256(token.encode("ascii")).hexdigest(), grant_record.get("tokenDigest"))
        self.assertNotIn(token, grant_path.read_text(encoding="utf-8"))
        marker = json.loads(
            Path(handoff["evidencePath"]).with_name("sub-run-binding.json").read_text(encoding="utf-8")
        )
        self.assertNotIn("allowRawAgents", marker)
        self.assertNotIn("rawAgentsGrantDigest", marker)

        # End-to-end check against moru_visible_workers.denial: granted session passes, other session fails.
        harness_env = {**handoff["env"], RAW_AGENTS_GRANT_ENV: token, "MORU_HARNESS_MODE": "injected"}
        self.assertIsNone(
            visible_denial(
                "Bash", {"command": "CODEX_HOME=/tmp/clean codex exec 'bench'"},
                harness_env, self.work_dir, session_id="sub-sess-raw-1",
            )
        )
        self.assertIn(
            "Moru launcher",
            visible_denial(
                "Bash", {"command": "CODEX_HOME=/tmp/clean codex exec 'bench'"},
                harness_env, self.work_dir, session_id="sub-sess-other",
            ),
        )

        # Negative control: inherited MORU_RAW_AGENTS_GRANT is stripped when allow_raw_agents=False.
        plain = preflight.prepare_sub_run_preflight(
            requesting_project=self.requesting,
            target_repo=self.target,
            work_dir=self.work_dir,
            rules=ROOT,
            runtime="codex",
            prompt="Regular sub run without raw agent grant.",
            isolation="worktree",
            req_id=self.req_id,
            hq_run_id="hqrun-raw-2",
            session_id="sub-sess-plain-1",
            base_env={**os.environ, "MORU_RAW_AGENTS_GRANT": token},
            allow_raw_agents=False,
        )
        self.assertNotIn("allowRawAgents", plain)
        self.assertNotIn("rawAgentsGrantTokenFile", plain)
        self.assertNotIn("MORU_RAW_AGENTS_GRANT", plain["env"])
        self.assertFalse((self.requesting / ".moru" / "hq" / "runs" / "hqrun-raw-2" / "raw-agents-grant.json").exists())

        # Negative control: allow_raw_agents without hq_run_id is refused.
        with self.assertRaisesRegex(ValueError, "hq-run-id"):
            preflight.prepare_sub_run_preflight(
                requesting_project=self.requesting,
                target_repo=self.target,
                work_dir=self.work_dir,
                rules=ROOT,
                runtime="codex",
                prompt="Missing hq_run_id.",
                isolation="worktree",
                req_id=self.req_id,
                session_id="sub-sess-raw-3",
                allow_raw_agents=True,
            )

    def test_start_timeout_default_override_and_concise_timeout_error(self):
        from unittest import mock

        seen_timeouts: list[float] = []
        real_run = subprocess.run

        def fake_run(argv, *args, **kwargs):
            if len(argv) >= 3 and str(argv[1]).endswith("agent-hook.py") and argv[2] == "start":
                seen_timeouts.append(kwargs["timeout"])
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"], stderr="vibeguard still scanning")
            return real_run(argv, *args, **kwargs)

        with mock.patch.object(preflight.subprocess, "run", side_effect=fake_run):
            with self.assertRaises(RuntimeError) as ctx:
                preflight.prepare_sub_run_preflight(
                    requesting_project=self.requesting,
                    target_repo=self.target,
                    work_dir=self.work_dir,
                    rules=ROOT,
                    runtime="claude",
                    prompt="Create issue on Madang.",
                    isolation="worktree",
                    req_id=self.req_id,
                    hq_run_id="hqrun-timeout-1",
                    session_id="sub-sess-timeout-1",
                    base_env={k: v for k, v in os.environ.items() if k != "MORU_SUB_RUN_START_TIMEOUT_SECONDS"},
                )
            self.assertIsInstance(ctx.exception, preflight.StartTimeout)
            self.assertIn("MORU_START_TIMEOUT retryable=true", str(ctx.exception))
            self.assertEqual([180.0], seen_timeouts)
            self.assertIn("timed out after 180s", str(ctx.exception))
            self.assertIn("vibeguard still scanning", str(ctx.exception))
            self.assertNotIn("Command '[", str(ctx.exception))

            with self.assertRaisesRegex(RuntimeError, "timed out after 240s"):
                preflight.prepare_sub_run_preflight(
                    requesting_project=self.requesting,
                    target_repo=self.target,
                    work_dir=self.work_dir,
                    rules=ROOT,
                    runtime="claude",
                    prompt="Create issue on Madang.",
                    isolation="worktree",
                    req_id=self.req_id,
                    hq_run_id="hqrun-timeout-2",
                    session_id="sub-sess-timeout-2",
                    base_env={**os.environ, "MORU_SUB_RUN_START_TIMEOUT_SECONDS": "240"},
                )
            self.assertEqual([180.0, 240.0], seen_timeouts)

            # Invalid env values fall back to the default 180s timeout.
            self.assertEqual(180.0, preflight._resolve_start_timeout(None, {"MORU_SUB_RUN_START_TIMEOUT_SECONDS": "nope"}))
            self.assertEqual(600.0, preflight._resolve_start_timeout(None, {"MORU_SUB_RUN_START_TIMEOUT_SECONDS": "9999"}))


if __name__ == "__main__":
    unittest.main()
