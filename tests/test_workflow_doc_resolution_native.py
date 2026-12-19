from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import workflow_doc_resolution as resolution


class DocResolutionFixtureTests(unittest.TestCase):
    def test_guidance_batch_skips_single_read_relative_root_and_large_inputs(self):
        root = Path(__file__).resolve().parent
        skills = {"p/SKILL.md": True, "a/SKILL.md": False, "b/SKILL.md": False}
        with patch.object(resolution.NativeProbe, "request") as request:
            self.assertEqual(resolution._guidance_actions(root, {**skills, "b/SKILL.md": True}), {})
            self.assertEqual(resolution._guidance_actions(Path("."), skills), {})
            with patch.object(resolution, "_MAX_PROBE_ROWS", 2):
                self.assertEqual(resolution._guidance_actions(root, skills), {})
            request.assert_not_called()
            request.return_value = {"actions": ["both", "both", "both"]}
            self.assertEqual(resolution._guidance_actions(root, skills), {})
            request.assert_called_once()

    def test_guidance_batch_reads_only_distinct_non_pointer_contracts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pointer, core, full, missing = [
                f"common/skills/{name}/SKILL.md" for name in ("pointer", "core", "full", "missing")
            ]
            ref = resolution.guidance_reference_path
            for skill in (pointer, core, full):
                (root / ref(skill)).parent.mkdir(parents=True)
                (root / ref(skill)).touch()
            docs = [pointer, "plain.md", core, full, missing, full, ref(core)]
            expected = [ref(pointer), "plain.md", core, full, ref(full), missing, ref(core)]
            with patch.object(resolution, "is_pointer_entrypoint", side_effect=lambda _, p: p == pointer), patch.object(
                resolution, "is_core_contract_entrypoint", side_effect=AssertionError("unexpected Python read")
            ), patch.object(resolution.NativeProbe, "request") as request:
                actions = ["reference", "entrypoint", "both"]
                slots = [1, 2, 4, 6, 7, 8, 12]
                for reply in ({"actions": actions}, {"actions": actions, "slots": slots}):
                    request.reset_mock()
                    request.return_value = reply
                    self.assertEqual(resolution.resolve_guidance_docs(root, docs), expected)
                    request.assert_called_once_with("--workflow-query-probe", "doc-guidance-batch", {
                        "root": str(root), "paths": [None, core, full],
                        "mixed": [[0, 0, 1], [None, 2, None], [1, 3, 4], [2, 5, 6],
                                  [None, 7, None], [2, 5, 6], [None, 4, None]],
                    })
                for invalid in (slots[::-1], slots[:-1], [True, *slots[1:]], [*slots, 10]):
                    self.assertIsNone(resolution._checked_mixed_slots(request.call_args.args[2]["mixed"], actions, invalid))

    def test_guidance_batch_invalid_replies_restore_full_python_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            core, full = ("common/skills/core/SKILL.md", "common/skills/full/SKILL.md")
            ref = resolution.guidance_reference_path
            for skill in (core, full):
                (root / ref(skill)).parent.mkdir(parents=True)
                (root / ref(skill)).touch()
            (root / core).write_text("---\nrequired_contract: core\n---\n", encoding="utf-8")
            (root / full).write_text("# Skill\nrequired_contract: core\n", encoding="utf-8")
            with patch.object(resolution, "is_pointer_entrypoint", return_value=False), patch.object(
                resolution.NativeProbe, "request"
            ) as request:
                for reply in (None, {}, {"actions": ["both"]}, {"actions": [False, "both"]},
                              {"actions": ["reference", "both"]}, {"actions": ["both", "both"], "extra": 0}):
                    with self.subTest(reply=reply):
                        request.reset_mock()
                        request.return_value = reply
                        self.assertEqual(resolution.resolve_guidance_docs(root, [core, full]), [core, full, ref(full)])
                        request.assert_called_once_with(
                            "--workflow-query-probe", "doc-guidance-batch", {"root": str(root), "paths": [core, full]},
                        )

    def test_pointer_detection_uses_prepared_digest_vote(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            candidates = []
            for index in range(40):
                path = root / "common" / "skills" / str(index) / "SKILL.md"
                path.parent.mkdir(parents=True)
                path.write_text("second" if index % 2 else "first", encoding="utf-8")
                candidates.append(path)
            first, second = (hashlib.sha256(word).hexdigest() for word in (b"first", b"second"))
            self.addCleanup(resolution._corpus_vote.cache_clear)
            with patch.object(resolution, "iter_project_files", return_value=candidates), patch.object(
                resolution, "_pointer_cache_path", return_value=None
            ), patch.object(resolution.NativeProbe, "request") as request:
                for reply in ({"winner": first}, None, {"winner": "invalid"}, {"winner": True}):
                    with self.subTest(reply=reply):
                        resolution._corpus_vote.cache_clear()
                        request.reset_mock(return_value=True)
                        request.side_effect = [None, reply]
                        self.assertTrue(resolution.is_pointer_entrypoint(root, candidates[0].relative_to(root).as_posix()))
                        self.assertFalse(resolution.is_pointer_entrypoint(root, candidates[1].relative_to(root).as_posix()))
                        self.assertEqual(request.call_count, 2)
                        request.assert_called_with(
                            "--workflow-query-probe", "doc-modal-digest",
                            {"digests": [first, second] * 20, "minimum": 20},
                        )

    def test_cache_miss_delegates_read_normalization_hash_and_vote_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [f"common/skills/{index}/SKILL.md" for index in range(21)]
            files = [root / path for path in paths]
            for file in files:
                file.parent.mkdir(parents=True)
                file.touch()
            digest = hashlib.sha256(b"template").hexdigest()
            self.addCleanup(resolution._corpus_vote.cache_clear)
            with patch.object(resolution, "iter_project_files", return_value=files), patch.object(
                resolution, "_pointer_cache_path", return_value=None
            ), patch.object(resolution, "_normalised_body") as read, patch.object(
                resolution.NativeProbe, "request", return_value={"digests": [digest] * 20 + [None], "winner": digest}
            ) as request:
                self.assertTrue(resolution.is_pointer_entrypoint(root, paths[0]))
                _, digests = resolution._corpus_vote(str(root))
                self.assertEqual(dict(digests), dict.fromkeys(paths[:-1], digest))
                read.assert_not_called()
                request.assert_called_once_with(
                    "--workflow-query-probe", "doc-entrypoint-corpus",
                    {"root": str(root), "paths": paths, "minimum": 20},
                )

    def test_native_decline_reopens_only_unsupported_row(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [f"common/skills/{index}/SKILL.md" for index in range(20)]
            files = [root / path for path in paths]
            for file in files:
                file.parent.mkdir(parents=True)
                file.touch()
            digest = hashlib.sha256("내용".encode()).hexdigest()
            files[-1].write_text("# Heading\n내용", encoding="utf-8")
            self.addCleanup(resolution._corpus_vote.cache_clear)
            with patch.object(resolution, "iter_project_files", return_value=files), patch.object(
                resolution, "_pointer_cache_path", return_value=None
            ), patch.object(resolution, "_normalised_body", wraps=resolution._normalised_body) as read, patch.object(
                resolution.NativeProbe, "request", return_value={"digests": [digest] * 19 + [False], "winner": None}
            ) as request:
                self.assertTrue(resolution.is_pointer_entrypoint(root, paths[-1]))
                read.assert_called_once_with(root, paths[-1])
                request.assert_called_once()

    def test_vote_threshold_and_oversize_fallback(self):
        digest = "a" * 64
        with patch.object(resolution.NativeProbe, "request", return_value=None) as request:
            self.assertEqual(resolution._modal_digest([digest] * 19), "")
            request.assert_called_once()
            request.reset_mock()
            self.assertEqual(resolution._modal_digest([]), "")
            self.assertEqual(resolution._modal_digest([digest] * 4097), digest)
            request.assert_not_called()

    def test_expanded_docs_keep_first_occurrence_with_exact_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skill = "common/skills/fixture/SKILL.md"
            reference = resolution.guidance_reference_path(skill)
            (root / reference).parent.mkdir(parents=True)
            (root / reference).touch()
            docs = ["z.md", skill, reference, "z.md", skill]
            with patch.object(resolution, "is_pointer_entrypoint", return_value=True), patch.object(
                resolution.NativeProbe, "request"
            ) as request:
                for reply in ({"ids": [1, 0]}, {"ids": [0, 1]}, None, {"ids": [0, 0]}, {"ids": [True, 0]}, {"ids": [2, 0]}):
                    with self.subTest(reply=reply):
                        request.reset_mock(return_value=True)
                        request.return_value = reply
                        self.assertEqual(resolution.resolve_guidance_docs(root, docs), ["z.md", reference])
                        request.assert_called_once_with(
                            "--workflow-query-probe", "doc-first-seen", {"ids": [1, 0, 0, 1, 0]},
                        )
