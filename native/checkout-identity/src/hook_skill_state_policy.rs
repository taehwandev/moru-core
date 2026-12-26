//! owner: Pure skill-learning identity hashing, slug/record/receipt validation, and state-policy dispatch for Unit #5.
//! allowed imports: crate::python_text::PythonText, serde_json, sha2, std::collections::BTreeSet, and private hook_skill_draft_followup submodule.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, agent_skill_state, agent_skill_draft, agent_skill_followup, and hook skill parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "hook_skill_draft_followup.rs"]
mod hook_skill_draft_followup;

use crate::python_text::PythonText;
use hook_skill_draft_followup::HookSkillDraftFollowup;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;

const SCHEMA_VERSION: i64 = 1;
const DEFAULT_REVIEW_THRESHOLD: i64 = 2;
const PRIVACY_CONTENT_FREE: &str = "safe_slugs_and_opaque_ids_only";
const MAX_ITEMS: usize = 4096;
const FEEDBACK_SIGNALS: [&str; 7] = [
    "missing_rule",
    "unclear_ownership",
    "weak_verification",
    "stale_guidance",
    "missing_platform_guidance",
    "ambiguous_decision",
    "execution_error",
];

pub(super) struct HookSkillStatePolicy;

impl HookSkillStatePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "hook-skill-state-policy" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "identities" if obj.len() == 4 => Self::identities(obj),
            "validate_candidate" if obj.len() == 4 => Self::validate_candidate(obj),
            "validate_maintenance_receipt" if obj.len() == 4 => {
                Self::validate_maintenance_receipt(obj)
            }
            "skill_name_segment" if obj.len() == 2 => Self::skill_name_segment_probe(obj),
            "draft_policy" if obj.len() == 3 => HookSkillDraftFollowup::draft_policy(obj),
            "followup_policy" if obj.len() == 3 => HookSkillDraftFollowup::followup_policy(obj),
            _ => None,
        }
    }

    fn identities(obj: &Map<String, Value>) -> Option<Value> {
        let skill_id = obj.get("skill_id")?.as_str()?;
        let signal = obj.get("signal")?.as_str()?;
        let occurrence_id = obj.get("occurrence_id")?.as_str()?;
        let cand_id = Self::candidate_id(skill_id, signal)?;
        let occ_key = Self::opaque_key(occurrence_id);
        let obs_id = if occ_key.is_empty() {
            String::new()
        } else {
            Self::opaque_key(&format!("{cand_id}:{occ_key}"))
        };
        Some(json!({
            "safe_skill_id": Self::safe_slug(skill_id),
            "safe_signal": Self::safe_slug(signal),
            "canonical_signal": Self::is_canonical_signal(signal),
            "candidate_id": cand_id,
            "occurrence_key": occ_key,
            "observation_id": obs_id,
        }))
    }

    fn validate_candidate(obj: &Map<String, Value>) -> Option<Value> {
        let payload = obj.get("payload")?.as_object()?;
        let candidate = obj.get("candidate")?.as_str()?;
        let expected_status = obj.get("expected_status")?.as_str()?;
        let valid = Self::valid_candidate_record(payload, candidate, expected_status);
        let gap_types = Self::candidate_gap_types(payload);
        Some(json!({"valid": valid, "gap_types": gap_types}))
    }

    fn validate_maintenance_receipt(obj: &Map<String, Value>) -> Option<Value> {
        let receipt = obj.get("receipt")?.as_object()?;
        let candidate = obj.get("candidate")?.as_str()?;
        let verification_kind = obj.get("verification_kind")?.as_str()?;
        let target_sha = receipt
            .get("target_sha256")
            .and_then(Value::as_str)
            .unwrap_or("");
        let target_scope = receipt
            .get("target_scope")
            .and_then(Value::as_str)
            .unwrap_or("");
        let promotion_target = receipt
            .get("promotion_target")
            .and_then(Value::as_str)
            .unwrap_or("");
        let target_rel = receipt
            .get("target_relative")
            .and_then(Value::as_str)
            .unwrap_or("");
        let valid = Self::safe_slug(verification_kind)
            && receipt.get("candidate_id").and_then(Value::as_str) == Some(candidate)
            && receipt.get("status").and_then(Value::as_str) == Some("SUCCESS")
            && Self::strict_i64(receipt.get("returncode").unwrap_or(&Value::Null)) == Some(0)
            && matches!(target_scope, "rules" | "project")
            && receipt.get("verification_kind").and_then(Value::as_str) == Some(verification_kind)
            && Self::safe_slug(promotion_target)
            && !target_rel.is_empty()
            && Self::is_sha256(target_sha);
        Some(json!({"valid": valid}))
    }

    fn skill_name_segment_probe(obj: &Map<String, Value>) -> Option<Value> {
        let rel = obj.get("target_relative")?.as_str()?;
        Some(json!({"segment": Self::skill_name_segment(rel)}))
    }

    pub(super) fn valid_candidate_record(
        payload: &Map<String, Value>,
        candidate: &str,
        expected_status: &str,
    ) -> bool {
        let skill_id = payload
            .get("skill_id")
            .and_then(Value::as_str)
            .unwrap_or("");
        let signal = payload.get("signal").and_then(Value::as_str).unwrap_or("");
        let expected_cand = match Self::candidate_id(skill_id, signal) {
            Some(c) => c,
            None => return false,
        };
        if Self::strict_i64(payload.get("schema_version").unwrap_or(&Value::Null))
            != Some(SCHEMA_VERSION)
            || payload.get("candidate_id").and_then(Value::as_str) != Some(candidate)
            || payload.get("status").and_then(Value::as_str) != Some(expected_status)
            || payload.get("privacy").and_then(Value::as_str) != Some(PRIVACY_CONTENT_FREE)
            || !Self::safe_slug(skill_id)
            || !Self::is_canonical_signal(signal)
            || expected_cand != candidate
        {
            return false;
        }
        if expected_status == "review_ready" {
            let count = payload
                .get("distinct_occurrences")
                .and_then(Self::strict_i64);
            let threshold = match payload.get("threshold") {
                None => Some(DEFAULT_REVIEW_THRESHOLD),
                Some(v) => Self::strict_i64(v),
            };
            return matches!((count, threshold), (Some(c), Some(t)) if t >= 1 && c >= t);
        }
        if expected_status == "staged_patch" {
            let gap_type = payload
                .get("gap_type")
                .and_then(Value::as_str)
                .unwrap_or("");
            let change_type = payload
                .get("change_type")
                .and_then(Value::as_str)
                .unwrap_or("");
            let promotion_target = payload
                .get("promotion_target")
                .and_then(Value::as_str)
                .unwrap_or("");
            let draft_id = payload
                .get("draft_id")
                .and_then(Value::as_str)
                .unwrap_or("");
            let draft_sha = payload
                .get("draft_sha256")
                .and_then(Value::as_str)
                .unwrap_or("");
            return payload.get("review_decision").and_then(Value::as_str) == Some("stage_patch")
                && Self::safe_slug(gap_type)
                && Self::safe_slug(change_type)
                && Self::safe_slug(promotion_target)
                && Self::is_candidate_id(draft_id)
                && Self::is_sha256(draft_sha);
        }
        true
    }

    pub(super) fn candidate_gap_types(payload: &Map<String, Value>) -> Vec<String> {
        let Some(values) = payload.get("gap_types").and_then(Value::as_array) else {
            return Vec::new();
        };
        if values.len() > MAX_ITEMS {
            return Vec::new();
        }
        let mut set = BTreeSet::new();
        for item in values {
            if let Some(s) = item.as_str() {
                let trimmed = s.trim_matches(PythonText::whitespace);
                if Self::safe_slug(trimmed) {
                    set.insert(trimmed.to_string());
                }
            }
        }
        set.into_iter().collect()
    }

    pub(super) fn candidate_id(skill_id: &str, signal: &str) -> Option<String> {
        let sig_json = PythonText::json_ascii(signal)?;
        let skill_json = PythonText::json_ascii(skill_id)?;
        let encoded = format!(r#"{{"signal": {sig_json}, "skill_id": {skill_json}}}"#);
        Some(Self::opaque_key(&encoded))
    }

    pub(super) fn opaque_key(value: &str) -> String {
        let trimmed = value.trim_matches(PythonText::whitespace);
        if trimmed.is_empty() {
            return String::new();
        }
        let digest = format!("{:x}", Sha256::digest(trimmed.as_bytes()));
        digest[..16].to_string()
    }

    pub(super) fn safe_slug(value: &str) -> bool {
        let trimmed = value.trim_matches(PythonText::whitespace);
        (2..=41).contains(&trimmed.len())
            && trimmed.as_bytes()[0].is_ascii_lowercase()
            && trimmed
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
    }

    pub(super) fn is_candidate_id(value: &str) -> bool {
        value.len() == 16
            && value
                .bytes()
                .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    }

    pub(super) fn is_sha256(value: &str) -> bool {
        value.len() == 64
            && value
                .bytes()
                .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    }

    pub(super) fn is_canonical_signal(signal: &str) -> bool {
        FEEDBACK_SIGNALS.contains(&signal)
    }

    pub(super) fn skill_name_segment(target_relative: &str) -> String {
        let parts: Vec<&str> = target_relative
            .split('/')
            .filter(|part| !part.is_empty() && *part != ".")
            .collect();
        for (index, part) in parts.iter().enumerate() {
            if matches!(part.to_ascii_lowercase().as_str(), "skills" | "llm-skills")
                && index + 1 < parts.len()
            {
                return parts[index + 1].to_ascii_lowercase().replace('-', "_");
            }
        }
        String::new()
    }

    pub(super) fn strict_i64(value: &Value) -> Option<i64> {
        if value.is_boolean() {
            return None;
        }
        value.as_i64()
    }
}

#[cfg(test)]
#[path = "hook_skill_state_policy_tests.rs"]
mod tests;
