//! owner: DoctorStatePolicy; allowed imports: serde_json and std::path;
//! forbidden imports: filesystem, process, environment, clocks, or state writers;
//! callers/tests: native/checkout-identity/src/completion_process.rs, scripts/support/global_state.py, doctor_state_policy_tests.rs, tests/test_agent_doctor_phase2_native.py;
//! verification: rustfmt --check and focused Python unittest suites.

use serde_json::{json, Map, Value};
use std::path::Path;

const STATE_DIR_NAME: &str = ".moru";
const STATE_HOME_ENV: &str = "MORU_STATE_HOME";

pub(super) struct DoctorStatePolicy;

impl DoctorStatePolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            "classify_global_state" => classify_global_state(obj),
            "classify_host_and_optin" => classify_host_and_optin(obj),
            "prefer_git_root" => prefer_git_root(obj),
            "user_store_write_guard" => user_store_write_guard(obj),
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

fn classify_global_state(obj: &Map<String, Value>) -> Option<Value> {
    let resolved_path = opt_str(obj, "resolved_path")?;
    let resolved_home = opt_str(obj, "resolved_home")?;
    let resolved_global = opt_str(obj, "resolved_global_state")?;
    let has_marker = obj.get("has_global_marker")?.as_bool()?;
    let path_is_dir = obj.get("path_is_dir")?.as_bool()?;
    let target_state_dir = opt_str(obj, "target_state_dir")?;

    let is_global = match resolved_path {
        None => false,
        Some(res) => {
            let home_match = resolved_home
                .and_then(|h| {
                    Path::new(h)
                        .join(STATE_DIR_NAME)
                        .to_str()
                        .map(str::to_string)
                })
                .is_some_and(|home_state| home_state == res);
            let global_match = resolved_global.is_some_and(|g| g == res);
            home_match || global_match || has_marker
        }
    };
    let is_project_state = path_is_dir && !is_global;
    let project_scoped_error = if is_global {
        let label = target_state_dir.or(resolved_path).unwrap_or("");
        format!(
            "refusing to write project-scoped state to {label}: that is the \
             global Moru Core install directory, not a project. Re-run with \
             --project pointing at the repository you are working in."
        )
    } else {
        String::new()
    };
    Some(json!({
        "is_global": is_global,
        "is_project_state": is_project_state,
        "project_scoped_error": project_scoped_error,
    }))
}

fn classify_host_and_optin(obj: &Map<String, Value>) -> Option<Value> {
    let resolved_path = opt_str(obj, "resolved_path")?;
    let resolved_home = opt_str(obj, "resolved_home")?;
    let has_dot_git = obj.get("has_dot_git")?.as_bool()?;
    let has_project_state = obj.get("has_project_state_dir")?.as_bool()?;
    let heads: Vec<&str> = obj
        .get("opt_in_file_heads")?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<_>>>()?;

    let is_host_config = match (resolved_path, resolved_home) {
        (Some(res), Some(home)) if !has_dot_git => {
            let path = Path::new(res);
            let parent_eq = path.parent().and_then(Path::to_str) == Some(home);
            let hidden = path
                .file_name()
                .and_then(|n| n.to_str())
                .is_some_and(|name| name.starts_with('.'));
            parent_eq && hidden
        }
        _ => false,
    };
    let token_hit = heads.iter().any(|h| h.to_lowercase().contains("moru"));
    let marks_moru_project = !is_host_config && (has_project_state || token_hit);
    Some(json!({
        "is_host_config": is_host_config,
        "marks_moru_project": marks_moru_project,
    }))
}

fn prefer_git_root(obj: &Map<String, Value>) -> Option<Value> {
    let candidates = obj.get("candidates")?.as_array()?;
    let mut first_path: Option<&str> = None;
    for (idx, item) in candidates.iter().enumerate() {
        let row = item.as_object()?;
        let path = row.get("path")?.as_str()?;
        let has_git = row.get("has_dot_git")?.as_bool()?;
        if idx == 0 {
            first_path = Some(path);
        }
        if has_git {
            return Some(json!({
                "selected_index": idx,
                "selected_path": path,
            }));
        }
    }
    match first_path {
        Some(path) => Some(json!({"selected_index": 0, "selected_path": path})),
        None => Some(json!({"selected_index": Value::Null, "selected_path": Value::Null})),
    }
}

fn user_store_write_guard(obj: &Map<String, Value>) -> Option<Value> {
    let state_home = obj.get("state_home_env")?.as_str()?.trim();
    let under_test = obj.get("under_test_env")?.as_str()?.trim();
    let running_unittest = obj.get("running_unittest")?.as_bool()?;

    if !state_home.is_empty() {
        return Some(json!({"allowed": true, "error": ""}));
    }
    if !under_test.is_empty() || running_unittest {
        return Some(json!({
            "allowed": false,
            "error": format!(
                "refusing to write the user's Moru state from a test run; set \
                 {STATE_HOME_ENV} to a temporary directory"
            ),
        }));
    }
    Some(json!({"allowed": true, "error": ""}))
}

#[cfg(test)]
#[path = "doctor_state_policy_tests.rs"]
mod tests;
