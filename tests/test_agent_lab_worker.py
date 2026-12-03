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
if "session" in args and "read" in args:
    if os.environ.get("FAKE_ADE_OLD_APP") == "1":
        json.dump(log, open(state, "w"))
        sys.stderr.write("usage: moru-ade ...\n")
        sys.exit(2)
    print(json.dumps({"state": "succeeded", "reply": os.environ.get("FAKE_ADE_WHOLE", "DONE"),
                      "replyTruncated": os.environ.get("FAKE_ADE_CUT") == "1"}))
elif "task" in args and "close-run" in args:
    if os.environ.get("FAKE_ADE_CLOSE_FAILS") == "1":
        print(json.dumps({"state": "failed", "message": "cleanup incomplete"}))
        json.dump(log, open(state, "w"))
        sys.exit(1)
    print(json.dumps({"state": "succeeded", "effect": "closed"}))
elif "task" in args and "create" in args:
    print(json.dumps({"state": "succeeded", "resolved": {"taskId": "task-2"}}))
elif "task" in args and "run" in args:
    print(json.dumps({"state": "succeeded", "resolved": {"runId": "run-7"}}))
elif "session" in args and "list" in args and os.environ.get("FAKE_ADE_SCRIPT"):
    script = json.loads(Path(os.environ["FAKE_ADE_SCRIPT"]).read_text()) if False else None
    with open(os.environ["FAKE_ADE_SCRIPT"]) as fh:
        steps = json.load(fh)
    idx = min(log["polls"], len(steps) - 1)
    log["polls"] += 1
    sent = any("send" in c["args"] for c in log["calls"])
    rows = steps[idx]
    if sent:
        for r in rows:
            if r.get("runId") == os.environ.get("FAKE_ADE_SENT_RUN"):
                r = dict(r, state="busy")
        rows = [dict(r, state="busy") if r.get("runId") == os.environ.get("FAKE_ADE_SENT_RUN") else r for r in rows]
    print(json.dumps(rows))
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
    row = {"sessionId": "lab-1", "lab": True, "runId": "run-7", "agent": "claude", "taskId": "task-9"}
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
        for name in ("FAKE_ADE_OLD_APP", "FAKE_ADE_WHOLE", "FAKE_ADE_CUT", "FAKE_ADE_CLOSE_FAILS",
                     "FAKE_ADE_SCRIPT", "FAKE_ADE_SENT_RUN"):
            os.environ.pop(name, None)
        self.tmp.cleanup()

    def calls(self) -> list[dict]:
        return json.loads(self.state.read_text())["calls"]

    def test_grok_opens_as_a_lab_runtime(self) -> None:
        context = worker._context(self.env)
        self.assertEqual(worker.start(context, "grok", "compare it", None, fresh=True), "run-7")
        call = next(c for c in self.calls() if "run" in c["args"])
        self.assertIn("lab-grok", call["args"])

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

    def test_a_full_task_never_creates_a_continuation_and_waits_for_a_free_slot(self) -> None:
        # 6 panes all occupied by user Labs/terminals -> never reused; waits until one closes, then opens in same Task.
        script = Path(self.tmp.name) / "script.json"
        six_user = [{"sessionId": f"u{i}", "lab": True, "runId": f"user-{i}", "agent": "claude",
                     "taskId": "task", "taskTitle": "배포 확인", "state": "idle", "reply": "x"} for i in range(5)]
        six_user.append({"sessionId": "term-1", "lab": False, "taskId": "task", "taskTitle": "배포 확인", "state": "idle"})
        five_user = six_user[:5]
        script.write_text(json.dumps([six_user, six_user, five_user]), encoding="utf-8")
        os.environ["FAKE_ADE_SCRIPT"] = str(script)
        context = worker._context(self.env)
        err = io.StringIO()
        with redirect_stderr(err):
            run_id, reused = worker.start_or_reuse(context, "claude", "brief", None, sleep=lambda _: None)
        self.assertEqual((run_id, reused), ("run-7", False))
        calls = self.calls()
        self.assertFalse(any("create" in c["args"] for c in calls), "0 continuation Tasks created")
        self.assertFalse(any("send" in c["args"] for c in calls), "user Labs and terminals are never reused")
        run = next(c for c in calls if "run" in c["args"])
        self.assertEqual(run["args"][run["args"].index("--task") + 1], "task", "opens in the same Task")
        self.assertEqual(err.getvalue().count(worker.FULL_WAIT_NOTICE), 1, "notifies stderr once while waiting")

    def test_a_full_task_waits_until_a_busy_delegated_lab_becomes_idle_then_reuses_it(self) -> None:
        self._remember("모루 앱 빌드 파이프라인 확인", runtime="claude", model="m1")
        script = Path(self.tmp.name) / "script_busy.json"
        busy_rows = [
            {"sessionId": "lab-1", "lab": True, "runId": "run-7", "agent": "claude", "taskId": "task", "state": "busy"},
            *[{"sessionId": f"u{i}", "lab": True, "runId": f"user-{i}", "agent": "claude",
               "taskId": "task", "state": "idle"} for i in range(5)],
        ]
        idle_rows = [
            {"sessionId": "lab-1", "lab": True, "runId": "run-7", "agent": "claude", "taskId": "task",
             "state": "idle", "reply": "OLD"},
            *busy_rows[1:],
        ]
        script.write_text(json.dumps([busy_rows, busy_rows, idle_rows, idle_rows]), encoding="utf-8")
        os.environ["FAKE_ADE_SCRIPT"] = str(script)
        os.environ["FAKE_ADE_SENT_RUN"] = "run-7"
        context = worker._context(self.env)
        err = io.StringIO()
        with redirect_stderr(err):
            run_id, reused = worker.start_or_reuse(context, "claude", "모루 앱 빌드 결과 확인", None, "m1",
                                                   sleep=lambda _: None)
        self.assertEqual((run_id, reused), ("run-7", True))
        calls = self.calls()
        self.assertFalse(any("create" in c["args"] for c in calls), "0 continuation Tasks created")
        self.assertFalse(any("run" in c["args"] and "task" in c["args"] for c in calls), "reused instead of opening new")
        sent = next(c for c in calls if "send" in c["args"])
        self.assertEqual(sent["args"][sent["args"].index("--session") + 1], "lab-1")
        self.assertEqual(err.getvalue().count(worker.FULL_WAIT_NOTICE), 1)

    def test_a_full_task_falls_back_to_same_runtime_idle_delegated_lab_when_model_differs(self) -> None:
        self._remember("모루 앱 빌드 확인", runtime="claude", model="claude-other")
        os.environ["FAKE_ADE_IDLE"] = "1"
        os.environ["FAKE_ADE_FULL"] = "1"
        context = worker._context(self.env)
        run_id, reused = worker.start_or_reuse(context, "claude", "새 작업", None, "claude-fable-5-2",
                                               sleep=lambda _: None)
        self.assertEqual((run_id, reused), ("run-7", True))
        self.assertFalse(any("create" in c["args"] for c in self.calls()), "0 continuation Tasks created")
        sent = next(c for c in self.calls() if "send" in c["args"])
        self.assertEqual(sent["args"][sent["args"].index("--session") + 1], "lab-1", "reused delegated Lab, not user Lab")

    def test_wait_reports_a_pending_question_once_then_returns_the_answer(self) -> None:
        context = worker._context(self.env)
        err = io.StringIO()
        with redirect_stderr(err):
            reply = worker.wait(context, "run-7", timeout=60, sleep=lambda _: None)
        self.assertEqual(reply, "DONE")
        self.assertEqual(err.getvalue().count("Allow Bash?"), 1)

    def test_wait_returns_the_whole_answer_not_the_cut_list_reply(self) -> None:
        whole = "DONE" + "보고서 " * 6000
        os.environ["FAKE_ADE_WHOLE"] = whole
        context = worker._context(self.env)
        err = io.StringIO()
        with redirect_stderr(err):
            reply = worker.wait(context, "run-7", timeout=60, sleep=lambda _: None)
        self.assertEqual(reply, whole, "the list row only carries a cut copy")
        read = next(c for c in self.calls() if "read" in c["args"])
        self.assertEqual(read["args"][read["args"].index("--session") + 1], "lab-1")
        self.assertEqual(read["args"][read["args"].index("--project") + 1], "proj")
        self.assertNotIn("cut", err.getvalue())
        self.assertFalse(any("close-run" in c["args"] for c in self.calls()), "a Lab to continue stays open")

    def test_wait_says_when_the_app_cut_the_answer(self) -> None:
        os.environ["FAKE_ADE_CUT"] = "1"
        context = worker._context(self.env)
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(worker.wait(context, "run-7", timeout=60, sleep=lambda _: None), "DONE")
        self.assertIn("cut", err.getvalue())

    def test_wait_falls_back_to_the_list_reply_on_an_app_without_session_read(self) -> None:
        os.environ["FAKE_ADE_OLD_APP"] = "1"
        os.environ["FAKE_ADE_WHOLE"] = "never read"
        context = worker._context(self.env)
        with redirect_stderr(io.StringIO()):
            reply = worker.wait(context, "run-7", timeout=60, sleep=lambda _: None)
        self.assertEqual(reply, "DONE")
        self.assertTrue(any("read" in c["args"] for c in self.calls()), "it tried the whole answer first")

    def _registry(self) -> dict:
        context = worker._context(self.env)
        with worker._Registry(worker._registry_path(context)) as registry:
            return dict(registry.labs)

    def test_a_one_off_lab_is_new_recorded_once_and_closed_after_its_answer(self) -> None:
        os.environ["FAKE_ADE_IDLE"] = "1"
        self._remember("모루 앱 성능 최적화 렌더 경로 분석")
        context = worker._context(self.env)
        run_id, reused = worker.start_or_reuse(context, "claude", "모루 앱 성능 최적화 렌더 경로 분석", None, once=True)
        self.assertEqual((run_id, reused), ("run-7", False), "a one-off never takes a Lab kept for follow-ups")
        self.assertFalse(any("send" in c["args"] for c in self.calls()))
        self.assertTrue(self._registry()["run-7"]["once"])
        # A later similar start does not reuse the one-off Lab, idle as it is.
        again, reused = worker.start_or_reuse(context, "claude", "모루 앱 성능 최적화 렌더 경로 분석", None)
        self.assertFalse(reused)
        self.assertFalse(any("send" in c["args"] for c in self.calls()))
        os.environ.pop("FAKE_ADE_IDLE")
        self.assertEqual(worker.wait(context, "run-7", timeout=60, sleep=lambda _: None), "DONE")
        close = next(c for c in self.calls() if "close-run" in c["args"])
        self.assertEqual(close["args"][close["args"].index("--run") + 1], "run-7")
        self.assertEqual(close["args"][close["args"].index("--task") + 1], "task-9", "the Task the Lab is in")
        self.assertEqual(close["args"][close["args"].index("--project") + 1], "proj")
        order = [("read" in c["args"], "close-run" in c["args"]) for c in self.calls()]
        self.assertLess(order.index((True, False)), order.index((False, True)), "the answer is read before the close")
        self.assertNotIn("run-7", self._registry(), "a closed Lab is forgotten")

    def test_a_failed_close_still_returns_the_answer(self) -> None:
        os.environ["FAKE_ADE_CLOSE_FAILS"] = "1"
        context = worker._context(self.env)
        self.assertEqual(worker.start(context, "codex", "one-off check", None, once=True), "run-7")
        err = io.StringIO()
        with redirect_stderr(err):
            reply = worker.wait(context, "run-7", timeout=60, sleep=lambda _: None)
        self.assertEqual(reply, "DONE")
        self.assertIn("stays open", err.getvalue())
        self.assertTrue(self._registry()["run-7"]["once"], "still one-off: never reused, closed by the next wait")

    def test_the_command_line_marks_and_closes_a_one_off_lab(self) -> None:
        prompt = Path(self.tmp.name) / "prompt.txt"
        prompt.write_text("verify the build", encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            code = worker.main(["start", "--runtime", "agy", "--prompt-file", str(prompt), "--once"], environ=self.env)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue()), {"runId": "run-7", "runtime": "agy", "reused": False, "once": True})
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = worker.main(["wait", "--run", "run-7", "--timeout", "60"], environ=self.env)
        self.assertEqual((code, out.getvalue()), (0, "DONE\n"))
        self.assertTrue(any("close-run" in c["args"] for c in self.calls()))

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
