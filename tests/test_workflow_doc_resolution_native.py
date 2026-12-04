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
                        request.return_value = reply
                        self.assertTrue(resolution.is_pointer_entrypoint(root, candidates[0].relative_to(root).as_posix()))
                        self.assertFalse(resolution.is_pointer_entrypoint(root, candidates[1].relative_to(root).as_posix()))
                        request.assert_called_once_with(
                            "--workflow-query-probe", "doc-modal-digest",
                            {"digests": [first, second] * 20, "minimum": 20},
                        )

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
