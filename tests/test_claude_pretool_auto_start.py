from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import claude_pretool_auto_start as auto  # noqa: E402
from support.global_state import STATE_HOME_ENV  # noqa: E402
from test_claude_pretool_gate import _decision_of, _opt_in_project, _reason, gate  # noqa: E402


def _prompt_payload(session: str, prompt: str) -> str:
    return json.dumps({"session_id": session, "prompt": prompt})


class _Result:
    def __init__(self, code: int, out: str):
        self.returncode, self.stdout, self.stderr = code, out, ""


class RequestRecordTests(unittest.TestCase):
    def test_request_classification_does_not_import_the_workflow_cli(self):
        program = """
import json, sys
sys.path.insert(0, sys.argv[1])
from claude_pretool_auto_start import is_work_request
decisions = [is_work_request(text) for text in ("어떻게하면 좋을까?", "서버 재시작해줘")]
print(json.dumps([decisions, "workflow" in sys.modules, "workflow_request" in sys.modules]))
"""
        with tempfile.TemporaryDirectory() as home:
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-c", program, str(ROOT / "scripts")],
                cwd=home, env={"HOME": home, "MORU_LAUNCHER_BACKEND": "python"},
                check=True, capture_output=True, timeout=15,
            )
        self.assertEqual(b"", result.stderr)
        self.assertEqual([[False, True], False, True], json.loads(result.stdout))

    def test_latest_prompt_is_kept_per_session_and_expires(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {STATE_HOME_ENV: tmp}):
            auto.record_request(_prompt_payload("s1", "첫 요청"))
            auto.record_request(_prompt_payload("s1", "서버 재시작해줘"))
            auto.record_request(_prompt_payload("s2", "다른 세션"))
            self.assertEqual("서버 재시작해줘", auto.current_request("s1"))
            self.assertEqual("다른 세션", auto.current_request("s2"))
            later = auto.time.time() + auto.MAX_REQUEST_AGE_SECONDS + 1
            self.assertEqual("", auto.current_request("s1", now=later))
            self.assertEqual("", auto.current_request("unknown"))

    def test_unreadable_payload_records_nothing(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {STATE_HOME_ENV: tmp}):
            for text in ("", "not json", "[]", json.dumps({"session_id": "s"}), json.dumps({"prompt": "x"})):
                auto.record_request(text)
            self.assertFalse((Path(tmp) / "session-requests").exists())

    def test_runtime_notice_keeps_the_users_request(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {STATE_HOME_ENV: tmp}):
            auto.record_request(_prompt_payload("s1", "서버 재시작해줘"))
            auto.record_request(_prompt_payload("s1", "<task-notification>\n<task-id>b1</task-id>"))
            self.assertEqual("서버 재시작해줘", auto.current_request("s1"))

    def test_sub_run_brief_is_work_only_with_a_write_approval(self):
        brief = "[Moru Sub-Run Preflight]\n- Target repo: /r\n- Approved effect: {} (no escalation)\n\n{}"
        for effect, expected in (("read", False), ("local_write", True), ("git_write", True)):
            with self.subTest(effect=effect):
                self.assertIs(expected, auto.is_work_request(brief.format(effect, "Fix it.")))
        self.assertFalse(auto.is_work_request(brief.format("read", "- Approved effect: git_write")))

    def test_question_is_not_work(self):
        self.assertFalse(auto.is_work_request("어떻게하면 좋을까?"))
        self.assertTrue(auto.is_work_request("서버 재시작해줘"))


class StartRunTests(unittest.TestCase):
    def test_starts_small_change_local_write_with_recorded_prompt_and_session(self):
        calls = []

        def runner(command, **kwargs):
            calls.append((command, kwargs["env"]))
            return _Result(0, "SUCCESS start\n- run id: abc123\n")

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {STATE_HOME_ENV: tmp}):
            auto.record_request(_prompt_payload("s1", "서버 재시작해줘"))
            run = auto.start_run(Path(tmp), "s1", "claude", "Edit", "a.py", runner=runner)
        self.assertEqual("abc123", run)
        command, env = calls[0]
        self.assertEqual("start", command[2])
        for flag, value in (("--command", "small-change"), ("--request", "서버 재시작해줘"),
                            ("--intent", "auto_work"), ("--requested-effect", "local_write")):
            self.assertEqual(value, command[command.index(flag) + 1])
        self.assertNotIn("--approved-effect", command)
        self.assertEqual("s1", env["CLAUDE_CODE_SESSION_ID"])

    def test_nothing_starts_without_a_work_request(self):
        def runner(*_args, **_kwargs):
            raise AssertionError("must not start")

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {STATE_HOME_ENV: tmp}):
            self.assertEqual("", auto.start_run(Path(tmp), "s1", "claude", "Edit", "", runner=runner))
            auto.record_request(_prompt_payload("s1", "어떻게하면 좋을까?"))
            self.assertEqual("", auto.start_run(Path(tmp), "s1", "claude", "Edit", "", runner=runner))

    def test_failed_start_is_not_retried_for_the_same_request(self):
        calls = []

        def runner(command, **_kwargs):
            calls.append(command)
            return _Result(2, "FAIL start")

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {STATE_HOME_ENV: tmp}):
            auto.record_request(_prompt_payload("s1", "서버 재시작해줘"))
            self.assertEqual("", auto.start_run(Path(tmp), "s1", "claude", "Edit", "", runner=runner))
            self.assertEqual("", auto.start_run(Path(tmp), "s1", "claude", "Edit", "", runner=runner))
            self.assertEqual(1, len(calls))
            auto.record_request(_prompt_payload("s1", "다른 파일도 고쳐줘"))
            auto.start_run(Path(tmp), "s1", "claude", "Edit", "", runner=runner)
            self.assertEqual(2, len(calls))

    def test_failed_start_in_one_project_does_not_block_another(self):
        calls = []

        def runner(command, **_kwargs):
            calls.append(command)
            return _Result(2, "FAIL start")

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {STATE_HOME_ENV: tmp}):
            first, second = Path(tmp) / "a", Path(tmp) / "b"
            first.mkdir()
            second.mkdir()
            auto.record_request(_prompt_payload("s1", "서버 재시작해줘"))
            for root in (first, second, first, second):
                auto.start_run(root, "s1", "claude", "Edit", "", runner=runner)
            self.assertEqual([str(first), str(second)], [c[c.index("--project") + 1] for c in calls])

    def test_timeout_falls_back_to_no_run(self):
        def runner(*_args, **_kwargs):
            raise subprocess.TimeoutExpired("start", 7)

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {STATE_HOME_ENV: tmp}):
            auto.record_request(_prompt_payload("s1", "서버 재시작해줘"))
            self.assertEqual("", auto.start_run(Path(tmp), "s1", "claude", "Edit", "", runner=runner))


class TransientClaimTests(unittest.TestCase):
    def test_timeout_releases_only_empty_new_claim(self):
        from agent_run_owner import process_owner
        if not process_owner(current_process=True).get("start_token"):
            self.skipTest("process identity unavailable")
        for create_folder in (True, False):
            with self.subTest(create_folder=create_folder):
                self._timeout_fixture(create_folder)

    def _timeout_fixture(self, create_folder):
        env = {"MORU_HQ_ATTEMPT_RUN_ID": ""}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {STATE_HOME_ENV: tmp + "/state", **env}):
            project = Path(tmp).resolve()
            (project / ".git").mkdir()
            scripts = project / "scripts"
            scripts.mkdir()
            child = scripts / "agent-hook.py"
            child.write_text(f"""
import os, sys, time
from pathlib import Path
sys.path.insert(0, {str(ROOT / 'scripts')!r})
from agent_run_registry import claim_run
root = Path.cwd()
evidence = root / ".moru/runs" / ("1" * 32) / "preflight.json"
if {create_folder!r}:
    evidence.parent.mkdir(parents=True)
claim_run(root, evidence, {{"command": "small-change"}}, {{"request": "fixture"}})
time.sleep(30)
""")
            auto.record_request(_prompt_payload("s1", "서버 재시작해줘"))
            with patch.object(auto, "__file__", str(scripts / "auto.py")), \
                    patch.object(auto, "START_TIMEOUT_SECONDS", 4):
                self.assertEqual("", auto.start_run(project, "s1", "claude", "Edit", ""))
            registry = json.loads((project / ".moru/run-registry.json").read_text())
            run, = registry["runs"]
            self.assertEqual("cancelled", run["state"])
            self.assertEqual("abandoned_without_completion", run["cancellation"]["reason"])

    @patch.dict(os.environ, {"MORU_HQ_ATTEMPT_RUN_ID": ""})
    def test_timeout_never_releases_live_foreign_refresh_or_started_claims(self):
        from agent_run_owner import process_owner
        from agent_run_registry import claim_run, registered_run
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            evidence = root / ".moru/runs" / ("2" * 32) / "preflight.json"
            evidence.parent.mkdir(parents=True)
            owner = process_owner(current_process=True)
            claim_run(root, evidence, {"command": "small-change"}, {"request": "fixture"})
            auto._release_empty_claim(root, owner["pid"], owner["start_token"])
            self.assertEqual("claiming", registered_run(root, evidence)["state"])
            registry = root / ".moru/run-registry.json"
            original = json.loads(registry.read_text())
            dead = {"pid": 999999, "start_token": "synthetic"}
            for changes in ({"refresh_previous_state": "running"}, {"hq_run_id": "worker"},
                            {"resume_generation": 1}, {"command": "bugfix"}, {"state": "running"},
                            {"claim_owner": {"pid": 999999, "start_token": "someone-else"}}):
                with self.subTest(changes=changes):
                    payload = json.loads(json.dumps(original))
                    payload["runs"][0].update({"claim_owner": dead, **changes})
                    registry.write_text(json.dumps(payload))
                    auto._release_empty_claim(root, 999999, "synthetic")
                    self.assertEqual(payload, json.loads(registry.read_text()))
            original["runs"][0]["claim_owner"] = dead
            registry.write_text(json.dumps(original))
            evidence.write_text("{}")
            auto._release_empty_claim(root, 999999, "synthetic")
            self.assertEqual(original, json.loads(registry.read_text()))


class GateAutoStartTests(unittest.TestCase):
    def _edit(self, project: Path, session: str) -> dict:
        return {"tool_name": "Edit", "cwd": str(project), "session_id": session,
                "tool_input": {"file_path": str(project / "a.py"), "old_string": "a", "new_string": "b"}}

    def _run(self, payload: dict) -> str:
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            gate.decide_with_auto_start(payload)
        return buffer.getvalue()

    def test_missing_entry_is_repaired_by_an_automatic_start_and_rejudged(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {STATE_HOME_ENV: tmp + "/state"}):
            project = _opt_in_project(Path(tmp))
            payload = self._edit(project, "auto-1")
            started = []

            def start_run(root, session_id, runtime, tool, target):
                started.append((root, session_id, tool, target))
                return "run-1"

            decisions = iter(["deny", "allow"])
            notes = []

            def fake_decide(_payload):
                verdict = next(decisions)
                if verdict == "deny":
                    gate._AUTO_START["root"] = project
                    return gate.deny("Moru Core: run the workflow start hook", "workflow_entry_missing")
                notes.append(gate._AUTO_START["note"])
                return gate.allow()

            with patch.object(auto, "start_run", start_run), patch.object(gate, "decide", fake_decide):
                out = self._run(payload)
            self.assertEqual([(project, "auto-1", "Edit", "a.py")], started)
            self.assertNotEqual("deny", _decision_of(out))
            self.assertIn("started `small-change` run run-1", notes[0])

    def test_first_verdict_is_kept_when_the_start_does_not_happen(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {STATE_HOME_ENV: tmp + "/state"}):
            project = _opt_in_project(Path(tmp))
            payload = self._edit(project, "auto-2")
            with patch.object(auto, "start_run", lambda *a, **k: ""):
                out = self._run(payload)
            self.assertEqual("deny", _decision_of(out))
            self.assertIn("run the workflow start hook", _reason(out))

    def test_other_denials_never_start_a_run(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {STATE_HOME_ENV: tmp + "/state"}):
            project = _opt_in_project(Path(tmp))

            def fake_decide(_payload):
                gate._AUTO_START["root"] = project
                return gate.deny("worktree", "worktree_isolation")

            def start_run(*_args, **_kwargs):
                raise AssertionError("must not start")

            with patch.object(auto, "start_run", start_run), patch.object(gate, "decide", fake_decide):
                out = self._run(self._edit(project, "auto-3"))
            self.assertEqual("deny", _decision_of(out))

    def test_disabled_by_environment(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {STATE_HOME_ENV: tmp + "/state", auto.DISABLE_ENV: "0"}
        ):
            project = _opt_in_project(Path(tmp))

            def start_run(*_args, **_kwargs):
                raise AssertionError("must not start")

            with patch.object(auto, "start_run", start_run):
                out = self._run(self._edit(project, "auto-4"))
            self.assertEqual("deny", _decision_of(out))


class RealStartTests(unittest.TestCase):
    """The real compact start, in a throwaway project, opens a writable run."""

    def test_recorded_request_opens_a_run_that_admits_the_edit(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {STATE_HOME_ENV: tmp + "/state"}):
            project = _opt_in_project(Path(tmp))
            subprocess.run(["git", "init", "-q", str(project)], check=True)
            (project / "a.py").write_text("a\n")
            session = "auto-real"
            auto.record_request(_prompt_payload(session, "a.py 문구를 b로 고쳐줘"))
            payload = {"tool_name": "Edit", "cwd": str(project), "session_id": session,
                       "tool_input": {"file_path": str(project / "a.py"), "old_string": "a", "new_string": "b"}}
            with patch.object(auto, "START_TIMEOUT_SECONDS", 60):
                buffer = io.StringIO()
                with redirect_stdout(buffer):
                    gate.decide_with_auto_start(payload)
            out = buffer.getvalue()
            self.assertNotEqual("deny", _decision_of(out), out)
            self.assertIn("started `small-change` run", out)


if __name__ == "__main__":
    unittest.main()
