"""Tests for scripts/agent_review_packet.py using a real temporary Git repository."""
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import agent_review_packet as packet_module
from agent_review_packet import ReviewPacket, _main  # noqa: E402
from support.native_probe_transport import NativeProbe

SECRET = "supersecretvalue"
DATE = "2000-01-01T00:00:00+0000"
GIT_ENV = {
    "PATH": os.environ.get("PATH", os.defpath), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_AUTHOR_DATE": DATE,
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_COMMITTER_DATE": DATE,
}
APP = '''from pathlib import Path

Path(__file__).with_name("EXECUTED").write_text("ran")


def helper(value):
    return value + 1


def unrelated():
    return "untouched"


class Service:
    def scale(self, value):
        return value * 2

    def run(self, value):
        return helper(value)

    def idle(self):
        return "idle"
'''
FIXTURE = 'class Fixture:\n    name = "fixture-marker"\n\n    def make(self):\n        return self.name\n'
CONTEXTS = ["fixtures.py:Fixture", "fixtures.py:Missing", "app.py:unrelated"]
CHECKS = [{"check": "unit tests", "result": "passed"}]


def git(root, *args):
    done = subprocess.run(["git", *args], cwd=root, env=GIT_ENV, check=True, capture_output=True, text=True)
    return done.stdout.strip()


class ReviewPacketTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "repo"
        self.root.mkdir()
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "secret.py").write_text(f"TOKEN = '{SECRET}'\n", encoding="utf-8")
        git(self.root, "init", "-q")
        self.write("app.py", APP)
        self.write("fixtures.py", FIXTURE)
        self.write("notes.txt", "first\n")
        self.write("big.py", "def big():\n    return 0\n")
        self.write(".gitignore", ".env\nignored.txt\n")
        git(self.root, "add", "app.py", "fixtures.py", "notes.txt", "big.py", ".gitignore")
        git(self.root, "commit", "-q", "-m", "base")
        self.write(".env", f"TOKEN={SECRET}\n")
        self.write("ignored.txt", SECRET)
        self.write("untracked.py", f"X = '{SECRET}'\n")
        os.symlink(self.root / "app.py", self.root / "link.py")
        os.symlink(outside, self.root / "out")
        self.write("app.py", APP.replace("return helper(value)", "return self.scale(helper(value))"))
        self.write("notes.txt", "first\nsecond\n")

    def write(self, rel, text):
        (self.root / rel).write_text(text, encoding="utf-8")

    def native_packet_environment(self):
        from native_launcher_support import NATIVE

        artifact = os.environ.get("MORU_REVIEW_PACKET_TEST_LAUNCHER")
        if not artifact and not NATIVE.is_file():
            self.skipTest("native test artifact unavailable")
        home = self.base / "home"
        bin_dir = home / ".moru/bin"
        bin_dir.mkdir(parents=True)
        root = Path(__file__).resolve().parents[1]
        (bin_dir.parent / "moru-root").write_text(str(root), encoding="utf-8")
        (bin_dir / "moru-hook-native").symlink_to(Path(artifact or NATIVE).resolve(strict=True))
        return {"HOME": str(home), "PATH": os.defpath, "PYTHONUTF8": "1"}

    def test_native_source_lines_match_python_on_mixed_endings(self):
        env = self.native_packet_environment()
        self.write("notes.txt", "first\r\n한글\r\r\nlast\u2028line\n\n")
        with patch.dict(os.environ, {**env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            expected = ReviewPacket.build(self.root, ["notes.txt"], contexts=["fixtures.py:Fixture"])
        with patch.dict(os.environ, env, clear=True), patch.object(
            packet_module, "_lines", side_effect=AssertionError("Python line normalization")
        ):
            actual = ReviewPacket.build(self.root, ["notes.txt"], contexts=["fixtures.py:Fixture"])
            self.assertEqual(packet_module._source_lines("", "\r"), [[], [""]])
        self.assertEqual(actual, expected)

    def test_finding_context_transport_preserves_packet(self):
        findings = [{"id": "review-1", "file": "notes.txt", "claim": "Check the second line",
                     "state": "failed"}]
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = ReviewPacket.build(self.root, ["notes.txt"], findings=findings)
        result = {"counts": [1, 0, 0, 0], "unresolved_ids": [0],
                  "reopened_ids": [], "stale_ids": [], "changed_paths": [0]}
        for mode in ("accepted", "deferred", "malformed"):
            with self.subTest(mode=mode):
                calls = []

                def invoke(protocol, operation, payload, *_args, **_kwargs):
                    if operation != "finding-context":
                        return None
                    calls.append((protocol, payload))
                    if mode == "deferred":
                        return subprocess.CompletedProcess([], 125, b"", b"")
                    reply = result if mode == "accepted" else {"counts": [0, 0, 0, 1]}
                    raw = json.dumps({"schema_version": 1, "result": reply}).encode()
                    return subprocess.CompletedProcess([], 0, raw, b"")

                with contextlib.ExitStack() as stack:
                    stack.enter_context(patch.object(NativeProbe, "_invoke", side_effect=invoke))
                    if mode == "accepted":
                        stack.enter_context(patch("agent_review_findings.build_re_review_summary",
                                                  side_effect=AssertionError("unexpected fallback")))
                    actual = ReviewPacket.build(self.root, ["notes.txt"], findings=findings)
                self.assertEqual(actual, expected)
                self.assertEqual(calls, [("--review-packet-probe", {"rows": [["open", False, 0]]})])

    def test_diff_adapter_preserve_packet_bytes(self):
        findings = [{"id": "review-1", "file": "notes.txt", "claim": "Check the second line"}]
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = ReviewPacket.build(self.root, ["notes.txt"], findings=findings)
        replies = {
            "unified-diff": {"lines": ["--- a/notes.txt", "+++ b/notes.txt",
                                      "@@ -1 +1,2 @@", " first", "+second"]},
        }
        for mode in ("accepted", "unavailable", "malformed"):
            with self.subTest(mode=mode):
                calls = {}

                def invoke(protocol, operation, payload, *_args, **_kwargs):
                    if operation not in replies:
                        return None
                    self.assertEqual(protocol, "--review-packet-probe")
                    calls[operation] = payload
                    if mode == "unavailable":
                        return None
                    result = replies[operation] if mode == "accepted" else {"lines": [False]}
                    raw = json.dumps({"schema_version": 1, "result": result}).encode()
                    return subprocess.CompletedProcess([], 0, raw, b"")

                with contextlib.ExitStack() as stack:
                    stack.enter_context(patch.object(NativeProbe, "_invoke", side_effect=invoke))
                    if mode == "accepted":
                        stack.enter_context(patch(
                            "agent_review_packet.difflib.unified_diff", side_effect=AssertionError("Python diff"),
                        ))
                    actual = ReviewPacket.build(self.root, ["notes.txt"], findings=findings)
                self.assertEqual(actual, expected)
                self.assertEqual(calls, {
                    "unified-diff": {"old": ["first"], "new": ["first", "second"],
                                     "before": "a/notes.txt", "after": "b/notes.txt"},
                })

    def test_declined_repeated_reordered_and_oversized_diffs_use_python(self):
        old = ["first", "second", "third"]
        for new in (["first", "first"], list(reversed(old)), [str(i) for i in range(4097)]):
            with self.subTest(length=len(new)):
                reference = packet_module.difflib.unified_diff
                expected = list(reference(old, new, "a/notes.txt", "b/notes.txt", lineterm=""))
                with patch.object(NativeProbe, "available", return_value=False), \
                        patch.object(NativeProbe, "request", return_value=None) as request, patch.object(
                    packet_module.difflib, "unified_diff", wraps=reference,
                ) as fallback:
                    actual, selection = packet_module._render_diff(old, new, "notes.txt")
                self.assertEqual(actual, expected)
                self.assertIsNone(selection)
                request.assert_called_once_with("--review-packet-probe", "unified-diff", {
                    "old": old, "new": new, "before": "a/notes.txt", "after": "b/notes.txt",
                })
                fallback.assert_called_once_with(old, new, "a/notes.txt", "b/notes.txt", lineterm="")

    def test_large_unicode_diff_uses_equality_ids_and_replays_only_valid_runs(self):
        prefix = [f"# {i} " + "한😀" * 15 for i in range(2100)]
        old = [*prefix, "def value():", "    return 1"]
        new = [*prefix, "def value():", "    return 2"]
        for rows in (old, new):
            self.assertLess(len("\n".join(rows).encode()), 256 * 1024)
        self.assertGreater(len(json.dumps([old, new])), 1024 * 1024)
        expected = list(packet_module.difflib.unified_diff(old, new, "a/app.py", "b/app.py", lineterm=""))
        ops = [*expected[:3], [" ", 3], ["-", 1], ["+", 1]]
        good = {"line_ops": ops, "definitions": [0], "unindexed": False}
        for reply in (good, None, {"lines": expected}, {"line_ops": ops[:-1]},
                      {"line_ops": [*ops[:3], [" ", 4]]},
                      {"line_ops": [*ops[:3], ["+", True]]},
                      {"line_ops": [*ops, ["-", 1]]}, {"line_ops": [*ops, *ops[2:]]}):
            with self.subTest(reply=reply is good), patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value=reply) as request, \
                    patch.object(packet_module.difflib, "unified_diff",
                                 wraps=packet_module.difflib.unified_diff) as fallback:
                lines, selection = packet_module._render_diff(old, new, "app.py", [[2101, 2102]])
                self.assertEqual(lines, expected)
                self.assertEqual(selection, ([0], False) if reply is good else None)
                self.assertEqual(fallback.call_count, int(reply is not good))
                request.assert_called_once()
                data = request.call_args.args[2]
                self.assertNotIn("old", data)
                self.assertLess(len(json.dumps(data)), 1024 * 1024)
                self.assertEqual(data["definition_spans"], [[2101, 2102]])
                before, after = data["line_ids"]
                self.assertEqual(before[:-1], after[:-1])
                self.assertNotEqual(before[-1], after[-1])
                self.assertEqual(len(set(before)), len(old))

    def test_admitted_whole_file_uses_counts_and_selects_nested_definitions(self):
        for size, separator in ((4097, "\n"), (10001, "\r")):
            text = separator.join(["def outer():", "    def inner(): pass", "    return 1"]
                                  + ["# unchanged syntax"] * (size - 3))
            self.write("whole.py", text)
            git(self.root, "add", "whole.py")
            with patch.object(NativeProbe, "available", return_value=False):
                expected = ReviewPacket.build(self.root, ["whole.py"])
            self.assertEqual([row["symbol"] for row in expected["definitions"]], ["outer", "outer.inner"])
            requests = []

            def respond(_, operation, payload):
                if operation == "unified-diff":
                    requests.append(payload)
                    return {"line_ops": ["--- a/whole.py", "+++ b/whole.py",
                                         f"@@ -0,0 +1,{size} @@", ["+", size]],
                            "definitions": [0, 1], "unindexed": True}

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond),
                  patch.object(packet_module._Context, "changed_defs", side_effect=AssertionError),
                  patch.object(packet_module.difflib, "unified_diff", side_effect=AssertionError)):
                self.assertEqual(ReviewPacket.build(self.root, ["whole.py"]), expected)
            self.assertEqual(requests, [{"before": "a/whole.py", "after": "b/whole.py",
                                         "definition_spans": [(1, 3), (2, 2)], "whole_file": [0, size]}])

    def test_large_ordered_edits_share_hunks_and_definition_positions(self):
        old = [f"def f{i}(): return {i}" for i in range(5000)]
        new = [old[0], "def added(): pass", *old[1:4998], old[-1]]
        text = "\n".join(new)
        self.assertLess(len(text.encode()), 256 * 1024)
        with patch.object(NativeProbe, "available", return_value=False), \
                patch.object(NativeProbe, "request", return_value=None):
            expected, _, names, outside = packet_module._changed_context("p.py", text, old, new)
        self.assertEqual((names, outside), (["added", "f4997", "f4999"], False))
        symbols = sorted(row.split()[1].split("(")[0] for row in new)
        runs = [*expected[:3], [" ", 1], ["+", 1], [" ", 3], expected[8], [" ", 3], ["-", 1], [" ", 1]]
        valid = {"line_ops": runs, "definitions": [symbols.index(name) for name in names], "unindexed": False}
        for reply in (valid, None, {**valid, "line_ops": runs[:-1]}, {**valid, "lines": expected}):
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=lambda _, op, data:
                               reply if op == "unified-diff" else None) as probe,
                  patch.object(packet_module._Context, "changed_defs",
                               wraps=packet_module._Context.changed_defs) as fallback):
                lines, _, selected, gap = packet_module._changed_context("p.py", text, old, new)
            self.assertEqual((lines, selected, gap), (expected, names, outside))
            self.assertEqual(fallback.call_count, int(reply is not valid))
            payload = probe.call_args_list[0].args[2]
            self.assertEqual(payload["old_positions"], [5000, [0, None, *range(1, 4998), 4999]])
            self.assertLess(len(json.dumps(payload)), 1024 * 1024)
            if reply is valid:
                probe.assert_called_once()

    def test_large_aligned_popular_lines_share_normalization_or_recover_unchanged_rows(self):
        tail = ["    # same"] * 128 + [f"# anchor {i}" for i in range(4000)]
        old = ["def run():", "    return 0", *tail]
        new = ["def run():", "    return 1", *tail]
        args = ("p.py", "\r\n".join(old), "\n".join(new))
        diff = list(packet_module.difflib.unified_diff(old, new, "a/p.py", "b/p.py", lineterm=""))
        ops = [*diff[:3], [" ", 1], ["-", 1], ["+", 1], [" ", 3]]
        valid = {"line_ops": ops, "definitions": [0], "unindexed": False}
        for reply in (valid, None, {**valid, "definitions": [True]}, {**valid, "line_ops": ops[:-1]}):
            def request(_, action, payload):
                if action == "normalize-lines":
                    self.assertEqual(payload["change"]["definition_spans"], [(1, 2)])
                    return {"lines": [old, new], "change": reply}
                return None

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=request) as probe,
                  patch.object(packet_module, "_changed_context", wraps=packet_module._changed_context) as fallback):
                rows, (actual, _, names, outside), combined = packet_module._packet_change(*args)
            self.assertEqual((rows, actual, names, outside), (new, diff, ["run"], False))
            self.assertEqual(combined, reply is valid)
            self.assertEqual(fallback.call_count, int(reply is not valid))
            if combined:
                probe.assert_called_once()

    def test_popular_only_body_is_visible_without_marking_unchanged_functions(self):
        tail = [f"def f{i}(): return {i}" for i in range(20)] * 210
        old, new = ["# before", *tail], ["# after", *tail]
        args = ("p.py", "\n".join(old), "\n".join(new))
        with patch.object(NativeProbe, "available", return_value=False), \
                patch.object(NativeProbe, "request", return_value=None):
            _, (expected, _, names, outside), _ = packet_module._packet_change(*args)
        self.assertEqual((len(expected), names, outside), (3 + len(old) + len(new), [], True))
        valid = {"line_ops": [*expected[:3], ["-", len(old)], ["+", len(new)]],
                 "definitions": [], "unindexed": True}
        for change in (valid, {**valid, "unindexed": 1}, None):
            def request(_, action, payload):
                if action == "normalize-lines":
                    return {"lines": [old, new], "change": change}
                return None

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=request) as probe):
                _, (diff, _, selected, gap), combined = packet_module._packet_change(*args)
            self.assertEqual((diff, selected, gap), (expected, [], True))
            self.assertEqual(combined, change is valid)
            if combined:
                probe.assert_called_once()

    def test_ambiguous_old_lines_bypass_ordered_plan(self):
        old = ["same", "same", *map(str, range(4100))]
        new = old[1:]
        expected = list(packet_module.difflib.unified_diff(old, new, "a/p", "b/p", lineterm=""))
        # Duplicates cannot supply unique old positions. Both occurrences must
        # retain the same equality label, even when the aligner declines.
        ids = list(map(str, range(4101)))
        for reply in (None, {"line_ops": [*expected[:3], [" ", 4]]}):
            with patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value=reply) as probe, \
                    patch.object(packet_module.difflib, "unified_diff",
                                 wraps=packet_module.difflib.unified_diff) as fallback:
                diff, selection = packet_module._render_diff(old, new, "p", [])
            probe.assert_called_once_with("--review-packet-probe", "unified-diff", {
                "before": "a/p", "after": "b/p", "definition_spans": [],
                "aligned_lines": [["0", *ids], ids],
            })
            fallback.assert_called_once_with(old, new, "a/p", "b/p", lineterm="")
            self.assertEqual(diff, expected)
            self.assertIsNone(selection)

    def test_whole_removal_rejects_partial_or_inconsistent_runs(self):
        old = ["value"] * 10001
        expected = list(packet_module.difflib.unified_diff(old, [], "a/p", "b/p", lineterm=""))
        good = {"line_ops": [*expected[:3], ["-", len(old)]]}
        for reply in (good, None, {"lines": expected}, {"line_ops": [*expected[:3], ["-", 10000]]},
                      {"line_ops": [*expected[:3], ["+", len(old)]]}):
            with patch.object(NativeProbe, "request", return_value=reply) as probe, \
                    patch.object(packet_module.difflib, "unified_diff",
                                 wraps=packet_module.difflib.unified_diff) as fallback:
                self.assertEqual(packet_module._render_diff(old, [], "p"), (expected, None))
                self.assertEqual(fallback.call_count, int(reply is not good))
                self.assertEqual(probe.call_args.args[2]["whole_file"], [len(old), 0])

    def test_range_expansion_checks_empty_sides_and_unchanged_gaps(self):
        headers = ["--- a/p", "+++ b/p"]
        base = [str(i) for i in range(15)]
        changed = ["first", *base[1:-1], "last"]
        ranges = ["@@ -1,4 +1,4 @@", ["-", 1], ["+", 1], [" ", 3],
                  "@@ -12,4 +12,4 @@", [" ", 3], ["-", 1], ["+", 1]]
        for old, new, runs in [
            ([], ["+한"], ["@@ -0,0 +1 @@", ["+", 1]]),
            (["-한"], [], ["@@ -1 +0,0 @@", ["-", 1]]),
            (base, changed, ranges),
        ]:
            self.assertEqual(packet_module._expand_line_ops(headers + runs, old, new),
                             list(packet_module.difflib.unified_diff(old, new, "a/p", "b/p", lineterm="")))
        changed[6] = "hidden"
        self.assertIsNone(packet_module._expand_line_ops(headers + ranges, base, changed))

    def test_registered_native_diff_match_python(self):
        env = self.native_packet_environment()
        findings = [{"id": "review-1", "file": "notes.txt", "claim": "Check the changes",
                     "state": "fixed"}]
        old = [str(i) for i in range(14)]
        self.write("notes.txt", "\n".join(old))
        git(self.root, "add", "notes.txt")
        git(self.root, "commit", "-qm", "unique lines")
        for new, admitted in ((["inserted", *old[1:-1]], True), (["0", "0"], True),
                              (list(reversed(old)), True), ([str(i) for i in range(4097)], False)):
            with self.subTest(length=len(new), admitted=admitted):
                self.write("notes.txt", "\n".join(new))
                with patch.dict(os.environ, {**env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
                    expected = ReviewPacket.build(self.root, ["notes.txt"], findings=findings)
                results = {}
                original = NativeProbe.request

                def request(protocol, operation, payload):
                    result = original(protocol, operation, payload)
                    results[operation] = result
                    return result

                with patch.dict(os.environ, env, clear=True):
                    # The standalone, uncompressed protocol still caps each side at 4096.
                    raw = original("--review-packet-probe", "unified-diff", {
                        "before": "a/notes.txt", "after": "b/notes.txt", "old": old, "new": new,
                    })
                    self.assertEqual(raw is not None, admitted)
                    with patch.object(NativeProbe, "request", side_effect=request), patch.object(
                        packet_module.difflib, "unified_diff", side_effect=AssertionError("Python diff")
                    ):
                        actual = ReviewPacket.build(self.root, ["notes.txt"], findings=findings)
                self.assertEqual(actual, expected)
                self.assertIn("line_ops", results["normalize-lines"]["change"])
                self.assertNotIn("unified-diff", results)

    def test_popular_lines_affect_diff_but_do_not_select_unchanged_definitions(self):
        # With no uncommon anchor the displayed hunk replaces every line at 200.
        # The definition matcher still sees only the changed module comment.
        for size in (199, 200):
            body = ["def run():", "    pass"] * (size // 2 - 1)
            new = ["# new", *body, *(["    pass"] * (size - len(body) - 1))]
            old = ["# old", *new[1:]]
            with patch.object(NativeProbe, "available", return_value=False), patch.object(
                NativeProbe, "request", return_value=None,
            ):
                diff, _, names, unindexed = packet_module._changed_context("app.py", "\n".join(new), old, new)
            self.assertEqual(sum(row.startswith("+") for row in diff[2:]), size if size == 200 else 1)
            self.assertEqual((names, unindexed), ([], True))

    def test_shared_repeated_body_keeps_display_and_definition_matches_separate(self):
        tail = ["    pass"] * 2100
        old, new = ["def old():", *tail], ["def new():", *tail]
        expected = list(packet_module.difflib.unified_diff(old, new, "a/p", "b/p", lineterm=""))
        spans = [[1, 1], [2, len(new)]]
        self.assertEqual(len(expected), 3 + 2 * len(new))
        reference = packet_module.difflib.SequenceMatcher(None, old, new, autojunk=False)
        self.assertEqual(reference.get_matching_blocks()[0], (1, 1, len(tail)))
        valid = {"lines": expected, "definitions": [0], "unindexed": False}
        for reply in (valid, None, {**valid, "definitions": [False]}, {**valid, "lines": []}):
            with patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", return_value=reply) as probe, \
                    patch.object(packet_module.difflib, "unified_diff",
                                 wraps=packet_module.difflib.unified_diff) as fallback:
                lines, selection = packet_module._render_diff(old, new, "p", spans)
                self.assertEqual(lines, expected)
                self.assertEqual(selection, ([0], False) if reply is valid else None)
                self.assertEqual(fallback.call_count, int(not reply or not reply["lines"]))
                probe.assert_called_once()
                self.assertIs(probe.call_args.args[2]["allow_definition_overlap"], True)

    def test_separated_repeated_bodies_keep_shifted_changed_names_and_outside_rows(self):
        body = ["    pass"] * 1050
        first, last = ["def first():", *body], ["def last():", *body]
        old = ["def a(): return 0", *first, "def b(): return 0", *last, "def c(): return 0"]
        new = ["def a(): return 1", *first, "# shift", "def b(): return 1", *last, "def c(): return 1"]
        args = ("app.py", "\n".join(new), old, new)
        with patch.object(NativeProbe, "available", return_value=False), \
                patch.object(NativeProbe, "request", return_value=None):
            lines, _, names, outside = packet_module._changed_context(*args)
        self.assertEqual((names, outside), (["a", "b", "c"], True))
        good = {"lines": lines, "definitions": [0, 1, 2], "unindexed": True}
        for reply in (good, None, {**good, "definitions": [0, 1, 1]}, {**good, "unindexed": 1}):
            with patch.object(NativeProbe, "available", return_value=True), \
                    patch.object(NativeProbe, "request", side_effect=lambda _, op, data:
                                 reply if op == "unified-diff" else None) as probe, \
                    patch.object(packet_module._Context, "changed_defs",
                                 wraps=packet_module._Context.changed_defs) as fallback:
                display, _, selected, gap = packet_module._changed_context(*args)
            self.assertEqual((display, selected, gap), (lines, names, outside))
            self.assertEqual(fallback.call_count, int(reply is not good))
            self.assertIs(probe.call_args_list[0].args[2]["allow_definition_overlap"], True)

    def test_native_shifted_popular_runs_match_the_full_index(self):
        env = self.native_packet_environment()
        body = ["    pass"] * 1050
        old = ["# old", *body, "# replaced", *body, "# end"]
        new = ["# new", *body, "# shift", "# insert", *body, "# other"]
        spans = [[1, 1], [2, 1051], [1052, 1053], [1054, 2103], [2104, 2104]]
        with patch.dict(os.environ, env, clear=True), patch.object(
            packet_module.difflib, "unified_diff", side_effect=AssertionError("unexpected fallback"),
        ):
            lines, selected = packet_module._render_diff(old, new, "p", spans)
        self.assertEqual(selected, ([0, 2, 4], False))
        self.assertEqual(lines, list(packet_module.difflib.unified_diff(old, new, "a/p", "b/p", lineterm="")))

    def test_native_popular_line_selection_and_matching_budget(self):
        env = self.native_packet_environment()
        for count, admitted in ((198, True), (199, True), (2100, False)):
            tail = ["    pass"] * count
            old, new = ["def old():", *tail], ["def new():", *tail]
            with patch.dict(os.environ, env, clear=True):
                reply = NativeProbe.request("--review-packet-probe", "unified-diff", {
                    "old": old, "new": new, "before": "a", "after": "b",
                    "definition_spans": [[1, 1], [2, count + 1]],
                })
            if not admitted:
                self.assertIsNone(reply)
                with patch.dict(os.environ, env, clear=True), patch.object(
                    packet_module.difflib, "unified_diff", side_effect=AssertionError("unexpected Python diff"),
                ):
                    lines, selected = packet_module._render_diff(old, new, "p", [[1, 1], [2, count + 1]])
                self.assertEqual(selected, ([0], False))
                self.assertEqual(lines, list(packet_module.difflib.unified_diff(
                    old, new, "a/p", "b/p", lineterm="")))
                continue
            self.assertEqual(reply, {
                "lines": list(packet_module.difflib.unified_diff(old, new, "a", "b", lineterm="")),
                "definitions": [0], "unindexed": False,
            })

    def test_native_bounded_metadata_parsing_and_fallback(self):
        env = self.native_packet_environment()
        metadata = self.base / "metadata.json"
        request = NativeProbe.request
        with patch.dict(os.environ, env, clear=True), patch.object(NativeProbe, "request", wraps=request) as probe:
            text = '{"z":null,"a":[true,2],"z":"한글"}'
            metadata.write_text(text, encoding="utf-8")
            actual = packet_module._read_bounded_json(str(metadata))
            self.assertEqual(list(actual.items()), list(json.loads(text).items()))
            self.assertEqual(probe.call_args.args[1], "parse-metadata")
            self.assertEqual(request(*probe.call_args.args), {"value": actual})
            for text in ('[18446744073709551616,1.25]', r'["\ud800"]'):
                metadata.write_text(text, encoding="utf-8")
                self.assertEqual(packet_module._read_bounded_json(str(metadata)), json.loads(text))
                self.assertIsNone(request(*probe.call_args.args))
            probe.reset_mock()
            link = self.base / "link.json"
            link.symlink_to(metadata)
            with self.assertRaisesRegex(ValueError, "cannot be a symlink"):
                packet_module._read_bounded_json(str(link))
            metadata.write_text(" " * 65537, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "exceeds size limit"):
                packet_module._read_bounded_json(str(metadata))
            probe.assert_not_called()

    def test_native_standalone_render_matches_python_bytes(self):
        env = self.native_packet_environment()
        packet = {"schema_version": 1, "z": ["한글\n", {"b": True, "a": 42}], "a": {}}
        with patch.dict(os.environ, {**env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            expected = ReviewPacket.render(packet)
        request = NativeProbe.request
        with patch.dict(os.environ, env, clear=True), patch.object(NativeProbe, "request", wraps=request) as probe:
            self.assertEqual(ReviewPacket.render(packet), expected)
            probe.assert_called_once_with("--review-packet-probe", "render-packet", packet)
            self.assertEqual(request(*probe.call_args.args), {"text": expected})
            probe.reset_mock()
            for value in ({1: "numeric"}, 1.25):
                packet["a"] = value
                self.assertEqual(ReviewPacket.render(packet), json.dumps(packet, ensure_ascii=False,
                                                                        indent=1, sort_keys=True) + "\n")
            probe.assert_not_called()

    def test_changed_method_with_called_helpers_and_text_diff(self):
        packet = ReviewPacket.build(self.root, ["app.py", "notes.txt"])
        found = {(item["symbol"], item["role"]) for item in packet["definitions"]}
        self.assertEqual(found, {("Service.run", "changed"), ("Service.scale", "helper"), ("helper", "helper")})
        run = next(item for item in packet["definitions"] if item["symbol"] == "Service.run")
        source = (self.root / "app.py").read_text(encoding="utf-8").split("\n")
        self.assertEqual(run["path"], "app.py")
        self.assertEqual(run["lines"], source[run["start_line"] - 1:run["end_line"]])
        self.assertEqual([item["path"] for item in packet["diffs"]], ["app.py", "notes.txt"])
        self.assertIn("+second", packet["diffs"][1]["lines"])
        self.assertIn({"kind": "definition", "path": "notes.txt", "reason": "unsupported_language"}, packet["omissions"])
        self.assertEqual(packet["head"], git(self.root, "rev-parse", "HEAD"))
        entry = packet["files"][0]
        self.assertEqual(entry["status"], "modified")
        self.assertEqual(entry["sha256"], hashlib.sha256((self.root / "app.py").read_bytes()).hexdigest())
        self.assertTrue(packet["context_only"] and packet["no_execution"])

    def test_direct_helpers_share_one_plan_across_changed_definitions(self):
        import agent_review_packet_context as context

        source = (
            "def shared(): pass\n"
            "class C:\n"
            "    def run(self): self.next(); self.step(); shared(); self.run()\n"
            "    def next(self): pass\n"
            "    def step(self): pass\n"
            "class D:\n"
            "    @classmethod\n"
            "    def run(cls): shared(); cls.step(); other.step()\n"
            "    async def step(self): pass\n"
        )
        self.write("big.py", source)
        git(self.root, "add", "big.py")
        git(self.root, "commit", "-qm", "two owners")
        self.write("big.py", source.replace("self.next()", "self.next(1)").replace(
            "next(self): pass", "next(self): return 1").replace("cls.step()", "cls.step(1)"))
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = ReviewPacket.build(self.root, ["big.py"])
        selected = ["C.step", "shared", "D.step"]
        self.assertEqual([d["symbol"] for d in expected["definitions"]],
                         ["C.run", "C.next", "D.run", *selected])
        for helpers in (selected, None, ["C.next"], ["C.step", "C.step"], [False]):
            calls = []

            def request(protocol, action, payload):
                if action != "review-packet-context-plan" or payload["mode"] != "helpers":
                    return None
                calls.append(payload["calls"])
                return None if helpers is None else {"helpers": helpers}

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=request),
                  patch.object(context, "_local_helpers", wraps=context._local_helpers) as fallback):
                actual = ReviewPacket.build(self.root, ["big.py"])
            self.assertEqual(actual, expected)
            self.assertEqual(fallback.call_count, int(helpers != selected))
            self.assertEqual(calls, [[
                ["C.run", [[True, "next"], [True, "step"], [False, "shared"], [True, "run"]]],
                ["C.next", []],
                ["D.run", [[False, "shared"], [True, "step"]]],
            ]])

    def test_oversized_helper_owners_resolve_by_slot_without_crossing_classes(self):
        import agent_review_packet_context as context

        parent = "한" * 160
        source = (f"class {parent}:\n"
                  "    def run(self): self.step(); shared(); self.next()\n"
                  "    def next(self): pass\n    def step(self): pass\n" +
                  "".join(f"    def f{i}(self): pass\n" for i in range(1200)) +
                  "class Other:\n    def run(cls): cls.step(); shared()\n"
                  "    async def step(self): pass\ndef shared(): pass\n")
        self.assertLess(len(source.encode()), 256 * 1024)
        index = context.ReviewContext.index(source)
        changed = [f"{parent}.run", "Other.run", f"{parent}.next"]
        with patch.object(NativeProbe, "available", return_value=False):
            expected = context.ReviewContext.helpers(index, changed)
        self.assertEqual(expected, [f"{parent}.step", "shared", "Other.step"])
        names = [name for name in index if name not in (parent, "Other")]
        self.assertGreater(len(json.dumps(names)), 1024 * 1024)
        slots = [names.index(name) for name in expected]
        for reply in (slots, [False], [-1], [len(names)], [slots[0]] * 2,
                      [names.index(changed[2])], None):
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value={"helper_slots": reply}) as probe,
                  patch.object(context, "_local_helpers", wraps=context._local_helpers) as fallback):
                self.assertEqual(context.ReviewContext.helpers(index, changed), expected)
            self.assertEqual(fallback.call_count, int(reply is not slots))
            probe.assert_called_once()
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), 1024 * 1024)
            self.assertEqual([payload["func_keys"][i] for i in slots],
                             [(1, "step"), (0, "shared"), (2, "step")])
            self.assertEqual(payload["calls"][-1], [names.index(changed[2]), []])

    def test_nested_calls_share_target_table_without_sharing_resolved_helpers(self):
        import agent_review_packet_context as context

        source = ("class C:\n    def step(self): pass\n    def run(self):\n        self.step()\n"
                  "        def inner():\n            step()\n            def leaf():\n                "
                  + "step();" * 22000 +
                  "\nclass D:\n    def step(cls): pass\n    def run(cls): cls.step()\ndef step(): pass\n")
        self.assertLess(len(source.encode()), 256 * 1024)
        index = context.ReviewContext.index(source)
        owners = ["C.run", "C.run.inner", "C.run.inner.leaf", "D.run"]
        names = [name for name in index if name not in ("C", "D")]
        with patch.object(NativeProbe, "available", return_value=False):
            expected = context.ReviewContext.helpers(index, owners)
        self.assertEqual(expected, ["C.step", "step", "D.step"])
        slots = [names.index(name) for name in expected]
        for reply in (slots, [names.index("D.run")], [False], [slots[0]] * 2, None):
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value={"helper_slots": reply}) as probe,
                  patch.object(context, "_local_helpers", wraps=context._local_helpers) as fallback):
                self.assertEqual(context.ReviewContext.helpers(index, owners), expected)
            self.assertEqual(fallback.call_count, int(reply is not slots))
            probe.assert_called_once()
            payload = probe.call_args.args[2]
            self.assertLess(len(json.dumps(payload)), 1024 * 1024)
            self.assertEqual(payload["call_targets"], [(True, "step"), (False, "step")])
            self.assertEqual(payload["mode"], "nested_helpers")
            self.assertEqual(payload["events"], [(2, 0), (3, 1)] + [(4, 1)] * 22000 + [(2, 0)])
            self.assertEqual(payload["calls"], [
                [names.index("C.run"), [0, 22002]],
                [names.index("C.run.inner"), [1, 22002]],
                [names.index("C.run.inner.leaf"), [2, 22002]],
                [names.index("D.run"), [22002, 22003]],
            ])

    def test_interleaved_nested_calls_rank_the_first_visible_helper_per_owner(self):
        import agent_review_packet_context as context

        leaf = "task" * 30
        source = ("class C:\n    def step(self): pass\n    def outer(self):\n"
                  "        def step(): pass\n" +
                  "".join("    " * (2 + n) + f"def inner{n}():\n" for n in range(5)) +
                  "    " * 7 + f"self.step();{leaf}();" * 1600 +
                  f"\n        early()\ndef {leaf}(): pass\ndef early(): pass\n")
        self.assertLess(len(source.encode()), 256 * 1024)
        index = context.ReviewContext.index(source)
        names = [name for name in index if name != "C"]
        changed = ["C.outer"]
        for n in range(5):
            changed.append(changed[-1] + f".inner{n}")
        for order, expected in [(changed, ["early", "C.step", leaf, "C.outer.step"]),
                                (changed[::-1], [leaf, "C.outer.step", "early", "C.step"])]:
            with patch.object(NativeProbe, "available", return_value=False):
                self.assertEqual(context.ReviewContext.helpers(index, order), expected)
            slots = [names.index(name) for name in expected]
            for reply in (slots, [names.index(changed[-1])], None):
                with (patch.object(NativeProbe, "available", return_value=True),
                      patch.object(NativeProbe, "request", return_value={"helper_slots": reply}) as probe,
                      patch.object(context, "_local_helpers", wraps=context._local_helpers) as fallback):
                    self.assertEqual(context.ReviewContext.helpers(index, order), expected)
                self.assertEqual(fallback.call_count, int(reply is not slots))
                probe.assert_called_once()
                request = probe.call_args.args[2]
                self.assertLess(len(json.dumps(request)), 1024 * 1024)
                repeated_bytes = sum(len(request["call_targets"][slot][1])
                                     for _, (start, end) in request["calls"]
                                     for _, slot in request["events"][start:end])
                self.assertGreater(repeated_bytes, 1024 * 1024)

    def test_distinct_bare_helpers_take_the_first_covering_owner_before_depth(self):
        import agent_review_packet_context as context

        targets = ["task" * 30 + str(i) for i in range(1450)]
        source = ("def outer():\n" + "".join(" " * i + f"def part{i}():\n" for i in range(1, 7))
                  + " " * 7 + ";".join(name + "()" for name in targets) + "\n"
                  + " early()\n " + targets[-1] + "()\n"
                  + f"def early(): pass\ndef {targets[0]}(): pass\ndef {targets[-1]}(): pass\n")
        self.assertLess(len(source.encode()), 256 * 1024)
        index = context.ReviewContext.index(source)
        names = list(index)
        owners = ["outer"]
        for i in range(1, 7):
            owners.append(owners[-1] + f".part{i}")
        for changed, expected in ((owners, ["early", targets[-1], targets[0]]),
                                  (owners[::-1], [targets[0], targets[-1], "early"])):
            with patch.object(NativeProbe, "available", return_value=False):
                self.assertEqual(context.ReviewContext.helpers(index, changed), expected)
            slots = [names.index(name) for name in expected]
            for reply in (slots, [False], slots * 2, None):
                with (patch.object(NativeProbe, "available", return_value=True),
                      patch.object(NativeProbe, "request", return_value={"helper_slots": reply}) as probe,
                      patch.object(context, "_local_helpers", wraps=context._local_helpers) as fallback):
                    self.assertEqual(context.ReviewContext.helpers(index, changed), expected)
                self.assertEqual(fallback.call_count, int(reply is not slots))
                probe.assert_called_once()
                request = probe.call_args.args[2]
                self.assertLess(len(json.dumps(request)), 1024 * 1024)
                self.assertEqual(request["mode"], "nested_helpers")
                self.assertEqual(len(request["call_targets"]), len(targets) + 1)
                self.assertGreater(len(owners) * sum(map(len, targets)), 1024 * 1024)

    def test_distinct_member_helpers_remain_bound_to_each_nested_receiver(self):
        import agent_review_packet_context as context

        targets = ["member" * 20 + str(i) for i in range(1400)]
        source = ("class C:\n"
                  f" def {targets[0]}(self): pass\n def {targets[-1]}(self): pass\n"
                  " def outer(self):\n"
                  f"  def {targets[0]}(): pass\n  def {targets[1]}(): pass\n"
                  + "".join(" " * (i + 1) + f"def part{i}():\n" for i in range(1, 7))
                  + " " * 8 + ";".join("self." + name + "()" for name in targets)
                  + f"\n  self.{targets[-1]}()\n  early()\ndef early(): pass\n")
        self.assertLess(len(source.encode()), 256 * 1024)
        index = context.ReviewContext.index(source)
        names = [name for name in index if name != "C"]
        owners = ["C.outer"]
        for i in range(1, 7):
            owners.append(owners[-1] + f".part{i}")
        outer = ["C." + targets[-1], "early", "C." + targets[0]]
        inner = ["C.outer." + name for name in targets[:2]]
        for changed, expected in ((owners, outer + inner), (owners[::-1], inner + outer)):
            with patch.object(NativeProbe, "available", return_value=False):
                self.assertEqual(context.ReviewContext.helpers(index, changed), expected)
            slots = [names.index(name) for name in expected]
            for reply in (slots, [names.index(owners[0])], slots * 2, None):
                with (patch.object(NativeProbe, "available", return_value=True),
                      patch.object(NativeProbe, "request", return_value={"helper_slots": reply}) as probe,
                      patch.object(context, "_local_helpers", wraps=context._local_helpers) as fallback):
                    self.assertEqual(context.ReviewContext.helpers(index, changed), expected)
                self.assertEqual(fallback.call_count, int(reply is not slots))
                probe.assert_called_once()
                request = probe.call_args.args[2]
                self.assertLess(len(json.dumps(request)), 1024 * 1024)
                self.assertEqual(request["mode"], "nested_helpers")
                member_bytes = sum(len(leaf) for member, leaf in request["call_targets"] if member)
                self.assertGreater(member_bytes * len(owners), 1024 * 1024)

    def test_nested_order_matches_breadth_first_across_owners_without_rewalking(self):
        import agent_review_packet_context as context

        index = context.ReviewContext.index(
            "class C:\n"
            "    def run(self):\n"
            "        def step(): pass\n"
            "        async def inner(): self.step(); shared()\n"
            "        early(); self.run()\n"
            "    def step(self): pass\n"
            "def shared(): pass\ndef early(): pass\n")
        names = [name for name in index if name != "C"]
        for changed in (["C.run", "C.run.inner"], ["C.run.inner", "C.run"]):
            with patch.object(NativeProbe, "available", return_value=False):
                expected = context.ReviewContext.helpers(index, changed)

            def request(protocol, action, payload):
                self.assertEqual((protocol, action, payload["mode"]),
                                 ("--completion-probe", "review-packet-context-plan", "nested_helpers"))
                self.assertEqual(len(payload["events"]), 4)
                keys, selected = payload["func_keys"], []
                for slot, (start, end) in payload["calls"]:
                    rows = sorted(payload["events"][start:end], key=lambda event: event[0])
                    for _, target in rows:
                        member, leaf = payload["call_targets"][target]
                        key = (keys[slot][0] if member else 0, leaf)
                        if key in keys and names[keys.index(key)] not in changed:
                            selected.append(keys.index(key))
                return {"helper_slots": list(dict.fromkeys(selected))}

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=request) as probe,
                  patch.object(context, "_direct_calls", side_effect=AssertionError("repeated walk"))):
                self.assertEqual(context.ReviewContext.helpers(index, changed), expected)
            probe.assert_called_once()

    def test_oversized_definition_names_use_sorted_slots_and_recover_bad_selections(self):
        import agent_review_packet_context as context

        parent = "한" * 160
        source = (f"class {parent}:\n" +
                  "".join(f"    def f{i}(self): pass\n" for i in range(1200)) +
                  "    def wrap(self):\n        def nested(): pass\n        return nested()\n")
        self.assertLess(len(source.encode()), 256 * 1024)
        index = context.ReviewContext.index(source)
        names, spans = context.ReviewContext.spans(index)
        self.assertGreater(len(json.dumps(names)), 1024 * 1024)
        new = source.splitlines()
        old = ["# removed", *new[:2], "# removed", *new[2:-2], "        def nested(): return 1", new[-1]]
        with patch.object(NativeProbe, "available", return_value=False):
            expected = context.ReviewContext.changed_defs(index, old, new)
        self.assertEqual(expected, ([f"{parent}.f0", f"{parent}.f1", f"{parent}.wrap.nested"], True))
        slots = [names.index(name) for name in expected[0]]
        valid = {"definitions": slots, "unindexed": True}
        for reply in (valid, None, {**valid, "unindexed": 1}, {**valid, "extra": []},
                      *({**valid, "definitions": bad} for bad in ([True], [-1], [len(names)], [0, 0], None))):
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value=reply) as probe,
                  patch.object(context, "_changed_lines", wraps=context._changed_lines) as lines):
                self.assertEqual(context.ReviewContext.changed_defs(index, old, new), expected)
            self.assertEqual(lines.call_count, 1 + int(reply is not valid))
            probe.assert_called_once()
            payload = probe.call_args.args[2]
            self.assertEqual(payload, {"mode": "changed_ranges", "definition_spans": spans,
                                      "gaps": [(0, 0), (2, 2), (1202, 1203)], "line_count": len(new)})
            self.assertLess(len(json.dumps(payload)), 1024 * 1024)

    def test_dense_short_file_uses_ranges_with_deletions_nested_functions_and_ties(self):
        import agent_review_packet_context as context

        owners = [f"f{i:03d}" for i in reversed(range(256))]
        new = [f"def {name}(): pass" for name in owners] + [
            "def left(): pass", "def right(): pass", "def outer():",
            "    def inner(): pass", "    return inner()"]
        old = ["# before", new[256], "def removed(): pass", *new[257:259],
               "    def inner(): return 1", new[-1]]
        index = context.ReviewContext.index("\n".join(new))
        # A second symbol at the same span wins by name, not insertion order.
        index["alias"] = index[owners[0]]
        names, spans = context.ReviewContext.spans(index)
        with patch.object(NativeProbe, "available", return_value=False):
            expected = context.ReviewContext.changed_defs(index, old, new)
        self.assertEqual(expected, (["alias", *owners[1:], "left", "right", "outer.inner"], False))
        valid = {"definitions": [names.index(name) for name in expected[0]], "unindexed": False}
        for reply in (valid, None, dict(valid, definitions=[True]), dict(valid, definitions=[0, 0])):
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value=reply) as probe,
                  patch.object(context, "_changed_lines", wraps=context._changed_lines) as expanded):
                self.assertEqual(context.ReviewContext.changed_defs(index, old, new), expected)
            self.assertEqual(expanded.call_count, int(reply is not valid))
            probe.assert_called_once_with("--review-packet-probe", "unified-diff", {
                "mode": "changed_ranges", "definition_spans": spans, "line_count": len(new),
                "gaps": [(0, 256), (257, 257), (259, 260)],
            })

    def test_named_selection_rejects_class_duplicate_and_impossible_results(self):
        import agent_review_packet_context as context

        new = ["class C:", "    def run(self):", "        return 1", "def other(): pass"]
        old = [new[0], "    def prior(self):", "        return 2", new[-1]]
        index = context.ReviewContext.index("\n".join(new))
        valid = {"names": ["C.run"], "unindexed": False}
        for reply in (valid, dict(valid, names=["C"]), dict(valid, names=["C.run", "C.run"]),
                      dict(valid, names=[]), dict(valid, names=["C.run", "other"], unindexed=True)):
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value=reply) as probe,
                  patch.object(context, "_changed_lines", wraps=context._changed_lines) as expanded):
                self.assertEqual(context.ReviewContext.changed_defs(index, old, new), (["C.run"], False))
            self.assertEqual(expanded.call_count, 1 + int(reply is not valid))
            self.assertEqual(probe.call_args.args[2]["mode"], "changed_defs")

    def test_dense_changed_lines_stay_in_one_bounded_range(self):
        import agent_review_packet_context as context

        new = ["def run(): pass"] + [""] * 160000
        index = context.ReviewContext.index("\n".join(new))
        self.assertGreater(len(json.dumps(list(range(1, len(new) + 1)))), 1024 * 1024)
        with (patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", return_value={"definitions": [0], "unindexed": True}) as probe,
              patch.object(context, "_changed_lines", side_effect=AssertionError)):
            self.assertEqual(context.ReviewContext.changed_defs(index, ["# before"], new), (["run"], True))
        probe.assert_called_once_with("--review-packet-probe", "unified-diff", {
            "mode": "changed_ranges", "definition_spans": [(1, 1)], "gaps": [(0, len(new))], "line_count": len(new),
        })

    def test_changed_definitions_share_the_native_diff_request(self):
        with patch.dict(os.environ, {"MORU_LAUNCHER_BACKEND": "python"}):
            expected = ReviewPacket.build(self.root, ["app.py"])
        baseline = packet_module._Context.changed_defs

        for selection, fallback_expected in (
            ({"definitions": [1], "unindexed": False}, False),
            ({"definitions": [True], "unindexed": False}, True),
            ({}, True),
        ):
            with self.subTest(selection=selection):
                calls = []

                def request(protocol, operation, payload):
                    if operation != "unified-diff":
                        return None
                    calls.append((protocol, payload))
                    return {"lines": expected["diffs"][0]["lines"], **selection}

                with (patch.object(NativeProbe, "available", return_value=True),
                      patch.object(NativeProbe, "request", side_effect=request),
                      patch.object(packet_module._Context, "changed_defs", wraps=baseline) as fallback):
                    actual = ReviewPacket.build(self.root, ["app.py"])
                self.assertEqual(actual, expected)
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0][0], "--review-packet-probe")
                names, spans = packet_module._Context.spans(packet_module._Context.index(
                    (self.root / "app.py").read_text(encoding="utf-8"),
                ))
                self.assertEqual(names[1], "Service.run")
                self.assertEqual(calls[0][1]["definition_spans"], spans)
                self.assertEqual(fallback.call_count, int(fallback_expected))

    def test_source_sentinel_is_never_executed(self):
        ReviewPacket.render(ReviewPacket.build(self.root, ["app.py"], contexts=["app.py:helper"]))
        self.assertFalse((self.root / "EXECUTED").exists())

    def test_native_snapshots_match_exact_packets_for_bom_and_binary_sources(self):
        from native_launcher_support import NATIVE, install
        from native_pretool_support import environment

        if not NATIVE.is_file():
            self.skipTest("native test artifact unavailable")
        home = self.base / "home"
        home.mkdir()
        install(home)
        (self.root / "notes.txt").write_bytes(b"\xef\xbb\xbffirst\r\n" + "한글😀\r\n".encode())
        (self.root / "binary.dat").write_bytes(b"bad\xff\x00data")
        git(self.root, "add", "binary.dat")
        paths = ["notes.txt", "binary.dat", "fixtures.py"]
        env = environment(self.base)
        original = NativeProbe.snapshot_review_source
        observed = []

        def inspect(handle):
            reply = original(handle)
            self.assertIsNotNone(reply)
            self.assertEqual(handle.tell(), 0)
            observed.append(reply["kind"])
            return reply

        with patch.dict(os.environ, {**env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            expected = ReviewPacket.render(ReviewPacket.build(self.root, paths))
        with patch.dict(os.environ, env, clear=True):
            with patch.object(NativeProbe, "snapshot_review_source", side_effect=AssertionError("unbatched read")):
                self.assertEqual(ReviewPacket.render(ReviewPacket.build(self.root, paths)), expected)
            with patch.object(packet_module, "_native_guard_load", return_value=None), \
                    patch.object(NativeProbe, "snapshot_review_source", side_effect=inspect):
                packet = ReviewPacket.build(self.root, paths)
        self.assertEqual(ReviewPacket.render(packet), expected)
        self.assertEqual(observed, ["text", "binary", "text"])
        self.assertEqual(packet["files"][2]["status"], "unchanged")
        self.assertTrue(any(item["reason"] == "binary" for item in packet["omissions"]))

    def test_snapshot_uses_only_the_admitted_regular_descriptor(self):
        from native_launcher_support import NATIVE, install
        from native_pretool_support import environment

        if not NATIVE.is_file():
            self.skipTest("native test artifact unavailable")
        home = self.base / "home"
        home.mkdir()
        install(home)
        env = environment(self.base)
        selected = self.root / "notes.txt"
        with patch.dict(os.environ, env, clear=True), selected.open("rb") as handle:
            handle.seek(3)
            selected.rename(self.root / "moved.txt")
            self.write("notes.txt", "replacement\n")
            reply = NativeProbe.snapshot_review_source(handle)
            self.assertEqual(reply["data"], "first\nsecond\n")
            self.assertEqual(handle.tell(), 3)
        selected.write_bytes(b"x" * (256 * 1024 + 1))
        with patch.dict(os.environ, env, clear=True), selected.open("rb") as handle:
            self.assertEqual(NativeProbe.snapshot_review_source(handle), {"kind": "oversize"})
        with patch.dict(os.environ, env, clear=True), open(os.devnull, "rb") as device:
            self.assertIsNone(NativeProbe.snapshot_review_source(device))

    def test_native_git_snapshots_follow_captured_commit_when_head_moves(self):
        from native_launcher_support import NATIVE, install
        from native_pretool_support import environment

        if not NATIVE.is_file():
            self.skipTest("native test artifact unavailable")
        home = self.base / "home"
        home.mkdir()
        install(home)
        before = b"\xef\xbb\xbf" + "한글\r\n".encode()
        binary = b"raw\xff\x00"
        (self.root / "notes.txt").write_bytes(before)
        (self.root / "history.bin").write_bytes(binary)
        git(self.root, "add", "notes.txt", "history.bin")
        git(self.root, "commit", "-q", "-m", "baseline snapshot")
        baseline = git(self.root, "rev-parse", "HEAD")
        self.write("notes.txt", "later version\n")
        git(self.root, "add", "notes.txt")
        git(self.root, "commit", "-q", "-m", "moved snapshot")
        newer = git(self.root, "rev-parse", "HEAD")
        git(self.root, "update-ref", "HEAD", baseline)
        env = environment(self.base)
        paths = ["notes.txt", "history.bin"]
        with patch.dict(os.environ, {**env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            expected = ReviewPacket.render(ReviewPacket.build(self.root, paths))
        git_call = packet_module._git
        snapshot = NativeProbe.snapshot_review_blob
        refs, kinds = [], []

        def move_during_read(root, args, **kwargs):
            if args[0] == "cat-file":
                if args[1] == "blob" and len(refs) == 1:
                    git(self.root, "update-ref", "HEAD", newer)
                refs.append(args[2])
            return git_call(root, args, **kwargs)

        def inspect(data):
            description = snapshot(data)
            self.assertIsNotNone(description)
            kinds.append(description["kind"])
            return description

        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(snapshot(b"x" * (256 * 1024 + 1)), {"kind": "oversize"})
            # Exercise the per-blob reader when the combined snapshot declines.
            with patch.object(packet_module, "_native_guard_load", return_value=None), \
                    patch.object(packet_module, "_git", side_effect=move_during_read), \
                    patch.object(NativeProbe, "snapshot_review_blob", side_effect=inspect):
                actual = ReviewPacket.build(self.root, paths)
        self.assertEqual(actual["head"], baseline)
        self.assertEqual(git(self.root, "rev-parse", "HEAD"), newer)
        self.assertEqual(ReviewPacket.render(actual), expected)
        self.assertEqual(kinds, ["text", "binary"])
        self.assertEqual(refs, [f"{baseline}:./{path}" for path in paths for _ in range(2)])
        self.assertEqual(actual["files"][0]["head_sha256"], hashlib.sha256(before).hexdigest())
        self.assertEqual(actual["files"][1]["head_sha256"], hashlib.sha256(binary).hexdigest())

    def test_native_cli_assembles_and_renders_exact_output_without_overwriting(self):
        from native_launcher_support import NATIVE, install
        from native_pretool_support import environment

        if not NATIVE.is_file():
            self.skipTest("native test artifact unavailable")
        home = self.base / "home"
        home.mkdir()
        install(home)
        env = environment(self.base)
        self.write("notes.txt", "first\n한글😀\n")
        args = ["--project", str(self.root), "--path", "notes.txt", "--max-bytes", "4096"]
        reference = self.base / "reference.json"
        target = self.base / "native.json"
        with patch.dict(os.environ, {**env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            self.assertEqual(_main([*args, "--output", str(reference)]), 0)
        request = NativeProbe.request
        actions = []

        def observe(protocol, action, payload):
            result = request(protocol, action, payload)
            if action == "assemble":
                self.assertEqual(protocol, "--review-packet-probe")
                self.assertIs(payload["render_output"], True)
                self.assertNotIn(str(target), str(payload))
            elif action == "write-output":
                self.assertEqual(payload["path"], str(target))
            actions.append((action, result))
            return result

        mask = os.umask(0o027)
        try:
            with patch.dict(os.environ, env, clear=True), \
                    patch.object(NativeProbe, "request", side_effect=observe), \
                    patch.object(ReviewPacket, "render", side_effect=AssertionError("Python rendering")):
                self.assertEqual(_main([*args, "--output", str(target)]), 0)
                self.assertEqual([action for action, _ in actions], [
                    "review-packet-guard-load", "normalize-lines", "assemble", "output-support", "write-output",
                ])
                self.assertEqual(list(actions[0][1]["loaded"]), ["notes.txt"])
                self.assertEqual(actions[-1][1], {"written": True})
                with contextlib.redirect_stderr(io.StringIO()) as errors:
                    self.assertEqual(_main([*args, "--output", str(target)]), 2)
                self.assertEqual(actions[-1], ("write-output", {"written": False}))
                self.assertIn("a local file could not be read, parsed or written", errors.getvalue())
        finally:
            os.umask(mask)
        self.assertEqual(target.stat().st_mode & 0o777, 0o640)
        self.assertEqual(target.read_bytes(), reference.read_bytes())
        self.assertTrue(target.read_bytes().endswith(b"}\n"))

    def test_cli_renders_packet_from_older_native_assembly(self):
        from native_launcher_support import NATIVE, install
        from native_pretool_support import environment

        if not NATIVE.is_file():
            self.skipTest("native test artifact unavailable")
        home = self.base / "home"
        home.mkdir()
        install(home)
        env = environment(self.base)
        target = self.base / "old-native.json"
        request = NativeProbe.request

        def old_protocol(protocol, action, payload):
            if action in {"review-packet-guard-load", "normalize-lines", "unified-diff", "render-packet", "output-support"}:
                return None
            self.assertEqual(action, "assemble")
            reply = request(protocol, action, {key: value for key, value in payload.items() if key != "render_output"})
            self.assertEqual(set(reply), {"packet"})
            return reply

        with patch.dict(os.environ, {**env, "MORU_LAUNCHER_BACKEND": "python"}, clear=True):
            expected = ReviewPacket.render(ReviewPacket.build(self.root, ["notes.txt"])).encode()
        with patch.dict(os.environ, env, clear=True), patch.object(NativeProbe, "request", side_effect=old_protocol):
            self.assertEqual(_main(["--project", str(self.root), "--path", "notes.txt", "--output", str(target)]), 0)
        self.assertEqual(target.read_bytes(), expected)

    def test_review_cli_does_not_replay_native_write_after_response_loss(self):
        from native_launcher_support import NATIVE, install
        from native_pretool_support import environment

        if not NATIVE.is_file():
            self.skipTest("native test artifact unavailable")
        home = self.base / "home"
        home.mkdir()
        install(home)
        target = self.base / "native.json"
        run = subprocess.run
        original_open = open
        completed_writes = []

        def lose_response(argv, **kwargs):
            result = run(argv, **kwargs)
            if argv[-2:] == ["--review-packet-probe", "write-output"]:
                self.assertEqual(result.returncode, 0)
                self.assertEqual(json.loads(result.stdout)["result"], {"written": True})
                completed_writes.append(True)
                return subprocess.CompletedProcess(argv, 1, b"", b"")
            return result

        def forbid_output_replay(path, mode="r", **kwargs):
            self.assertFalse("x" in mode and Path(path) == target, "Python write replay")
            return original_open(path, mode, **kwargs)

        with patch.dict(os.environ, environment(self.base), clear=True), \
                patch.object(subprocess, "run", side_effect=lose_response), \
                patch("builtins.open", side_effect=forbid_output_replay), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(_main(["--project", str(self.root), "--path", "notes.txt", "--output", str(target)]), 2)
        self.assertEqual(completed_writes, [True])
        self.assertEqual(json.loads(target.read_bytes())["kind"], "review_packet")

    def test_changed_duplicate_setter_reports_unindexed_context(self):
        before = 'class C:\n    @property\n    def x(self):\n        return 1\n    @x.setter\n    def x(self, value):\n        self.value = value\n'
        self.write('setter.py', before)
        git(self.root, 'add', 'setter.py')
        git(self.root, 'commit', '-qm', 'setter base')
        self.write('setter.py', before.replace('self.value = value', 'self.value = int(value)'))
        packet = ReviewPacket.build(self.root, ['setter.py'])
        self.assertIn({'kind': 'definition', 'path': 'setter.py', 'reason': 'outside_indexed_definition'}, packet['omissions'])
        self.assertTrue(packet['diffs'])

    def test_large_line_count_has_an_explicit_budget_omission(self):
        self.write('big.py', 'x = 1\n' * 5000)
        packet = ReviewPacket.build(self.root, ['big.py'])
        self.assertIn({'kind': 'source', 'path': 'big.py', 'reason': 'source_line_budget'}, packet['omissions'])
        self.assertEqual([], packet['definitions'])

    def test_section_count_is_bounded_with_explicit_omissions(self):
        self.write('big.py', ''.join(f'def item{i}():\n    return {i}\n\n' for i in range(150)))
        packet = ReviewPacket.build(self.root, ['big.py'], contexts=['fixtures.py:Fixture'], max_bytes=500000)
        self.assertLessEqual(len(packet['definitions']) + len(packet['diffs']), 128)
        self.assertTrue(any(item['reason'] == 'section_count_budget' for item in packet['omissions']))
        self.assertEqual(['Fixture'], [item['symbol'] for item in packet['contexts']])

    def test_explicit_class_context_and_missing_symbol(self):
        packet = ReviewPacket.build(self.root, ["app.py"], contexts=CONTEXTS)
        found = {item["symbol"]: item for item in packet["contexts"]}
        self.assertEqual(set(found), {"Fixture", "unrelated"})
        self.assertIn('    name = "fixture-marker"', found["Fixture"]["lines"])
        self.assertEqual((found["Fixture"]["start_line"], found["Fixture"]["end_line"]), (1, 5))
        missing = {"kind": "context", "path": "fixtures.py", "reason": "symbol_not_found", "symbol": "Missing"}
        self.assertIn(missing, packet["omissions"])
        roles = [(item["path"], item["role"]) for item in packet["files"]]
        self.assertEqual(roles, [("app.py", "selected"), ("fixtures.py", "context")])

    def test_same_inputs_give_identical_bytes(self):
        first = ReviewPacket.build(self.root, ["app.py", "notes.txt"], contexts=CONTEXTS, checks=CHECKS)
        second = ReviewPacket.build(self.root, ["app.py", "notes.txt"], contexts=CONTEXTS, checks=CHECKS)
        text = ReviewPacket.render(first)
        self.assertEqual(text.encode("utf-8"), ReviewPacket.render(second).encode("utf-8"))
        self.assertEqual(first["packet_sha256"], second["packet_sha256"])
        self.assertEqual(json.loads(text), first)
        self.assertNotIn(str(self.base), text)
        self.assertEqual(first["checks"]["items"], CHECKS)
        self.assertIn("not_executed", first["checks"]["provenance"])

    def test_unsafe_paths_are_rejected_without_content_leak(self):
        unsafe = (".env", "ignored.txt", "link.py", "out/secret.py", "../outside/secret.py", str(self.root / "app.py"),
                  ".git/config", "untracked.py", "sub/../app.py")
        for bad in unsafe:
            with self.subTest(path=bad):
                with self.assertRaises(ValueError) as caught:
                    ReviewPacket.build(self.root, [bad])
                self.assertNotIn(SECRET, str(caught.exception))
        for bad in (".env:Token", "app.py", "out/secret.py:TOKEN"):
            with self.subTest(context=bad):
                with self.assertRaises(ValueError) as caught:
                    ReviewPacket.build(self.root, ["app.py"], contexts=[bad])
                self.assertNotIn(SECRET, str(caught.exception))

    def test_staged_new_file_is_supported(self):
        self.write("new.py", "def fresh():\n    return 'new-marker'\n")
        git(self.root, "add", "new.py")
        packet = ReviewPacket.build(self.root, ["new.py"])
        self.assertEqual(packet["files"][0]["status"], "added")
        self.assertIsNone(packet["files"][0]["head_sha256"])
        self.assertEqual([], packet['definitions'])
        self.assertTrue(any(item.get('symbol') == 'fresh' and item['reason'] == 'covered_by_diff' for item in packet['omissions']))
        self.assertIn("+def fresh():", packet["diffs"][0]["lines"])

    def test_deleted_tracked_file_and_global_ignores(self):
        git(self.root, 'rm', '-qf', 'notes.txt')
        self.assertEqual('deleted', ReviewPacket.build(self.root, ['notes.txt'])['files'][0]['status'])
        excludes = self.base / 'excludes'
        excludes.write_text('app.py\n')
        config = self.base / 'gitconfig'
        config.write_text('[core]\n excludesFile = ' + str(excludes) + '\n')
        with patch.dict('agent_review_packet._GIT_ENV', {'GIT_CONFIG_GLOBAL': str(config)}):
            with self.assertRaisesRegex(ValueError, 'ignored'):
                ReviewPacket.build(self.root, ['app.py'])

    def test_cli_does_not_overwrite_existing_output(self):
        target = self.base / 'existing.json'
        target.write_text('preserved')
        with contextlib.redirect_stderr(io.StringIO()):
            code = _main(['--project', str(self.root), '--path', 'app.py', '--output', str(target)])
        self.assertEqual(2, code)
        self.assertEqual('preserved', target.read_text())

    def test_oversize_sections_are_omitted_with_reasons(self):
        body = "".join(f"    x{number} = 'payload-marker-{number}'\n" for number in range(400))
        self.write("big.py", "def big():\n" + body + "    return 0\n")
        self.write("huge.txt", "y" * (300 * 1024))
        git(self.root, "add", "huge.txt")
        packet = ReviewPacket.build(self.root, ["big.py", "huge.txt"], max_bytes=4096)
        text = ReviewPacket.render(packet)
        self.assertLessEqual(len(text.encode("utf-8")), 4096)
        self.assertNotIn("payload-marker", text)
        self.assertEqual((packet["diffs"], packet["definitions"]), ([], []))
        reasons = {(item["kind"], item["path"], item["reason"]) for item in packet["omissions"]}
        expected = {("diff", "big.py", "exceeds_max_bytes"), ("definition", "big.py", "exceeds_max_bytes"),
                    ("source", "huge.txt", "oversize")}
        self.assertLessEqual(expected, reasons)
        with self.assertRaises(ValueError):
            ReviewPacket.build(self.root, ["big.py"], max_bytes=64)

    def test_malformed_checks_are_rejected(self):
        malformed = ("unit passed", [["unit", "passed"]], [{"check": "unit"}], [{"check": "unit", "result": ""}],
                     [{"check": "unit", "result": "ok", "verified": True}], [{"check": 1, "result": "ok"}],
                     [{"check": "unit", "result": SECRET + "\n"}])
        for bad in malformed:
            with self.subTest(checks=repr(bad)[:40]):
                with self.assertRaises(ValueError) as caught:
                    ReviewPacket.build(self.root, ["app.py"], checks=bad)
                self.assertNotIn(SECRET, str(caught.exception))

    def test_render_respects_total_size_bound(self):
        for limit in (6000, 12000, 32768):
            with self.subTest(limit=limit):
                packet = ReviewPacket.build(self.root, ["app.py", "notes.txt"], contexts=CONTEXTS, checks=CHECKS,
                                            max_bytes=limit)
                self.assertLessEqual(len(ReviewPacket.render(packet).encode("utf-8")), limit)
                self.assertEqual(packet["max_bytes"], limit)

    def test_cli_writes_only_the_explicit_output(self):
        output, bad_output, checks_file = self.base / "packet.json", self.base / "bad.json", self.base / "checks.json"
        checks_file.write_text(json.dumps(CHECKS), encoding="utf-8")
        errors = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(errors):
            code = _main(["--project", str(self.root), "--path", "app.py", "--context", "fixtures.py:Fixture",
                          "--checks-file", str(checks_file), "--max-bytes", "8192", "--output", str(output)])
            failed = _main(["--project", str(self.root), "--path", ".env", "--output", str(bad_output)])
        expected = ReviewPacket.build(self.root, ["app.py"], contexts=["fixtures.py:Fixture"], checks=CHECKS, max_bytes=8192)
        self.assertEqual(code, 0)
        self.assertEqual(output.read_text(encoding="utf-8"), ReviewPacket.render(expected))
        self.assertEqual(failed, 2)
        self.assertFalse(bad_output.exists())
        self.assertNotIn(SECRET, errors.getvalue())

    def test_large_findings_only_normalize_the_packet_prefix_and_keep_full_omission_count(self):
        import agent_review_findings as review

        prefix = [{"id": f"F{i}", "file": "app.py", "claim": f"check {i}"} for i in range(50)]
        raw = prefix + [{"id": "F0", "file": "outside.py", "claim": "excluded" * 600}] * 300
        self.assertGreater(len(json.dumps(raw)), 1024 * 1024)
        with patch.object(NativeProbe, "available", return_value=False), \
                patch.object(NativeProbe, "request", return_value=None):
            expected = ReviewPacket.build(self.root, ["app.py"], findings=raw, max_bytes=128000)
        self.assertEqual(len(expected["findings"]), 50)
        self.assertIn({"kind": "finding", "path": "", "reason": "finding_count_budget", "count": 300},
                      expected["omissions"])
        complete = {"findings": expected["findings"], "summary": expected["re_review"]}
        for reply in (complete, None, dict(complete, findings=expected["findings"][:-1])):
            requests = []
            def respond(_, action, payload):
                if action == "review-findings-normalize":
                    requests.append(payload)
                    return reply

            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=respond),
                  patch.object(review, "_normalize", wraps=review._normalize) as replay,
                  patch.object(review, "_project_packet_context", wraps=review._project_packet_context) as context):
                actual = ReviewPacket.build(self.root, ["app.py"], findings=raw, max_bytes=128000)
            self.assertEqual(actual, expected)
            self.assertEqual(len(requests), 1)
            self.assertEqual(requests[0]["raw_findings"], prefix)
            self.assertEqual(requests[0]["packet_changed_paths"], ["app.py"])
            self.assertNotIn("outside.py", requests[0]["source_snapshots"])
            self.assertEqual(replay.call_count, 0 if reply is complete else 50)
            self.assertEqual(context.called, reply is not complete)

    def test_findings_resolution_source_binding_and_cli_findings_file(self):
        app_head = git(self.root, "rev-parse", "HEAD:app.py")
        head_blob = subprocess.run(
            ["git", "cat-file", "blob", f"HEAD:./app.py"], cwd=self.root, env=GIT_ENV, check=True, capture_output=True
        ).stdout
        orig_sha = hashlib.sha256(head_blob).hexdigest()
        curr_sha = hashlib.sha256((self.root / "app.py").read_bytes()).hexdigest()
        self.assertTrue(app_head)
        self.assertNotEqual(orig_sha, curr_sha)

        findings = [
            {
                "id": "F-OPEN", "file": "app.py", "line": 42, "severity": "high",
                "claim": "helper call changed", "state": "open", "original_sha256": orig_sha,
            },
            {
                "id": "F-PROSE", "file": "app.py", "line": 43, "severity": "high",
                "claim": "missing check", "state": "closed", "original_sha256": orig_sha,
            },
            {
                "id": "F-VERIFIED", "file": "app.py", "line": 44, "severity": "medium",
                "claim": "fixed with test", "state": "fixed", "original_sha256": orig_sha,
                "verification": {"outcome": "pass", "exit_code": 0, "tests_run": 1, "source_sha256": curr_sha},
            },
            {
                "id": "F-SECRET-PATH", "file": ".env", "line": 1, "severity": "high",
                "claim": "ignored env file", "state": "closed",
            },
        ]
        packet = ReviewPacket.build(self.root, ["app.py"], findings=findings)
        by_id = {item["id"]: item for item in packet["findings"]}
        self.assertEqual("stale", by_id["F-OPEN"]["state"])
        self.assertEqual("reopened", by_id["F-PROSE"]["state"])
        # Caller-written pass fields are claims; no registered receipt was supplied.
        self.assertEqual("reopened", by_id["F-VERIFIED"]["state"])
        self.assertEqual("reopened", by_id["F-SECRET-PATH"]["state"])
        self.assertEqual(curr_sha, by_id["F-OPEN"]["source_binding"]["current_sha256"])
        self.assertNotIn(SECRET, ReviewPacket.render(packet))
        self.assertEqual(["F-OPEN", "F-PROSE", "F-VERIFIED", "F-SECRET-PATH"], packet["re_review"]["unresolved_ids"])
        self.assertEqual(["F-OPEN", "F-PROSE", "F-VERIFIED"], packet["re_review"]["stale_ids"])
        self.assertIn({"kind": "finding_source", "path": ".env", "reason": "excluded_or_untracked_path"}, packet["omissions"])

        # CLI --findings-file also accepts a worker-result-shaped JSON object
        worker_json = self.base / "worker-result.json"
        worker_json.write_text(json.dumps({"schema_version": "worker_result_v1", "findings": findings}), encoding="utf-8")
        out_path = self.base / "rereview-packet.json"
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = _main(["--project", str(self.root), "--path", "app.py", "--findings-file", str(worker_json), "--output", str(out_path)])
        self.assertEqual(0, code)
        self.assertEqual(ReviewPacket.render(packet), out_path.read_text(encoding="utf-8"))

    def test_native_guard_load_and_context_plan_handoffs_and_errors(self):
        from agent_review_packet_context import ReviewContext

        head = git(self.root, "rev-parse", "HEAD")
        entry, current, previous, reason = packet_module._load(os.path.realpath(self.root), "app.py", head)
        loaded_reply = {
            "head": head,
            "loaded": {"app.py": {"entry": entry, "current": current, "previous": previous, "reason": reason}},
        }
        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(
                NativeProbe,
                "request",
                side_effect=lambda _, op, payload: loaded_reply if op == "review-packet-guard-load" else None,
            ) as request,
        ):
            packet = ReviewPacket.build(self.root, ["app.py"])
        self.assertEqual("app.py", packet["files"][0]["path"])
        self.assertTrue(any(call.args[:2] == ("--completion-probe", "review-packet-guard-load") for call in request.call_args_list))

        with (
            patch.object(NativeProbe, "available", return_value=True),
            patch.object(NativeProbe, "request", return_value={"error": "paths[0]: symlinks are not allowed"}),
        ):
            with self.assertRaisesRegex(ValueError, "symlinks are not allowed"):
                ReviewPacket.build(self.root, ["app.py"])

        source = "def helper():\n    return 1\ndef run():\n    return helper()\n"
        index = ReviewContext.index(source)
        with patch.object(NativeProbe, "available", return_value=True):
            with patch.object(NativeProbe, "request", return_value={"names": ["run"], "unindexed": False}) as req:
                self.assertEqual((["run"], False), ReviewContext.changed_defs(index, ["def helper():", "    return 1"], source.splitlines()))
                self.assertEqual(("--completion-probe", "review-packet-context-plan"), req.call_args.args[:2])
            with patch.object(NativeProbe, "request", return_value={"helpers": ["helper"]}) as req:
                self.assertEqual(["helper"], ReviewContext.helpers(index, "run"))
                self.assertEqual(("--completion-probe", "review-packet-context-plan"), req.call_args.args[:2])


if __name__ == "__main__":
    unittest.main()
