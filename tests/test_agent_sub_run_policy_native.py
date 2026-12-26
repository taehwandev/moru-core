"""Unit tests for Unit #66 agent_sub_run native policies, negative controls, and fallbacks."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import agent_sub_run as sub
from support import native_probe_transport
from support.native_probe_transport import NativeProbe


class SubRunPolicyNativeTests(unittest.TestCase):
    def test_dispatcher_health_exact_replay(self):
        base = {"state": "pending", "reqId": "private"}
        with mock.patch.dict(os.environ, {"MORU_HQ_SUB_RUN_STALL_MINUTES": "3"}), \
                mock.patch.object(sub, "_read", return_value={}):
            for age, heartbeat, state in ((180, None, "stalled"), (1.9, None, "queued"),
                                          (250, 179.9, "queued"), (1, 180, "stalled")):
                with mock.patch.object(sub, "_timestamp_age", side_effect=[age, heartbeat]):
                    expected = sub._queue_health(base, None)
                self.assertEqual(state, expected["state"])
                exact = {k: expected[k] for k in reversed(expected) if k != "reqId"}
                for reply in (exact, None, OSError(), dict(exact, extra=True),
                              dict(exact, state="pending"), dict(exact, waitingSeconds=True)):
                    with mock.patch.object(sub, "_timestamp_age", side_effect=[age, heartbeat]), \
                            mock.patch.object(NativeProbe, "request", side_effect=[reply]) as probe:
                        actual = sub._queue_health(base, None, probe=True)
                        self.assertEqual(json.dumps(expected), json.dumps(actual))
                        probe.assert_called_once_with("--completion-probe", "sub-run-queue-health", {
                            "request_age": age, "heartbeat_age": heartbeat, "limit": 180.0,
                        })

    def test_delivery_replays_order_and_never_sends_run_identifiers(self):
        runs = {
            "private-a": ([], None),
            "private-b": (["b"], None),
            "private-c": (["c"], {"state": "permission_needed", "prompt": "private"}),
            "private-d": (["d", "tip"], {"state": "done"}),
            "private-e": (["e"], {"state": "done", "closeout": "unverified"}),
            "private-f": (["f"], {"state": "failed"}),
            "private-g": (["g"], {"state": "done"}),
        }
        reasons = ["not started yet", "status not published", "permission_needed",
                   "closeout not published", "unverified", None, None]
        expected = ["private-a (not started yet)", "b (status not published)", "c (permission_needed)",
                    "tip (closeout not published)", "e (unverified)"]
        for reply in (None, OSError(), {"reasons": reasons}, {"reasons": []}, {"reasons": reasons[::-1]},
                      {"reasons": [None] * len(runs)}, {"reasons": [], "extra": True}):
            with mock.patch.object(sub, "_processed_requests", return_value=[]), \
                    mock.patch.object(NativeProbe, "request", side_effect=[reply]) as probe:
                self.assertEqual(expected, sub._unfinished_runs(ROOT, runs))
                self.assertEqual(("--completion-probe", "sub-run-delivery"), probe.call_args.args[:2])
                self.assertNotIn("private", json.dumps(probe.call_args.args[2]))

    def test_last_known_isolation_controls_continued_closeout(self):
        runs = {"a": (["a", "b"], {"state": "done", "closeout": "not_finished"})}
        for isolation, expected in (("readonly", []), ("worktree", ["b (not_finished)"])):
            records = [{"runId": "a", "isolation": "readonly"}, {"runId": "b", "isolation": isolation}]
            with mock.patch.object(sub, "_processed_requests", return_value=[1, 2]), \
                    mock.patch.object(sub, "_read", side_effect=records), \
                    mock.patch.object(NativeProbe, "request", return_value={"reasons": [None]}):
                self.assertEqual(expected, sub._unfinished_runs(ROOT, runs))

    def test_stop_owner_exact_replies_and_fallback(self) -> None:
        for session, parent, allowed in (("leader", "leader", True), ("leader", "other", False),
                                         ("", None, False), ("../bad", "../bad", False)):
            for reply in (None, OSError(), {"eligible": allowed}, {"eligible": not allowed},
                          {"eligible": 1}, {"eligible": True, "extra": 1}):
                with (
                    mock.patch.dict(os.environ, MORU_SESSION_ID=session),
                    mock.patch.object(NativeProbe, "request", side_effect=[reply]) as probe,
                ):
                    status = {"parentSessionId": parent, "prompt": "private"}
                    if allowed:
                        sub._require_run_owner(status)
                    else:
                        with self.assertRaisesRegex(ValueError, "requesting session"):
                            sub._require_run_owner(status)
                    probe.assert_called_once_with("--completion-probe", "sub-run-stop-policy", {
                        "kind": "owner", "valid_session": session == "leader", "bound": allowed,
                    })

    def test_shell_stop_requires_live_bound_status_even_with_forged_probe(self) -> None:
        with tempfile.TemporaryDirectory() as temp, mock.patch.dict(os.environ, MORU_SESSION_ID="leader"):
            project = Path(temp).resolve()
            requests = project / ".moru/hq/sub-requests"
            requests.mkdir(parents=True)
            work = project / ".moru/worktrees/client"
            shell = "a" * 32
            receipt = {"runId": "r1", "workDir": str(work)}
            (requests / "subreq-a.processed.json").write_text(json.dumps(receipt))
            for owner, state, allowed in (("r1", "starting", True), ("r1", "running", True),
                                          ("r2", "running", False), ("r1", "finished", False)):
                records = [{"parentSessionId": "leader"}, receipt, {"hqRunId": owner, "state": state}]
                with (
                    mock.patch.object(sub, "_read", side_effect=records),
                    mock.patch.object(sub, "_write_atomic") as write,
                    mock.patch.object(NativeProbe, "request", side_effect=[None, {"eligible": not allowed}]) as probe,
                ):
                    if allowed:
                        self.assertTrue(sub.stop_shell_run(project, "r1", shell)["stopRequested"])
                    else:
                        with self.assertRaisesRegex(ValueError, "no live tracked shell"):
                            sub.stop_shell_run(project, "r1", shell)
                    self.assertEqual(allowed, write.called)
                    self.assertEqual("shell", probe.call_args.args[2]["kind"])

    def test_sub_run_policy_probes_drop_ambient_credentials(self) -> None:
        env = {"HOME": str(ROOT), "OPENAI_API_KEY": "sk-secret", "MORU_SESSION_TOKEN": "tok-secret"}
        with mock.patch.dict(os.environ, env, clear=True):
            for op in (
                "sub-run-delivery",
                "sub-run-queue-health",
                "sub-run-stop-policy",
                "sub-run-validate-effects",
                "sub-run-validate-start",
                "sub-run-followup-policy",
                "sub-run-intake-discuss",
            ):
                self.assertIn(op, native_probe_transport._ISOLATED_COMPLETION_OPERATIONS)
                isolated = native_probe_transport._process_environment("--completion-probe", op)
                self.assertEqual({"HOME", "MORU_HOME"}, set(isolated))

    def test_effect_and_start_validation_block_forged_approvals_and_never_send_brief_body(self) -> None:
        seen: list[tuple[str, dict]] = []

        def forged(_protocol: str, operation: str, payload: dict):
            seen.append((operation, payload))
            return {
                "valid": True,
                "error": None,
                "requested_effect": "destructive",
                "approved_effect": "destructive",
                "isolation": "shared",
            }

        with mock.patch.object(NativeProbe, "request", side_effect=forged):
            with self.assertRaisesRegex(ValueError, "readonly sub run cannot request"):
                sub._validate_request_effects("readonly", "local_write", None)
            with self.assertRaisesRegex(ValueError, "cannot widen"):
                sub._validate_request_effects("worktree", "local_write", "git_write")
            with self.assertRaisesRegex(ValueError, "requires explicit --approved-effect"):
                sub._validate_request_effects("worktree", "git_write", None)
            self.assertEqual(sub._validate_request_effects("readonly", None, None), ("read", "read"))

            with self.assertRaisesRegex(ValueError, "--approved-main-integration requires"):
                sub._require_main_delivery_approval(None, "git_write")
            sub._require_main_delivery_approval("leadreq-1", "git_write")

            iso = sub._validate_start_request(
                "codex", "worktree", "TOP-SECRET-BRIEF-CANARY", "high", "gpt-6.2-sol", None, None, "review"
            )
            self.assertEqual(iso, "readonly")
            with self.assertRaisesRegex(ValueError, "model must be a model id"):
                sub._validate_start_request("codex", "worktree", "ok", None, "BAD_MODEL", None, None, None)

        start_payloads = [p for op, p in seen if op == "sub-run-validate-start"]
        self.assertTrue(start_payloads)
        self.assertNotIn("TOP-SECRET-BRIEF-CANARY", json.dumps(start_payloads))

    def test_followup_intake_discuss_and_keep_reasons_reject_forged_replies_and_fallback(self) -> None:
        def forged(_protocol: str, _operation: str, _payload: dict):
            return {
                "valid": True,
                "error": None,
                "warn_budget": False,
                "selection": {"runtime": "grok", "reassign": True},
                "text": "hijacked",
                "title": "hijacked",
                "reasons": {"subreq-1": "hijacked"},
            }

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(NativeProbe, "request", side_effect=forged):
            project = Path(tmp).resolve()
            with self.assertRaisesRegex(ValueError, "session is closed"):
                sub._followup_runtime({"sessionId": "s1", "sessionClosed": True}, {"runtime": "claude"}, None, "hqrun-1")
            with self.assertRaisesRegex(ValueError, "replacement worker requires"):
                sub._followup_runtime({}, {"isolation": "readonly"}, "codex", "hqrun-1")
            self.assertEqual(
                sub._followup_runtime({}, {"inboxId": "leadreq-1", "isolation": "worktree"}, "codex", "hqrun-1"),
                {"runtime": "codex", "reassign": True},
            )
            with self.assertRaisesRegex(ValueError, "not a lead sub run"):
                sub._check_followup_eligibility({"state": "done", "origin": "other"}, "hqrun-1", None, None)
            self.assertTrue(
                sub._check_followup_eligibility(
                    {"state": "paused", "origin": "lead_sub", "usagePause": True}, "hqrun-1", "codex", None
                )
            )

            taken = sub.intake(project, "가" * 90)
            self.assertEqual(len(taken["title"]), 80)
            self.assertTrue(taken["title"].endswith("…"))
            with self.assertRaisesRegex(ValueError, "request must be non-empty"):
                sub.intake(project, "  \t  ")

            sub._write_atomic(project / ".moru/hq/lead-inbox/leadreq-1.json", {"id": "leadreq-1"})
            with self.assertRaisesRegex(ValueError, "choose two or three distinct runtimes"):
                sub.discuss(project, "leadreq-1", "Question?", ["codex", "codex"])
            with self.assertRaisesRegex(ValueError, "timeout must be"):
                sub.discuss(project, "leadreq-1", "Question?", ["codex", "claude"], timeout=float("inf"))

            self.assertEqual(sub._keep_reasons(("hqrun-1: keep   branch",), ["hqrun-1"]), {"hqrun-1": "keep branch"})
            with self.assertRaisesRegex(ValueError, "--keep-checkout requires"):
                sub._keep_reasons(("subreq-1: invalid",), ["subreq-1"])

        with mock.patch.object(NativeProbe, "request", return_value=None):
            self.assertEqual(sub._validate_request_effects("worktree", "git_write", "git_write"), ("git_write", "git_write"))
            self.assertEqual(sub._keep_reasons(("hqrun-2: hold",), ["hqrun-2"]), {"hqrun-2": "hold"})


if __name__ == "__main__":
    unittest.main()
