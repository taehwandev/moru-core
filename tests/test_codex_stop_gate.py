from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

_SPEC = importlib.util.spec_from_file_location(
    "codex_stop_gate_under_test", ROOT / "scripts" / "codex_stop_gate.py"
)
assert _SPEC and _SPEC.loader
gate = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(gate)

from agent_run_registry import register_run
from support.native_probe_transport import NativeProbe, _process_environment


def _decide(payload: dict) -> tuple[int, str]:
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        code = gate.decide(payload)
    return code, buffer.getvalue()


def _project(base: Path) -> Path:
    project = base / "project"
    (project / ".moru").mkdir(parents=True)
    (project / "AGENTS.md").write_text("uses moru\n", encoding="utf-8")
    return project


class CodexStopGateTests(unittest.TestCase):
    def test_closeout_reason_exact_reply_and_fallback(self):
        op = "codex-stop-closeout"
        with patch.dict(os.environ, {"HOME": "/tmp", "UNRELATED": "drop"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(_process_environment("--completion-probe", op)))
        root, evidence = Path("/team space"), Path("/state/preflight.json")
        with patch.object(gate, "read_json", return_value={"rules": "/규칙", "private": "omit"}), \
                patch.object(gate, "stable_launcher_path", return_value=Path("/bin/hook")), \
                patch.object(NativeProbe, "available", return_value=False) as available, \
                patch.object(NativeProbe, "request") as request:
            expected = gate.closeout_reason(root, evidence)
            self.assertIn("`/bin/hook finish --project /team space --rules /규칙 --evidence /state/preflight.json`", expected)
            available.return_value = True
            gate.closeout_reason(Path("é" * 2049), evidence)
            request.assert_not_called()
            native = expected.encode().decode()
            request.return_value = {"reason": native}
            self.assertIs(gate.closeout_reason(root, evidence), native)
            request.assert_called_once_with("--completion-probe", op, {
                "launcher": "/bin/hook", "root": str(root), "rules": "/규칙", "evidence": str(evidence),
            })
            for reply in (None, [], {}, {"reason": False}, {"reason": "allow"}, {"reason": native, "extra": 1}):
                request.return_value = reply
                actual = gate.closeout_reason(root, evidence)
                self.assertEqual(actual, expected)
                self.assertIsNot(actual, native)
            request.side_effect = FileNotFoundError
            self.assertEqual(gate.closeout_reason(root, evidence), expected)

    def test_retry_policy_and_hook_output(self):
        stopped = "The turn was stopped without reporting completion. "
        closeout = "Moru Core closeout is still incomplete after one continuation. "
        with patch.object(NativeProbe, "available", return_value=True), patch.object(NativeProbe, "request") as req:
            for publication in (True, False):
                for active in (True, False):
                    prefix = (stopped if publication else closeout + stopped) if active else ""
                    reply = {"action": "incomplete" if active else "block", "prefix": prefix}
                    req.return_value = reply
                    self.assertIs(gate._retry_policy(active, publication), reply)
                    output = io.StringIO()
                    with redirect_stdout(output):
                        self.assertEqual(0, gate._report_pending(
                            {"stop_hook_active": active}, "private", publication=publication,
                        ))
                    expected = ({"continue": False, "stopReason": prefix + "private"} if active
                                else {"decision": "block", "reason": "private"})
                    self.assertEqual(output.getvalue(), json.dumps(expected) + "\n")
                    req.assert_called_with("--completion-probe", "codex-stop-retry",
                                           {"active": active, "publication": publication})

    def test_retry_cannot_be_bypassed_or_repeated_by_forged_reply(self):
        with patch.object(NativeProbe, "available", return_value=False), patch.object(NativeProbe, "request") as req:
            first = gate._retry_policy(False, True)
            final = gate._retry_policy(True, True)
            req.assert_not_called()
        with patch.object(NativeProbe, "available", return_value=True), patch.object(NativeProbe, "request") as req:
            for reply in (None, [], {}, first, final, dict(final, action="allow"), dict(final, prefix=False),
                          dict(final, prefix="forged"), dict(final, extra=True)):
                with self.subTest(reply=reply):
                    req.return_value = reply
                    self.assertEqual(gate._retry_policy(False, True), first)
                    self.assertEqual(gate._retry_policy(True, True), final)
            req.side_effect = FileNotFoundError
            self.assertEqual(gate._retry_policy(True, True), final)

    def test_retry_strips_environment(self):
        with patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "fixture"}, clear=True):
            env = _process_environment("--completion-probe", "codex-stop-retry")
        self.assertEqual(set(env), {"HOME", "MORU_HOME"})


    def test_unresolved_verdict_matches_wire_and_rejects_false_success(self):
        from support.native_probe_transport import NativeProbe

        reason = 'Publish "한글"\nnext'
        for source in ("publication", "legacy"):
            for active in (False, True):
                prefix = ("Moru Core closeout is still incomplete after one continuation. "
                          if source == "legacy" else "")
                message = prefix + "The turn was stopped without reporting completion. " + reason
                wire = json.dumps({"continue": False, "stopReason": message} if active else
                                  {"decision": "block", "reason": reason})
                for reply in ({"output": wire}, None, {"output": "{}"}, {"output": wire + "\n"},
                              {"output": wire, "extra": True}, OSError("unavailable")):
                    out = io.StringIO()
                    with self.subTest(source=source, active=active, reply=reply), redirect_stdout(out), patch.object(
                            NativeProbe, "request", side_effect=[reply]) as probe, patch.object(
                            gate, "stop_incomplete" if active else "continue_closeout",
                            wraps=gate.stop_incomplete if active else gate.continue_closeout) as fallback:
                        self.assertEqual(0, gate._unresolved_stop(source, active, reason))
                        self.assertEqual(wire + "\n", out.getvalue())
                        self.assertEqual(reply != {"output": wire}, fallback.called)
                        probe.assert_called_once_with("--completion-probe", "codex-stop-verdict", {
                            "source": source, "active": active, "reason": reason})

    def test_publication_signal_precedes_verdict_even_on_repeat(self):
        from support.native_probe_transport import NativeProbe

        for flag in ("user_interrupted", "approval_pending", "waiting_for_approval"):
            with patch.object(NativeProbe, "request") as probe, patch(
                    "agent_pending_publication.pending_session_reason") as pending, redirect_stdout(io.StringIO()) as out:
                self.assertEqual(0, gate.pending_publication_stop(ROOT, "session", {
                    flag: True, "stop_hook_active": True}))
                self.assertEqual("", out.getvalue())
                pending.assert_not_called()
                probe.assert_called_once()
                command, operation, request = probe.call_args.args
                self.assertEqual(("--completion-probe", "mailbox-task-binding-policy"), (command, operation))
                self.assertEqual("stop_readiness", request["kind"])
                self.assertEqual({flag: True, "stop_hook_active": False}, request["stop_payload"])

    def test_nested_instruction_file_does_not_shadow_git_project_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = _project(Path(directory))
            (project / ".git").mkdir()
            nested = project / "docs"
            nested.mkdir()
            (nested / "AGENTS.md").write_text("nested Moru docs\n", encoding="utf-8")

            self.assertEqual(project.resolve(), gate.find_project_root(nested.resolve()))

    def test_active_exact_session_is_continued_for_closeout(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = _project(Path(directory))
            evidence = project / ".moru" / "preflight.json"
            with patch.object(gate, "resolve_runtime_evidence", return_value=evidence):
                code, output = _decide(
                    {"cwd": str(project), "session_id": "codex-session"}
                )

        payload = json.loads(output)
        self.assertEqual(0, code)
        self.assertEqual("block", payload["decision"])
        self.assertIn("finish", payload["reason"])
        self.assertIn("skill", payload["reason"])
        self.assertIn("fresh user authority", payload["reason"])
        self.assertIn("complete the work and gate evidence", payload["reason"])

    def test_closeout_prompt_does_not_revive_a_superseded_cancelled_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = _project(Path(directory))
            evidence = project / ".moru" / "preflight.json"
            evidence.write_text(
                json.dumps({"rules": str(project)}),
                encoding="utf-8",
            )

            reason = gate.closeout_reason(project, evidence)

        self.assertIn("no longer owns an active run", reason)
        self.assertIn("do not revive it", reason)

    def test_real_active_run_resolves_only_its_bound_codex_session(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = _project(Path(directory))
            evidence = project / ".moru" / "preflight.json"
            register_run(
                project,
                evidence,
                {"command": "task", "gates": ["retrospective check"]},
                {"request": "test closeout", "request_classified": False},
            )
            evidence.write_text(
                json.dumps(
                    {
                        "project": str(project),
                        "rules": str(project),
                        "runtime_session": {
                            "runtime": "codex",
                            "session_id": "bound-session",
                        },
                    }
                ),
                encoding="utf-8",
            )

            _, bound_output = _decide(
                {"cwd": str(project), "session_id": "bound-session"}
            )
            _, foreign_output = _decide(
                {"cwd": str(project), "session_id": "foreign-session"}
            )

        self.assertEqual("block", json.loads(bound_output)["decision"])
        self.assertEqual("", foreign_output)

    def test_completed_or_unrelated_session_may_stop(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = _project(Path(directory))
            with patch.object(gate, "resolve_runtime_evidence", return_value=None):
                code, output = _decide(
                    {"cwd": str(project), "session_id": "codex-session"}
                )

        self.assertEqual(0, code)
        self.assertEqual("", output)

    def test_repeated_unresolved_stop_fails_closed_without_looping(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = _project(Path(directory))
            evidence = project / ".moru" / "preflight.json"
            with patch.object(gate, "resolve_runtime_evidence", return_value=evidence):
                code, output = _decide(
                    {
                        "cwd": str(project),
                        "session_id": "codex-session",
                        "stop_hook_active": True,
                    }
                )

        payload = json.loads(output)
        self.assertEqual(0, code)
        self.assertFalse(payload["continue"])
        self.assertIn("incomplete", payload["stopReason"])

    def test_legacy_approval_wait_allows_stop_but_plain_closeout_blocks(self):
        with tempfile.TemporaryDirectory() as directory:
            project = _project(Path(directory))
            evidence = project / ".moru" / "preflight.json"
            with patch.object(gate, "resolve_runtime_evidence", return_value=evidence):
                payload = {"cwd": str(project), "session_id": "codex-session"}
                for signal in ("approval_pending", "waiting_for_approval"):
                    for resumed in (False, True):
                        self.assertEqual((0, ""), _decide({
                            **payload, signal: True, "stop_hook_active": resumed,
                        }))
                self.assertEqual("block", json.loads(_decide(payload)[1])["decision"])
                self.assertFalse(json.loads(_decide({**payload, "stop_hook_active": True})[1])["continue"])

    def test_missing_session_id_may_stop(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = _project(Path(directory))

            code, output = _decide({"cwd": str(project)})

        self.assertEqual(0, code)
        self.assertEqual("", output)


if __name__ == "__main__":
    unittest.main()
