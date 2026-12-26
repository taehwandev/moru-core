//! owner: Pure skill-maintenance input/staged-binding validation, target-scope rules, verification result projection, and review-reseal eligibility for Unit #5.
//! allowed imports: serde_json.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, agent_skill_maintenance, agent_skill_feedback, and hook skill parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Map, Value};

const MAX_ITEMS: usize = 4096;

pub(super) struct HookSkillMaintenancePolicy;

impl HookSkillMaintenancePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "hook-skill-maintenance-policy" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "validate_maintenance_input" if obj.len() == 3 => Self::validate_maintenance_input(obj),
            "validate_staged_binding" if obj.len() == 6 => Self::validate_staged_binding(obj),
            "target_scope_rules" if obj.len() == 5 => Self::target_scope_rules(obj),
            "verification_result" if obj.len() == 6 => Self::verification_result(obj),
            "reseal_eligibility" if obj.len() == 8 => Self::reseal_eligibility(obj),
            _ => None,
        }
    }

    fn validate_maintenance_input(obj: &Map<String, Value>) -> Option<Value> {
        let candidate_id = obj.get("candidate_id")?.as_str()?;
        let outcome = obj.get("outcome")?.as_str()?;
        if !Self::is_candidate_id(candidate_id) {
            return Some(json!({"ok": false, "reason": "invalid_candidate_id"}));
        }
        match outcome {
            "rejected" | "applied" => Some(json!({"ok": true, "mode": outcome})),
            _ => Some(json!({"ok": false, "reason": "invalid_maintenance_outcome"})),
        }
    }

    fn validate_staged_binding(obj: &Map<String, Value>) -> Option<Value> {
        let staged_exists = obj.get("staged_exists")?.as_bool()?;
        let completed_exists = obj.get("completed_exists")?.as_bool()?;
        let valid_staged = obj.get("valid_staged")?.as_bool()?;
        let current_binding = obj.get("current_binding")?.as_object()?;
        let reviewed_binding = obj.get("reviewed_binding")?.as_object()?;
        if staged_exists {
            if !valid_staged {
                return Some(json!({"ok": false, "reason": "staged_candidate_invalid"}));
            }
            if current_binding.is_empty() || current_binding != reviewed_binding {
                return Some(json!({"ok": false, "reason": "skill_draft_stale"}));
            }
            return Some(json!({"ok": true}));
        }
        if completed_exists {
            return Some(json!({"ok": false, "reason": "candidate_not_staged"}));
        }
        Some(json!({"ok": false, "reason": "candidate_not_found"}))
    }

    fn target_scope_rules(obj: &Map<String, Value>) -> Option<Value> {
        let target_scope = obj.get("target_scope")?.as_str()?;
        let target_relative = obj.get("target_relative")?.as_str()?;
        let promotion_target = obj.get("promotion_target")?.as_str()?;
        let canonical_rules_worktree = obj.get("canonical_rules_worktree")?.as_bool()?;

        let is_relative = !target_relative.starts_with('/');
        let parts: Vec<&str> = target_relative
            .split('/')
            .filter(|p| !p.is_empty() && *p != ".")
            .collect();
        let canonical_bundle: Option<Vec<&str>> = if is_relative
            && parts.len() >= 3
            && matches!(parts[0], "common" | "workflows" | "docs")
            && parts[1] == "skills"
        {
            Some(parts[..3].to_vec())
        } else if is_relative && parts.len() >= 4 && parts[0] == "platforms" && parts[2] == "skills"
        {
            Some(parts[..4].to_vec())
        } else {
            None
        };

        let segment = Self::skill_name_segment(&parts);
        if promotion_target.is_empty() || segment != promotion_target {
            return Some(json!({
                "matches_promotion": false,
                "allowed": false,
                "canonical_bundle": canonical_bundle,
                "project_bundle_prefix": Value::Null,
            }));
        }
        if target_scope == "rules" {
            return Some(json!({
                "matches_promotion": true,
                "allowed": true,
                "canonical_bundle": canonical_bundle,
                "project_bundle_prefix": Value::Null,
            }));
        }
        if target_scope != "project" {
            return Some(json!({
                "matches_promotion": true,
                "allowed": false,
                "canonical_bundle": canonical_bundle,
                "project_bundle_prefix": Value::Null,
            }));
        }
        if canonical_rules_worktree {
            return Some(json!({
                "matches_promotion": true,
                "allowed": true,
                "canonical_bundle": canonical_bundle,
                "project_bundle_prefix": Value::Null,
            }));
        }
        let project_prefix: Option<Vec<&str>> = if is_relative
            && parts.len() > 3
            && parts[..3] == [".agents", "shared", "llm-skills"]
        {
            Some(parts[..4].to_vec())
        } else if is_relative && parts.len() > 3 && parts[..3] == [".agents", "local", "skills"] {
            Some(parts[..4].to_vec())
        } else {
            None
        };
        Some(json!({
            "matches_promotion": true,
            "allowed": false,
            "canonical_bundle": canonical_bundle,
            "project_bundle_prefix": project_prefix,
        }))
    }

    fn verification_result(obj: &Map<String, Value>) -> Option<Value> {
        let kind = obj.get("verification_kind")?.as_str()?;
        let returncode = Self::strict_i64(obj.get("returncode")?)?;
        let stdout = obj.get("stdout")?.as_str()?;
        let stderr = obj.get("stderr")?.as_str()?;
        let sha_stable = obj.get("target_sha_matches")?.as_bool()?;
        if returncode != 0 {
            let out_trunc: String = stdout.chars().take(2000).collect();
            let err_trunc: String = stderr.chars().take(2000).collect();
            return Some(json!({
                "ok": false,
                "result": {
                    "updated": false,
                    "reason": "maintenance_verification_failed",
                    "verification": {
                        "kind": kind,
                        "returncode": returncode,
                        "stdout": out_trunc,
                        "stderr": err_trunc,
                    },
                },
            }));
        }
        if !sha_stable {
            return Some(json!({
                "ok": false,
                "result": {
                    "updated": false,
                    "reason": "maintenance_target_changed_during_verification",
                },
            }));
        }
        Some(json!({"ok": true}))
    }

    fn reseal_eligibility(obj: &Map<String, Value>) -> Option<Value> {
        let record_status = obj.get("record_status")?.as_str()?;
        let schema_version = Self::strict_i64(obj.get("schema_version")?)?;
        let review_scope = obj.get("review_scope")?.as_str()?;
        let review_paths_arr = obj.get("review_paths")?.as_array()?;
        if review_paths_arr.len() > MAX_ITEMS {
            return None;
        }
        let review_paths: Vec<&str> = review_paths_arr
            .iter()
            .map(Value::as_str)
            .collect::<Option<_>>()?;
        let target_scope = obj.get("target_scope")?.as_str()?;
        let target_relative = obj.get("target_relative")?.as_str()?;
        let no_unrelated_drift = obj.get("no_unrelated_drift")?.as_bool()?;

        if record_status != "SUCCESS" || !matches!(schema_version, 2 | 3) {
            return Some(json!({"eligible": false, "note": ""}));
        }
        if review_scope.starts_with("pathspec:")
            && target_scope == "project"
            && !review_paths.contains(&target_relative)
        {
            return Some(json!({
                "eligible": false,
                "note": "review reseal skipped: target outside review_paths; rerun review hook",
            }));
        }
        if !no_unrelated_drift {
            return Some(json!({
                "eligible": false,
                "note": "review reseal skipped: unrelated worktree changes detected since review; rerun review hook",
            }));
        }
        Some(json!({"eligible": true, "note": ""}))
    }

    fn skill_name_segment(parts: &[&str]) -> String {
        for (index, part) in parts.iter().enumerate() {
            if matches!(part.to_ascii_lowercase().as_str(), "skills" | "llm-skills")
                && index + 1 < parts.len()
            {
                return parts[index + 1].to_ascii_lowercase().replace('-', "_");
            }
        }
        String::new()
    }

    fn is_candidate_id(value: &str) -> bool {
        value.len() == 16
            && value
                .bytes()
                .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
    }

    fn strict_i64(value: &Value) -> Option<i64> {
        if value.is_boolean() {
            return None;
        }
        value.as_i64()
    }
}

#[cfg(test)]
#[path = "hook_skill_maintenance_policy_tests.rs"]
mod tests;
