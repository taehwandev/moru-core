"""`moru-hook worker`: open a Lab through moru-ade and wait for its answer (a fake moru-ade records calls)."""

from __future__ import annotations

import io
import json
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from scripts import agent_lab_worker as worker

FAKE_ADE = r'''#!/usr/bin/env python3
import json, os, sys
state = os.environ["FAKE_ADE_STATE"]
args = sys.argv[1:]
log = json.load(open(state)) if os.path.exists(state) else {"calls": [], "polls": 0}
log["calls"].append({"args": args, "stdin": sys.stdin.read() if "-" in args else None})
full = os.environ.get("FAKE_ADE_FULL") == "1"
idle_mode = os.environ.get("FAKE_ADE_IDLE") == "1"
if "task" in args and "create" in args:
    print(json.dumps({"state": "succeeded", "resolved": {"taskId": "task-2"}}))
elif "task" in args and "run" in args:
    print(json.dumps({"state": "succeeded", "resolved": {"runId": "run-7"}}))
elif "session" in args and "list" in args and idle_mode:
    sent = any("send" in c["args"] for c in log["calls"])
    rows = [{"sessionId": "lab-1", "lab": True, "runId": "run-7", "agent": "claude", "taskId": "task",
             "taskTitle": "T", "state": "busy" if sent else "idle", "reply": "OLD"},
            {"sessionId": "mine", "lab": True, "runId": "run-user", "agent": "claude", "taskId": "task",
             "taskTitle": "T", "state": "idle", "reply": "x"}]
    if full:
        rows += [{"sessionId": f"s{i}", "taskId": "task", "taskTitle": "T"} for i in range(4)]
    print(json.dumps(rows))
elif "session" in args and "list" in args and full:
    print(json.dumps([{"sessionId": f"s{i}", "taskId": "task", "taskTitle": "배포 확인"} for i in range(6)]))
elif "session" in args and "list" in args:
    log["polls"] += 1
    row = {"sessionId": "lab-1", "lab": True, "runId": "run-7", "agent": "claude"}
    if os.environ.get("FAKE_ADE_STUCK") == "1":
        row.update(state="idle", reply="OLD")
    elif log["polls"] == 1:
        row.update(state="waiting", attention={"text": "Allow Bash?"})
    elif log["polls"] == 2:
        row.update(state="busy")
    else:
        row.update(state="idle", reply="DONE")
    print(json.dumps([{"sessionId": "t1", "lab": False}, row]))
json.dump(log, open(state, "w"))
'''


class LabWorkerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.ade = root / "moru-ade"
        self.ade.write_text(FAKE_ADE)
        self.ade.chmod(self.ade.stat().st_mode | stat.S_IEXEC)
        self.state = root / "state.json"
        self.env = {"MORU_ADE_BIN": str(self.ade), "MORU_ADE_CATALOG_PATH": "/cat.sqlite",
                    "MORU_PROJECT_ID": "proj", "MORU_TASK_ID": "task"}
        os.environ["FAKE_ADE_STATE"] = str(self.state)
        os.environ["MORU_LAB_WORKER_HOME"] = str(root / "workers")

    def tearDown(self) -> None:
        os.environ.pop("FAKE_ADE_STATE", None)
        os.environ.pop("MORU_LAB_WORKER_HOME", None)
        os.environ.pop("FAKE_ADE_IDLE", None)
        os.environ.pop("FAKE_ADE_FULL", None)
        self.tmp.cleanup()

    def calls(self) -> list[dict]:
        return json.loads(self.state.read_text())["calls"]

    def test_start_opens_a_lab_in_this_task_with_the_prompt(self) -> None:
        context = worker._context(self.env)
        self.assertEqual(worker.start(context, "agy", "do the thing", None), "run-7")
        call = next(c for c in self.calls() if "run" in c["args"])
        self.assertEqual(call["args"][:2], ["--catalog-path", "/cat.sqlite"])
        self.assertFalse(any("create" in c["args"] for c in self.calls()), "a Task with room gets no continuation")
        self.assertIn("lab-agy", call["args"])
        self.assertEqual(call["args"][call["args"].index("--task") + 1], "task")
        self.assertIn("--submit", call["args"])
        self.assertEqual(call["stdin"], "do the thing")
        self.assertNotIn("--model", call["args"], "the CLI's own model unless asked")

    def test_start_passes_the_chosen_model(self) -> None:
        context = worker._context(self.env)
        worker.start(context, "codex", "look", None, "gpt-6.2-astra")
        call = next(c for c in self.calls() if "run" in c["args"])
        self.assertEqual(call["args"][call["args"].index("--model") + 1], "gpt-6.2-astra")

    def test_a_full_task_continues_in_a_new_task_named_after_it(self) -> None:
        os.environ["FAKE_ADE_FULL"] = "1"
        try:
            context = worker._context(self.env)
            self.assertEqual(worker.start(context, "claude", "brief", None), "run-7")
        finally:
            os.environ.pop("FAKE_ADE_FULL", None)
        calls = self.calls()
        create = next(c for c in calls if "create" in c["args"])
        self.assertEqual(create["args"][create["args"].index("--title") + 1], "배포 확인 (2)")
        run = next(c for c in calls if "run" in c["args"])
        self.assertEqual(run["args"][run["args"].index("--task") + 1], "task-2", "the Lab opens in the continuation")

    def test_wait_reports_a_pending_question_once_then_returns_the_answer(self) -> None:
        context = worker._context(self.env)
        err = io.StringIO()
        with redirect_stderr(err):
            reply = worker.wait(context, "run-7", timeout=60, sleep=lambda _: None)
        self.assertEqual(reply, "DONE")
        self.assertEqual(err.getvalue().count("Allow Bash?"), 1)

    def test_send_gives_the_same_open_lab_its_follow_up(self) -> None:
        context = worker._context(self.env)
        self.assertEqual(worker.send(context, "run-7", "keep going", sleep=lambda _: None), "run-7")
        call = next(c for c in self.calls() if "send" in c["args"])
        self.assertEqual(call["args"][call["args"].index("--session") + 1], "lab-1", "the Lab's own session")
        self.assertIn("--submit", call["args"])
        self.assertEqual(call["stdin"], "keep going")
        self.assertFalse(any("run" in c["args"] and "task" in c["args"] for c in self.calls()), "no new Lab")
        with self.assertRaises(worker.WorkerError):
            worker.send(context, "run-gone", "x")
        # An idle Lab still showing its previous answer has not taken the follow-up.
        os.environ["FAKE_ADE_STUCK"] = "1"
        try:
            ticks = iter(range(100))
            with self.assertRaises(worker.WorkerError):
                worker.send(context, "run-7", "again", timeout=5, sleep=lambda _: None, clock=lambda: next(ticks))
        finally:
            os.environ.pop("FAKE_ADE_STUCK", None)
        with self.assertRaises(worker.WorkerError):
            worker.send(context, "run-7", "  ")

    def _remember(self, prompt: str, runtime: str = "claude", model: str | None = None) -> None:
        context = worker._context(self.env)
        with worker._Registry(worker._registry_path(context)) as registry:
            registry.note("run-7", runtime, model, None, prompt)

    def test_similar_work_goes_to_the_finished_lab_that_did_it(self) -> None:
        os.environ["FAKE_ADE_IDLE"] = "1"
        self._remember("모루 앱 성능 최적화 렌더 경로 분석")
        context = worker._context(self.env)
        run_id, reused = worker.start_or_reuse(context, "claude", "모루 앱 성능 최적화 상태 막대 수정", None)
        self.assertEqual((run_id, reused), ("run-7", True))
        sent = next(c for c in self.calls() if "send" in c["args"])
        self.assertEqual(sent["args"][sent["args"].index("--session") + 1], "lab-1", "never the user's own Lab")
        self.assertFalse(any("run" in c["args"] and "task" in c["args"] for c in self.calls()), "no new Lab")

    def test_unrelated_work_opens_a_new_lab_while_the_task_has_room(self) -> None:
        os.environ["FAKE_ADE_IDLE"] = "1"
        self._remember("블로그 글 교정")
        context = worker._context(self.env)
        run_id, reused = worker.start_or_reuse(context, "claude", "디스크 용량 정리 스크립트 작성", None)
        self.assertFalse(reused)
        self.assertFalse(any("send" in c["args"] for c in self.calls()))

    def test_a_full_task_reuses_an_idle_lab_before_a_continuation(self) -> None:
        os.environ["FAKE_ADE_IDLE"] = "1"
        os.environ["FAKE_ADE_FULL"] = "1"
        self._remember("블로그 글 교정")
        context = worker._context(self.env)
        run_id, reused = worker.start_or_reuse(context, "claude", "디스크 용량 정리 스크립트 작성", None)
        self.assertEqual((run_id, reused), ("run-7", True))
        self.assertFalse(any("create" in c["args"] for c in self.calls()), "no continuation Task")

    def test_another_runtime_or_model_or_fresh_is_not_reused(self) -> None:
        os.environ["FAKE_ADE_IDLE"] = "1"
        self._remember("모루 앱 성능 최적화", runtime="claude", model="claude-fable-5-2")
        context = worker._context(self.env)
        self.assertFalse(worker.start_or_reuse(context, "codex", "모루 앱 성능 최적화", None)[1])
        self.assertFalse(worker.start_or_reuse(context, "claude", "모루 앱 성능 최적화", None)[1], "other model")
        self.assertFalse(worker.start_or_reuse(context, "claude", "모루 앱 성능 최적화", None, "claude-fable-5-2",
                                               fresh=True)[1])

    def test_refusals(self) -> None:
        with self.assertRaises(worker.WorkerError):
            worker._context({"MORU_ADE_BIN": "x"})
        context = worker._context(self.env)
        with self.assertRaises(worker.WorkerError):
            worker.start(context, "gpt", "x", None)
        with self.assertRaises(worker.WorkerError):
            worker.start(context, "claude", "   ", None)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = worker.main(["status", "--run", "run-7"], environ={})
        self.assertEqual(code, 1)
        self.assertIn("Not a Moru app session", err.getvalue())


if __name__ == "__main__":
    unittest.main()
