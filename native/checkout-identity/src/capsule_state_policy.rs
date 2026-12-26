//! owner: CapsuleStatePolicy; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment, clocks, or capsule writers;
//! callers/tests: native/checkout-identity/src/completion_process.rs, scripts/agent_execution_capsule_state.py, scripts/agent_execution_capsule.py, scripts/agent_directory_fingerprint.py, capsule_state_policy_tests.rs, tests/test_agent_execution_capsule_phase2_native.py;
//! verification: rustfmt --check and focused Python unittest suites.

use serde_json::{json, Map, Value};

const CAPSULE_FILENAME: &str = "execution-capsule.json";
const DIRECTORY_STATE_HEAD: &str = "non-git-directory-v1";

pub(super) struct CapsuleStatePolicy;

impl CapsuleStatePolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            "git_state_epoch" => git_state_epoch(obj),
            "root_capture_plan" => root_capture_plan(obj),
            "native_io_admit" => native_io_admit(obj),
            "directory_state_admit" => directory_state_admit(obj),
            _ => None,
        }
    }
}

fn is_sha256(text: &str) -> bool {
    text.len() == 64 && text.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn opt_str<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(s)) => Some(Some(s.as_str())),
        _ => None,
    }
}

fn is_reusable_git_state(value: &Value) -> bool {
    let Some(map) = value.as_object() else {
        return false;
    };
    if map.len() != 3 {
        return false;
    }
    let head_ok = map
        .get("head")
        .and_then(Value::as_str)
        .is_some_and(|s| !s.is_empty());
    let fp_ok = map
        .get("worktree_fingerprint")
        .and_then(Value::as_str)
        .is_some_and(is_sha256);
    let sig_ok = map
        .get("worktree_signature")
        .and_then(Value::as_str)
        .is_some_and(is_sha256);
    head_ok && fp_ok && sig_ok
}

fn is_reusable_directory_state(value: &Value) -> bool {
    let Some(map) = value.as_object() else {
        return false;
    };
    map.get("head").and_then(Value::as_str) == Some(DIRECTORY_STATE_HEAD)
        && map
            .get("worktree_fingerprint")
            .and_then(Value::as_str)
            .is_some_and(is_sha256)
        && map
            .get("worktree_signature")
            .and_then(Value::as_str)
            .is_some_and(is_sha256)
}

fn git_state_epoch(obj: &Map<String, Value>) -> Option<Value> {
    let recorded = obj.get("recorded").unwrap_or(&Value::Null);
    let has_strong = obj.get("has_strong")?.as_bool()?;
    let obs_head = opt_str(obj, "observed_head")?;
    let obs_sig = opt_str(obj, "observed_signature")?;
    let reusable = is_reusable_git_state(recorded);
    let action = if reusable
        && obs_head.is_some()
        && obs_sig.is_some()
        && recorded.get("head").and_then(Value::as_str) == obs_head
        && recorded.get("worktree_signature").and_then(Value::as_str) == obs_sig
    {
        "reuse_recorded"
    } else if has_strong {
        "reuse_strong"
    } else {
        "capture"
    };
    Some(json!({
        "recorded_reusable": reusable,
        "action": action,
    }))
}

fn root_capture_plan(obj: &Map<String, Value>) -> Option<Value> {
    let same_path = obj.get("same_path")?.as_bool()?;
    let project_is_git = obj.get("project_is_git")?.as_bool()?;
    let rules_is_git = match obj.get("rules_is_git") {
        None | Some(Value::Null) => None,
        Some(Value::Bool(b)) => Some(*b),
        _ => return None,
    };
    let same_git_root = obj.get("same_git_root")?.as_bool()?;
    let records_equal = obj.get("records_equal")?.as_bool()?;
    let normalized_paths: Vec<String> = match obj.get("project_paths") {
        None | Some(Value::Null) => Vec::new(),
        Some(Value::Array(items)) => items
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<_>>>()?
            .into_iter()
            .map(str::trim)
            .filter(|item| !item.is_empty())
            .map(str::to_string)
            .collect(),
        _ => return None,
    };

    let (strategy, shared_record_mode, project_kind, rules_kind) = if same_path {
        let kind = if project_is_git { "git" } else { "directory" };
        let strat = if project_is_git {
            "shared_git"
        } else {
            "shared_dir"
        };
        (strat, "project_record", kind, kind)
    } else if project_is_git && same_git_root {
        let mode = if records_equal { "equal_only" } else { "none" };
        ("shared_git", mode, "git", "git")
    } else {
        let p_kind = if project_is_git { "git" } else { "directory" };
        let r_kind = if rules_is_git.unwrap_or(false) {
            "git"
        } else {
            "directory"
        };
        ("split", "none", p_kind, r_kind)
    };

    Some(json!({
        "normalized_paths": normalized_paths,
        "strategy": strategy,
        "shared_record_mode": shared_record_mode,
        "project_kind": project_kind,
        "rules_kind": rules_kind,
    }))
}

fn native_io_admit(obj: &Map<String, Value>) -> Option<Value> {
    match obj.get("submode")?.as_str()? {
        "path_eligible" => {
            let filename = obj.get("filename")?.as_str()?;
            let grandparent = obj.get("grandparent_name")?.as_str()?;
            Some(json!({
                "eligible": filename == CAPSULE_FILENAME && grandparent == "runs",
            }))
        }
        "write_reply" => {
            let operation = obj.get("operation")?.as_str()?;
            let Some(reply) = obj.get("reply").and_then(Value::as_object) else {
                return Some(json!({"outcome": "indeterminate", "errno": Value::Null}));
            };
            let ok = match operation {
                "capsule-replace" => {
                    reply.len() == 1 && matches!(reply.get("errno"), Some(Value::Null))
                }
                "capsule-refresh" => {
                    reply.len() == 2
                        && matches!(reply.get("errno"), Some(Value::Null))
                        && reply.get("record").is_some_and(Value::is_object)
                }
                _ => return None,
            };
            if ok {
                return Some(json!({"outcome": "ok", "errno": Value::Null}));
            }
            if reply.len() == 1 {
                if let Some(code) = reply.get("errno").and_then(Value::as_u64) {
                    if code > 0 && code < 4096 {
                        return Some(json!({"outcome": "errno", "errno": code}));
                    }
                }
            }
            Some(json!({"outcome": "indeterminate", "errno": Value::Null}))
        }
        "check_reply" => {
            let accept = obj
                .get("reply")
                .and_then(Value::as_object)
                .is_some_and(|reply| {
                    reply.len() == 3
                        && reply.get("capsule").is_some_and(Value::is_string)
                        && reply
                            .get("reasons")
                            .and_then(Value::as_array)
                            .is_some_and(Vec::is_empty)
                        && reply.get("reusable") == Some(&Value::Bool(true))
                });
            Some(json!({"accept": accept}))
        }
        _ => None,
    }
}

fn directory_state_admit(obj: &Map<String, Value>) -> Option<Value> {
    let recorded = obj.get("recorded").unwrap_or(&Value::Null);
    let native_reply = obj.get("native_reply").unwrap_or(&Value::Null);
    let recorded_reusable = is_reusable_directory_state(recorded);
    let native_action = if recorded_reusable && native_reply == &json!({"reused": true}) {
        "reuse_recorded"
    } else if let Some(state) = native_reply
        .as_object()
        .and_then(|reply| reply.get("state"))
        .filter(|val| {
            val.as_object().is_some_and(|m| m.len() == 3) && is_reusable_directory_state(val)
        })
    {
        let _ = state;
        "use_native_state"
    } else {
        "fallback_scan"
    };
    Some(json!({
        "recorded_reusable": recorded_reusable,
        "native_action": native_action,
    }))
}

#[cfg(test)]
#[path = "capsule_state_policy_tests.rs"]
mod tests;
