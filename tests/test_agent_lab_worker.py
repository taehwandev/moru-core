"""`moru-hook worker`: open or reuse a worker terminal through moru-ade and wait for its answer (a fake moru-ade
records calls)."""

from __future__ import annotations

import io
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import warnings
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, call, patch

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
    print(json.dumps({"state": "succeeded", "resolved": {"taskId": "task-new"}}))
elif "task" in args and "list" in args:
    print(os.environ.get("FAKE_ADE_TASKS", "[]"))
elif "task" in args and "run" in args and os.environ.get("FAKE_ADE_REFUSE_FOLDER") == "1" and "--folder" in args:
    print(json.dumps({"state": "failed", "message": "The session folder must be the Project folder, a folder inside it, "
                      "or a member of the group it leads."}))
    json.dump(log, open(state, "w"))
    sys.exit(1)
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
    lab_task = os.environ.get("FAKE_ADE_LAB_TASK", "task")
    worker = {"sessionId": "session-1", "lab": False, "runId": "run-7", "agent": "claude", "taskId": lab_task,
              "taskTitle": "T", "state": "busy" if sent or os.environ.get("FAKE_ADE_BUSY") == "1" else "idle",
              "reply": "OLD"}
    if os.environ.get("FAKE_ADE_NO_RUNID") == "1":
        worker.pop("runId")
    rows = [worker,
            {"sessionId": "mine", "lab": False, "agent": "claude", "taskId": "task",
             "taskTitle": "T", "state": "idle", "reply": "x"},
            {"sessionId": "user-lab", "lab": True, "agent": "claude", "taskId": "task",
             "taskTitle": "T", "state": "idle", "reply": "x"}]
    if full:
        rows += [{"sessionId": f"s{i}", "taskId": "task", "taskTitle": "T"} for i in range(3 + (lab_task != "task"))]
    print(json.dumps(rows))
elif "session" in args and "list" in args and full:
    print(json.dumps([{"sessionId": f"s{i}", "taskId": "task", "taskTitle": "배포 확인"} for i in range(6)]))
elif "session" in args and "list" in args:
    log["polls"] += 1
    row = {"sessionId": "session-1", "lab": False, "runId": "run-7", "agent": "claude", "taskId": "task-9"}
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
        os.environ.pop("FAKE_ADE_LAB_TASK", None)
        os.environ.pop("FAKE_ADE_TASKS", None)
        for name in ("FAKE_ADE_OLD_APP", "FAKE_ADE_WHOLE", "FAKE_ADE_CUT", "FAKE_ADE_CLOSE_FAILS",
                     "FAKE_ADE_SCRIPT", "FAKE_ADE_SENT_RUN", "FAKE_ADE_BUSY", "FAKE_ADE_NO_RUNID"):
            os.environ.pop(name, None)
        self.tmp.cleanup()

    def calls(self) -> list[dict]:
        return json.loads(self.state.read_text())["calls"]

    def _runtime_arg(self) -> str:
        call = next(c for c in self.calls() if "run" in c["args"] and "task" in c["args"])
        return call["args"][call["args"].index("--runtime") + 1]

    def test_every_runtime_opens_as_a_terminal_agent_not_a_lab(self) -> None:
        context = worker._context(self.env)
        for runtime in worker.RUNTIMES:
            self.state.unlink(missing_ok=True)
            self.assertEqual(worker.start(context, runtime, "compare it", None, fresh=True), "run-7")
            # Negative control: the old `lab-<runtime>` opened a Lab, which an app restart dropped.
            self.assertEqual(self._runtime_arg(), runtime)
            self.assertFalse(any(arg.startswith("lab-") for c in self.calls() for arg in c["args"]))
        self.assertTrue(self._registry()["run-7"]["terminal"])

    def test_start_opens_a_terminal_in_this_task_with_the_prompt(self) -> None:
        context = worker._context(self.env)
        self.assertEqual(worker.start(context, "agy", "do the thing", None), "run-7")
        call = next(c for c in self.calls() if "run" in c["args"])
        self.assertEqual(call["args"][:2], ["--catalog-path", "/cat.sqlite"])
        self.assertFalse(any("create" in c["args"] for c in self.calls()), "a Task with room gets no continuation")
        self.assertEqual(self._runtime_arg(), "agy")
        self.assertEqual(call["args"][call["args"].index("--task") + 1], "task")
        self.assertIn("--submit", call["args"])
        self.assertEqual(call["stdin"], "do the thing")
        self.assertNotIn("--model", call["args"], "the CLI's own model unless asked")

    def test_visible_start_opens_in_the_callers_checkout_not_the_parent_project_root(self) -> None:
        with tempfile.TemporaryDirectory() as other:
            repo = Path(other) / "Presentation"
            (repo / "src").mkdir(parents=True)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            self.assertEqual(worker.caller_folder(str(repo / "src")), str(repo.resolve()))
            prompt = Path(self.tmp.name) / "brief.txt"
            prompt.write_text("brief", encoding="utf-8")
            here = os.getcwd()
            os.chdir(repo / "src")
            try:
                out = io.StringIO()
                with redirect_stdout(out):
                    code = worker.main(["start", "--runtime", "claude", "--prompt-file", str(prompt),
                                        "--visible", "--fresh"], environ=self.env)
            finally:
                os.chdir(here)
        self.assertEqual(code, 0)
        call = next(c for c in self.calls() if "run" in c["args"] and "task" in c["args"])
        self.assertEqual(call["args"][call["args"].index("--folder") + 1], str(repo.resolve()))

    def test_a_folder_outside_the_project_fails_loudly_instead_of_opening_elsewhere(self) -> None:
        os.environ["FAKE_ADE_REFUSE_FOLDER"] = "1"
        try:
            context = worker._context(self.env)
            with self.assertRaisesRegex(worker.WorkerError, "not part of this session's Moru Project"):
                worker.start(context, "claude", "brief", "/elsewhere/Presentation", fresh=True)
            # Negative control: without a folder the app does not refuse and the worker opens.
            self.assertEqual(worker.start(context, "claude", "brief", None, fresh=True), "run-7")
        finally:
            os.environ.pop("FAKE_ADE_REFUSE_FOLDER", None)

    def test_start_passes_the_chosen_model(self) -> None:
        context = worker._context(self.env)
        worker.start(context, "codex", "look", None, "gpt-6.2-astra")
        call = next(c for c in self.calls() if "run" in c["args"])
        self.assertEqual(call["args"][call["args"].index("--model") + 1], "gpt-6.2-astra")

    def _full_of_user_panes(self) -> None:
        script = Path(self.tmp.name) / "script.json"
        six_user = [{"sessionId": f"u{i}", "lab": True, "runId": f"user-{i}", "agent": "claude",
                     "taskId": "task", "taskTitle": "배포 확인", "state": "idle", "reply": "x"} for i in range(5)]
        six_user.append({"sessionId": "term-1", "lab": False, "taskId": "task", "taskTitle": "배포 확인", "state": "idle"})
        script.write_text(json.dumps([six_user]), encoding="utf-8")
        os.environ["FAKE_ADE_SCRIPT"] = str(script)

    def _opened_in(self) -> str:
        run = next(c for c in self.calls() if "run" in c["args"] and "task" in c["args"])
        return run["args"][run["args"].index("--task") + 1]

    def test_a_full_task_opens_in_a_new_continuation_task_instead_of_waiting(self) -> None:
        # 6 panes all taken by user Labs/terminals: never reused, and no wait: "Title (2)" is made once and used.
        self._full_of_user_panes()
        os.environ["FAKE_ADE_TASKS"] = json.dumps([{"id": "task", "title": "배포 확인", "sessionCount": 6}])
        context = worker._context(self.env)
        run_id, reused = worker.start_or_reuse(context, "claude", "brief", None, sleep=self.fail)
        self.assertEqual((run_id, reused), ("run-7", False))
        created = [c for c in self.calls() if "create" in c["args"]]
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["args"][created[0]["args"].index("--title") + 1], "배포 확인 (2)")
        self.assertFalse(any("send" in c["args"] for c in self.calls()), "user Labs and terminals are never reused")
        self.assertEqual(self._opened_in(), "task-new")

    def test_a_full_task_reuses_its_continuation_task_that_still_has_room(self) -> None:
        self._full_of_user_panes()
        os.environ["FAKE_ADE_TASKS"] = json.dumps([
            {"id": "task", "title": "배포 확인", "sessionCount": 6},
            {"id": "task-2", "title": "배포 확인 (2)", "sessionCount": 0},
            {"id": "other", "title": "다른 일 (2)", "sessionCount": 0},
        ])
        context = worker._context(self.env)
        with patch.object(worker.NativeProbe, "request", return_value={"task_index": 1}) as probe:
            worker.start_or_reuse(context, "claude", "brief", None, sleep=self.fail)
        self.assertEqual(probe.call_args_list, [
            call("--completion-probe", "lab-continuation-task", {
                "rows": [("배포 확인", 6), ("배포 확인 (2)", 0), ("다른 일 (2)", 0)],
                "base": "배포 확인",
                "limit": 6,
            }),
            call("--completion-probe", "lab-worker-launch-argv", {
                "project": "proj", "task": "task-2", "runtime": "claude", "folder": "", "model": "",
            }),
        ])
        self.assertFalse(any("create" in c["args"] for c in self.calls()), "an empty continuation is reused, not duplicated")
        self.assertEqual(self._opened_in(), "task-2")

    def test_unsuitable_native_row_falls_back_to_the_python_title_order(self) -> None:
        os.environ["FAKE_ADE_TASKS"] = json.dumps([
            {"id": "task", "title": "검토", "sessionCount": 6},
            {"id": "task-2", "title": "검토 (2)", "sessionCount": 0},
            {"id": "other", "title": "다른 일 (2)", "sessionCount": 0},
            {"taskId": "task-10", "title": "검토 (10)", "sessionCount": 5},
        ])
        context = worker._context(self.env)
        for reply in ({"task_index": 2}, {"task_index": 1}, {"task_index": True},
                      {"next_number": 11}, {"next_number": 2}, ["unexpected"]):
            with self.subTest(reply=reply), patch.object(worker.NativeProbe, "request", return_value=reply):
                self.assertEqual(worker.task_with_room(context), "task-10")
        self.assertFalse(any("create" in call["args"] for call in self.calls()))

    def test_native_continuation_checks_ties_and_row_limit(self) -> None:
        tasks = [{"title": "other"}] * 4095 + [{"title": "검토 (2)"}]
        with patch.object(worker.NativeProbe, "request", return_value={"task_index": 4095}) as probe:
            self.assertEqual(worker._native_continuation(tasks, "검토", 6), (4095, 2))
            tasks[1] = {"title": "검토 (2)"}
            self.assertIsNone(worker._native_continuation(tasks, "검토", 6))
            probe.return_value = {"task_index": 1}
            self.assertEqual(worker._native_continuation(tasks, "검토", 6), (1, 2))
            probe.reset_mock()
            tasks.append({"title": "검토 (10)"})
            self.assertIsNone(worker._native_continuation(tasks, "검토", 6))
            probe.assert_not_called()
            self.assertEqual(worker._python_continuation(tasks, "검토", 6)[0], 4096)

    def test_native_continuation_requires_exact_next_number(self) -> None:
        tasks = [{"title": "검토 (2)", "sessionCount": 6}, {"title": "검토 (10)", "sessionCount": 6}]
        for number in (2, 10, 12, True, 11.0):
            with self.subTest(number=number), patch.object(worker.NativeProbe, "request",
                                                          return_value={"next_number": number}):
                self.assertIsNone(worker._native_continuation(tasks, "검토", 6))
        with patch.object(worker.NativeProbe, "request", return_value={"next_number": 11}):
            self.assertEqual(worker._native_continuation(tasks, "검토", 6), (None, 11))

    def test_full_continuations_lead_to_the_next_number_only(self) -> None:
        self._full_of_user_panes()
        os.environ["FAKE_ADE_TASKS"] = json.dumps([
            {"id": "task", "title": "배포 확인", "sessionCount": 6},
            {"id": "task-2", "title": "배포 확인 (2)", "sessionCount": 6},
        ])
        context = worker._context(self.env)
        worker.start_or_reuse(context, "claude", "brief", None, sleep=self.fail)
        created = [c for c in self.calls() if "create" in c["args"]]
        self.assertEqual([c["args"][c["args"].index("--title") + 1] for c in created], ["배포 확인 (3)"])

    def test_a_full_task_with_only_a_worker_on_another_model_opens_in_a_continuation(self) -> None:
        self._remember("모루 앱 빌드 확인", runtime="claude", model="claude-other")
        os.environ["FAKE_ADE_IDLE"] = "1"
        os.environ["FAKE_ADE_FULL"] = "1"
        os.environ["FAKE_ADE_TASKS"] = json.dumps([{"id": "task", "title": "T", "sessionCount": 6}])
        context = worker._context(self.env)
        run_id, reused = worker.start_or_reuse(context, "claude", "새 작업", None, "claude-fable-5-2",
                                               sleep=lambda _: None)
        self.assertFalse(reused, "an asked-for model is never swapped for another")
        self.assertFalse(any("send" in c["args"] for c in self.calls()))
        self.assertEqual(self._opened_in(), "task-new")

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
        self.assertEqual(read["args"][read["args"].index("--session") + 1], "session-1")
        self.assertEqual(read["args"][read["args"].index("--project") + 1], "proj")
        self.assertNotIn("cut", err.getvalue())
        self.assertFalse(any("close-run" in c["args"] for c in self.calls()), "a worker to continue stays open")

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
            code = worker.main(["start", "--runtime", "agy", "--prompt-file", str(prompt), "--once", "--visible"],
                               environ=self.env)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue()),
                         {"runId": "run-7", "runtime": "agy", "reused": False, "once": True, "mode": "visible"})
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = worker.main(["wait", "--run", "run-7", "--timeout", "60"], environ=self.env)
        self.assertEqual((code, out.getvalue()), (0, "DONE\n"))
        self.assertTrue(any("close-run" in c["args"] for c in self.calls()))

    def test_send_types_the_follow_up_into_the_same_open_terminal(self) -> None:
        context = worker._context(self.env)
        # First poll: the worker sits on "Allow Bash?". The follow-up must not be typed into that question.
        with self.assertRaisesRegex(worker.WorkerError, "Allow Bash"):
            worker.send(context, "run-7", "keep going", sleep=lambda _: None)
        self.assertFalse(any("send" in c["args"] for c in self.calls()), "nothing typed into a pending question")
        self.assertEqual(worker.send(context, "run-7", "keep going", sleep=lambda _: None), "run-7")
        call = next(c for c in self.calls() if "send" in c["args"])
        self.assertEqual(call["args"][call["args"].index("--session") + 1], "session-1", "the worker's own terminal")
        self.assertIn("--submit", call["args"])
        self.assertEqual(call["stdin"], "keep going")
        self.assertFalse(any("run" in c["args"] and "task" in c["args"] for c in self.calls()), "no new terminal")
        with self.assertRaises(worker.WorkerError):
            worker.send(context, "run-gone", "x")
        # An idle worker still showing its previous answer has not taken the follow-up.
        os.environ["FAKE_ADE_STUCK"] = "1"
        try:
            ticks = iter(range(100))
            with self.assertRaises(worker.WorkerError):
                worker.send(context, "run-7", "again", timeout=5, sleep=lambda _: None, clock=lambda: next(ticks))
        finally:
            os.environ.pop("FAKE_ADE_STUCK", None)
        with self.assertRaises(worker.WorkerError):
            worker.send(context, "run-7", "  ")

    def _remember(self, prompt: str, runtime: str = "claude", model: str | None = None, run_id: str = "run-7",
                  terminal: bool = True, session: str | None = None) -> None:
        context = worker._context(self.env)
        with worker._Registry(worker._registry_path(context)) as registry:
            registry.note(run_id, runtime, model, None, prompt, terminal=terminal)
            if session:
                registry.labs[run_id]["sessionId"] = session

    def _sent_to(self) -> str:
        sent = next(c for c in self.calls() if "send" in c["args"])
        return sent["args"][sent["args"].index("--session") + 1]

    def _opened_any(self) -> bool:
        return any("run" in c["args"] and "task" in c["args"] for c in self.calls())

    def _worker_batch(self):
        registry = worker._Registry(Path(self.tmp.name) / "batch.json")
        registry.labs = {f"run-{i}": {"runtime": "codex", "terminal": True, "prompts": ["private"]}
                         for i in range(256)}
        rows = [{"runId": f"run-{i}", "sessionId": f"session-{i}", "agent": "codex",
                 "state": "idle", "reply": "private"} for i in reversed(range(256))]
        return registry, rows

    def test_worker_batch_reuses_verified_positions_without_two_sets_of_scans(self) -> None:
        registry, rows = self._worker_batch()
        baseline, _ = self._worker_batch()
        rows[0]["agent"] = "terminal"
        rows[1]["state"] = "busy"
        rows[2]["typing"] = True
        rows[3]["lab"] = True
        with patch.object(worker.NativeProbe, "request", return_value=None), \
                patch.object(worker, "_row_for", wraps=worker._row_for) as scans:
            old = worker._reusable_from_rows(rows, baseline, "codex", None, None)
            self.assertEqual(scans.call_count, 512)
        reply = {"indices": list(reversed(range(256)))}
        with patch.object(worker.NativeProbe, "request", return_value=reply) as probe, \
                patch.object(worker, "_row_for", side_effect=AssertionError("rescanned")):
            new = worker._reusable_from_rows(rows, registry, "codex", None, None)
        probe.assert_called_once_with("--completion-probe", "lab-continuation-task",
                                      {"run_ids": list(registry.labs), "row_ids": [row["runId"] for row in rows]})
        self.assertEqual(new, old)
        self.assertEqual([key for key, _ in new], [f"run-{i}" for i in range(252)])
        self.assertEqual(registry.labs, baseline.labs)
        self.assertEqual(registry.labs["run-255"]["sessionId"], "session-255")

    def test_worker_batch_rejects_malformed_and_cross_worker_replies_before_linking(self) -> None:
        valid = list(reversed(range(256)))
        for reply in (None, {}, {"indices": True}, {"indices": valid, "extra": 1}, {"indices": valid[:-1]},
                      *({"indices": valid[:-1] + [bad]} for bad in (False, 0.0, -1, 256, 1))):
            registry, rows = self._worker_batch()
            with self.subTest(reply=reply), patch.object(worker.NativeProbe, "request", return_value=reply):
                self.assertIsNone(registry.link(rows))
                self.assertEqual(registry.labs["run-255"]["sessionId"], "session-255")

    def test_worker_batch_keeps_restore_duplicate_and_small_list_semantics(self) -> None:
        with patch.object(worker.NativeProbe, "request") as probe:
            registry, rows = self._worker_batch()
            registry.labs["run-255"]["sessionId"] = "session-255"
            rows[0].pop("runId")
            rows[1]["runId"] = rows[2]["runId"]
            registry.link(rows)
            self.assertIn("run-255", registry.labs)
            self.assertNotIn("run-254", registry.labs)
            self.assertEqual(registry.labs["run-253"]["sessionId"], "session-254")
            registry, rows = self._worker_batch()
            registry.link([rows[0], *rows])
            self.assertEqual(len(registry.labs), 256)
            # The old search never even inspects a malformed trailing row
            # when every run has matched earlier.
            registry.link([*rows, None])
            self.assertEqual(len(registry.labs), 256)
            registry.link(rows[:1])
            self.assertEqual(list(registry.labs), ["run-255"])
            probe.assert_not_called()

    def test_an_idle_worker_of_the_runtime_takes_even_unrelated_work_while_the_task_has_room(self) -> None:
        os.environ["FAKE_ADE_IDLE"] = "1"
        self._remember("블로그 글 교정")
        context = worker._context(self.env)
        run_id, reused = worker.start_or_reuse(context, "claude", "디스크 용량 정리 스크립트 작성", None)
        self.assertEqual((run_id, reused), ("run-7", True))
        self.assertEqual(self._sent_to(), "session-1", "never the user's own terminal or Lab")
        self.assertFalse(self._opened_any(), "no new terminal while a worker is idle")
        self.assertEqual(self._registry()["run-7"]["sessionId"], "session-1", "its terminal is remembered")

    def test_a_busy_worker_is_not_interrupted_and_a_new_one_opens(self) -> None:
        os.environ["FAKE_ADE_IDLE"] = "1"
        os.environ["FAKE_ADE_BUSY"] = "1"
        self._remember("블로그 글 교정")
        context = worker._context(self.env)
        self.assertFalse(worker.start_or_reuse(context, "claude", "블로그 글 교정", None)[1])
        self.assertFalse(any("send" in c["args"] for c in self.calls()))
        self.assertTrue(self._opened_any())

    def test_a_worker_whose_agent_exited_is_not_given_a_prompt(self) -> None:
        script = Path(self.tmp.name) / "script.json"
        shell_left = [{"sessionId": "session-1", "lab": False, "runId": "run-7", "agent": "terminal", "taskId": "task",
                       "taskTitle": "T", "state": "idle", "reply": "OLD"}]
        script.write_text(json.dumps([shell_left]), encoding="utf-8")
        os.environ["FAKE_ADE_SCRIPT"] = str(script)
        self._remember("블로그 글 교정")
        context = worker._context(self.env)
        self.assertFalse(worker.start_or_reuse(context, "claude", "블로그 글 교정", None)[1])
        self.assertFalse(any("send" in c["args"] for c in self.calls()), "the bare shell gets no prompt")

    def test_a_worker_is_found_again_after_an_app_restart(self) -> None:
        # The restored terminal is listed under the session id the worker remembered, even before its Run shows.
        os.environ["FAKE_ADE_IDLE"] = "1"
        os.environ["FAKE_ADE_NO_RUNID"] = "1"
        self._remember("앱 빌드 확인", session="session-1")
        context = worker._context(self.env)
        self.assertEqual(worker.start_or_reuse(context, "claude", "다음 확인", None, sleep=lambda _: None),
                         ("run-7", True))
        self.assertEqual(self._sent_to(), "session-1")
        self.assertFalse(self._opened_any())

    def test_an_app_still_restoring_its_sessions_forgets_no_worker(self) -> None:
        script = Path(self.tmp.name) / "script.json"
        restored = [{"sessionId": "session-5", "lab": False, "runId": "run-5", "agent": "codex", "taskId": "task",
                     "taskTitle": "T", "state": "idle", "reply": "OLD"}]
        script.write_text(json.dumps([[], restored]), encoding="utf-8")
        os.environ["FAKE_ADE_SCRIPT"] = str(script)
        os.environ["FAKE_ADE_SENT_RUN"] = "run-5"
        self._remember("감사 실행", runtime="codex", run_id="run-5")
        context = worker._context(self.env)
        self.assertFalse(worker.start_or_reuse(context, "claude", "다른 일", None)[1], "nothing listed yet")
        self.assertIn("run-5", self._registry(), "an empty list is a restoring app, not closed workers")
        self.assertEqual(worker.start_or_reuse(context, "codex", "다음 감사", None, sleep=lambda _: None),
                         ("run-5", True))
        self.assertEqual(self._sent_to(), "session-5")

    def test_a_closed_worker_is_forgotten(self) -> None:
        os.environ["FAKE_ADE_IDLE"] = "1"
        self._remember("감사 실행", runtime="codex", run_id="run-gone")
        context = worker._context(self.env)
        self.assertFalse(worker.start_or_reuse(context, "codex", "감사", None)[1])
        self.assertNotIn("run-gone", self._registry())

    def test_user_sessions_and_labs_from_older_workers_are_never_reused(self) -> None:
        os.environ["FAKE_ADE_IDLE"] = "1"
        self._remember("블로그 글 교정", terminal=False)  # a Lab an older worker opened, still idle
        context = worker._context(self.env)
        self.assertFalse(worker.start_or_reuse(context, "claude", "블로그 글 교정", None)[1])
        self.assertFalse(any("send" in c["args"] for c in self.calls()), "not the old Lab, not 'mine', not 'user-lab'")

    def test_an_answered_worker_stays_open_and_idle_for_the_next_start(self) -> None:
        context = worker._context(self.env)
        self.assertEqual(worker.start(context, "claude", "첫 작업", None), "run-7")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(worker.wait(context, "run-7", timeout=60, sleep=lambda _: None), "DONE")
        self.assertFalse(any("close-run" in c["args"] for c in self.calls()))
        self.assertIn("run-7", self._registry())
        os.environ["FAKE_ADE_IDLE"] = "1"
        self.assertEqual(worker.start_or_reuse(context, "claude", "두 번째 작업", None, sleep=lambda _: None),
                         ("run-7", True))
        self.assertEqual(len([c for c in self.calls() if "run" in c["args"] and "task" in c["args"]]), 1,
                         "one terminal for both")

    def test_a_full_task_reuses_an_idle_worker_before_a_continuation(self) -> None:
        os.environ["FAKE_ADE_IDLE"] = "1"
        os.environ["FAKE_ADE_FULL"] = "1"
        self._remember("블로그 글 교정")
        context = worker._context(self.env)
        run_id, reused = worker.start_or_reuse(context, "claude", "디스크 용량 정리 스크립트 작성", None)
        self.assertEqual((run_id, reused), ("run-7", True))
        self.assertFalse(any("create" in c["args"] for c in self.calls()), "no continuation Task")

    def test_a_full_task_reuses_its_idle_worker_waiting_in_a_continuation_task(self) -> None:
        os.environ["FAKE_ADE_IDLE"] = "1"
        os.environ["FAKE_ADE_FULL"] = "1"
        os.environ["FAKE_ADE_LAB_TASK"] = "task-2"
        self._remember("블로그 글 교정")
        context = worker._context(self.env)
        run_id, reused = worker.start_or_reuse(context, "claude", "디스크 용량 정리 스크립트 작성", None)
        self.assertEqual((run_id, reused), ("run-7", True), "the idle worker in 'Title (2)' is reused")
        self.assertFalse(self._opened_any(), "no new terminal")
        self.assertFalse(any("create" in c["args"] for c in self.calls()), "no new continuation Task")

    def test_the_best_fit_among_idle_workers_is_the_same_model_then_similar_work(self) -> None:
        script = Path(self.tmp.name) / "script.json"
        rows = [{"sessionId": f"session-{n}", "lab": False, "runId": f"run-{n}", "agent": "claude", "taskId": "task",
                 "taskTitle": "T", "state": "idle", "reply": "OLD"} for n in (1, 2, 3)]
        script.write_text(json.dumps([rows]), encoding="utf-8")
        os.environ["FAKE_ADE_SCRIPT"] = str(script)
        os.environ["FAKE_ADE_SENT_RUN"] = "run-3"
        self._remember("블로그 글 교정", run_id="run-1", model="claude-fable-5-2")
        self._remember("모루 앱 성능 렌더 경로", run_id="run-2")
        self._remember("모루 앱 성능 상태 막대", run_id="run-3")
        context = worker._context(self.env)
        self.assertEqual(worker.start_or_reuse(context, "claude", "모루 앱 성능 상태 막대 수정", None,
                                               sleep=lambda _: None), ("run-3", True))
        self.assertEqual(self._sent_to(), "session-3")

    def test_another_runtime_model_or_fresh_opens_a_new_terminal(self) -> None:
        os.environ["FAKE_ADE_IDLE"] = "1"
        self._remember("모루 앱 성능 최적화", runtime="claude", model="claude-fable-5-2")
        context = worker._context(self.env)
        self.assertFalse(worker.start_or_reuse(context, "codex", "모루 앱 성능 최적화", None)[1])
        self.assertFalse(worker.start_or_reuse(context, "claude", "모루 앱 성능 최적화", None, "claude-opus-5-5")[1],
                         "other model")
        self.assertFalse(worker.start_or_reuse(context, "claude", "모루 앱 성능 최적화", None, "claude-fable-5-2",
                                               fresh=True)[1])
        self.assertFalse(any("send" in c["args"] for c in self.calls()))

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

    def test_auto_launcher_selects_only_exact_background_status(self) -> None:
        with patch.object(sys, "path", [str(Path(worker.__file__).parent), *sys.path]):
            from support.native_launcher_install import native_launcher_header

        root = Path(self.tmp.name)
        entry = root / "moru-hook"
        entry.write_text(native_launcher_header())
        entry.chmod(0o755)
        for name in ("moru-hook-native", "python3"):
            stub = root / name
            stub.write_text(f'#!/bin/sh\nprintf "%s\\n" "{name}" "$@"\n')
            stub.chmod(0o755)
        run = "bgw-abcdef012345"
        exact = ("status", "--run", run)
        wait = ("wait", "--run", run)
        inspect = ("open", "--run", run)
        inline = "--run=" + run
        supported = (exact, wait, inspect, ("status", inline), ("wait", inline), ("open", inline),
                     (*wait, "--timeout", "60"), (*wait, "--timeout=1"),
                     ("wait", inline, "--timeout", "9999"), ("wait", inline, "--timeout=60"))
        declined = ((*exact, "extra"), ("status", "--run", run[:-1]), ("status", "--run", run + "0"),
                    ("status", "--run", "bgw-Abcdef012345"), ("status", "--run", "bgw-123456789ab/"),
                    ("status", "--run", "visible"), ("status", inline, "--timeout=1"),
                    ("wait", "--run", "visible"), ("wait", "--run", run + "0"), ("wait", inline, inline),
                    ("send", "--run", run), (*inspect, "extra"), ("open", "--run", "visible"),
                    ("open", inline, "--timeout", "1"), ("wait", "--run", inline), ("wait", "--run"),
                    (*wait, "--timeout=2", "--timeout=3"), ("wait", inline, "--timeout"),
                    ("wait", "--timeout", "60", inline), ("start",), ())
        bad_timeouts = ("0", "01", "10000", "1.2", "2e3", "-1", "+1", "1 2", "a", "")
        for args in (*supported, *declined, *((*wait, "--timeout", t) for t in bad_timeouts),
                     *(("wait", inline, "--timeout=" + t) for t in bad_timeouts)):
            with self.subTest(args=args):
                done = subprocess.run([str(entry), "worker", *args], env={"PATH": str(root)},
                                      text=True, capture_output=True, check=True, timeout=5)
                backend = "moru-hook-native" if args in supported else "python3"
                self.assertEqual([backend, str(entry), "worker", *args], done.stdout.splitlines())

    def test_background_open_uses_current_launcher_and_quotes_session_without_launching(self) -> None:
        root = Path(self.tmp.name)
        run = "bgw-abcdef012345"
        folder = root / "bg" / run
        folder.mkdir(parents=True)
        (folder / "final.json").write_text('{"answer":"private"}')
        cid = "작업 'one' $HOME"
        for runtime, flag in (("claude", "--resume"), ("codex", "resume"), ("agy", "--conversation"),
                              ("grok", "--resume")):
            row = {"schema": 1, "mode": "background", "runId": run, "state": "done", "runtime": runtime,
                   "conversationId": "", "sessionId": cid, "launcher": "ignored"}
            (folder / "status.json").write_text(json.dumps(row))
            for managed in (False, True):
                env = {"MORU_LAB_WORKER_HOME": str(root), "MORU_CLI_BIN": f" {self.ade} " if managed else ""}
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(0, worker.main(["open", "--run", run], environ=env))
                report = json.loads(out.getvalue())
                prefix = f"moru {runtime} --" if managed else runtime
                self.assertEqual(report["resumeCommand"], f"{prefix} {flag} {shlex.quote(cid)}")
                self.assertEqual(cid, report["conversationId"])
                self.assertFalse(report["openedInApp"])
                self.assertNotIn("private", out.getvalue())
                self.assertFalse(self.state.exists())

    def test_background_wait_keeps_denials_summary_and_failure_channel(self) -> None:
        home = Path(self.tmp.name) / "workers"
        run = "bgw-abcdef012345"
        folder = home / "bg" / run
        folder.mkdir(parents=True)
        row = {"schema": 1, "runId": run, "mode": "background", "summary": "요약",
               "denials": [{"tool_name": "쓰기"}, {}, {"tool_name": "Bash", "tool_input": "private"},
                           {"tool_name": "Bash"}, {"tool_name": ""}, None]}
        notice = ("\n\n[moru-hook worker] Permission was refused in the background for: ?, Bash, 쓰기. "
                  "Approve it and `send` a follow-up, or rerun the worker with --visible.\n")
        for state, answer in (("done", "작업\n"), ("done", ""), ("failed", "do not print")):
            (folder / "status.json").write_text(json.dumps({**row, "state": state}))
            (folder / "final.json").write_text(json.dumps({"answer": answer}))
            expected = (0, (answer or "요약") + notice, "") if state == "done" else (1, "", "moru-hook worker: 요약\n")
            for args in (["--run", run], ["--run", run, "--timeout", "60"], ["--run=" + run, "--timeout=60"]):
                with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                    code = worker.main(["wait", *args], environ={"MORU_LAB_WORKER_HOME": str(home)})
                self.assertEqual(expected, (code, out.getvalue(), err.getvalue()))

    def test_background_worker_without_answer_uses_summary_but_never_invents_reply(self) -> None:
        home = Path(self.tmp.name) / "workers"
        run = "bgw-abcdef012345"
        folder = home / "bg" / run
        folder.mkdir(parents=True)
        finished = "2026-12-23T03:00:00Z"
        row = {"schema": 1, "mode": "background", "runId": run, "runtime": "claude", "state": "done",
               "summary": "Finished", "lastStep": "Finished", "updatedAt": finished, "finishedAt": finished,
               "denials": [{"tool_name": "Write"}]}
        status = folder / "status.json"
        status.write_text(json.dumps(row))
        results = {}
        for action in ("status", "wait", "open"):
            with redirect_stdout(io.StringIO()) as out:
                code = worker.main([action, "--run", run], environ={"MORU_LAB_WORKER_HOME": str(home)})
            self.assertEqual(0, code)
            results[action] = out.getvalue()
        self.assertEqual(row, json.loads(results["status"]))
        self.assertTrue(results["wait"].startswith("Finished\n\n[moru-hook worker]"))
        self.assertIn("refused in the background for: Write.", results["wait"])
        self.assertFalse(json.loads(results["open"])["openedInApp"])
        self.assertEqual([status], list(folder.iterdir()))

    def test_completed_background_status_preserves_reply_position_and_unicode(self) -> None:
        home = Path(self.tmp.name) / "작업"
        run = "bgw-abcdef012345"
        folder = home / "bg" / run
        folder.mkdir(parents=True)
        for state, answer in (("done", "한글\n🙂"), ("failed", "")):
            row = {"schema": 1, "runId": run, "reply": "old", "mode": "background", "state": state}
            status = folder / "status.json"
            final = folder / "final.json"
            status.write_text(json.dumps(row))
            final.write_text(json.dumps({"answer": answer}))
            before = (status.read_bytes(), final.read_bytes())
            with redirect_stdout(io.StringIO()) as out:
                code = worker.main(["status", "--run", run], environ={"MORU_LAB_WORKER_HOME": str(home)})
            self.assertEqual(0, code)
            self.assertEqual(json.dumps({**row, "reply": answer}, ensure_ascii=False) + "\n", out.getvalue())
            self.assertEqual(before, (status.read_bytes(), final.read_bytes()))
            self.assertFalse(self.state.exists())

    def test_background_runner_spawn_failure_finishes_start_without_leaking_error(self) -> None:
        bg = worker.bg_worker
        error = OSError("private launch detail")
        with patch.object(bg.subprocess, "Popen", side_effect=error) as spawn:
            with self.assertRaises(OSError) as caught:
                bg.start("claude", "inspect")
        self.assertIs(caught.exception, error)
        spawn.assert_called_once()
        run = spawn.call_args.args[0][-1]
        row = bg.status(run)
        self.assertEqual(("failed", 1, None), (row["state"], row["turn"], row["pid"]))
        self.assertTrue(row["finishedAt"])
        self.assertEqual(row["finishedAt"], row["updatedAt"])
        self.assertNotIn(str(error), json.dumps(row))
        with self.assertRaisesRegex(ValueError, "Unable to start background worker runner"):
            bg.wait(run, 1, sleep=lambda _: self.fail("failed launch should not poll"))
        status = bg.run_dir(run) / "status.json"
        before = status.read_bytes()
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = worker.main(["wait", "--run", run])
        self.assertEqual((1, "", "moru-hook worker: Unable to start background worker runner\n"),
                         (code, out.getvalue(), err.getvalue()))
        self.assertEqual(before, status.read_bytes())
        self.assertFalse((status.parent / "final.json").exists())

    def test_background_runtime_launch_failure_reports_runner_pid_without_reply(self) -> None:
        bg = worker.bg_worker
        for runtime in ("claude", "codex", "agy", "grok"):
            with self.subTest(runtime=runtime), patch.object(bg, "_spawn_runner"):
                run = bg.start(runtime, "private prompt")
                with patch.object(bg, "build_command", side_effect=OSError("실행 실패")), \
                        patch.object(bg.subprocess, "Popen", side_effect=AssertionError("unexpected process")):
                    self.assertEqual(1, bg._execute_turn(run))
                folder = bg.run_dir(run)
                status = folder / "status.json"
                before = status.read_bytes()
                row = json.loads(before)
                summary = f"Unable to start {runtime}: 실행 실패"
                self.assertEqual(("failed", "Failed to start", os.getpid(), 1, summary),
                                 (row["state"], row["lastStep"], row["pid"], row["turn"], row["summary"]))
                self.assertTrue(row["finishedAt"])
                self.assertEqual(row["updatedAt"], row["finishedAt"])
                self.assertNotIn("reply", row)
                env = {"MORU_LAB_WORKER_HOME": str(folder.parent.parent)}
                for action in ("status", "wait", "open"):
                    with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                        code = worker.main([action, "--run", run], environ=env)
                    if action == "wait":
                        self.assertEqual((1, "", f"moru-hook worker: {summary}\n"),
                                         (code, out.getvalue(), err.getvalue()))
                    else:
                        self.assertEqual((0, ""), (code, err.getvalue()))
                        report = json.loads(out.getvalue())
                        if action == "status":
                            self.assertEqual(row, report)
                        else:
                            self.assertEqual("failed", report["state"])
                            self.assertIsNone(report["resumeCommand"])
                self.assertEqual(before, status.read_bytes())
                self.assertFalse((folder / "final.json").exists())

    def test_background_runtime_exit_with_no_answer_keeps_only_failure_summary(self) -> None:
        bg = worker.bg_worker
        cases = [
            (23, "", "Exited with code 23"),
            (-9, " \t\n", "Exited with code -9"),
            (1, " 한도\x1c  초과\n다시\t시도 ", "한도 초과 다시 시도"),
            (2, "🧪" * 501, "🧪" * 497 + "..."),
        ]
        for code, message, summary in cases:
            with self.subTest(code=code), patch.object(bg, "_spawn_runner"):
                run = bg.start("claude", "private prompt")
                event = {"type": "result", "result": "", "permission_denials": [{"tool_name": "Write"}]}

                def launch(*args, stderr, **kwargs):
                    stderr.write(message)
                    proc = Mock(stdin=None, stdout=[json.dumps(event)])
                    proc.wait.return_value = code
                    return proc

                command = (["/mock/moru", "claude", "--harness", "--"], None)
                with (patch.object(bg, "build_command", return_value=command),
                      patch.object(bg.subprocess, "Popen", side_effect=launch)):
                    self.assertEqual(1, bg._execute_turn(run))
                folder = bg.run_dir(run)
                status = folder / "status.json"
                before = status.read_bytes()
                row = json.loads(before)
                step = summary if len(summary) <= 120 else summary[:117] + "..."
                self.assertEqual(("failed", summary, step), (row["state"], row["summary"], row["lastStep"]))
                self.assertEqual((os.getpid(), 1, "/mock/moru"), (row["pid"], row["turn"], row["launcher"]))
                self.assertEqual(row["updatedAt"], row["finishedAt"])
                self.assertEqual(event["permission_denials"], row["denials"])
                self.assertNotIn("reply", row)
                for action in ("status", "wait", "open"):
                    with (redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err,
                          patch.object(worker, "moru_launcher", return_value=None)):
                        result = worker.main([action, "--run", run])
                    if action == "wait":
                        self.assertEqual((1, "", f"moru-hook worker: {summary}\n"),
                                         (result, out.getvalue(), err.getvalue()))
                    else:
                        self.assertEqual((0, ""), (result, err.getvalue()))
                        report = json.loads(out.getvalue())
                        if action == "status":
                            self.assertEqual(row, report)
                        else:
                            self.assertEqual("failed", report["state"])
                            self.assertIsNone(report["resumeCommand"])
                self.assertEqual(before, status.read_bytes())
                self.assertFalse((folder / "final.json").exists())

    def test_background_runner_spawn_failure_allows_followup_retry(self) -> None:
        bg = worker.bg_worker
        run = "bgw-abcdef012345"
        folder = bg.run_dir(run)
        bg._write_json_atomic(folder / "status.json", {
            "runId": run, "turn": 1, "state": "done", "conversationId": "session", "pid": 123,
        })
        bg._write_json_atomic(folder / "final.json", {"answer": "old reply"})
        with patch.object(bg.subprocess, "Popen", side_effect=OSError("spawn failed")):
            with self.assertRaises(OSError):
                bg.send(run, "resume")
        failed = bg.status(run)
        self.assertEqual(("failed", 2, None), (failed["state"], failed["turn"], failed["pid"]))
        self.assertNotIn("reply", failed)
        with patch.object(bg.subprocess, "Popen") as spawn:
            self.assertEqual(run, bg.send(run, "retry"))
            spawn.assert_called_once()
        retried = bg.status(run)
        self.assertEqual(("starting", 3, "session"), (retried["state"], retried["turn"], retried["conversationId"]))
        self.assertIsNone(retried["finishedAt"])

    def test_background_runner_spawn_failure_preserves_replaced_attempt(self) -> None:
        bg = worker.bg_worker
        for change in ({"turn": 2}, {"pid": 42}, {"state": "running"}, {"updatedAt": "newer"}):
            with self.subTest(change=change):
                replacement = {}

                def replace_then_fail(command, **kwargs):
                    path = bg.run_dir(command[-1]) / "status.json"
                    replacement.update(json.loads(path.read_text()), **change)
                    bg._write_json_atomic(path, replacement)
                    raise OSError("spawn failed")

                with patch.object(bg.subprocess, "Popen", side_effect=replace_then_fail):
                    with self.assertRaises(OSError):
                        bg.start("claude", "inspect")
                path = bg.run_dir(replacement["runId"]) / "status.json"
                self.assertEqual(replacement, json.loads(path.read_text()))

    def test_background_runner_reaps_without_blocking_the_caller(self) -> None:
        started = threading.Event()
        release = threading.Event()
        threads = []

        def wait():
            threads.append(threading.current_thread())
            started.set()
            release.wait(5)
            return 0

        with patch.object(worker.bg_worker.subprocess, "Popen") as spawn:
            spawn.return_value.wait.side_effect = wait
            try:
                worker.bg_worker._spawn_runner("bgw-abcdef012345", self.env)
                self.assertTrue(started.wait(3))
                self.assertIsNot(threads[0], threading.current_thread())
                self.assertTrue(threads[0].daemon)
                self.assertTrue(threads[0].is_alive())
                self.assertTrue(spawn.call_args.kwargs["start_new_session"])
            finally:
                release.set()
                for thread in threads:
                    if thread is not threading.current_thread():
                        thread.join(3)
            self.assertFalse(threads[0].is_alive())
            spawn.return_value.wait.assert_called_once_with()

    def test_background_runner_reaper_failure_does_not_retry_or_fail_launch(self) -> None:
        with patch.object(worker.bg_worker.subprocess, "Popen") as spawn, \
                patch.object(threading.Thread, "start", side_effect=RuntimeError("no threads")) as start:
            run = worker.bg_worker.start("claude", "inspect", environ=dict(os.environ))
            self.assertTrue(run.startswith("bgw-"))
            start.assert_called_once_with()
            spawn.assert_called_once()
            spawn.return_value.wait.assert_not_called()

    def test_background_worker_default_start_status_wait_send_resume_and_open(self) -> None:
        root = Path(self.tmp.name)
        work_dir = root / "work"
        work_dir.mkdir()
        fake_claude = root / "fake-claude.py"
        calls_log = root / "claude-calls.jsonl"
        fake_claude.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            f"log_path = {str(calls_log)!r}\n"
            "args = sys.argv[1:]\n"
            "prompt = sys.stdin.read()\n"
            "with open(log_path, 'a', encoding='utf-8') as fh:\n"
            "    fh.write(json.dumps({'cwd': os.getcwd(), 'args': args, 'prompt': prompt}) + '\\n')\n"
            "cid = args[args.index('--resume') + 1] if '--resume' in args else 'conv-bg-777'\n"
            "print(json.dumps({'type': 'system', 'subtype': 'init', 'session_id': cid}), flush=True)\n"
            "print(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': 'Read'}]}}), flush=True)\n"
            "reply = f'TURN2:{prompt.strip()}' if '--resume' in args else f'TURN1:{prompt.strip()}'\n"
            "print(json.dumps({'type': 'result', 'subtype': 'success', 'session_id': cid, 'result': reply}), flush=True)\n",
            encoding="utf-8",
        )
        fake_claude.chmod(fake_claude.stat().st_mode | stat.S_IEXEC)
        prompt1 = root / "p1.txt"
        prompt1.write_text("inspect module A", encoding="utf-8")
        prompt2 = root / "p2.txt"
        prompt2.write_text("now verify B", encoding="utf-8")
        env = {
            **self.env,
            "MORU_LAB_WORKER_HOME": str(root / "bg-home"),
            "MORU_WORKER_BIN_CLAUDE": str(fake_claude),
        }

        # Default `start` (no --visible) runs in tracked background mode without calling moru-ade.
        out = io.StringIO()
        with redirect_stdout(out), warnings.catch_warnings(record=True) as observed:
            warnings.simplefilter("always", ResourceWarning)
            code = worker.main(["start", "--runtime", "claude", "--folder", str(work_dir), "--prompt-file", str(prompt1)],
                               environ=env)
        self.assertFalse([w.message for w in observed if isinstance(w.source, subprocess.Popen)])
        self.assertEqual(code, 0)
        started = json.loads(out.getvalue())
        self.assertEqual(started["mode"], "background")
        run_id = started["runId"]
        self.assertTrue(run_id.startswith("bgw-"))
        self.assertFalse(self.state.exists(), "background default must not call moru-ade")

        # `wait` returns the full first turn answer.
        out = io.StringIO()
        with redirect_stdout(out):
            code = worker.main(["wait", "--run", run_id, "--timeout", "15"], environ=env)
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), "TURN1:inspect module A")

        # `status` reports conversationId, state, lastStep, updatedAt, reply.
        out = io.StringIO()
        with redirect_stdout(out):
            code = worker.main(["status", "--run", run_id], environ=env)
        self.assertEqual(code, 0)
        st = json.loads(out.getvalue())
        self.assertEqual(st["state"], "done")
        self.assertEqual(st["conversationId"], "conv-bg-777")
        self.assertEqual(st["reply"], "TURN1:inspect module A")
        self.assertTrue(st["lastStep"] and st["updatedAt"])

        # `send` to a finished background worker resumes the same conversationId.
        out = io.StringIO()
        with redirect_stdout(out), warnings.catch_warnings(record=True) as observed:
            warnings.simplefilter("always", ResourceWarning)
            code = worker.main(["send", "--run", run_id, "--prompt-file", str(prompt2)], environ=env)
        self.assertFalse([w.message for w in observed if isinstance(w.source, subprocess.Popen)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue()), {"runId": run_id, "sent": True, "mode": "background"})

        out = io.StringIO()
        with redirect_stdout(out):
            code = worker.main(["wait", "--run", run_id, "--timeout", "15"], environ=env)
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), "TURN2:now verify B")

        # `open` reports the conversationId and exact resume command.
        out = io.StringIO()
        with redirect_stdout(out):
            code = worker.main(["open", "--run", run_id], environ=env)
        self.assertEqual(code, 0)
        opened = json.loads(out.getvalue())
        self.assertEqual(opened["conversationId"], "conv-bg-777")
        self.assertEqual(opened["resumeCommand"], "claude --resume conv-bg-777")

        calls = [json.loads(line) for line in calls_log.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(calls), 2)
        self.assertNotIn("--resume", calls[0]["args"])
        self.assertIn("--resume", calls[1]["args"])
        self.assertEqual(calls[1]["args"][calls[1]["args"].index("--resume") + 1], "conv-bg-777")


    def test_codex_and_agy_background_workers_run_with_full_access(self) -> None:
        # Owner decision 2026-12-08: delegated workers of every runtime run in the background, never asking.
        from scripts.support import bg_worker_protocol
        self.assertTrue({"claude", "codex", "agy"} <= worker.BACKGROUND_RUNTIMES)
        env = {"MORU_WORKER_BIN_CODEX": "codex", "MORU_WORKER_BIN_AGY": "agy"}
        cmd, _ = bg_worker_protocol.build_command("codex", "do it", environ=env)
        self.assertEqual(cmd[cmd.index("--sandbox") + 1], "danger-full-access")
        resumed, _ = bg_worker_protocol.build_command("codex", "more", conversation_id="c-1", environ=env)
        self.assertIn('sandbox_mode="danger-full-access"', resumed)
        agy, _ = bg_worker_protocol.build_command("agy", "do it", environ=env)
        self.assertIn("--dangerously-skip-permissions", agy)

    def test_grok_background_worker_runs_with_full_access(self) -> None:
        from scripts.support import bg_worker_protocol
        self.assertIn("grok", worker.BACKGROUND_RUNTIMES)
        cmd, stdin = bg_worker_protocol.build_command("grok", "do it", environ={"MORU_WORKER_BIN_GROK": "grok"})
        self.assertIn("--always-approve", cmd)
        self.assertEqual(stdin, "do it")

    def test_visible_flag_still_opens_a_terminal(self) -> None:
        prompt = Path(self.tmp.name) / "prompt.txt"
        prompt.write_text("check the build", encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            env = {**self.env, "MORU_LAB_WORKER_HOME": str(Path(self.tmp.name) / "bg"),
                   "MORU_WORKER_BIN_GROK": "/nonexistent/agent"}
            code = worker.main(["start", "--runtime", "grok", "--prompt-file", str(prompt), "--fresh", "--visible"],
                               environ=env)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["mode"], "visible")

    def test_background_worker_drops_the_parent_session_identity(self) -> None:
        from scripts.support import bg_worker
        parent = {"PATH": "/usr/bin", "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "parent",
                  "CLAUDE_CODE_MESSAGING_SOCKET": "/s", "CLAUDE_CODE_MESSAGING_TOKEN": "t",
                  "MORU_SESSION_ID": "parent", "MORU_SESSION_TOKEN": "secret", "MORU_RUN_ID": "r"}
        child = bg_worker.child_environment(parent)
        self.assertEqual(child["PATH"], "/usr/bin")
        for key in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_MESSAGING_SOCKET",
                    "CLAUDE_CODE_MESSAGING_TOKEN", "MORU_SESSION_TOKEN"):
            self.assertNotIn(key, child)
        self.assertEqual((child["MORU_SESSION_ID"], child["MORU_RUN_ID"]), ("", ""))

    def test_background_worker_reports_refused_permissions_and_rejects_bad_run_ids(self) -> None:
        from scripts.support import bg_worker, bg_worker_protocol
        state = {"conversationId": None, "lastText": None, "result": None, "plain": [], "denials": []}
        bg_worker_protocol.parse_stream_line("claude", json.dumps({
            "type": "result", "result": "partly done", "session_id": "c1",
            "permission_denials": [{"tool_name": "Bash", "tool_input": {"command": "make deploy"}}]}), state)
        self.assertEqual(state["denials"][0]["tool_name"], "Bash")
        answer = bg_worker._with_denials("partly done", state["denials"])
        self.assertIn("partly done", answer)
        self.assertIn("refused in the background for: Bash", answer)
        self.assertFalse(bg_worker.is_bg_run("../etc"))
        with self.assertRaises(ValueError):
            bg_worker.run_dir("bgw-../../x")

    def test_background_claude_worker_runs_with_full_permissions(self) -> None:
        # Without it a headless worker was refused every write outside its folder, with nobody to ask.
        from scripts.support import bg_worker_protocol
        env = {"MORU_WORKER_BIN_CLAUDE": "claude"}
        cmd, _ = bg_worker_protocol.build_command("claude", "do it", environ=env)
        self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "bypassPermissions")
        resumed, _ = bg_worker_protocol.build_command("claude", "more", conversation_id="abc-123", environ=env)
        self.assertIn("bypassPermissions", resumed)


if __name__ == "__main__":
    unittest.main()
