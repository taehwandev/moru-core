//! owner: ReactRnManifestPolicy; allowed imports: serde_json, std::collections::BTreeMap;
//! forbidden imports: filesystem reads/writes, network, subprocesses, environment, or clocks;
//! callers/tests: scripts/check_react_rn_external_skill_manifest.py, react_rn_manifest_policy_tests.rs, test_react_rn_external_skill_manifest_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_react_rn_external_skill_manifest tests.test_react_rn_external_skill_manifest_policy_native.

use serde_json::{json, Value};
use std::collections::BTreeMap;

const UNPINNED_COMMIT: &str = "unknown";

pub(super) struct ReactRnManifestPolicy;

impl ReactRnManifestPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "react-rn-manifest-delegation-policy" => delegation_policy(payload),
            "react-rn-manifest-provenance-policy" => provenance_policy(payload),
            "react-rn-manifest-report-policy" => report_policy(payload),
            _ => None,
        }
    }
}

fn optional_str<'a>(obj: &'a serde_json::Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(v) => Some(Some(v.as_str()?)),
    }
}

fn is_lower_hex(value: &str, len: usize) -> bool {
    value.len() == len
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn delegation_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "exec_native" => {
            let backend = obj.get("backend")?.as_str()?;
            let argv_is_none = obj.get("argv_is_none")?.as_bool()?;
            let remote_check = obj.get("remote_check")?.as_bool()?;
            let direct_entry = obj.get("direct_entry")?.as_bool()?;
            let bound_root_is_abs = obj.get("bound_root_is_abs")?.as_bool()?;
            let bound_root_resolved = optional_str(obj, "bound_root_resolved")?;
            let script_root = obj.get("script_root")?.as_str()?;
            let native_executable = obj.get("native_executable")?.as_bool()?;
            let delegate = argv_is_none
                && !remote_check
                && direct_entry
                && matches!(backend, "auto" | "rust")
                && bound_root_is_abs
                && bound_root_resolved == Some(script_root)
                && native_executable;
            Some(json!({"delegate": delegate}))
        }
        "parse_remote_head" => {
            let returncode = obj.get("returncode")?.as_i64()?;
            let stdout = obj.get("stdout")?.as_str()?;
            if returncode != 0 {
                return Some(json!({"head": Value::Null}));
            }
            let head = stdout
                .split_whitespace()
                .next()
                .filter(|token| is_lower_hex(token, 40));
            Some(json!({"head": head}))
        }
        _ => None,
    }
}

fn provenance_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "repositories" => {
            let repos = obj.get("repositories")?.as_object()?;
            let mut failures: Vec<String> = Vec::new();
            for (provider, record) in repos {
                let Some(rec) = record.as_object() else {
                    failures.push(format!(
                        "repository {provider} must be an object with url, commit, and provenance"
                    ));
                    continue;
                };
                let url = optional_str(rec, "url")?.unwrap_or("");
                let commit = optional_str(rec, "commit")?.unwrap_or("");
                let provenance = optional_str(rec, "provenance")?.unwrap_or("");
                let verified_at = optional_str(rec, "verified_at")?.unwrap_or("");
                if !url.starts_with("https://") {
                    failures.push(format!("repository {provider} needs an https url"));
                }
                if !matches!(provenance, "content_verified" | "unpinned") {
                    failures.push(format!(
                        "repository {provider} provenance must be content_verified or unpinned"
                    ));
                } else if provenance == "unpinned" && commit != UNPINNED_COMMIT {
                    failures.push(format!(
                        "repository {provider} is unpinned and must record commit {UNPINNED_COMMIT}"
                    ));
                } else if provenance == "content_verified" && !is_lower_hex(commit, 40) {
                    failures.push(format!(
                        "repository {provider} must pin a full 40-character commit sha"
                    ));
                }
                if verified_at.trim().is_empty() {
                    failures.push(format!("repository {provider} needs a verified_at date"));
                }
            }
            let valid = failures.is_empty();
            Some(json!({"valid": valid, "failures": failures}))
        }
        "source_diff" => {
            let expected_obj = obj.get("expected")?.as_object()?;
            let actual_obj = obj.get("actual")?.as_object()?;
            let mut expected: BTreeMap<&str, &str> = BTreeMap::new();
            for (k, v) in expected_obj {
                expected.insert(k.as_str(), v.as_str()?);
            }
            let mut actual: BTreeMap<&str, &str> = BTreeMap::new();
            for (k, v) in actual_obj {
                actual.insert(k.as_str(), v.as_str()?);
            }
            let mut missing: Vec<&str> = Vec::new();
            let mut changed: Vec<&str> = Vec::new();
            for (&path, &exp_sha) in &expected {
                match actual.get(path) {
                    None => missing.push(path),
                    Some(&act_sha) if act_sha != exp_sha => changed.push(path),
                    _ => {}
                }
            }
            let unexpected: Vec<&str> = actual
                .keys()
                .copied()
                .filter(|path| !expected.contains_key(path))
                .collect();
            let mut failures = Vec::with_capacity(missing.len() + unexpected.len() + changed.len());
            for path in &missing {
                failures.push(format!("missing source skill: {path}"));
            }
            for path in &unexpected {
                failures.push(format!("unexpected source skill: {path}"));
            }
            for path in &changed {
                failures.push(format!("source skill hash changed: {path}"));
            }
            let valid = failures.is_empty();
            Some(json!({
                "valid": valid,
                "missing": missing,
                "unexpected": unexpected,
                "changed": changed,
                "failures": failures,
            }))
        }
        _ => None,
    }
}

fn report_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "remote_outcome" => {
            let raw_obs = obj.get("observations")?.as_array()?;
            let mut parsed = Vec::with_capacity(raw_obs.len());
            for item in raw_obs {
                let rec = item.as_object()?;
                let provider = rec.get("provider")?.as_str()?;
                let is_object = rec.get("is_object")?.as_bool()?;
                let url = optional_str(rec, "url")?.unwrap_or("");
                let commit = optional_str(rec, "commit")?.unwrap_or("");
                let remote_head = optional_str(rec, "remote_head")?;
                parsed.push((provider, is_object, url, commit, remote_head));
            }
            parsed.sort_by(|a, b| a.0.cmp(b.0));
            let mut failures: Vec<String> = Vec::new();
            let mut stdout_lines: Vec<String> = Vec::new();
            for (provider, is_object, url, commit, remote_head) in parsed {
                if !is_object {
                    failures.push(format!(
                        "remote check skipped: {provider} has no repository record"
                    ));
                    continue;
                }
                if commit == UNPINNED_COMMIT {
                    failures.push(format!(
                        "remote check cannot prove {provider}: no pinned commit, so a drifted upstream is indistinguishable from a locally edited snapshot"
                    ));
                    continue;
                }
                match remote_head {
                    None => {
                        failures.push(format!("remote check could not reach {provider} at {url}"))
                    }
                    Some(head) if head == commit => stdout_lines.push(format!(
                        "CURRENT: {provider} remote HEAD still matches the pinned commit"
                    )),
                    Some(head) => stdout_lines.push(format!(
                        "MOVED: {provider} remote HEAD is {head}; the snapshot stays proven at {commit}"
                    )),
                }
            }
            Some(json!({"failures": failures, "stdout_lines": stdout_lines}))
        }
        "final_report" => {
            let raw_failures = obj.get("failures")?.as_array()?;
            let mut failures = Vec::with_capacity(raw_failures.len());
            for item in raw_failures {
                failures.push(item.as_str()?);
            }
            let total_skills = obj.get("total_skills")?.as_u64()?;
            let installable_skills = obj.get("installable_skills")?.as_u64()?;
            if installable_skills > total_skills {
                return None;
            }
            if !failures.is_empty() {
                let stdout_lines: Vec<String> =
                    failures.iter().map(|f| format!("FAIL: {f}")).collect();
                return Some(json!({
                    "status": "fail",
                    "exit_code": 1,
                    "stdout_lines": stdout_lines,
                }));
            }
            let nested = total_skills - installable_skills;
            Some(json!({
                "status": "ok",
                "exit_code": 0,
                "stdout_lines": [format!(
                    "OK: React/RN external skill manifest covers {total_skills} SKILL.md files ({installable_skills} installable, {nested} nested)"
                )],
            }))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "react_rn_manifest_policy_tests.rs"]
mod tests;
