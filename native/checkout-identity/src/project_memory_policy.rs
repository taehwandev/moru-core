//! owner: project-memory analysis snapshot selection, retire transition policy, CLI command/mode guards, and consolidation upkeep notice + POSIX shell quoting.
//! allowed imports: serde_json only.
//! forbidden imports: filesystem, process execution, environment reads, credentials, clocks, and writes.
//! callers/tests: completion_process, agent_project_memory, agent_project_memory_consolidate, project_memory_policy_tests, and test_agent_project_memory_policy_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use serde_json::{json, Value};

const SUMMARY_KEYS: &[&str] = &[
    "expired",
    "expiring",
    "duplicates",
    "shared_source",
    "unfinished",
];

pub(super) struct ProjectMemoryPolicy;

impl ProjectMemoryPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "memory-analysis-freshness" => Self::analysis_freshness(payload),
            "memory-retire-policy" => Self::retire_policy(payload),
            "memory-cli-guard" => Self::cli_guard(payload),
            "memory-summary-notice" => Self::summary_notice(payload),
            _ => None,
        }
    }

    // Snapshot identity is necessary but never substitutes for source verification.
    fn analysis_freshness(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 2)?;
        let current = obj.get("current")?.as_str()?;
        let snapshots = obj.get("snapshots")?.as_array()?;
        if !is_snapshot(current) || snapshots.len() > 512 {
            return None;
        }
        let mut positions = Vec::new();
        for (index, snapshot) in snapshots.iter().enumerate() {
            let digest = snapshot.as_str()?;
            if !is_snapshot(digest) {
                return None;
            }
            if digest == current {
                positions.push(index);
            }
        }
        Some(json!({"positions": positions}))
    }

    fn retire_policy(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 4)?;
        let record_id = obj.get("record_id")?.as_str()?;
        let status = obj.get("status")?.as_str()?;
        let replaced_by = obj.get("replaced_by")?.as_str()?;
        let retired_at = obj.get("retired_at")?.as_str()?;
        if !is_hex_id(record_id)
            || !matches!(status, "active" | "pending" | "approved" | "retired")
            || retired_at.trim().is_empty()
        {
            return None;
        }
        if !replaced_by.is_empty() && (!is_hex_id(replaced_by) || replaced_by == record_id) {
            return None;
        }
        if status == "retired" {
            return Some(json!({
                "already_retired": true,
                "write_needed": false,
                "next_status": "retired",
                "set_retired_at": Value::Null,
                "set_replaced_by": Value::Null,
            }));
        }
        let next_replaced_by = if replaced_by.is_empty() {
            Value::Null
        } else {
            json!(replaced_by)
        };
        Some(json!({
            "already_retired": false,
            "write_needed": true,
            "next_status": "retired",
            "set_retired_at": retired_at,
            "set_replaced_by": next_replaced_by,
        }))
    }

    fn cli_guard(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("command")?.as_str()? {
            "retire" if obj.len() == 2 => {
                let record_id = obj.get("record_id")?.as_str()?;
                if !is_hex_id(record_id) {
                    return Some(json!({
                        "valid": false,
                        "mode": "retire",
                        "mutating": true,
                        "error": "invalid memory id",
                    }));
                }
                Some(json!({
                    "valid": true,
                    "mode": "retire",
                    "mutating": true,
                    "error": Value::Null,
                }))
            }
            "recall" if obj.len() == 6 => {
                let has_q = obj.get("has_analysis_question")?.as_bool()?;
                let has_c = obj.get("has_analysis_context")?.as_bool()?;
                let has_req = obj.get("has_request")?.as_bool()?;
                let has_sum = obj.get("has_target_summary")?.as_bool()?;
                let has_paths = obj.get("has_target_paths")?.as_bool()?;
                let analysis = has_q || has_c;
                if analysis && (has_req || has_sum || has_paths) {
                    return Some(json!({
                        "valid": false,
                        "mode": "analysis",
                        "mutating": false,
                        "error": "analysis lookup cannot be mixed with lexical recall options",
                    }));
                }
                Some(json!({
                    "valid": true,
                    "mode": if analysis { "analysis" } else { "lexical" },
                    "mutating": false,
                    "error": Value::Null,
                }))
            }
            "consolidate" if obj.len() == 2 => {
                let within_days = obj.get("within_days")?.as_i64()?;
                if within_days < 0 {
                    return Some(json!({
                        "valid": false,
                        "mode": "consolidate",
                        "mutating": false,
                        "error": "--within-days must not be negative",
                    }));
                }
                Some(json!({
                    "valid": true,
                    "mode": "consolidate",
                    "mutating": false,
                    "error": Value::Null,
                }))
            }
            _ => None,
        }
    }

    fn summary_notice(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 3)?;
        let counts = obj.get("counts")?.as_object()?;
        if counts.len() != SUMMARY_KEYS.len() {
            return None;
        }
        let mut ordered: Vec<(&str, u64)> = Vec::with_capacity(SUMMARY_KEYS.len());
        let mut any_nonzero = false;
        for &key in SUMMARY_KEYS {
            let count = counts.get(key)?.as_u64()?;
            if count > 0 {
                any_nonzero = true;
            }
            ordered.push((key, count));
        }
        let project = obj.get("project")?.as_str()?;
        let launcher = obj.get("launcher")?.as_str()?;
        if !any_nonzero {
            return Some(json!({"line": "", "command": "", "has_findings": false}));
        }
        let command = [
            launcher,
            "project-memory",
            "--project",
            project,
            "consolidate",
        ]
        .into_iter()
        .map(shlex_quote)
        .collect::<Vec<_>>()
        .join(" ");
        let rendered = ordered
            .into_iter()
            .map(|(k, v)| format!("{k}={v}"))
            .collect::<Vec<_>>()
            .join(" ");
        let line = format!("Project memory upkeep: {rendered} -> {command}");
        Some(json!({"line": line, "command": command, "has_findings": true}))
    }
}

fn is_snapshot(value: &str) -> bool {
    value.len() == 64 && lowercase_hex(value)
}

fn is_hex_id(value: &str) -> bool {
    value.len() == 16 && lowercase_hex(value)
}

fn lowercase_hex(value: &str) -> bool {
    value
        .bytes()
        .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn shlex_quote(token: &str) -> String {
    if token.is_empty() {
        return "''".to_owned();
    }
    let safe = token.bytes().all(|b| {
        b.is_ascii_alphanumeric()
            || matches!(
                b,
                b'_' | b'@' | b'%' | b'+' | b'=' | b':' | b',' | b'.' | b'/' | b'-'
            )
    });
    if safe {
        token.to_owned()
    } else {
        format!("'{}'", token.replace('\'', "'\"'\"'"))
    }
}

#[cfg(test)]
#[path = "project_memory_policy_tests.rs"]
mod tests;
