"""A Control-prepared sub-run preflight rebinds once to the runtime's own session, in its own cwd only."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agent_runtime_session as sessions  # noqa: E402
import agent_sub_run_preflight as preflight  # noqa: E402
from agent_sub_run_rebind import BINDING_NAME, CLAIM_NAME  # noqa: E402

PLACEHOLDER = "11111111-2222-4333-8444-555555555555"


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True)
    for args in (["init", "-b", "main"], ["config", "user.email", "t@example.com"], ["config", "user.name", "T"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("# test\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


class SubRunRebindTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.repo = base / "target"
        self.other = base / "KeyFlowVault"
        _init_git_repo(self.repo)
        _init_git_repo(self.other)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)

    def _prepare(self, repo: Path, *, runtime: str = "codex", rebind: bool = True) -> dict:
        return preflight.prepare_sub_run_preflight(
            requesting_project=repo, target_repo=repo, work_dir=repo, rules=ROOT, runtime=runtime,
            prompt="Fix the scoped bug.", isolation="shared", req_id="subreq-rebind", hq_run_id="hqrun-rebind",
            session_id=PLACEHOLDER, rebind_to_runtime_session=rebind,
        )

    def _resolve(self, project: Path, runtime: str, session_id: str, env: dict, cwd: Path) -> Path | None:
        os.chdir(cwd)
        with mock.patch.dict(os.environ, env, clear=False):
            return sessions.resolve_runtime_evidence(project, {"runtime": runtime, "session_id": session_id})

    def _session_of(self, evidence: Path) -> str:
        return json.loads(evidence.read_text(encoding="utf-8"))["runtime_session"]["session_id"]

    def test_first_hook_rebinds_to_the_reported_session_exactly_once(self):
        handoff = self._prepare(self.repo)
        evidence = Path(handoff["evidencePath"])
        self.assertTrue(handoff["rebind"])
        self.assertTrue((evidence.parent / BINDING_NAME).is_file())
        self.assertIn("placeholder", handoff["prompt"])
        env = {k: v for k, v in handoff["env"].items() if k in ("MORU_SUB_RUN_EVIDENCE", "MORU_SUB_RUN_SESSION_ID")}

        found = self._resolve(self.repo, "codex", "thread-actual", env, self.repo)
        self.assertEqual(evidence.resolve(), found.resolve())
        self.assertEqual("thread-actual", self._session_of(evidence))
        payload = json.loads(evidence.read_text(encoding="utf-8"))
        self.assertEqual({"from": PLACEHOLDER, "to": "thread-actual"}, payload["sub_run_rebind"])
        self.assertTrue((evidence.parent / CLAIM_NAME).is_file())

        # The rebound session keeps resolving; a second session can never take the run over.
        self.assertEqual(evidence.resolve(), self._resolve(self.repo, "codex", "thread-actual", env, self.repo).resolve())
        self.assertIsNone(self._resolve(self.repo, "codex", "thread-intruder", env, self.repo))
        self.assertEqual("thread-actual", self._session_of(evidence))
        self.assertIsNone(self._resolve(self.repo, "codex", PLACEHOLDER + "-x", env, self.repo))

    def test_grok_sub_run_rebinds_like_the_others(self):
        handoff = self._prepare(self.repo, runtime="grok")
        self.assertEqual("grok", handoff["runtime"])
        env = {"MORU_SUB_RUN_EVIDENCE": handoff["evidencePath"], "MORU_SUB_RUN_SESSION_ID": PLACEHOLDER}
        found = self._resolve(self.repo, "grok", "grok-session-1", env, self.repo)
        self.assertEqual(Path(handoff["evidencePath"]).resolve(), found.resolve())

    def test_existing_claim_recovers_checkpoint_for_its_original_worker_only(self):
        from agent_continuation_checkpoint import _owned_run
        from agent_run_registry import registered_run, registry_path

        handoff = self._prepare(self.repo)
        evidence = Path(handoff["evidencePath"])
        registry = registry_path(self.repo)
        payload = json.loads(registry.read_text(encoding="utf-8"))
        payload["runs"][0]["owner"] = {}
        registry.write_text(json.dumps(payload), encoding="utf-8")
        (evidence.parent / CLAIM_NAME).write_text(json.dumps({"sessionId": "worker"}), encoding="utf-8")
        env = handoff["env"]
        owner = {"pid": 123, "start_token": "worker-start"}
        with mock.patch("agent_run_registry.process_owner", return_value=owner), \
                mock.patch("agent_continuation_checkpoint.process_owner", return_value=owner):
            self.assertIsNone(self._resolve(self.repo, "codex", "intruder", env, self.repo))
            self.assertEqual({}, registered_run(self.repo, evidence)["owner"])
            self.assertEqual(evidence, self._resolve(self.repo, "codex", "worker", env, self.repo))
            self.assertEqual(owner, _owned_run(self.repo, handoff["coreRunId"])["owner"])
            self.assertEqual(1, registered_run(self.repo, evidence)["resume_generation"])

    def test_evidence_from_another_cwd_or_repo_is_rejected(self):
        handoff = self._prepare(self.other)
        evidence = Path(handoff["evidencePath"])
        env = {"MORU_SUB_RUN_EVIDENCE": str(evidence), "MORU_SUB_RUN_SESSION_ID": PLACEHOLDER}
        # The worker runs in another repo (the hqrun-a5ec5368 / KeyFlowVault case): nothing is rebound.
        self.assertIsNone(self._resolve(self.repo, "codex", "thread-actual", env, self.repo))
        # The right project, but the hook's cwd is outside it.
        self.assertIsNone(self._resolve(self.other, "codex", "thread-actual", env, self.repo))
        self.assertEqual(PLACEHOLDER, self._session_of(evidence))
        self.assertFalse((evidence.parent / CLAIM_NAME).exists())

    def test_rebind_needs_the_helper_marker_the_placeholder_and_the_same_runtime(self):
        handoff = self._prepare(self.repo, rebind=False)
        evidence = Path(handoff["evidencePath"])
        env = {"MORU_SUB_RUN_EVIDENCE": str(evidence), "MORU_SUB_RUN_SESSION_ID": PLACEHOLDER}
        self.assertFalse(json.loads((evidence.parent / BINDING_NAME).read_text(encoding="utf-8"))["rebind"])
        self.assertIsNone(self._resolve(self.repo, "codex", "thread-actual", env, self.repo))

        handoff = self._prepare(self.repo)
        evidence = Path(handoff["evidencePath"])
        wrong = {"MORU_SUB_RUN_EVIDENCE": str(evidence), "MORU_SUB_RUN_SESSION_ID": "not-the-placeholder"}
        self.assertIsNone(self._resolve(self.repo, "codex", "thread-actual", wrong, self.repo))
        env = {"MORU_SUB_RUN_EVIDENCE": str(evidence), "MORU_SUB_RUN_SESSION_ID": PLACEHOLDER}
        self.assertIsNone(self._resolve(self.repo, "claude", "thread-actual", env, self.repo))
        self.assertIsNone(self._resolve(self.repo, "codex", "thread-actual", {}, self.repo))
        self.assertEqual(PLACEHOLDER, self._session_of(evidence))


class SubRunOwnerAdoptionTests(unittest.TestCase):
    """owner_changed@/run_id: the worker, not the orchestrator that ran `start`, must own its run."""

    FOREIGN = {"pid": 2, "start_token": "foreign-orchestrator"}
    setUp = SubRunRebindTests.setUp
    _prepare = SubRunRebindTests._prepare
    _resolve = SubRunRebindTests._resolve

    def _registry(self, repo: Path) -> tuple[Path, dict]:
        from agent_state_read import registry_path
        path = registry_path(repo)
        return path, json.loads(path.read_text(encoding="utf-8"))

    def _set_owner(self, repo: Path, owner: dict, state: str | None = None) -> None:
        path, payload = self._registry(repo)
        run = payload["runs"][-1]
        run["owner"] = owner
        if state:
            run["state"] = state
        path.write_text(json.dumps(payload), encoding="utf-8")

    def _owner(self, repo: Path) -> dict:
        return self._registry(repo)[1]["runs"][-1]["owner"]

    def _worker(self, rebind: bool = False):
        handoff = self._prepare(self.repo, runtime="claude", rebind=rebind)
        evidence = Path(handoff["evidencePath"])
        env = {"MORU_SUB_RUN_EVIDENCE": str(evidence), "MORU_SUB_RUN_SESSION_ID": PLACEHOLDER}
        self._set_owner(self.repo, self.FOREIGN)
        return evidence, env

    def test_bound_worker_adopts_ownership_once_and_checkpoint_owner_check_passes(self):
        from agent_continuation_checkpoint import _owned_run, ContinuationPacketError
        from agent_run_owner import process_owner
        if not process_owner():
            self.skipTest("host cannot identify a process owner")
        evidence, env = self._worker()
        run_id = json.loads(evidence.read_text(encoding="utf-8"))["agent_run_id"]
        os.chdir(self.repo)
        with self.assertRaises(ContinuationPacketError) as refused:
            _owned_run(self.repo, run_id)
        self.assertIn("owner_changed", str(refused.exception))
        found = self._resolve(self.repo, "claude", PLACEHOLDER, env, self.repo)
        self.assertEqual(evidence.resolve(), found.resolve())
        self.assertEqual(process_owner(), self._owner(self.repo))
        self.assertEqual(run_id, _owned_run(self.repo, run_id)["run_id"])
        self.assertTrue((evidence.parent / "sub-run-owner.claim").is_file())
        # Post-adoption: preflight resume_generation must match the bumped registry generation
        # so the very next pre-tool gate lookup keeps resolving the same session.
        reg_gen = int(self._registry(self.repo)[1]["runs"][-1].get("resume_generation") or 0)
        pf_gen = int(json.loads(evidence.read_text(encoding="utf-8"))["runtime_session"].get("resume_generation") or 0)
        self.assertGreaterEqual(reg_gen, 1)
        self.assertEqual(reg_gen, pf_gen)
        resolved_again = self._resolve(self.repo, "claude", PLACEHOLDER, env, self.repo)
        self.assertIsNotNone(resolved_again)
        self.assertEqual(evidence.resolve(), resolved_again.resolve())
        self.assertIsNone(self._resolve(self.repo, "claude", "claude-intruder", env, self.repo))

    def test_detached_agy_worker_can_close_out_the_run_its_hook_adopted(self):
        """HQ starts a detached exit-recording shell with AGY running beneath it."""
        from agent_continuation_checkpoint import _owned_run, ContinuationPacketError
        from agent_run_registry import ledger_writable_run_claim_is_owned
        from test_agent_run_owner import ProcessTree

        dispatcher, wrapper, agy, hook, shell, tool, other_agy, other_tool = 100, 150, 200, 201, 300, 301, 400, 401
        tree = ProcessTree(
            parents={wrapper: dispatcher, agy: wrapper, hook: agy, shell: agy, tool: shell,
                     other_agy: dispatcher, other_tool: other_agy},
            sessions={hook: wrapper, tool: shell, other_tool: other_agy},
            names={dispatcher: "node", wrapper: "sh", agy: "agy-real", other_agy: "agy-real", shell: "zsh"},
        )
        handoff = self._prepare(self.repo, runtime="antigravity", rebind=True)
        evidence, run_id = Path(handoff["evidencePath"]), handoff["coreRunId"]
        env = {"MORU_SUB_RUN_EVIDENCE": str(evidence), "MORU_SUB_RUN_SESSION_ID": PLACEHOLDER}
        self._set_owner(self.repo, {"pid": dispatcher, "start_token": f"birth-{dispatcher}"})

        with tree.calling_from(hook), mock.patch("agent_run_owner._pid_exists", return_value=True):
            self.assertIsNotNone(self._resolve(self.repo, "antigravity", "agy-conversation", env, self.repo))
        with tree.calling_from(tool), mock.patch("agent_run_owner._pid_exists", return_value=True):
            self.assertEqual(run_id, _owned_run(self.repo, run_id)["run_id"])
            self.assertTrue(ledger_writable_run_claim_is_owned(self.repo, evidence, run_id))
        # Negative controls: another agy, and a second conversation, never take or write this run.
        with tree.calling_from(other_tool):
            self._resolve(self.repo, "antigravity", "agy-conversation", env, self.repo)
            self.assertFalse(ledger_writable_run_claim_is_owned(self.repo, evidence, run_id))
            with self.assertRaises(ContinuationPacketError) as refused:
                _owned_run(self.repo, run_id)
            self.assertIn("owner_changed", str(refused.exception))
            self.assertIsNone(self._resolve(self.repo, "antigravity", "agy-intruder", env, self.repo))
        self.assertEqual(agy, self._owner(self.repo)["pid"])

    def test_unrelated_session_cwd_or_env_never_takes_the_owner(self):
        evidence, env = self._worker()
        self.assertIsNone(self._resolve(self.repo, "claude", "thread-intruder", env, self.repo))
        self._resolve(self.repo, "claude", PLACEHOLDER, {}, self.repo)
        self._resolve(self.repo, "claude", PLACEHOLDER, env, self.other)
        self.assertEqual(self.FOREIGN, self._owner(self.repo))
        self.assertFalse((evidence.parent / "sub-run-owner.claim").exists())

    def test_adoption_is_claimed_once_so_a_later_process_cannot_steal_it(self):
        from agent_run_owner import process_owner
        if not process_owner():
            self.skipTest("host cannot identify a process owner")
        evidence, env = self._worker()
        self._resolve(self.repo, "claude", PLACEHOLDER, env, self.repo)
        self._set_owner(self.repo, self.FOREIGN)
        self._resolve(self.repo, "claude", PLACEHOLDER, env, self.repo)
        self.assertEqual(self.FOREIGN, self._owner(self.repo))

    def test_settled_run_is_not_adopted(self):
        evidence, env = self._worker()
        self._set_owner(self.repo, self.FOREIGN, state="cancelled")
        self._resolve(self.repo, "claude", PLACEHOLDER, env, self.repo)
        self.assertEqual(self.FOREIGN, self._owner(self.repo))

    def test_rebind_runtimes_adopt_foreign_owner_before_lifecycle_checkpoint(self):
        """Codex, Antigravity, and Grok workers (rebind=True) start under a foreign orchestrator owner."""
        from agent_continuation_checkpoint import _owned_run
        from agent_run_owner import process_owner
        if not process_owner():
            self.skipTest("host cannot identify a process owner")
        for runtime in ("codex", "antigravity", "grok"):
            with self.subTest(runtime=runtime):
                handoff = self._prepare(self.repo, runtime=runtime, rebind=True)
                evidence = Path(handoff["evidencePath"])
                env = {"MORU_SUB_RUN_EVIDENCE": str(evidence), "MORU_SUB_RUN_SESSION_ID": PLACEHOLDER}
                self._set_owner(self.repo, self.FOREIGN)
                run_id = json.loads(evidence.read_text(encoding="utf-8"))["agent_run_id"]
                actual_session = f"{runtime}-worker-session-1"

                found = self._resolve(self.repo, runtime, actual_session, env, self.repo)
                self.assertIsNotNone(found, f"{runtime} sub-run rebind failed under foreign orchestrator owner")
                self.assertEqual(evidence.resolve(), found.resolve())
                self.assertEqual(actual_session, json.loads(evidence.read_text(encoding="utf-8"))["runtime_session"]["session_id"])
                self.assertEqual(process_owner(), self._owner(self.repo))
                self.assertEqual(run_id, _owned_run(self.repo, run_id)["run_id"])
                self.assertTrue((evidence.parent / CLAIM_NAME).is_file())
                self.assertTrue((evidence.parent / "sub-run-owner.claim").is_file())
                reg_gen = int(self._registry(self.repo)[1]["runs"][-1].get("resume_generation") or 0)
                pf_gen = int(json.loads(evidence.read_text(encoding="utf-8"))["runtime_session"].get("resume_generation") or 0)
                self.assertGreaterEqual(reg_gen, 1)
                self.assertEqual(reg_gen, pf_gen)
                resolved_again = self._resolve(self.repo, runtime, actual_session, env, self.repo)
                self.assertIsNotNone(resolved_again)
                self.assertEqual(evidence.resolve(), resolved_again.resolve())
                # Negative control: a second intruder session can neither rebind nor take ownership.
                self.assertIsNone(self._resolve(self.repo, runtime, f"{runtime}-intruder", env, self.repo))

    def test_rebind_pins_hq_raw_agents_grant_to_rebound_session(self):
        from scripts.agent_raw_agents_grant import (
            RAW_AGENTS_GRANT_ENV,
            SESSION_CLAIM_FILENAME,
            has_raw_agents_grant,
            read_raw_agents_grant_token,
            write_raw_agents_grant,
        )

        handoff = self._prepare(self.repo, runtime="codex", rebind=True)
        evidence = Path(handoff["evidencePath"])
        run_id = json.loads(evidence.read_text(encoding="utf-8"))["agent_run_id"]
        req_project = self.other
        hq_run_id = "hqrun-rebind-grant-1"
        grant_info = write_raw_agents_grant(
            requesting_project=req_project,
            hq_run_id=hq_run_id,
            core_run_id=run_id,
            work_dir=self.repo,
            runtime="codex",
            session_id=PLACEHOLDER,
            rebind=True,
        )
        token = read_raw_agents_grant_token(Path(grant_info["tokenPath"]), consume=True)
        self.assertIsNotNone(token)
        env = {
            "MORU_SUB_RUN_EVIDENCE": str(evidence),
            "MORU_SUB_RUN_SESSION_ID": PLACEHOLDER,
            "MORU_CORE_RUN_ID": run_id,
            "MORU_HQ_REQUESTING_PROJECT": str(req_project),
            "MORU_HQ_ATTEMPT_RUN_ID": hq_run_id,
            RAW_AGENTS_GRANT_ENV: str(token),
        }
        found = self._resolve(self.repo, "codex", "codex-rebound-A", env, self.repo)
        self.assertIsNotNone(found)
        claim = req_project / ".moru" / "hq" / "runs" / hq_run_id / SESSION_CLAIM_FILENAME
        self.assertTrue(claim.is_file())
        self.assertTrue(has_raw_agents_grant(env, self.repo, "codex-rebound-A"))
        self.assertFalse(has_raw_agents_grant(env, self.repo, "codex-intruder-B"))

    def test_settled_rebind_run_fails_closed_under_foreign_owner(self):
        handoff = self._prepare(self.repo, runtime="codex", rebind=True)
        evidence = Path(handoff["evidencePath"])
        env = {"MORU_SUB_RUN_EVIDENCE": str(evidence), "MORU_SUB_RUN_SESSION_ID": PLACEHOLDER}
        self._set_owner(self.repo, self.FOREIGN, state="cancelled")
        found = self._resolve(self.repo, "codex", "codex-late-worker", env, self.repo)
        self.assertIsNone(found)
        self.assertEqual(PLACEHOLDER, json.loads(evidence.read_text(encoding="utf-8"))["runtime_session"]["session_id"])
        self.assertEqual(self.FOREIGN, self._owner(self.repo))
        self.assertFalse((evidence.parent / "sub-run-owner.claim").exists())

    def test_rebind_refuses_to_adopt_from_a_stale_generation(self):
        handoff = self._prepare(self.repo)
        evidence = Path(handoff["evidencePath"])
        registry, payload = self._registry(self.repo)
        payload["runs"][-1].update(owner=self.FOREIGN, resume_generation=2)
        registry.write_text(json.dumps(payload), encoding="utf-8")
        prior_binding = evidence.read_bytes()

        self.assertIsNone(self._resolve(self.repo, "codex", "worker", handoff["env"], self.repo))
        self.assertEqual(self.FOREIGN, self._owner(self.repo))
        self.assertEqual(prior_binding, evidence.read_bytes())
        self.assertFalse((evidence.parent / "sub-run-owner.claim").exists())


if __name__ == "__main__":
    unittest.main()
