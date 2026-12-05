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
                for reply in ({"ids": [1, 0]}, None, {"ids": [0, 0]}, {"ids": [True, 0]}, {"ids": [2, 0]}):
                    with self.subTest(reply=reply):
                        request.reset_mock(return_value=True)
                        request.return_value = reply
                        self.assertEqual(resolution.resolve_guidance_docs(root, docs), ["z.md", reference])
                        request.assert_called_once_with(
                            "--workflow-query-probe", "doc-first-seen", {"ids": [1, 0, 0, 1, 0]},
                        )
