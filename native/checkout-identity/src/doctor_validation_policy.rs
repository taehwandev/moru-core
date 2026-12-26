//! owner: DoctorValidationPolicy; allowed imports: serde_json, sha2, std::collections, std::fmt::Write;
//! forbidden imports: filesystem, process, environment, clocks, or state writers;
//! callers/tests: native/checkout-identity/src/completion_process.rs, scripts/agent_doctor.py, scripts/support/project_type_detection.py, scripts/agent_repository_key.py, doctor_validation_policy_tests.rs, tests/test_agent_doctor_phase2_native.py;
//! verification: rustfmt --check and focused Python unittest suites.

use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::HashSet;
use std::fmt::Write as _;

const MANAGED_BEGIN: &str = "<!-- BEGIN MANAGED MORU CORE ROUTING -->";
const MANAGED_END: &str = "<!-- END MANAGED MORU CORE ROUTING -->";
const MARKER_KEYS: &[&str] = &[
    "swift",
    "gradle",
    "rust",
    "go",
    "python_packaged",
    "python_scripts",
];
const MAX_GROUPS: usize = 4096;
const MAX_SCRIPT_NAMES: usize = 4096;
const MAX_SCRIPT_BYTES: usize = 256 * 1024;

pub(super) struct DoctorValidationPolicy;

impl DoctorValidationPolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            "check_agents_routing_block" => check_agents_routing_block(obj),
            "validate_preview_batch" => validate_preview_batch(obj),
            "resolve_markers" => resolve_markers(obj),
            "repo_identity_key" => repo_identity_key(obj),
            _ => None,
        }
    }
}

fn opt_str<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(s)) => Some(Some(s.as_str())),
        _ => None,
    }
}

fn valid_markers(value: &Value) -> bool {
    let Some(map) = value.as_object() else {
        return false;
    };
    map.len() == MARKER_KEYS.len()
        && MARKER_KEYS
            .iter()
            .all(|k| map.get(*k).is_some_and(Value::is_boolean))
}

fn valid_preview_scripts(value: &Value) -> bool {
    let Some(groups) = value.as_array() else {
        return false;
    };
    if groups.len() > MAX_GROUPS {
        return false;
    }
    let mut total_names = 0usize;
    let mut total_bytes = 0usize;
    for group_val in groups {
        let Some(group) = group_val.as_array() else {
            return false;
        };
        if total_names.saturating_add(group.len()) > MAX_SCRIPT_NAMES {
            return false;
        }
        total_names += group.len();
        let mut seen = HashSet::with_capacity(group.len());
        for item in group {
            let Some(name) = item.as_str() else {
                return false;
            };
            if !seen.insert(name) {
                return false;
            }
            total_bytes = total_bytes.saturating_add(name.len());
            if total_bytes > MAX_SCRIPT_BYTES {
                return false;
            }
        }
    }
    true
}

fn check_agents_routing_block(obj: &Map<String, Value>) -> Option<Value> {
    let present = obj.get("agents_md_present")?.as_bool()?;
    let content = opt_str(obj, "content")?;
    let managed = present
        && content.is_some_and(|text| text.contains(MANAGED_BEGIN) && text.contains(MANAGED_END));
    Some(json!({
        "agents_md_present": present,
        "managed_routing_block": managed,
    }))
}

fn validate_preview_batch(obj: &Map<String, Value>) -> Option<Value> {
    let projects: Vec<&str> = obj
        .get("projects")?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<_>>>()?;
    let include_scripts = obj.get("include_scripts")?.as_bool()?;
    let reply = obj.get("reply")?;

    let unique_count: HashSet<&str> = projects.iter().copied().collect();
    let eligible = (2..=32).contains(&projects.len()) && unique_count.len() == projects.len();
    if !eligible {
        return Some(json!({
            "eligible": false,
            "valid": false,
            "valid_scripts_flags": [],
        }));
    }
    let Some(reply_map) = reply.as_object() else {
        return Some(json!({"eligible": true, "valid": false, "valid_scripts_flags": []}));
    };
    if reply_map.len() != 1 {
        return Some(json!({"eligible": true, "valid": false, "valid_scripts_flags": []}));
    }
    let Some(rows) = reply_map.get("rows").and_then(Value::as_array) else {
        return Some(json!({"eligible": true, "valid": false, "valid_scripts_flags": []}));
    };
    if rows.len() != projects.len() {
        return Some(json!({"eligible": true, "valid": false, "valid_scripts_flags": []}));
    }
    let mut flags = Vec::with_capacity(rows.len());
    for (&expected_path, row_val) in projects.iter().zip(rows.iter()) {
        let Some(row) = row_val.as_object() else {
            return Some(json!({"eligible": true, "valid": false, "valid_scripts_flags": []}));
        };
        let keys_ok = match row.len() {
            2 => row.contains_key("project") && row.contains_key("markers"),
            3 => {
                row.contains_key("project")
                    && row.contains_key("markers")
                    && row.contains_key("scripts")
            }
            _ => false,
        };
        if !keys_ok
            || row.get("project").and_then(Value::as_str) != Some(expected_path)
            || !row.get("markers").is_some_and(valid_markers)
        {
            return Some(json!({"eligible": true, "valid": false, "valid_scripts_flags": []}));
        }
        let scripts_ok = include_scripts && row.get("scripts").is_some_and(valid_preview_scripts);
        flags.push(scripts_ok);
    }
    Some(json!({
        "eligible": true,
        "valid": true,
        "valid_scripts_flags": flags,
    }))
}

fn resolve_markers(obj: &Map<String, Value>) -> Option<Value> {
    let partial = obj.get("partial_markers")?.as_object()?;
    let detected = obj.get("detected_markers")?.as_object()?;
    let bool_or = |key: &str| -> Option<bool> {
        if let Some(v) = partial.get(key) {
            return v.as_bool();
        }
        detected.get(key)?.as_bool()
    };
    let packaged = bool_or("python_packaged")?;
    let py_scripts = if let Some(v) = partial.get("python_scripts") {
        v.as_bool()?
    } else if packaged {
        false
    } else {
        detected.get("python_scripts")?.as_bool()?
    };
    Some(json!({
        "markers": {
            "swift": bool_or("swift")?,
            "gradle": bool_or("gradle")?,
            "rust": bool_or("rust")?,
            "go": bool_or("go")?,
            "python_packaged": packaged,
            "python_scripts": py_scripts,
        },
    }))
}

fn sha256_prefix24(text: &str) -> String {
    let digest = Sha256::digest(text.as_bytes());
    let mut out = String::with_capacity(24);
    for byte in &digest[..12] {
        let _ = write!(out, "{byte:02x}");
    }
    out
}

fn repo_identity_key(obj: &Map<String, Value>) -> Option<Value> {
    match obj.get("submode")?.as_str()? {
        "fast_git_eligibility" => {
            let git_available = obj.get("git_available")?.as_bool()?;
            let has_override = obj.get("has_git_env_override")?.as_bool()?;
            let patched = obj.get("subprocess_patched")?.as_bool()?;
            Some(json!({
                "use_fast_path": git_available && !has_override && !patched,
            }))
        }
        "parse_gitfile" => {
            let trimmed = obj.get("first_line")?.as_str()?.trim();
            if let Some(rest) = trimmed.strip_prefix("gitdir:") {
                let raw = rest.trim();
                if !raw.is_empty() {
                    return Some(json!({"valid": true, "raw_gitdir": raw}));
                }
            }
            Some(json!({"valid": false, "raw_gitdir": Value::Null}))
        }
        "key_from_identity" => {
            let resolved_project = obj.get("resolved_project")?.as_str()?;
            let fast_common = opt_str(obj, "fast_common_dir")?;
            let git_rc = match obj.get("git_returncode") {
                None | Some(Value::Null) => None,
                Some(v) => Some(v.as_i64()?),
            };
            let git_stdout = opt_str(obj, "git_stdout")?;
            let identity = if let Some(fast) = fast_common {
                fast.to_string()
            } else if git_rc == Some(0) {
                git_stdout.unwrap_or("").trim().to_string()
            } else {
                resolved_project.to_string()
            };
            let key = sha256_prefix24(&identity);
            Some(json!({
                "identity": identity,
                "repository_key": key,
            }))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "doctor_validation_policy_tests.rs"]
mod tests;
