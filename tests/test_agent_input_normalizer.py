"""Regression tests for P2 compact-start format normalizers (slug & decision-source aliases)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from agent_input_normalizer import (
    coerce_safe_intent_slug,
    normalize_decision_source_alias,
)
from support.native_probe_transport import NativeProbe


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

    def test_intent_slug_uses_bounded_ascii_dto_and_recovers_on_decline_or_malformed(self) -> None:
        cases = [
            (
                "accepted",
                {"slug": "fix_auth_token", "normalized": True},
                ("fix_auth_token", "intent slug normalized from `Fix/Auth.Token` to `fix_auth_token`"),
            ),
            (
                "observed",
                {"slug": "observed_auth_slug", "normalized": True},
                ("observed_auth_slug", "intent slug normalized from `Fix/Auth.Token` to `observed_auth_slug`"),
            ),
            (
                "declined",
                None,
                ("fix_auth_token", "intent slug normalized from `Fix/Auth.Token` to `fix_auth_token`"),
            ),
            (
                "malformed_extra_key",
                {"slug": "fix_auth_token", "normalized": True, "extra": 1},
                ("fix_auth_token", "intent slug normalized from `Fix/Auth.Token` to `fix_auth_token`"),
            ),
            (
                "malformed_bad_slug",
                {"slug": "INVALID SLUG", "normalized": True},
                ("fix_auth_token", "intent slug normalized from `Fix/Auth.Token` to `fix_auth_token`"),
            ),
            (
                "malformed_overlong_slug",
                {"slug": "a" * 41, "normalized": True},
                ("fix_auth_token", "intent slug normalized from `Fix/Auth.Token` to `fix_auth_token`"),
            ),
            (
                "malformed_unnormalized_mutation",
                {"slug": "mutated_slug", "normalized": False},
                ("fix_auth_token", "intent slug normalized from `Fix/Auth.Token` to `fix_auth_token`"),
            ),
        ]
        for mode, reply, expected in cases:
            with (
                self.subTest(mode=mode),
                patch.object(NativeProbe, "request", return_value=reply) as probe,
            ):
                self.assertEqual(coerce_safe_intent_slug("  Fix/Auth.Token  "), expected)
                probe.assert_called_once_with(
                    "--completion-probe",
                    "input-normalizer-intent-slug",
                    {"text": "Fix/Auth.Token"},
                )

    def test_intent_slug_preserves_already_safe_folding_and_edge_cases(self) -> None:
        safe_41 = "a" * 41
        upper_41 = "A" * 41
        cases = [
            ("fix-auth", {"slug": "fix_auth", "normalized": False}, ("fix_auth", None)),
            (safe_41, {"slug": safe_41, "normalized": False}, (safe_41, None)),
            (
                upper_41,
                {"slug": "a" * 40, "normalized": True},
                ("a" * 40, f"intent slug normalized from `{upper_41}` to `{'a' * 40}`"),
            ),
            (
                "123-fix",
                {"slug": "task_123_fix", "normalized": True},
                ("task_123_fix", "intent slug normalized from `123-fix` to `task_123_fix`"),
            ),
            ("---", {"slug": "---", "normalized": False}, ("---", None)),
            ("A", {"slug": "A", "normalized": False}, ("A", None)),
        ]
        for raw, reply, expected in cases:
            with (
                self.subTest(raw=raw, mode="accepted"),
                patch.object(NativeProbe, "request", return_value=reply) as probe,
            ):
                self.assertEqual(coerce_safe_intent_slug(raw), expected)
                probe.assert_called_once_with(
                    "--completion-probe",
                    "input-normalizer-intent-slug",
                    {"text": raw},
                )
            with (
                self.subTest(raw=raw, mode="fallback"),
                patch.object(NativeProbe, "request", return_value=None),
            ):
                self.assertEqual(coerce_safe_intent_slug(raw), expected)

    def test_intent_slug_declines_prose_unicode_empty_and_overlong_before_native(self) -> None:
        cases = [
            ("", ("", None)),
            ("   ", ("", None)),
            (None, ("", None)),
            (
                "please fix every single bug in this repo right now",
                ("please fix every single bug in this repo right now", None),
            ),
            ("fix auth", ("fix_auth", "intent slug normalized from `fix auth` to `fix_auth`")),
            ("버그-수정", ("버그-수정", None)),
            ("fix-café", ("fix_caf", "intent slug normalized from `fix-café` to `fix_caf`")),
            ('fix "auth"', ("fix_auth", 'intent slug normalized from `fix "auth"` to `fix_auth`')),
            (
                "a" * 129,
                ("a" * 40, f"intent slug normalized from `{'a' * 129}` to `{'a' * 40}`"),
            ),
        ]
        for raw, expected in cases:
            with (
                self.subTest(raw=raw),
                patch.object(NativeProbe, "request") as probe,
            ):
                self.assertEqual(coerce_safe_intent_slug(raw), expected)
                probe.assert_not_called()

    def test_decision_source_alias_omits_rest_payload_and_recovers_on_decline_or_malformed(self) -> None:
        raw = "USER: main에 반영해줘"
        cases = [
            (
                "accepted",
                {"canonical": "request"},
                ("request:main에 반영해줘", "decision-source alias normalized `USER:` -> `request:`"),
            ),
            (
                "observed",
                {"canonical": "conversation"},
                ("conversation:main에 반영해줘", "decision-source alias normalized `USER:` -> `conversation:`"),
            ),
            (
                "declined",
                None,
                ("request:main에 반영해줘", "decision-source alias normalized `USER:` -> `request:`"),
            ),
            (
                "malformed_assumed",
                {"canonical": "assumed"},
                ("request:main에 반영해줘", "decision-source alias normalized `USER:` -> `request:`"),
            ),
            (
                "malformed_extra_key",
                {"canonical": "request", "extra": True},
                ("request:main에 반영해줘", "decision-source alias normalized `USER:` -> `request:`"),
            ),
            (
                "malformed_non_string",
                {"canonical": 123},
                ("request:main에 반영해줘", "decision-source alias normalized `USER:` -> `request:`"),
            ),
        ]
        for mode, reply, expected in cases:
            with (
                self.subTest(mode=mode),
                patch.object(NativeProbe, "request", return_value=reply) as probe,
            ):
                self.assertEqual(normalize_decision_source_alias(raw), expected)
                probe.assert_called_once_with(
                    "--completion-probe",
                    "input-normalizer-decision-source-alias",
                    {"alias": "USER", "has_rest": True},
                )

    def test_decision_source_alias_keeps_empty_rest_and_assumed_untouched(self) -> None:
        with patch.object(NativeProbe, "request", return_value={"canonical": "request"}) as probe:
            # Malformed non-null reply when rest is empty must fall back and keep text untouched.
            self.assertEqual(normalize_decision_source_alias("user:   "), ("user:", None))
            probe.assert_called_once_with(
                "--completion-probe",
                "input-normalizer-decision-source-alias",
                {"alias": "user", "has_rest": False},
            )

        with patch.object(NativeProbe, "request", return_value={"canonical": None}) as probe:
            self.assertEqual(
                normalize_decision_source_alias("assumed: user probably wants dark mode"),
                ("assumed: user probably wants dark mode", None),
            )
            probe.assert_called_once_with(
                "--completion-probe",
                "input-normalizer-decision-source-alias",
                {"alias": "assumed", "has_rest": True},
            )

    def test_decision_source_alias_declines_non_ascii_prose_or_overlong_prefix_before_native(self) -> None:
        for raw in [
            "",
            "plain prompt without colon",
            "사용자: main에 반영해줘",
            "from user: main에 반영해줘",
            f"{'a' * 33}: main에 반영해줘",
            ": missing prefix",
        ]:
            with (
                self.subTest(raw=raw),
                patch.object(NativeProbe, "request") as probe,
            ):
                self.assertEqual(normalize_decision_source_alias(raw), (raw.strip(), None))
                probe.assert_not_called()


if __name__ == "__main__":
    unittest.main()
