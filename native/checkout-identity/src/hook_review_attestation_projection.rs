//! owner: Pure review attestation payload projection, ledger/failure field projection, and subject-scope verification for Unit #5.
//! allowed imports: crate::python_text::PythonText, serde_json, sha2, std::collections::BTreeMap, and private hook_review_stability_policy submodule.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: completion_process, agent_review_attestation, agent_review_hook, agent_review_reuse, and hook review parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "hook_review_stability_policy.rs"]
mod hook_review_stability_policy;

use crate::python_text::PythonText;
use hook_review_stability_policy::HookReviewStabilityPolicy;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;

const SCHEMA_VERSION: u64 = 3;
const KNOWN_SNAPSHOT_FIELDS: [&str; 7] = [
    "scope",
    "paths",
    "files",
    "rules_sha256",
    "checker_sha256",
    "python",
    "limits",
];
const MAX_ITEMS: usize = 4096;

pub(super) struct HookReviewAttestationProjection;

impl HookReviewAttestationProjection {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        if operation != "hook-review-attestation-projection" {
            return None;
        }
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "ledger_fields" if obj.len() == 2 => Self::ledger_fields(obj),
            "gate_record" if obj.len() == 5 => Self::gate_record(obj),
            "failure_fields" if obj.len() == 3 => Self::failure_fields(obj),
            "verify_subject_scope" if obj.len() == 7 => {
                HookReviewStabilityPolicy::verify_subject_scope(obj)
            }
            "project_attestation_payload" if obj.len() == 17 => {
                Self::project_attestation_payload(obj)
            }
            "worktree_stability" if obj.len() == 9 => {
                HookReviewStabilityPolicy::worktree_stability(obj)
            }
            "snapshot_stability" if obj.len() == 4 => {
                HookReviewStabilityPolicy::snapshot_stability(obj)
            }
            _ => None,
        }
    }

    fn ledger_fields(obj: &Map<String, Value>) -> Option<Value> {
        let att = obj.get("attestation")?.as_object()?;
        let fields = Self::build_ledger_fields(att)?;
        Some(json!({"fields": fields}))
    }

    fn gate_record(obj: &Map<String, Value>) -> Option<Value> {
        let att = obj.get("attestation")?.as_object()?;
        let wf_rc = Self::optional_scalar_text(obj.get("workflow_validate_rc")?)?;
        let vg_overall = Self::optional_scalar_text(obj.get("vibeguard_overall")?)?;
        let reported_findings = obj.get("reported_findings")?.as_bool()?;
        let mut fields = Self::build_ledger_fields(att)?;
        fields.insert("workflow_validate".to_string(), Value::String(wf_rc));
        fields.insert("vibeguard".to_string(), Value::String(vg_overall));
        if reported_findings {
            fields.insert(
                "review_outcome".to_string(),
                Value::String("findings".to_string()),
            );
        }
        let evidence = if reported_findings {
            "read-only review hook completed with reported findings and left worktree unchanged"
        } else {
            "review hook completed successfully and left worktree unchanged"
        };
        Some(json!({"evidence": evidence, "fields": Value::Object(fields)}))
    }

    fn failure_fields(obj: &Map<String, Value>) -> Option<Value> {
        let signature = obj.get("signature")?.as_str()?;
        let mut fields = Map::new();
        fields.insert(
            "failure_signature".to_string(),
            Value::String(signature.to_string()),
        );
        match obj.get("review_snapshot_stability")? {
            Value::Null => {}
            Value::Object(stability) => {
                if let Some(Value::Bool(avail)) = stability.get("snapshot_available") {
                    fields.insert(
                        "review_snapshot_available".to_string(),
                        Value::String(if *avail { "true" } else { "false" }.to_string()),
                    );
                }
                if let Some(Value::Array(changed)) = stability.get("changed_fields") {
                    if changed.len() > MAX_ITEMS {
                        return None;
                    }
                    let filtered: Vec<&str> = changed
                        .iter()
                        .filter_map(Value::as_str)
                        .filter(|name| KNOWN_SNAPSHOT_FIELDS.contains(name))
                        .collect();
                    fields.insert(
                        "review_snapshot_changed_fields".to_string(),
                        Value::String(filtered.join(", ")),
                    );
                }
            }
            _ => return None,
        }
        Some(json!({"fields": Value::Object(fields)}))
    }

    fn project_attestation_payload(obj: &Map<String, Value>) -> Option<Value> {
        let run_id = obj.get("agent_run_id")?.as_str()?;
        let preflight_evidence = obj.get("preflight_evidence")?.as_object()?;
        let route_fp = obj.get("route_fingerprint")?.as_str()?;
        let project_git = obj.get("project_git")?.as_object()?;
        let rules_git = obj.get("rules_git")?.as_object()?;
        let scope = obj.get("review_scope")?.as_str()?;
        let paths = obj.get("review_paths")?.as_array()?;
        let paths_fp = obj.get("review_paths_fingerprint")?.as_str()?;
        let subject = obj.get("review_subject")?.as_object()?;
        let subject_fp = obj.get("review_subject_fingerprint")?.as_str()?;
        let count = Self::strict_i64(obj.get("changed_path_count")?)?;
        let vg_overall = obj.get("vibeguard_overall")?.as_str()?;
        if count < 0 || paths.len() > MAX_ITEMS || !paths.iter().all(Value::is_string) {
            return None;
        }
        let mut payload = Map::new();
        payload.insert("schema_version".to_string(), json!(SCHEMA_VERSION));
        payload.insert("status".to_string(), json!("SUCCESS"));
        payload.insert("agent_run_id".to_string(), json!(run_id));
        payload.insert(
            "preflight_evidence".to_string(),
            Value::Object(preflight_evidence.clone()),
        );
        payload.insert("route_fingerprint".to_string(), json!(route_fp));
        payload.insert(
            "project_git".to_string(),
            Value::Object(project_git.clone()),
        );
        payload.insert("rules_git".to_string(), Value::Object(rules_git.clone()));
        for key in ["rules_inputs", "protected_rules_inputs", "project_inputs"] {
            let val = obj.get(key)?;
            if !val.is_null() && val.as_str() != Some("") {
                payload.insert(key.to_string(), val.clone());
            }
        }
        let review_checks = obj.get("review_checks")?;
        if !review_checks.is_null() {
            payload.insert("review_checks".to_string(), review_checks.clone());
        }
        payload.insert("review_scope".to_string(), json!(scope));
        payload.insert("review_paths".to_string(), Value::Array(paths.clone()));
        payload.insert("review_paths_fingerprint".to_string(), json!(paths_fp));
        payload.insert("review_subject".to_string(), Value::Object(subject.clone()));
        payload.insert("review_subject_fingerprint".to_string(), json!(subject_fp));
        payload.insert("changed_path_count".to_string(), json!(count));
        payload.insert(
            "checks".to_string(),
            json!({
                "review_outcome": "pass",
                "workflow_validate": 0,
                "diff_check": 0,
                "vibeguard": vg_overall,
                "worktree_unchanged": true,
            }),
        );
        let id = Self::canonical_sha256(&Value::Object(payload.clone()))?;
        payload.insert("attestation_id".to_string(), json!(id));
        Some(json!({"payload": Value::Object(payload), "attestation_id": id}))
    }

    fn build_ledger_fields(att: &Map<String, Value>) -> Option<Map<String, Value>> {
        let mut fields = Map::new();
        fields.insert(
            "review_attestation".to_string(),
            Value::String(Self::truthy_text(att.get("attestation_id"))?),
        );
        fields.insert(
            "review_scope".to_string(),
            Value::String(Self::truthy_text(att.get("review_scope"))?),
        );
        fields.insert(
            "review_paths_fingerprint".to_string(),
            Value::String(Self::truthy_text(att.get("review_paths_fingerprint"))?),
        );
        let count_str = match att.get("changed_path_count") {
            None => String::new(),
            Some(Value::String(s)) => s.clone(),
            Some(v) if !v.is_boolean() => v.as_i64()?.to_string(),
            _ => return None,
        };
        fields.insert("changed_path_count".to_string(), Value::String(count_str));
        let subject_fp = Self::truthy_text(att.get("review_subject_fingerprint"))?;
        if !subject_fp.is_empty() {
            fields.insert(
                "review_subject_fingerprint".to_string(),
                Value::String(subject_fp),
            );
        }
        Some(fields)
    }

    fn truthy_text(value: Option<&Value>) -> Option<String> {
        match value {
            None | Some(Value::Null) => Some(String::new()),
            Some(Value::String(s)) => Some(s.clone()),
            _ => None,
        }
    }

    fn optional_scalar_text(value: &Value) -> Option<String> {
        match value {
            Value::Null => Some(String::new()),
            Value::String(s) => Some(s.clone()),
            v if !v.is_boolean() => Some(v.as_i64()?.to_string()),
            _ => None,
        }
    }

    fn strict_i64(value: &Value) -> Option<i64> {
        if value.is_boolean() {
            return None;
        }
        value.as_i64()
    }

    fn canonical_sha256(value: &Value) -> Option<String> {
        let sorted = Self::sorted_value(value)?;
        let raw = serde_json::to_string(&sorted).ok()?;
        let encoded = if raw.bytes().any(|b| b >= 0x7f) {
            PythonText::escape_json_unicode(&raw)
        } else {
            raw
        };
        Some(format!("{:x}", Sha256::digest(encoded.as_bytes())))
    }

    fn sorted_value(value: &Value) -> Option<Value> {
        match value {
            Value::Null | Value::Bool(_) | Value::String(_) => Some(value.clone()),
            Value::Number(n) if n.is_i64() || n.is_u64() => Some(value.clone()),
            Value::Number(_) => None,
            Value::Array(items) => items
                .iter()
                .map(Self::sorted_value)
                .collect::<Option<Vec<_>>>()
                .map(Value::Array),
            Value::Object(map) => {
                let mut ordered = BTreeMap::new();
                for (k, v) in map {
                    ordered.insert(k.clone(), Self::sorted_value(v)?);
                }
                let mut out = Map::with_capacity(ordered.len());
                for (k, v) in ordered {
                    out.insert(k, v);
                }
                Some(Value::Object(out))
            }
        }
    }
}

#[cfg(test)]
#[path = "hook_review_attestation_projection_tests.rs"]
mod tests;
