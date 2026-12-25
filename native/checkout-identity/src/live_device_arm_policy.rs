//! owner: LiveDeviceArmPolicy; allowed imports: serde_json and parent live_device_policy helpers;
//! forbidden imports: filesystem, process, environment, clocks, device commands or state writers;
//! callers/tests: live_device_policy.rs, scripts/live_device.py, live_device_policy_tests.rs, test_live_device_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_live_device tests.test_live_device_arm tests.test_live_device_policy_native.

use super::{opt_key_str, opt_str, str_vec};
use serde_json::{json, Value};

pub(super) struct LiveDeviceArmPolicy;

impl LiveDeviceArmPolicy {
    pub(super) fn evaluate(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            "describe" => {
                let name = format!(
                    "{} {}",
                    opt_key_str(obj, "platform", "?")?,
                    opt_key_str(obj, "device", "?")?
                );
                let line = if obj.get("owned")?.as_bool()? {
                    format!(
                        "{name}: Live runs from this worktree ({})",
                        opt_key_str(obj, "state", "?")?
                    )
                } else if let Some(other) = opt_str(obj, "owner")?.filter(|s| !s.is_empty()) {
                    format!(
                        "{name}: Live runs from {other}; run live_device.py start to bring it to this worktree (no reinstall)"
                    )
                } else {
                    format!(
                        "{name}: Live is not running; run live_device.py start to run it from this worktree"
                    )
                };
                Some(json!({"line": line}))
            }
            "start_plan" => {
                let flags = obj
                    .get("owned_flags")?
                    .as_array()?
                    .iter()
                    .map(Value::as_bool)
                    .collect::<Option<Vec<bool>>>()?;
                let has_link = obj.get("has_link")?.as_bool()?;
                if flags.is_empty() {
                    return Some(json!({
                        "available": false,
                        "action": "unavailable",
                        "fresh": false,
                        "exit_code": 5,
                        "message": "Live is not available for this project; build and run as usual",
                    }));
                }
                let fresh = !flags.iter().all(|&b| b);
                let action = if fresh {
                    "request_start"
                } else if has_link {
                    "request_open"
                } else {
                    "noop"
                };
                Some(json!({
                    "available": true,
                    "action": action,
                    "fresh": fresh,
                    "exit_code": 0,
                    "message": Value::Null,
                }))
            }
            "wait_verdict" => {
                let results = obj.get("results")?.as_array()?;
                let mut lines = Vec::with_capacity(results.len());
                let (mut any_none, mut any_failed) = (false, false);
                for item in results {
                    let row = item.as_object()?;
                    let name = row.get("name")?.as_str()?;
                    match opt_str(row, "result")? {
                        None => {
                            any_none = true;
                            lines.push(format!("{name}: still preparing"));
                        }
                        Some("") => lines.push(format!("{name}: still preparing")),
                        Some(res) => {
                            if res.starts_with("failed") {
                                any_failed = true;
                            }
                            lines.push(format!("{name}: {res}"));
                        }
                    }
                }
                let code = if any_none {
                    5
                } else if any_failed {
                    4
                } else {
                    0
                };
                Some(json!({"exit_code": code, "lines": lines}))
            }
            "send_plan" => {
                let action = obj.get("action")?.as_str()?;
                if !matches!(action, "open" | "stop") {
                    return None;
                }
                let link = opt_str(obj, "link")?;
                let names = str_vec(obj.get("owned_names")?)?;
                if names.is_empty() {
                    return Some(json!({
                        "allowed": false,
                        "exit_code": 5,
                        "lines": ["Live does not run from this worktree; run live_device.py start first"],
                    }));
                }
                let what = if action == "open" {
                    format!("open {}", link.unwrap_or("None"))
                } else {
                    "stop".to_string()
                };
                let lines: Vec<String> = names
                    .into_iter()
                    .map(|n| format!("{n}: asked Moru to {what}"))
                    .collect();
                Some(json!({"allowed": true, "exit_code": 0, "lines": lines}))
            }
            _ => None,
        }
    }
}
