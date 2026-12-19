//! owner: review hook status-line path extraction, clean-scope priority, base-drift intersection, and gate diagnostics scoping.
//! allowed imports: serde_json, std::collections::BTreeSet.
//! forbidden imports: filesystem, subprocesses, writes, network, and gate ledger mutation.
//! callers/tests: review_hook_policy.rs and scripts/agent_review_hook.py.
//! verification: exact status path stripping, clean-scope priority order, base-drift intersection, and gate filtering.

use serde_json::{json, Map, Value};
use std::collections::BTreeSet;

const MAX_LINES: usize = 4096;
const MAX_TEXT_BYTES: usize = 256 * 1024;

pub(super) struct HookScopePolicy;

impl HookScopePolicy {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let map = payload.as_object()?;
        match map.get("mode")?.as_str()? {
            "status-paths" => status_paths(map),
            "clean-scope" => clean_scope(map),
            "base-drift" => eval_base_drift(map),
            "prerequisites" => prerequisites(map),
            "gate-diagnostics" => eval_gate_diagnostics(map),
            _ => None,
        }
    }
}

fn status_paths(map: &Map<String, Value>) -> Option<Value> {
    if map.len() != 2 {
        return None;
    }
    let lines = map.get("lines")?.as_array()?;
    if lines.len() > MAX_LINES {
        return None;
    }
    let mut paths = Vec::with_capacity(lines.len());
    for item in lines {
        let line = item.as_str()?;
        let mut text = if line.len() >= 4 && line.as_bytes().get(2) == Some(&b' ') && line.is_char_boundary(3) {
            line[3..].trim()
        } else {
            line.trim()
        };
        if let Some((_, dest)) = text.split_once(" -> ") {
            text = dest.trim();
        }
        if text.len() >= 2 && text.starts_with('"') && text.ends_with('"') {
            text = &text[1..text.len() - 1];
        }
        paths.push(text);
    }
    Some(json!({"paths": paths}))
}

fn clean_scope(map: &Map<String, Value>) -> Option<Value> {
    if map.len() != 6 {
        return None;
    }
    let rules: [(&str, &str, &str); 5] = [
        ("local_config_scope", "local_config_scope", "explicit Git-ignored local agent configuration is bound by current file hashes"),
        ("clean_integration_scope", "integration_only_scope", "the range only merged another line, so it authored no change to review"),
        ("clean_repo_hygiene_scope", "repo_hygiene_clean_scope", "destructive branch/worktree cleanup was reviewed from a clean checkout"),
        ("clean_restored_scope", "clean_restoration_scope", "explicit preflight-dirty paths were restored to committed bytes"),
        ("clean_task_setup_scope", "task_setup_clean_scope", "task setup inspected its explicit workflow policy on a clean protected checkout"),
    ];
    for (flag, key, reason) in rules {
        if map.get(flag)?.as_bool()? {
            return Some(json!({"key": key, "reason": reason}));
        }
    }
    Some(json!({
        "key": "read_only_clean_scope",
        "reason": "read-only run inspected explicit existing pathspecs on a clean checkout",
    }))
}

fn eval_base_drift(map: &Map<String, Value>) -> Option<Value> {
    if map.len() != 5 {
        return None;
    }
    let base_ref = map.get("base_ref")?.as_str()?;
    let behind = map.get("behind")?.as_u64()?;
    let moved_stdout = map.get("moved_stdout")?.as_str()?;
    let changed_arr = map.get("changed_paths")?.as_array()?;
    if moved_stdout.len() > MAX_TEXT_BYTES || changed_arr.len() > MAX_LINES {
        return None;
    }
    let moved_paths: BTreeSet<&str> = if moved_stdout.contains('\0') {
        moved_stdout.split('\0').filter(|s| !s.is_empty()).collect()
    } else {
        moved_stdout.lines().map(str::trim).filter(|s| !s.is_empty()).collect()
    };
    let mut drifted: Vec<&str> = changed_arr
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<_>>>()?
        .into_iter()
        .filter(|p| moved_paths.contains(p))
        .collect();
    drifted.sort_unstable();
    drifted.dedup();
    let failure = if drifted.is_empty() {
        Value::Null
    } else {
        let mut listed = drifted.iter().take(5).copied().collect::<Vec<_>>().join("; ");
        if drifted.len() > 5 {
            listed.push_str(&format!("; ... (+{} more)", drifted.len() - 5));
        }
        Value::String(format!(
            "this checkout is {behind} commits behind {base_ref} and the change \
             rewrites paths that already moved on {base_ref}: {listed}. Stop before review. \
             Integrate the current base according to repository policy and user authority, \
             resolve the overlapping paths, rerun the affected verification, and invoke \
             review again from a checkout that is no longer behind that base. \
             Boundary-plan evidence cannot waive this stale-base overlap."
        ))
    };
    Some(json!({"drifted_paths": drifted, "failure": failure}))
}

fn eval_gate_diagnostics(map: &Map<String, Value>) -> Option<Value> {
    if map.len() != 3 {
        return None;
    }
    let diagnostics = map.get("diagnostics")?.as_object()?;
    let gates: BTreeSet<&str> = map.get("gates")?.as_array()?.iter().map(Value::as_str).collect::<Option<_>>()?;
    let mut scoped = diagnostics.clone();
    for field in ["invalid_statuses", "failed_gates", "missing_fields"] {
        if let Some(Value::Object(values)) = diagnostics.get(field) {
            let mut filtered = Map::new();
            for (k, v) in values {
                if gates.contains(k.as_str()) {
                    filtered.insert(k.clone(), v.clone());
                }
            }
            scoped.insert(field.to_string(), Value::Object(filtered));
        }
    }
    Some(json!({"diagnostics": Value::Object(scoped)}))
}

fn prerequisites(map: &Map<String, Value>) -> Option<Value> {
    if map.len() != 4 {
        return None;
    }
    let gates = map.get("gates")?.as_array()?;
    let present = map.get("present")?.as_array()?;
    if gates.len() != present.len() || gates.len() > MAX_LINES {
        return None;
    }
    let mut allowed = BTreeSet::new();
    let mut missing = Vec::new();
    for (gate, flag) in gates.iter().zip(present) {
        allowed.insert(gate.as_str()?);
        if !flag.as_bool()? {
            missing.push(gate);
        }
    }
    let groups = map.get("groups")?.as_array()?;
    if groups.len() != 3 {
        return None;
    }
    let mut selected = Vec::new();
    for group in groups {
        let mut indices = Vec::new();
        for (index, name) in group.as_array()?.iter().enumerate() {
            if allowed.contains(name.as_str()?) {
                indices.push(index);
            }
        }
        selected.push(indices);
    }
    Some(json!({"missing": missing, "selected": selected}))
}
