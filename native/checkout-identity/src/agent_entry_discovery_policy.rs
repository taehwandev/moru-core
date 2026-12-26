//! owner: AgentEntryDiscoveryPolicy; allowed imports: serde_json and std::collections;
//! forbidden imports: filesystem, process, environment, clocks, or registry I/O;
//! callers/tests: native/checkout-identity/src/completion_process.rs, scripts/support/project_discovery_native.py, scripts/agent_project_discovery.py, scripts/agent_project_search.py, scripts/agent_project_types.py, agent_entry_discovery_policy_tests.rs, tests/test_agent_entry_phase2_native.py;
//! verification: rustfmt --check and focused Python unittest suites.

use serde_json::{json, Map, Value};
use std::collections::HashSet;

pub(super) struct AgentEntryDiscoveryPolicy;

impl AgentEntryDiscoveryPolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            "plan_native_discovery_args" => plan_native_discovery_args(obj),
            "validate_native_discovery_reply" => validate_native_discovery_reply(obj),
            "score_and_merge_candidate" => score_and_merge_candidate(obj),
            "plan_scan_roots" => plan_scan_roots(obj),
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

fn str_vec(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn unique_str_vec(items: impl IntoIterator<Item = String>) -> Vec<String> {
    let mut seen = HashSet::new();
    let mut out = Vec::new();
    for item in items {
        if seen.insert(item.clone()) {
            out.push(item);
        }
    }
    out
}

fn plan_native_discovery_args(obj: &Map<String, Value>) -> Option<Value> {
    let backend = opt_str(obj, "launcher_backend")?;
    let declined = opt_str(obj, "native_declined")?;
    let binary_exists = obj.get("binary_exists")?.as_bool()?;
    let request = obj.get("request")?.as_str()?;
    let cwd = obj.get("cwd")?.as_str()?;
    let max_depth = obj.get("max_depth")?.as_i64()?;
    let search_roots = str_vec(obj.get("search_roots")?)?;
    let include_defaults = obj.get("include_default_search_roots")?.as_bool()?;
    let entry_runtime = opt_str(obj, "entry_runtime")?;

    let eligible = backend != Some("python") && declined != Some("1") && binary_exists;
    if !eligible {
        return Some(json!({"eligible": false, "argv_tail": []}));
    }
    let mut tail: Vec<String> = vec![
        "project-discover".into(),
        "--native-probe".into(),
        "--registry-stdin".into(),
        "--request".into(),
        request.into(),
        "--cwd".into(),
        cwd.into(),
        "--max-depth".into(),
        max_depth.to_string(),
        "--format".into(),
        "json".into(),
    ];
    for root in search_roots {
        tail.push("--search-root".into());
        tail.push(root.into());
    }
    if include_defaults {
        tail.push("--include-default-search-roots".into());
    }
    if let Some(rt) = entry_runtime {
        tail.push("--entry-runtime".into());
        tail.push(rt.into());
    }
    Some(json!({"eligible": true, "argv_tail": tail}))
}

fn valid_candidate_obj(value: &Value) -> bool {
    let Some(map) = value.as_object() else {
        return false;
    };
    map.len() == 7
        && map.get("path").is_some_and(Value::is_string)
        && map.get("confidence").is_some_and(Value::is_i64)
        && map.get("reasons").is_some_and(|v| str_vec(v).is_some())
        && map
            .get("instruction_files")
            .is_some_and(|v| str_vec(v).is_some())
        && map.get("markers").is_some_and(|v| str_vec(v).is_some())
        && map.get("sources").is_some_and(|v| str_vec(v).is_some())
        && map.get("aliases").is_some_and(|v| str_vec(v).is_some())
}

fn validate_native_discovery_reply(obj: &Map<String, Value>) -> Option<Value> {
    let rc = obj.get("returncode")?.as_i64()?;
    let has_stderr = obj.get("has_stderr")?.as_bool()?;
    let entry_requested = obj.get("entry_runtime_requested")?.as_bool()?;
    let payload = obj.get("payload")?;

    let valid = (|| -> bool {
        if !matches!(rc, 0 | 2 | 3) || has_stderr {
            return false;
        }
        let Some(map) = payload.as_object() else {
            return false;
        };
        let status = match map.get("status").and_then(Value::as_str) {
            Some(s) => s,
            None => return false,
        };
        let expected_rc = match status {
            "selected" => Some(0),
            "ambiguous" => Some(2),
            "not_found" => Some(3),
            _ => None,
        };
        if expected_rc != Some(rc) {
            return false;
        }
        let expected_len = if entry_requested { 4 } else { 3 };
        if map.len() != expected_len
            || !map.contains_key("candidates")
            || !map.contains_key("selected_project")
        {
            return false;
        }
        if entry_requested {
            let Some(proj) = map.get("entry").and_then(Value::as_object) else {
                return false;
            };
            if proj.len() != 2 || !proj.get("moru").is_some_and(Value::is_object) {
                return false;
            }
            let launch_ok = match (status, proj.get("runtime_launch")) {
                ("selected", Some(Value::Object(_))) => true,
                ("ambiguous" | "not_found", Some(Value::Null)) => true,
                _ => false,
            };
            if !launch_ok {
                return false;
            }
        }
        let Some(cands) = map.get("candidates").and_then(Value::as_array) else {
            return false;
        };
        if !cands.iter().all(valid_candidate_obj) {
            return false;
        }
        match (status, map.get("selected_project")) {
            ("selected", Some(sel)) => valid_candidate_obj(sel),
            ("ambiguous" | "not_found", Some(Value::Null)) => true,
            _ => false,
        }
    })();
    Some(json!({"valid": valid}))
}

fn score_and_merge_candidate(obj: &Map<String, Value>) -> Option<Value> {
    match obj.get("submode")?.as_str()? {
        "score" => {
            let base = obj.get("base_score")?.as_i64()?;
            let files = str_vec(obj.get("instruction_files")?)?;
            let markers = str_vec(obj.get("markers")?)?;
            let mut score = base;
            if !files.is_empty() {
                score += 20;
            }
            if markers.contains(&".git") {
                score += 10;
            }
            if !markers.is_empty() {
                score += 5;
            }
            Some(json!({"confidence": score}))
        }
        "merge" => {
            let left = obj.get("left")?.as_object()?;
            let right = obj.get("right")?.as_object()?;
            let conf = left
                .get("confidence")?
                .as_i64()?
                .max(right.get("confidence")?.as_i64()?);
            let mut merged = Map::new();
            merged.insert("confidence".into(), json!(conf));
            for field in [
                "reasons",
                "instruction_files",
                "markers",
                "sources",
                "aliases",
            ] {
                let l = str_vec(left.get(field)?)?;
                let r = str_vec(right.get(field)?)?;
                let combined = unique_str_vec(l.into_iter().chain(r).map(str::to_string));
                merged.insert(field.into(), json!(combined));
            }
            Some(Value::Object(merged))
        }
        _ => None,
    }
}

fn plan_scan_roots(obj: &Map<String, Value>) -> Option<Value> {
    let reg = str_vec(obj.get("registry_roots")?)?;
    let env = str_vec(obj.get("env_roots")?)?;
    let explicit = str_vec(obj.get("explicit_roots")?)?;
    let defaults = str_vec(obj.get("default_roots")?)?;
    let include_defaults = obj.get("include_defaults")?.as_bool()?;
    let iter = reg
        .into_iter()
        .chain(env)
        .chain(explicit)
        .chain(if include_defaults {
            defaults
        } else {
            Vec::new()
        })
        .map(str::to_string);
    Some(json!({"scan_roots": unique_str_vec(iter)}))
}

#[cfg(test)]
#[path = "agent_entry_discovery_policy_tests.rs"]
mod tests;
