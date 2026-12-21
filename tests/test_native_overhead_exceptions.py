"""Compare exceptional local report fixtures to Python with fallback unavailable."""
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import moru_overhead_report as reference
from native_launcher_support import NATIVE, PROJECT
from native_pretool_support import environment


def write_padding(stream):
    padding = b" " * (65536 - 4) + b"[]\r\n"
    for _ in range(1024):
        stream.write(padding)


def large_timings(path):
    with path.open("wb") as stream:
        stream.write(b'{"hook":"empty","timings":{"hook_total":"bad"}}\r')
        stream.write(b'{"hook":"start","status":"ok","timings":{"a":true,"b":2}}\n')
        write_padding(stream)
        stream.write(b'{"partial":\xff\r\n{"hook":"ignored","timings":[1]}\n')
        stream.write(b'{"hook":"start","status":"ok","timings":{"hook_total":"7"}}')


def large_transcript(path):
    first = b'{"type":"assistant","message":{"id":"a","usage":{"output_tokens":7}}}'
    last = b'{"type":"assistant","message":{"id":"b","usage":{"output_tokens":11}}}'
    with path.open("wb") as stream:
        stream.write(first + b"\r")
        write_padding(stream)
        stream.write(b'{"partial":\xff\r' + first + b"\r\n" + last)


class LargeTranscriptReferenceTests(unittest.TestCase):
    def test_python_keeps_empty_groups_and_reduces_split_timing_samples(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "timings.jsonl"
            large_timings(path)
            self.assertGreater(path.stat().st_size, 64 * 1024 * 1024)
            with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
                result = reference.read_timings(str(path))
            self.assertEqual(["empty", "start"], list(result["per_hook_ms"]))
            self.assertEqual({"n": 0}, result["per_hook_ms"]["empty"])
            self.assertEqual(5, result["per_hook_ms"]["start"]["median"])
            self.assertEqual({"start:ok": 2}, result["status"])

    def test_python_aggregates_across_the_old_whole_file_limit(self):
        with tempfile.TemporaryDirectory() as root:
            project = Path(root) / "p"
            project.mkdir()
            path = project / "large.jsonl"
            large_transcript(path)
            self.assertGreater(path.stat().st_size, 64 * 1024 * 1024)
            args = reference.parse_args(["--projects-dir", root, "--timings", str(project / "absent")])
            with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
                result = reference.build_report(args, dt.datetime.now(dt.timezone.utc))
            self.assertEqual(2, result["all"]["assistant_turns"]["sum"])
            self.assertEqual(18, result["all"]["tok_output"]["sum"])


class NativeOverheadExceptionTests(unittest.TestCase):
    def setUp(self):
        self.native = Path(os.environ.get("MORU_OVERHEAD_TEST_BINARY", NATIVE))
        if not self.native.is_file() and "MORU_OVERHEAD_TEST_BINARY" not in os.environ:
            self.skipTest("requires a native test executable")
        temporary = tempfile.TemporaryDirectory(prefix="native-overhead-exceptions-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.env = environment(self.base)
        self.env.update(PATH=str(self.base / "empty"), MORU_LAUNCHER_BACKEND="rust")
        self.entry = self.base / "home/.moru/bin/moru-hook"
        self.entry.parent.mkdir(parents=True)
        self.entry.touch()
        (self.entry.parent.parent / "moru-root").write_text(str(PROJECT) + "\n")
        self.projects = self.base / "projects"
        self.project = self.projects / "project"
        self.project.mkdir(parents=True)
        self.stamp = "2026-10-10T00:00:00Z"
        self.args = ["--projects-dir", str(self.projects), "--timings", str(self.base / "missing"),
                     "--moru-root", "/fixture/core", "--until", self.stamp, "--days", "0"]

    def transcript(self, name, usage, *entries):
        message = {"type": "assistant", "cwd": "/fixture/core", "timestamp": self.stamp,
                   "message": {"id": name, "usage": usage, "content": []}}
        path = self.project / f"{name}.jsonl"
        path.write_text("".join(json.dumps(entry) + "\n" for entry in (message, *entries)))
        return path

    def parity(self, markdown=None):
        extra = ["--md", str(markdown)] if markdown else []
        done = subprocess.run([str(self.native), str(self.entry), "overhead-report", *self.args, *extra],
                              env=self.env, cwd=self.base, capture_output=True, timeout=10)
        self.assertEqual((0, b""), (done.returncode, done.stderr))
        actual = json.loads(done.stdout)
        now = dt.datetime.fromisoformat(actual["generated_at"])
        with patch.dict(os.environ, {**self.env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            expected = reference.build_report(reference.parse_args(self.args), now)
            if markdown:
                self.assertEqual(reference.render_markdown(expected), markdown.read_text())
        self.assertEqual(json.dumps(expected, indent=2, ensure_ascii=False) + "\n", done.stdout.decode())
        return actual

    def test_large_public_transcript_streams_but_private_probe_still_declines(self):
        path = self.project / "large.jsonl"
        large_transcript(path)
        report = self.parity()
        self.assertEqual(18, report["all"]["tok_output"]["sum"])
        done = subprocess.run([str(self.native), str(self.entry), "--overhead-probe", "session"],
                              input=json.dumps({"path": str(path), "roots": [], "window": [None, None]}).encode(),
                              env=self.env, cwd=self.base, capture_output=True, timeout=10)
        self.assertEqual((125, b"", b""), (done.returncode, done.stdout, done.stderr))

    def test_large_public_timings_stream_but_private_probe_still_declines(self):
        path = self.base / "timings.jsonl"
        large_timings(path)
        self.args[self.args.index("--timings") + 1] = str(path)
        self.assertEqual(2, self.parity()["timings_jsonl"]["records"])
        done = subprocess.run([str(self.native), str(self.entry), "--overhead-probe", "timings"],
                              input=json.dumps({"path": str(path)}).encode(),
                              env=self.env, cwd=self.base, capture_output=True, timeout=10)
        self.assertEqual((125, b"", b""), (done.returncode, done.stdout, done.stderr))

    def test_wide_token_summary_keeps_exact_integer_sum_and_mean_type(self):
        count = (1 << 63) - 2001
        for index, tokens in enumerate((count, count, count + 1)):
            self.transcript(str(index), {"output_tokens": tokens})
        actual = self.parity()
        summary = actual["all"]["tok_output"]
        self.assertEqual(3 * count + 1, summary["sum"])
        self.assertIsInstance(summary["mean"], float)
        self.assertNotEqual(float(summary["sum"]) / 3, summary["mean"])

    def test_injected_token_share_uses_wide_new_input_denominator(self):
        boundary = 1 << 53
        # tok_input is not itself a summarized field. All summarized columns
        # still fit the old statistics range, isolating the share fallback.
        self.transcript("denominator", {"input_tokens": -boundary - 1, "cache_read_input_tokens": boundary})
        actual = self.parity()
        self.assertEqual(-1, actual["all"]["tok_total"]["sum"])
        self.assertEqual("-0.0", str(actual["all"]["injected_tokens_vs_new_input_pct"]))

    def test_infinite_transcript_latency_reaches_json_and_markdown(self):
        path = self.transcript("latency", {}, {"type": "attachment", "timestamp": self.stamp,
            "attachment": {"type": "hook_success", "hookEvent": "PreToolUse",
                           "command": "moru-hook next", "durationMs": "Infinity"}})
        actual = self.parity(markdown=self.base / "report.md")
        summary = actual["moru_hook_latency_ms_from_transcripts"]["PreToolUse:next"]
        self.assertEqual(float("inf"), summary["mean"])
        done = subprocess.run([str(self.native), str(self.entry), "--overhead-probe", "session"],
                              input=json.dumps({"path": str(path), "roots": ["/fixture/core"],
                                                "window": [None, None]}).encode(),
                              env=self.env, cwd=self.base, capture_output=True, timeout=10)
        self.assertEqual((125, b"", b""), (done.returncode, done.stdout, done.stderr))
