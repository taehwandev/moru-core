//! owner: review attestation v1/v2/v3 schema validation and input validation dispatcher.
//! allowed imports: PythonText, serde_json, std::collections::BTreeSet, review_attestation_inputs.
//! forbidden imports: filesystem, git/process execution, network, and ledger writes.
//! callers/tests: scripts/agent_review_attestation.py and tests/test_agent_review_attestation.py.
//! verification: exact schema field/fingerprint/subject checks and inline unit tests.

#[path = "review_attestation_inputs.rs"]
mod inputs;

use crate::python_text::PythonText;
use inputs::AttestationInputs;
use serde_json::{json, Map, Value};
use std::collections::BTreeSet;

const SCHEMA_VERSION: u64 = 3;
const MAX_PATHS: usize = 4096;

pub(super) fn evaluate(operation: &str, payload: &Value) -> Option<Value> {
    match operation {
        "review-attestation-shape" => shape_failures(payload),
        "review-attestation-inputs" => AttestationInputs::validate_record_inputs(payload),
        _ => None,
    }
}

fn fail(message: &str) -> Option<Value> {
    Some(json!({"failures": [message]}))
}

fn check_optional_v3_fields(
    record: &Map<String, Value>,
    expected_keys: &mut BTreeSet<&'static str>,
) -> Option<&'static str> {
    if let Some(project_inputs) = record.get("project_inputs") {
        let paths_nonempty = record
            .get("review_paths")
            .and_then(Value::as_array)
            .is_some_and(|a| !a.is_empty());
        let pathspec = record
            .get("review_scope")
            .and_then(Value::as_str)
            .is_some_and(|s| s.starts_with("pathspec:"));
        if !AttestationInputs::is_sha256(Some(project_inputs))
            || !paths_nonempty
            || !pathspec
            || record.get("review_subject") != Some(&json!({"kind": "working-tree"}))
        {
            return Some("review hook scoped inputs are invalid");
        }
        expected_keys.insert("project_inputs");
    }
    if let Some(rules_inputs) = record.get("rules_inputs") {
        if !AttestationInputs::is_sha256(Some(rules_inputs)) {
            return Some("review hook rules inputs are invalid");
        }
        expected_keys.insert("rules_inputs");
    }
    if let Some(protected) = record.get("protected_rules_inputs") {
        let has_rules = record
            .get("rules_inputs")
            .and_then(Value::as_str)
            .is_some_and(|s| !s.is_empty());
        if !has_rules || !AttestationInputs::is_sha256(Some(protected)) {
            return Some("review hook protected rules inputs are invalid");
        }
        expected_keys.insert("protected_rules_inputs");
    }
    if let Some(receipt) = record.get("review_checks") {
        expected_keys.insert("review_checks");
        let Some(obj) = receipt.as_object() else {
            return Some("review hook check provenance is invalid");
        };
        let src = obj.get("source_attestation");
        let src_ok = src.and_then(Value::as_str) == Some("") || AttestationInputs::is_sha256(src);
        if obj.len() != 3
            || !AttestationInputs::is_sha256(obj.get("snapshot_sha256"))
            || !AttestationInputs::is_sha256(obj.get("results_sha256"))
            || !src_ok
        {
            return Some("review hook check provenance is invalid");
        }
    }
    None
}

fn check_subject_and_counts(record: &Map<String, Value>, version: u64, paths_len: usize) -> Option<Result<(), &'static str>> {
    let mut subject = json!({"kind": "working-tree"});
    if matches!(version, 2 | 3) {
        let raw_subject = record.get("review_subject");
        if raw_subject.and_then(Value::as_object).is_some_and(|o| {
            o.get("files")
                .and_then(Value::as_array)
                .is_some_and(|fs| fs.iter().any(|f| f.get("size_bytes").is_some_and(Value::is_boolean)))
        }) {
            return None;
        }
        subject = match AttestationInputs::normalize_subject(raw_subject) {
            Ok(s) => s,
            Err(_) => return Some(Err("review hook attestation review subject is invalid")),
        };
        if Some(&subject) != raw_subject {
            return Some(Err("review hook attestation review subject is invalid"));
        }
        let subject_fp = AttestationInputs::canonical_sha256(&subject)?;
        if record.get("review_subject_fingerprint").and_then(Value::as_str) != Some(subject_fp.as_str()) {
            return Some(Err("review hook attestation review subject fingerprint is invalid"));
        }
        if version == 2 && subject.get("kind").and_then(Value::as_str) == Some("local-config") {
            return Some(Err("review hook attestation local config subject requires schema version 3"));
        }
    }
    if !record
        .get("review_scope")
        .and_then(Value::as_str)
        .is_some_and(|s| !s.trim_matches(PythonText::whitespace).is_empty())
    {
        return Some(Err("review hook attestation review scope is invalid"));
    }
    let count_val = record.get("changed_path_count")?;
    if count_val.is_boolean() {
        return None;
    }
    let Some(count) = count_val.as_u64() else {
        return Some(Err("review hook attestation changed path count is invalid"));
    };
    let kind = subject.get("kind").and_then(Value::as_str).unwrap_or("");
    if kind == "commit-range" && count as usize != paths_len {
        return Some(Err("review hook attestation commit range path count is invalid"));
    }
    if kind == "local-config" && count as usize != paths_len {
        return Some(Err("review hook attestation local config path count is invalid"));
    }
    let Some(checks) = record.get("checks").and_then(Value::as_object) else {
        return Some(Err("review hook attestation successful checks are invalid"));
    };
    if checks.len() != 5
        || checks.get("review_outcome").and_then(Value::as_str) != Some("pass")
        || checks.get("workflow_validate").and_then(Value::as_u64) != Some(0)
        || checks.get("diff_check").and_then(Value::as_u64) != Some(0)
        || checks.get("vibeguard").and_then(Value::as_str).is_none()
        || checks.get("worktree_unchanged").and_then(Value::as_bool) != Some(true)
    {
        return Some(Err("review hook attestation successful checks are invalid"));
    }
    Some(Ok(()))
}

fn shape_failures(payload: &Value) -> Option<Value> {
    let outer = payload.as_object()?;
    if outer.len() != 1 {
        return None;
    }
    let record = outer.get("record")?.as_object()?;
    let legacy_keys: BTreeSet<&'static str> = [
        "schema_version", "status", "agent_run_id", "preflight_evidence",
        "route_fingerprint", "project_git", "rules_git", "review_scope",
        "review_paths", "review_paths_fingerprint", "changed_path_count",
        "checks", "attestation_id",
    ]
    .into_iter()
    .collect();
    let mut expected_keys = legacy_keys.clone();
    expected_keys.insert("review_subject");
    expected_keys.insert("review_subject_fingerprint");

    let schema_version = match record.get("schema_version") {
        Some(Value::Number(n)) => n.as_u64(),
        Some(Value::Bool(_)) => return None,
        _ => None,
    };
    if schema_version == Some(SCHEMA_VERSION) {
        if let Some(err) = check_optional_v3_fields(record, &mut expected_keys) {
            return fail(err);
        }
    }
    if schema_version == Some(1) {
        if record.len() != legacy_keys.len() || !record.keys().all(|k| legacy_keys.contains(k.as_str())) {
            return fail("review hook attestation schema fields are invalid");
        }
        expected_keys = legacy_keys;
    }
    if record.len() != expected_keys.len() || !record.keys().all(|k| expected_keys.contains(k.as_str())) {
        return fail("review hook attestation schema fields are invalid");
    }
    let Some(version) = schema_version else {
        return fail("review hook attestation schema version or status is invalid");
    };
    if !matches!(version, 1..=3) || record.get("status").and_then(Value::as_str) != Some("SUCCESS") {
        return fail("review hook attestation schema version or status is invalid");
    }
    if !record
        .get("agent_run_id")
        .and_then(Value::as_str)
        .is_some_and(|s| !s.trim_matches(PythonText::whitespace).is_empty())
    {
        return fail("review hook attestation run id is invalid");
    }
    let Some(ev) = record.get("preflight_evidence").and_then(Value::as_object) else {
        return fail("review hook attestation preflight evidence is invalid");
    };
    if ev.len() != 2 || ev.get("path").and_then(Value::as_str).is_none() || !AttestationInputs::is_sha256(ev.get("sha256")) {
        return fail("review hook attestation preflight evidence is invalid");
    }
    let mut fp_fields = vec!["route_fingerprint", "review_paths_fingerprint", "attestation_id"];
    if matches!(version, 2 | 3) {
        fp_fields.push("review_subject_fingerprint");
    }
    for field in fp_fields {
        if !AttestationInputs::is_sha256(record.get(field)) {
            return fail(&format!("review hook attestation {field} is invalid"));
        }
    }
    let Some(paths) = record.get("review_paths").and_then(Value::as_array) else {
        return fail("review hook attestation review paths are invalid");
    };
    if paths.len() > MAX_PATHS {
        return None;
    }
    if paths.iter().any(|p| !p.as_str().is_some_and(|s| !s.is_empty())) {
        return fail("review hook attestation review paths are invalid");
    }
    let paths_fp = AttestationInputs::canonical_sha256(&Value::Array(paths.clone()))?;
    if record.get("review_paths_fingerprint").and_then(Value::as_str) != Some(paths_fp.as_str()) {
        return fail("review hook attestation review paths fingerprint is invalid");
    }
    match check_subject_and_counts(record, version, paths.len())? {
        Ok(()) => Some(json!({"failures": []})),
        Err(msg) => fail(msg),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_v3_shape_and_record_inputs() {
        let sha = "a".repeat(64);
        let paths = json!(["tracked.txt"]);
        let subject = json!({"kind": "working-tree"});
        let record = json!({
            "schema_version": 3, "status": "SUCCESS", "agent_run_id": "run-1",
            "preflight_evidence": {"path": "runs/a/preflight.json", "sha256": sha},
            "route_fingerprint": sha, "project_git": {}, "rules_git": {},
            "review_scope": "pathspec: tracked.txt", "review_paths": paths,
            "review_paths_fingerprint": AttestationInputs::canonical_sha256(&paths).unwrap(),
            "review_subject": subject,
            "review_subject_fingerprint": AttestationInputs::canonical_sha256(&subject).unwrap(),
            "changed_path_count": 1,
            "checks": {"review_outcome": "pass", "workflow_validate": 0, "diff_check": 0, "vibeguard": "Ready", "worktree_unchanged": true},
            "attestation_id": sha,
        });
        assert_eq!(evaluate("review-attestation-shape", &json!({"record": record})), Some(json!({"failures": []})));
        let sha_a = "a".repeat(40);
        let sha_b = "b".repeat(40);
        let inputs = json!({
            "scope": format!("commit-range: {sha_a}..{sha_b}"), "paths": ["a.py"],
            "changed_path_count": 1, "run_id": "run-1", "review_outcome": "pass",
            "reported_findings": false, "workflow_validate_rc": 0, "diff_check_rc": 0,
            "vibeguard_rc": 0, "review_subject": {"kind": "commit-range", "base_sha": sha_a, "head_sha": sha_b},
        });
        assert_eq!(evaluate("review-attestation-inputs", &inputs).unwrap()["ok"], json!(true));
        for separator in '\u{1c}'..='\u{1f}' {
            for field in ["agent_run_id", "review_scope"] {
                let mut blank = record.clone();
                blank[field] = json!(separator.to_string());
                let result = shape_failures(&json!({"record": blank})).unwrap();
                assert_eq!(result["failures"].as_array().unwrap().len(), 1);
            }
            let mut padded = inputs.clone();
            padded["run_id"] = json!(format!("{separator}run-1{separator}"));
            padded["review_outcome"] = json!(format!("{separator}PASS{separator}"));
            let result = AttestationInputs::validate_record_inputs(&padded).unwrap();
            assert_eq!(result["run_id"], "run-1");
            padded["run_id"] = json!(separator.to_string());
            let result = AttestationInputs::validate_record_inputs(&padded).unwrap();
            assert_eq!(result["ok"], false);
        }
    }

    #[test]
    fn canonical_paths_escape_del_and_unicode_like_python() {
        use sha2::{Digest, Sha256};
        let paths = json!(["\u{7f}", "한🙂", "\\u007f"]);
        let expected = br#"["\u007f","\ud55c\ud83d\ude42","\\u007f"]"#;
        assert_eq!(
            AttestationInputs::canonical_sha256(&paths).unwrap(),
            format!("{:x}", Sha256::digest(expected))
        );
    }
}
