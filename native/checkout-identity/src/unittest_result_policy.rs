//! owner: UnittestResultPolicy; allowed imports: serde_json and child unittest_result_verdict_policy;
//! forbidden imports: filesystem, process, environment, clocks, test execution or state writers;
//! callers/tests: scripts/agent_unittest_result.py, unittest_result_policy_tests.rs, test_agent_unittest_result_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_verification_hook tests.test_agent_unittest_selection tests.test_agent_unittest_result_policy_native.

use serde_json::{json, Value};
use std::collections::HashSet;

#[path = "unittest_result_verdict_policy.rs"]
mod verdict;

const SELECTOR_PREFIX: &str = "@selectors:";

pub(super) struct UnittestResultPolicy;

impl UnittestResultPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "unittest-result-cli-validate" => validate_cli(payload),
            "unittest-result-sys-path-filter" => filter_sys_path_or_plan(payload),
            "unittest-result-verdict" => verdict::UnittestResultVerdictPolicy::verdict(payload),
            "unittest-result-bound-report" => {
                verdict::UnittestResultVerdictPolicy::bound_report(payload)
            }
            _ => None,
        }
    }
}

fn cli_invalid(mode: &str, error: &str) -> Value {
    json!({
        "mode": mode, "valid": false, "exec_program": Value::Null,
        "project": Value::Null, "directory": Value::Null,
        "pattern": Value::Null, "receipt": Value::Null,
        "selection_mode": Value::Null, "selected_names": [],
        "error": error,
    })
}

fn validate_cli(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let argv = obj
        .get("argv")?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<&str>>>()?;
    let admission_env = match obj.get("admission_env") {
        None | Some(Value::Null) => None,
        Some(Value::String(s)) => Some(s.as_str()),
        _ => return None,
    };

    if admission_env == Some("1") {
        if argv.is_empty() || argv[0].is_empty() {
            return Some(cli_invalid("admission", "missing_exec_command"));
        }
        return Some(json!({
            "mode": "admission", "valid": true, "exec_program": argv[0],
            "project": Value::Null, "directory": Value::Null,
            "pattern": Value::Null, "receipt": Value::Null,
            "selection_mode": Value::Null, "selected_names": [],
            "error": Value::Null,
        }));
    }

    if argv.len() < 4 {
        return Some(cli_invalid("runner", "missing_runner_arguments"));
    }
    let (project, directory, pattern, receipt) = (argv[0], argv[1], argv[2], argv[3]);
    if project.is_empty() || directory.is_empty() || pattern.is_empty() || receipt.is_empty() {
        return Some(cli_invalid("runner", "empty_runner_argument"));
    }

    let (selection_mode, selected_names) =
        if let Some(raw_json) = pattern.strip_prefix(SELECTOR_PREFIX) {
            let Ok(Value::Array(items)) = serde_json::from_str::<Value>(raw_json) else {
                return Some(cli_invalid("runner", "invalid_selectors_json"));
            };
            if items.is_empty() || items.len() > 64 {
                return Some(cli_invalid("runner", "invalid_selector_count"));
            }
            let mut names = Vec::with_capacity(items.len());
            for item in items {
                let Some(name) = item.as_str() else {
                    return Some(cli_invalid("runner", "invalid_selector_entry"));
                };
                if name.is_empty() || name.chars().count() > 240 {
                    return Some(cli_invalid("runner", "invalid_selector_entry"));
                }
                names.push(name.to_string());
            }
            ("selectors", names)
        } else {
            ("discover", Vec::new())
        };

    Some(json!({
        "mode": "runner", "valid": true, "exec_program": Value::Null,
        "project": project, "directory": directory,
        "pattern": pattern, "receipt": receipt,
        "selection_mode": selection_mode, "selected_names": selected_names,
        "error": Value::Null,
    }))
}

fn filter_sys_path_or_plan(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "sys_path" => {
            let directory = obj.get("directory")?.as_str()?;
            let project = obj.get("project")?.as_str()?;
            let own: HashSet<&str> = obj
                .get("own_dirs")?
                .as_array()?
                .iter()
                .map(Value::as_str)
                .collect::<Option<HashSet<&str>>>()?;
            let entries = obj.get("entries")?.as_array()?;
            let mut result = vec![directory.to_string(), project.to_string()];
            let mut dropped = 0usize;
            for item in entries {
                let row = item.as_object()?;
                let raw = row.get("raw")?.as_str()?;
                let resolved = row.get("resolved")?.as_str()?;
                if own.contains(resolved) {
                    dropped += 1;
                } else {
                    result.push(raw.to_string());
                }
            }
            Some(json!({"sys_path": result, "dropped_count": dropped}))
        }
        "request_plan" => {
            let event_count = obj.get("event_count")?.as_u64()?;
            let max_events = obj.get("max_events")?.as_u64()?;
            let raw_wire_bytes = obj.get("raw_wire_bytes")?.as_u64()?;
            let max_bytes = obj.get("max_bytes")?.as_u64()?;
            let selectors = obj.get("selectors")?.as_array()?;
            if event_count > max_events {
                return Some(json!({"decision": "decline", "reason": "excess_events"}));
            }
            if selectors.len() > 64 {
                return Some(json!({"decision": "decline", "reason": "excess_selectors"}));
            }
            for item in selectors {
                let Some(name) = item.as_str() else {
                    return Some(json!({"decision": "decline", "reason": "invalid_selector"}));
                };
                if name.chars().count() > 240 {
                    return Some(json!({"decision": "decline", "reason": "selector_too_long"}));
                }
            }
            if raw_wire_bytes <= max_bytes {
                Some(json!({"decision": "direct", "reason": Value::Null}))
            } else {
                Some(json!({"decision": "prefix_compress", "reason": "wire_exceeds_max_bytes"}))
            }
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "unittest_result_policy_tests.rs"]
mod tests;
