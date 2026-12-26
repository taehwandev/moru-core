"""Focused native dispatch, parity, and fail-closed tests for Unit #5 Phase 2C skill-hook policies."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_skill_draft as draft_mod
import agent_skill_feedback as fb_mod
import agent_skill_followup as fu_mod
import agent_skill_hooks as hooks_mod
import agent_skill_learning as learn_mod
import agent_skill_maintenance as maint_mod
import agent_skill_state as state_mod
from support.native_probe_transport import NativeProbe, _process_environment


def _sha(char: str) -> str:
    return char * 64


class HookSkillPhase2CNativeTests(unittest.TestCase):
    def test_all_phase2c_operations_use_isolated_environment(self) -> None:
        for op in (
            "hook-skill-state-policy",
            "hook-skill-feedback-policy",
            "hook-skill-maintenance-policy",
        ):
            with self.subTest(op=op), patch.dict(
                "os.environ", {"OPENROUTER_API_KEY": "secret", "HOME": "/tmp/h"}, clear=True
            ):
                env = _process_environment("--completion-probe", op)
                self.assertIsNotNone(env)
                self.assertNotIn("OPENROUTER_API_KEY", env)

    def test_skill_state_identities_candidate_segment_and_receipt_fail_closed(self) -> None:
        expected_cand = state_mod.opaque_key(
            json.dumps({"skill_id": "testing", "signal": "missing_rule"}, sort_keys=True)
        )
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe,
            "request",
            return_value={
                "safe_skill_id": True,
                "safe_signal": True,
                "canonical_signal": True,
                "candidate_id": expected_cand,
                "occurrence_key": "",
                "observation_id": "",
            },
        ) as probe:
            self.assertEqual(
                expected_cand,
                state_mod._native_candidate_identities("testing", "missing_rule")["candidate_id"],
            )
        self.assertEqual("hook-skill-state-policy", probe.call_args.args[1])

        # Inner-loop candidate_id() stays local without spawning extra probes.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", side_effect=AssertionError("unexpected inner-loop probe")
        ):
            self.assertEqual(expected_cand, state_mod.candidate_id("testing", "missing_rule"))

        # Forged candidate_id in boundary helper is rejected and falls back to exact digest.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"candidate_id": "0" * 16}
        ):
            self.assertEqual(
                expected_cand,
                state_mod._native_candidate_identities("testing", "missing_rule")["candidate_id"],
            )

        # Forged valid=True on malformed candidate record is rejected.
        bad_record = {"schema_version": 2, "candidate_id": expected_cand, "status": "review_ready"}
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"valid": True, "gap_types": []}
        ):
            self.assertFalse(
                state_mod._native_validate_candidate_record(bad_record, expected_cand, expected_status="review_ready")
            )

        # Forged valid=True on non-zero returncode maintenance receipt is rejected.
        bad_receipt = {
            "candidate_id": expected_cand,
            "status": "SUCCESS",
            "returncode": 1,
            "target_scope": "rules",
            "verification_kind": "workflow_validate",
            "promotion_target": "testing",
            "target_relative": "common/skills/testing/SKILL.md",
            "target_sha256": _sha("a"),
        }
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"valid": True}
        ):
            self.assertFalse(
                state_mod.valid_maintenance_receipt(bad_receipt, expected_cand, "workflow_validate")
            )

        # skill_name_segment parity + forged-segment rejection.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"segment": "wrong"}
        ):
            self.assertEqual(
                "agent_operating_skill",
                state_mod.skill_name_segment("common/skills/agent-operating-skill/SKILL.md"),
            )

    def test_draft_policy_and_followup_state_classification_fail_closed(self) -> None:
        proposal = "Add a clear rule requiring verified test output before review."
        sha = hashlib.sha256(proposal.encode("utf-8")).hexdigest()
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"normalized": proposal, "sha256": sha, "usable": True}
        ) as probe:
            self.assertEqual(proposal, draft_mod.normalize_proposal(f"  {proposal}\r\n"))
        self.assertEqual("draft_policy", probe.call_args.args[2]["kind"])

        # Forged usable=True on too-short proposal is rejected.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"normalized": "short", "sha256": _sha("a"), "usable": True}
        ):
            self.assertEqual("", draft_mod.normalize_proposal("short"))

        # Forged valid=True on tampered draft digest is rejected.
        cand = state_mod.candidate_id("testing", "missing_rule")
        tampered = {
            "schema_version": 1,
            "candidate_id": cand,
            "draft_id": "1" * 16,
            "status": "draft",
            "privacy": draft_mod.DRAFT_PRIVACY,
            "proposal": proposal,
            "proposal_sha256": _sha("f"),
        }
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"valid": True, "binding": {"draft_id": "1" * 16, "draft_sha256": _sha("f")}}
        ):
            self.assertFalse(draft_mod.valid_draft(tampered, cand))

        # Forged empty candidate_failures when state is missing/pending is rejected.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value={"failures": []}
            ):
                failures = fu_mod._candidate_failures(root, cand, {"gap_a"})
            self.assertEqual({f"skill follow-up curation pending: candidate={cand}"}, failures)

        # Forged retrospective_fields drop falls back to exact last ledger entry.
        ledger = {
            "entries": [
                {"gate": "retrospective check", "fields": {"outcome": "no_reusable_gap"}},
                {"gate": "retrospective check", "fields": {"outcome": "reusable_gap", "observation": "recorded"}},
            ]
        }
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"fields": {}}
        ):
            self.assertEqual(
                {"outcome": "reusable_gap", "observation": "recorded"},
                fu_mod._retrospective_fields(ledger),
            )

    def test_feedback_validation_curation_details_review_decision_and_hook_verdict(self) -> None:
        # Forged ok=True on outcome=no_change is rejected and returns retrospective_gate_required.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"ok": True, "normalized_proposal": "", "effective_gap": ""}
        ):
            err_res, err_details, _, _ = fb_mod._validate_feedback_input(
                outcome="no_change",
                normalized_skill="testing",
                skill_is_canonical=True,
                normalized_signal="missing_rule",
                retrospective={"outcome": "reusable_gap", "observation": "recorded", "skills_checked": "testing"},
                gap_type="",
                proposal="",
            )
        self.assertEqual("retrospective_gate_required", err_res["reason"])
        self.assertEqual(2, len(err_details))

        # Valid feedback input with proposal derives gap_<12-hex> via native probe.
        proposal = "Ensure skill feedback records explicit gate verification instructions."
        expected_gap = f"gap_{hashlib.sha256(proposal.encode('utf-8')).hexdigest()[:12]}"
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe,
            "request",
            return_value={"ok": True, "normalized_proposal": proposal, "effective_gap": expected_gap},
        ) as probe:
            err_res, _, norm_prop, eff_gap = fb_mod._validate_feedback_input(
                outcome="observed",
                normalized_skill="testing",
                skill_is_canonical=True,
                normalized_signal="missing_rule",
                retrospective={"outcome": "reusable_gap", "observation": "recorded", "skills_checked": "testing"},
                gap_type="",
                proposal=proposal,
            )
        self.assertIsNone(err_res)
        self.assertEqual(proposal, norm_prop)
        self.assertEqual(expected_gap, eff_gap)
        self.assertEqual("hook-skill-feedback-policy", probe.call_args.args[1])

        # Declined curation details reject forged empty list.
        not_queued = [
            {"candidate_id": "1" * 16, "reason": "already_awaiting_review"},
            {"candidate_id": "2" * 16, "reason": "already_awaiting_review"},
        ]
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"details": []}
        ):
            details = fb_mod._declined_curation_details(not_queued, focus_candidate_id="2" * 16)
        self.assertEqual(2, len(details))
        self.assertIn("2" * 16, details[1])
        self.assertIn("(2 candidates total)", details[1])

        # Review decision validation rejects forged ok=True when draft is missing.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe,
            "request",
            return_value={"ok": True, "status": "staged_patch", "next_action": "separate_verified_skill_maintenance", "merged_gaps": []},
        ):
            reason, *_ = learn_mod._native_review_decision_validate(
                "a" * 16, "stage_patch", "gap_a", "clarify_rule", "testing",
                occurrences=1, min_occurrences=1, has_draft=False, staged_full=False,
                restaging=False, existing_gaps=[],
            )
        self.assertEqual("skill_draft_required", reason)

        # Hook verdict projection rejects forged success=True on retrospective_gate_required.
        captured: list[tuple[bool, bool]] = []
        args = SimpleNamespace(
            project=ROOT, rules=ROOT, evidence=None, output=None,
            skill_feedback_outcome="no_change", skill_id="testing",
            feedback_signal="missing_rule", feedback_gap="", draft_proposal="",
            draft_proposal_file="", change_type="", promotion_target="",
        )
        with patch.object(hooks_mod, "preflight_evidence_path", return_value=ROOT / "p.json"), patch.object(
            hooks_mod, "record_skill_feedback",
            return_value=({"created": False, "reason": "retrospective_gate_required"}, ["req"]),
        ), patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"stage_ok": True, "success": True, "invocation_error": False}
        ), patch.object(
            hooks_mod, "finish_with_result",
            side_effect=lambda _n, ok, _d, _o, _p, _r, invocation_error=False: (captured.append((ok, invocation_error)), 1)[1],
        ):
            hooks_mod.skill_feedback_hook(args)
        self.assertEqual([(False, True)], captured)

    def test_maintenance_input_binding_verification_scope_and_reseal_fail_closed(self) -> None:
        # Forged ok=True on invalid candidate_id is rejected.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"ok": True, "mode": "applied"}
        ) as probe:
            self.assertEqual("invalid_candidate_id", maint_mod._validate_maintenance_input("bad", "applied"))
        self.assertEqual("hook-skill-maintenance-policy", probe.call_args.args[1])

        # Forged ok=True on failed verification returncode is rejected.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"ok": True}
        ):
            ver = maint_mod._classify_verification_result(
                "workflow_validate", {"returncode": 2, "stdout": "out", "stderr": "err"}, True
            )
        self.assertIsNotNone(ver)
        self.assertEqual("maintenance_verification_failed", ver["reason"])

        # Forged ok=True on target changed during verification is rejected.
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"ok": True}
        ):
            ver2 = maint_mod._classify_verification_result(
                "workflow_validate", {"returncode": 0, "stdout": "", "stderr": ""}, False
            )
        self.assertEqual("maintenance_target_changed_during_verification", ver2["reason"])

        # Forged ok=True on stale draft binding is rejected.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cand = state_mod.candidate_id("testing", "missing_rule")
            staged_file = root / state_mod.staged_path(cand)
            staged_file.parent.mkdir(parents=True, exist_ok=True)
            staged_file.write_text(json.dumps({
                "schema_version": 1,
                "candidate_id": cand,
                "skill_id": "testing",
                "signal": "missing_rule",
                "status": "staged_patch",
                "privacy": "safe_slugs_and_opaque_ids_only",
                "review_decision": "stage_patch",
                "gap_type": "gap_a",
                "change_type": "clarify_rule",
                "promotion_target": "testing",
                "draft_id": "1" * 16,
                "draft_sha256": _sha("a"),
            }), encoding="utf-8")
            with patch.object(NativeProbe, "available", return_value=True), patch.object(
                NativeProbe, "request", return_value={"ok": True}
            ):
                _, err = maint_mod._load_staged_candidate(root, cand)
            self.assertEqual("skill_draft_stale", err)

        # Forged eligible=True on reseal when target is outside pathspec or drift exists is rejected.
        rec = {"status": "SUCCESS", "schema_version": 3, "review_scope": "pathspec: a.py", "review_paths": ["a.py"]}
        with patch.object(NativeProbe, "available", return_value=True), patch.object(
            NativeProbe, "request", return_value={"eligible": True, "note": ""}
        ):
            eligible, note = fb_mod._reseal_eligibility(rec, "project", "common/skills/testing/SKILL.md", True)
        self.assertFalse(eligible)
        self.assertIn("outside review_paths", note)


if __name__ == "__main__":
    unittest.main()
