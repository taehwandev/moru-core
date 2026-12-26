"""A Codex Bash call is judged in the workdir its transcript records, or not at all."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from codex_exec_workdir import _decode_many, _select_workdir, exec_workdir
from support.native_probe_transport import NativeProbe, _process_environment


def _code_call(code: str) -> dict:
    return {"type": "response_item",
            "payload": {"type": "custom_tool_call", "name": "exec", "call_id": "c1", "input": code}}


class ExecWorkdirTests(unittest.TestCase):
    def test_escape_runs_are_isolated_and_cannot_redirect_a_call(self):
        op = "codex-transcript-escapes"
        with patch.dict(os.environ, {"HOME": "/tmp", "UNRELATED": "drop"}, clear=True):
            self.assertEqual({"HOME", "MORU_HOME"}, set(_process_environment("--completion-probe", op)))
        literals = [r'private \"word\"', None, "plain", r'\n\uD83D\uDE80']
        expected = ['private "word"', None, "plain", '\n🚀']
        with patch.object(NativeProbe, "available", return_value=False) as available, patch.object(
                NativeProbe, "request") as request:
            self.assertEqual(_decode_many(literals), expected)
            available.return_value = True
            self.assertEqual(_decode_many([r"\q", "plain"]), [None, "plain"])
            self.assertEqual(_decode_many([r"\nx" * 129]), ["\nx" * 129])
            request.assert_not_called()
            request.return_value = {"decoded": ['"', '"', '\n🚀']}
            self.assertEqual(_decode_many(literals), expected)
            request.assert_called_once_with("--completion-probe", op, {"runs": [r'\"', r'\"', r'\n\uD83D\uDE80']})
            for reply in (None, [], {}, {"decoded": [True, "x", "y"]}, {"decoded": ["x"]},
                          {"decoded": ["x", "y", "z"]}, {"decoded": ["x", "y", "z"], "extra": True}):
                request.return_value = reply
                self.assertEqual(_decode_many(literals), expected)
            request.side_effect = FileNotFoundError
            self.assertEqual(_decode_many(literals), expected)

    def test_batch_selection_sends_only_groups_and_preserves_local_checks(self):
        call = f'tools.exec_command({{cmd:"pwd", workdir:"{self.worktree}"}});'
        code = 'tools.exec_command({cmd:"other"});' + call * 2
        with patch.object(NativeProbe, "available", return_value=True), patch.object(NativeProbe, "request") as req:
            req.return_value = {"group": 2}
            self.assertEqual(exec_workdir(self._payload("pwd", _code_call(code))), str(self.worktree))
            req.assert_called_once_with("--completion-probe", "codex-workdir-selection", {"groups": [None, 2, 2]})
            relative = code.replace(str(self.worktree), "relative")
            self.assertIsNone(exec_workdir(self._payload("pwd", _code_call(relative))))

    def test_forged_group_cannot_redirect_or_resolve_ambiguity(self):
        calls = [("pwd", "/a"), ("other", "/b")]
        with patch.object(NativeProbe, "available", return_value=False), patch.object(NativeProbe, "request") as req:
            self.assertEqual(_select_workdir("pwd", calls), "/a")
            req.assert_not_called()
        with patch.object(NativeProbe, "available", return_value=True), patch.object(NativeProbe, "request") as req:
            self.assertEqual(_select_workdir("pwd", calls[:1]), "/a")
            self.assertEqual(_select_workdir("pwd", calls * 2049), "/a")
            req.assert_not_called()
            for reply in (None, [], {}, {"group": 1}, {"group": 2}, {"group": 1.0},
                          {"group": None}, {"group": -1}, {"group": 99}, {"group": 2, "extra": True}):
                with self.subTest(reply=reply):
                    req.return_value = reply
                    self.assertEqual(_select_workdir("pwd", calls), "/a")
                    for other in (None, "", "/b", "/a/"):
                        self.assertIsNone(_select_workdir("pwd", calls + [("pwd", other)]))
            req.side_effect = FileNotFoundError
            self.assertEqual(_select_workdir("pwd", calls), "/a")

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.worktree = self.base / "worktrees" / "CCE-1"
        self.other = self.base / "worktrees" / "CCE-2"
        self.worktree.mkdir(parents=True)
        self.other.mkdir(parents=True)

    def _payload(self, command: str, *rows: dict) -> dict:
        transcript = self.base / "rollout.jsonl"
        lines = [{"type": "session_meta", "payload": {"cwd": str(self.base)}}, *rows]
        transcript.write_text("\n".join(json.dumps(row) for row in lines) + "\n", encoding="utf-8")
        return {"cwd": str(self.base), "transcript_path": str(transcript),
                "tool_name": "Bash", "tool_input": {"command": command}}

    def test_a_code_mode_batch_maps_each_command_to_its_own_workdir(self) -> None:
        code = (
            "const r = await Promise.allSettled([\n"
            f'  tools.exec_command({{cmd:"adb -s A shell dumpsys package p | rg \'v=\'", workdir:"{self.worktree}"}}),\n'
            f'  tools.exec_command({{"cmd":"git status --short","workdir":"{self.other}"}}),\n'
            "]);"
        )
        payload = self._payload("adb -s A shell dumpsys package p | rg 'v='", _code_call(code))
        self.assertEqual(str(self.worktree), exec_workdir(payload))
        payload = self._payload("git status --short", _code_call(code))
        self.assertEqual(str(self.other), exec_workdir(payload))

    def test_escaped_quotes_in_the_command_still_match(self) -> None:
        command = 'rg -n "linkPreview" feature'
        code = f'await tools.exec_command({{cmd:{json.dumps(command)}, workdir:"{self.worktree}"}})'
        self.assertEqual(str(self.worktree), exec_workdir(self._payload(command, _code_call(code))))

    def test_a_classic_function_call_is_read_from_its_arguments(self) -> None:
        row = {"type": "response_item", "payload": {
            "type": "function_call", "name": "exec_command", "call_id": "c2",
            "arguments": json.dumps({"cmd": "pwd", "workdir": str(self.worktree)})}}
        self.assertEqual(str(self.worktree), exec_workdir(self._payload("pwd", row)))

    def test_uncertain_calls_fall_back_to_the_payload_cwd(self) -> None:
        same_command_two_dirs = (
            f'tools.exec_command({{cmd:"pwd", workdir:"{self.worktree}"}});'
            f'tools.exec_command({{cmd:"pwd", workdir:"{self.other}"}});'
        )
        cases = {
            "two workdirs for one command": self._payload("pwd", _code_call(same_command_two_dirs)),
            "no workdir named": self._payload("pwd", _code_call('tools.exec_command({cmd:"pwd"})')),
            "command not in the latest call": self._payload(
                "ls", _code_call(f'tools.exec_command({{cmd:"pwd", workdir:"{self.worktree}"}})')),
            "workdir that does not exist": self._payload(
                "pwd", _code_call(f'tools.exec_command({{cmd:"pwd", workdir:"{self.base}/gone"}})')),
            "relative workdir": self._payload(
                "pwd", _code_call('tools.exec_command({cmd:"pwd", workdir:"worktrees/CCE-1"})')),
        }
        for name, payload in cases.items():
            with self.subTest(name):
                self.assertIsNone(exec_workdir(payload))

    def test_only_the_newest_call_is_consulted(self) -> None:
        older = _code_call(f'tools.exec_command({{cmd:"pwd", workdir:"{self.worktree}"}})')
        newer = _code_call('tools.exec_command({cmd:"ls"})')
        self.assertIsNone(exec_workdir(self._payload("pwd", older, newer)))

    def test_python_line_boundaries_and_cut_tail_keep_the_newest_call(self) -> None:
        payload = self._payload("pwd")
        path = Path(payload["transcript_path"])
        row = json.dumps(_code_call(f'tools.exec_command({{cmd:"pwd", workdir:"{self.worktree}"}})'))
        escaped = json.dumps({"note": '"function_call" \u2028 "custom_tool_call"'})
        for sep in ("\n", "\r\n", "\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"):
            with self.subTest(sep=sep):
                tail = f'"function_call"{sep}{row}{sep}{escaped}\r\n'.encode()
                # The tail starts one byte into a three-byte code point.
                path.write_bytes("한".encode() + b"x" * (512 * 1024 - len(tail) - 2) + tail)
                self.assertEqual(str(self.worktree), exec_workdir(payload))

    def test_latest_bad_marker_never_recovers_an_older_workdir(self) -> None:
        payload = self._payload("pwd")
        path = Path(payload["transcript_path"])
        older = json.dumps(_code_call(f'tools.exec_command({{cmd:"pwd", workdir:"{self.worktree}"}})')).encode()
        for tail in (b'\r{"type":"custom_tool_call"', b'\x1f{"type":"function_call"}',
                     b'\n{"payload":{"type":"function_call","arguments":"\xff"}}'):
            with self.subTest(tail=tail):
                path.write_bytes(older + tail)
                self.assertIsNone(exec_workdir(payload))

    def test_an_unreadable_transcript_falls_back(self) -> None:
        payload = {"tool_input": {"command": "pwd"}, "transcript_path": str(self.base / "missing.jsonl")}
        self.assertIsNone(exec_workdir(payload))


class GateUsesTheExecWorkdirTests(unittest.TestCase):
    def test_codex_payload_cwd_is_replaced_and_claude_payload_is_not(self) -> None:
        import claude_pretool_gate as gate

        with tempfile.TemporaryDirectory() as directory:
            worktree = Path(directory).resolve()
            transcript = worktree / "rollout.jsonl"
            code = f'tools.exec_command({{cmd:"pwd", workdir:"{worktree}"}})'
            transcript.write_text(json.dumps(_code_call(code)) + "\n", encoding="utf-8")
            payload = {"cwd": "/", "transcript_path": str(transcript),
                       "tool_name": "Bash", "tool_input": {"command": "pwd"}}
            with patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": "codex"}):
                self.assertEqual(str(worktree), gate._with_codex_exec_workdir(payload)["cwd"])
            with patch.dict(os.environ, {"MORU_PRETOOL_RUNTIME": "claude"}):
                self.assertEqual("/", gate._with_codex_exec_workdir(payload)["cwd"])


if __name__ == "__main__":
    unittest.main()
