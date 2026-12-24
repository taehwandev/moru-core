from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agent_review_commit_range import resolve_commit_range_subject, split_integrated_paths
from support.native_probe_transport import NativeProbe
from agent_review_scope_inputs import reviewed_local_unit_matches, scoped_review_binding, scoped_review_digest


class UnbornReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name).resolve()
        self.git("init", "-q")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.project, check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def test_untracked_scope_and_staging_are_bound(self):
        selected = self.project / "screen.jsx"
        selected.write_text("initial")
        original = scoped_review_digest(self.project, ["screen.jsx"], include_index=True)
        self.assertEqual(["screen.jsx"], scoped_review_binding(self.project, ["screen.jsx"])["changed_paths"])
        (self.project / "other.jsx").write_text("unrelated")
        self.assertEqual(original, scoped_review_digest(self.project, ["screen.jsx"], include_index=True))
        selected.write_text("changed")
        edited = scoped_review_digest(self.project, ["screen.jsx"], include_index=True)
        self.assertNotEqual(original, edited)
        self.git("add", "screen.jsx")
        staged = scoped_review_digest(self.project, ["screen.jsx"], include_index=True)
        self.assertNotEqual(edited, staged)
        selected.write_text("edited after staging")
        self.assertNotEqual(staged, scoped_review_digest(self.project, ["screen.jsx"], include_index=True))

    def test_scoped_digest_hands_off_exact_canonical_bytes(self):
        name = "café.jsx"
        (self.project / name).write_bytes(b"observed content")
        self.git("add", name)
        binding = scoped_review_binding(self.project, [name], include_index=True)
        canonical = json.dumps(binding, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        expected = hashlib.sha256(canonical.encode("ascii")).hexdigest()
        with patch.object(NativeProbe, "available", return_value=True):
            with patch.object(
                NativeProbe, "request", return_value={"binding": binding, "digest": expected},
            ) as request:
                self.assertEqual(expected, scoped_review_digest(self.project, [name], include_index=True))
                request.assert_called_once_with("--completion-probe", "review-scope-binding", {
                    "project": str(self.project.resolve()),
                    "paths": [name],
                    "include_index": True,
                })
            with patch.object(
                NativeProbe,
                "request",
                side_effect=lambda proto, op, _payload: {"sha256": expected} if op == "scoped-input-digest" else None,
            ) as request:
                self.assertEqual(expected, scoped_review_digest(self.project, [name], include_index=True))
                request.assert_any_call("--review-packet-probe", "scoped-input-digest", {
                    "canonical": canonical,
                })
            with patch.object(NativeProbe, "request", return_value={"sha256": "invalid"}):
                self.assertEqual(expected, scoped_review_digest(self.project, [name], include_index=True))

    def test_unit_matches_uses_native_probe_and_falls_back_on_invalid_reply(self):
        (self.project / "screen.jsx").write_text("reviewed")
        self.git("add", "screen.jsx")
        recorded = scoped_review_binding(self.project, ["screen.jsx"], include_index=True)
        with patch.object(NativeProbe, "available", return_value=True):
            with patch.object(NativeProbe, "request", return_value={"matched": True}) as request:
                self.assertTrue(reviewed_local_unit_matches(self.project, ["screen.jsx"], recorded))
                request.assert_called_once_with("--completion-probe", "review-scope-unit-matches", {
                    "project": str(self.project.resolve()),
                    "paths": ["screen.jsx"],
                    "recorded": recorded,
                })
            with patch.object(NativeProbe, "request", return_value={"matched": "bad"}):
                self.assertTrue(reviewed_local_unit_matches(self.project, ["screen.jsx"], recorded))

    def test_first_commit_invalidates_unborn_binding(self):
        (self.project / "screen.jsx").write_text("reviewed")
        before = scoped_review_digest(self.project, ["screen.jsx"], include_index=True)
        self.git("add", "screen.jsx")
        recorded = scoped_review_binding(self.project, ["screen.jsx"], include_index=True)
        self.assertTrue(reviewed_local_unit_matches(self.project, ["screen.jsx"], recorded))
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "first")
        self.assertNotEqual(before, scoped_review_digest(self.project, ["screen.jsx"], include_index=True))
        self.assertFalse(reviewed_local_unit_matches(self.project, ["screen.jsx"], recorded))


class CommitRangeProjectionTests(unittest.TestCase):
    def test_subject_probe_is_bound_to_exact_git_objects_and_nul_paths(self):
        import agent_review_commit_range as ranges

        base, head = "a" * 40, "b" * 40
        subject = {"base_ref": "main", "head_ref": "HEAD", "base_sha": base, "head_sha": head}
        paths = ["a", "b\n\x1f", "a", "  name "]
        output = "\0".join(paths) + "\0"

        def run(command, project):
            calls.append(command)
            if command[1] == "rev-parse":
                return {"returncode": 0, "stdout": {"main^{commit}": base, "HEAD^{commit}": head}[command[-1]]}
            return {"returncode": 0, "stdout": output if command[1] == "diff" else ""}

        valid = {"subject": subject, "paths": paths}
        stale = [{**valid, "subject": {**subject, key: "f" * 40}} for key in subject]
        invalid = [{**valid, "paths": row} for row in (
            [], paths[:-1], paths[::-1], paths + paths, [output[:-1]], [1, "a"], ["", *paths],
        )]
        for reply in [valid, *stale, *invalid, {"paths": paths}, None]:
            calls = []
            with (self.subTest(reply=reply), patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value=reply) as probe,
                  patch.object(ranges, "_parent_paths", wraps=ranges._parent_paths) as fallback):
                result = resolve_commit_range_subject(Path("."), "\x1cmain ", "HEAD\x1f", run)
                self.assertEqual((base, head, paths),
                                 (result["base_sha"], result["head_sha"], result["changed_paths"]))
                self.assertEqual(fallback.call_count, int(reply is not valid))
                probe.assert_called_once_with("--completion-probe", "review-commit-range-parse",
                                              {"mode": "parse-subject", "subject": subject, "stdout": output})
                self.assertEqual([cmd[1] for cmd in calls], ["rev-parse", "rev-parse", "merge-base", "diff", "rev-list"])
                self.assertEqual(calls[2][-2:], [base, head])
                self.assertEqual(calls[3][-3:-1], [base, head])

    def test_invalid_ref_sha_or_empty_diff_cannot_be_rescued_by_a_probe(self):
        with (patch.object(NativeProbe, "available", return_value=True),
              patch.object(NativeProbe, "request", side_effect=AssertionError("unexpected probe"))):
            for ref in ("", "\x1c--all", "\x1f"):
                with self.assertRaisesRegex(ValueError, "missing or unsafe"):
                    resolve_commit_range_subject(Path("."), ref, "HEAD", self.fail)
            for sha in ("", "a" * 39, "g" * 40, "-bad"):
                with self.assertRaisesRegex(ValueError, "does not resolve"):
                    resolve_commit_range_subject(Path("."), "main", "HEAD", lambda *_: {"stdout": sha})
            with self.assertRaisesRegex(ValueError, "no changed paths"):
                resolve_commit_range_subject(Path("."), "base", "head", lambda cmd, _: {
                    "returncode": 0, "stdout": "a" * 64 if cmd[1] == "rev-parse" else "",
                })

    def test_linear_range_skips_probes_and_preserves_all_occurrences(self):
        changed = ["one", "two", "one"]

        def run(command, project):
            self.assertEqual(command[1], "rev-list")
            return {"returncode": 0, "stdout": ""}

        with patch.object(NativeProbe, "request", side_effect=AssertionError("unexpected probe")):
            self.assertEqual(split_integrated_paths(Path("."), "base", "head", changed, run), (changed, []))

    def test_merge_parents_and_exact_ordered_partition_must_match_git(self):
        changed = ["edited\nfile", "a", "other", "b", "edited\nfile"]
        authored = ["edited\nfile", "other", "edited\nfile"]
        expected = (authored, ["a", "b"])

        def run(command, project):
            if command[1] == "rev-list":
                return {"returncode": 0, "stdout": "merge first side-a base side-b side-a\n"}
            self.assertIn("--no-renames", command)
            seen.append(command[-3])
            return {"returncode": 0, "stdout": "edited\nfile\0other\0" + command[-3][-1] + "\0"}

        for selected, integrated in (([], changed), (authored, ["b", "a"]),
                                     (["other", "edited\nfile", "other"], ["a", "b"]),
                                     (["a", "b"], authored), expected):
            seen = []
            replies = [{"sources": ["side-a", "extra"]},
                       {"authored": selected, "integrated": integrated, "integration_only": not selected}]
            with (self.subTest(selected=selected, integrated=integrated),
                  patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", side_effect=replies)):
                self.assertEqual(split_integrated_paths(Path("."), "base", "head", changed, run), expected)
                self.assertEqual(seen, ["side-a", "side-b"])

    def test_large_parent_diff_streams_once_and_still_observes_late_errors(self):
        import agent_review_commit_range as ranges

        def run(command, project):
            if command[1] == "rev-list":
                return {"returncode": 0, "stdout": "merge first a b c"}
            source = command[-3]
            seen.append(source)
            if source == "c":
                self.assertEqual(parsed.call_count, 2)
                return {"returncode": last_code, "stdout": "edited\0"}
            suffix = "x" * (512 * 1024) if source == "b" else ""
            return {"returncode": 0, "stdout": "edited\0" + suffix + "\0"}

        for last_code in (0, 1):
            seen = []
            with (patch.object(NativeProbe, "available", return_value=True),
                  patch.object(NativeProbe, "request", return_value=None) as probe,
                  patch.object(ranges, "_parent_paths", wraps=ranges._parent_paths) as parsed):
                args = (Path("."), "base", "head", ["edited", "side"], run)
                if last_code:
                    with self.assertRaisesRegex(ValueError, "integrated path discovery failed"):
                        split_integrated_paths(*args)
                else:
                    self.assertEqual(split_integrated_paths(*args), (["edited"], ["side"]))
                self.assertEqual(seen, ["a", "b", "c"])
                self.assertEqual(probe.call_count, 1)

    def test_native_handoff_and_unsupported_fallback_use_the_same_git_facts(self):
        changed = ["authored", "side-a", "side-b", "authored"]
        rows = [["authored", "side-a"], ["side-b", "authored"]]

        def run(command, _project):
            if command[1] == "rev-list":
                return {"returncode": 0, "stdout": "merge first side-a side-b side-a"}
            row = rows[0 if command[-3] == "side-a" else 1]
            return {"returncode": 0, "stdout": "\0".join(row) + "\0"}

        for reply in ({"authored": [0, 3]}, None, {"authored": [0, 4]},
                      {"authored": []}, {"authored": [0]}, {"authored": [1, 2]}, {"authored": [False, 3]}):
            with self.subTest(reply=reply), patch.object(NativeProbe, "available", return_value=True):
                with patch.object(
                    NativeProbe, "request",
                    side_effect=lambda proto, op, payload: reply if op == "commit-range-paths" else None,
                ) as request:
                    result = split_integrated_paths(Path("."), "base", "head", changed, run)
                self.assertEqual((["authored", "authored"], ["side-a", "side-b"]), result)
                operations = [call.args[1] for call in request.call_args_list]
                self.assertEqual(1, operations.count("review-commit-range-classify"))
                self.assertEqual(1, operations.count("commit-range-paths"))
                request.assert_called_with("--review-packet-probe", "commit-range-paths", {
                    "changed_paths": changed, "parent_differences": rows,
                })


if __name__ == "__main__":
    unittest.main()
