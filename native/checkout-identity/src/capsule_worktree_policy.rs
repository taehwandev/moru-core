//! owner: CapsuleWorktreePolicy; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment, clocks, or Git execution;
//! callers/tests: native/checkout-identity/src/completion_process.rs, scripts/agent_worktree_fingerprint.py, capsule_worktree_policy_tests.rs, tests/test_agent_execution_capsule_phase2_native.py;
//! verification: rustfmt --check and focused Python unittest suites.

use serde_json::{json, Map, Value};

pub(super) struct CapsuleWorktreePolicy;

impl CapsuleWorktreePolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            "parse_porcelain_v2" => parse_porcelain_v2(obj),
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

fn status_path(record: &str) -> (&str, Option<&str>, bool) {
    let kind = record.get(..1).unwrap_or("");
    match kind {
        "?" => (kind, Some(record.get(2..).unwrap_or("")), false),
        "1" => {
            let parts: Vec<&str> = record.splitn(9, ' ').collect();
            (kind, (parts.len() == 9).then(|| parts[8]), false)
        }
        "2" => {
            let parts: Vec<&str> = record.splitn(10, ' ').collect();
            (kind, (parts.len() == 10).then(|| parts[9]), true)
        }
        "u" => {
            let parts: Vec<&str> = record.splitn(11, ' ').collect();
            (kind, (parts.len() == 11).then(|| parts[10]), false)
        }
        _ => (kind, None, false),
    }
}

fn status_xy(record: &str) -> &str {
    match record.get(..1).unwrap_or("") {
        "1" | "2" | "u" => {
            let parts: Vec<&str> = record.splitn(3, ' ').collect();
            if parts.len() >= 2 {
                parts[1]
            } else {
                ""
            }
        }
        _ => "",
    }
}

fn rename_removes_original(record: &str) -> bool {
    if !record.starts_with('2') {
        return false;
    }
    let parts: Vec<&str> = record.splitn(10, ' ').collect();
    parts.len() == 10 && parts[8].starts_with('R')
}

fn dirty_submodule(record: &str) -> bool {
    let parts: Vec<&str> = record.splitn(4, ' ').collect();
    parts.len() >= 3 && parts[2].starts_with('S') && parts[2] != "S..."
}

fn path_in_scope(relative: &str, scoped: &[String]) -> bool {
    if scoped.is_empty() {
        return true;
    }
    let rel_norm = relative.replace('\\', "/");
    let rel = rel_norm.trim_start_matches(|c| c == '.' || c == '/');
    for raw in scoped {
        let norm_owned = raw.replace('\\', "/");
        let norm = norm_owned
            .trim()
            .trim_start_matches(|c| c == '.' || c == '/')
            .trim_end_matches('/');
        if norm.is_empty() || norm == "." {
            return true;
        }
        if rel == norm || (rel.starts_with(norm) && rel.as_bytes().get(norm.len()) == Some(&b'/')) {
            return true;
        }
    }
    false
}

fn parse_porcelain_v2(obj: &Map<String, Value>) -> Option<Value> {
    let records = obj
        .get("records")?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<_>>>()?;
    let excluded = opt_str(obj, "excluded_path")?;
    let scoped: Vec<String> = match obj.get("paths") {
        None | Some(Value::Null) => Vec::new(),
        Some(Value::Array(items)) => items
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?
            .into_iter()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(str::to_string)
            .collect(),
        _ => return None,
    };
    let max_files = obj.get("max_files")?.as_u64()?;
    let is_unborn_head = obj.get("is_unborn_head")?.as_bool()?;

    let mut expecting_orig = false;
    let mut orig_deleted = false;
    let mut entries: Vec<Value> = Vec::new();
    let mut all_staged_initial = true;

    for (idx, record) in records.iter().enumerate() {
        if expecting_orig {
            expecting_orig = false;
            if orig_deleted {
                all_staged_initial = false;
                entries.push(json!({
                    "kind": "1",
                    "path": *record,
                    "added_like": false,
                    "partial_status": false,
                    "in_scope": path_in_scope(record, &scoped),
                    "record_index": Value::Null,
                }));
            }
            orig_deleted = false;
            continue;
        }
        let (kind, path_opt, renamed) = status_path(record);
        expecting_orig = renamed;
        orig_deleted = renamed && rename_removes_original(record);
        let Some(path) = path_opt else {
            continue;
        };
        if excluded == Some(path) {
            continue;
        }
        if matches!(kind, "1" | "2") && dirty_submodule(record) {
            return Some(json!({
                "dirty_submodule": true,
                "entries": [],
                "initial_staged_budget": false,
            }));
        }
        let xy = status_xy(record);
        if xy != "A." {
            all_staged_initial = false;
        }
        let added_like = kind == "?" || kind == "2" || xy.contains('A');
        let partial_status = xy.len() == 2 && !xy.starts_with('.') && !xy.ends_with('.');
        entries.push(json!({
            "kind": kind,
            "path": path,
            "added_like": added_like,
            "partial_status": partial_status,
            "in_scope": path_in_scope(path, &scoped),
            "record_index": idx,
        }));
    }

    let initial_staged_budget =
        (entries.len() as u64) > max_files && all_staged_initial && is_unborn_head;
    Some(json!({
        "dirty_submodule": false,
        "entries": entries,
        "initial_staged_budget": initial_staged_budget,
    }))
}

#[cfg(test)]
#[path = "capsule_worktree_policy_tests.rs"]
mod tests;
