"""Focused parity, constraint, security, and fallback tests for marketing-optimizer native policy probes."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from support.native_probe_transport import _ISOLATED_COMPLETION_OPERATIONS, _process_environment  # noqa: E402


def _load_marketing_optimizer():
    script_path = SCRIPTS / "marketing-optimizer.py"
    spec = importlib.util.spec_from_file_location("marketing_optimizer_policy_test", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MarketingPolicyNativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_marketing_optimizer()

    def test_isolated_completion_operations_register_marketing_policy_ops(self) -> None:
        expected = {
            "marketing-cli-parse",
            "marketing-diagnosis-policy",
            "marketing-allocation-policy",
            "marketing-report-policy",
            "marketing-stage-advice",
            "marketing-keyword-table",
        }
        self.assertTrue(expected.issubset(_ISOLATED_COMPLETION_OPERATIONS))

    def test_cli_parse_covers_subcommands_abbreviations_errors_and_declines(self) -> None:
        cases = [
            (["discover"], "ok", "discover", "saas", None, None),
            (["discover", "--project", "/tmp/p"], "ok", "discover", "auto", None, None),
            (["keywords", "--arch", "ecommerce", "--tier", "comparison", "--lang", "ko", "--for", "table"],
             "ok", "keywords", "ecommerce", None, None),
            (["funnel", "--arch", "game", "--raw", "5000", "--bot-s", "0.99", "--demo"],
             "ok", "funnel", "game", "dual_lane", None),
            (["funnel", "--demo"], "ok", "funnel", "saas", "thompson", None),
            (["bot-score", "--n", "Moru", "--u", "https://getmoru.com"], "ok", "bot-score", "saas", None, None),
            (["optimize", "--bot", "cta_activation_friction", "--l"], "ok", "optimize", "saas", None, None),
            (["-h"], "help", None, None, None, None),
            (["--he"], "help", None, None, None, None),
            ([], "error", None, None, None, "missing_command"),
            (["bogus"], "error", None, None, None, "invalid_command"),
            (["--h=1"], "error", None, None, None, "ignored_argument"),
            (["optimize", "--b", "x"], "error", None, None, None, "ambiguous_option"),
            (["discover", "--c", "x"], "error", None, None, None, "ambiguous_option"),
            (["keywords", "--archetype", "unknown"], "error", None, None, None, "invalid_choice"),
            (["keywords", "--format", "csv"], "error", None, None, None, "invalid_choice"),
            (["funnel", "--raw-visits", "abc"], "error", None, None, None, "invalid_int"),
            (["funnel", "--bot-share", "xyz"], "error", None, None, None, "invalid_float"),
            (["funnel", "--demo=1"], "error", None, None, None, "ignored_argument"),
            (["optimize", "--live=1"], "error", None, None, None, "ignored_argument"),
            (["discover", "--", "extra"], "error", None, None, None, "unrecognized_arguments"),
        ]
        for argv, status, cmd, eff_arch, fmode, err_kind in cases:
            with self.subTest(argv=argv):
                expected = self.mod._parse_cli_args_python(argv)
                self.assertIsNotNone(expected)
                assert expected is not None
                self.assertEqual(expected["status"], status)
                self.assertEqual(expected["cmd"], cmd)
                self.assertEqual(expected["effective_archetype"], eff_arch)
                self.assertEqual(expected["funnel_mode"], fmode)
                self.assertEqual(expected["error_kind"], err_kind)
                with (mock.patch.object(self.mod.NativeProbe, "available", return_value=True),
                      mock.patch.object(self.mod.NativeProbe, "request", return_value=dict(expected)) as req):
                    got = self.mod._parse_cli_args(argv)
                self.assertEqual(got, expected)
                req.assert_called_once_with("--completion-probe", "marketing-cli-parse", {"argv": argv})

        for declined in (["--", "discover"], ["-hx"], ["discover", "-hx"],
                         ["funnel", "--raw-visits", "1_000"], ["funnel", "--bot-share", "inf"],
                         ["funnel", "--bot-share", "1e999"]):
            with self.subTest(declined=declined):
                with mock.patch.object(self.mod.NativeProbe, "request") as req:
                    self.assertIsNone(self.mod._parse_cli_args(declined))
                req.assert_not_called()

    def test_diagnosis_policy_covers_archetypes_stages_forgeries_and_fallback(self) -> None:
        thresh = self.mod._evaluate_diagnosis_policy("archetype_thresholds", {"archetype": "ecommerce"})
        self.assertEqual(thresh["resolved_archetype"], "ecommerce")
        self.assertEqual(thresh["thresholds"], {"engaged": 0.35, "activated": 0.18, "connected": 0.55})
        fallback_arch = self.mod._evaluate_diagnosis_policy("archetype_thresholds", {"archetype": "unknown"})
        self.assertEqual(fallback_arch["resolved_archetype"], "saas")

        cases = [
            ([100, 10, 5, 2], [0.25, 0.28, 0.40], 0, "headline_intent_mismatch"),
            ([100, 30, 5, 2], [0.25, 0.28, 0.40], 1, "cta_activation_friction"),
            ([100, 25, 7, 2], [0.25, 0.28, 0.40], 2, "onboarding_signup_drop"),
            ([100, 30, 10, 5], [0.25, 0.28, 0.40], 3, "healthy_funnel"),
        ]
        for counts, floors, stage, code in cases:
            with self.subTest(stage=stage):
                payload = {"counts": counts, "thresholds": floors}
                expected = self.mod._evaluate_diagnosis_policy_python("diagnose", payload)
                self.assertEqual(expected["stage"], stage)
                self.assertEqual(expected["bottleneck_code"], code)
                with (mock.patch.object(self.mod.NativeProbe, "available", return_value=True),
                      mock.patch.object(self.mod.NativeProbe, "request", return_value=dict(expected)) as req):
                    self.assertEqual(self.mod._evaluate_diagnosis_policy("diagnose", payload), expected)
                req.assert_called_once_with("--completion-probe", "marketing-diagnosis-policy",
                                            {"mode": "diagnose", **payload})
                forged = dict(expected, stage=3, bottleneck_code="healthy_funnel")
                if stage != 3:
                    with (mock.patch.object(self.mod.NativeProbe, "available", return_value=True),
                          mock.patch.object(self.mod.NativeProbe, "request", return_value=forged)):
                        self.assertEqual(self.mod._evaluate_diagnosis_policy("diagnose", payload), expected)

    def test_allocation_policy_checks_explore_normalization_and_constraint_violations(self) -> None:
        exp_payload = {"pairs": [[50, 10], [200, 80]], "draws": 4000, "min_explore_floor": 0.10}
        exp_expected = {"explore": True, "draws": 4000, "effective_floor": 0.10, "beta": [[11, 41], [81, 121]]}
        with (mock.patch.object(self.mod.NativeProbe, "available", return_value=True),
              mock.patch.object(self.mod.NativeProbe, "request", return_value=dict(exp_expected)) as req):
            self.assertEqual(self.mod._evaluate_allocation_policy("explore_check", exp_payload), exp_expected)
        req.assert_called_once_with("--completion-probe", "marketing-allocation-policy",
                                    {"mode": "explore_check", **exp_payload})

        norm_payload = {"wins": [0, 4000], "draws": 4000, "explore": True, "min_explore_floor": 0.10}
        norm_expected = {"shares": [0.0909, 0.9091], "effective_floor": 0.10, "sum_shares": 1.0}
        with (mock.patch.object(self.mod.NativeProbe, "available", return_value=True),
              mock.patch.object(self.mod.NativeProbe, "request", return_value=dict(norm_expected))):
            self.assertEqual(self.mod._evaluate_allocation_policy("normalize_shares", norm_payload), norm_expected)
        with (mock.patch.object(self.mod.NativeProbe, "available", return_value=True),
              mock.patch.object(self.mod.NativeProbe, "request", return_value={"shares": [0.0, 1.0],
                                                                               "effective_floor": 0.10,
                                                                               "sum_shares": 1.0})):
            self.assertEqual(self.mod._evaluate_allocation_policy("normalize_shares", norm_payload), norm_expected)

        bad_payload = {
            "variants": [
                {"thompson_traffic_share": 0.05, "bottleneck_code": "bogus_code",
                 "engaged_rate": 0.3, "activation_cvr": 0.1, "account_cvr": 0.05, "paid_cvr": -0.01},
                {"thompson_traffic_share": 1.20, "bottleneck_code": "healthy_funnel",
                 "engaged_rate": 0.3, "activation_cvr": 0.1, "account_cvr": 0.05, "paid_cvr": 0.01},
            ],
            "min_explore_floor": 0.10,
        }
        got = self.mod._evaluate_allocation_policy("validate_constraints", bad_payload)
        self.assertFalse(got["valid"])
        self.assertIn("share_below_floor:0", got["violations"])
        self.assertIn("invalid_bottleneck:0", got["violations"])
        self.assertIn("negative_rate:paid_cvr:0", got["violations"])
        self.assertIn("share_out_of_range:1", got["violations"])
        self.assertIn("share_sum_mismatch", got["violations"])

        with (mock.patch.object(self.mod.NativeProbe, "available", return_value=True),
              mock.patch.object(self.mod.NativeProbe, "request") as req):
            self.mod._evaluate_allocation_policy("explore_check", {"pairs": [[50, 10]], "draws": 10,
                                                                   "min_explore_floor": float("nan")})
        req.assert_not_called()

    def test_batch_stage_advice_exact_and_isolated(self):
        op = "marketing-stage-advice"
        with mock.patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        measured = [([100, 30, 10, 2], [0.2, 0.15, 0.05])] * 5
        stages = [3, 1, 0, 2, 1]
        expected = [list(self.mod._stage_diagnosis(*row, s)) for row, s in zip(measured, stages)]
        rows = expected[:4]
        batch = self.mod._batch_stage_advice
        with (mock.patch.object(self.mod.NativeProbe, "available", return_value=True) as available,
              mock.patch.object(self.mod.NativeProbe, "request", return_value={"advice": rows}) as probe):
            result = batch(measured, stages)
            self.assertEqual(result, expected)
            self.assertIs(result[-1], rows[1])
            probe.assert_called_once_with("--completion-probe", op, {"keys": [[3, 0], [1, 15], [0, 20], [2, 5]]})
            for reply in (None, {}, {"advice": rows[::-1]}, {"advice": rows[:-1]},
                          {"advice": rows, "extra": 1}, {"advice": rows[:3] + [[False, "bad"]]}):
                probe.return_value = reply
                result = batch(measured, stages)
                self.assertEqual(result, expected)
                self.assertIsNot(result[0], rows[0])
            available.return_value = False
            probe.reset_mock()
            self.assertEqual(batch(measured, stages), expected)
            probe.assert_not_called()

    def test_keyword_table_compact_isolated_and_exact(self):
        op = "marketing-keyword-table"
        with mock.patch.dict(os.environ, {"HOME": "/fixture", "PRIVATE": "omit"}, clear=True):
            self.assertEqual(_process_environment("--completion-probe", op),
                             {"HOME": "/fixture", "MORU_HOME": str(ROOT)})
        row = dict(archetype="saas", tier="workflow", lang="ko", keyword="사용법",
                   utm_url="url#trial", hook="unused", product="unused", channel="unused")
        rows = [row, dict(row, keyword="guide"), row]
        first = "[SAAS|workflow|ko] 사용법 -> url#trial\n"
        text = first + "[SAAS|workflow|ko] guide -> url#trial\n" + first
        with (mock.patch.object(self.mod.NativeProbe, "available", return_value=True) as available,
              mock.patch.object(self.mod.NativeProbe, "request", return_value={"stdout": text}) as probe):
            self.assertIs(self.mod._keyword_table(rows), text)
            probe.assert_called_once_with("--completion-probe", op, {
                "rows": [["saas", "workflow", "ko", kw, "url#trial"] for kw in ("사용법", "guide", "사용법")],
            })
            for reply in (None, {}, {"stdout": False}, {"stdout": text.rstrip()},
                          {"stdout": first}, {"stdout": text, "extra": 1}):
                probe.return_value = reply
                output = self.mod._keyword_table(rows)
                self.assertEqual(output, text)
                self.assertIsNot(output, text)
            available.return_value = False
            probe.reset_mock()
            self.assertEqual(self.mod._keyword_table([]), "")
            self.assertEqual(self.mod._keyword_table(rows), text)
            probe.assert_not_called()

    def test_report_policy_and_main_wiring_preserve_outputs_and_fallback(self) -> None:
        slug_got = self.mod._evaluate_report_policy("slug", {"name": "Desk Craft! 2.0"})
        self.assertEqual(slug_got, {"slug": "desk_craft_2_0"})

        prof = self.mod.resolve_profile(archetype="devtool")
        summary_payload = {
            "name": prof["name"], "archetype_label": prof["archetype_label"], "schema_type": prof["schema_type"],
            "category": prof["category"], "pain": prof["pain"], "benefit": prof["benefit"],
            "not_for": prof["not_for"], "url": prof["url"], "verified_numbers": prof["verified_numbers"],
        }
        expected_summary = self.mod._evaluate_report_policy_python("bot_summary", summary_payload)
        with (mock.patch.object(self.mod.NativeProbe, "available", return_value=True),
              mock.patch.object(self.mod.NativeProbe, "request", return_value={"forged": True})):
            self.assertEqual(self.mod._evaluate_report_policy("bot_summary", summary_payload), expected_summary)

        seen_ops: list[str] = []

        def fake_request(_flag: str, op: str, _payload: dict):
            seen_ops.append(op)
            return None

        out = io.StringIO()
        with (mock.patch.object(self.mod.NativeProbe, "available", return_value=True),
              mock.patch.object(self.mod.NativeProbe, "request", side_effect=fake_request),
              contextlib.redirect_stdout(out)):
            rc = self.mod.main(["discover", "--archetype", "game", "--name", "CitySim"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue())["name"], "CitySim")
        self.assertEqual(seen_ops, ["marketing-cli-parse"])

        seen_ops.clear()
        table_out = io.StringIO()
        with (mock.patch.object(self.mod.NativeProbe, "available", return_value=True),
              mock.patch.object(self.mod.NativeProbe, "request", side_effect=fake_request),
              contextlib.redirect_stdout(table_out)):
            rc = self.mod.main(["keywords", "--archetype", "saas", "--lang", "en", "--format", "table"])
        self.assertEqual(rc, 0)
        self.assertIn("[SAAS|pain_point|en]", table_out.getvalue())
        self.assertIn("marketing-keyword-table", seen_ops)
        self.assertNotIn("marketing-report-policy", seen_ops)
        self.assertTrue(table_out.getvalue().endswith("\n"))


if __name__ == "__main__":
    unittest.main()
