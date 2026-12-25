//! owner: LiveDevicePolicy; allowed imports: serde_json, crate::python_text::PythonText, and child live_device_cli_policy, live_device_arm_policy;
//! forbidden imports: filesystem, process, environment, clocks, device commands or state writers;
//! callers/tests: scripts/live_device.py, live_device_policy_tests.rs, test_live_device_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_live_device tests.test_live_device_arm tests.test_live_device_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};

#[path = "live_device_arm_policy.rs"]
mod arm;
#[path = "live_device_cli_policy.rs"]
mod cli;

pub(super) struct LiveDevicePolicy;

impl LiveDevicePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "live-device-cli-parse" => cli::LiveDeviceCliPolicy::parse(payload),
            "live-device-outcome-policy" => evaluate_outcome(payload),
            "live-device-describe-policy" => evaluate_describe(payload),
            "live-device-arm-policy" => arm::LiveDeviceArmPolicy::evaluate(payload),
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

fn opt_key_str<'a>(obj: &'a Map<String, Value>, key: &str, default: &'a str) -> Option<&'a str> {
    match obj.get(key) {
        None => Some(default),
        Some(Value::String(s)) => Some(s.as_str()),
        _ => None,
    }
}

fn str_vec(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn rebuild_outcome(later: &[Value]) -> Option<Option<&'static str>> {
    for item in later {
        let obj = item.as_object()?;
        let kind = opt_key_str(obj, "event", "")?;
        if kind == "ready" {
            return Some(Some("ready"));
        }
        if kind == "failed" && opt_str(obj, "reason")? == Some("prepare") {
            return Some(Some("failed"));
        }
    }
    Some(None)
}

fn evaluate_outcome(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "save_result" => {
            let Some(kind) = opt_str(obj, "kind")? else {
                return Some(json!({"state": "pending", "rebuild_outcome": Value::Null}));
            };
            if kind == "needs_rebuild" {
                let outcome = rebuild_outcome(obj.get("later_events")?.as_array()?)?;
                let state = match outcome {
                    Some("ready") => "ok",
                    Some("failed") => "problem",
                    _ => "pending",
                };
                return Some(json!({"state": state, "rebuild_outcome": outcome}));
            }
            let state = match kind {
                "applied" | "unchanged" => "ok",
                "failed" => "problem",
                _ => "pending",
            };
            Some(json!({"state": state, "rebuild_outcome": Value::Null}))
        }
        "check_verdict" => {
            let states = str_vec(obj.get("states")?)?;
            let (exit_code, status) = if states.contains(&"problem") {
                (4, "problems")
            } else if states.contains(&"pending") {
                (5, "pending")
            } else {
                (0, "ok")
            };
            Some(json!({"exit_code": exit_code, "status": status}))
        }
        "status_verdict" => {
            if let Some(codes) = obj.get("armed_codes").and_then(Value::as_array) {
                let ints = codes
                    .iter()
                    .map(Value::as_i64)
                    .collect::<Option<Vec<i64>>>()?;
                let code = if ints.contains(&4) {
                    4
                } else if ints.contains(&3) {
                    3
                } else {
                    0
                };
                return Some(json!({"exit_code": code}));
            }
            let has_live = obj.get("has_live")?.as_bool()?;
            let has_prep = obj.get("has_preparation")?.as_bool()?;
            let code = if has_prep {
                4
            } else if has_live {
                0
            } else {
                5
            };
            Some(json!({"exit_code": code}))
        }
        "ready_line" => {
            let since = obj.get("since")?.as_f64().filter(|v| v.is_finite())?;
            for item in obj.get("entries")?.as_array()?.iter().rev() {
                let row = item.as_object()?;
                let kind = opt_key_str(row, "event", "")?;
                if kind == "preparing" {
                    return Some(json!({"line": Value::Null}));
                }
                let moment = match row.get("moment") {
                    None | Some(Value::Null) => 0.0,
                    Some(Value::Number(n)) => n.as_f64().filter(|v| v.is_finite())?,
                    _ => return None,
                };
                if kind == "ready" {
                    let line = if moment >= since {
                        Some(format!("ready for {}", opt_key_str(row, "package", "?")?))
                    } else {
                        None
                    };
                    return Some(json!({"line": line}));
                }
                if kind == "failed" && opt_str(row, "reason")? == Some("prepare") && moment >= since
                {
                    return Some(json!({"line": format_entry_body(row, None)?}));
                }
            }
            Some(json!({"line": Value::Null}))
        }
        _ => None,
    }
}

fn format_entry_body(row: &Map<String, Value>, rebuild: Option<&str>) -> Option<String> {
    let kind = opt_key_str(row, "event", "")?;
    let time_str = opt_key_str(row, "time", "?")?;
    let files = match row.get("files") {
        None | Some(Value::Null) => Vec::new(),
        Some(v) => str_vec(v)?,
    };
    let files_text = if files.is_empty() {
        "(no files)".to_string()
    } else {
        files.join(", ")
    };
    let mut text = format!("{kind} {time_str} {files_text}");
    match row.get("ms") {
        None | Some(Value::Null) => {}
        Some(Value::Bool(_)) => return None,
        Some(Value::Number(n)) => {
            if let Some(ms) = n.as_i64() {
                text.push_str(&format!(" in {:.1}s", (ms as f64) / 1000.0));
            } else if !n.is_f64() {
                return None;
            }
        }
        _ => {}
    }
    if kind == "needs_rebuild" {
        text.push_str(match rebuild {
            Some("ready") => "; rebuilt and relaunched",
            Some("failed") => "; the automatic rebuild failed (see status)",
            _ => "; rebuilding and relaunching by itself",
        });
    }
    for key in ["reason", "detail"] {
        if let Some(raw) = opt_str(row, key)? {
            if !raw.is_empty() {
                let first = PythonText::splitlines(raw).first().copied().unwrap_or("");
                text.push_str(&format!("; {key}: {first}"));
            }
        }
    }
    Some(text)
}

fn evaluate_describe(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let name = obj.get("name")?.as_str()?;
    match obj.get("mode")?.as_str()? {
        "describe" => {
            let line = match obj.get("entry")? {
                Value::Null => format!("{name}: no result yet"),
                Value::Object(row) => {
                    format!(
                        "{name}: {}",
                        format_entry_body(row, opt_str(obj, "rebuild_outcome")?)?
                    )
                }
                _ => return None,
            };
            Some(json!({"line": line}))
        }
        "live_line" => {
            if let Some(Value::Object(prep)) = obj.get("preparation") {
                return Some(
                    json!({"line": format!("{name}: {}", format_entry_body(prep, None)?)}),
                );
            }
            let last = obj.get("last")?.as_object()?;
            let app = opt_str(obj, "ready_package")?.unwrap_or("?");
            let kind = opt_key_str(last, "event", "")?;
            let time_str = opt_key_str(last, "time", "?")?;
            Some(json!({"line": format!("{name}: Live on for {app}, last {kind} {time_str}")}))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "live_device_policy_tests.rs"]
mod tests;
