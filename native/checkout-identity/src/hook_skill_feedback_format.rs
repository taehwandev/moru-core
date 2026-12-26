//! owner: Private declined-curation formatting and skill-hook verdict projection helpers for hook_skill_feedback_policy.
//! allowed imports: serde_json and super::HookSkillFeedbackPolicy.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: hook_skill_feedback_policy and hook skill parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use super::HookSkillFeedbackPolicy;
use serde_json::{json, Map, Value};

const MAX_ITEMS: usize = 4096;

pub(super) struct HookSkillFeedbackFormat;

impl HookSkillFeedbackFormat {
    pub(super) fn declined_curation_details(obj: &Map<String, Value>) -> Option<Value> {
        let items = obj.get("not_queued")?.as_array()?;
        if items.len() > MAX_ITEMS {
            return None;
        }
        let focus = obj.get("focus_candidate_id")?.as_str()?;
        if items.is_empty() {
            return Some(json!({"details": []}));
        }
        let mut details = vec![format!(
            "observations not queued for review: {}",
            items.len()
        )];
        let mut groups: Vec<(String, Vec<&Map<String, Value>>)> = Vec::new();
        for item in items {
            let map = item.as_object()?;
            let reason = map
                .get("reason")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            if let Some((_, bucket)) = groups.iter_mut().find(|(k, _)| *k == reason) {
                bucket.push(map);
            } else {
                groups.push((reason, vec![map]));
            }
        }
        for (reason, group_items) in groups {
            let count = group_items.len();
            let selected: Vec<&Map<String, Value>> = if matches!(
                reason.as_str(),
                "closed_review_no_new_gap" | "already_awaiting_review"
            ) {
                let picked = group_items
                    .iter()
                    .copied()
                    .find(|item| item.get("candidate_id").and_then(Value::as_str) == Some(focus))
                    .unwrap_or(group_items[0]);
                vec![picked]
            } else {
                group_items
            };
            let remedy = Self::declined_remedy(&reason);
            for item in &selected {
                let cand = item
                    .get("candidate_id")
                    .and_then(Value::as_str)
                    .unwrap_or("None");
                let grouped = if count > 1 && selected.len() == 1 {
                    format!(" ({count} candidates total)")
                } else {
                    String::new()
                };
                details.push(format!("    {cand}: {reason} -- {remedy}{grouped}"));
            }
        }
        Some(json!({"details": details}))
    }

    pub(super) fn hook_verdict_project(obj: &Map<String, Value>) -> Option<Value> {
        let hook_kind = obj.get("hook_kind")?.as_str()?;
        let data = obj.get("data")?.as_object()?;
        match hook_kind {
            "skill_feedback" if data.len() == 5 => {
                let has_extra = data.get("has_extra")?.as_bool()?;
                let created = data.get("created")?.as_bool()?;
                let idempotent = data.get("idempotent")?.as_bool()?;
                let review_updated = data.get("review_updated")?.as_bool()?;
                let reason = data.get("reason")?.as_str()?;
                let stage_ok = !has_extra || !(created || idempotent) || review_updated;
                let success = reason != "retrospective_gate_required" && stage_ok;
                Some(json!({
                    "stage_ok": stage_ok,
                    "success": success,
                    "invocation_error": !success,
                }))
            }
            "skill_maintenance" if data.len() == 2 => {
                let updated = data.get("updated")?.as_bool()?;
                let mut extra_details = Vec::new();
                if let Some(ver) = data.get("verification")?.as_object() {
                    if !ver.is_empty() {
                        let kind = ver.get("kind")?.as_str()?;
                        let rc = HookSkillFeedbackPolicy::strict_i64(ver.get("returncode")?)?;
                        extra_details.push(format!("verification: {kind} exited {rc}"));
                        for stream in ["stdout", "stderr"] {
                            if let Some(text) = ver.get(stream).and_then(Value::as_str) {
                                if !text.is_empty() {
                                    extra_details.push(format!("verification {stream}: {text}"));
                                }
                            }
                        }
                    }
                } else if !data.get("verification")?.is_null() {
                    return None;
                }
                Some(json!({
                    "success": updated,
                    "pending_closeout": !updated,
                    "extra_details": extra_details,
                }))
            }
            _ => None,
        }
    }

    fn declined_remedy(reason: &str) -> &'static str {
        match reason {
            "closed_review_no_new_gap" => {
                "a review already closed this skill and signal, and this recurrence named no new gap; pass --feedback-gap to reopen it"
            }
            "already_awaiting_review" => {
                "this skill and signal is already queued or staged; review that item instead of queueing a second one"
            }
            "unreadable_completed_record" => {
                "the completed record for this skill and signal cannot be read, so reopening it is unsafe; repair that record before observing again"
            }
            "ambiguous_completed_aliases" => {
                "more than one completed record maps to this skill and signal, so which to reopen is ambiguous"
            }
            _ => "no remedy is recorded for this reason",
        }
    }
}
