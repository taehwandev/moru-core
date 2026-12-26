//! owner: Private skill-draft normalization/binding and follow-up state classification helpers for hook_skill_state_policy.
//! allowed imports: crate::python_text::PythonText, serde_json, sha2, std::collections::BTreeSet, and super::HookSkillStatePolicy.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: hook_skill_state_policy and hook skill parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use super::HookSkillStatePolicy;
use crate::python_text::PythonText;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;

const SCHEMA_VERSION: i64 = 1;
const MIN_PROPOSAL_CHARS: usize = 40;
const MAX_PROPOSAL_CHARS: usize = 4000;
const DRAFT_PRIVACY: &str = "local_draft_contains_task_prose";
const MAX_ITEMS: usize = 4096;

pub(super) struct HookSkillDraftFollowup;

impl HookSkillDraftFollowup {
    pub(super) fn draft_policy(obj: &Map<String, Value>) -> Option<Value> {
        let mode = obj.get("mode")?.as_str()?;
        let data = obj.get("data")?.as_object()?;
        match mode {
            "normalize" if data.len() == 1 => {
                let proposal = data.get("proposal")?.as_str()?;
                let normalized = Self::normalize_proposal(proposal);
                let sha = if normalized.is_empty() {
                    String::new()
                } else {
                    Self::sha256_hex(&normalized)
                };
                Some(json!({
                    "normalized": normalized,
                    "sha256": sha,
                    "usable": !sha.is_empty(),
                }))
            }
            "valid_draft" if data.len() == 2 => {
                let payload = data.get("payload")?.as_object()?;
                let candidate = data.get("candidate")?.as_str()?;
                let valid = Self::valid_draft(payload, candidate);
                let binding = if valid {
                    json!({
                        "draft_id": payload.get("draft_id").and_then(Value::as_str).unwrap_or(""),
                        "draft_sha256": payload.get("proposal_sha256").and_then(Value::as_str).unwrap_or(""),
                    })
                } else {
                    json!({})
                };
                Some(json!({"valid": valid, "binding": binding}))
            }
            "prepare_draft" if data.len() == 6 => Self::prepare_draft(data),
            _ => None,
        }
    }

    pub(super) fn followup_policy(obj: &Map<String, Value>) -> Option<Value> {
        let mode = obj.get("mode")?.as_str()?;
        let data = obj.get("data")?.as_object()?;
        match mode {
            "retrospective_fields" if data.len() == 1 => Self::retrospective_fields(data),
            "valid_completed" if data.len() == 2 => {
                let payload = data.get("payload")?.as_object()?;
                let candidate = data.get("candidate")?.as_str()?;
                Some(json!({"valid": Self::valid_completed_record(payload, candidate)}))
            }
            "candidate_failures" if data.len() == 4 => Self::candidate_failures(data),
            _ => None,
        }
    }

    pub(super) fn normalize_proposal(value: &str) -> String {
        let normalized_nl = value.replace("\r\n", "\n").replace('\r', "\n");
        let text = normalized_nl.trim_matches(PythonText::whitespace);
        if text
            .chars()
            .any(|ch| ch == '\0' || ((ch as u32) < 32 && ch != '\t' && ch != '\n'))
        {
            return String::new();
        }
        let char_count = text.chars().count();
        if !(MIN_PROPOSAL_CHARS..=MAX_PROPOSAL_CHARS).contains(&char_count) {
            return String::new();
        }
        text.to_string()
    }

    fn valid_draft(payload: &Map<String, Value>, candidate: &str) -> bool {
        let proposal = payload
            .get("proposal")
            .and_then(Value::as_str)
            .unwrap_or("");
        let normalized = Self::normalize_proposal(proposal);
        HookSkillStatePolicy::strict_i64(payload.get("schema_version").unwrap_or(&Value::Null))
            == Some(SCHEMA_VERSION)
            && payload.get("candidate_id").and_then(Value::as_str) == Some(candidate)
            && payload.get("status").and_then(Value::as_str) == Some("draft")
            && payload.get("privacy").and_then(Value::as_str) == Some(DRAFT_PRIVACY)
            && !normalized.is_empty()
            && normalized == proposal
            && payload.get("proposal_sha256").and_then(Value::as_str)
                == Some(Self::sha256_hex(proposal).as_str())
    }

    fn prepare_draft(data: &Map<String, Value>) -> Option<Value> {
        let candidate = data.get("candidate")?.as_str()?;
        let proposal = data.get("proposal")?.as_str()?;
        let occurrence_id = data.get("occurrence_id")?.as_str()?;
        let existing_occ = data.get("existing_occurrences")?.as_array()?;
        let revising = data.get("revising")?.as_bool()?;
        let prior_revisions = HookSkillStatePolicy::strict_i64(data.get("prior_revisions")?)?;
        if existing_occ.len() > MAX_ITEMS || prior_revisions < 0 {
            return None;
        }
        let normalized = Self::normalize_proposal(proposal);
        if normalized.is_empty() {
            return Some(json!({"ok": false, "reason": "unusable_proposal"}));
        }
        let occ_key = HookSkillStatePolicy::opaque_key(occurrence_id);
        if !HookSkillStatePolicy::is_candidate_id(&occ_key) {
            return Some(json!({"ok": false, "reason": "missing_occurrence"}));
        }
        let mut keys = BTreeSet::new();
        for item in existing_occ {
            if let Some(s) = item.as_str() {
                if HookSkillStatePolicy::is_candidate_id(s) {
                    keys.insert(s.to_string());
                }
            }
        }
        keys.insert(occ_key);
        let draft_id = HookSkillStatePolicy::opaque_key(&format!("{candidate}:{normalized}"));
        let revisions = if revising { prior_revisions + 1 } else { 1 };
        Some(json!({
            "ok": true,
            "normalized_proposal": normalized,
            "proposal_sha256": Self::sha256_hex(&normalized),
            "draft_id": draft_id,
            "occurrence_keys": keys.into_iter().collect::<Vec<_>>(),
            "revisions": revisions,
        }))
    }

    fn retrospective_fields(data: &Map<String, Value>) -> Option<Value> {
        let ledger = match data.get("gate_evidence_ledger")? {
            Value::Null => return Some(json!({"fields": {}})),
            Value::Object(map) => map,
            _ => return None,
        };
        if let Some(Value::Array(entries)) = ledger.get("entries") {
            if entries.len() > MAX_ITEMS {
                return None;
            }
            let mut found: Option<&Map<String, Value>> = None;
            for item in entries {
                if let Some(obj) = item.as_object() {
                    if obj.get("gate").and_then(Value::as_str) == Some("retrospective check") {
                        if let Some(rec) = obj.get("fields").and_then(Value::as_object) {
                            found = Some(rec);
                        }
                    }
                }
            }
            if let Some(fields) = found {
                if !fields.is_empty() {
                    return Some(json!({"fields": Value::Object(fields.clone())}));
                }
            }
        }
        if let Some(entry_fields) = ledger.get("entry_fields").and_then(Value::as_object) {
            if let Some(rec) = entry_fields
                .get("retrospective check")
                .and_then(Value::as_object)
            {
                return Some(json!({"fields": Value::Object(rec.clone())}));
            }
        }
        Some(json!({"fields": {}}))
    }

    fn valid_completed_record(payload: &Map<String, Value>, candidate: &str) -> bool {
        let status = payload.get("status").and_then(Value::as_str).unwrap_or("");
        if !matches!(status, "no_change" | "applied" | "rejected") {
            return false;
        }
        if !HookSkillStatePolicy::valid_candidate_record(payload, candidate, status) {
            return false;
        }
        if payload.get("next_action").and_then(Value::as_str) != Some("none") {
            return false;
        }
        if status == "no_change" {
            return payload.get("review_decision").and_then(Value::as_str) == Some("no_change");
        }
        payload.get("review_decision").and_then(Value::as_str) == Some("stage_patch")
            && payload.get("maintenance_outcome").and_then(Value::as_str) == Some(status)
            && [
                "gap_type",
                "change_type",
                "promotion_target",
                "verification_kind",
            ]
            .iter()
            .all(|field| {
                HookSkillStatePolicy::safe_slug(
                    payload.get(*field).and_then(Value::as_str).unwrap_or(""),
                )
            })
    }

    fn candidate_failures(data: &Map<String, Value>) -> Option<Value> {
        let candidate = data.get("candidate")?.as_str()?;
        let states_arr = data.get("existing_states")?.as_array()?;
        if states_arr.len() > 8 {
            return None;
        }
        let states: Vec<&str> = states_arr
            .iter()
            .map(Value::as_str)
            .collect::<Option<_>>()?;
        let req_arr = data.get("required_gap_types")?.as_array()?;
        if req_arr.len() > MAX_ITEMS {
            return None;
        }
        let required: BTreeSet<&str> = req_arr.iter().map(Value::as_str).collect::<Option<_>>()?;
        if states.len() > 1 {
            return Some(json!({
                "failures": [format!("skill follow-up state invalid: candidate={candidate}")],
            }));
        }
        if states.is_empty() {
            return Some(json!({
                "failures": [format!("skill follow-up curation pending: candidate={candidate}")],
            }));
        }
        let payload = data.get("payload")?.as_object()?;
        let carried: BTreeSet<String> = HookSkillStatePolicy::candidate_gap_types(payload)
            .into_iter()
            .collect();
        let all_carried = required.iter().all(|g| carried.contains(*g));
        let failures: Vec<String> = match states[0] {
            "bounded review" => {
                if HookSkillStatePolicy::valid_candidate_record(payload, candidate, "review_ready")
                {
                    if !all_carried {
                        vec![format!(
                            "skill follow-up curation pending: candidate={candidate}"
                        )]
                    } else {
                        vec![format!(
                            "skill follow-up bounded review pending: candidate={candidate}"
                        )]
                    }
                } else {
                    vec![format!(
                        "skill follow-up state invalid: candidate={candidate}"
                    )]
                }
            }
            "verified maintenance" => {
                if HookSkillStatePolicy::valid_candidate_record(payload, candidate, "staged_patch")
                {
                    vec![format!(
                        "skill follow-up verified maintenance pending: candidate={candidate}"
                    )]
                } else {
                    vec![format!(
                        "skill follow-up state invalid: candidate={candidate}"
                    )]
                }
            }
            "completed" => {
                if Self::valid_completed_record(payload, candidate) {
                    if all_carried {
                        Vec::new()
                    } else {
                        vec![format!(
                            "skill follow-up curation pending: candidate={candidate}"
                        )]
                    }
                } else {
                    vec![format!(
                        "skill follow-up state invalid: candidate={candidate}"
                    )]
                }
            }
            _ => return None,
        };
        Some(json!({"failures": failures}))
    }

    fn sha256_hex(text: &str) -> String {
        format!("{:x}", Sha256::digest(text.as_bytes()))
    }
}
