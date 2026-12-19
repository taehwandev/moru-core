"""Per-session overhead counts come from a transcript without leaking its text."""

from __future__ import annotations

import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from claude_transcript_overhead import measure_session, new_shared_counters, normalize_message

ROOT = "/work/moru-core"


def _assistant(message_id: str, tools: list[tuple[str, str, dict]], output_tokens: int = 10) -> dict:
    return {
        "type": "assistant", "timestamp": "2026-10-10T00:00:00Z", "cwd": f"{ROOT}",
        "message": {
            "id": message_id,
            "usage": {"input_tokens": 5, "cache_read_input_tokens": 100, "output_tokens": output_tokens},
            "content": [{"type": "tool_use", "id": tool_id, "name": name, "input": tool_input}
                        for tool_id, name, tool_input in tools],
        },
    }


class TranscriptOverheadTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "project" / "session.jsonl"
        self.path.parent.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _measure(self, entries: list) -> tuple[dict, dict]:
        lines = [json.dumps(entry) if isinstance(entry, dict) else entry for entry in entries]
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        shared = new_shared_counters()
        return measure_session(str(self.path), [ROOT], shared), shared

    def test_bad_tool_input_stops_at_first_field_access_after_counting(self):
        for kind in ("Read", "Bash", "Other"):
            entries = [_assistant("m1", [("a", kind, ["bad"]), ("b", "Write", {})]),
                       _assistant("m2", [("a", "Read", {}), ("c", "Edit", {})])]
            row, _ = self._measure(entries)
            self.assertEqual(row["tool_calls"], 3 if kind == "Other" else 2)
            self.assertEqual(row["tools"].get("Write", 0), int(kind == "Other"))
            self.assertEqual(row["tools"]["Edit"], 1)
            self.assertEqual(row["tools"][kind], 1)

    def test_invalid_token_stops_after_prior_columns_and_deduplicates(self):
        for invalid in ("12_", "++1", "　", [1], {"wrong": 1}, float("nan")):
            first = _assistant("same", [("early", "Read", {})])
            first["message"]["usage"]["cache_read_input_tokens"] = invalid
            row, _ = self._measure([first, _assistant("same", [("late", "Write", {})])])
            self.assertEqual((row["assistant_turns"], row["tok_total"]), (1, 5))
            self.assertEqual(dict(row["tools"]), {"Write": 1})

    def test_noniterable_stop_skips_only_that_entry(self):
        entries = [{"type": "user", "message": {"content": "first"}},
                   {"type": "user", "message": [1]}, {"type": "attachment", "attachment": True}]
        entries.extend({"type": "system", "subtype": "stop_hook_summary", "hookInfos": infos,
                        "preventedContinuation": True} for infos in (1, True, False, 0, {}, "ignored"))
        entries.append({"type": "user", "message": {"content": "last"}})
        row, shared = self._measure(entries)
        self.assertEqual(row["user_prompts"], 2)
        self.assertEqual(row["stop_hook_blocks"], 4)
        self.assertEqual(dict(shared["hook_latency"]), {})

    def test_unhashable_ids_stop_only_the_current_entry(self):
        def tool(key, name):
            return {"type": "tool_use", "id": key, "name": name}

        entries = [{"type": "assistant", "message": {"id": key, "content": blocks}}
                   for key, blocks in [
                       ([1], []),
                       ("m", [tool("first", "Read"), tool({}, "Read"), tool("later", "Write")]),
                       ("m", [tool("second", ["bad"])]),
                       ("m", [tool("second", "Read"), tool("later", "Write")]),
                   ]]
        row, _ = self._measure(entries)
        self.assertEqual(row["assistant_turns"], 1)
        self.assertEqual(row["tool_calls"], 3)
        self.assertEqual(dict(row["tools"]), {"Read": 1, "Write": 1})

    def test_unicode_denial_boundaries_and_redaction(self):
        from claude_transcript_overhead import launcher_subcommand

        self.assertEqual(launcher_subcommand("moru-hook start한"), "other")
        self.assertEqual(normalize_message("toolu_한글９🙂"), "<toolu>🙂")
        results = [{"type": "tool_result", "is_error": True,
                    "content": f"PreToolUse:읽기 hook error: {label} toolu_한글９"}
                   for label in ("한Moru글", "🙂Moru！")]
        row, shared = self._measure([{"type": "user", "message": {"content": results}}])
        self.assertEqual(row["moru_hook_denials"], 1)
        self.assertEqual(dict(shared["denials"]), {"한Moru글 <toolu>": 1, "🙂Moru！ <toolu>": 1})

    def test_incomparable_timestamp_skips_the_row_after_cwd(self):
        entries = [
            {"type": "assistant", "cwd": "/first", "timestamp": "2026-12-01T01:00:00", "uuid": "a"},
            {"type": "assistant", "timestamp": "2026-12-01T01:00:00Z", "uuid": "b"},
            {"type": "assistant", "timestamp": "2026-12-01T02:00:00", "uuid": "b"},
            {"type": "assistant", "timestamp": "bad", "uuid": "c"},
        ]
        row, _ = self._measure(entries)
        self.assertEqual(row["assistant_turns"], 3)
        self.assertEqual(row["last_ts"].hour, 2)
        edge = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)
        row = measure_session(str(self.path), [ROOT], new_shared_counters(), (edge, None))
        self.assertEqual(row["assistant_turns"], 2)
        self.assertEqual(row["cwd"], "/first")
        self.assertEqual(row["first_ts"], row["last_ts"])

    def test_iso_clock_terminators_preserve_offsets(self):
        for clock in ("12", "12:15", "12:15:23"):
            for zone in ("", "+09:00", "-04:30", "Z", "+01:02:03", "-04:30:01.000123"):
                prefix = "2026-10-10T" + clock
                entry = {**_assistant("m", []), "timestamp": prefix + "\0" + zone}
                row, _ = self._measure([entry])
                expected = dt.datetime.fromisoformat(prefix + zone.replace("Z", "+00:00"))
                self.assertEqual(expected.isoformat(), row["first_ts"].isoformat())
        row, _ = self._measure([{**_assistant("m", []), "timestamp": "2026-10-10T12:15\0suffix"}])
        self.assertIsNone(row["first_ts"])
        for invalid in ("12:1523", "12\0+24:00:00"):
            row, _ = self._measure([{**_assistant("m", []), "timestamp": "2026-10-10T" + invalid}])
            self.assertIsNone(row["first_ts"])

    def test_lifecycle_calls_tokens_and_guidance_reads_are_counted_once(self) -> None:
        start = ("t1", "Bash", {"command": "/home/u/.moru/bin/moru-hook start --project . --request secret"})
        read = ("t2", "Read", {"file_path": f"{ROOT}-worktrees/task/common/skills/x/SKILL.md"})
        grep = ("t3", "Bash", {"command": "grep moru-hook start notes.txt"})
        row, _ = self._measure([
            _assistant("m1", [start, read]),
            _assistant("m1", [start, read]),  # streamed duplicate of the same message
            _assistant("m2", [grep]),
            {"type": "user", "message": {"content": "do the task"}},
            "not json",
        ])
        self.assertEqual(2, row["assistant_turns"])
        self.assertEqual(3, row["tool_calls"])
        self.assertEqual({"start": 1}, dict(row["lifecycle_calls"]))
        self.assertEqual(1, row["guidance_reads"])
        self.assertEqual(1, row["user_prompts"])
        self.assertEqual(2 * (5 + 100 + 10), row["tok_total"])
        self.assertTrue(row["moru_core"])
        self.assertNotIn("secret", json.dumps(row, default=str))

    def test_policy_notes_denials_and_hook_latency_are_aggregated(self) -> None:
        note = "Moru policy note: /Users/me/repo unknown effect 0123456789abcdef0123"
        denial = "PreToolUse:Bash hook error: Moru Core: run the workflow start hook first"
        row, shared = self._measure([
            {"type": "attachment", "attachment": {"type": "hook_additional_context", "content": [note]}},
            {"type": "user", "toolDenialKind": "hook",
             "message": {"content": [{"type": "tool_result", "is_error": True, "content": denial}]}},
            {"type": "attachment", "attachment": {
                "type": "hook_success", "hookEvent": "PreToolUse", "durationMs": 61,
                "command": "/x/moru-hook claude-pretool-gate", "stdout": "{}"}},
            {"type": "system", "subtype": "stop_hook_summary", "preventedContinuation": True,
             "hookInfos": [{"command": "/x/moru-hook claude-stop-gate", "durationMs": 40}]},
        ])
        self.assertEqual(1, row["policy_notes"])
        self.assertEqual(1, row["moru_hook_denials"])
        self.assertEqual(1, row["stop_hook_blocks"])
        self.assertEqual(len(note) + len(denial), row["moru_injected_chars"])
        self.assertEqual({"PreToolUse:claude-pretool-gate": [61.0], "Stop:claude-stop-gate": [40.0]},
                         dict(shared["hook_latency"]))
        (message,) = shared["notes"]
        self.assertNotIn("/Users", message)
        self.assertIn("<id>", message)

    def test_window_keeps_only_entries_inside_it(self) -> None:
        before = _assistant("m1", [("t1", "Bash", {"command": "moru-hook start"})])
        after = {**_assistant("m2", [("t2", "Bash", {"command": "moru-hook review"})]),
                 "timestamp": "2026-10-12T00:00:00Z"}
        self.path.write_text(json.dumps(before) + "\n" + json.dumps(after) + "\n", encoding="utf-8")
        since = dt.datetime(2026, 10, 11, tzinfo=dt.timezone.utc)
        row = measure_session(str(self.path), [ROOT], new_shared_counters(), (since, None))
        self.assertEqual({"review": 1}, dict(row["lifecycle_calls"]))
        self.assertEqual(1, row["assistant_turns"])
        self.assertTrue(row["moru_core"])  # cwd still comes from the earlier entry

    def test_pre_rename_brand_is_normalized(self) -> None:
        self.assertEqual("Moru Core gate: <path>", normalize_message("Tao Agent OS gate: /Users/a/b"))


if __name__ == "__main__":
    unittest.main()
