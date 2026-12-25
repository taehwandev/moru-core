//! owner: RetireDeliveryPolicy; allowed imports: serde_json, crate::python_text::PythonText, and child retire_delivery_guards;
//! forbidden imports: filesystem, process, environment, clocks, git or remote writers;
//! callers/tests: scripts/agent_retire_delivery.py, retire_delivery_policy_tests.rs, test_agent_retire_delivery_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_retire_delivery tests.test_agent_retire_delivery_policy_native.

use serde_json::{json, Value};

#[path = "retire_delivery_guards.rs"]
mod guards;

pub(super) struct RetireDeliveryPolicy;

impl RetireDeliveryPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "retire-delivery-cli-validate" => validate_cli(payload),
            "retire-delivery-validate-target" => {
                guards::RetireDeliveryGuards::validate_target(payload)
            }
            "retire-delivery-forge-remote-policy" => {
                guards::RetireDeliveryGuards::forge_remote(payload)
            }
            "retire-delivery-registered-checkout" => registered_checkout(payload),
            _ => None,
        }
    }
}

fn str_vec(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn cli_reply(status: &str, code: i64, kind: Option<&str>, detail: Option<&str>) -> Value {
    json!({
        "status": status, "worktree": Value::Null, "branch": Value::Null, "tip": Value::Null,
        "delete_remote": false, "local_only": false, "integrate_local": false,
        "exit_code": code, "error_kind": kind, "error_detail": detail,
    })
}

fn cli_err(kind: &str, detail: &str) -> Value {
    cli_reply("error", 2, Some(kind), Some(detail))
}

fn validate_cli(payload: &Value) -> Option<Value> {
    let argv = str_vec(payload.as_object()?.get("argv")?)?;
    let (mut delete_remote, mut local_only, mut integrate_local) = (false, false, false);
    let (mut positionals, mut extras, mut after_dd) = (Vec::new(), Vec::new(), false);
    for token in argv {
        if !after_dd && token == "--" {
            after_dd = true;
            continue;
        }
        if !after_dd {
            if token == "-h" {
                return Some(cli_reply("help", 0, None, None));
            }
            if token.starts_with("-h") {
                return Some(cli_err("ignored_argument", "-h/--help"));
            }
            let (name, inline) = token
                .split_once('=')
                .map_or((token, None), |(k, v)| (k, Some(v)));
            match name {
                "--help" => {
                    return Some(if inline.is_some() {
                        cli_err("ignored_argument", "-h/--help")
                    } else {
                        cli_reply("help", 0, None, None)
                    });
                }
                "--delete-remote" | "--local-only" | "--integrate-local" => {
                    if inline.is_some() {
                        return Some(cli_err("ignored_argument", name));
                    }
                    let already = delete_remote || local_only || integrate_local;
                    match name {
                        "--delete-remote" => {
                            if already && !delete_remote {
                                return Some(cli_err("mutually_exclusive_modes", name));
                            }
                            delete_remote = true;
                        }
                        "--local-only" => {
                            if already && !local_only {
                                return Some(cli_err("mutually_exclusive_modes", name));
                            }
                            local_only = true;
                        }
                        "--integrate-local" => {
                            if already && !integrate_local {
                                return Some(cli_err("mutually_exclusive_modes", name));
                            }
                            integrate_local = true;
                        }
                        _ => {}
                    }
                    continue;
                }
                _ if token.starts_with('-') && token != "-" => {
                    extras.push(token);
                    continue;
                }
                _ => {}
            }
        }
        positionals.push(token);
    }
    if !extras.is_empty() {
        return Some(cli_err("unrecognized_arguments", &extras.join(" ")));
    }
    let (worktree, branch, tip) = match positionals.as_slice() {
        [b, t] => (None, *b, *t),
        [w, b, t] => (Some(*w), *b, *t),
        [] => return Some(cli_err("missing_required", "branch, tip")),
        [_] => return Some(cli_err("missing_required", "tip")),
        _ => {
            return Some(cli_err(
                "unrecognized_arguments",
                &positionals[3..].join(" "),
            ))
        }
    };
    Some(json!({
        "status": "ok", "worktree": worktree, "branch": branch, "tip": tip,
        "delete_remote": delete_remote, "local_only": local_only, "integrate_local": integrate_local,
        "exit_code": 0, "error_kind": Value::Null, "error_detail": Value::Null,
    }))
}

fn registered_checkout(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let blocks = obj.get("blocks")?.as_array()?;
    let root = obj.get("root")?.as_str()?;
    let branch = obj.get("branch")?.as_str()?;
    let tip = obj.get("tip")?.as_str()?;
    let branch_entry = format!("branch refs/heads/{branch}");
    let head_entry = format!("HEAD {tip}");
    let mut matched: Vec<Vec<&str>> = Vec::new();
    for block in blocks {
        let fields = str_vec(block)?;
        if fields.iter().any(|f| *f == branch_entry) {
            matched.push(fields);
        }
    }
    if matched.len() != 1 || !matched[0].iter().any(|f| *f == head_entry) {
        return Some(json!({
            "valid": false, "worktree": Value::Null,
            "error": "expected one registered checkout at the reviewed branch tip",
        }));
    }
    let first = matched[0].first().copied().unwrap_or("");
    let Some(path) = first.strip_prefix("worktree ") else {
        return Some(json!({
            "valid": false, "worktree": Value::Null, "error": "unsafe checkout registration",
        }));
    };
    let clean = path.starts_with('/')
        && !path.contains('\0')
        && path != root
        && !path.split('/').any(|seg| seg == "..");
    if !clean {
        return Some(json!({
            "valid": false, "worktree": Value::Null, "error": "unsafe checkout registration",
        }));
    }
    Some(json!({"valid": true, "worktree": path, "error": Value::Null}))
}

#[cfg(test)]
#[path = "retire_delivery_policy_tests.rs"]
mod tests;
