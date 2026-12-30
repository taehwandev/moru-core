"""A project lead requests headless sub runs and reads its inbox through files Moru Control owns."""

from __future__ import annotations

import io
import os
import json
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_sub_run as sub

from support.native_probe_transport import NativeProbe  # noqa: E402
from native_pretool_support import environment  # noqa: E402

HQ_ENV = ("MORU_HQ_ATTEMPT_RUN_ID", "MORU_HQ_SUB_REQUEST_ID")


class SubRunTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve()
        self.hq = self.project / ".moru" / "hq"

    def test_discussion_independence_order_and_failed_participant(self):
        for failed in (False, True):
            with self.subTest(failed=failed):
                item = f"discussion-{failed}"
                sub._write_atomic(self.hq / "lead-inbox" / f"{item}.json", {"id": item})
                calls = []

                def dispatch(project, runtime, prompt, **kwargs):
                    self.assertEqual("readonly", kwargs["isolation"])
                    self.assertFalse(kwargs["madang_ticket"])
                    self.assertEqual(item if "stage: synthesis" in prompt else None, kwargs["inbox_id"])
                    calls.append((runtime, prompt))
                    return {"reqId": str(len(calls))}

                def status(project, req):
                    return {"state": "failed" if failed and req == "3" else "done", "summary": f"answer-{req}"}

                with patch.object(sub, "request_sub_run", side_effect=dispatch), patch.object(sub, "request_status", side_effect=status):
                    result = sub.discuss(self.project, item, "Which design?", ["codex", "claude", "agy"])
                self.assertEqual(6 if failed else 7, len(calls))
                for _, prompt in calls[:3]:
                    self.assertIn("independent answer", prompt)
                    self.assertNotIn("answer-1", prompt)
                for _, prompt in calls[3:-1]:
                    self.assertIn("peer review", prompt)
                    self.assertIn("answer-1", prompt)
                    self.assertIn("answer-2", prompt)
                self.assertIn("synthesis", calls[-1][1])
                self.assertIn("answer-4", calls[-1][1])
                stored = json.loads(Path(result["resultFile"]).read_text())
                self.assertEqual(result["synthesis"], stored["synthesis"])
                self.assertEqual("" if failed else "answer-3", stored["answers"]["agy"])
                with self.assertRaises(FileExistsError):
                    sub.discuss(self.project, item, "Which design?", ["codex", "claude"])

    def test_madang_ticket_start_overrides(self):
        for flag, expected in (([], None), (["--madang-ticket"], True), (["--no-madang-ticket"], False)):
            with self.subTest(flag=flag), patch.object(sys, "stdin", io.StringIO("Work")), redirect_stdout(io.StringIO()):
                code = sub.main(["--project", str(self.project), "start", "--runtime", "codex",
                                 "--brief-file", "-", "--wait", "0", *flag])
                self.assertEqual(0, code)
                records = list((self.hq / "sub-requests").glob("*.json"))
                self.assertEqual(1, len(records))
                record = json.loads(records[0].read_text())
                self.assertEqual(expected, record.get("madangTicket"))
                records[0].unlink()

    def test_cli_uses_native_answers_for_both_read_operations(self):
        cases = [
            (["status", "--req-id", "req-1"], "hq-sub-run-status",
             {"kind": "request", "key": "req-1", "waitSchema": 1, "acceptedSchema": 1, "requestSchema": 1,
              "queueSchema": 1},
             {"reqId": "req-1", "state": "pending"}),
            (["status", "--run-id", "run-1"], "hq-sub-run-status",
             {"kind": "run", "key": "run-1", "statusSchema": 1}, {"runId": "run-1", "state": "done"}),
            (["inbox", "--session", " lead-1 "], "hq-sub-run-inbox",
             {"session": "lead-1", "compact": True}, []),
            (["inbox", "show", "--id", " a ", "--session", " lead-1 "], "hq-sub-run-inbox-show",
             {"session": "lead-1", "itemId": "a"}, {"id": "a", "title": None, "request": "본문", "createdAt": None}),
        ]
        for args, operation, payload, value in cases:
            with self.subTest(args=args), redirect_stdout(io.StringIO()) as output:
                with patch.object(NativeProbe, "request", return_value={"value": value}) as probe:
                    with patch.object(sub, "open_inbox", side_effect=AssertionError("Python inbox ran")), \
                         patch.object(sub, "run_status", side_effect=AssertionError("Python run status ran")), \
                         patch.object(sub, "request_status", side_effect=AssertionError("Python request status ran")):
                        self.assertEqual(0, sub.main(["--project", str(self.project), *args]))
                probe.assert_called_once_with("--completion-probe", operation,
                                              {"project": str(self.project), **payload})
                self.assertEqual(value, json.loads(output.getvalue()))

    @unittest.skipUnless(os.environ.get("MORU_TEST_NATIVE_LAUNCHER"), "requires a native launcher candidate")
    def test_native_cli_matches_python_read_fixtures(self):
        root = Path(__file__).resolve().parents[1]
        home = self.project / "home"
        launcher = home / ".moru/bin/moru-hook-native"
        launcher.parent.mkdir(parents=True)
        launcher.symlink_to(Path(os.environ["MORU_TEST_NATIVE_LAUNCHER"]).resolve())
        (home / ".moru/moru-root").write_text(str(root))

        def write(relative, value):
            path = self.hq / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(value), encoding="utf-8")

        for index in range(21):
            write(f"runs/r{index}/status.json", {"runId": f"r{index}", "state": "permission_needed",
                                                "continuedBy": f"r{index + 1}"})
        write("sub-requests/accepted.processed.json", {"runId": "r0"})
        write("sub-requests/starting.processed.json", {"runId": "new", "reqId": "starting"})
        write("runs/first/status.json", {"runId": "first", "continuedBy": "paused"})
        write("runs/paused/status.json", {"runId": "paused", "state": "paused", "usagePause": True,
                                          "usageBudget": {"modelCalls": 12}, "usage": {"tokens": 3}})
        write("runs/leader/status.json", {"runId": "leader", "state": "stopped", "usagePause": "leader"})
        write("sub-requests/accepted.failed.json", {"error": "ignored"})
        write("sub-requests/refused.failed.json", {"error": "한" * 400})
        for key, reason in (("deferred", "💬" * 121), ("stalled", "madang_pending")):
            write(f"sub-requests/{key}.json", {"reqId": key, "schema": 1, "usageBudget": {"modelCalls": 2},
                                               "contextUsage": {"originalBytes": 19}, "prompt": "private"})
            write(f"sub-requests/{key}.waiting.json", {"reqId": key, "reason": reason, "detail": "한" * 501})
        for item in ("z", "a", "other", "closed"):
            write(f"lead-inbox/{item}.json", {"id": item, "title": item})
        write("lead-inbox/.other.hq.json", {"sessionId": "another-lead"})
        write("lead-inbox/.a.hand-lead.json", {"sessionId": "lead"})
        write("lead-inbox/.a.hand-lead.b.json", {"sessionId": "lead.b"})
        write("lead-inbox/.a.report-lead.b.json", {"sessionId": "lead.b", "summary": "검증"})
        write("lead-inbox/closed.done.json", {})
        (self.hq / "lead-inbox/link.json").symlink_to(self.hq / "lead-inbox/a.json")
        write("lead-inbox/oversize.json", {"id": "oversize", "request": "x" * sub.MAX_JSON_BYTES})

        fixtures = [
            (["status", "--run-id", "r0"], sub.run_status(self.project, "r0")),
            *[(["status", "--run-id", key], sub.run_status(self.project, key)) for key in ("first", "leader")],
            *[(["status", "--req-id", key], sub.request_status(self.project, key))
              for key in ("accepted", "starting", "refused", "pending", "deferred", "stalled")],
            (["inbox", "--session", "lead"], sub.inbox_rows(sub.open_inbox(self.project, session="lead"))),
            (["inbox", "--full"], sub.open_inbox(self.project)),
            (["inbox", "show", "--id", "other", "--session", "another-lead"],
             sub.inbox_item(sub.open_inbox(self.project, session="another-lead"), "other")),
        ]
        with patch.dict(os.environ, environment(self.project, root), clear=True):
            with patch.object(sub, "_read", side_effect=AssertionError("Python handoff fallback ran")):
                self.assertEqual(sub.handoffs(self.project, "a"), [
                    {"sessionId": "lead.b", "handedAt": None, "report": "검증", "reportedAt": None},
                    {"sessionId": "lead", "handedAt": None},
                ])
            for args, reference in fixtures:
                with self.subTest(args=args), redirect_stdout(io.StringIO()) as output:
                    with patch.object(sub, "_open_inbox_rows", side_effect=AssertionError("Python inbox ran")), \
                         patch.object(sub, "run_status", side_effect=AssertionError("Python run status ran")), \
                         patch.object(sub, "request_status", side_effect=AssertionError("Python request status ran")):
                        self.assertEqual(0, sub.main(["--project", str(self.project), *args]))
                    self.assertEqual(json.dumps(reference, ensure_ascii=False) + "\n", output.getvalue())

    def test_inbox_show_fallback_reads_only_target_and_assignment(self):
        folder = self.hq / "lead-inbox"
        item = {"id": "a", "title": "질문", "request": "본문", "createdAt": None}
        sub._write_atomic(folder / "a.json", dict(item, source="direct"))
        sub._write_atomic(folder / ".a.hq.json", {"sessionId": "lead"})
        for index in range(5):
            sub._write_atomic(folder / f"b{index}.json", {"id": f"b{index}", "request": "x" * 220000})
        (folder / "bad.json").write_text("{")
        args = ["--project", str(self.project), "inbox", "show", "--id", "a", "--session", "lead"]
        for reply in (None, {"value": [item]}, {"value": dict(item, id="other")},
                      {"value": dict(item, request=False)}, {"value": dict(item, extra="private")}, {"value": {"id": "a"}}):
            with self.subTest(reply=reply), patch.object(NativeProbe, "request", return_value=reply), \
                    patch.object(sub, "_read", wraps=sub._read) as reads, redirect_stdout(io.StringIO()) as output:
                self.assertEqual(0, sub.main(args))
                self.assertEqual(item, json.loads(output.getvalue()))
                self.assertEqual(["a.json", ".a.hq.json"], [call.args[0].name for call in reads.call_args_list])
        with patch.object(NativeProbe, "request", return_value=None), redirect_stderr(io.StringIO()):
            self.assertNotEqual(0, sub.main([*args[:-1], "another"]))
            sub._write_atomic(folder / "a.done.json", {"id": "a.done"})
            self.assertNotEqual(0, sub.main(args))
            self.assertNotEqual(0, sub.main([*args[:5], "a.done"]))

    def test_inbox_show_archive_returns_original_only_when_live_missing(self):
        relative = "lead-inbox/a.json"
        archived = f"archive/2026-11/{relative}"
        item = {"id": "a", "request": "archived", "source": "direct"}
        sub._write_atomic(self.hq / archived, item)
        sub._write_atomic(self.hq / "archive/index.json",
                          {"schema": 1, "entries": [{"source": relative, "path": archived}]})
        args = ["--project", str(self.project), "inbox", "show", "--id", "a"]
        with patch.object(NativeProbe, "request", side_effect=AssertionError("archive probed")), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(0, sub.main(args))
            self.assertEqual(item, json.loads(output.getvalue()))
        sub._write_atomic(self.hq / relative, {"id": "a", "request": "live"})
        with patch.object(NativeProbe, "request", return_value=None), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(0, sub.main(args))
            self.assertEqual("live", json.loads(output.getvalue())["request"])

    def test_compact_inbox_compatibility_and_preview_limits(self):
        body = "한" * 159 + " \n🙂"
        full = [{"id": "a", "request": sub.TICKET_STARTED_TAG + " note\n\n" + body},
                {"id": "b", "request": "🙂" * 160}, {"id": "c", "request": sub.TICKET_STARTED_TAG}]
        expected = sub.inbox_rows(full)
        self.assertEqual(expected[0]["preview"], "한" * 159 + "…")
        self.assertEqual(expected[0]["chars"], 162)
        self.assertEqual(expected[1]["preview"], "🙂" * 160)
        self.assertEqual(expected[2]["chars"], 0)
        for reply in (expected, full, [dict(expected[0], request="private")],
                      [dict(expected[0], chars=False)], [dict(expected[0], preview="x" * 162)]):
            with patch.object(NativeProbe, "request", return_value={"value": reply}), \
                    patch.object(sub, "open_inbox", return_value=full) as fallback:
                self.assertEqual(sub._compact_inbox(self.project, "lead"), expected)
                if reply is expected:
                    fallback.assert_not_called()
                else:
                    fallback.assert_called_once_with(self.project, session="lead")

    def test_inbox_lists_one_short_row_per_request_and_show_reads_one_whole(self):
        folder = self.hq / "lead-inbox"
        folder.mkdir(parents=True)
        note = "[티켓 서브런 시작됨] Moru Control이 이 요청의 서브런을 이미 시작했어요. 새로 `start --for` 하지 말고 검수하세요."
        long_request = f"{note}\n\n" + "모루 데스크탑앱 입력이 느려요.\n" * 40
        items = {"leadreq-a": {"id": "leadreq-a", "title": "느린 입력", "request": long_request, "createdAt": "2026-12-18T00:50:00Z"},
                 "leadreq-b": {"id": "leadreq-b", "title": "질문", "request": "상태 알려줘", "createdAt": "2026-12-18T00:51:00Z"}}
        for key, item in items.items():
            (folder / f"{key}.json").write_text(json.dumps(item, ensure_ascii=False), encoding="utf-8")

        def cli(*args):
            with redirect_stdout(io.StringIO()) as output, patch.object(NativeProbe, "request", return_value=None):
                code = sub.main(["--project", str(self.project), "inbox", *args])
            return code, output.getvalue()

        code, text = cli()
        self.assertEqual(0, code)
        rows = json.loads(text)
        self.assertEqual(["leadreq-a", "leadreq-b"], [row["id"] for row in rows])
        self.assertTrue(rows[0]["ticketStarted"])
        self.assertNotIn("ticketStarted", rows[1])
        self.assertNotIn("request", rows[0])
        self.assertNotIn("start --for", text, "the ticket note stays out of the list")
        self.assertLessEqual(len(rows[0]["preview"]), sub.INBOX_PREVIEW_CHARS + 1)
        self.assertTrue(rows[0]["preview"].endswith("…"))
        self.assertEqual(len(long_request) - len(note) - 2, rows[0]["chars"])
        self.assertEqual({"id": "leadreq-b", "title": "질문", "createdAt": "2026-12-18T00:51:00Z",
                          "preview": "상태 알려줘", "chars": 6}, rows[1])
        self.assertLess(len(text), len(long_request) / 2)

        code, text = cli("show", "--id", "leadreq-a")
        self.assertEqual(0, code)
        self.assertEqual(long_request, json.loads(text)["request"], "show prints the whole stored request")
        code, text = cli("--full")
        self.assertEqual([items["leadreq-a"], items["leadreq-b"]], json.loads(text))
        for args in (("show",), ("show", "--id", "leadreq-missing")):
            with self.subTest(args=args), redirect_stderr(io.StringIO()):
                self.assertNotEqual(0, cli(*args)[0])

    def control_accepts(self, run_id="hqrun-1", refuse=None):
        """Stand in for Moru Control: accept the first request it sees."""
        def worker():
            folder = self.hq / "sub-requests"
            for _ in range(200):
                requests = [p for p in folder.glob("subreq-*.json")
                            if not p.name.endswith((".processed.json", ".failed.json"))] if folder.is_dir() else []
                if requests:
                    req = requests[0]
                    stem = req.name[:-len(".json")]
                    if refuse:
                        (folder / f"{stem}.failed.json").write_text(json.dumps({"error": refuse}))
                    else:
                        (folder / f"{stem}.processed.json").write_text(json.dumps({"runId": run_id}))
                    return
                time.sleep(0.02)
        thread = threading.Thread(target=worker)
        thread.start()
        self.addCleanup(thread.join)

    def test_request_carries_runtime_parent_and_lead_task_and_returns_the_run(self):
        (self.hq).mkdir(parents=True)
        (self.hq / "lead.json").write_text(json.dumps({"schema": 1, "sessionId": "lead-sess", "taskId": "task-9"}))
        self.control_accepts()
        result = sub.request_sub_run(self.project, "codex", "Fix the cart slice.",
                                     environ={"MORU_RUN_ID": "run-7"}, wait_seconds=3, poll=0.02)
        self.assertEqual({"runId": "hqrun-1", "state": "accepted"}, {k: result[k] for k in ("runId", "state")})
        request = json.loads((self.hq / "sub-requests" / f"{result['reqId']}.json").read_text())
        self.assertEqual("codex", request["runtime"])
        self.assertEqual("lead-sess", request["parentSessionId"])  # falls back to lead.json
        self.assertEqual("run-7", request["parentRunId"])
        self.assertEqual("task-9", request["moruTaskId"])
        mode = (self.hq / "sub-requests" / f"{result['reqId']}.json").stat().st_mode & 0o777
        self.assertEqual(0o600, mode)

    def test_session_env_wins_over_lead_file_and_refusal_is_reported(self):
        self.control_accepts(refuse="project cap reached")
        with self.assertRaisesRegex(RuntimeError, "project cap reached"):
            sub.request_sub_run(self.project, "agy", "x", environ={"MORU_SESSION_ID": "sess-a"}, wait_seconds=3, poll=0.02)
        request = next(p for p in (self.hq / "sub-requests").glob("subreq-*.json")
                       if not p.name.endswith(".failed.json"))
        self.assertEqual("sess-a", json.loads(request.read_text())["parentSessionId"])

    def test_system_wait_stalls_but_admission_waits_remain_pending(self):
        result = sub.request_sub_run(self.project, "claude", "Fix the cart slice.", wait_seconds=0)
        req_id = result["reqId"]
        folder = self.hq / "sub-requests"
        for reason, state in (("madang_pending", "stalled"), ("madang_receipt_write_failed", "stalled"),
                              ("slots_full", "pending"),
                              ("admission_deferred", "pending"), ("codex_reserve", "pending")):
            with self.subTest(reason=reason), patch.dict(os.environ, {"MORU_HQ_SUB_RUN_STALL_MINUTES": "3"}):
                sub._write_atomic(folder / f"{req_id}.waiting.json",
                                  {"reqId": req_id, "reason": reason, "detail": "Queue detail"})
                expected = {"reqId": req_id, "state": state, "reason": reason, "detail": "Queue detail",
                            "contextUsage": {"originalBytes": 19, "injectedBytes": 19},
                            "usageBudget": {"totalTokens": 25000000, "modelCalls": 500}}
                self.assertEqual(expected, sub.request_status(self.project, req_id))
                native_pending = {**result, "state": "pending"}
                with patch.object(NativeProbe, "request", return_value={"value": native_pending}), \
                     redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(0, sub.main(["--project", str(self.project), "status", "--req-id", req_id]))
                self.assertEqual(expected, {key: value for key, value in json.loads(output.getvalue()).items()
                                            if key in expected})

    def _accepted_fixture(self):
        receipt = self.hq / "sub-requests/r.processed.json"
        sub._write_atomic(receipt, {"reqId": "r", "runId": "one"})
        meta = receipt.lstat()
        stamp = [meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns]
        row = {"reqId": "r", "runId": "one", "state": "accepted"}
        return {"acceptedSchema": 1, "project": str(self.project), "accepted": row,
                "receipt": {"runId": "one", "stamp": stamp}}

    def test_cli_accepted_skips_reparsing_the_dispatch_receipt(self):
        reply = self._accepted_fixture()
        expected = sub.request_status(self.project, "r")
        with (patch.object(NativeProbe, "request", return_value={"value": reply}) as probe,
              patch.object(sub, "request_status", side_effect=AssertionError("unexpected fallback")),
              patch.object(sub, "_read", wraps=sub._read) as reads, redirect_stdout(io.StringIO()) as out):
            self.assertEqual(0, sub.main(["--project", str(self.project), "status", "--req-id", "r"]))
        self.assertEqual(json.dumps(expected) + "\n", out.getvalue())
        probe.assert_called_once()
        self.assertEqual(probe.call_args.args[2]["acceptedSchema"], 1)
        self.assertFalse(any(c.args[0].parent.name == "sub-requests" for c in reads.call_args_list))

    def test_cli_accepted_preserves_status_failure_and_archive_precedence(self):
        for relative, value, state in (
            ("sub-requests/r.processed.json", {"runId": "two"}, "accepted"),
            ("sub-requests/r.failed.json", {"error": "unavailable"}, "refused"),
            ("runs/one/status.json", {"runId": "one", "state": "running"}, "running"),
        ):
            reply = self._accepted_fixture()
            sub._write_atomic(self.hq / relative, value)
            with patch.object(NativeProbe, "request", return_value={"value": reply}):
                result, observation = sub._cli_request_status(self.project, "r")
            self.assertIsNone(observation)
            self.assertEqual(result, sub.request_status(self.project, "r"))
            self.assertEqual(result["state"], state)
            (self.hq / relative).unlink()
        reply = self._accepted_fixture()

        def publish_archive(*args):
            sub._write_atomic(self.hq / "archive/index.json", {})
            return {"value": reply}

        with (patch.object(NativeProbe, "request", side_effect=publish_archive),
              patch.object(sub, "request_status", return_value={"state": "archived"})):
            self.assertEqual(sub._cli_request_status(self.project, "r"), ({"state": "archived"}, None))

    def test_cli_accepted_declines_unbound_or_legacy_replies(self):
        reply = self._accepted_fixture()
        row, receipt = reply["accepted"], reply["receipt"]
        bad = [row, dict(reply, acceptedSchema=True), dict(reply, project="/other"),
               dict(reply, receipt={}), dict(reply, receipt=dict(receipt, stamp=[0] * 5)),
               dict(reply, receipt=dict(receipt, stamp=[False] * 5)), dict(reply, runId="other")]
        for changes in ({"reqId": "s"}, {"runId": "two"}, {"state": "done"}, {"runId": True},
                        {"runId": "../one"}, {"summary": "private"}):
            bad.append(dict(reply, accepted=dict(row, **changes)))
        for candidate in bad:
            with (self.subTest(candidate=candidate),
                  patch.object(NativeProbe, "request", return_value={"value": candidate}),
                  patch.object(sub, "request_status", wraps=sub.request_status) as fallback):
                self.assertEqual(sub._cli_request_status(self.project, "r"), (row, None))
                fallback.assert_called_once()
        failed = self.hq / "sub-requests/r.failed.json"
        failed.symlink_to("absent")
        with (patch.object(NativeProbe, "request", return_value={"value": reply}),
              patch.object(sub, "request_status", wraps=sub.request_status) as fallback):
            self.assertEqual(sub._cli_request_status(self.project, "r"), (row, None))
            fallback.assert_called_once()

    def test_cli_explicit_wait_skips_python_json_and_rechecks_claim_and_receipts(self):
        args = ["--project", str(self.project), "status", "--req-id", "r"]
        folder = self.hq / "sub-requests"
        folder.mkdir(parents=True)
        for reason, state in (("madang_receipt_write_failed", "stalled"), ("💬" * 120, "pending")):
            row = {"reqId": "r", "state": state, "contextUsage": {}, "usageBudget": {"modelCalls": 2},
                   "reason": reason, "detail": "한" * 500}
            reply = {"value": {"waitSchema": 1, "project": str(self.project), "wait": row}}
            with patch.object(NativeProbe, "request", return_value=reply) as probe, \
                    patch.object(sub, "_read", side_effect=AssertionError("duplicate Python JSON read")), \
                    redirect_stdout(io.StringIO()) as out:
                self.assertEqual(0, sub.main(args))
                self.assertEqual(row, json.loads(out.getvalue()))
                probe.assert_called_once()

        for suffix, record, state in ((".r.claim", {}, "claimed"), ("r.failed.json", {"error": "limit"}, "refused"),
                                      ("r.processed.json", {"runId": "new"}, "accepted")):
            path = folder / suffix
            sub._write_atomic(path, record)
            with patch.object(NativeProbe, "request", return_value=reply), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(0, sub.main(args))
                self.assertEqual(state, json.loads(out.getvalue())["state"])
            path.unlink()
        sub._write_atomic(self.hq / "archive/index.json", {})
        with patch.object(NativeProbe, "request", side_effect=AssertionError("archive must use Python")), \
                patch.object(sub, "request_status", return_value={"state": "archived"}) as fallback, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(0, sub.main(args))
            fallback.assert_called_once_with(self.project, "r")

    def test_cli_explicit_wait_declines_unbound_or_malformed_rows_and_preserves_heartbeat(self):
        args = ["--project", str(self.project), "status", "--req-id", "r"]
        self.write_json("sub-requests/r.json", {"reqId": "r", "requestedAt": "2000-01-01T00:00:00Z"})
        row = {"reqId": "r", "state": "pending", "reason": "slots_full"}
        reply = {"waitSchema": 1, "project": str(self.project), "wait": row}
        bad = [dict(reply, waitSchema=v) for v in (True, 1.0, 2)]
        bad.extend([dict(reply, project="/other"), dict(reply, runId="stale"), row, {"wait": row},
                    {"reqId": "r", "state": "pending"}])
        for change in ({"reqId": "other"}, {"state": "stalled"}, {"reason": "madang_pending"}, {"state": "done"},
                       {"detail": None}, {"reason": ""}, {"reason": "💬" * 121}, {"detail": "한" * 501},
                       {"contextUsage": False}, {"usageBudget": 5}, {"runId": "stale"}):
            bad.append(dict(reply, wait=dict(row, **change)))
        env = {"MORU_CONTROL_HOME": str(self.project / "empty"), "MORU_HQ_SUB_RUN_STALL_MINUTES": "3"}
        with patch.dict(os.environ, env):
            expected = sub.request_status(self.project, "r")
            self.assertEqual("dispatcher_unresponsive", expected["reason"])
            for value in bad:
                with self.subTest(value=value), patch.object(NativeProbe, "request", return_value={"value": value}), \
                        redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(0, sub.main(args))
                    self.assertEqual(expected, json.loads(output.getvalue()))

    def _queue_fixture(self):
        request = {"reqId": "r", "requestedAt": "2026-12-20T01:00:00Z",
                   "contextUsage": {"originalBytes": 9, "injectedBytes": 9},
                   "usageBudget": {"totalTokens": 500000, "modelCalls": 3}}
        path = self.hq / "sub-requests/r.json"
        sub._write_atomic(path, dict(request, schema=1, requestingProject=str(self.project), prompt="not shown"))
        meta = path.lstat()
        return {"queueSchema": 1, "project": str(self.project), "queue": request,
                "stamp": [meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns]}

    def test_cli_queue_uses_live_heartbeat_without_reopening_request(self):
        reply = self._queue_fixture()
        heartbeat = self.project / "control/hq-dispatch.heartbeat.json"
        args = ["--project", str(self.project), "status", "--req-id", "r"]
        now = sub.datetime.fromisoformat("2026-12-20T01:04:00+00:00")
        with (patch.object(sub, "datetime", wraps=sub.datetime) as clock,
              patch.dict(os.environ, {"MORU_CONTROL_HOME": str(heartbeat.parent)})):
            clock.now.return_value = now
            for at, limit, state in ((None, "5", "queued"), (None, "bad", "stalled"),
                                     ("2026-12-20T01:03:59Z", "3", "queued"),
                                     ("2026-12-20T01:01:00Z", "3", "stalled")):
                os.environ["MORU_HQ_SUB_RUN_STALL_MINUTES"] = limit
                if at is not None:
                    sub._write_atomic(heartbeat, {"at": at})
                expected = sub.request_status(self.project, "r")
                self.assertEqual(expected["state"], state)
                with (self.subTest(at=at, limit=limit), redirect_stdout(io.StringIO()) as out,
                      patch.object(NativeProbe, "request", return_value={"value": reply}) as probe,
                      patch.object(sub, "_read", wraps=sub._read) as reads):
                    self.assertEqual(0, sub.main(args))
                    self.assertEqual(json.dumps(expected, ensure_ascii=False) + "\n", out.getvalue())
                    probe.assert_called_once()
                    self.assertEqual(probe.call_args.args[2]["queueSchema"], 1)
                    reads.assert_called_once_with(heartbeat)

    def test_cli_queue_defers_to_new_dispatch_markers_and_request_replacement(self):
        reply = self._queue_fixture()
        folder = self.hq / "sub-requests"
        with (patch.object(NativeProbe, "request", return_value={"value": reply}),
              patch.dict(os.environ, {"MORU_CONTROL_HOME": str(self.project / "empty")})):
            for name, record, state in ((".r.claim", {}, "claimed"), ("r.failed.json", {"error": "no"}, "refused"),
                                        ("r.processed.json", {"runId": "one"}, "accepted"),
                                        ("r.waiting.json", {"reqId": "r", "reason": "slots_full"}, "pending")):
                with self.subTest(name=name):
                    sub._write_atomic(folder / name, record)
                    row, snapshot = sub._cli_request_status(self.project, "r")
                    self.assertEqual(row["state"], state)
                    self.assertIsNone(snapshot)
                    (folder / name).unlink()
            sub._write_atomic(folder / "r.json", {"reqId": "r", "contextUsage": {"new": True}})
            row, _ = sub._cli_request_status(self.project, "r")
            self.assertEqual(row["contextUsage"], {"new": True})

    def test_cli_queue_rejects_bad_projection_links_and_late_archive(self):
        reply = self._queue_fixture()
        bad = [dict(reply, queueSchema=True), dict(reply, project="other"), dict(reply, stamp=[0] * 5),
               dict(reply, stamp=[False, *reply["stamp"][1:]]), dict(reply, extra=1)]
        for change in ({"reqId": "wrong"}, {"state": "done"}, {"requestedAt": "bad"},
                       {"contextUsage": None}, {"usageBudget": {"modelCalls": True, "totalTokens": 10}}):
            bad.append(dict(reply, queue=dict(reply["queue"], **change)))
        with patch.object(sub, "request_status", return_value={"state": "fallback"}) as fallback:
            for value in bad:
                with self.subTest(value=value), patch.object(NativeProbe, "request", return_value={"value": value}):
                    self.assertEqual(({"state": "fallback"}, None), sub._cli_request_status(self.project, "r"))
            waiting = self.hq / "sub-requests/r.waiting.json"
            waiting.symlink_to("missing")
            with patch.object(NativeProbe, "request", return_value={"value": reply}):
                self.assertEqual(({"state": "fallback"}, None), sub._cli_request_status(self.project, "r"))
            waiting.unlink()

            def publish(*_):
                sub._write_atomic(self.hq / "archive/index.json", {})
                return {"value": reply}

            with patch.object(NativeProbe, "request", side_effect=publish):
                self.assertEqual(({"state": "fallback"}, None), sub._cli_request_status(self.project, "r"))
            self.assertEqual(fallback.call_count, len(bad) + 2)

    def test_new_unanswered_requests_report_dispatcher_health(self):
        home = self.project / "control"
        with patch.dict(os.environ, {"MORU_CONTROL_HOME": str(home), "MORU_HQ_SUB_RUN_STALL_MINUTES": "3"}):
            result = sub.request_sub_run(self.project, "claude", "Fix the cart slice.", wait_seconds=0)
            self.assertEqual("queued", result["state"])
            # A loaded host can cross a second boundary before the first status read.
            self.assertIn(result["waitingSeconds"], range(0, 60))
            req_id = result["reqId"]
            folder = self.hq / "sub-requests"
            request = folder / f"{req_id}.json"
            sub._write_atomic(request, {**json.loads(request.read_text()), "requestedAt": "2000-01-01T00:00:00Z"})
            self.assertEqual("dispatcher_unresponsive", sub.request_status(self.project, req_id)["reason"])
            sub._write_atomic(home / "hq-dispatch.heartbeat.json",
                              {"pid": os.getpid(), "at": "2000-01-01T00:00:00Z"})
            stalled = sub.request_status(self.project, req_id)
            self.assertEqual(("stalled", "dispatcher_unresponsive"), (stalled["state"], stalled["reason"]))
            sub._write_atomic(home / "hq-dispatch.heartbeat.json", {"pid": os.getpid(), "at": sub._now()})
            with patch.object(NativeProbe, "request", return_value={"value": {"state": "pending"}}), \
                 redirect_stdout(io.StringIO()) as output:
                self.assertEqual(0, sub.main(["--project", str(self.project), "status", "--req-id", req_id]))
            queued = json.loads(output.getvalue())
            self.assertEqual("queued", queued["state"])
            self.assertGreater(queued["waitingSeconds"], 180)
            self.assertEqual("배정기가 앞 작업을 처리 중이에요", queued["detail"])

    def test_bad_input_writes_nothing(self):
        for runtime, brief in (("gpt", "x"), ("claude", "   "), ("claude", "x" * 20001)):
            with self.subTest(runtime=runtime), self.assertRaises(ValueError):
                sub.request_sub_run(self.project, runtime, brief, environ={}, wait_seconds=0)
        self.assertFalse((self.hq / "sub-requests").exists())

    def test_status_and_stop_use_the_run_files(self):
        run = self.hq / "runs" / "hqrun-2"
        run.mkdir(parents=True)
        (run / "status.json").write_text(json.dumps({"runId": "hqrun-2", "state": "running", "origin": "lead_sub",
                                                     "permissionBypass": True, "lastStep": "Edit a.py",
                                                     "parentSessionId": "leader"}))
        self.assertEqual("running", sub.run_status(self.project, "hqrun-2")["state"])
        self.assertTrue(sub.run_status(self.project, "hqrun-2")["permissionBypass"])
        with patch.dict(os.environ, {"MORU_SESSION_ID": "different-leader"}), self.assertRaises(ValueError):
            sub.stop_run(self.project, "hqrun-2")
        self.assertFalse((run / "control.json").exists())
        with patch.dict(os.environ, {"MORU_SESSION_ID": "leader"}):
            sub.stop_run(self.project, "hqrun-2")
        self.assertEqual("stop", json.loads((run / "control.json").read_text())["action"])
        with self.assertRaises(ValueError):
            sub.stop_run(self.project, "../hqrun-2")
        with self.assertRaises(ValueError):
            sub.stop_run(self.project, "hqrun-missing")

    def test_a_session_sees_only_the_requests_handed_to_it(self):
        inbox = self.hq / "lead-inbox"
        inbox.mkdir(parents=True)
        for item, session in (("leadreq-a", "1E52991C-AAAA-4BBB-8CCC-000000000001"),
                              ("leadreq-b", "95874CBF-AAAA-4BBB-8CCC-000000000002"), ("leadreq-c", None)):
            (inbox / f"{item}.json").write_text(json.dumps({"id": item, "title": item, "request": "do it"}))
            meta = {"via": "hq-owner"} | ({"sessionId": session} if session else {})
            (inbox / f".{item}.hq.json").write_text(json.dumps(meta))
        mine = sub.open_inbox(self.project, session="1E52991C-AAAA-4BBB-8CCC-000000000001")
        self.assertEqual(["leadreq-a", "leadreq-c"], [i["id"] for i in mine])
        self.assertEqual(["leadreq-a", "leadreq-b", "leadreq-c"], [i["id"] for i in sub.open_inbox(self.project)])

    def test_inbox_lists_open_items_and_done_hides_them(self):
        inbox = self.hq / "lead-inbox"
        inbox.mkdir(parents=True)
        for item in ("leadreq-a", "leadreq-b"):
            (inbox / f"{item}.json").write_text(json.dumps({"id": item, "title": item, "request": "do it"}))
        (inbox / "leadreq-b.done.json").write_text("{}")
        self.assertEqual(["leadreq-a"], [i["id"] for i in sub.open_inbox(self.project)])
        sub.mark_inbox_done(self.project, "leadreq-a", direct="한 줄 확인이라 직접")
        self.assertEqual([], sub.open_inbox(self.project))
        with self.assertRaises(ValueError):
            sub.mark_inbox_done(self.project, "leadreq-zzz")

    def test_intake_records_a_direct_request_that_can_be_delegated_and_closed(self):
        out = io.StringIO()
        with patch("sys.stdin", io.StringIO("키플로우 웹 이메일 암호화를 GCM으로\n자세한 조건은 아래")), \
                redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = sub.main(["--project", str(self.project), "intake", "--request-file", "-"])
        self.assertEqual(0, code)
        taken = json.loads(out.getvalue())
        self.assertEqual(("키플로우 웹 이메일 암호화를 GCM으로", "direct"), (taken["title"], taken["source"]))
        inbox = self.hq / "lead-inbox"
        item = json.loads((inbox / f"{taken['id']}.json").read_text(encoding="utf-8"))
        self.assertTrue(item["request"].endswith("자세한 조건은 아래"))
        # No HQ bookkeeping: Moru Control relays only items with `.hq.json` to the CEO Room.
        self.assertFalse((inbox / f".{taken['id']}.hq.json").exists())
        self.assertEqual([taken["id"]], [i["id"] for i in sub.open_inbox(self.project)])
        # The id works wherever --for is needed, e.g. a delegation request.
        import agent_lead_delegate as delegate
        pending = delegate.delegate_project(self.project, taken["id"], "keyflow", "작업", wait_seconds=0)
        self.assertEqual("pending", pending["state"])
        with self.assertRaises(ValueError):
            sub.intake(self.project, "   ")
        self.assertEqual(80, len(sub.intake(self.project, "가" * 200)["title"]))

    def test_usage_pause_blocks_inbox_completion_while_continuation_is_pending(self):
        status = {"runId": "hqrun-4", "state": "paused", "usagePause": True}
        runs = {"hqrun-4": (["hqrun-4"], status)}
        self.assertEqual(["hqrun-4 (paused)"], sub._unfinished_runs(self.project, runs, set()))
        self.assertIn("same session", sub._run_summary(["hqrun-4"], status)["waitingFor"])
        status.update(state="stopped", usagePause="leader")
        self.assertIn("leader", sub._run_summary(["hqrun-4"], status)["waitingFor"])

    def snapshot_reply(self, chain, summary):
        observed = []
        for key in chain:
            meta = (self.hq / "runs" / key / "status.json").lstat()
            observed.append([key, [meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns]])
        return {"statusSchema": 1, "project": str(self.project), "observed": observed, "summary": summary}

    def _wait_fixture(self):
        chain = ["first", "middle", "tail"]
        for key, following in zip(chain, chain[1:]):
            self.write_json(f"runs/{key}/status.json", {"runId": key, "continuedBy": following})
        tail = {"runId": "tail", "state": "running", "usage": {"calls": 1},
                "heartbeat": 1.25, "checkoutRetirement": {"state": "kept"}}
        self.write_json("runs/tail/status.json", tail)
        summary = {**sub._run_summary(chain, tail), "checkoutRetirement": tail["checkoutRetirement"]}
        return self.snapshot_reply(chain, summary)

    def _poll_chain(self, reply, *, timeout=12.25, update=None, probe_seconds=0):
        clock = 0.0

        def advance(seconds):
            nonlocal clock
            self.assertTrue(0 < seconds <= 1)
            clock += seconds
            if update:
                update(clock)

        def probe(*args, **kwargs):
            nonlocal clock
            clock += probe_seconds
            return reply

        with (patch.object(sub.time, "monotonic", side_effect=lambda: clock),
              patch.object(sub.time, "sleep", side_effect=advance),
              patch.object(sub, "_native_read", side_effect=probe) as native,
              patch.object(sub, "_read", wraps=sub._read) as reads):
            result = sub.wait_run(self.project, "first", timeout=timeout)
        self.assertLessEqual(native.call_count, 1)
        return result, clock, reads.call_count, native

    def test_run_wait_skips_intermediate_reads_and_refreshes_at_deadline(self):
        reply = self._wait_fixture()
        result, elapsed, reads, probe = self._poll_chain(reply, probe_seconds=0.25)
        probe.assert_called_once_with(self.project, "hq-sub-run-status", dict,
                                      kind="run", key="first", statusSchema=1)
        self.assertEqual(12.25, elapsed)
        self.assertEqual(6, reads)  # First and final authoritative reads of all three links.
        self.assertEqual({**sub.run_status(self.project, "first"), "timedOut": True}, result)
        self.assertNotIn("checkoutRetirement", result)

    def test_run_wait_invalidates_any_link_and_does_not_reprobe(self):
        for changed in ("first", "middle", "tail"):
            with self.subTest(changed=changed):
                reply = self._wait_fixture()

                def change(tick):
                    if tick == 5:
                        sub._write_atomic(self.hq / f"runs/{changed}/status.json",
                                          {"runId": changed, "state": "done", "summary": "new"})

                result, elapsed, reads, probe = self._poll_chain(reply, update=change)
                self.assertEqual((changed, "done", "new"), (result["runId"], result["state"], result["summary"]))
                self.assertEqual(5, elapsed)
                self.assertEqual(4 + ["first", "middle", "tail"].index(changed), reads)
                probe.assert_called_once()

    def test_run_wait_rejects_partial_malformed_stale_and_terminal_hints(self):
        reply = self._wait_fixture()
        first, middle, tail = reply["observed"]
        for hint in (None, {}, reply["summary"], dict(reply, observed=[first, tail]),
                     dict(reply, observed=[first, middle, ["tail", [0] * 5]]),
                     dict(reply, summary={**reply["summary"], "state": "done"})):
            with self.subTest(hint=hint):
                result, elapsed, reads, probe = self._poll_chain(hint)
                self.assertEqual(("running", True), (result["state"], result["timedOut"]))
                self.assertEqual((12.25, 42), (elapsed, reads))
                probe.assert_called_once()

    def test_run_wait_keeps_direct_short_cycle_archive_and_missing_status_behavior(self):
        reply = self._wait_fixture()
        self._poll_chain(reply, timeout=2)[3].assert_not_called()
        self.write_json("runs/tail/status.json", {"runId": "tail", "state": "running", "continuedBy": "first"})
        self._poll_chain(reply)[3].assert_not_called()
        reply = self._wait_fixture()

        def archive(tick):
            if tick == 1:
                self.write_json("archive/index.json", {})

        result, _, reads, probe = self._poll_chain(reply, update=archive)
        self.assertTrue(result["timedOut"])
        self.assertEqual(42, reads)
        probe.assert_called_once()
        self._poll_chain(reply)[3].assert_not_called()
        (self.hq / "archive/index.json").unlink()

        def missing(tick):
            if tick == 2:
                (self.hq / "runs/tail/status.json").unlink()

        result, _, _, probe = self._poll_chain(reply, update=missing)
        self.assertEqual({"runId": "tail", "state": "accepted", "timedOut": True}, result)
        probe.assert_called_once()

    def request_snapshot_reply(self, chain, summary):
        receipt = self._accepted_fixture()["receipt"]
        return {"requestSchema": 1, "receipt": dict(receipt, reqId="r"),
                "snapshot": self.snapshot_reply(chain, summary)}

    def test_request_snapshot_skips_reparsing_status_and_keeps_annotations(self):
        self.write_json("runs/one/status.json", {"runId": "one", "continuedBy": "tail"})
        record = {"runId": "tail", "state": "paused", "usagePause": True, "usage": {"tokens": 4},
                  "checkoutRetirement": {"state": "kept"}, "private": "x" * 120000}
        self.write_json("runs/tail/status.json", record)
        chain = ["one", "tail"]
        summary = {**sub._run_summary(chain, record), "checkoutRetirement": record["checkoutRetirement"]}
        reply = self.request_snapshot_reply(chain, summary)
        with (patch.object(NativeProbe, "request", return_value={"value": reply}) as probe,
              patch.object(sub, "_read", side_effect=AssertionError("redundant Python read")),
              patch.object(sub, "_checkout_keep_reason", return_value="unmerged") as kept,
              redirect_stdout(io.StringIO()) as out):
            self.assertEqual(0, sub.main(["--project", str(self.project), "status", "--req-id", "r"]))
        probe.assert_called_once()
        self.assertEqual(1, probe.call_args.args[2]["requestSchema"])
        kept.assert_called_once_with(self.project, "tail")
        self.assertEqual(json.dumps(dict(summary, kept="unmerged")) + "\n", out.getvalue())
        self.assertNotIn("kept", reply["snapshot"]["summary"])

    def test_request_snapshot_rejects_stale_unbound_and_legacy_replies(self):
        record = {"runId": "one", "state": "running"}
        self.write_json("runs/one/status.json", record)
        summary = sub._run_summary(["one"], record)
        reply = self.request_snapshot_reply(["one"], summary)
        receipt, snapshot = reply["receipt"], reply["snapshot"]

        def fallback(candidate):
            expected = sub.request_status(self.project, "r")
            with (patch.object(NativeProbe, "request", return_value={"value": candidate}),
                  patch.object(sub, "request_status", wraps=sub.request_status) as read):
                self.assertEqual(sub._cli_request_status(self.project, "r"), (expected, None))
                read.assert_called_once_with(self.project, "r")

        for bad in (
            summary, {"runId": "foreign", "state": "done", "private": "hidden"},
            dict(reply, requestSchema=True), dict(reply, requestSchema=2), dict(reply, receipt=None),
            dict(reply, snapshot=None), dict(reply, snapshot=dict(snapshot, project="/other")),
            dict(reply, snapshot=dict(snapshot, summary=dict(summary, private="hidden"))),
            *(dict(reply, receipt=dict(receipt, **change)) for change in (
                {"reqId": "other"}, {"runId": "other"}, {"stamp": [True] * 5}, {"stamp": [0] * 5},
            )),
        ):
            with self.subTest(reply=bad):
                fallback(bad)
        sub._write_atomic(self.hq / "runs/one/status.json", dict(record, state="paused"))
        fallback(reply)
        reply = self.request_snapshot_reply(["one"], summary)
        sub._write_atomic(self.hq / "sub-requests/r.processed.json", {"runId": "two"})
        fallback(reply)

    def test_request_snapshot_rechecks_dispatch_and_continuations_after_flush(self):
        args = ["--project", str(self.project), "status", "--req-id", "r"]
        first = self.hq / "runs/one/status.json"
        path = self.hq / "runs/tail/status.json"
        marker = path.with_name("result-read.json")
        record = {"runId": "tail", "state": "done", "summary": "완료", "parentSessionId": "LEAD"}
        chain = ["one", "tail"]
        targets = (self.hq / "sub-requests/r.processed.json", first, path)
        read = sub._read
        for changed, late in [(target, late) for target in targets for late in (False, True)] + [(None, False)]:
            sub._write_atomic(first, {"runId": "one", "continuedBy": "tail"})
            sub._write_atomic(path, record)
            reply = self.request_snapshot_reply(chain, sub._run_summary(chain, record))

            def flush():
                self.assertFalse(marker.exists())
                if changed and not late:
                    sub._write_atomic(changed, {"runId": "other"})

            def read_status(filename):
                value = read(filename)
                if late and filename == path:
                    sub._write_atomic(changed, {"runId": "other"})
                return value

            with (self.subTest(changed=changed, late=late), patch.dict(os.environ, {"MORU_SESSION_ID": "LEAD"}),
                  patch.object(sub, "_read", side_effect=read_status),
                  patch.object(NativeProbe, "request", return_value={"value": reply}),
                  redirect_stdout(io.StringIO()) as out, patch.object(out, "flush", side_effect=flush)):
                self.assertEqual(0, sub.main(args))
                self.assertEqual(changed is None, marker.exists())
                self.assertEqual("tail", json.loads(out.getvalue())["runId"])

    def test_status_snapshot_skips_python_status_reads_until_a_link_moves(self):
        chain = ["first", "tail"]
        first = self.hq / "runs/first/status.json"
        tail = self.hq / "runs/tail/status.json"
        sub._write_atomic(first, {"runId": "first", "continuedBy": "tail"})
        record = {"runId": "tail", "state": "paused", "usagePause": True, "usage": {"tokens": 4},
                  "checkoutRetirement": {"state": "kept"}, "private": "x" * 120000}
        sub._write_atomic(tail, record)
        expected = {**sub._run_summary(chain, record), "checkoutRetirement": record["checkoutRetirement"]}
        reply = self.snapshot_reply(chain, expected)

        def status():
            with redirect_stdout(io.StringIO()) as output, \
                    patch.object(NativeProbe, "request", return_value={"value": reply}):
                self.assertEqual(0, sub.main(["--project", str(self.project), "status", "--run-id", "first"]))
            return output.getvalue()

        with patch.object(sub, "_read", side_effect=AssertionError("redundant Python read")):
            self.assertEqual(json.dumps(expected, ensure_ascii=False) + "\n", status())
        sub._write_atomic(tail, dict(record, state="running"))
        self.assertEqual("running", json.loads(status())["state"])
        reply = self.snapshot_reply(chain, expected)
        sub._write_atomic(first, {"runId": "first", "state": "running"})
        self.assertEqual("first", json.loads(status())["runId"])

    def test_status_snapshot_rejects_foreign_incomplete_and_malformed_replies(self):
        record = {"runId": "r", "state": "running"}
        sub._write_atomic(self.hq / "runs/r/status.json", record)
        summary = sub._run_summary(["r"], record)
        reply = self.snapshot_reply(["r"], summary)
        observed = reply["observed"]
        for bad in (
            {"runId": 5, "state": "done"}, {"runId": "other", "state": "done"},
            {"runId": "r", "state": []}, {"runId": "r", "state": "done", "firstRunId": "wrong"},
            {"runId": "r", "state": "running", "prompt": "private"},
            dict(reply, statusSchema=True), dict(reply, project=str(self.project.parent)),
            dict(reply, summary={"runId": "r"}), dict(reply, observed=[]), dict(reply, observed=observed * 2),
            dict(reply, observed=[["../r", observed[0][1]]]), dict(reply, observed=[["r", [True] * 5]]),
            *(dict(reply, summary={**summary, **change}) for change in (
                {"runId": "other"}, {"firstRunId": "extra"}, {"checkoutRetirement": False}, {"private": "text"},
            )),
        ):
            with self.subTest(bad=bad), patch.object(NativeProbe, "request", return_value={"value": bad}):
                self.assertEqual((summary, False), sub._cli_run_status(self.project, "r"))
        sub._write_atomic(self.hq / "archive/index.json", {})
        self.assertIsNone(sub._checked_run_snapshot(self.project, "r", reply))

    def test_status_malformed_id_does_not_acknowledge_another_run(self):
        terminal = {"runId": "other", "state": "done", "summary": "output", "parentSessionId": "LEAD"}
        sub._write_atomic(self.hq / "runs/other/status.json", terminal)
        sub._write_atomic(self.hq / "runs/r/status.json", {"runId": 5, "state": "running"})
        with redirect_stdout(io.StringIO()) as output, patch.dict(os.environ, {"MORU_SESSION_ID": "LEAD"}), \
                patch.object(NativeProbe, "request", return_value={"value": terminal}):
            self.assertEqual(0, sub.main(["--project", str(self.project), "status", "--run-id", "r"]))
        self.assertEqual(5, json.loads(output.getvalue())["runId"])
        self.assertFalse((self.hq / "runs/other/result-read.json").exists())

    def test_legacy_status_probe_restores_usage_pause_without_mixing_newer_state(self):
        path = self.hq / "runs/tail/status.json"
        path.parent.mkdir(parents=True)
        for state, pause in (("paused", True), ("stopped", "leader"), ("permission_needed", "leader")):
            record = {"runId": "tail", "state": state, "usagePause": pause, "usage": {"tokens": 23},
                      "usageSummary": "요약", "budget": None, "usageBudget": {"modelCalls": 2},
                      "contextUsage": {}, "budgetState": "exceeded"}
            expected = sub._run_summary(["first", "tail"], record)
            legacy = sub._run_summary(["first", "tail"], {"runId": "tail", "state": state})
            for current in (record, {**record, "state": "running"}, {**record, "runId": "another"}):
                path.write_text(json.dumps(current))
                with patch.object(NativeProbe, "request", return_value={"value": dict(legacy)}), \
                        redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(0, sub.main(["--project", str(self.project), "status", "--run-id", "first"]))
                target = expected if current == record else legacy
                self.assertEqual(json.dumps(target, ensure_ascii=False) + "\n", out.getvalue())

    def test_inbox_done_records_summary_and_state(self):
        inbox = self.hq / "lead-inbox"
        inbox.mkdir(parents=True)
        for item in ("leadreq-a", "leadreq-b", "leadreq-c"):
            (inbox / f"{item}.json").write_text(json.dumps({"id": item, "title": item, "request": "do it"}))
        with self.assertRaisesRegex(ValueError, "recorded"):
            sub.mark_inbox_done(self.project, "leadreq-a", handed_to=("SESS-OTHER",))
        self.write_json("lead-inbox/.leadreq-a.hand-SESS-OTHER.json", {"sessionId": "SESS-OTHER"})
        self.write_json("lead-inbox/.leadreq-a.report-SESS-OTHER.json", {"summary": "verified"})
        sub.mark_inbox_done(self.project, "leadreq-a", summary="  장바구니 수정 완료, 테스트 통과  ",
                            handed_to=("SESS-OTHER",))
        done = json.loads((inbox / "leadreq-a.done.json").read_text(encoding="utf-8"))
        self.assertEqual({"schema", "id", "state", "summary", "doneAt", "delegation"}, set(done))
        self.assertEqual({"runs": [], "sessions": ["SESS-OTHER"]}, done["delegation"])
        self.assertEqual(("leadreq-a", "done", "  장바구니 수정 완료, 테스트 통과  "),
                         (done["id"], done["state"], done["summary"]))
        brief = self.project / "summary.txt"
        brief.write_text("가" * 5000, encoding="utf-8")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = sub.main(["--project", str(self.project), "inbox-done", "--id", "leadreq-b",
                             "--summary-file", str(brief), "--state", "failed"])
        self.assertEqual(0, code)
        done = json.loads((inbox / "leadreq-b.done.json").read_text(encoding="utf-8"))
        self.assertEqual("failed", done["state"])
        self.assertEqual(sub.MAX_SUMMARY_CHARS, len(done["summary"]))
        self.assertTrue(done["summary"].endswith("\u2026"))
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(0, sub.main(["--project", str(self.project), "inbox-done", "--id", "leadreq-c",
                                          "--direct", "  상태만 묻는\n요청  "]))
        done = json.loads((inbox / "leadreq-c.done.json").read_text(encoding="utf-8"))
        self.assertEqual(("done", "", "상태만 묻는 요청"), (done["state"], done["summary"], done["direct"]))
        self.assertEqual([], sub.open_inbox(self.project))
        with self.assertRaises(ValueError):
            sub.mark_inbox_done(self.project, "leadreq-a", state="later")

    def test_a_lead_closes_a_request_as_done_only_after_handing_it_out_or_saying_why_not(self):
        inbox = self.hq / "lead-inbox"
        inbox.mkdir(parents=True)
        rep = "1E52991C-AAAA-4BBB-8CCC-000000000001"
        for item, created in (("leadreq-a", "2026-11-30T01:00:00.000Z"), ("leadreq-b", "2026-11-30T02:00:00.000Z"),
                              ("leadreq-c", "2026-11-30T03:00:00.000Z")):
            (inbox / f"{item}.json").write_text(json.dumps({"id": item, "request": "do it", "createdAt": created}))
            (inbox / f".{item}.hq.json").write_text(json.dumps({"via": "hq-owner", "sessionId": rep}))
        with self.assertRaisesRegex(ValueError, "not handed out"):
            sub.mark_inbox_done(self.project, "leadreq-a", summary="직접 다 했어요")
        self.assertFalse((inbox / "leadreq-a.done.json").exists())
        with self.assertRaisesRegex(ValueError, "another open session"):
            sub.mark_inbox_done(self.project, "leadreq-a", handed_to=(rep,))
        # A shared lead session and a later timestamp cannot prove ticket ownership.
        folder = self.hq / "sub-requests"
        folder.mkdir(parents=True)
        # Moru Control leaves only `.processed.json` (the request plus its run id) once it took the request.
        (folder / "subreq-1.processed.json").write_text(json.dumps(
            {"inboxId": "leadreq-a", "requestedAt": "2026-11-29T00:00:00Z", "runId": "hqrun-1"}))
        (folder / "subreq-2.json").write_text(json.dumps({"parentSessionId": rep, "requestedAt": "2026-11-30T02:30:00Z"}))
        (folder / "subreq-3.json").write_text(json.dumps({"parentSessionId": rep, "requestedAt": "2026-11-30T02:40:00Z"}))
        (folder / "subreq-3.failed.json").write_text(json.dumps({"error": "cap"}))
        self.write_json("runs/hqrun-1/status.json", {"runId": "hqrun-1", "state": "done"})
        sub.mark_inbox_done(self.project, "leadreq-a")
        self.assertEqual({"runs": ["hqrun-1"], "sessions": []},
                         json.loads((inbox / "leadreq-a.done.json").read_text())["delegation"])
        with self.assertRaisesRegex(ValueError, "not handed out"):
            sub.mark_inbox_done(self.project, "leadreq-b", accept_unfinished="결과는 따로 받아요")
        # A sub run from before the request, or one Moru Control refused, is not this request's.
        with self.assertRaisesRegex(ValueError, "not handed out"):
            sub.mark_inbox_done(self.project, "leadreq-c")
        sub.mark_inbox_done(self.project, "leadreq-c", state="failed", summary="막혔어요")
        self.assertNotIn("delegation", json.loads((inbox / "leadreq-c.done.json").read_text()))

    def git(self, cwd, *args):
        import subprocess
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout

    def finished_worktree_run(self, run_id="hqrun-9", state="done", branch="hq/subreq-9", *, ticket_policy=False):
        self.git(self.project, "init", "-q", "-b", "main")
        (self.project / ".git/info/exclude").write_text(".moru/\n")
        self.git(self.project, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "init")
        (self.project / "README.md").write_text("# demo\n")
        self.git(self.project, "add", "README.md")
        if ticket_policy:
            policy = self.project / ".agents/shared/worktree-policy.json"
            policy.parent.mkdir(parents=True)
            policy.write_text(json.dumps({"schema_version": 1, "require_ticketed_product_branch": True,
                                          "ticket_key_pattern": r"(?:LAB|DEMO)_[0-9]+"}))
            self.git(self.project, "add", ".agents")
        self.git(self.project, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-q", "-m", "readme")
        work = self.project / ".moru" / "worktrees" / "hq-subreq-9"
        self.git(self.project, "worktree", "add", "-q", "-b", branch, str(work), "HEAD")
        (work / "README.md").write_text("# demo\n\n## 사용법\n")
        (work / "hello.sh").write_text("echo hello\n")
        (work / ".moru" / "runs").mkdir(parents=True)
        (work / ".moru" / "runs" / "x.json").write_text("{}")
        (self.hq / "runs" / run_id).mkdir(parents=True)
        (self.hq / "runs" / run_id / "status.json").write_text(json.dumps({"runId": run_id, "state": state}))
        (self.hq / "sub-requests").mkdir(parents=True)
        (self.hq / "sub-requests" / "subreq-9.processed.json").write_text(json.dumps(
            {"runId": run_id, "workDir": str(work), "branch": branch,
             **({"reqId": "subreq-9"} if ticket_policy else {})}))
        return work

    def test_leader_checkout_commands_reject_member_receipt_before_git(self):
        work = self.finished_worktree_run()
        (self.hq / "owner.json").write_text(json.dumps(
            {"schema": 1, "kind": "leader", "state": "running", "sessionId": "fixture-leader"}))
        path = self.hq / "sub-requests" / "subreq-9.processed.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), targetRepo=str(self.project.parent))))
        with patch.dict(os.environ, MORU_SESSION_ID="fixture-leader"), patch.object(
                sub, "_git", side_effect=AssertionError("foreign git operation")):
            with self.assertRaisesRegex(ValueError, "outside the leader project"):
                sub.land_run(self.project, "hqrun-9")
            result = sub.retire_finished_checkout(self.project, "hqrun-9")
            self.assertIn("outside the leader project", result["kept"])
            self.assertIn("HQ dispatcher", result["kept"])
        self.assertTrue(work.is_dir())
        for action in ("land", "retire"):
            self.assertEqual("hqrun-9", sub._build_parser().parse_args([action, "--run", "hqrun-9"]).run_id)

    def test_land_matches_owner_branch_to_request_and_registered_checkout(self):
        work = self.finished_worktree_run()
        (self.project / ".git/info/exclude").write_text(".moru/\n")
        path = self.hq / "sub-requests" / "subreq-9.processed.json"
        record = json.loads(path.read_text())
        branch = "dev-user/feat/hq-subreq-9"
        record.update(branch=branch, reqId="subreq-9")
        path.write_text(json.dumps(record))
        with self.assertRaises(ValueError):
            sub.land_run(self.project, "hqrun-9")
        self.git(work, "branch", "-m", branch)
        path.write_text(json.dumps(dict(record, reqId="subreq-other")))
        with self.assertRaises(ValueError):
            sub.land_run(self.project, "hqrun-9")
        self.assertTrue(work.is_dir())
        self.assertFalse((self.project / "hello.sh").exists())
        path.write_text(json.dumps(record))
        result = sub.land_run(self.project, "hqrun-9", remove=False)
        self.assertTrue(result["landed"])
        self.assertTrue((self.project / "hello.sh").is_file())
        self.assertFalse(result["worktreeRemoved"])
        self.git(work, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "worker")
        self.git(self.project, "add", "README.md", "hello.sh")
        self.git(self.project, "merge", "--ff-only", branch)
        registry = work / ".moru/run-registry.json"
        registry.write_text(json.dumps({"runs": [{"state": "running"}]}))
        self.assertFalse(sub.land_run(self.project, "hqrun-9")["worktreeRemoved"])
        registry.write_text(json.dumps({"runs": [{"state": "completed"}]}))
        self.assertTrue(sub.land_run(self.project, "hqrun-9")["worktreeRemoved"])
        self.assertEqual(1, len(list((self.project / ".moru/cleanup-archives").glob("*/runs/x.json"))))
        self.assertFalse(work.exists())
        self.assertFalse(self.git(self.project, "branch", "--list", branch))

    def test_land_brings_a_finished_sub_runs_changes_into_the_project_uncommitted_and_removes_its_worktree(self):
        work = self.finished_worktree_run()
        result = sub.land_run(self.project, "hqrun-9")
        self.assertEqual((True, ["A\thello.sh", "M\tREADME.md"], True),
                         (result["landed"], sorted(result["files"]), result["worktreeRemoved"]))
        self.assertEqual("# demo\n\n## 사용법\n", (self.project / "README.md").read_text())
        self.assertTrue((self.project / "hello.sh").is_file())
        self.assertFalse((self.project / ".moru" / "runs" / "x.json").exists(), "the sub's .moru state stays behind")
        self.assertEqual("readme", self.git(self.project, "log", "-1", "--format=%s").strip(), "nothing is committed")
        self.assertFalse(work.exists())
        self.assertEqual("", self.git(self.project, "branch", "--list", "hq/subreq-9"))

    def test_land_preserves_unmerged_commit_and_reports_successful_transfer(self):
        branch = "tester/feat/hq-subreq-9"
        work = self.finished_worktree_run(branch=branch)
        self.git(work, "add", "hello.sh")
        self.git(work, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "worker")
        result = sub.land_run(self.project, "hqrun-9")
        self.assertTrue(result["landed"])
        self.assertFalse(result["worktreeRemoved"])
        self.assertTrue(work.exists())
        self.assertTrue((self.project / "hello.sh").is_file())

    def retire_setup(self, **kw):
        work = self.finished_worktree_run(**kw)
        (self.project / ".git/info/exclude").write_text(".moru/\n")
        # A run that changed nothing: drop the edits the fixture makes.
        (work / "hello.sh").unlink()
        self.git(work, "checkout", "--", "README.md")
        return work

    def test_transient_branch_refusal_retries_without_reapplying_patch(self):
        work = self.retire_setup(branch="tester/feat/hq-subreq-9")
        original, attempts = sub._git, []

        def refuse_once(root, *args, **kw):
            if args[-3:-1] == ("branch", "-d"):
                attempts.append(args)
                if len(attempts) == 1:
                    raise RuntimeError("branch busy")
            return original(root, *args, **kw)

        with patch.object(sub, "_git", refuse_once):
            self.assertTrue(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.assertFalse(work.exists())
        self.assertEqual(2, len(attempts))

    def test_inbox_records_pending_retirement_without_removing_locked_checkout(self):
        branch = "tester/feat/hq-subreq-9"
        work = self.retire_setup(branch=branch)
        inbox = self.hq / "lead-inbox"
        inbox.mkdir()
        (inbox / "leadreq-a.json").write_text('{"id":"leadreq-a"}')
        request = self.hq / "sub-requests" / "subreq-9.processed.json"
        request.write_text(json.dumps(dict(json.loads(request.read_text()), inboxId="leadreq-a")))
        receipt = inbox / "leadreq-a.done.json"
        self.git(self.project, "worktree", "lock", str(work))
        result = sub.mark_inbox_done(self.project, "leadreq-a", record_only=True)
        self.assertTrue(result["done"])
        self.assertEqual("done", json.loads(receipt.read_text())["state"])
        self.assertEqual("pending retirement", result["checkouts"][0]["retirementState"])
        self.assertTrue(work.is_dir())
        self.assertTrue(self.git(self.project, "branch", "--list", branch))
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.git(self.project, "worktree", "unlock", str(work))
        self.assertTrue(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.assertFalse(work.exists())
        self.assertTrue(receipt.exists())

    def write_json(self, path, data):
        target = self.hq / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data))

    def test_inbox_done_keeps_only_named_unmerged_checkouts_and_records_reason(self):
        branch = "tester/feat/hq-subreq-9"
        work = self.retire_setup(branch=branch)
        (work / "review").write_text("unpublished\n")
        self.git(work, "add", "review")
        self.git(work, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "review")
        tip = self.git(work, "rev-parse", "HEAD")
        merged = work.with_name("hq-subreq-10")
        merged_branch = "tester/feat/hq-subreq-10"
        self.git(self.project, "worktree", "add", "-qb", merged_branch, str(merged), "HEAD")
        self.write_json("lead-inbox/leadreq-1.json", {"id": "leadreq-1"})
        for number, checkout, ref in ((9, work, branch), (10, merged, merged_branch)):
            run = f"hqrun-{number}"
            self.write_json(f"sub-requests/subreq-{number}.processed.json",
                            {"runId": run, "inboxId": "leadreq-1", "workDir": str(checkout), "branch": ref})
            self.write_json(f"runs/{run}/status.json", {"runId": run, "state": "done"})
        receipt = self.hq / "lead-inbox/leadreq-1.done.json"
        with self.assertRaisesRegex(ValueError, "unique RUN_ID:REASON"):
            sub.mark_inbox_done(self.project, "leadreq-1", keep_checkouts=("foreign-run: reason",))
        self.assertFalse(receipt.exists())
        self.assertTrue(merged.is_dir())

        prefix = ["--project", str(self.project)]
        reason = "review posted: preserve proof"
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(0, sub.main(prefix + ["inbox-done", "--id", "leadreq-1",
                                                  "--keep-checkout", "hqrun-9:" + reason,
                                                  "--keep-checkout", "hqrun-10: merged case"]))
        result = json.loads(output.getvalue())
        self.assertEqual("done", result["state"])
        self.assertEqual(result["checkouts"], json.loads(receipt.read_text())["checkouts"])
        rows = {row["runId"]: row for row in result["checkouts"]}
        self.assertEqual(reason, rows["hqrun-9"]["kept"])
        self.assertEqual("pending retirement", rows["hqrun-10"]["retirementState"])
        self.assertFalse(rows["hqrun-10"]["worktreeRemoved"])
        self.assertEqual(tip, self.git(work, "rev-parse", "HEAD"))
        self.assertTrue(merged.exists())
        self.assertTrue(self.git(self.project, "branch", "--list", merged_branch))
        for args in (["status", "--run", "hqrun-9"], ["retire", "--run", "hqrun-9"]):
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(0, sub.main(prefix + args))
            self.assertEqual(reason, json.loads(output.getvalue())["kept"])

    def test_keep_index_only_reads_candidates_and_preserves_continuation_order(self):
        folder = self.hq / "lead-inbox"
        folder.mkdir(parents=True)
        excluded = {}
        names = [f"leadreq-{n:03}.done.json" for n in range(647)]
        for index, name in enumerate(names):
            path = folder / name
            row = {"state": "done", "summary": "private text"}
            if index >= 618:
                row["checkouts"] = [{"runId": "first" if index == 646 else "other",
                                     "keepReason": f"note-{index}"}]
            path.write_text(json.dumps(row))
            if index < 618:
                meta = path.stat()
                excluded[name] = [meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns]
        self.write_json("runs/first/status.json", {"continuedBy": "tail"})
        self.write_json("runs/tail/status.json", {"state": "done"})
        with patch.object(NativeProbe, "request", return_value=None):
            self.assertEqual("note-646", sub._checkout_keep_reason(self.project, "tail"))
        reply = {"value": {"project": str(self.project), "excluded": excluded}}
        with patch.object(NativeProbe, "request", return_value=reply) as probe, \
                patch.object(sub, "_read", wraps=sub._read) as read:
            self.assertEqual("note-646", sub._checkout_keep_reason(self.project, "tail"))
        probe.assert_called_once_with("--completion-probe", "hq-sub-run-keep-exclusions",
                                      {"project": str(self.project), "names": names})
        self.assertEqual(names[618:], [call.args[0].name for call in read.call_args_list
                                       if call.args[0].parent == folder])
        # An earlier matching receipt arriving during the probe must win.
        self.write_json(f"lead-inbox/{names[0]}", {"state": "done", "checkouts": [
            {"runId": "tail", "keepReason": "updated"},
        ]})
        with patch.object(NativeProbe, "request", return_value=reply):
            self.assertEqual("updated", sub._checkout_keep_reason(self.project, "tail"))

    def test_keep_index_malformed_or_foreign_replies_cannot_hide_local_receipts(self):
        paths = [self.hq / "lead-inbox" / f"r{index}.done.json" for index in range(64)]
        path = paths[0]
        path.parent.mkdir(parents=True)
        path.write_text("{}")
        meta = path.stat()
        stamp = [meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns]
        with patch.object(NativeProbe, "request") as probe:
            for rows in (paths[:63], paths * 33):
                self.assertEqual(rows, list(sub._keep_receipts(self.project, rows)))
            probe.assert_not_called()
        for project, stamps in (
            (self.project.parent, {path.name: stamp}), (self.project, []),
            (self.project, {path.name: [*stamp[:2], 2.0, *stamp[3:]]}),
            (self.project, {path.name: stamp[:-1]}), (self.project, {path.name: None}),
        ):
            with patch.object(NativeProbe, "request", return_value={
                "value": {"project": str(project), "excluded": stamps},
            }):
                self.assertEqual(paths, list(sub._keep_receipts(self.project, paths)))

    def test_keep_checkout_does_not_accept_open_run(self):
        self.retire_setup(state="running")
        self.write_json("lead-inbox/leadreq-1.json", {"id": "leadreq-1"})
        path = self.hq / "sub-requests/subreq-9.processed.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "inboxId": "leadreq-1"}))
        with self.assertRaisesRegex(ValueError, "have not delivered yet"):
            sub.mark_inbox_done(self.project, "leadreq-1", keep_checkouts=("hqrun-9: preserve",))

    def test_retire_removes_a_finished_unchanged_worktree_and_its_branch(self):
        branch = "tester/feat/hq-subreq-9"
        work = self.retire_setup(branch=branch)
        result = sub.retire_finished_checkout(self.project, "hqrun-9")
        self.assertTrue(result["worktreeRemoved"], result)
        self.assertFalse(work.exists())
        self.assertEqual("", self.git(self.project, "branch", "--list", branch))
        log = self.project / ".git" / "moru-checkout-retirement.ndjson"
        row = json.loads(log.read_text())
        self.assertEqual(str(work), row["path"])
        self.assertEqual("HQ landed checkout", row["reason"])
        self.assertEqual(os.getpid(), row["pid"])

    def test_retire_settles_ended_hq_run_and_preserves_unique_work(self):
        from agent_continuation_store import write_continuation_packet
        from agent_state_read import evidence_binding_key
        from test_agent_continuation_packet import packet, work as packet_work

        for case in ("empty", "committed", "unique_commit", "dirty", "live", "foreign", "recorded_change"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as folder:
                self.project = Path(folder).resolve()
                self.hq = self.project / ".moru" / "hq"
                branch = "tester/feat/hq-subreq-9"
                work = self.retire_setup(state="failed", branch=branch)
                initial_head = self.git(work, "rev-parse", "HEAD").strip()
                if case in ("committed", "unique_commit"):
                    if case == "unique_commit":
                        (work / "unique.txt").write_text("keep published nowhere\n")
                        self.git(work, "add", "unique.txt")
                    self.git(work, "-c", "user.email=t@e", "-c", "user.name=t",
                             "commit", "-qm", "worker", "--allow-empty")
                    if case == "committed":
                        self.git(self.project, "merge", "--ff-only", branch)
                    initial_head = self.git(work, "rev-parse", "HEAD").strip()
                if case == "dirty":
                    (work / "scratch.txt").write_text("keep\n")
                self.git(self.project, "update-ref", "refs/remotes/origin/main", "HEAD")
                run_id = "0" * 32
                evidence = work / ".moru" / "runs" / run_id / "preflight.json"
                evidence.parent.mkdir()
                evidence.write_text("{}")
                registry = work / ".moru/run-registry.json"
                registry.write_text(json.dumps({"schema_version": 1, "runs": [{
                    "run_id": run_id, "state": "blocked",
                    "hq_run_id": "hqrun-other" if case == "foreign" else "hqrun-9",
                    "request_fingerprint": "a" * 64,
                    "evidence_key": evidence_binding_key(work, evidence),
                    "evidence_name": evidence.name,
                    "owner": {"pid": os.getpid() if case == "live" else 99999999, "start_token": ""},
                }]}))
                continuation = packet(work=packet_work(changed_scope=[], remaining_work=[]))
                continuation["checkpoint"].update(initial_head=initial_head,
                                                   mutation_count=int(case == "recorded_change"))
                write_continuation_packet(work, continuation)

                with redirect_stderr(io.StringIO()):
                    result = sub.retire_finished_checkout(self.project, "hqrun-9")
                if case in ("empty", "committed", "recorded_change"):
                    self.assertTrue(result["worktreeRemoved"], result)
                    self.assertFalse(work.exists())
                    self.assertEqual("", self.git(self.project, "branch", "--list", branch))
                    archive = next((self.project / ".moru/cleanup-archives").iterdir())
                    saved = json.loads((archive / "run-registry.json").read_text())["runs"][0]
                    self.assertEqual("cancelled", saved["state"])
                    self.assertEqual("hq_closeout", saved["settled_reason"])
                    self.assertEqual("failed", saved["hq_terminal_state"])
                    self.assertTrue((archive / "runs" / run_id / "preflight.json").is_file())
                    self.assertEqual("already removed", sub.retire_finished_checkout(self.project, "hqrun-9")["kept"])
                else:
                    self.assertFalse(result["worktreeRemoved"], result)
                    self.assertTrue(self.git(self.project, "branch", "--list", branch))
                    expected = "blocked" if case in ("live", "foreign") else "cancelled"
                    self.assertEqual(expected, json.loads(registry.read_text())["runs"][0]["state"])

    def test_land_after_automatic_retirement_is_a_noop(self):
        work = self.retire_setup(branch="tester/feat/hq-subreq-9")
        result = sub.retire_finished_checkout(self.project, "hqrun-9")
        self.assertTrue(result["worktreeRemoved"])
        self.write_json("runs/hqrun-9/status.json", {
            "runId": "hqrun-9", "state": "done", "checkoutRetirement": result,
        })
        self.assertFalse(work.exists())
        self.assertEqual({"runId": "hqrun-9", "landed": False, "files": [], "worktreeRemoved": True},
                         sub.land_run(self.project, "hqrun-9"))

    def test_retire_handles_the_tracked_moru_gitignore_and_archives_the_rest(self):
        branch = "tester/feat/hq-subreq-9"
        work = self.retire_setup(branch=branch)
        (work / ".moru" / ".gitignore").write_text("*\n!.gitignore\n")
        self.git(work, "add", "-f", ".moru/.gitignore")
        self.git(work, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "track gitignore")
        self.git(self.project, "merge", "--ff-only", branch)
        self.assertTrue(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.assertFalse(work.exists())
        self.assertEqual(1, len(list((self.project / ".moru/cleanup-archives").glob("*/runs/x.json"))))

    def test_retire_removes_a_failed_run_and_a_merged_branch(self):
        branch = "tester/feat/hq-subreq-9"
        work = self.retire_setup(state="failed", branch=branch)
        (work / "hello.sh").write_text("echo hi\n")
        self.git(work, "add", "hello.sh")
        self.git(work, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "worker")
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"], "unmerged")
        self.git(self.project, "merge", "--ff-only", branch)
        self.assertTrue(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.assertFalse(work.exists())

    def test_retire_removes_patch_equivalent_worktree(self):
        branch = "tester/feat/hq-subreq-9"
        work = self.retire_setup(branch=branch)
        (work / "hello.sh").write_text("echo hi\n")
        self.git(work, "add", "hello.sh")
        self.git(work, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "worker")
        self.git(self.project, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "--allow-empty", "-qm", "advance")
        self.git(self.project, "-c", "user.email=t@e", "-c", "user.name=t", "cherry-pick", branch)
        self.assertTrue(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.assertFalse(work.exists())
        self.assertEqual("", self.git(self.project, "branch", "--list", branch))

    def test_retire_uses_origin_default_with_diverged_local_main(self):
        branch = "tester/feat/hq-subreq-9"
        work = self.retire_setup(branch=branch)
        self.git(self.project, "remote", "add", "origin", str(self.project))
        self.git(work, "-c", "user.email=t@e", "-c", "user.name=t",
                 "commit", "--allow-empty", "-qm", "published task")
        self.git(self.project, "update-ref", "refs/remotes/origin/main", branch)
        self.git(self.project, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.git(self.project, "-c", "user.email=t@e", "-c", "user.name=t",
                 "commit", "--allow-empty", "-qm", "unpublished main")
        (work / "scratch.txt").write_text("keep\n")
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        (work / "scratch.txt").unlink()
        result = sub.retire_finished_checkout(self.project, "hqrun-9")
        self.assertTrue(result["worktreeRemoved"], result)
        self.assertFalse(work.exists())
        self.assertEqual("", self.git(self.project, "branch", "--list", branch))

    def local_main_checkout(self):
        branch = "tester/feat/hq-subreq-9"
        work = self.retire_setup(branch=branch)
        self.git(self.project, "remote", "add", "origin", str(self.project))
        self.git(self.project, "update-ref", "refs/remotes/origin/main", "HEAD")
        (work / "unpublished").write_text("keep locally\n")
        self.git(work, "add", "unpublished")
        self.git(work, "-c", "user.email=t@e", "-c", "user.name=t",
                 "commit", "-qm", "unpublished task")
        self.git(self.project, "merge", "--ff-only", branch)
        return work, branch

    def test_retire_stale_run_only_when_clean_and_on_origin(self):
        work, branch = self.local_main_checkout()
        registry = work / ".moru/run-registry.json"
        stale = {"state": "failed", "owner": {"pid": 99999999, "start_token": "gone"}}
        registry.write_text(json.dumps({"runs": [stale]}))
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.git(self.project, "update-ref", "refs/remotes/origin/main", "HEAD")
        (work / "draft").touch()
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        (work / "draft").unlink()
        registry.write_text(json.dumps({"runs": [{"state": "running"}]}))
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        for change in ({"hq_run_id": "hqrun-other"}, {"owner": None}, {"owner": {"pid": os.getpid()}}):
            registry.write_text(json.dumps({"runs": [{**stale, **change}]}))
            self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        registry.write_text(json.dumps({"runs": [stale]}))
        result = sub.retire_finished_checkout(self.project, "hqrun-9")
        self.assertTrue(result["worktreeRemoved"], result)
        self.assertFalse(work.exists())
        self.assertEqual("", self.git(self.project, "branch", "--list", branch))

    def test_retire_local_main_retries_only_after_release_with_current_receipt(self):
        work, branch = self.local_main_checkout()
        remote = self.git(self.project, "rev-parse", "origin/main")
        receipt = self.hq / "sub-requests/subreq-9.processed.json"
        original = receipt.read_text()
        with (work / "unpublished").open():
            self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        receipt.write_text(json.dumps(dict(json.loads(original), reqId="subreq-other")))
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        receipt.write_text(original)
        self.git(self.project, "worktree", "lock", str(work))
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.git(self.project, "worktree", "unlock", str(work))
        (work / "scratch").touch()
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        (work / "scratch").unlink()
        git, attempts = sub._git, []

        def observe(root, *args, **kwargs):
            if args[-3:] == ("branch", "-d", branch):
                attempts.append(args)
                if len(attempts) == 1:
                    raise RuntimeError("branch busy")
            if args[:2] == ("worktree", "remove"):
                self.assertEqual(("worktree", "remove", str(work)), args)
            return git(root, *args, **kwargs)

        with patch.object(sub, "_git", observe):
            result = sub.retire_finished_checkout(self.project, "hqrun-9")
        self.assertTrue(result["worktreeRemoved"], result)
        self.assertEqual(2, len(attempts))
        for args in attempts:
            self.assertIn(f"branch.{branch}.merge=refs/heads/main", args)
        self.assertFalse(work.exists())
        self.assertNotIn(str(work), self.git(self.project, "worktree", "list", "--porcelain"))
        self.assertEqual("", self.git(self.project, "branch", "--list", branch))
        self.assertEqual(remote, self.git(self.project, "rev-parse", "origin/main"))

    def test_retire_local_main_requires_fast_forward_from_origin(self):
        work, branch = self.local_main_checkout()
        other = self.git(self.project, "-c", "user.email=t@e", "-c", "user.name=t",
                         "commit-tree", "HEAD~2^{tree}", "-p", "HEAD^", "-m", "diverged").strip()
        self.git(self.project, "update-ref", "refs/remotes/origin/main", other)
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.assertTrue(work.exists())
        self.assertTrue(self.git(self.project, "branch", "--list", branch))

    def test_retire_local_main_rechecks_tip_before_and_after_removal(self):
        import agent_checkout_retirement as retirement
        work, branch = self.local_main_checkout()
        tip = self.git(work, "rev-parse", "HEAD").strip()
        previous = self.git(work, "-c", "user.email=t@e", "-c", "user.name=t",
                            "commit-tree", "HEAD^{tree}", "-p", "HEAD^", "-m", "other tip").strip()
        ref = "refs/heads/" + branch

        def move_tip(*args, **kwargs):
            self.git(self.project, "update-ref", ref, previous, tip)

        with patch.object(retirement, "record_removal_attempt", move_tip):
            self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.assertTrue(work.exists())
        self.git(self.project, "update-ref", ref, tip, previous)
        git = sub._git

        def move_after_remove(root, *args, **kwargs):
            result = git(root, *args, **kwargs)
            if args[:2] == ("worktree", "remove"):
                move_tip()
            return result

        with patch.object(sub, "_git", move_after_remove):
            self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.assertFalse(work.exists())
        self.assertEqual(previous, self.git(self.project, "rev-parse", ref).strip())

    def test_replaced_draft_retirement(self):
        for case in ("covered", "stopped", "different request", "unpublished", "outside files",
                     "live process", "active HQ", "live HQ owner", "later draft"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as folder:
                original_project, original_hq = self.project, self.hq
                self.project = Path(folder).resolve()
                self.hq = self.project / ".moru/hq"
                try:
                    self.check_replaced_draft(case)
                finally:
                    self.project, self.hq = original_project, original_hq

    def check_replaced_draft(self, case):
        work = self.retire_setup(state="superseded")
        inbox = "leadreq-9"
        record_path = self.hq / "sub-requests/subreq-9.processed.json"
        record = json.loads(record_path.read_text())
        record_path.write_text(json.dumps(dict(record, inboxId=inbox)))
        self.write_json("runs/hqrun-9/status.json", {
            "runId": "hqrun-9", "state": "stopped" if case == "stopped" else "superseded", "inboxId": inbox,
            "startedAt": "2025-01-03T00:00:00Z" if case == "later draft" else "2025-01-01T00:00:00Z",
            "resolution": {"kind": "replaced", "by": "hqrun-10"},
        })
        self.git(self.project, "remote", "add", "origin", str(self.project))
        self.git(self.project, "update-ref", "refs/remotes/origin/main", "HEAD")
        (self.project / "README.md").write_text("published\n")
        self.git(self.project, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qam", "replacement")
        commit = self.git(self.project, "rev-parse", "HEAD").strip()
        if case != "unpublished":
            self.git(self.project, "update-ref", "refs/remotes/origin/main", commit)
        self.write_json("runs/hqrun-10/status.json", {
            "runId": "hqrun-10", "state": "done", "targetRepo": str(self.project),
            "startedAt": "2025-01-02T00:00:00Z",
            "inboxId": "leadreq-other" if case == "different request" else inbox,
            "checkoutRetirement": {"publication": {"publishedTip": commit}},
        })
        (work / "README.md").write_text("discarded draft\n")
        if case == "outside files":
            (work / "unrelated.txt").write_text("keep\n")
        if case in ("active HQ", "live HQ owner"):
            self.write_json("runs/hqrun-11/status.json", {
                "runId": "hqrun-11", "workDir": str(work),
                "state": "starting" if case == "active HQ" else "done",
                "pid": os.getpid(), "updatedAt": sub._now(),
            })
        expected = {
            "covered": "replacement verified",
            "stopped": "replacement verified",
            "active HQ": "unsettled HQ run",
            "live HQ owner": "live process",
            "later draft": "started after",
            "different request": "same request",
            "unpublished": "origin default branch",
            "outside files": "unrelated.txt",
            "live process": "live process",
        }[case]
        with patch("agent_aux_worktrees._cwd_paths", return_value=[work] if case == "live process" else []):
            row = sub.retire_finished_checkout(self.project, "hqrun-9", inspect_only=True)
            self.assertIn(expected, row["kept"])
            self.assertTrue(work.exists())
            row = sub.retire_finished_checkout(self.project, "hqrun-9")
        retired = case in ("covered", "stopped")
        self.assertEqual(retired, row["worktreeRemoved"], row)
        self.assertEqual(not retired, work.exists())
        if retired:
            proof = json.loads((self.hq / "runs/hqrun-9/checkout-replacement.json").read_text())
            self.assertEqual(row["replacement"], proof)
            self.assertEqual({"commit": commit, "files": ["README.md"], "stoppedRunId": "hqrun-9",
                              "replacementRunId": "hqrun-10"}, proof)
            self.assertEqual("", self.git(self.project, "branch", "--list", "hq/subreq-9"))
        else:
            self.assertIn(expected, row["kept"])

    def test_retire_keeps_dirty_unmerged_running_and_locked_checkouts(self):
        branch = "tester/feat/hq-subreq-9"
        work = self.retire_setup(branch=branch)
        (work / "scratch.txt").write_text("wip\n")
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"], "dirty")
        (work / "scratch.txt").unlink()
        status = self.hq / "runs" / "hqrun-9" / "status.json"
        status.write_text(json.dumps({"runId": "hqrun-9", "state": "running"}))
        self.assertIn("running", sub.retire_finished_checkout(self.project, "hqrun-9")["kept"])
        status.write_text(json.dumps({"runId": "hqrun-9", "state": "done"}))
        self.git(self.project, "worktree", "lock", str(work))
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"], "locked")
        self.assertTrue(work.exists())
        self.assertNotEqual("", self.git(self.project, "branch", "--list", branch))

    def test_retire_preserves_an_open_inner_moru_run_after_hq_exit(self):
        branch = "tester/feat/hq-subreq-9"
        work = self.retire_setup(state="stopped", branch=branch)
        (work / ".moru" / "run-registry.json").write_text(json.dumps({"runs": [{"state": "running"}]}))
        result = sub.retire_finished_checkout(self.project, "hqrun-9")
        self.assertFalse(result["worktreeRemoved"], result)
        self.assertTrue((work / ".moru/runs/x.json").is_file())

    def test_retire_with_an_open_inner_run_still_keeps_dirty_unmerged_and_live_checkouts(self):
        branch = "tester/feat/hq-subreq-9"
        work = self.retire_setup(state="stopped", branch=branch)
        (work / ".moru" / "run-registry.json").write_text(json.dumps({"runs": [{"state": "running"}]}))
        (work / "scratch.txt").write_text("wip\n")
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"], "dirty")
        (work / "scratch.txt").unlink()
        (work / "hello.sh").write_text("echo hi\n")
        self.git(work, "add", "hello.sh")
        self.git(work, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "worker")
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"], "unmerged")
        status = self.hq / "runs" / "hqrun-9" / "status.json"
        status.write_text(json.dumps({"runId": "hqrun-9", "state": "running"}))
        self.assertIn("running", sub.retire_finished_checkout(self.project, "hqrun-9")["kept"])
        self.assertTrue(work.exists())

    def test_retire_nested_helper_requires_settled_local_owner_and_no_residual_data(self):
        from agent_aux_worktrees import record_owner

        work = self.retire_setup()
        helper = work / ".moru/worktrees/baseline"
        self.git(work, "worktree", "add", "-q", "--detach", str(helper), "main")
        registry = work / ".moru/run-registry.json"
        registry.write_text(json.dumps({"runs": [{"run_id": "owner", "state": "completed"}]}))
        retire = lambda: sub.retire_finished_checkout(self.project, "hqrun-9")
        with patch("agent_aux_worktrees._cwd_paths", return_value=[]), patch(
                "agent_aux_worktrees._recent", return_value=False):
            self.assertIn("missing or foreign", retire()["kept"])
            (self.project / ".moru/run-registry.json").write_text(registry.read_text())
            record_owner(helper, self.project, "owner")
            self.assertIn("missing or foreign", retire()["kept"])
            record_owner(helper, work, "owner")
            sub.retire_finished_checkout(self.project, "hqrun-9", inspect_only=True)
            self.assertTrue(helper.exists())
            self.git(work, "worktree", "lock", str(helper))
            self.assertIn("locked", retire()["kept"])
            self.git(work, "worktree", "unlock", str(helper))
            (helper / "notes").write_text("unpublished")
            self.assertIn("dirty", retire()["kept"])
            self.assertEqual("unpublished", (helper / "notes").read_text())
            (helper / "notes").unlink()
            extra = helper.parent / "private"
            extra.write_text("keep")
            self.assertIn("still in use", retire()["kept"])
            self.assertNotIn(str(helper), self.git(self.project, "worktree", "list", "--porcelain"))
            self.assertEqual("keep", extra.read_text())
            extra.unlink()
            self.assertTrue(retire()["worktreeRemoved"])
        self.assertFalse(work.exists())

    def test_retire_nested_helper_preserves_running_owner_and_unique_tip(self):
        from agent_aux_worktrees import record_owner

        work = self.retire_setup()
        helper = work / ".moru/worktrees/baseline"
        self.git(work, "worktree", "add", "-q", "--detach", str(helper), "main")
        registry = work / ".moru/run-registry.json"
        record_owner(helper, work, "owner")
        registry.write_text(json.dumps({"runs": [{"run_id": "owner", "state": "running"}]}))
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.assertTrue(helper.exists())
        registry.write_text(json.dumps({"runs": [{"run_id": "owner", "state": "completed"}]}))
        (helper / "unique").write_text("mine")
        self.git(helper, "add", "unique")
        self.git(helper, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "unique")
        self.assertIn("not merged", sub.retire_finished_checkout(self.project, "hqrun-9")["kept"])
        self.assertEqual("mine", (helper / "unique").read_text())

    def test_retire_archives_valid_timing_records_but_protects_unrecognized_data(self):
        work = self.retire_setup()
        timings = work / ".moru/timings.jsonl"
        timings.write_text('{"notes":"private"}\n')
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        timings.unlink()
        row = json.dumps({"hook": "checkpoint", "status": "SUCCESS", "timings": {"hook_total": 12},
                          "recorded_at": "2026-12-26T09:30:00+00:00"}) + "\n"
        source = self.project / "private"
        source.write_text(row)
        timings.symlink_to(source)
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        timings.unlink()
        timings.write_text(row)
        self.assertTrue(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.assertEqual(row, source.read_text())
        archived, = (self.project / ".moru/cleanup-archives").glob("*/timings.jsonl")
        self.assertEqual(row, archived.read_text())

    def test_retire_tolerates_ignored_tool_caches_but_not_other_ignored_files(self):
        branch = "tester/feat/hq-subreq-9"
        work = self.retire_setup(state="stopped", branch=branch)
        (self.project / ".git/info/exclude").write_text(".moru/\n.pytest_cache/\nnotes.local\n")
        (work / ".pytest_cache").mkdir()
        (work / ".pytest_cache" / "v").write_text("x")
        (work / "notes.local").write_text("mine\n")
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"], "other ignored file")
        (work / "notes.local").unlink()
        self.assertTrue(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.assertFalse(work.exists())

    def test_land_still_keeps_a_checkout_holding_an_open_inner_run(self):
        work = self.finished_worktree_run(branch="tester/feat/hq-subreq-9")
        (self.project / ".git/info/exclude").write_text(".moru/\n")
        (work / ".moru" / "run-registry.json").write_text(json.dumps({"runs": [{"state": "running"}]}))
        self.assertFalse(sub.land_run(self.project, "hqrun-9")["worktreeRemoved"])
        self.assertTrue(work.exists())

    def test_retire_registered_local_only_release_after_origin_integration(self):
        branch = "release/temporary"
        work = self.retire_setup(branch=branch)
        from agent_sub_run_preflight import _verify_target_and_workdir

        with self.assertRaisesRegex(ValueError, "reserved branch names"):
            _verify_target_and_workdir(self.project, work, "worktree", "subreq-9")
        record_path = self.hq / "sub-requests" / "subreq-9.processed.json"
        record = json.loads(record_path.read_text())
        remote_dir = tempfile.TemporaryDirectory()
        self.addCleanup(remote_dir.cleanup)
        origin = Path(remote_dir.name) / "origin.git"
        self.git(self.project, "clone", "-q", "--bare", ".", str(origin))
        self.git(self.project, "remote", "add", "origin", str(origin))
        self.git(self.project, "fetch", "origin")
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        record_path.write_text(json.dumps({**record, "reqId": "subreq-9"}))
        self.git(self.project, "push", "origin", branch)
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.git(self.project, "push", "origin", ":" + branch)
        self.assertTrue(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.assertFalse(work.exists())
        self.assertFalse(self.git(self.project, "branch", "--list", branch))

    def test_retire_never_touches_a_branch_that_is_not_the_requests_own(self):
        work = self.retire_setup(branch="taehwandev/fix/moru-codex-dispatch")
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.assertTrue(work.exists())

    def test_land_takes_the_owner_prefixed_branch_moru_control_names_sub_runs(self):
        work = self.finished_worktree_run(branch="tester/feat/hq-subreq-9")
        result = sub.land_run(self.project, "hqrun-9")
        self.assertEqual((True, True), (result["landed"], result["worktreeRemoved"]))
        self.assertTrue((self.project / "hello.sh").is_file())
        self.assertFalse(work.exists())
        self.assertEqual("", self.git(self.project, "branch", "--list", "tester/feat/hq-subreq-9"))

    def test_land_transfers_a_policy_ticket_branch(self):
        branch = "demo-owner/feat/LAB_123-hq-subreq-9"
        work = self.finished_worktree_run(branch=branch, ticket_policy=True)
        result = sub.land_run(self.project, "hqrun-9")
        self.assertTrue(result["landed"])
        self.assertEqual("echo hello\n", (self.project / "hello.sh").read_text())
        self.assertTrue(result["worktreeRemoved"])
        self.assertFalse(work.exists())
        self.assertFalse(self.git(self.project, "branch", "--list", branch))

    def test_retire_preserves_a_dirty_or_locked_policy_ticket_checkout(self):
        branch = "demo-owner/feat/DEMO_42-hq-subreq-9"
        work = self.retire_setup(branch=branch, ticket_policy=True)
        extra = work / "untracked.txt"
        extra.write_text("keep\n")
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.assertEqual("keep\n", extra.read_text())
        extra.unlink()
        self.git(self.project, "worktree", "lock", str(work))
        self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.assertTrue(work.is_dir())
        self.git(self.project, "worktree", "unlock", str(work))
        self.assertTrue(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
        self.assertFalse(work.exists())
        self.assertFalse(self.git(self.project, "branch", "--list", branch))

    def test_land_and_retire_reject_forged_ticket_checkout_evidence(self):
        branch = "demo-owner/feat/LAB_123-hq-subreq-9"
        work = self.retire_setup(branch=branch, ticket_policy=True)
        receipt = self.hq / "sub-requests" / "subreq-9.processed.json"
        record = json.loads(receipt.read_text())
        for forged in (dict(record, reqId="subreq-8"), dict(record, reqId=None),
                       dict(record, branch=f"other-owner/{branch.split('/', 1)[1]}"),
                       dict(record, workDir=str(self.hq))):
            with self.subTest(evidence=tuple(key for key in record if forged[key] != record[key])):
                receipt.write_text(json.dumps(forged))
                with self.assertRaisesRegex(ValueError, "no worktree to land"):
                    sub.land_run(self.project, "hqrun-9")
                self.assertFalse(sub.retire_finished_checkout(self.project, "hqrun-9")["worktreeRemoved"])
                self.assertTrue(work.is_dir())
                self.assertTrue(self.git(self.project, "branch", "--list", branch))
        # A matching receipt and registration still need policy at the shared revision.
        forged_branch = "demo-owner/feat/OTHER_123-hq-subreq-9"
        self.git(work, "branch", "-m", forged_branch)
        receipt.write_text(json.dumps(dict(record, branch=forged_branch)))
        policy = work / ".agents/shared/worktree-policy.json"
        policy.write_text(policy.read_text().replace("LAB|DEMO", "OTHER"))
        self.git(work, "add", ".agents")
        self.git(work, "-c", "user.email=t@e", "-c", "user.name=t", "commit", "-qm", "worker policy")
        with self.assertRaisesRegex(ValueError, "no worktree to land"):
            sub.land_run(self.project, "hqrun-9")
        self.assertIn("mismatched", sub.retire_finished_checkout(self.project, "hqrun-9")["kept"])
        self.assertTrue(work.is_dir())
        self.assertTrue(self.git(self.project, "branch", "--list", forged_branch))

    def test_land_refuses_a_branch_that_belongs_to_another_folder_and_changes_nothing(self):
        self.finished_worktree_run(branch="tester/feat/hq-subreq-8")
        with self.assertRaisesRegex(ValueError, "no worktree to land"):
            sub.land_run(self.project, "hqrun-9")
        self.assertFalse((self.project / "hello.sh").exists())
        self.assertNotEqual("", self.git(self.project, "branch", "--list", "tester/feat/hq-subreq-8"), "never deleted")

    def test_land_refuses_an_unfinished_run_and_a_patch_that_no_longer_applies_changes_nothing(self):
        self.finished_worktree_run(state="running")
        with self.assertRaisesRegex(ValueError, "not done"):
            sub.land_run(self.project, "hqrun-9")
        (self.hq / "runs" / "hqrun-9" / "status.json").write_text(json.dumps({"runId": "hqrun-9", "state": "done"}))
        (self.project / "README.md").write_text("# changed meanwhile\n")
        with self.assertRaisesRegex(RuntimeError, "do not apply"):
            sub.land_run(self.project, "hqrun-9")
        self.assertEqual("# changed meanwhile\n", (self.project / "README.md").read_text())
        self.assertFalse((self.project / "hello.sh").exists(), "a patch applies whole or not at all")
        self.assertTrue((self.project / ".moru" / "worktrees" / "hq-subreq-9").is_dir(), "the worktree is kept")

    def inbox_item(self, item="leadreq-h", rep="REP-SESS"):
        inbox = self.hq / "lead-inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / f"{item}.json").write_text(json.dumps({"id": item, "request": "x", "createdAt": "2026-11-30T00:00:00Z"}))
        (inbox / f".{item}.hq.json").write_text(json.dumps({"sessionId": rep, "projectId": "PROJ-1"}))
        return inbox

    def test_cli_inbox_uses_requesting_project_from_a_ticket_checkout(self):
        inbox = self.inbox_item()
        work = self.project / ".moru/worktrees/hq-subreq-ticket"
        work.mkdir(parents=True)
        with patch.object(NativeProbe, "request", return_value=None):
            for project, expected in ((work, []), (self.project, ["leadreq-h"])):
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(0, sub.main(["--project", str(project), "inbox"]))
                self.assertEqual(expected, [row["id"] for row in json.loads(output.getvalue())])
            with redirect_stderr(io.StringIO()) as error:
                self.assertEqual(1, sub.main(["--project", str(work), "inbox-done",
                                              "--id", "leadreq-h", "--state", "failed"]))
            self.assertIn("--project <REQUESTING_PROJECT>", error.getvalue())
            with redirect_stderr(io.StringIO()) as error:
                self.assertEqual(1, sub.main(["--project", str(work), "start", "--runtime", "codex",
                                              "--for", "leadreq-h", "--brief-file", "-", "--wait", "0"]))
            self.assertIn("--project <REQUESTING_PROJECT>", error.getvalue())
        self.assertFalse((work / ".moru/hq/sub-requests").exists())
        self.assertFalse((inbox / "leadreq-h.done.json").exists())

    def test_cli_refuses_unassigned_summary_and_direct_on_a_started_ticket(self):
        inbox = self.inbox_item()
        args = ["--project", str(self.project), "inbox-done", "--id", "leadreq-h"]
        with redirect_stderr(io.StringIO()) as error:
            self.assertEqual(1, sub.main(args + ["--summary", "work is done"]))
        self.assertIn("not handed out", error.getvalue())
        self.write_json("lead-inbox/leadreq-h.json", {"id": "leadreq-h", "request": sub.TICKET_STARTED_TAG})
        with redirect_stderr(io.StringIO()) as error:
            self.assertEqual(1, sub.main(args + ["--direct", "work is done"]))
        self.assertIn("answer", error.getvalue())
        self.assertFalse((inbox / "leadreq-h.done.json").exists())

    def test_proof_file_binds_worktree_and_ignores_status(self):
        inbox = self.inbox_item()
        work = self.project / ".moru/worktrees/hq-subreq-a"
        work.mkdir(parents=True)
        (work / "new.webp").touch()
        (self.project / ".moru/old.jpg").touch()
        self.write_json("sub-requests/subreq-a.processed.json",
                        {"runId": "hqrun-a", "inboxId": "leadreq-h", "workDir": str(work)})
        self.write_json("runs/hqrun-a/status.json", {"runId": "hqrun-a", "state": "done", "closeout": "finished"})
        pair = {"label": "Home", "before": ".moru/old.jpg", "after": str(work / "new.webp")}
        proof = {"version": 1, "pairs": [pair] * 6, "recommendation": "가" * 300,
                 "checks": [{"name": "UI", "result": r, "detail": "device"}
                            for r in ("passed", "failed", "skipped")] * 4}
        source = self.project / "proof.json"
        source.write_text(json.dumps(dict(proof, status="passed")))
        with redirect_stderr(io.StringIO()) as error, redirect_stdout(io.StringIO()):
            self.assertEqual(0, sub.main(["--project", str(self.project), "inbox-done", "--id", "leadreq-h",
                                          "--record-only", "--summary", "verified", "--proof-file", str(source)]))
        self.assertIn("status ignored", error.getvalue())
        self.assertEqual(proof, json.loads((inbox / "leadreq-h.done.json").read_text())["proof"])

    def test_invalid_proof_keeps_request_open(self):
        inbox = self.inbox_item()
        args = ["--project", str(self.project), "inbox-done", "--id", "leadreq-h", "--state", "failed",
                "--record-only", "--proof-file", "-"]
        root = self.project / ".moru"
        (root / "ok.jpeg").touch()
        (root / "dir.png").mkdir()
        (root / "linked.png").symlink_to(root / "ok.jpeg")
        (root / "alias").symlink_to(root)
        os.link(root / "ok.jpeg", root / "hard.jpeg")
        (root / "ok.png").touch()
        (self.project / "outside.png").touch()
        (root / "worktrees/other").mkdir(parents=True)
        (root / "worktrees/other/x.png").touch()
        pair = {"label": "Home", "before": None, "after": ".moru/ok.png"}
        valid = {"version": 1, "pairs": [pair], "checks": []}
        cases = [
            ("{", "JSON"), ([], "version"), (dict(valid, version=True), "version"),
            (dict(valid, pairs=None), "pairs"), (dict(valid, checks={}), "checks"),
            (dict(valid, pairs=[pair] * 7), "6"), (dict(valid, checks=[{}] * 13), "12"),
            (dict(valid, recommendation="x" * 301), "recommendation"), (dict(valid, extra=1), "unexpected"),
            (dict(valid, pairs=[{"label": "x"}]), "before"), (dict(valid, pairs=[None]), "object"),
            (dict(valid, pairs=[dict(pair, before=".moru/missing.png")]), "before"),
            (dict(valid, checks=[{"name": "x", "result": "ok"}]), "result"),
            (dict(valid, checks=[{"name": "x", "result": "failed", "detail": 0}]), "detail"),
        ]
        for path, reason in [(None, "after"), ("outside.png", "under"), (".moru/../outside.png", ".."),
                             (".moru/a.gif", ".webp"), (".moru/dir.png", "regular"), (".moru/no.png", "regular"),
                             (".moru/linked.png", "symbolic"), (".moru/alias/ok.png", "symbolic"),
                             (".moru/hard.jpeg", "hard links"), (".moru/worktrees/other/x.png", "worktree")]:
            cases.append((dict(valid, pairs=[dict(pair, after=path)]), reason))
        for data, reason in cases:
            with self.subTest(data=data), patch("sys.stdin", io.StringIO(data if isinstance(data, str)
                                                                         else json.dumps(data))), redirect_stderr(io.StringIO()) as error:
                self.assertEqual(1, sub.main(args))
                self.assertIn(reason, error.getvalue())
                self.assertFalse((inbox / "leadreq-h.done.json").exists())
        with redirect_stderr(io.StringIO()) as error:
            self.assertEqual(1, sub.main(args + ["--summary-file", "-"]))
            self.assertIn("--summary", error.getvalue())
        with patch("sys.stdin", io.StringIO(json.dumps(valid))), redirect_stdout(io.StringIO()):
            self.assertEqual(0, sub.main(args))
        self.assertEqual(valid, json.loads((inbox / "leadreq-h.done.json").read_text())["proof"])

    def test_cli_preserves_original_receipt_on_repeated_close(self):
        inbox = self.inbox_item()
        args = ["--project", str(self.project), "inbox-done", "--id", "leadreq-h"]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(0, sub.main(args + ["--direct", "original answer"]))
        receipt = inbox / "leadreq-h.done.json"
        original = receipt.read_bytes()
        self.assertNotIn("proof", json.loads(original))
        with redirect_stderr(io.StringIO()) as error:
            self.assertEqual(1, sub.main(args + ["--state", "failed", "--summary", "replacement"]))
        self.assertIn("already closed", error.getvalue())
        self.assertEqual(original, receipt.read_bytes())

    def test_cli_wait_and_close_refuse_an_accepted_followup_without_its_link(self):
        inbox = self.inbox_item()
        self._finished_sub_run(work_dir=None, summary="earlier result", closeout="finished")
        record = self.hq / "sub-requests/subreq-first.processed.json"
        record.write_text(json.dumps({**json.loads(record.read_text()), "isolation": "readonly"}))
        self.write_json("sub-requests/subreq-next.processed.json", {
            "inboxId": "leadreq-h", "previousRunId": "hqrun-a", "runId": "hqrun-b", "isolation": "worktree",
        })
        self.write_json("runs/hqrun-b/status.json", {
            "runId": "hqrun-b", "state": "done", "summary": "later result", "closeout": "unverified",
        })
        prefix = ["--project", str(self.project)]
        for args in (["wait", "--for", "leadreq-h", "--timeout", "0"],
                     ["inbox-done", "--id", "leadreq-h", "--summary", "work is done"]):
            with self.subTest(args=args), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as error:
                self.assertEqual(1, sub.main(prefix + args))
                self.assertIn("continuation", error.getvalue())
        self.assertFalse((inbox / "leadreq-h.done.json").exists())
        self.write_json("runs/hqrun-a/status.json", {
            "runId": "hqrun-a", "state": "done", "closeout": "finished", "continuedBy": "hqrun-b",
        })
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(0, sub.main(prefix + ["wait", "--for", "leadreq-h", "--timeout", "0"]))
        self.assertEqual([{"runId": "hqrun-b", "firstRunId": "hqrun-a", "state": "done",
                           "summary": "later result", "closeout": "unverified", "files": []}],
                         json.loads(output.getvalue())["runs"])
        with redirect_stderr(io.StringIO()) as error:
            self.assertEqual(1, sub.main(prefix + ["inbox-done", "--id", "leadreq-h"]))
        self.assertIn("hqrun-b (unverified)", error.getvalue())
        self.write_json("runs/hqrun-b/status.json", {"runId": "hqrun-b", "state": "done"})
        with redirect_stderr(io.StringIO()) as error:
            self.assertEqual(1, sub.main(prefix + ["inbox-done", "--id", "leadreq-h"]))
        self.assertIn("hqrun-b (closeout not published)", error.getvalue())
        self.write_json("sub-requests/subreq-next.processed.json", {
            "inboxId": "leadreq-other", "previousRunId": "hqrun-a", "runId": "hqrun-b",
        })
        with redirect_stderr(io.StringIO()) as error, \
             patch.object(sub, "retire_finished_checkout", side_effect=AssertionError("unowned checkout touched")):
            self.assertEqual(1, sub.main(prefix + ["inbox-done", "--id", "leadreq-h", "--direct", "x"]))
        self.assertIn("continuation", error.getvalue())
        self.assertFalse((inbox / "leadreq-h.done.json").exists())
        self.write_json("sub-requests/subreq-next.processed.json", {
            "inboxId": "leadreq-h", "previousRunId": "hqrun-a", "runId": "hqrun-b", "isolation": "worktree",
        })
        self.write_json("runs/hqrun-b/status.json", {"runId": "hqrun-b", "state": "done", "closeout": "finished"})
        with redirect_stdout(io.StringIO()):
            self.assertEqual(0, sub.main(prefix + ["inbox-done", "--id", "leadreq-h", "--summary", "verified"]))
        receipt = json.loads((inbox / "leadreq-h.done.json").read_text())
        self.assertEqual({"runs": ["hqrun-a"], "sessions": []}, receipt["delegation"])

    def test_a_part_handed_to_another_session_must_report_before_the_request_closes(self):
        import agent_lead_handoff as handoff
        self.inbox_item()
        sent = []

        class Done:
            returncode = 0
            stderr = b""

        def run(argv, input=None, **_):
            sent.append((argv, input.decode()))
            return Done()

        env = {"MORU_ADE_BIN": "/opt/moru-ade"}
        with self.assertRaisesRegex(ValueError, "another open session"):
            handoff.hand_session(self.project, "leadreq-h", "REP-SESS", "x", environ=env, run=run)
        handoff.hand_session(self.project, "leadreq-h", "WIN-2", "README 줄 수를 세 주세요", environ=env, run=run)
        argv, prompt = sent[0]
        self.assertEqual(["/opt/moru-ade", "session", "send", "--project", "PROJ-1", "--session", "WIN-2", "--submit",
                          "--prompt-file", "-"], argv)
        self.assertIn("README 줄 수를 세 주세요", prompt)
        self.assertIn("report --for leadreq-h --session WIN-2 --summary-file -", prompt)
        self.assertEqual({"finished": False, "sessions": [{"sessionId": "WIN-2", "reported": False}]},
                         {k: handoff.snapshot(self.project, "leadreq-h")[k] for k in ("finished", "sessions")})
        with self.assertRaisesRegex(ValueError, "not reported yet"):
            sub.mark_inbox_done(self.project, "leadreq-h", summary="끝")
        # A session older than MORU_ADE_BIN uses the moru-ade and catalog Moru Control recorded beside the request.
        meta = self.hq / "lead-inbox" / ".leadreq-h.hq.json"
        meta.write_text(json.dumps({"sessionId": "REP-SESS", "projectId": "PROJ-1", "ade": "/app/moru-ade",
                                    "catalogPath": "/Lib/App Support/catalog.sqlite"}))
        handoff.hand_session(self.project, "leadreq-h", "WIN-4", "x", environ={}, run=run)
        self.assertEqual(["/app/moru-ade", "--catalog-path", "/Lib/App Support/catalog.sqlite", "session", "send"],
                         sent[1][0][:5])
        handoff.report(self.project, "leadreq-h", "WIN-4 확인", session="WIN-4")
        with self.assertRaisesRegex(ValueError, "no part"):
            handoff.report(self.project, "leadreq-h", "끝", session="WIN-3")
        handoff.report(self.project, "leadreq-h", "README는 3줄, wc -l 로 확인", environ={"MORU_SESSION_ID": "WIN-2"})
        result = handoff.wait_for(self.project, "leadreq-h", timeout=0)
        self.assertEqual((True, "README는 3줄, wc -l 로 확인"), (result["finished"], result["sessions"][0]["report"]))
        sub.mark_inbox_done(self.project, "leadreq-h", summary="끝")
        done = json.loads((self.hq / "lead-inbox" / "leadreq-h.done.json").read_text())
        self.assertEqual({"runs": [], "sessions": ["WIN-2", "WIN-4"]}, done["delegation"])

    def test_wait_consumes_native_observation_and_falls_back_on_invalid_shape(self):
        import agent_lead_handoff as handoff
        self.inbox_item()
        folder = self.hq / "sub-requests"
        folder.mkdir()
        (folder / "subreq-p.processed.json").write_text(json.dumps({
            "inboxId": "leadreq-h", "runId": "hqrun-a",
        }))
        run = self.hq / "runs" / "hqrun-a"
        run.mkdir(parents=True)
        (run / "status.json").write_text(json.dumps({"state": "running", "summary": " hi\n there "}))
        (run / "permission.json").write_text('{"state":"waiting"}')
        with patch.object(NativeProbe, "request", return_value=None):
            expected = handoff.wait_for(self.project, "leadreq-h", timeout=0)

        def observe(protocol, operation, request):
            if operation != "hq-lead-wait-observe":
                return None
            return {"poll": request["poll"], "rows": [{"tail": "hqrun-a", "summary": "hi there", "waiting": True}]}

        with patch.object(NativeProbe, "request", side_effect=observe) as probe, \
                patch.object(sub, "_read", wraps=sub._read) as read:
            self.assertEqual(expected, handoff.wait_for(self.project, "leadreq-h", timeout=0))
            self.assertFalse(any(call.args[0].name == "permission.json" for call in read.call_args_list))
        observe_calls = [call for call in probe.call_args_list if call.args[:2] == ("--completion-probe", "hq-lead-wait-observe")]
        self.assertEqual(1, len(observe_calls))
        poll = observe_calls[0].args[2]["poll"]
        self.assertRegex(poll, r"^[0-9a-f]{32}$")
        self.assertEqual(
            ("--completion-probe", "hq-lead-wait-observe", {
                "project": str(self.project), "poll": poll, "metrics": False,
                "rows": [{"tail": "hqrun-a", "summary": " hi\n there "}],
            }),
            observe_calls[0].args,
        )
        with patch.object(NativeProbe, "request", return_value={"permission": []}):
            self.assertEqual(expected, handoff.wait_for(self.project, "leadreq-h", timeout=0))

    def test_single_wait_rejects_replayed_or_wrong_observations_without_retry(self):
        import agent_lead_handoff as handoff
        parts = {"root": (["root", "tail"], {"state": "running", "summary": "결과\n확인"})}
        row = {"tail": "tail", "summary": "결과 확인", "waiting": False}
        for bad in (None, {"permission": {}, "summary": "결과 확인"}, {"poll": "prior", "rows": [row]},
                    {"rows": [dict(row, tail="root")]}, {"rows": [dict(row, summary="old")]}):
            def observe(protocol, operation, request):
                if bad is None or "permission" in bad:
                    return bad
                return {"poll": request["poll"], **bad}

            with self.subTest(bad=bad), patch.object(sub, "_sub_runs_for", return_value=parts), \
                    patch.object(sub, "handoffs", return_value=[]), patch.object(NativeProbe, "request", side_effect=observe) as probe, \
                    patch.object(sub, "_read", return_value={"state": "waiting"}) as read:
                state = handoff.snapshot(self.project, "leadreq-h")
                self.assertEqual("CEO", state["runs"][0]["waitingFor"])
                self.assertEqual("결과 확인", state["runs"][0]["summary"])
                self.assertEqual(1, probe.call_count)
                read.assert_called_once_with(self.hq / "runs/tail/permission.json")

    def test_single_wait_metrics_rechecks_permission_after_stale_poll(self):
        import agent_lead_handoff as handoff
        parts = {"r": (["r"], {"state": "running", "summary": "ok"})}
        polls = []
        permission = {"state": "waiting", "input": "private"}

        def observe(protocol, operation, request):
            self.assertTrue(request["metrics"])
            polls.append(request["poll"])
            return {"poll": polls[0], "rows": [{"tail": "r", "summary": "ok", "permission": permission}]}

        with patch.object(sub, "_sub_runs_for", return_value=parts), patch.object(sub, "handoffs", return_value=[]), \
                patch.object(NativeProbe, "request", side_effect=observe), patch.object(sub, "_read", return_value=None) as read:
            before, live, _ = handoff._observe(self.project, "leadreq-h", poll_metrics=True)
            after, changed, _ = handoff._observe(self.project, "leadreq-h", poll_metrics=True)
        self.assertEqual(2, len(polls))
        self.assertNotEqual(*polls)
        self.assertEqual(permission, live["r"][2])
        self.assertEqual({}, changed["r"][2])
        self.assertNotIn("private", json.dumps(before))
        self.assertNotIn("waitingFor", after["runs"][0])
        self.assertEqual(["verdict.json", "permission.json"], [call.args[0].name for call in read.call_args_list])

    def test_wait_batches_ten_runs_once_per_poll_and_refreshes_permission_metrics(self):
        import agent_lead_handoff as handoff
        parts = {f"run-{i}": ([f"run-{i}"], {"state": "running", "summary": f" run\n{i}"}) for i in range(10)}
        parts["pending"] = ([], None)
        parts["accepted"] = (["accepted"], None)
        polls = []

        def observe(protocol, operation, request):
            self.assertEqual((protocol, operation), ("--completion-probe", "hq-lead-wait-observe"))
            self.assertEqual([r["tail"] for r in request["rows"]], list(parts)[:10])
            self.assertNotIn(request["poll"], polls)
            polls.append(request["poll"])
            rows = []
            for index, row in enumerate(request["rows"]):
                waiting = index == 3 and len(polls) < 3
                permission = {"state": "waiting", "input": "private"} if waiting else {}
                detail = {"permission": permission} if request["metrics"] else {"waiting": waiting}
                rows.append({"tail": row["tail"], "summary": f"run {index}", **detail})
            return {"poll": request["poll"], "rows": rows}

        with patch.object(sub, "_sub_runs_for", return_value=parts), patch.object(sub, "handoffs", return_value=[]), \
                patch.object(NativeProbe, "request", side_effect=observe), patch.object(sub, "_read", return_value=None) as read:
            snapshot = handoff.snapshot(self.project, "leadreq-h")
            self.assertEqual(snapshot["runs"][3]["waitingFor"], "CEO")
            self.assertEqual(snapshot["runs"][-2:], [{"reqId": "pending", "state": "pending"},
                                                     {"runId": "accepted", "state": "accepted"}])
            before, live, _ = handoff._observe(self.project, "leadreq-h", poll_metrics=True)
            after, changed, _ = handoff._observe(self.project, "leadreq-h", poll_metrics=True)
            self.assertEqual(len(polls), 3)
            self.assertEqual(live["run-3"][2]["input"], "private")
            self.assertEqual(changed["run-3"][2], {})
            self.assertNotIn("private", json.dumps(before))
            self.assertNotIn("waitingFor", after["runs"][3])
            read.assert_called_once_with(self.hq / "runs/run-3/verdict.json")

    def test_wait_rejects_stale_or_malformed_batch_without_individual_probes(self):
        import agent_lead_handoff as handoff
        parts = {name: ([name], {"state": "running", "summary": name}) for name in ("a", "b")}
        rows = [{"tail": name, "summary": name, "waiting": False} for name in parts]
        for bad in (None, {}, {"permission": {}, "summary": "old"}, {"rows": rows, "poll": "stale"},
                    {"rows": rows[:1]}, {"rows": rows[::-1]}, {"rows": [rows[0], rows[0]]},
                    {"rows": [rows[0], {**rows[1], "summary": "wrong"}]},
                    {"rows": [rows[0], {**rows[1], "waiting": 1}]}):
            def decline(protocol, operation, request):
                return None if bad is None else {"poll": request["poll"], **bad}

            with self.subTest(bad=bad), patch.object(sub, "_sub_runs_for", return_value=parts), \
                    patch.object(sub, "handoffs", return_value=[]), patch.object(NativeProbe, "request", side_effect=decline) as probe, \
                    patch.object(sub, "_read", return_value={"state": "waiting"}) as read:
                result = handoff.snapshot(self.project, "leadreq-h")
                self.assertEqual([row["waitingFor"] for row in result["runs"]], ["CEO", "CEO"])
                self.assertEqual([call.args[0] for call in read.call_args_list],
                                 [self.hq / "runs" / name / "permission.json" for name in parts])
                self.assertEqual(1, probe.call_count)

    def test_handoffs_uses_native_read_and_falls_back_on_invalid_shape(self):
        inbox = self.inbox_item()
        (inbox / ".leadreq-h.hand-WIN-2.json").write_text(json.dumps({"sessionId": "WIN-2", "handedAt": "2026-12-03T01:00:00Z"}))
        (inbox / ".leadreq-h.report-WIN-2.json").write_text(json.dumps({
            "sessionId": "WIN-2", "summary": "done", "reportedAt": "2026-12-03T01:05:00Z",
        }))
        expected = sub.handoffs(self.project, "leadreq-h")
        native_rows = [{"sessionId": "WIN-2", "handedAt": "2026-12-03T01:00:00Z",
                        "report": "done", "reportedAt": "2026-12-03T01:05:00Z"}]
        with patch.object(NativeProbe, "request", return_value={"value": {"rows": native_rows}}) as probe, \
             patch.object(sub, "_read", side_effect=AssertionError("Python handoffs read ran")):
            self.assertEqual(expected, sub.handoffs(self.project, "leadreq-h"))
        probe.assert_called_once_with("--completion-probe", "hq-sub-run-handoffs",
                                      {"project": str(self.project), "itemId": "leadreq-h", "sessions": ["WIN-2"]})
        for bad in (None, {"value": "bad"}, {"value": []}, {"value": {"rows": [{"sessionId": 1}]}},
                    {"value": {"rows": [dict(native_rows[0], report=99)]}}):
            with self.subTest(bad=bad), patch.object(NativeProbe, "request", return_value=bad):
                self.assertEqual(expected, sub.handoffs(self.project, "leadreq-h"))

    def test_handoff_membership_rejects_omissions_injections_and_false_reports(self):
        import agent_lead_handoff as handoff
        inbox = self.inbox_item()
        with patch.object(NativeProbe, "request", side_effect=AssertionError("no handoffs to probe")):
            self.assertEqual([], sub.handoffs(self.project, "leadreq-h"))
        for session in ("a", "a.b"):
            (inbox / f".leadreq-h.hand-{session}.json").write_text(json.dumps({"sessionId": session}))
        (inbox / ".leadreq-h.report-a.b.json").write_text('{"summary":"verified"}')
        first = {"sessionId": "a.b", "handedAt": None, "report": "verified", "reportedAt": None}
        second = {"sessionId": "a", "handedAt": None}
        for rows in ([], [first], [first, first], [second, first], [first, dict(second, sessionId="b")],
                     [first, second, first], [first, dict(second, report="fake", reportedAt=None)],
                     [dict(second, sessionId="a.b"), second]):
            with self.subTest(rows=rows), patch.object(NativeProbe, "request", return_value={"value": {"rows": rows}}):
                self.assertEqual([first, second], sub.handoffs(self.project, "leadreq-h"))
                self.assertFalse(handoff.snapshot(self.project, "leadreq-h")["finished"])
        with patch.object(sub, "_read", side_effect=AssertionError("valid batch reread")), \
                patch.object(NativeProbe, "request", return_value={"value": {"rows": [first, second]}}) as probe:
            self.assertEqual([first, second], sub.handoffs(self.project, "leadreq-h"))
            self.assertEqual(["a.b", "a"], probe.call_args.args[2]["sessions"])

    def test_inbox_done_requires_report_records_independent_of_native_handoffs(self):
        inbox = self.inbox_item()
        (inbox / ".leadreq-h.hand-a.json").write_text('{"sessionId":"a"}')
        (inbox / ".leadreq-h.report-a.json").write_text('{"summary":"ok"}')
        hand = inbox / ".leadreq-h.hand-b.json"
        hand.write_text('{"sessionId":"b"}')
        report = inbox / ".leadreq-h.report-b.json"
        with patch.object(sub, "_native_read", side_effect=AssertionError("poll cannot authorize closure")):
            for data in (None, "{", "{}", '{"summary":false}', '{"summary":" "}',
                         '{"sessionId":"another","summary":"done"}'):
                if data is not None:
                    report.write_text(data)
                with self.subTest(data=data), self.assertRaisesRegex(ValueError, "not reported yet: b"):
                    sub.mark_inbox_done(self.project, "leadreq-h", summary="done")
                self.assertFalse((inbox / "leadreq-h.done.json").exists())
            report.write_text('{"sessionId":"b","summary":"done"}')
            hand.write_text('{"sessionId":"a"}')
            with self.assertRaisesRegex(ValueError, "not reported yet: b"):
                sub.mark_inbox_done(self.project, "leadreq-h", summary="done")
            hand.write_text('{"sessionId":"b"}')
            sub.mark_inbox_done(self.project, "leadreq-h", summary="done")
            receipt = json.loads((inbox / "leadreq-h.done.json").read_text())
            self.assertEqual(["a", "b"], receipt["delegation"]["sessions"])

    def test_sub_runs_for_requires_explicit_ticket_ownership_even_with_older_native_probe(self):
        self.inbox_item("leadreq-a", rep="REP-1")
        folder = self.hq / "sub-requests"
        folder.mkdir(parents=True)
        (folder / "subreq-1.processed.json").write_text(json.dumps({
            "inboxId": "leadreq-a", "requestedAt": "2026-11-29T00:00:00Z", "runId": "hqrun-1",
        }))
        (folder / "subreq-2.json").write_text(json.dumps({
            "parentSessionId": "REP-1", "requestedAt": "2026-11-30T02:30:00Z",
        }))
        with patch.object(NativeProbe, "request", return_value={"value": ["hqrun-1", "subreq-2"]}):
            self.assertEqual(["hqrun-1"], list(sub._sub_runs_for(self.project, "leadreq-a")))

    def test_wait_follows_a_run_through_the_ceos_permission_answer_and_returns_one_compact_result(self):
        import agent_lead_handoff as handoff
        self.inbox_item()
        folder = self.hq / "sub-requests"
        folder.mkdir(parents=True)
        (folder / "subreq-p.processed.json").write_text(json.dumps({"inboxId": "leadreq-h", "runId": "hqrun-a"}))
        for run_id, status in (("hqrun-a", {"state": "permission_needed", "summary": "chmod 허락 필요"}),):
            (self.hq / "runs" / run_id).mkdir(parents=True)
            (self.hq / "runs" / run_id / "status.json").write_text(json.dumps({"runId": run_id, **status}))
        ticks = []

        def sleep(_):
            # The CEO answers while the lead waits: the run is continued by hqrun-b, which finishes.
            ticks.append(1)
            (self.hq / "runs" / "hqrun-a" / "status.json").write_text(json.dumps(
                {"runId": "hqrun-a", "state": "permission_needed", "continuedBy": "hqrun-b"}))
            (self.hq / "runs" / "hqrun-b").mkdir(exist_ok=True)
            (self.hq / "runs" / "hqrun-b" / "status.json").write_text(json.dumps(
                {"runId": "hqrun-b", "state": "done", "summary": "  chmod 하고\n실행: hi  "}))

        # A run held on a permission prompt (the broker waits for the CEO) also shows it is waiting for the CEO.
        (self.hq / "runs" / "hqrun-a" / "permission.json").write_text(json.dumps({"state": "waiting"}))
        first = handoff.snapshot(self.project, "leadreq-h")
        self.assertEqual(("permission_needed", "CEO", False),
                         (first["runs"][0]["state"], first["runs"][0]["waitingFor"], first["finished"]))
        result = handoff.wait_for(self.project, "leadreq-h", timeout=60, poll=0, sleep=sleep)
        self.assertEqual(1, len(ticks))
        self.assertEqual({"runId": "hqrun-b", "firstRunId": "hqrun-a", "state": "done",
                          "summary": "chmod 하고 실행: hi", "files": []},
                         result["runs"][0])
        self.assertEqual("hqrun-b", sub.run_status(self.project, "hqrun-a")["runId"])
        self.assertEqual("hqrun-a", sub.run_status(self.project, "hqrun-a")["firstRunId"])
        timed = handoff.wait_for(self.project, "leadreq-h", timeout=0)
        self.assertTrue(timed["finished"])
        self.inbox_item("leadreq-empty")
        empty = handoff.wait_for(self.project, "leadreq-empty", timeout=60, sleep=lambda _: self.fail("no wait"))
        self.assertEqual((False, "nothing was handed out for this request yet"), (empty["finished"], empty["note"]))

    def _finished_sub_run(self, *, session="lab-1", state="done", origin="lead_sub", work_dir="/w", **extra):
        folder = self.hq / "sub-requests"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "subreq-first.processed.json").write_text(json.dumps(
            {"reqId": "subreq-first", "runtime": "codex", "isolation": "worktree", "inboxId": "leadreq-h",
             "runId": "hqrun-a", "workDir": work_dir, "branch": "hq/subreq-first"}))
        (self.hq / "runs" / "hqrun-a").mkdir(parents=True, exist_ok=True)
        (self.hq / "runs" / "hqrun-a" / "status.json").write_text(json.dumps(
            {"runId": "hqrun-a", "runtime": "codex", "state": state, "origin": origin, "sessionId": session, **extra}))
        return folder

    def test_inbox_done_requires_reviewed_tip_on_local_main_without_override(self):
        self.inbox_item()
        self.git(self.project, "init", "-q", "-b", "main")
        commit = ("-c", "user.email=t@e", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m")
        self.git(self.project, *commit, "base")
        self.git(self.project, "checkout", "-qb", "worker")
        self.git(self.project, *commit, "reviewed")
        tip = self.git(self.project, "rev-parse", "HEAD").strip()
        self.git(self.project, "update-ref", "refs/remotes/origin/main", tip)
        folder = self._finished_sub_run(closeout="finished", coreFinish={"verified": True},
                                        verifiedTip=tip, targetRepo=str(self.project))
        processed = folder / "subreq-first.processed.json"
        request = json.loads(processed.read_text())
        processed.write_text(json.dumps({**request, "approvedMainIntegration": True,
                                         "approvedEffect": "git_write"}))
        done_path = self.hq / "lead-inbox/leadreq-h.done.json"
        with self.assertRaisesRegex(ValueError, "no verified reviewed SHA on target local main"):
            sub.mark_inbox_done(self.project, "leadreq-h", accept_unfinished="already finished")
        self.assertFalse(done_path.exists())

        self.git(self.project, "checkout", "-q", "main")
        self.git(self.project, "merge", "--ff-only", tip)
        self.git(self.project, *commit, "subsequent main change")
        main = self.git(self.project, "rev-parse", "HEAD").strip()
        result = sub.mark_inbox_done(self.project, "leadreq-h", record_only=True)
        expected = [{"runId": "hqrun-a", "state": "main-integrated", "targetRepo": str(self.project),
                     "reviewedSha": tip, "mainRef": "refs/heads/main", "mainSha": main}]
        self.assertEqual(expected, result["deliveries"])
        self.assertEqual(expected, json.loads(done_path.read_text())["deliveries"])

    def test_inbox_done_falls_back_to_origin_main_when_local_main_is_absent(self):
        self.inbox_item()
        self.git(self.project, "init", "-q", "-b", "develop")
        commit = ("-c", "user.email=t@e", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m")
        self.git(self.project, *commit, "base")
        self.git(self.project, "checkout", "-qb", "worker")
        self.git(self.project, *commit, "reviewed pr")
        tip = self.git(self.project, "rev-parse", "HEAD").strip()
        self.git(self.project, "update-ref", "refs/remotes/origin/main", tip)
        folder = self._finished_sub_run(closeout="finished", coreFinish={"verified": True},
                                        verifiedTip=tip, targetRepo=str(self.project))
        processed = folder / "subreq-first.processed.json"
        request = json.loads(processed.read_text())
        processed.write_text(json.dumps({**request, "approvedMainIntegration": True,
                                         "approvedEffect": "git_write"}))
        result = sub.mark_inbox_done(self.project, "leadreq-h", record_only=True)
        expected = [{"runId": "hqrun-a", "state": "main-integrated", "targetRepo": str(self.project),
                     "reviewedSha": tip, "mainRef": "refs/remotes/origin/main", "mainSha": tip}]
        self.assertEqual(expected, result["deliveries"])

    def test_inbox_done_allows_legacy_missing_verified_tip_only_with_accept_unfinished(self):
        self.inbox_item()
        folder = self._finished_sub_run(closeout="finished", targetRepo=str(self.project))
        processed = folder / "subreq-first.processed.json"
        request = json.loads(processed.read_text())
        processed.write_text(json.dumps({**request, "approvedMainIntegration": True,
                                         "approvedEffect": "git_write"}))
        with self.assertRaisesRegex(ValueError, "no verified reviewed SHA on target local main"):
            sub.mark_inbox_done(self.project, "leadreq-h")
        result = sub.mark_inbox_done(self.project, "leadreq-h", accept_unfinished="legacy PR #620 merged")
        self.assertEqual(
            [{"runId": "hqrun-a", "state": "main-unverified-legacy",
              "targetRepo": str(self.project), "accepted": "legacy PR #620 merged"}],
            result["deliveries"],
        )

    def test_inbox_done_records_distinct_commit_and_uncommitted_delivery_scopes(self):
        self.inbox_item()
        folder = self._finished_sub_run(work_dir=None, closeout="finished")
        processed = folder / "subreq-first.processed.json"
        record = json.loads(processed.read_text())
        record.update(reqId="subreq-second", runId="hqrun-b", approvedEffect="git_write")
        self.write_json("sub-requests/subreq-second.processed.json", record)
        self.write_json("runs/hqrun-b/status.json", {"runId": "hqrun-b", "state": "done", "closeout": "finished"})
        result = sub.mark_inbox_done(self.project, "leadreq-h")
        self.assertEqual([{"runId": "hqrun-a", "state": "uncommitted"},
                          {"runId": "hqrun-b", "state": "commit-only"}], result["deliveries"])

    def test_explicit_main_approval_is_recorded_and_pending_delivery_cannot_close(self):
        self.inbox_item()
        args = {"inbox_id": "leadreq-h", "wait_seconds": 0, "approved_main_integration": True}
        with self.assertRaisesRegex(ValueError, "explicit git_write approval"):
            sub.request_sub_run(self.project, "codex", "Deliver to main", **args)
        run = sub.request_sub_run(self.project, "codex", "Deliver to main", requested_effect="git_write",
                                  approved_effect="git_write", **args)
        saved = self.hq / "sub-requests" / f"{run['reqId']}.json"
        self.assertIs(json.loads(saved.read_text())["approvedMainIntegration"], True)
        with self.assertRaisesRegex(ValueError, "main integration request .* has not started"):
            sub.mark_inbox_done(self.project, "leadreq-h", accept_unfinished="still queued")

    def test_warm_followup_checks_inbox_branch_and_inline_budget_before_queueing(self):
        self.inbox_item()
        work = self.finished_worktree_run()
        folder = self._finished_sub_run(work_dir=str(work))
        receipt = folder / "subreq-first.processed.json"
        receipt.write_text(json.dumps(dict(json.loads(receipt.read_text()), reqId="subreq-9", branch="hq/subreq-9")))
        args = ["--project", str(self.project), "followup", "--run", "hqrun-a", "--wait", "0",
                "--brief-file", "-", "--warm-inbox", "leadreq-h"]
        output = io.StringIO()
        with redirect_stdout(output), patch("sys.stdin", io.StringIO("only the delta")):
            self.assertEqual(0, sub.main(args))
        queued = json.loads((folder / (json.loads(output.getvalue())["reqId"] + ".json")).read_text())
        self.assertEqual("only the delta", queued["prompt"])
        self.assertNotIn("reassign", queued)
        before = set(folder.iterdir())
        for inbox, prompt, runtime in (("leadreq-other", "x", None), ("leadreq-h", "한" * 3000, None),
                                       ("leadreq-h", "x", "codex")):
            with self.assertRaises(ValueError):
                sub.request_followup(self.project, "hqrun-a", prompt, warm_inbox=inbox, runtime=runtime, wait_seconds=0)
        self.git(work, "checkout", "-qb", "unrelated")
        with self.assertRaisesRegex(ValueError, "drifted"):
            sub.request_followup(self.project, "hqrun-a", "x", warm_inbox="leadreq-h", wait_seconds=0)
        self.assertEqual(before, set(folder.iterdir()))

    def test_followup_writes_one_request_naming_the_earlier_run_and_its_inbox(self):
        self.inbox_item()
        folder = self._finished_sub_run()
        with patch.dict(os.environ, {"MORU_SESSION_ID": "LEAD-1"}, clear=False):
            result = sub.request_followup(self.project, "hqrun-a", "배포 승인됨: 이어서 배포", wait_seconds=0)
        self.assertEqual(("pending", "hqrun-a", "hqrun-a"), (result["state"], result["previousRunId"], result["firstRunId"]))
        written = json.loads((folder / f"{result['reqId']}.json").read_text())
        self.assertEqual({"runtime": "codex", "isolation": "worktree", "previousRunId": "hqrun-a",
                          "inboxId": "leadreq-h", "prompt": "배포 승인됨: 이어서 배포", "parentSessionId": "LEAD-1"},
                         {key: written[key] for key in ("runtime", "isolation", "previousRunId", "inboxId", "prompt",
                                                        "parentSessionId")})

    def test_replace_closed_or_quota_paused_worker_in_same_chain(self):
        self.inbox_item()
        for state in ("failed", "paused"):
            folder = self._finished_sub_run(session=None, sessionClosed=True, state=state,
                                            usagePause=state == "paused", approvedEffect="external_write")
            result = sub.request_followup(self.project, "hqrun-a", "finish this fix", runtime="agy", wait_seconds=0)
            saved = json.loads((folder / f"{result['reqId']}.json").read_text())
            self.assertEqual(("agy", True, "hqrun-a", "leadreq-h", "finish this fix"),
                             tuple(saved[k] for k in ("runtime", "reassign", "previousRunId", "inboxId", "prompt")))
            self.assertNotIn("approvedEffect", saved)
            self.assertNotIn("sessionId", saved)
        self._finished_sub_run(state="running")
        with self.assertRaisesRegex(ValueError, "wait"):
            sub.request_followup(self.project, "hqrun-a", "take over", runtime="agy", wait_seconds=0)

    def test_followup_carries_an_owner_approved_push_and_never_widens_it(self):
        self.inbox_item()
        folder = self._finished_sub_run()
        result = sub.request_followup(self.project, "hqrun-a", "검수 끝: push", wait_seconds=0,
                                      requested_effect="external_write", approved_effect="external_write")
        written = json.loads((folder / f"{result['reqId']}.json").read_text())
        self.assertEqual(("external_write", "external_write"), (written["requestedEffect"], written["approvedEffect"]))
        plain = sub.request_followup(self.project, "hqrun-a", "하나 더", wait_seconds=0)
        written = json.loads((folder / f"{plain['reqId']}.json").read_text())
        self.assertNotIn("approvedEffect", written)
        before = sorted(p.name for p in folder.iterdir())
        for requested, approved in (("external_write", None), (None, "external_write"), ("git_write", "external_write")):
            with self.assertRaises(ValueError):
                sub.request_followup(self.project, "hqrun-a", "x", wait_seconds=0,
                                     requested_effect=requested, approved_effect=approved)
        self.assertEqual(before, sorted(p.name for p in folder.iterdir()), "a refused follow-up writes nothing")

    def test_inbox_done_refuses_done_while_a_sub_run_has_not_delivered(self):
        inbox = self.inbox_item()
        self._finished_sub_run(work_dir=None, closeout="unverified")
        with self.assertRaisesRegex(ValueError, r"hqrun-a \(unverified\).*followup --run"):
            sub.mark_inbox_done(self.project, "leadreq-h", summary="반영했습니다")
        self.assertFalse((inbox / "leadreq-h.done.json").exists())
        # Closing it as failed says it did not deliver, so it needs no reason.
        sub.mark_inbox_done(self.project, "leadreq-h", summary="push 못 함", state="failed")
        self.assertEqual("failed", json.loads((inbox / "leadreq-h.done.json").read_text())["state"])
        (inbox / "leadreq-h.done.json").unlink()
        done = sub.mark_inbox_done(self.project, "leadreq-h", summary="조사 결과",
                                   accept_unfinished="  조사만 하는 요청이라 finish가 필요 없음 ")
        record = json.loads((inbox / "leadreq-h.done.json").read_text())
        self.assertEqual({"runs": ["hqrun-a (unverified)"], "accepted": "조사만 하는 요청이라 finish가 필요 없음"},
                         record["unfinished"])
        self.assertTrue(record["summary"].startswith("⚠️ 마무리 안 된 서브런: hqrun-a (unverified) — 조사만"))
        self.assertTrue(done["done"])

    def test_inbox_done_closes_a_verified_or_read_only_run_and_waits_for_a_running_one(self):
        inbox = self.inbox_item()
        self._finished_sub_run(work_dir=None, closeout="finished")
        sub.mark_inbox_done(self.project, "leadreq-h", summary="끝")
        self.assertNotIn("unfinished", json.loads((inbox / "leadreq-h.done.json").read_text()))
        (inbox / "leadreq-h.done.json").unlink()
        self._finished_sub_run(work_dir=None, state="running")
        with self.assertRaisesRegex(ValueError, r"hqrun-a \(running\)"):
            sub.mark_inbox_done(self.project, "leadreq-h", summary="끝")
        folder = self._finished_sub_run(work_dir=None, closeout="unverified")
        record = json.loads((folder / "subreq-first.processed.json").read_text())
        (folder / "subreq-first.processed.json").write_text(json.dumps({**record, "isolation": "readonly"}))
        sub.mark_inbox_done(self.project, "leadreq-h", summary="조회 결과")
        self.assertEqual("done", json.loads((inbox / "leadreq-h.done.json").read_text())["state"])

    def test_followup_refuses_an_unknown_working_closed_or_foreign_run_and_writes_nothing(self):
        self.inbox_item()
        with self.assertRaisesRegex(ValueError, "no such run"):
            sub.request_followup(self.project, "hqrun-none", "x", wait_seconds=0)
        cases = ({"state": "running"}, {"session": None}, {"sessionClosed": True}, {"origin": "hq"})
        for case in cases:
            folder = self._finished_sub_run(**case)
            with self.subTest(case=case), self.assertRaises(ValueError):
                sub.request_followup(self.project, "hqrun-a", "x", wait_seconds=0)
            self.assertEqual(["subreq-first.processed.json"], sorted(p.name for p in folder.iterdir()))
        # Negative control: the same run, finished with its session open, is accepted.
        self._finished_sub_run()
        self.assertEqual("pending", sub.request_followup(self.project, "hqrun-a", "x", wait_seconds=0)["state"])

    def test_followup_on_an_over_budget_run_only_warns(self):
        self.inbox_item()
        folder = self._finished_sub_run(budgetState="exceeded")
        with patch("sys.stderr", new_callable=io.StringIO) as err:
            result = sub.request_followup(self.project, "hqrun-a", "x", wait_seconds=0)
        self.assertIn("over its usage budget", err.getvalue())
        self.assertNotIn("usageBudget", json.loads((folder / f"{result['reqId']}.json").read_text()))

    def test_followup_reports_moru_controls_refusal(self):
        self.inbox_item()
        folder = self._finished_sub_run()
        real_write = sub._write_atomic

        def write_and_refuse(path, payload):
            real_write(path, payload)
            if payload.get("previousRunId"):
                real_write(folder / f"{payload['reqId']}.failed.json", {"error": "the earlier session is gone"})
        with patch.object(sub, "_write_atomic", write_and_refuse), \
                self.assertRaisesRegex(RuntimeError, "earlier session is gone"):
            sub.request_followup(self.project, "hqrun-a", "x", wait_seconds=5, poll=0)

    def test_wait_treats_a_followup_as_the_same_run(self):
        import agent_lead_handoff as handoff
        self.inbox_item()
        folder = self._finished_sub_run(summary="점검 끝")
        result = sub.request_followup(self.project, "hqrun-a", "배포", wait_seconds=0)
        # Before Moru Control takes it, the follow-up keeps the wait going.
        pending = handoff.snapshot(self.project, "leadreq-h")
        self.assertEqual((False, {"hqrun-a", result["reqId"]}),
                         (pending["finished"], {r.get("runId") or r.get("reqId") for r in pending["runs"]}))
        # Moru Control continues hqrun-a as hqrun-b in the same session: still one run, now hqrun-b's state.
        req = json.loads((folder / f"{result['reqId']}.json").read_text())
        (folder / f"{result['reqId']}.json").unlink()
        (folder / f"{result['reqId']}.processed.json").write_text(json.dumps({**req, "runId": "hqrun-b"}))
        status_a = json.loads((self.hq / "runs" / "hqrun-a" / "status.json").read_text())
        (self.hq / "runs" / "hqrun-a" / "status.json").write_text(json.dumps({**status_a, "continuedBy": "hqrun-b"}))
        (self.hq / "runs" / "hqrun-b").mkdir()
        (self.hq / "runs" / "hqrun-b" / "status.json").write_text(json.dumps(
            {"runId": "hqrun-b", "state": "running", "origin": "lead_sub", "sessionId": "lab-1"}))
        running = handoff.snapshot(self.project, "leadreq-h")
        self.assertEqual([{"runId": "hqrun-b", "firstRunId": "hqrun-a", "state": "running"}],
                         [{k: r[k] for k in ("runId", "firstRunId", "state")} for r in running["runs"]])
        self.assertEqual(["hqrun-a"], list(sub._sub_runs_for(self.project, "leadreq-h")))
        # A second follow-up names the latest run of the chain.
        (self.hq / "runs" / "hqrun-b" / "status.json").write_text(json.dumps(
            {"runId": "hqrun-b", "state": "done", "origin": "lead_sub", "sessionId": "lab-1"}))
        again = sub.request_followup(self.project, "hqrun-a", "확인", wait_seconds=0)
        self.assertEqual(("hqrun-b", "hqrun-a"), (again["previousRunId"], again["firstRunId"]))

    def test_auto_start_leaves_provider_choice_to_control(self):
        with patch.object(sys, "stdin", io.StringIO("가" * 3000)), redirect_stdout(io.StringIO()):
            self.assertEqual(0, sub.main(["--project", str(self.project), "start", "--runtime", "auto",
                                          "--brief-file", "-", "--wait", "0", "--task-kind", "review"]))
        request = json.loads(next((self.hq / "sub-requests").glob("subreq-*.json")).read_text())
        self.assertEqual("auto", request["runtime"])
        self.assertEqual("review", request["taskKind"])
        self.assertEqual("readonly", request["isolation"])
        self.assertNotIn("model", request)
        self.assertNotIn("ownerOverride", request)
        self.assertEqual({"totalTokens": 25_000_000, "modelCalls": 500}, request["usageBudget"])
        self.assertEqual(9000, request["contextUsage"]["originalBytes"])
        self.assertLessEqual(len(request["prompt"].encode()), 8192)

    def test_routing_hints_are_checked_before_emitting(self):
        for options in ({"owner_override": True}, {"owner_override": "false"},
                        {"model": "opus"}, {"task_kind": "unknown"}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                sub.request_sub_run(self.project, "auto", "brief", emit=dict, **options)
        for runtime in ("claude", "codex", "agy", "grok"):
            request = sub.request_sub_run(self.project, runtime, "brief", emit=dict, owner_override=True,
                                          usage_budget=100, command="review")
            self.assertIs(True, request["ownerOverride"])
            self.assertEqual(runtime, request["runtime"])
            self.assertEqual("readonly", request["isolation"])
            self.assertNotIn("taskKind", request)
            self.assertEqual({"totalTokens": 100, "modelCalls": 500}, request["usageBudget"])

    def test_start_model_is_written_to_the_request_and_checked_for_shape(self):
        with patch.object(sys, "stdin", io.StringIO("brief")), redirect_stdout(io.StringIO()):
            self.assertEqual(0, sub.main(["--project", str(self.project), "start", "--runtime", "claude",
                                          "--brief-file", "-", "--wait", "0", "--model", "claude-opus-5-5", "--effort", "xhigh"]))
        request = next((self.hq / "sub-requests").glob("subreq-*.json"))
        self.assertEqual("xhigh", json.loads(request.read_text())["effort"])
        self.assertEqual("claude-opus-5-5", json.loads(request.read_text())["model"])
        default = sub.request_sub_run(self.project, "claude", "x", environ={}, wait_seconds=0)
        with self.assertRaisesRegex(ValueError, "invalid effort"):
            sub.request_sub_run(self.project, "claude", "x", environ={}, wait_seconds=0, effort="max")
        self.assertNotIn("effort", json.loads((self.hq / "sub-requests" / f"{default['reqId']}.json").read_text()))
        self.assertNotIn("model", json.loads((self.hq / "sub-requests" / f"{default['reqId']}.json").read_text()))
        for bad in ("", "Opus 5", "../x"):
            with self.assertRaises(ValueError):
                sub.request_sub_run(self.project, "claude", "x", environ={}, wait_seconds=0, model=bad)

    def test_cli_start_for_names_the_inbox_request(self):
        self.inbox_item("leadreq-a")
        with patch.object(sys, "stdin", io.StringIO("brief")), redirect_stdout(io.StringIO()):
            self.assertEqual(0, sub.main(["--project", str(self.project), "start", "--runtime", "claude",
                                          "--brief-file", "-", "--wait", "0", "--for", "leadreq-a"]))
        request = next((self.hq / "sub-requests").glob("subreq-*.json"))
        self.assertEqual("leadreq-a", json.loads(request.read_text())["inboxId"])
        with self.assertRaises(ValueError):
            sub.request_sub_run(self.project, "claude", "x", environ={}, wait_seconds=0, inbox_id="../x")

    def test_wait_reads_each_status_once_and_lists_files_only_on_return(self):
        import agent_lead_handoff as handoff
        self.inbox_item()
        folder = self.hq / "sub-requests"
        folder.mkdir(parents=True)
        for name, state in (("done", "done"), ("live", "running")):
            run_id = f"hqrun-{name}"
            (folder / f"subreq-{name}.processed.json").write_text(
                json.dumps({"inboxId": "leadreq-h", "runId": run_id}))
            path = self.hq / "runs" / run_id / "status.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"runId": run_id, "state": state, "workDir": str(self.project)}))
        live = self.hq / "runs" / "hqrun-live"
        waiting = {"id": "permission-1", "state": "waiting", "input": "private command"}
        (live / "permission.json").write_text(json.dumps(waiting))
        ticks = []

        def sleep(_):
            ticks.append(1)
            if len(ticks) == 2:
                (live / "verdict.json").write_text(json.dumps({"id": waiting["id"], "allow": False}))

        with patch.object(sub, "_read", wraps=sub._read) as read, patch.object(sub, "_git", return_value=b" M latest.txt\n") as git:
            state = handoff.wait_for(self.project, "leadreq-h", timeout=3, poll=1, sleep=sleep,
                                     clock=lambda: len(ticks), poll_metrics=True)
        self.assertTrue(state["timedOut"])
        self.assertFalse(state["finished"])
        self.assertEqual(["M latest.txt"], state["runs"][0]["files"])
        self.assertEqual("CEO", state["runs"][1]["waitingFor"])
        self.assertEqual({"polls": 4, "unchangedLiveObservations": 2, "deferredCompletedFileListings": 3},
                         state["pollMetrics"])
        self.assertEqual(8, sum(call.args[0].name == "status.json" for call in read.call_args_list))
        git.assert_called_once()
        self.assertNotIn("private command", json.dumps(state))

    def test_reading_a_finished_run_marks_it_read_for_its_requesting_session_only(self):
        run = self.hq / "runs" / "hqrun-r"
        run.mkdir(parents=True)
        (run / "status.json").write_text(json.dumps({"runId": "hqrun-r", "state": "running", "parentSessionId": "LEAD-1"}))
        marker = run / "result-read.json"
        with patch.dict(os.environ, {"MORU_SESSION_ID": "LEAD-1"}):
            sub.mark_result_read(self.project, sub.run_status(self.project, "hqrun-r"))
        self.assertFalse(marker.exists(), "a running run has no result to read yet")
        (run / "status.json").write_text(json.dumps({"runId": "hqrun-r", "state": "done", "parentSessionId": "LEAD-1"}))
        with patch.dict(os.environ, {"MORU_SESSION_ID": "someone-else"}):
            sub.mark_result_read(self.project, sub.run_status(self.project, "hqrun-r"))
        self.assertFalse(marker.exists(), "only the requesting session counts")
        with patch.dict(os.environ, {"MORU_SESSION_ID": "LEAD-1"}):
            sub.mark_result_read(self.project, sub.wait_run(self.project, "hqrun-r", timeout=0))
        self.assertEqual({"runId": "hqrun-r", "state": "done", "sessionId": "LEAD-1"},
                         {k: v for k, v in json.loads(marker.read_text()).items() if k in ("runId", "state", "sessionId")})

    def test_cli_result_receipt_requires_complete_flushed_output(self):
        cases = [
            (["status", "--run-id", "r"], True),
            (["status", "--req-id", "req"], False),
            (["wait", "--run", "r", "--timeout", "0"], False),
        ]
        status = {"runId": "r", "state": "done", "parentSessionId": "LEAD-1", "summary": "완료"}
        expected = sub._run_summary(["r"], status)
        path = self.hq / "runs/r/status.json"
        marker = path.with_name("result-read.json")
        sub._write_atomic(self.hq / "sub-requests/req.processed.json", {"runId": "r"})

        class Output:
            def write(stream, text):
                self.assertFalse(marker.exists())
                self.assertEqual(json.dumps(expected, ensure_ascii=False) + "\n", text)
                if mode == "broken":
                    raise BrokenPipeError("pipe closed")
                return len(text) - 1 if mode == "short" else len(text)

            def flush(stream):
                self.assertFalse(marker.exists())
                if mode == "flush":
                    raise OSError("flush failed")
                if mode == "changed":
                    sub._write_atomic(path, dict(status, continuedBy="next"))

        for args, native in cases:
            for mode in ("short", "broken", "flush", "changed", "ok"):
                sub._write_atomic(path, status)
                marker.unlink(missing_ok=True)
                reply = {"value": self.snapshot_reply(["r"], dict(expected))} if native else None
                with self.subTest(args=args, mode=mode), patch.dict(os.environ, {"MORU_SESSION_ID": "LEAD-1"}), \
                        patch.object(NativeProbe, "request", return_value=reply) as probe, \
                        redirect_stdout(Output()), redirect_stderr(io.StringIO()):
                    code = sub.main(["--project", str(self.project), *args])
                    self.assertEqual(0 if mode in ("changed", "ok") else 1, code)
                    self.assertEqual(mode == "ok", marker.exists())
                    if args[0] == "status":
                        self.assertEqual("hq-sub-run-status", probe.call_args.args[1])

    def test_stale_terminal_result_never_marks_replaced_or_continued_run_read(self):
        folder = self.hq / "runs/hqrun-r"
        folder.mkdir(parents=True)
        path = folder / "status.json"
        marker = folder / "result-read.json"
        current = {"runId": "hqrun-r", "state": "done", "summary": "received", "parentSessionId": "LEAD-1"}
        with patch.dict(os.environ, {"MORU_SESSION_ID": "LEAD-1"}):
            for change in ({"state": "running"}, {"state": "failed"}, {"runId": "other"}, {"runId": None},
                           {"continuedBy": "next"}, {"parentSessionId": "other"}, {"summary": "replacement"}):
                path.write_text(json.dumps({**current, **change}))
                sub.mark_result_read(self.project, current)
                self.assertFalse(marker.exists(), change)
            path.write_text(json.dumps(current))
            for change in ({"runId": " hqrun-r "}, {"parentSessionId": "other"}, {"timedOut": True},
                           {"continuedBy": "next"}, {"runId": 5}):
                sub.mark_result_read(self.project, {**current, **change})
                self.assertFalse(marker.exists(), change)
            sub.mark_result_read(self.project, current)
            self.assertEqual("LEAD-1", json.loads(marker.read_text())["sessionId"])

    def test_unparented_lead_sub_marks_read_only_for_verified_current_leader_and_linked_request(self):
        run_id = "hqrun-de00fbd2-95f9-443a-a759-51bdb1ad861c"
        req_id = "subreq-75f0477b-0f86-4ec3-8657-59fbed696cc1"
        inbox_id = "leadreq-1075ff96-2661-8f10-8dc7-c13141ff0a3e"
        lead_session = "9BA903E3-2D3D-4C57-87EA-2E628AEE28EB"
        owner_path = self.hq / "owner.json"
        status_path = self.hq / "runs" / run_id / "status.json"
        marker = status_path.with_name("result-read.json")
        processed_path = self.hq / "sub-requests" / f"{req_id}.processed.json"
        inbox_path = self.hq / "lead-inbox" / f"{inbox_id}.json"
        base_owner = {"schema": 1, "kind": "leader", "state": "running", "runtime": "codex", "sessionId": lead_session}
        base_status = {
            "schema": 1, "runId": run_id, "hqTaskId": req_id, "state": "done", "origin": "lead_sub",
            "parentSessionId": None, "inboxId": inbox_id, "summary": "최신 상태 확인 완료", "closeout": "finished",
        }
        base_processed = {
            "schema": 1, "reqId": req_id, "runId": run_id, "parentSessionId": None,
            "requestingProject": str(self.project), "inboxId": inbox_id,
        }
        sub._write_atomic(inbox_path, {"id": inbox_id, "title": "check", "request": "check status"})

        def reset(owner=base_owner, status=base_status, processed=base_processed):
            marker.unlink(missing_ok=True)
            if owner is None:
                owner_path.unlink(missing_ok=True)
            else:
                sub._write_atomic(owner_path, owner)
            sub._write_atomic(status_path, status)
            if processed is None:
                processed_path.unlink(missing_ok=True)
            else:
                sub._write_atomic(processed_path, processed)

        # Official status and wait paths mark read for the verified current project leader.
        for cli_args in (
            ["status", "--run-id", run_id],
            ["status", "--req-id", req_id],
            ["wait", "--run", run_id, "--timeout", "0"],
            ["wait", "--for", inbox_id, "--timeout", "0"],
        ):
            reset()
            with self.subTest(cli_args=cli_args), patch.dict(os.environ, {"MORU_SESSION_ID": lead_session}), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(0, sub.main(["--project", str(self.project), *cli_args]))
            self.assertTrue(marker.exists(), cli_args)
            saved = json.loads(marker.read_text(encoding="utf-8"))
            self.assertEqual({"schema": 1, "runId": run_id, "state": "done", "sessionId": lead_session},
                             {k: saved[k] for k in ("schema", "runId", "state", "sessionId")})

        # Negative controls: ordinary sessions, stopped/wrong leader, wrong origin, missing/mismatched linkage.
        negatives = [
            ("ordinary_session_no_owner", None, base_status, base_processed, lead_session),
            ("ordinary_session_other_id", base_owner, base_status, base_processed, "OTHER-SESSION"),
            ("stopped_leader", {**base_owner, "state": "stopped"}, base_status, base_processed, lead_session),
            ("non_lead_origin", base_owner, {**base_status, "origin": "manual"}, base_processed, lead_session),
            ("missing_processed", base_owner, base_status, None, lead_session),
            ("mismatched_processed_run", base_owner, base_status, {**base_processed, "runId": "hqrun-other"}, lead_session),
            ("mismatched_processed_project", base_owner, base_status,
             {**base_processed, "requestingProject": str(self.project.parent)}, lead_session),
            ("mismatched_inbox", base_owner, base_status, {**base_processed, "inboxId": "leadreq-other"}, lead_session),
            ("processed_has_parent", base_owner, base_status, {**base_processed, "parentSessionId": "OTHER"}, lead_session),
            ("status_has_other_parent", base_owner, {**base_status, "parentSessionId": "OTHER"}, base_processed, lead_session),
        ]
        for label, owner, status, processed, caller in negatives:
            reset(owner=owner, status=status, processed=processed)
            with self.subTest(negative=label), patch.dict(os.environ, {"MORU_SESSION_ID": caller}), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(0, sub.main(["--project", str(self.project), "status", "--run-id", run_id]))
            self.assertFalse(marker.exists(), label)

        # Direct JSON file reads never write result-read.json.
        reset()
        self.assertEqual("done", json.loads(status_path.read_text(encoding="utf-8"))["state"])
        self.assertFalse(marker.exists())

    def test_leader_with_stripped_moru_session_id_verifies_via_runtime_conversation_id(self):
        run_id = "hqrun-a66cc508-2411-462b-a17b-f512eac6bdca"
        req_id = "subreq-d97ce5dd-e4cf-45d9-941a-7b745b65b766"
        inbox_id = "leadreq-98fecdb8-aa0c-49e8-8550-5349cf294bd5"
        lead_session = "9BA903E3-2D3D-4C57-87EA-2E628AEE28EB"
        codex_thread = "01a2b1b0-db13-7692-95ea-7a6fbc168d36"
        owner_path = self.hq / "owner.json"
        status_path = self.hq / "runs" / run_id / "status.json"
        marker = status_path.with_name("result-read.json")
        processed_path = self.hq / "sub-requests" / f"{req_id}.processed.json"
        inbox_path = self.hq / "lead-inbox" / f"{inbox_id}.json"
        base_owner = {
            "schema": 1, "kind": "leader", "state": "running", "runtime": "codex",
            "sessionId": lead_session, "conversationId": codex_thread,
        }
        base_status = {
            "schema": 1, "runId": run_id, "hqTaskId": req_id, "state": "done", "origin": "lead_sub",
            "parentSessionId": None, "inboxId": inbox_id, "summary": "x" * 500, "closeout": "finished",
        }
        base_processed = {
            "schema": 1, "reqId": req_id, "runId": run_id, "parentSessionId": None,
            "requestingProject": str(self.project), "inboxId": inbox_id,
        }
        sub._write_atomic(inbox_path, {"id": inbox_id, "title": "fix", "request": "fix result-read"})
        clean_base = {k: v for k, v in os.environ.items()
                      if k not in (*HQ_ENV, "MORU_SESSION_ID", "CODEX_THREAD_ID", "CLAUDE_CODE_SESSION_ID",
                                   "ANTIGRAVITY_CONVERSATION_ID", "GROK_SESSION_ID",
                                   "MORU_SUB_RUN_SESSION_ID", "MORU_HQ_ATTEMPT_RUN_ID", "MORU_HQ_SUB_REQUEST_ID")}

        def reset(owner=base_owner, status=base_status, processed=base_processed):
            marker.unlink(missing_ok=True)
            if owner is None:
                owner_path.unlink(missing_ok=True)
            else:
                sub._write_atomic(owner_path, owner)
            sub._write_atomic(status_path, status)
            if processed is None:
                processed_path.unlink(missing_ok=True)
            else:
                sub._write_atomic(processed_path, processed)

        # Codex shell_environment_policy.inherit="core" strips MORU_SESSION_ID while preserving CODEX_THREAD_ID.
        for cli_args in (
            ["status", "--run-id", run_id],
            ["status", "--req-id", req_id],
            ["wait", "--run", run_id, "--timeout", "0"],
            ["wait", "--for", inbox_id, "--timeout", "0"],
        ):
            reset()
            with self.subTest(cli_args=cli_args), \
                    patch.dict(os.environ, {**clean_base, "CODEX_THREAD_ID": codex_thread}, clear=True), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(0, sub.main(["--project", str(self.project), *cli_args]))
            self.assertTrue(marker.exists(), cli_args)
            saved = json.loads(marker.read_text(encoding="utf-8"))
            self.assertEqual({"schema": 1, "runId": run_id, "state": "done", "sessionId": lead_session},
                             {k: saved[k] for k in ("schema", "runId", "state", "sessionId")})

        # Parented run owned by the same leader also marks read when MORU_SESSION_ID is stripped.
        reset(status={**base_status, "parentSessionId": lead_session})
        with patch.dict(os.environ, {**clean_base, "CODEX_THREAD_ID": codex_thread}, clear=True), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(0, sub.main(["--project", str(self.project), "status", "--run-id", run_id]))
        self.assertTrue(marker.exists())

        # New sub-run requests from the verified leader populate parentSessionId even when MORU_SESSION_ID is stripped.
        reset()
        req = sub.request_sub_run(self.project, "agy", "check", wait_seconds=0,
                                  environ={**clean_base, "CODEX_THREAD_ID": codex_thread})
        written = json.loads((self.hq / "sub-requests" / f"{req['reqId']}.json").read_text(encoding="utf-8"))
        self.assertEqual(lead_session, written["parentSessionId"])

        # Negative controls: wrong/missing thread, explicit other MORU_SESSION_ID, sub-run env, conflicting runtime, stopped leader.
        negatives = [
            ("missing_thread_id", base_owner, {}),
            ("wrong_thread_id", base_owner, {"CODEX_THREAD_ID": "other-thread"}),
            ("explicit_other_moru_session", base_owner,
             {"MORU_SESSION_ID": "OTHER-SESSION", "CODEX_THREAD_ID": codex_thread}),
            ("sub_run_attempt_env", base_owner,
             {"CODEX_THREAD_ID": codex_thread, "MORU_HQ_ATTEMPT_RUN_ID": "hqrun-sub"}),
            ("sub_run_session_env", base_owner,
             {"CODEX_THREAD_ID": codex_thread, "MORU_SUB_RUN_SESSION_ID": "sub-sess"}),
            ("conflicting_runtime_env", base_owner,
             {"CODEX_THREAD_ID": codex_thread, "CLAUDE_CODE_SESSION_ID": "claude-child"}),
            ("stopped_leader", {**base_owner, "state": "stopped"}, {"CODEX_THREAD_ID": codex_thread}),
            ("missing_owner_conversation", {k: v for k, v in base_owner.items() if k != "conversationId"},
             {"CODEX_THREAD_ID": codex_thread}),
            ("wrong_owner_runtime", {**base_owner, "runtime": "claude"}, {"CODEX_THREAD_ID": codex_thread}),
        ]
        for label, owner, extra in negatives:
            reset(owner=owner)
            with self.subTest(negative=label), patch.dict(os.environ, {**clean_base, **extra}, clear=True), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(0, sub.main(["--project", str(self.project), "status", "--run-id", run_id]))
            self.assertFalse(marker.exists(), label)

    def test_isolation_is_recorded_and_defaults_to_worktree(self):
        default = sub.request_sub_run(self.project, "claude", "x", environ={}, wait_seconds=0)
        chosen = sub.request_sub_run(self.project, "codex", "x", environ={}, wait_seconds=0, isolation="readonly")
        folder = self.hq / "sub-requests"
        self.assertEqual("worktree", json.loads((folder / f"{default['reqId']}.json").read_text())["isolation"])
        self.assertEqual("readonly", json.loads((folder / f"{chosen['reqId']}.json").read_text())["isolation"])
        with self.assertRaises(ValueError):
            sub.request_sub_run(self.project, "claude", "x", environ={}, wait_seconds=0, isolation="sandbox")
        clean = {k: v for k, v in os.environ.items() if k not in HQ_ENV}
        with patch.dict("os.environ", clean, clear=True), patch("sys.stdin", io.StringIO("brief")), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = sub.main(["--project", str(self.project), "start", "--runtime", "agy", "--brief-file", "-",
                             "--wait", "0", "--isolation", "shared"])
        self.assertEqual(0, code)
        recorded = sorted(json.loads(p.read_text())["isolation"] for p in folder.glob("subreq-*.json"))
        self.assertEqual(["readonly", "shared", "worktree"], recorded)

    def test_operations_keep_authority_without_a_checkout(self):
        for options, isolation, route in (
            (dict(task_kind="ops"), "shared", "test"),
            (dict(task_kind="explore"), "readonly", None),
            (dict(task_kind="review", command="feature"), "worktree", "feature"),
            (dict(command="test", requested_effect="local_write"), "shared", "test"),
            (dict(requested_effect="destructive", approved_effect="destructive"), "shared", "cleanup"),
            (dict(command="analysis"), "readonly", "analysis"),
            (dict(task_kind="ops", command="bugfix"), "worktree", "bugfix"),
            (dict(task_kind="ops", requested_effect="git_write", approved_effect="git_write"), "worktree", None),
        ):
            with self.subTest(options=options):
                record = sub.request_sub_run(self.project, "codex", "Check the target", environ={}, emit=dict, **options)
                self.assertEqual((isolation, route), (record["isolation"], record.get("moruCommand")))
                if "requested_effect" in options:
                    self.assertEqual(record["requestedEffect"], options["requested_effect"])
        with self.assertRaisesRegex(ValueError, "requires explicit"):
            sub.request_sub_run(self.project, "codex", "Clear cache", task_kind="ops",
                                requested_effect="destructive", environ={}, emit=dict)

    def test_read_effect_overrides_default_worktree(self):
        result = sub.request_sub_run(self.project, "codex", "inspect", environ={}, wait_seconds=0,
                                     requested_effect="read", approved_effect="read")
        record = json.loads((self.hq / "sub-requests" / f"{result['reqId']}.json").read_text())
        self.assertEqual("readonly", record["isolation"])

    def test_cli_keeps_explicit_write_isolation_and_target(self):
        target = self.project / "external"
        target.mkdir()
        for isolation in ("shared", "worktree"):
            with self.subTest(isolation=isolation), patch.object(sys, "stdin", io.StringIO("Work")), \
                    redirect_stdout(io.StringIO()) as output:
                code = sub.main(["--project", str(self.project), "start", "--runtime", "codex",
                                 "--brief-file", "-", "--wait", "0", "--isolation", isolation,
                                 "--requested-effect", "git_write", "--approved-effect", "git_write",
                                 "--target", str(target)])
                self.assertEqual(0, code)
                req = json.loads(output.getvalue())["reqId"]
                record = json.loads((self.hq / "sub-requests" / f"{req}.json").read_text())
                self.assertEqual(isolation, record["isolation"])
                self.assertEqual(str(target), record["targetRepo"])
                self.assertEqual(str(self.project), record["requestingProject"])

    def test_cli_start_records_display(self):
        for flags, display in (([], "background"), (["--terminal"], "terminal")):
            with self.subTest(display=display):
                out = io.StringIO()
                with patch("sys.stdin", io.StringIO("brief")), redirect_stdout(out), redirect_stderr(io.StringIO()):
                    code = sub.main(["--project", str(self.project), "start", "--runtime", "claude",
                                     "--brief-file", "-", "--wait", "0", *flags])
                self.assertEqual(0, code)
                req_id = json.loads(out.getvalue())["reqId"]
                request = json.loads((self.hq / "sub-requests" / f"{req_id}.json").read_text())
                self.assertEqual(display, request["display"])

    def test_leader_and_cli_reserve_terminals_for_explicit_watch_requests(self):
        guide = (Path(sub.__file__).resolve().parents[1] / "common/skills/project-lead/SKILL.md").read_text()
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit) as stopped:
            sub.main(["start", "--help"])
        self.assertEqual(0, stopped.exception.code)
        for text in (out.getvalue(), guide):
            self.assertIn("owner explicitly asked to watch", " ".join(text.split()))
        self.assertIn("followup --run <RUN_ID>", guide)

    def test_cli_approval_continues_the_watched_run_without_requesting_a_new_terminal(self):
        self.inbox_item()
        folder = self._finished_sub_run(host="lab", view="terminal")
        with patch("sys.stdin", io.StringIO("Approved. Continue.")), redirect_stdout(io.StringIO()) as out:
            code = sub.main(["--project", str(self.project), "followup", "--run", "hqrun-a",
                             "--brief-file", "-", "--wait", "0"])
        self.assertEqual(0, code)
        request = json.loads((folder / f"{json.loads(out.getvalue())['reqId']}.json").read_text())
        self.assertEqual(("hqrun-a", "leadreq-h"), (request["previousRunId"], request["inboxId"]))
        self.assertNotIn("display", request)

    def test_cli_start_reads_the_brief_from_stdin(self):
        self.control_accepts(run_id="hqrun-cli")
        out = io.StringIO()
        with patch("sys.stdin", io.StringIO("brief text")), redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = sub.main(["--project", str(self.project), "start", "--runtime", "claude", "--brief-file", "-"])
        self.assertEqual(0, code)
        self.assertEqual("accepted", json.loads(out.getvalue())["state"])

    def test_explicit_terminal_wait_polls_after_acceptance(self):
        self.control_accepts(run_id="hqrun-cli")
        status = self.hq / "runs" / "hqrun-cli" / "status.json"
        sub._write_atomic(status, {"runId": "hqrun-cli", "state": "running"})
        update = threading.Timer(0.4, sub._write_atomic,
                                 args=(status, {"runId": "hqrun-cli", "state": "done"}))
        update.start()
        self.addCleanup(update.join)
        args = ["--project", str(self.project)]
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0, sub.main([*args, "wait", "--run", "hqrun-cli", "--timeout", "0"]))
            self.assertTrue(json.loads(out.getvalue())["timedOut"])
        with patch("sys.stdin", io.StringIO("brief")), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0, sub.main([*args, "start", "--runtime", "claude", "--terminal",
                                          "--brief-file", "-", "--wait", "3"]))
            self.assertEqual("done", json.loads(out.getvalue())["state"])

    def test_requester_task_and_project_are_recorded_and_absent_ids_omitted(self):
        result = sub.request_sub_run(self.project, "claude", "x", wait_seconds=0, environ={
            "MORU_PROJECT_ID": "proj-1", "MORU_TASK_ID": "task-env", "MORU_SESSION_ID": "sess-a"})
        request = json.loads((self.hq / "sub-requests" / f"{result['reqId']}.json").read_text())
        self.assertEqual(("proj-1", "task-env"), (request["moruProjectId"], request["moruTaskId"]))
        self.assertNotIn("parentHqRunId", request)
        bare = sub.request_sub_run(self.project, "claude", "x", wait_seconds=0,
                                   environ={"MORU_PROJECT_ID": "../bad id", "MORU_TASK_ID": ""})
        request = json.loads((self.hq / "sub-requests" / f"{bare['reqId']}.json").read_text())
        self.assertNotIn("moruProjectId", request)
        self.assertNotIn("moruTaskId", request)

    def test_hq_started_run_may_start_agy_and_grok(self):
        for name in HQ_ENV:
            for runtime in ("agy", "grok"):
                with self.subTest(env=name, runtime=runtime):
                    result = sub.request_sub_run(self.project, runtime, "x", wait_seconds=0,
                                                 environ={name: "hqrun-parent"})
                    request = json.loads((self.hq / "sub-requests" / f"{result['reqId']}.json").read_text())
                    self.assertEqual(runtime, request["runtime"])
                    self.assertEqual("hqrun-parent" if name == "MORU_HQ_ATTEMPT_RUN_ID" else None,
                                     request.get("parentHqRunId"))
                with self.subTest(env=name, runtime=runtime, cli=True), \
                        patch.dict("os.environ", {name: "hqrun-parent"}), patch("sys.stdin", io.StringIO("brief")), \
                        redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(0, sub.main(["--project", str(self.project), "start", "--runtime", runtime,
                                                  "--brief-file", "-", "--wait", "0"]))

    def test_hq_started_run_may_follow_up_agy_and_grok(self):
        for name in HQ_ENV:
            for runtime in ("agy", "grok"):
                with self.subTest(env=name, runtime=runtime):
                    self._finished_sub_run(runtime=runtime)
                    result = sub.request_followup(self.project, "hqrun-a", "next", wait_seconds=0,
                                                  environ={name: "hqrun-parent"})
                    request = json.loads((self.hq / "sub-requests" / f"{result['reqId']}.json").read_text())
                    self.assertEqual((runtime, "hqrun-a"), (request["runtime"], request["previousRunId"]))

    def test_hq_started_run_may_discuss_with_agy_and_grok(self):
        for name in HQ_ENV:
            with self.subTest(env=name):
                item = f"discussion-{name}"
                sub._write_atomic(self.hq / "lead-inbox" / f"{item}.json", {"id": item})
                runtimes = []

                def dispatch(project, runtime, prompt, **kwargs):
                    runtimes.append(runtime)
                    return {"reqId": str(len(runtimes))}

                with patch.dict("os.environ", {name: "hqrun-parent"}), \
                        patch.object(sub, "request_sub_run", side_effect=dispatch), \
                        patch.object(sub, "request_status", return_value={"state": "done", "summary": "a"}):
                    sub.discuss(self.project, item, "Which design?", ["agy", "grok"])
                self.assertEqual({"agy", "grok"}, set(runtimes))

    def test_hq_started_run_is_still_refused_a_bad_runtime_or_a_widened_effect(self):
        environ = {name: "hqrun-parent" for name in HQ_ENV}
        refused = (("gemini", {}, "runtime must be one of"),
                   ("agy", {"requested_effect": "git_write"}, "requires explicit --approved-effect"),
                   ("grok", {"requested_effect": "local_write", "approved_effect": "external_write"},
                    "cannot widen"),
                   ("agy", {"command": "review", "requested_effect": "local_write"}, "readonly sub run"))
        for runtime, options, message in refused:
            with self.subTest(runtime=runtime, **options), self.assertRaisesRegex(ValueError, message):
                sub.request_sub_run(self.project, runtime, "x", wait_seconds=0, environ=environ, **options)
        sub._write_atomic(self.hq / "lead-inbox" / "bad.json", {"id": "bad"})
        with patch.dict("os.environ", environ), self.assertRaisesRegex(ValueError, "distinct runtimes"):
            sub.discuss(self.project, "bad", "Which design?", ["agy", "gemini"])
        self.assertFalse((self.hq / "sub-requests").exists())
        self._finished_sub_run(runtime="agy")
        with self.assertRaisesRegex(ValueError, "cannot widen"):
            sub.request_followup(self.project, "hqrun-a", "next", wait_seconds=0, environ=environ,
                                 requested_effect="local_write", approved_effect="external_write")

    def test_live_delegation_status_preserves_precedence_and_read_order(self):
        import agent_lead_delegate as delegate

        folder = self.hq / "delegations"
        folder.mkdir(parents=True)
        parent = {"parentInboxId": "leadreq-parent"}
        other = {"parentInboxId": "leadreq-other"}
        records = {
            "delreq-z.json": {**parent, "to": "pending-target", "brief": "private brief"},
            "delreq-y.json": parent,
            "delreq-y.failed.json": {},
            "delreq-d.done.json": other,
            "delreq-d.processed.json": parent,
            "delreq-c.done.json": {},
            "delreq-c.processed.json": {**parent, "targetServiceId": "running-target"},
            "delreq-b.processed.json": other,
            "delreq-b.json": parent,
            "delreq-a.done.json": {**parent, "summary": "private summary"},
            "delreq-a.processed.json": {**other, "targetServiceId": "done-target"},
        }
        for name, record in records.items():
            (folder / name).write_text(json.dumps(record), encoding="utf-8")
        with patch.object(NativeProbe, "available", return_value=False), patch.object(
            sub, "_read", wraps=sub._read
        ) as read:
            expected = delegate.delegations(self.project, "leadreq-parent")
        self.assertEqual(
            [("delreq-a", "done"), ("delreq-c", "running"), ("delreq-z", "pending")],
            [(row["delId"], row["state"]) for row in expected],
        )
        self.assertEqual(expected[0]["serviceId"], "done-target")
        self.assertEqual(expected[0]["summary"], "private summary")
        self.assertEqual([call.args[0].name for call in read.call_args_list], [
            "delreq-a.done.json", "delreq-a.processed.json", "delreq-b.done.json", "delreq-b.processed.json",
            "delreq-c.done.json", "delreq-c.processed.json", "delreq-d.done.json",
            "delreq-z.done.json", "delreq-z.processed.json", "delreq-z.json",
        ])

    def test_delegation_complete_ids_skip_lower_records_and_uniform_batches_skip_probe(self):
        import agent_lead_delegate as delegate

        folder = self.hq / "delegations"
        folder.mkdir(parents=True)
        for name in ("a", "b"):
            (folder / f"delreq-{name}.done.json").write_text(json.dumps({
                "parentInboxId": "leadreq-parent", "serviceId": name, "childInboxId": f"child-{name}",
            }))
        with patch.object(NativeProbe, "available", return_value=False), \
                patch.object(NativeProbe, "request") as probe, patch.object(sub, "_read", wraps=sub._read) as read:
            matches = delegate.delegations(self.project, "leadreq-parent")
            self.assertEqual(["a", "b"], [row["serviceId"] for row in matches])
            self.assertEqual(["child-a", "child-b"], [row["childInboxId"] for row in matches])
            self.assertEqual([], delegate.delegations(self.project, "leadreq-other"))
            probe.assert_not_called()
            self.assertEqual([call.args[0].name for call in read.call_args_list],
                             ["delreq-a.done.json", "delreq-b.done.json"] * 2)

    def test_inbox_done_rejects_omitted_unfinished_delegation(self):
        import agent_lead_handoff as handoff

        self.inbox_item("leadreq-parent")
        folder = self.hq / "delegations"
        folder.mkdir()
        for name, record in {
            "a.done": {"parentInboxId": "leadreq-parent", "serviceId": "finished", "childInboxId": "child-a"},
            "b.processed": {"parentInboxId": "leadreq-parent", "targetServiceId": "pending"},
            "c": {"parentInboxId": "leadreq-other"},
        }.items():
            (folder / f"delreq-{name}.json").write_text(json.dumps(record))
        with patch.object(NativeProbe, "available", return_value=False):
            self.assertFalse(handoff.snapshot(self.project, "leadreq-parent")["finished"])
            with self.assertRaisesRegex(ValueError, "delegated projects have not finished yet: pending"):
                sub.mark_inbox_done(self.project, "leadreq-parent", summary="premature")
            self.assertFalse((self.hq / "lead-inbox/leadreq-parent.done.json").exists())

    def test_delegate_writes_request_waits_for_project_and_records_projects_on_inbox_done(self):
        import agent_lead_handoff as handoff
        self.inbox_item("leadreq-parent")
        del_dir = self.hq / "delegations"

        def control_accepts_delegation():
            for _ in range(200):
                reqs = [p for p in del_dir.glob("delreq-*.json")
                        if not p.name.endswith((".processed.json", ".failed.json", ".done.json"))] if del_dir.is_dir() else []
                if reqs:
                    req = reqs[0]
                    stem = req.name[:-len(".json")]
                    data = json.loads(req.read_text(encoding="utf-8"))
                    (del_dir / f"{stem}.processed.json").write_text(json.dumps({
                        "schema": 1, "delId": stem, "parentInboxId": data["parentInboxId"],
                        "targetServiceId": "Moru", "childInboxId": "leadreq-child-1",
                    }))
                    req.unlink()
                    return
                time.sleep(0.02)

        thread = threading.Thread(target=control_accepts_delegation)
        thread.start()
        self.addCleanup(thread.join)

        out = io.StringIO()
        with patch("sys.stdin", io.StringIO("앱 UI 수정해줘")), redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = sub.main(["--project", str(self.project), "delegate", "--for", "leadreq-parent",
                             "--to", "desktop", "--brief-file", "-", "--wait", "3"])
        self.assertEqual(0, code)
        accepted = json.loads(out.getvalue())
        self.assertEqual(("accepted", "Moru", "leadreq-child-1"),
                         (accepted["state"], accepted["serviceId"], accepted["childInboxId"]))

        # Cannot close parent as done while delegated project is still running
        with self.assertRaisesRegex(ValueError, "delegated projects have not finished yet"):
            sub.mark_inbox_done(self.project, "leadreq-parent", summary="끝")

        # wait_for observes running -> done when Moru Control writes <delId>.done.json
        del_id = accepted["delId"]

        def finish_child(_):
            (del_dir / f"{del_id}.done.json").write_text(json.dumps({
                "schema": 1, "delId": del_id, "parentInboxId": "leadreq-parent",
                "serviceId": "Moru", "childInboxId": "leadreq-child-1",
                "state": "done", "summary": "앱 UI 수정 완료",
            }))

        waited = handoff.wait_for(self.project, "leadreq-parent", timeout=60, poll=0, sleep=finish_child)
        self.assertTrue(waited["finished"])
        self.assertEqual("Moru", waited["projects"][0]["serviceId"])
        self.assertEqual("done", waited["projects"][0]["state"])
        self.assertEqual("앱 UI 수정 완료", waited["projects"][0]["summary"])

        # Now parent can close as done and delegation.projects is recorded
        closed = sub.mark_inbox_done(self.project, "leadreq-parent", summary="전체 완료")
        self.assertEqual(["Moru"], closed["delegation"]["projects"])
        done_doc = json.loads((self.hq / "lead-inbox" / "leadreq-parent.done.json").read_text(encoding="utf-8"))
        self.assertEqual({"runs": [], "sessions": [], "projects": ["Moru"]}, done_doc["delegation"])

    def test_safe_dir_refuses_symlinks_at_moru_hq_or_leaf_and_allows_real_dirs(self):
        with tempfile.TemporaryDirectory(prefix="agent-sub-run-outside-") as outside_raw:
            outside = Path(outside_raw)

            # 1) Symlinked .moru ancestor is refused before creating anything inside it.
            with tempfile.TemporaryDirectory(prefix="agent-sub-run-sym-moru-") as p1_raw:
                p1 = Path(p1_raw)
                (p1 / ".moru").symlink_to(outside)
                with self.assertRaisesRegex(ValueError, "refusing symlinked directory"):
                    sub._safe_dir(p1 / ".moru" / "hq" / "sub-requests")
                self.assertFalse((outside / "hq").exists())

            # 2) Symlinked .moru/hq ancestor is refused.
            with tempfile.TemporaryDirectory(prefix="agent-sub-run-sym-hq-") as p2_raw:
                p2 = Path(p2_raw)
                (p2 / ".moru").mkdir()
                (p2 / ".moru" / "hq").symlink_to(outside)
                with self.assertRaisesRegex(ValueError, "refusing symlinked directory"):
                    sub._safe_dir(p2 / ".moru" / "hq" / "sub-requests")
                self.assertFalse((outside / "sub-requests").exists())

            # 3) Symlinked leaf directory is refused.
            with tempfile.TemporaryDirectory(prefix="agent-sub-run-sym-leaf-") as p3_raw:
                p3 = Path(p3_raw)
                (p3 / ".moru" / "hq").mkdir(parents=True)
                (p3 / ".moru" / "hq" / "sub-requests").symlink_to(outside)
                with self.assertRaisesRegex(ValueError, "refusing symlinked directory"):
                    sub._safe_dir(p3 / ".moru" / "hq" / "sub-requests")

            # 4) Normal non-symlinked .moru/hq/sub-requests succeeds even under macOS /var -> /private/var tmpdir.
            with tempfile.TemporaryDirectory(prefix="agent-sub-run-real-") as p4_raw:
                p4 = Path(p4_raw)
                created = sub._safe_dir(p4 / ".moru" / "hq" / "sub-requests")
                self.assertTrue(created.is_dir() and not created.is_symlink())


if __name__ == "__main__":
    unittest.main()
