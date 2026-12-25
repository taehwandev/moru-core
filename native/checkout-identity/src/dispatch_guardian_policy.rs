//! owner: DispatchGuardianPolicy; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment, clocks, signals, network;
//! callers/tests: scripts/workflow_dispatch_process.py, dispatch_guardian_policy_tests.rs, test_workflow_dispatch_guardian_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_workflow_dispatch_process tests.test_workflow_dispatch_execution tests.test_workflow_dispatch_guardian_policy_native.

use serde_json::{json, Map, Value};

const RECEIPT_FIELDS: &str = "run_id task_id attempt execution_id state returncode";
const ADMITTED_FIELDS: &str = "run_id task_id attempt execution_id state";
const BOOTSTRAP_KEYS: &str =
    "LC_ALL LC_CTYPE LANG __CF_USER_TEXT_ENCODING PYTHONUTF8 PYTHONCOERCECLOCALE PYTHONDONTWRITEBYTECODE PYTHONNOUSERSITE";

pub(super) struct DispatchGuardianPolicy;

impl DispatchGuardianPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "dispatch-guardian-profile-validate" => validate_profile(payload),
            "dispatch-guardian-ownership-check" => check_ownership(payload),
            "dispatch-guardian-outcome-classify" => classify_outcome(payload),
            "dispatch-guardian-replay-check" => check_replay(payload),
            _ => None,
        }
    }
}

fn opt_str<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Option<&'a str>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(text)) => Some(Some(text.as_str())),
        _ => None,
    }
}

fn has_exact_keys(obj: &Map<String, Value>, expected: &str) -> bool {
    let mut count = 0usize;
    for key in expected.split(' ') {
        if !obj.contains_key(key) {
            return false;
        }
        count += 1;
    }
    obj.len() == count
}

fn has_only_allowed_keys(obj: &Map<String, Value>, allowed: &str) -> bool {
    obj.keys()
        .all(|key| allowed.split(' ').any(|name| name == key))
}

fn valid_admitted_state(state: &Value) -> bool {
    let Some(obj) = state.as_object() else {
        return false;
    };
    if !has_exact_keys(obj, ADMITTED_FIELDS) {
        return false;
    }
    let attempt_ok = obj
        .get("attempt")
        .and_then(Value::as_i64)
        .is_some_and(|n| n > 0);
    let state_ok = obj.get("state").and_then(Value::as_str) == Some("admitted");
    let strings_ok = ["run_id", "task_id", "execution_id"].iter().all(|k| {
        obj.get(*k)
            .and_then(Value::as_str)
            .is_some_and(|s| !s.is_empty())
    });
    attempt_ok && state_ok && strings_ok
}

fn validate_profile(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let guardian_abs = obj.get("guardian_is_absolute")?.as_bool()?;
    let fs_utf8 = obj.get("fs_encoding_utf8")?.as_bool()?;
    let has_site = obj.get("has_sitecustomize")?.as_bool()?;
    let platform = obj.get("platform")?.as_str()?;
    let backend = obj.get("backend")?.as_str()?;
    let inherited = obj.get("inherited_env")?.as_object()?;
    let requested = obj.get("requested_env")?.as_object()?;
    let disallowed_py = obj.get("has_disallowed_python_env")?.as_bool()?;
    let cmd_ok = obj.get("command_valid")?.as_bool()?;
    let state = obj.get("state")?;

    let reason = if !guardian_abs {
        Some("relative_guardian")
    } else if !valid_admitted_state(state) {
        Some("invalid_state_profile")
    } else if !cmd_ok {
        Some("invalid_command")
    } else if !matches!(backend, "auto" | "rust") {
        Some("backend_python")
    } else if !fs_utf8 || has_site || disallowed_py {
        Some("unsupported_bootstrap_env")
    } else if platform == "darwin"
        && opt_str(inherited, "__CF_USER_TEXT_ENCODING")?
            .filter(|v| !v.is_empty())
            .is_none()
    {
        Some("missing_darwin_encoding")
    } else {
        let no_user_site = opt_str(requested, "PYTHONNOUSERSITE")? == Some("1");
        if !no_user_site && opt_str(requested, "HOME")? != opt_str(inherited, "HOME")? {
            Some("home_mismatch")
        } else {
            let mut mismatch = false;
            for key in BOOTSTRAP_KEYS.split(' ') {
                if no_user_site && key == "PYTHONNOUSERSITE" {
                    continue;
                }
                if opt_str(requested, key)? != opt_str(inherited, key)? {
                    mismatch = true;
                    break;
                }
            }
            if mismatch {
                Some("bootstrap_env_mismatch")
            } else {
                None
            }
        }
    };
    Some(json!({"eligible": reason.is_none(), "reason": reason}))
}

fn check_ownership(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let task_id = obj.get("task_id")?.as_str()?;
    let attempt = obj.get("attempt")?.as_i64()?;
    let tasks = obj.get("tasks")?.as_array()?;
    let mut owned = false;
    for row in tasks {
        let Some(entry) = row.as_object() else {
            continue;
        };
        if entry.get("task_id").and_then(Value::as_str) == Some(task_id)
            && entry.get("state").and_then(Value::as_str) == Some("running")
            && entry.get("attempt").and_then(Value::as_i64) == Some(attempt)
        {
            owned = true;
            break;
        }
    }
    Some(json!({"owned": owned}))
}

fn classify_outcome(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "guardian_exit" => {
            let guardian_err = obj.get("guardian_error")?.as_bool()?;
            let stopped = obj.get("stopped")?.as_bool()?;
            let raw_code = obj.get("raw_returncode")?.as_i64()?;
            if guardian_err {
                return Some(json!({
                    "state": "uncertain",
                    "returncode": 125,
                    "replay_safe": false,
                }));
            }
            if stopped {
                return Some(json!({
                    "state": "interrupted",
                    "returncode": 130,
                    "replay_safe": false,
                }));
            }
            let code = if raw_code >= 0 {
                raw_code
            } else {
                128i64.checked_sub(raw_code)?
            };
            Some(json!({
                "state": "finished",
                "returncode": code,
                "replay_safe": code != 0,
            }))
        }
        "payload_check" => {
            let bytes = obj.get("payload_bytes")?.as_u64()?;
            let limit = obj.get("payload_limit")?.as_u64()?;
            let newline = obj.get("ends_with_newline")?.as_bool()?;
            let (valid, error) = if bytes > limit {
                (false, "worker_launch_payload_too_large")
            } else if bytes == 0 || !newline {
                (false, "truncated_payload")
            } else {
                (true, "")
            };
            Some(json!({"valid": valid, "error": error}))
        }
        _ => None,
    }
}

fn check_replay(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let prior_present = obj.get("prior_present")?.as_bool()?;
    let prior_within_limit = obj.get("prior_within_limit")?.as_bool()?;
    let exp_run = obj.get("expected_run_id")?.as_str()?;
    let exp_task = obj.get("expected_task_id")?.as_str()?;
    let exp_attempt = obj.get("expected_attempt")?.as_i64()?;
    if !prior_present {
        return Some(json!({"allowed": true, "error": ""}));
    }
    if !prior_within_limit {
        return Some(json!({"allowed": false, "error": "worker_execution_needs_inspection"}));
    }
    let allowed = obj
        .get("prior")
        .and_then(Value::as_object)
        .is_some_and(|p| {
            has_only_allowed_keys(p, RECEIPT_FIELDS)
                && p.get("execution_id")
                    .and_then(Value::as_str)
                    .is_some_and(|s| !s.is_empty())
                && p.get("run_id").and_then(Value::as_str) == Some(exp_run)
                && p.get("task_id").and_then(Value::as_str) == Some(exp_task)
                && p.get("attempt")
                    .and_then(Value::as_i64)
                    .and_then(|n| n.checked_add(1))
                    == Some(exp_attempt)
                && p.get("state").and_then(Value::as_str) == Some("finished")
                && p.get("returncode")
                    .and_then(Value::as_i64)
                    .is_some_and(|c| c != 0)
        });
    let err = if allowed {
        ""
    } else {
        "worker_execution_needs_inspection"
    };
    Some(json!({"allowed": allowed, "error": err}))
}

#[cfg(test)]
#[path = "dispatch_guardian_policy_tests.rs"]
mod tests;
