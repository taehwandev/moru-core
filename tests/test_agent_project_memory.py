"""Captured project memory is recalled at once, and corrected by replace, retire and expiry."""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from agent_project_memory import (  # noqa: E402
    _capture as capture,
    _digest,
    _main as main,
    _recall as recall,
    _retire as retire,
    recall_lines,
)
import agent_project_memory  # noqa: E402


class ProjectMemoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name)
        state_home = mock.patch.dict(os.environ, {"MORU_STATE_HOME": str(self.project / "state-home")})
        state_home.start()
        self.addCleanup(state_home.stop)
        self.review_on = (date.today() + timedelta(days=30)).isoformat()

    def candidate(self, body: str = "Use the checked contract before changing the adapter.",
                  scope: str = "task", **extra: str) -> dict:
        return capture(self.project, body=body, source="design note",
                       scope=scope, review_on=self.review_on, **extra)

    def _path(self, record: dict) -> Path:
        return next((self.project / "state-home/project-memory").glob(f'*/{record["id"]}.json'))

    def test_store_recall_selects_raw_rows_and_declines_cli_pairs(self):
        record = self.candidate()
        with mock.patch("support.native_memory.store_profile") as probe:
            probe.return_value = {"items": []}
            self.assertEqual(recall(self.project, "task", request="a", target_summary="b",
                                    target_paths=("c", "d")), [])
            parts = probe.call_args.kwargs["context"]
            self.assertEqual(parts, ["a", "b", "c", "d"])
            self.assertEqual(" ".join(parts), "a b c d")
            self.assertIs(probe.call_args.kwargs["raw"], True)
            probe.return_value = {"items": [[record, {}]]}
            self.assertEqual(recall(self.project, "task"), [record])
            probe.reset_mock()
            self.assertIs(recall(self.project, "task", records=[record])[0], record)
            probe.assert_not_called()

    def test_store_context_respects_projection_budget_and_preloaded_records(self):
        record = self.candidate("한글")
        expected = agent_project_memory._recall_lines_reference(self.project, "task", records=[record])
        with mock.patch("support.native_memory.store_profile") as probe:
            probe.return_value = {"lines": expected[1:]}
            self.assertEqual(recall_lines(self.project, "task"), expected)
            self.assertEqual(probe.call_args.args[0], "context")
            self.assertNotIn("records", probe.call_args.kwargs)
            probe.return_value = {"lines": []}
            self.assertEqual(recall_lines(self.project, "task"), [])
            probe.reset_mock()
            self.assertEqual(recall_lines(self.project, "task", records=[record]), expected)
            probe.assert_not_called()
            for bad in ("- {}", "- invalid", expected[1] + " ", "- " + "x" * 1000001):
                probe.return_value = {"lines": [bad]}
                self.assertEqual(recall_lines(self.project, "task"), expected)

    def test_capture_is_recalled_without_approval(self) -> None:
        record = self.candidate()
        self.assertEqual("active", record["status"])
        self.assertEqual([record["id"]], [item["id"] for item in recall(self.project, "task")])
        self.assertEqual([], recall(self.project, "review"))
        header = recall_lines(self.project, "task")[0]
        self.assertIn("agent-written reference", header)
        self.assertIn("current request, repo rules and source evidence prevail", header)

    def test_expired_and_retired_records_are_not_recalled(self) -> None:
        record = self.candidate()
        self.assertEqual([], recall(self.project, "task", today=date.fromisoformat(self.review_on)))
        retire(self.project, record["id"])
        self.assertEqual([], recall(self.project, "task"))

    def test_replace_retires_the_old_record(self) -> None:
        old = self.candidate("Old advice")
        new = self.candidate("Corrected advice", replaces=old["id"])
        self.assertEqual(old["id"], new["replaces"])
        self.assertEqual([new["id"]], [item["id"] for item in recall(self.project, "task")])
        stored = json.loads(self._path(old).read_text(encoding="utf-8"))
        self.assertEqual(("retired", new["id"]), (stored["status"], stored["replaced_by"]))

    def test_recall_shows_what_a_replacement_superseded(self) -> None:
        old = self.candidate("Use React for the settings page" + " x" * 100)
        new = self.candidate("Use Vue for the settings page", replaces=old["id"])
        plain = self.candidate("Unrelated advice")
        shown = {item["id"]: item for item in
                 (json.loads(line[2:]) for line in recall_lines(self.project, "task")[1:])}
        self.assertTrue(shown[new["id"]]["previously"].startswith("Use React"))
        self.assertLessEqual(len(shown[new["id"]]["previously"]), 160)
        self.assertNotIn("previously", shown[plain["id"]])
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            main(["--project", str(self.project), "recall", "--scope", "task"])
        cli = {item["id"]: item for item in json.loads(buffer.getvalue())}
        self.assertTrue(cli[new["id"]]["previously"].startswith("Use React"))

    def test_history_lists_the_whole_chain_from_any_member_without_writing(self) -> None:
        first = self.candidate("First advice")
        second = self.candidate("Second advice", replaces=first["id"])
        third = self.candidate("Third advice", replaces=second["id"])
        store = self._path(first).parent
        before = {path.name: path.read_bytes() for path in store.iterdir()}
        for member in (first, second, third):
            with self.subTest(member=member["body"]):
                buffer = io.StringIO()
                with redirect_stdout(buffer):
                    self.assertEqual(0, main(["--project", str(self.project), "history", member["id"]]))
                chain = json.loads(buffer.getvalue())
                self.assertEqual([third["id"], second["id"], first["id"]], [r["id"] for r in chain])
                self.assertEqual(["active", "retired", "retired"], [r["status"] for r in chain])
        self.assertEqual(before, {path.name: path.read_bytes() for path in store.iterdir()})
        with self.assertRaisesRegex(ValueError, "missing or invalid"):
            agent_project_memory._history(self.project, "0123456789abcdef")

    def test_history_survives_a_broken_or_cyclic_chain(self) -> None:
        first = self.candidate("First advice")
        second = self.candidate("Second advice", replaces=first["id"])
        self._path(first).unlink()
        self.assertEqual([second["id"]],
                         [r["id"] for r in agent_project_memory._history(self.project, second["id"])])
        loop = {"id": "a" * 16, "status": "retired", "body": "a", "source": "s",
                "created_at": "t", "replaces": "b" * 16, "replaced_by": "b" * 16}
        other = {**loop, "id": "b" * 16, "replaces": "a" * 16, "replaced_by": "a" * 16}
        with mock.patch("agent_project_memory._existing"), \
                mock.patch("agent_project_memory.scan_records", return_value=([loop, other], 0)):
            self.assertEqual(2, len(agent_project_memory._history(self.project, "a" * 16)))

    def test_library_history_uses_store_once_and_falls_back_on_private_fields(self):
        first = self.candidate("original")
        expected = agent_project_memory._history_fields(first)
        with mock.patch("support.native_memory.store_profile") as probe:
            probe.return_value = {"items": [expected]}
            with mock.patch.object(agent_project_memory, "_history_reference",
                                   side_effect=AssertionError("unexpected reference traversal")):
                result = agent_project_memory._history(self.project, first["id"])
            self.assertIs(result[0], expected)
            probe.assert_called_once()
            probe.return_value = {"items": [dict(expected, digest="private")]}
            self.assertEqual(agent_project_memory._history(self.project, first["id"]), [expected])
            probe.reset_mock()
            probe.return_value = None
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["--project", str(self.project), "history", first["id"]]), 0)
            probe.assert_called_once()

    def test_history_store_output_requires_bounded_unique_projected_rows(self):
        from support.native_memory import store_items
        row = {"id": "a", "body": "original"}
        with mock.patch("support.native_memory.NativeProbe.request") as probe:
            for render in (True, False):
                def read(rows):
                    probe.return_value = {"text": json.dumps(rows)} if render else {"items": rows}
                    return store_items("history", self.project, record_id="a",
                                       fields=("id", "body"), render=render)
                self.assertEqual(read([row]), json.dumps([row]) if render else [row])
                for invalid in ([], [row, row], [dict(row, digest="hidden")],
                                [dict(row, id=str(i)) for i in range(21)]):
                    self.assertIsNone(read(invalid))

    def test_history_follows_a_replacement_after_its_predecessor_retire_fails(self) -> None:
        first = self.candidate("First advice")
        with mock.patch("agent_project_memory._retire", side_effect=OSError("interrupted retire")):
            with self.assertRaises(OSError):
                self.candidate("Second advice", replaces=first["id"])
        second = recall(self.project, "task")[0]
        third = self.candidate("Third advice", replaces=second["id"])
        store = self._path(first).parent
        before = {path.name: path.read_bytes() for path in store.iterdir()}
        recalled_before = recall(self.project, "task")
        for member in (first, second, third):
            with self.subTest(member=member["body"]):
                buffer = io.StringIO()
                with redirect_stdout(buffer):
                    self.assertEqual(0, main(["--project", str(self.project), "history", member["id"]]))
                self.assertEqual([third["id"], second["id"], first["id"]],
                                 [record["id"] for record in json.loads(buffer.getvalue())])
        self.assertEqual(before, {path.name: path.read_bytes() for path in store.iterdir()})
        self.assertEqual(recalled_before, recall(self.project, "task"))

    def test_replacement_hides_the_old_record_even_before_its_retire_lands(self) -> None:
        old = self.candidate("Old advice")
        with mock.patch("agent_project_memory._retire"):
            new = self.candidate("Corrected advice", replaces=old["id"])
        self.assertEqual([new["id"]], [item["id"] for item in recall(self.project, "task")])

    def test_interrupted_predecessor_never_returns_after_later_corrections(self) -> None:
        old = self.candidate("Invalidated advice")
        with mock.patch("agent_project_memory._retire", side_effect=OSError("interrupted retire")):
            with self.assertRaises(OSError):
                self.candidate("Corrected advice", replaces=old["id"])
        replacement = recall(self.project, "task")[0]
        latest = self.candidate("Latest correction", replaces=replacement["id"])
        self.assertEqual([latest["id"]], [item["id"] for item in recall(self.project, "task")])
        retire(self.project, latest["id"])
        before = {p.name: p.read_bytes() for p in self._path(old).parent.iterdir()}
        self.assertEqual([], recall(self.project, "task"))
        self.assertEqual([], recall_lines(self.project, "task", request="Invalidated advice"))
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(0, main(["--project", str(self.project), "recall", "--scope", "task",
                                      "--request", "Invalidated advice"]))
        self.assertEqual([], json.loads(output.getvalue()))
        self.assertEqual(before, {p.name: p.read_bytes() for p in self._path(old).parent.iterdir()})

    def test_retired_or_expired_replacement_does_not_restore_interrupted_predecessor(self) -> None:
        for ended in ("retired", "expired"):
            with self.subTest(ended=ended):
                old = capture(self.project, body="Invalidated advice", source="design note", scope="task",
                              review_on=(date.today() + timedelta(days=60)).isoformat())
                with mock.patch("agent_project_memory._retire"):
                    new = self.candidate("Corrected advice", replaces=old["id"])
                if ended == "retired":
                    retire(self.project, new["id"])
                    self.assertEqual([], recall(self.project, "task"))
                else:
                    self.assertEqual([], recall(self.project, "task", today=date.fromisoformat(self.review_on)))
                retire(self.project, old["id"])

    def test_replacing_an_unknown_record_writes_nothing(self) -> None:
        with self.assertRaisesRegex(ValueError, "missing or invalid"):
            self.candidate(replaces="0123456789abcdef")
        self.assertEqual([], recall(self.project, "task"))

    def test_records_from_the_former_review_step_stay_recallable(self) -> None:
        record = self.candidate()
        path = self._path(record)
        for status in ("pending", "approved"):
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["status"] = status
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.subTest(status=status):
                self.assertEqual([record["id"]], [item["id"] for item in recall(self.project, "task")])

    def test_approve_is_a_no_op_alias(self) -> None:
        record = self.candidate()
        before = self._path(record).read_bytes()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(0, main(["--project", str(self.project), "approve", record["id"],
                                      "--digest", record["digest"]]))
        self.assertEqual(before, self._path(record).read_bytes())

    def test_approve_missing_probe_preserves_cli_error_without_a_second_lookup(self) -> None:
        args = ["--project", str(self.project), "approve", "0123456789abcdef"]
        reference, native = io.StringIO(), io.StringIO()
        with redirect_stderr(reference), self.assertRaises(SystemExit) as baseline:
            main(args)
        with mock.patch("support.native_probe_transport.NativeProbe.request", return_value={"missing": True}) as request:
            with mock.patch.object(agent_project_memory, "_existing", side_effect=AssertionError):
                with redirect_stderr(native), self.assertRaises(SystemExit) as projected:
                    main(args)
        self.assertEqual(2, baseline.exception.code)
        self.assertEqual(baseline.exception.code, projected.exception.code)
        self.assertEqual("project memory: memory record is missing or invalid\n", native.getvalue())
        self.assertEqual(reference.getvalue(), native.getvalue())
        self.assertEqual(("--memory-probe", "store-approve"), request.call_args.args[:2])
        request.assert_called_once()

    def test_consolidate_is_read_only(self) -> None:
        old = self.candidate("Old advice")
        with mock.patch("agent_project_memory._retire"):
            self.candidate("Old advice", replaces=old["id"])
        store = self._path(old).parent
        (store / "0123456789abcdef.json").write_text("{broken", encoding="utf-8")
        before = {path.name: path.read_bytes() for path in store.iterdir()}
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(0, main(["--project", str(self.project), "consolidate"]))
        self.assertEqual(before, {path.name: path.read_bytes() for path in store.iterdir()})
        report = json.loads(output.getvalue())
        self.assertEqual([old["id"]], [item["id"] for item in report["unfinished_replacements"]])
        self.assertEqual(1, len(report["duplicate_groups"]))
        self.assertEqual(1, report["unreadable"])

    def test_consolidate_refuses_a_negative_window(self) -> None:
        with self.assertRaises(SystemExit) as raised, mock.patch("sys.stderr", io.StringIO()):
            main(["--project", str(self.project), "consolidate", "--within-days", "-1"])
        self.assertEqual(2, raised.exception.code)

    def test_changed_content_fails_closed(self) -> None:
        record = self.candidate()
        path = self._path(record)
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["body"] = "Changed on disk"
        path.write_text(json.dumps(payload), encoding="utf-8")
        self.assertEqual([], recall(self.project, "task"))
        payload["digest"] = _digest(payload)
        path.write_text(json.dumps(payload), encoding="utf-8")
        self.assertEqual(1, len(recall(self.project, "task")))

    def test_recall_is_bounded_and_project_local(self) -> None:
        for number in range(5):
            self.candidate(f"Guidance {number}", scope="all")
        lines = recall_lines(self.project, "task")
        self.assertEqual(4, len(lines))
        self.assertTrue(all("Guidance" in line for line in lines[1:]))
        self.assertEqual([], recall(self.project / "another-project", "task"))

    def test_route_records_come_first_and_an_oversized_record_is_skipped(self) -> None:
        def record(body: str, scope: str, days: int) -> dict:
            review_on = (date.today() + timedelta(days=days)).isoformat()
            return capture(self.project, body=body, source="note", scope=scope, review_on=review_on)

        general = record("G" * 450, "all", 10)
        task = record("T" * 450, "task", 40)
        oversized = record("O" * 450, "all", 11)
        short = record("Short guidance.", "all", 12)
        lines = recall_lines(self.project, "task")[1:]
        self.assertEqual([task["id"], general["id"], short["id"]],
                         [json.loads(line[2:])["id"] for line in lines])
        self.assertNotIn(oversized["id"], "".join(lines))

    def test_relevant_general_memory_precedes_unrelated_route_memory(self) -> None:
        for number in range(4):
            self.candidate(f"Billing policy {number}")
        useful = self.candidate("Check retry_queue before changing its dispatcher.", scope="all")
        records = recall(self.project, "task", request="Fix retry_queue dispatcher")
        self.assertEqual(useful["id"], records[0]["id"])
        lines = recall_lines(self.project, "task", request="Fix retry_queue dispatcher")
        self.assertEqual(useful["id"], json.loads(lines[1][2:])["id"])
        self.assertEqual(2, len(lines))

    def test_each_query_input_affects_ranking(self) -> None:
        self.candidate("Unrelated guidance", scope="task")
        useful = self.candidate("Check src/dispatch/retry_queue.py before editing.", scope="all")
        for context in ({"request": "RETRY_QUEUE"},
                        {"target_summary": "dispatch"},
                        {"target_paths": ("src/dispatch/retry_queue.py",)},
                        {"target_paths": (str(self.project / "src/dispatch/retry_queue.py"),)}):
            with self.subTest(context=context):
                self.assertEqual(useful["id"], recall(self.project, "task", **context)[0]["id"])

    def test_exact_path_and_module_matches_outweigh_generic_words(self) -> None:
        generic = self.candidate("Fix dispatcher worker errors failed slow", scope="task")
        useful = self.candidate("Check src/dispatch/retry_queue.py.", scope="all")
        for request in ("Fix dispatcher worker errors failed slow src/dispatch/retry_queue.py",
                        "Fix dispatcher worker errors failed slow retry_queue"):
            with self.subTest(request=request):
                self.assertEqual([useful["id"], generic["id"]],
                                 [r["id"] for r in recall(self.project, "task", request=request)])

    def test_a_shared_path_prefix_does_not_outrank_the_matching_record(self) -> None:
        # Every Android source path starts with the same seven directories; that
        # prefix used to score 55 against 20 for the record about the work.
        base = "app/src/main/java/com/example/shop"
        for name in ("data/dto/FeedData.kt", "data/api/FeedApi.kt"):
            self.candidate(f"Keep {base}/{name} fields nullable", scope="task")
        useful = self.candidate("Profile screen crash comes from a null nickname; guard ProfileScreen",
                                scope="all")
        request = f"Fix crash in profile screen {base}/ui/profile/ProfileScreen.kt"
        self.assertEqual(useful["id"], recall(self.project, "task", request=request)[0]["id"])
        self.assertEqual(useful["id"], recall(
            self.project, "task", target_paths=(f"{base}/ui/profile/ProfileScreen.kt",))[0]["id"])

    def test_shared_nearest_directories_do_not_outrank_the_matching_record(self) -> None:
        # Files directly under `src/main/kotlin` share both nearest directories;
        # giving those the module weight scored 18 against 12 for the right one.
        self.candidate("Keep src/main/kotlin/FeedData.kt fields nullable", scope="task")
        useful = self.candidate("Profile screen crash comes from a null nickname; guard ProfileScreen",
                                scope="all")
        request = "Fix crash in profile screen src/main/kotlin/ProfileScreen.kt"
        self.assertEqual(useful["id"], recall(self.project, "task", request=request)[0]["id"])

    def test_korean_particles_still_match_the_stem(self) -> None:
        self.candidate("피드 목록 페이지 캐시 유지", scope="task")
        useful = self.candidate("프로필 화면에서 닉네임 null 크래시", scope="all")
        for request in ("프로필은 왜 죽나", "프로필을 고쳐줘", "프로필에서는 왜 죽나", "화면 크래시"):
            with self.subTest(request=request):
                self.assertEqual(useful["id"], recall(self.project, "task", request=request)[0]["id"])
        # The stem keeps two syllables, so a two-syllable word is never cut to one.
        self.assertIn("아이", agent_project_memory._terms("아이")[0])
        self.assertNotIn("아", agent_project_memory._terms("아이")[0])

    def test_shorter_korean_particle_matches_when_longer_candidate_is_too_short(self) -> None:
        self.candidate("결제 정책", scope="task")
        useful = self.candidate("아이 차이", scope="all")
        for request in ("아이랑", "차이랑"):
            with self.subTest(request=request):
                self.assertEqual(useful["id"], recall(self.project, "task", request=request)[0]["id"])

    @mock.patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"})
    def test_source_context_reuses_ranking_and_checks_paths_before_hashing(self):
        self.tracked_source()
        old = self.candidate("previous advice")
        current = self.candidate("updated", replaces=old["id"], source_paths=("src/queue.py",))
        expected = agent_project_memory._recall_lines_reference(self.project, "task")
        packet = {"selected": [current], "previous": {old["id"]: old["body"]}}
        with mock.patch("support.native_memory.store_profile", return_value=packet) as probe, \
                mock.patch("support.native_memory.NativeMemory.files",
                           side_effect=AssertionError("duplicate scan")):
            self.assertEqual(recall_lines(self.project, "task"), expected)
            self.assertIs(probe.call_args.kwargs["evidence"], True)
        bad = dict(current, source_files=[{"path": "../outside", "blob": "a" * 40}])
        with mock.patch("support.native_memory.store_profile",
                        return_value={"selected": [bad], "previous": {}}):
            self.assertEqual(recall_lines(self.project, "task"), expected)

    def test_preloaded_evidence_reuses_indices_and_declines_crossed_source_lines(self):
        from support.native_probe_transport import NativeProbe
        self.tracked_source()
        record = self.candidate("evidence", source_paths=("src/queue.py",))
        records = [record]
        expected = agent_project_memory._recall_lines_reference(self.project, "task", records=records)
        plain = {key: record[key] for key in ("id", "body", "source", "review_on")}
        with mock.patch.object(NativeProbe, "available", return_value=True), \
                mock.patch.object(NativeProbe, "request", return_value={"indices": [0]}) as probe, \
                mock.patch("support.native_memory_status.NativeMemoryStatus.evaluate", return_value=None), \
                mock.patch("agent_project_memory._source_blob", return_value=record["source_files"][0]["blob"]):
            with mock.patch.object(agent_project_memory, "_recall_reference", side_effect=AssertionError("replay")):
                self.assertEqual(recall_lines(self.project, "task", records=records), expected)
            probe.assert_called_once()
            self.assertIs(probe.call_args.args[2]["indexed"], True)
            for bad in ({"indices": [0, 0]}, {"indices": [True]}, {"indices": [1]},
                        {"lines": ["- " + json.dumps(plain)]}, None):
                probe.return_value = bad
                self.assertEqual(recall_lines(self.project, "task", records=records), expected)

    def test_one_recall_hashes_each_source_file_once(self) -> None:
        files = tuple(f"src/f{number}.py" for number in range(4))
        for path in files:
            self.tracked_source(path)
        for number in range(5):
            self.candidate("long " * 95 + str(number), scope="all", source_paths=files)
        self.candidate("short", scope="all", source_paths=files)
        with mock.patch("agent_project_memory._source_blob",
                        wraps=agent_project_memory._source_blob) as hashed:
            lines = recall_lines(self.project, "task")
        self.assertEqual(len(files), hashed.call_count)
        self.assertGreaterEqual(len(lines), 2)
        with mock.patch("agent_project_memory._source_blob",
                        wraps=agent_project_memory._source_blob) as hashed, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(0, main(["--project", str(self.project), "recall", "--scope", "task"]))
        self.assertEqual(len(files), hashed.call_count)

    def test_relevance_never_revives_ineligible_memories(self) -> None:
        foreign = self.candidate("retry_queue", scope="review")
        retired = self.candidate("retry_queue")
        retire(self.project, retired["id"])
        old = self.candidate("retry_queue")
        replacement = self.candidate("Use the current retry_queue contract", replaces=old["id"])
        expired = capture(self.project, body="retry_queue", source="note", scope="all",
                          review_on=(date.today() + timedelta(days=1)).isoformat())
        result = recall(self.project, "task", today=date.today() + timedelta(days=1), request="retry_queue")
        self.assertEqual([replacement["id"]], [r["id"] for r in result])
        self.assertTrue({foreign["id"], retired["id"], old["id"], expired["id"]}.isdisjoint(
            {r["id"] for r in result}))

    def test_context_free_and_positive_ties_keep_legacy_order(self) -> None:
        general = self.candidate("Same advice", scope="all")
        task = self.candidate("Same advice", scope="task")
        before = [task["id"], general["id"]]
        for request in ("", "same advice", "same " * 10):
            self.assertEqual(before, [r["id"] for r in recall(self.project, "task", request=request)])
        self.assertEqual([], recall(self.project, "task", request="unrelated"))

    def tracked_source(self, path: str = "src/queue.py") -> Path:
        subprocess.run(["git", "init", "-q", "--object-format=sha1", str(self.project)], check=True)
        file = self.project / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("original\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.project), "add", "--", path], check=True)
        return file

    def test_source_blob_tracks_uncommitted_changes_and_is_read_only(self) -> None:
        source = self.tracked_source()
        source.write_text("capture dirty bytes\n", encoding="utf-8")
        record = self.candidate(source_paths=("src/queue.py",))
        expected = subprocess.run(["git", "-C", str(self.project), "hash-object", "--no-filters",
                                   "src/queue.py"], capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual([{"path": "src/queue.py", "blob": expected}], record["source_files"])
        store_before = self._path(record).read_bytes()
        index_before = (self.project / ".git/index").read_bytes()
        self.assertEqual("unchanged", json.loads(recall_lines(self.project, "task")[1][2:])["source_status"])
        source.write_text("changed again\n", encoding="utf-8")
        payload = json.loads(recall_lines(self.project, "task")[1][2:])
        self.assertEqual("changed", payload["source_status"])
        self.assertEqual(["src/queue.py"], payload["unverified_sources"])
        self.assertIn("verify before use", payload["warning"])
        self.assertEqual(record["id"], payload["id"])
        self.assertEqual(store_before, self._path(record).read_bytes())
        self.assertEqual(index_before, (self.project / ".git/index").read_bytes())
        source.write_text("capture dirty bytes\n", encoding="utf-8")
        self.assertNotIn("warning", json.loads(recall_lines(self.project, "task")[1][2:]))

    def test_unavailable_sources_are_marked_instead_of_silently_trusted(self) -> None:
        source = self.tracked_source()
        self.candidate(source_paths=("src/queue.py",))
        source.unlink()
        payload = json.loads(recall_lines(self.project, "task")[1][2:])
        self.assertEqual("unavailable", payload["source_status"])
        self.assertIn("verify before use", payload["warning"])
        source.symlink_to(self.project / "state-home")
        self.assertEqual("unavailable", json.loads(recall_lines(self.project, "task")[1][2:])["source_status"])

    def test_git_filters_do_not_hide_worktree_byte_changes(self) -> None:
        source = self.tracked_source()
        (self.project / ".gitattributes").write_text("*.py text\n", encoding="utf-8")
        source.write_bytes(b"line\r\n")
        record = self.candidate(source_paths=("src/queue.py",))
        raw = b"line\r\n"
        expected = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        self.assertEqual(expected, record["source_files"][0]["blob"])
        source.write_bytes(b"line\n")
        self.assertEqual("changed", json.loads(recall_lines(self.project, "task")[1][2:])["source_status"])

    def test_git_failure_is_unavailable_and_legacy_records_keep_their_shape(self) -> None:
        self.tracked_source()
        record = self.candidate(source_paths=("src/queue.py",))
        with mock.patch("agent_project_memory.subprocess.run", side_effect=OSError("Git unavailable")):
            payload = json.loads(recall_lines(self.project, "task", records=[record])[1][2:])
        self.assertEqual("unavailable", payload["source_status"])
        legacy = self.candidate()
        payload = json.loads(recall_lines(self.project, "task", records=[legacy])[1][2:])
        self.assertEqual({"id", "body", "source", "review_on"}, set(payload))

    def test_evidence_paths_participate_in_relevance(self) -> None:
        self.tracked_source()
        self.candidate("Other advice")
        useful = self.candidate("File-specific guidance", scope="all", source_paths=("src/queue.py",))
        self.assertEqual(useful["id"], recall(self.project, "task", target_paths=("src/queue.py",))[0]["id"])

    def test_source_metadata_is_validated_and_digest_protected(self) -> None:
        self.tracked_source()
        record = self.candidate(source_paths=("src/queue.py",))
        path = self._path(record)
        original = json.loads(path.read_text(encoding="utf-8"))
        for files in ([{"path": "src/queue.py", "blob": "0" * 40}], [],
                      [{"path": "../queue.py", "blob": "0" * 40}],
                      [{"path": "src/queue.py", "blob": "invalid"}], "invalid"):
            payload = {**original, "source_files": files}
            if files != [{"path": "src/queue.py", "blob": "0" * 40}]:
                payload["digest"] = _digest(payload)
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.subTest(files=files):
                self.assertEqual([], recall(self.project, "task"))

    def test_capture_rejects_unsafe_or_untracked_sources_without_store_writes(self) -> None:
        self.tracked_source()
        (self.project / "untracked.py").write_text("private\n", encoding="utf-8")
        (self.project / "link.py").symlink_to(self.project / "src/queue.py")
        (self.project / "link-dir").symlink_to(self.project / "src", target_is_directory=True)
        for paths in (("../outside.py",), (str(self.project / "src/queue.py"),),
                      ("untracked.py",), ("missing.py",), ("link.py",),
                      ("link-dir/queue.py",), (".git/config",), ("src/queue.py",) * 5):
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                self.candidate(source_paths=paths)
        self.assertEqual([], recall(self.project, "task"))

    def test_multiple_sources_and_payload_budget_include_warnings(self) -> None:
        first = self.tracked_source()
        second = self.tracked_source("src/worker.py")
        record = self.candidate(source_paths=("src/queue.py", "src/worker.py", "src/queue.py"))
        self.assertEqual(2, len(record["source_files"]))
        first.write_text("new\n", encoding="utf-8")
        second.unlink()
        for number in range(5):
            self.candidate("Other advice " + str(number), scope="all")
        lines = recall_lines(self.project, "task", target_paths=("src/queue.py",))[1:]
        self.assertLessEqual(len(lines), 3)
        self.assertLessEqual(sum(len(line[2:]) for line in lines), 1200)
        payload = json.loads(lines[0][2:])
        self.assertEqual("changed", payload["source_status"])
        self.assertEqual(["src/queue.py", "src/worker.py"], payload["unverified_sources"])

    def test_role_domain_recall_is_exact_bounded_and_checks_current_bytes(self):
        source = self.tracked_source()
        cli = ["--project", str(self.project)]
        scope = ["--role", "reviewer", "--domain", "queue"]

        def invoke(*args, body="Queue guidance"):
            output = io.StringIO()
            with redirect_stdout(output), mock.patch("sys.stdin", io.StringIO(body)):
                self.assertEqual(0, main([*cli, *args]))
            return output.getvalue()

        capture_args = ["capture", "--source", "tests", "--review-on", self.review_on,
                        "--source-path", "src/queue.py"]
        for n in range(5):
            record = json.loads(invoke(*capture_args, *scope, body=f"Queue {n}"))
        self.assertEqual(record, json.loads(invoke(*capture_args, *scope, body="Queue 4")))
        self.assertEqual("rd_reviewer_queue", record["scope"])
        self.assertEqual("project: tests", record["source"])
        invoke(*capture_args, "--scope", "all", body="Unrelated")
        for n in range(3):
            invoke(*capture_args, *scope[:-1], "long", body=str(n) + "x" * 499)
        self.assertEqual(2, len(json.loads(invoke("recall", *scope[:-1], "long"))))
        result = invoke("recall", *scope)
        self.assertEqual(3, len(json.loads(result)))
        self.assertLessEqual(len(result.strip()), 1200)
        self.assertNotIn("source_files", result)
        for args in (["--role", "dev", "--domain", "queue"], [*scope[:-1], "other"],
                     [*scope, "--request", "nohits"]):
            self.assertEqual([], json.loads(invoke("recall", *args)))
        with redirect_stderr(io.StringIO()):
            for args in (scope[:2], [*scope, "--scope", "all"], [*scope, "--analysis-question", "why"]):
                with self.assertRaises(SystemExit):
                    invoke("recall", *args)
            for args in (capture_args[:-2], [*capture_args, "--source", "Claude Auto-Memory"],
                         [*capture_args, "--source", "~/.claude/projects/demo/memory/MEMORY.md"]):
                with self.assertRaises(SystemExit):
                    invoke(*args, *scope)
            with self.assertRaises(SystemExit):
                invoke(*capture_args, *scope[:-1], "other", "--replaces", record["id"])
        source.write_text("changed")
        self.assertEqual([], json.loads(invoke("recall", *scope)))

    def test_cli_capture_and_recall_pass_context_and_source_options(self) -> None:
        self.tracked_source()
        self.candidate("Unrelated advice")
        output = io.StringIO()
        with redirect_stdout(output), mock.patch("sys.stdin", io.StringIO("Queue guidance")):
            self.assertEqual(0, main(["--project", str(self.project), "capture", "--source", "note",
                                      "--scope", "all", "--review-on", self.review_on,
                                      "--source-path", "src/queue.py"]))
        captured = json.loads(output.getvalue())
        for args in (["--request", "queue"], ["--target-summary", "queue"],
                     ["--target-path", "src/queue.py"]):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(0, main(["--project", str(self.project), "recall", "--scope", "task", *args]))
            self.assertEqual(captured["id"], json.loads(output.getvalue())[0]["id"])
            self.assertEqual("unchanged", json.loads(output.getvalue())[0]["source_status"])

    def test_symlink_store_is_refused(self) -> None:
        outside = self.project / "outside"
        outside.mkdir()
        state = self.project / "state-home"
        state.mkdir()
        (state / "project-memory").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.candidate()

    def test_linked_worktrees_recall_the_same_record(self) -> None:
        repo = self.project / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "README.md").write_text("baseline\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test",
                        "-c", "user.email=test@example.invalid", "commit", "-qm", "baseline"], check=True)
        sibling = self.project / "sibling"
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-qb", "sibling",
                        str(sibling)], check=True)
        record = capture(repo, body="Shared across worktrees", source="note",
                         scope="task", review_on=self.review_on, source_paths=("README.md",))
        self.assertEqual([record["id"]], [item["id"] for item in recall(sibling, "task")])
        self.assertEqual("unchanged", json.loads(recall_lines(sibling, "task")[1][2:])["source_status"])
        (sibling / "README.md").write_text("other worktree bytes\n", encoding="utf-8")
        self.assertEqual("changed", json.loads(recall_lines(sibling, "task")[1][2:])["source_status"])
        self.assertEqual("unchanged", json.loads(recall_lines(repo, "task")[1][2:])["source_status"])


if __name__ == "__main__":
    unittest.main()
