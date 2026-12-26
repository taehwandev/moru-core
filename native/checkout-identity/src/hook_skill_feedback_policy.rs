//! owner: Pure skill-feedback validation, declined-curation dispatch, review-decision validation, and hook verdict dispatch for Unit #5.
//! allowed imports: crate::python_text::PythonText, serde_json, sha2, and private hook_skill_feedback_format submodule.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, agent_skill_feedback, agent_skill_hooks, agent_skill_learning, and hook skill parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "hook_skill_feedback_format.rs"]
mod hook_skill_feedback_format;

use crate::python_text::PythonText;
use hook_skill_feedback_format::HookSkillFeedbackFormat;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};

const MAX_ITEMS: usize = 4096;
const MIN_PROPOSAL_CHARS: usize = 40;
const MAX_PROPOSAL_CHARS: usize = 4000;

pub(super) struct HookSkillFeedbackPolicy;

impl HookSkillFeedbackPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "hook-skill-feedback-policy" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "validate_feedback_input" if obj.len() == 8 => Self::validate_feedback_input(obj),
            "declined_curation_details" if obj.len() == 3 => {
                HookSkillFeedbackFormat::declined_curation_details(obj)
            }
            "review_decision_validate" if obj.len() == 8 => Self::review_decision_validate(obj),
            "hook_verdict_project" if obj.len() == 3 => {
                HookSkillFeedbackFormat::hook_verdict_project(obj)
            }
            _ => None,
        }
    }

    fn validate_feedback_input(obj: &Map<String, Value>) -> Option<Value> {
        let outcome = obj
            .get("outcome")?
            .as_str()?
            .trim_matches(PythonText::whitespace)
            .to_ascii_lowercase();
        if outcome == "no_change" {
            return Some(json!({
                "ok": false,
                "result": {"created": false, "reason": "retrospective_gate_required"},
                "details": [
                    "skill-feedback no_change does not satisfy the required retrospective check",
                    "record the retrospective check gate with skills_checked, outcome, and observation before finish; no skill observation was created",
                ],
            }));
        }
        if outcome != "observed" {
            return Some(json!({
                "ok": false,
                "result": {"created": false, "reason": "invalid_observation_outcome"},
                "details": ["skill observation skipped: invalid outcome; task completion is unchanged"],
            }));
        }
        let normalized_skill = obj.get("normalized_skill")?.as_str()?;
        let skill_is_canonical = obj.get("skill_is_canonical")?.as_bool()?;
        if normalized_skill.is_empty() || !skill_is_canonical {
            return Some(json!({
                "ok": false,
                "result": {"created": false, "reason": "unknown_canonical_skill"},
                "details": ["skill observation skipped: unknown canonical skill; task completion is unchanged"],
            }));
        }
        let normalized_signal = obj.get("normalized_signal")?.as_str()?;
        if normalized_signal.is_empty() {
            return Some(json!({
                "ok": false,
                "result": {"created": false, "reason": "unknown_feedback_signal"},
                "details": ["skill observation skipped: signal is not schema-owned; task completion is unchanged"],
            }));
        }
        let retro = obj.get("retrospective")?.as_object()?;
        let retro_outcome = retro
            .get("outcome")?
            .as_str()?
            .trim_matches(PythonText::whitespace)
            .to_ascii_lowercase();
        let retro_obs = retro
            .get("observation")?
            .as_str()?
            .trim_matches(PythonText::whitespace)
            .to_ascii_lowercase();
        let checked_arr = retro.get("checked_skills")?.as_array()?;
        if checked_arr.len() > MAX_ITEMS {
            return None;
        }
        let checked: Vec<&str> = checked_arr
            .iter()
            .map(Value::as_str)
            .collect::<Option<_>>()?;
        if retro_outcome != "reusable_gap"
            || retro_obs != "recorded"
            || !checked.contains(&normalized_skill)
        {
            return Some(json!({
                "ok": false,
                "result": {"created": false, "reason": "skill_not_checked_in_retrospective"},
                "details": ["skill observation skipped: skill was not bound to the current retrospective; task completion is unchanged"],
            }));
        }
        let proposal = obj.get("proposal")?.as_str()?;
        let norm_prop = Self::normalize_proposal(proposal);
        let raw_gap = obj
            .get("gap_type")?
            .as_str()?
            .trim_matches(PythonText::whitespace);
        let effective_gap = if !raw_gap.is_empty() {
            raw_gap.to_string()
        } else if !norm_prop.is_empty() {
            let digest = format!("{:x}", Sha256::digest(norm_prop.as_bytes()));
            format!("gap_{}", &digest[..12])
        } else {
            String::new()
        };
        Some(json!({
            "ok": true,
            "normalized_proposal": norm_prop,
            "effective_gap": effective_gap,
        }))
    }

    fn review_decision_validate(obj: &Map<String, Value>) -> Option<Value> {
        let candidate_id = obj.get("candidate_id")?.as_str()?;
        let decision = obj.get("decision")?.as_str()?;
        let promo_canonical = obj.get("promotion_target_canonical")?.as_bool()?;
        let gap_type = obj.get("gap_type")?.as_str()?;
        let change_type = obj.get("change_type")?.as_str()?;
        let promotion_target = obj.get("promotion_target")?.as_str()?;
        let ctx = obj.get("context")?.as_object()?;
        let occurrences = Self::strict_i64(ctx.get("occurrences")?)?;
        let min_occurrences = Self::strict_i64(ctx.get("min_occurrences")?)?;
        let has_draft = ctx.get("has_reviewed_draft")?.as_bool()?;
        let staged_full = ctx.get("staged_full")?.as_bool()?;
        let restaging = ctx.get("restaging")?.as_bool()?;
        let existing_arr = ctx.get("existing_gaps")?.as_array()?;
        if existing_arr.len() > MAX_ITEMS {
            return None;
        }
        if decision == "stage_patch" && !promo_canonical {
            return Some(json!({"ok": false, "reason": "unknown_promotion_target"}));
        }
        if !Self::is_candidate_id(candidate_id) {
            return Some(json!({"ok": false, "reason": "invalid_candidate_id"}));
        }
        if !matches!(decision, "no_change" | "stage_patch") {
            return Some(json!({"ok": false, "reason": "invalid_review_decision"}));
        }
        if occurrences < min_occurrences.max(1) {
            return Some(json!({"ok": false, "reason": "candidate_observations_missing"}));
        }
        if decision == "stage_patch"
            && !(Self::safe_slug(gap_type)
                && Self::safe_slug(change_type)
                && Self::safe_slug(promotion_target))
        {
            return Some(json!({"ok": false, "reason": "unsafe_review_fields"}));
        }
        if decision == "stage_patch" && !has_draft {
            return Some(json!({"ok": false, "reason": "skill_draft_required"}));
        }
        if decision == "stage_patch" && !restaging && staged_full {
            return Some(json!({"ok": false, "reason": "staged_queue_full"}));
        }
        let mut existing: Vec<String> = Vec::new();
        for item in existing_arr {
            if let Some(s) = item.as_str() {
                if Self::safe_slug(s) {
                    existing.push(s.to_string());
                }
            }
        }
        let mut merged: Vec<String> = Vec::new();
        if !gap_type.is_empty() && Self::safe_slug(gap_type) {
            merged.push(gap_type.to_string());
            for g in existing {
                if g != gap_type {
                    merged.push(g);
                }
            }
        } else {
            merged = existing;
        }
        merged.truncate(4);
        let (status, next_action) = if decision == "no_change" {
            ("no_change", "none")
        } else {
            ("staged_patch", "separate_verified_skill_maintenance")
        };
        Some(json!({
            "ok": true,
            "status": status,
            "next_action": next_action,
            "merged_gaps": merged,
        }))
    }

    fn normalize_proposal(value: &str) -> String {
        let normalized_nl = value.replace("\r\n", "\n").replace('\r', "\n");
        let text = normalized_nl.trim_matches(PythonText::whitespace);
        if text
            .chars()
            .any(|ch| ch == '\0' || ((ch as u32) < 32 && ch != '\t' && ch != '\n'))
        {
            return String::new();
        }
        if !(MIN_PROPOSAL_CHARS..=MAX_PROPOSAL_CHARS).contains(&text.chars().count()) {
            return String::new();
        }
        text.to_string()
    }

    fn safe_slug(value: &str) -> bool {
        let trimmed = value.trim_matches(PythonText::whitespace);
        (2..=41).contains(&trimmed.len())
            && trimmed.as_bytes()[0].is_ascii_lowercase()
            && trimmed
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
    }

    fn is_candidate_id(value: &str) -> bool {
        value.len() == 16
            && value
                .bytes()
                .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    }

    pub(super) fn strict_i64(value: &Value) -> Option<i64> {
        if value.is_boolean() {
            return None;
        }
        value.as_i64()
    }
}

#[cfg(test)]
#[path = "hook_skill_feedback_policy_tests.rs"]
mod tests;
