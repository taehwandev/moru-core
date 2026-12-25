//! owner: MutationCheckPolicy; allowed imports: serde_json, std::collections::HashSet, and child mutation_check_cli_policy;
//! forbidden imports: filesystem, subprocesses, environment, or clocks;
//! callers/tests: scripts/mutation-check.py, mutation_check_policy_tests.rs, test_mutation_check_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_mutation_check tests.test_mutation_check_policy_native.

use serde_json::{json, Value};
use std::collections::HashSet;

#[path = "mutation_check_cli_policy.rs"]
mod cli;

pub(super) struct MutationCheckPolicy;

impl MutationCheckPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "mutation-check-cli-parse" => cli::MutationCheckCliPolicy::parse(payload),
            "mutation-check-validate-spec" => validate_spec(payload),
            "mutation-check-plan-apply" => plan_apply(payload),
            "mutation-check-classify-report" => classify_report(payload),
            _ => None,
        }
    }
}

fn is_safe_target(file: &str, root: &str) -> bool {
    if file.is_empty() || file.bytes().any(|b| b == 0 || b.is_ascii_control()) {
        return false;
    }
    let rel = if file.starts_with('/') {
        let prefix = root.trim_end_matches('/');
        if prefix.is_empty() {
            file.strip_prefix('/').unwrap_or("")
        } else if let Some(rest) = file.strip_prefix(prefix).and_then(|s| s.strip_prefix('/')) {
            rest
        } else {
            return false;
        }
    } else {
        file
    };
    if rel.is_empty() {
        return false;
    }
    let mut has_normal = false;
    for part in rel.split('/') {
        if matches!(part, "" | "..") {
            return false;
        }
        if part != "." {
            has_normal = true;
        }
    }
    has_normal
}

fn validate_spec(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "schema" => {
            let spec = obj.get("spec")?;
            let Some(list) = spec.as_array() else {
                return Some(json!({
                    "valid": false,
                    "error": "spec must be a list of mutants",
                    "mutant_count": 0,
                }));
            };
            for (index, item) in list.iter().enumerate() {
                let Some(row) = item.as_object() else {
                    return Some(json!({
                        "valid": false,
                        "error": format!("mutant {index} is not an object"),
                        "mutant_count": 0,
                    }));
                };
                for field in ["label", "file", "old", "new"] {
                    let ok = row
                        .get(field)
                        .and_then(Value::as_str)
                        .is_some_and(|s| !s.is_empty());
                    if !ok {
                        return Some(json!({
                            "valid": false,
                            "error": format!("mutant {index} is missing {field}"),
                            "mutant_count": 0,
                        }));
                    }
                }
            }
            Some(json!({"valid": true, "error": Value::Null, "mutant_count": list.len()}))
        }
        "target_safety" => {
            let root = obj.get("root")?.as_str()?;
            let mutants = obj.get("mutants")?.as_array()?;
            let mut unsafe_paths = Vec::new();
            let mut noop_indices = Vec::new();
            let mut duplicate_labels = Vec::new();
            let mut seen_labels: HashSet<&str> = HashSet::new();
            let mut recorded_dups: HashSet<&str> = HashSet::new();
            for (index, item) in mutants.iter().enumerate() {
                let row = item.as_object()?;
                let label = row.get("label")?.as_str()?;
                let file = row.get("file")?.as_str()?;
                let old = row.get("old")?.as_str()?;
                let new = row.get("new")?.as_str()?;
                if !is_safe_target(file, root) {
                    unsafe_paths.push(file.to_string());
                }
                if old == new {
                    noop_indices.push(index);
                }
                if !seen_labels.insert(label) && recorded_dups.insert(label) {
                    duplicate_labels.push(label.to_string());
                }
            }
            Some(json!({
                "valid": unsafe_paths.is_empty(),
                "unsafe_paths": unsafe_paths,
                "noop_indices": noop_indices,
                "duplicate_labels": duplicate_labels,
            }))
        }
        _ => None,
    }
}

fn plan_apply(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let source = obj.get("source")?.as_str()?;
    let old = obj.get("old")?.as_str()?;
    let new = obj.get("new")?.as_str()?;
    if old.is_empty() {
        return Some(json!({
            "applied": false, "match_count": 0, "reason": "empty_old", "mutated": Value::Null,
        }));
    }
    let normalized = source.replace("\r\n", "\n").replace('\r', "\n");
    let count = normalized.matches(old).count();
    if count == 1 {
        let mutated = normalized.replacen(old, new, 1);
        Some(json!({
            "applied": true, "match_count": 1, "reason": Value::Null, "mutated": mutated,
        }))
    } else if count == 0 {
        Some(json!({
            "applied": false, "match_count": 0, "reason": "not_found", "mutated": Value::Null,
        }))
    } else {
        Some(json!({
            "applied": false, "match_count": count, "reason": "ambiguous_multiple", "mutated": Value::Null,
        }))
    }
}

fn classify_report(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let cmd = obj
        .get("display_command")?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<&str>>>()?;
    let results = obj.get("results")?.as_array()?;
    let mut verdicts = Vec::with_capacity(results.len());
    let mut lines = Vec::with_capacity(results.len() + 3);
    lines.push(format!("check: {}", cmd.join(" ")));
    let (mut killed, mut survived, mut unapplied) = (0usize, 0usize, 0usize);
    for item in results {
        let row = item.as_object()?;
        let label = row.get("label")?.as_str()?;
        let applied = row.get("applied")?.as_bool()?;
        let verdict = if !applied {
            unapplied += 1;
            "NOT APPLIED"
        } else {
            let rc = row.get("returncode")?.as_i64()?;
            if rc != 0 {
                killed += 1;
                "KILLED"
            } else {
                survived += 1;
                "SURVIVED"
            }
        };
        verdicts.push(verdict);
        lines.push(format!("{verdict:>11}  {label}"));
    }
    lines.push(format!("{killed}/{} killed", results.len()));
    if unapplied > 0 {
        lines.push(format!(
            "{unapplied} mutant(s) never applied: the `old` text was not found exactly once"
        ));
    }
    let exit_code = if survived > 0 || unapplied > 0 { 1 } else { 0 };
    Some(json!({
        "exit_code": exit_code,
        "killed": killed,
        "survived": survived,
        "unapplied": unapplied,
        "total": results.len(),
        "verdicts": verdicts,
        "lines": lines,
    }))
}

#[cfg(test)]
#[path = "mutation_check_policy_tests.rs"]
mod tests;
