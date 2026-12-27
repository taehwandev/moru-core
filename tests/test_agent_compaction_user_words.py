"""After a compaction, the user's own earlier words come back once, at the next edit."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from agent_compaction_user_words import MARKER, MAX_WORDS, user_text, user_words_note

CLAUDE_BOUNDARY = {"type": "system", "subtype": "compact_boundary"}


def claude_user(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


class UserWordsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.transcript = self.dir / "t.jsonl"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write(self, *rows) -> None:
        with self.transcript.open("a", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    def note(self) -> str:
        return user_words_note(self.transcript, self.dir)

    def test_no_compaction_gives_nothing(self) -> None:
        self.write(claude_user("1장은 다음 장을 말한 거야"))
        self.assertEqual(self.note(), "")

    def test_words_before_compaction_come_back_once(self) -> None:
        self.write(claude_user("글쓰기 스킬대로 다듬어 줘"), CLAUDE_BOUNDARY, claude_user("after"))
        note = self.note()
        self.assertIn("글쓰기 스킬대로 다듬어 줘", note)
        self.assertNotIn("after", note)  # still in context after the boundary
        self.assertIn("not as new approval", note)
        self.assertEqual(self.note(), "")  # same compaction is answered once

    def test_a_new_compaction_answers_again_with_newer_words(self) -> None:
        self.write(claude_user("first"), CLAUDE_BOUNDARY)
        self.assertIn("first", self.note())
        self.write(claude_user("second"), CLAUDE_BOUNDARY)
        note = self.note()
        self.assertIn("first", note)
        self.assertIn("second", note)

    def test_scan_is_incremental(self) -> None:
        self.write(claude_user("first"), CLAUDE_BOUNDARY)
        self.note()
        state = json.loads((self.dir / MARKER).read_text(encoding="utf-8"))
        self.assertEqual(state["offset"], self.transcript.stat().st_size)

    def test_keeps_only_the_newest_words_and_clips_long_ones(self) -> None:
        self.write(*[claude_user(f"msg {i}") for i in range(MAX_WORDS + 5)], claude_user("x" * 1000), CLAUDE_BOUNDARY)
        note = self.note()
        self.assertNotIn("- msg 0\n", note)
        self.assertIn("…", note)
        self.assertLessEqual(note.count("\n- "), MAX_WORDS)

    def test_budget_keeps_newest(self) -> None:
        self.write(claude_user("old " * 60), claude_user("newest"), CLAUDE_BOUNDARY)
        note = user_words_note(self.transcript, self.dir, budget=420)
        self.assertIn("newest", note)
        self.assertNotIn("old old", note)

    def test_partial_last_line_waits(self) -> None:
        self.write(claude_user("before"), CLAUDE_BOUNDARY)
        with self.transcript.open("a", encoding="utf-8") as handle:
            handle.write('{"type": "user", "message"')
        self.assertIn("before", self.note())

    def test_broken_transcript_fails_quiet(self) -> None:
        self.assertEqual(user_words_note(self.dir / "missing.jsonl", self.dir), "")
        self.transcript.write_text('{"type": "user" BROKEN\n', encoding="utf-8")
        self.assertEqual(self.note(), "")

    def test_malformed_hinted_row_still_stops_before_advancing_the_marker(self) -> None:
        self.write(claude_user("first"))
        self.assertEqual(self.note(), "")
        marker = self.dir / MARKER
        before = marker.read_bytes()
        prefix = self.transcript.read_bytes()
        for hint in ("user", "user_message", "USER_INPUT", "queued_command",
                     "compact_boundary", "compacted", "CHECKPOINT"):
            with self.subTest(hint=hint):
                self.transcript.write_bytes(prefix + b"x" * 9000 + json.dumps(hint).encode() + b"\n")
                self.write(CLAUDE_BOUNDARY)
                self.assertEqual(self.note(), "")
                self.assertEqual(before, marker.read_bytes())

    def test_near_matches_do_not_make_unrelated_bytes_parseable_rows(self) -> None:
        self.transcript.write_bytes(b'\xff"user_input" "queued_command_extra" "compacted " user\n')
        self.write({"type": "event_msg", "payload": {"type": "user_message", "message": "first"}},
                   {"type": "compacted"})
        self.assertIn("first", self.note())
        self.assertEqual(self.note(), "")
        state = json.loads((self.dir / MARKER).read_text())
        self.assertEqual(self.transcript.stat().st_size, state["offset"])


class UserTextShapeTests(unittest.TestCase):
    def test_claude_text_parts_and_skips(self) -> None:
        self.assertEqual(user_text({"type": "user", "message": {"content": [{"type": "text", "text": "hi"}]}}), "hi")
        self.assertEqual(user_text({"type": "user", "message": {"content": [{"type": "tool_result", "content": "x"}]}}), "")
        self.assertEqual(user_text({"type": "user", "isMeta": True, "message": {"content": "meta"}}), "")
        self.assertEqual(user_text({"type": "user", "isCompactSummary": True, "message": {"content": "sum"}}), "")
        self.assertEqual(user_text(claude_user("<command-name>/clear</command-name>")), "")
        self.assertEqual(user_text(claude_user("a <system-reminder>noise</system-reminder> b")), "a b")

    def test_claude_message_sent_mid_turn(self) -> None:
        row = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "작업은 오퍼스로",
                                                    "origin": {"kind": "human"}}}
        self.assertEqual(user_text(row), "작업은 오퍼스로")
        row["attachment"]["prompt"] = [{"type": "text", "text": "뱃지 색"},
                                       {"type": "image", "source": {"type": "base64", "data": "iVBORw0K"}}]
        self.assertEqual(user_text(row), "뱃지 색")
        row["attachment"]["origin"] = {"kind": "task-notification"}
        self.assertEqual(user_text(row), "")

    def test_codex_user_message(self) -> None:
        row = {"type": "event_msg", "payload": {"type": "user_message", "message": "codex says"}}
        self.assertEqual(user_text(row), "codex says")
        injected = {"type": "response_item", "payload": {"type": "message", "role": "user",
                                                          "content": [{"type": "input_text", "text": "# AGENTS.md"}]}}
        self.assertEqual(user_text(injected), "")

    def test_agy_user_input_and_checkpoint(self) -> None:
        row = {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>\n말투 지켜\n</USER_REQUEST>"}
        self.assertEqual(user_text(row), "말투 지켜")
        self.assertEqual(user_text({"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "x"}), "")

    def test_agy_checkpoint_counts_as_compaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            transcript = Path(tmp) / "t.jsonl"
            rows = [{"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "<USER_REQUEST>keep voice</USER_REQUEST>"},
                    {"type": "CHECKPOINT", "source": "SYSTEM", "content": "# Resuming from a compaction\n..."}]
            transcript.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
            self.assertIn("keep voice", user_words_note(transcript, Path(tmp)))


if __name__ == "__main__":
    unittest.main()
