"""Regression tests for P2 compact-start format normalizers (slug & decision-source aliases)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from agent_input_normalizer import coerce_safe_intent_slug, normalize_decision_source_alias


class AgentInputNormalizerTests(unittest.TestCase):
    def test_overlong_and_uppercase_slugs_normalize_cleanly(self) -> None:
        slug, note = coerce_safe_intent_slug("phase2-sidebar-grouping-and-hq-lab-autoclose")
        self.assertLessEqual(len(slug), 40)
        self.assertTrue(slug.startswith("phase2_sidebar_grouping"))
        self.assertIsNotNone(note)

        slug2, note2 = coerce_safe_intent_slug("Fix/Auth.Token")
        self.assertEqual(slug2, "fix_auth_token")
        self.assertIsNotNone(note2)

        # Already valid slug needs no note
        valid, note3 = coerce_safe_intent_slug("fix_auth")
        self.assertEqual(valid, "fix_auth")
        self.assertIsNone(note3)

    def test_prose_sentence_is_not_silently_coerced(self) -> None:
        prose = "please fix every single bug in this repo right now"
        out, note = coerce_safe_intent_slug(prose)
        self.assertEqual(out, prose)
        self.assertIsNone(note)

    def test_decision_source_aliases_normalize_while_assumed_stays_untouched(self) -> None:
        norm, note = normalize_decision_source_alias("user: main에 반영해줘")
        self.assertEqual(norm, "request:main에 반영해줘")
        self.assertIsNotNone(note)

        norm2, note2 = normalize_decision_source_alias("file: scripts/agent-hook.py")
        self.assertEqual(norm2, "repo:scripts/agent-hook.py")
        self.assertIsNotNone(note2)

        # Negative control: assumed: must never be rewritten into a valid source
        bad, bad_note = normalize_decision_source_alias("assumed: user probably wants dark mode")
        self.assertEqual(bad, "assumed: user probably wants dark mode")
        self.assertIsNone(bad_note)


if __name__ == "__main__":
    unittest.main()
