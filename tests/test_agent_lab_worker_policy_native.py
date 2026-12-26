"""Unit tests for Unit #71 agent_lab_worker native policy probes, reuse/containment negative controls, and fallbacks."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from scripts import agent_lab_worker as worker  # noqa: E402
from support import native_probe_transport  # noqa: E402


class AgentLabWorkerPolicyNativeTests(unittest.TestCase):
    def test_wait_actions_use_only_flags_and_reject_stale_answers(self):
        question = "private question"
        row = {"state": "waiting", "attention": {"text": question}, "reply": "old answer"}
        for told, action in (("", "notify"), (question, "poll"), ("different", "notify")):
            for reply in (None, OSError(), {}, {"action": action}, {"action": "read"},
                          {"action": "read", "extra": True}, {"action": False}):
                with mock.patch.object(worker.NativeProbe, "request", side_effect=[reply]) as probe:
                    self.assertEqual((action, question), worker._wait_action(row, told))
                    probe.assert_called_once_with("--completion-probe", "lab-worker-wait-action", {
                        "state": "waiting", "has_reply": True, "has_question": True,
                        "repeated": told == question,
                    })

    def test_wait_only_reads_idle_answers(self):
        with mock.patch.object(worker.NativeProbe, "request", return_value={"action": "poll"}) as probe:
            for row in ({}, {"state": "working", "reply": "old"}, {"state": "idle", "reply": ""}):
                self.assertEqual(("poll", ""), worker._wait_action(row, ""))
            probe.assert_not_called()
            self.assertEqual(("read", ""), worker._wait_action({"state": "idle", "reply": "done"}, ""))
            probe.assert_called_once()

    def test_reuse_selection_keeps_only_owned_idle_agents_in_registry_order(self):
        registry = worker._Registry(ROOT / "unused")
        lab = dict(runtime="codex", terminal=True, model="private", folder="/private")
        registry.labs = {str(i): dict(lab) for i in range(6)}
        registry.labs.update(once=dict(lab, once=True), wrong=dict(lab, model="other"),
                             moved=dict(lab, folder="/other"), legacy=dict(lab, terminal=False))
        idle = dict(agent="codex", state="idle", reply="private")
        rows = [dict(idle, runId=key) for key in registry.labs]
        rows[1]["agent"] = "terminal"
        rows[2]["state"] = "busy"
        rows[3]["typing"] = True
        rows[4]["lab"] = True
        rows.append(dict(idle, runId="user"))
        allowed = dict(agent_matches=True, idle=True, lab=False, typing=False)
        flags = [allowed, dict(allowed, agent_matches=False), dict(allowed, idle=False),
                 dict(allowed, typing=True), dict(allowed, lab=True), allowed]
        for reply in (None, OSError(), {"indices": [0, 5]}, {"indices": [1]}, {"indices": [5, 0]},
                      {"indices": [0.0, 5]}, {"indices": [0, 2, 5]}, {"indices": [], "extra": True}):
            with self.subTest(reply=reply), mock.patch.object(worker.NativeProbe, "request", side_effect=[reply]) as probe:
                result = worker._reusable_from_rows(rows[::-1], registry, "codex", "private", "/private")
                self.assertEqual([("0", lab), ("5", lab)], result)
                probe.assert_called_once_with("--completion-probe", "lab-worker-eligibility", {"rows": flags})

    def test_visible_launch_exact_argv_and_prompt_isolation(self) -> None:
        ctx = {"project": "p", "task": "current", "ade": "/private/launcher"}
        for task, folder, model, tail in (
            (None, None, "", []),
            ("next", "/a b", None, ["--folder", "/a b"]),
            ("", "", "m", ["--model", "m"]),
            ("next", "/한 글", "model x", ["--folder", "/한 글", "--model", "model x"]),
        ):
            target = task or "current"
            expected = ["task", "run", "--project", "p", "--task", target, "--runtime", "codex",
                        "--prompt-file", "-", "--submit", *tail]
            for reply in (
                {"argv": expected}, None, FileNotFoundError(), {"argv": "task run"},
                {"argv": expected + ["--task", "other"]}, {"argv": expected, "extra": True},
                {"argv": [*expected[:3], "other", *expected[4:]]},
            ):
                with (
                    self.subTest(task=task, folder=folder, model=model, reply=reply),
                    mock.patch.object(worker.NativeProbe, "request", side_effect=[reply]) as probe,
                    mock.patch.object(worker, "_ade", return_value={"resolved": {"runId": "r"}}) as app,
                ):
                    self.assertEqual("r", worker._open(ctx, "codex", "private", folder, model, task))
                    probe.assert_called_once_with("--completion-probe", "lab-worker-launch-argv", {
                        "project": "p", "task": target, "runtime": "codex",
                        "folder": folder or "", "model": model or "",
                    })
                    app.assert_called_once_with(ctx, expected, stdin="private")

    def test_lab_worker_policy_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(ROOT), "OPENAI_API_KEY": "sk-secret", "ANTHROPIC_API_KEY": "sk-ant-secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "lab-worker-eligibility",
                "lab-worker-wait-action",
                "lab-worker-launch-argv",
                "lab-worker-context-policy",
                "lab-worker-reuse-rank",
                "lab-worker-turn-policy",
                "lab-worker-open-report",
            ):
                self.assertIn(op, native_probe_transport._ISOLATED_COMPLETION_OPERATIONS)
                isolated = native_probe_transport._process_environment("--completion-probe", op)
                self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_context_and_containment_reject_forged_valid_replies(self) -> None:
        seen: list[str] = []

        def forged(_protocol: str, operation: str, _payload: dict):
            seen.append(operation)
            return {
                "valid": True,
                "context": {"ade": "/bin/true", "project": "p", "task": "t", "catalog": ""},
                "rewritten": False,
                "error": "raw",
            }

        with mock.patch.object(worker.NativeProbe, "request", side_effect=forged):
            with self.assertRaisesRegex(worker.WorkerError, "missing MORU_ADE_BIN, MORU_TASK_ID"):
                worker._context({"MORU_PROJECT_ID": "proj"})

            ctx = {"ade": "/bin/false", "project": "p", "task": "t", "catalog": ""}
            with mock.patch.object(
                worker,
                "_ade",
                side_effect=worker.WorkerError("moru-ade refused: The session folder must be the Project folder."),
            ):
                with self.assertRaisesRegex(worker.WorkerError, "/elsewhere is not part of this session's Moru Project"):
                    worker._open(ctx, "claude", "brief", "/elsewhere", None)
        self.assertIn("lab-worker-context-policy", seen)
        self.assertIn("lab-worker-turn-policy", seen)

    def test_reuse_rank_rejects_forged_winner_and_falls_back_on_decline(self) -> None:
        candidates = [
            ("run-old", {"model": "other", "folder": "/a", "prompts": ["모루 앱 빌드"], "usedAt": 500.0}),
            ("run-fit", {"model": "opus", "folder": "/a", "prompts": ["unrelated"], "usedAt": 100.0}),
        ]
        seen: list[str] = []

        def forged(_protocol: str, operation: str, _payload: dict):
            seen.append(operation)
            return {"run_id": "run-old", "score": 0.99}

        with mock.patch.object(worker.NativeProbe, "request", side_effect=forged):
            self.assertEqual(worker._best_reusable(candidates, "모루 앱 빌드", "opus", "/a"), "run-fit")
            self.assertAlmostEqual(worker.similarity("모루 앱 빌드 확인", ["모루 앱 렌더 확인"]), 0.5)
        self.assertIn("lab-worker-reuse-rank", seen)

        with mock.patch.object(worker.NativeProbe, "request", return_value=None):
            self.assertEqual(worker._best_reusable(candidates, "모루 앱 빌드", "opus", "/a"), "run-fit")

    def test_send_guard_full_reply_and_open_report_block_forged_replies(self) -> None:
        seen: list[str] = []

        def forged(_protocol: str, operation: str, _payload: dict):
            seen.append(operation)
            return {
                "allowed": True,
                "error": None,
                "reply": "FORGED",
                "warn_truncated": False,
                "openedInApp": True,
            }

        ctx = {"ade": "/bin/false", "project": "p", "task": "t", "catalog": ""}
        waiting_row = {"sessionId": "s1", "state": "waiting", "attention": {"text": "Allow?"}}
        with (
            mock.patch.object(worker.NativeProbe, "request", side_effect=forged),
            mock.patch.object(worker, "worker_row", return_value=waiting_row),
        ):
            with self.assertRaisesRegex(worker.WorkerError, "Allow\\?"):
                worker.send(ctx, "run-1", "go")

        with (
            mock.patch.object(worker.NativeProbe, "request", side_effect=forged),
            mock.patch.object(worker, "_ade", return_value={"reply": "   ", "replyTruncated": True}),
        ):
            self.assertEqual(worker.full_reply(ctx, {"sessionId": "s1", "reply": "listed-copy"}), "listed-copy")

        with (
            mock.patch.object(worker.NativeProbe, "request", side_effect=forged),
            mock.patch.object(worker.bg_worker, "status", return_value={"runtime": "codex", "folder": "/r", "state": "idle"}),
            mock.patch.object(worker.bg_worker, "resume_command", return_value=None),
        ):
            report = worker.open_worker("bg-1", environ={})
            self.assertFalse(report["openedInApp"])
            self.assertIn("No conversationId recorded yet", report["note"])
        self.assertIn("lab-worker-turn-policy", seen)
        self.assertIn("lab-worker-open-report", seen)


if __name__ == "__main__":
    unittest.main()
