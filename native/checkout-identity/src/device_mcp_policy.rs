//! owner: DeviceMcpPolicy; allowed imports: serde_json, crate::python_text::PythonText, and child device_mcp_spec_policy;
//! forbidden imports: filesystem, process, environment, clocks, network or state writers;
//! callers/tests: scripts/device_mcp.py, scripts/device-mcp.py, device_mcp_policy_tests.rs, test_device_mcp_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_device_mcp tests.test_device_mcp_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};

#[path = "device_mcp_spec_policy.rs"]
mod spec;

const CLI_FLAGS: &[&str] = &["--help", "--runtime", "--registry"];

enum FlagMatch {
    Unique(&'static str),
    Ambiguous,
    None,
}

pub(super) struct DeviceMcpPolicy;

impl DeviceMcpPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "device-mcp-cli-parse" => parse_cli(payload),
            "device-mcp-status-policy" => evaluate_status(payload),
            "device-mcp-spec-validate" => spec::DeviceMcpSpecPolicy::validate_spec(payload),
            "device-mcp-install-plan" => spec::DeviceMcpSpecPolicy::install_plan(payload),
            _ => None,
        }
    }
}

fn match_flag(name: &str) -> FlagMatch {
    if name.len() < 3 || !name.starts_with("--") {
        return FlagMatch::None;
    }
    if let Some(&exact) = CLI_FLAGS.iter().find(|&&flag| flag == name) {
        return FlagMatch::Unique(exact);
    }
    let mut matched = None;
    for &flag in CLI_FLAGS {
        if flag.starts_with(name) {
            if matched.is_some() {
                return FlagMatch::Ambiguous;
            }
            matched = Some(flag);
        }
    }
    matched.map_or(FlagMatch::None, FlagMatch::Unique)
}

fn cli_reply(
    status: &str,
    action: Option<&str>,
    runtime: Option<&str>,
    registry: Option<&str>,
    exit_code: i64,
    error_kind: Option<&str>,
    error_detail: Option<&str>,
) -> Value {
    json!({
        "status": status, "action": action, "runtime": runtime, "registry": registry,
        "exit_code": exit_code, "error_kind": error_kind, "error_detail": error_detail,
    })
}

fn cli_err(kind: &str, detail: &str) -> Value {
    cli_reply("error", None, None, None, 2, Some(kind), Some(detail))
}

fn parse_cli(payload: &Value) -> Option<Value> {
    let argv = payload
        .as_object()?
        .get("argv")?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<&str>>>()?;
    let (mut action, mut runtime, mut registry) = (None, None, None);
    let (mut extras, mut after_dd, mut idx) = (Vec::new(), false, 0usize);
    while idx < argv.len() {
        let token = argv[idx];
        idx += 1;
        if after_dd {
            if action.is_none() {
                action = Some(token);
            } else {
                extras.push(token);
            }
            continue;
        }
        if token == "--" {
            after_dd = true;
            continue;
        }
        if token == "-h" {
            return Some(cli_reply("help", None, None, None, 0, None, None));
        }
        if token.starts_with("-h") {
            return Some(cli_err("ignored_argument", "-h/--help"));
        }
        let (name, inline) = token
            .split_once('=')
            .map_or((token, None), |(k, v)| (k, Some(v)));
        match match_flag(name) {
            FlagMatch::Ambiguous => return Some(cli_err("ambiguous_option", name)),
            FlagMatch::Unique("--help") => {
                return Some(if inline.is_some() {
                    cli_err("ignored_argument", "-h/--help")
                } else {
                    cli_reply("help", None, None, None, 0, None, None)
                });
            }
            FlagMatch::Unique(flag) => {
                let value = match inline {
                    Some(v) => v,
                    None if idx < argv.len() && PythonText::ordinary_option_value(argv[idx]) => {
                        let v = argv[idx];
                        idx += 1;
                        v
                    }
                    None => return Some(cli_err("expected_argument", flag)),
                };
                if flag == "--runtime" {
                    if !matches!(value, "codex" | "claude") {
                        return Some(cli_err("invalid_choice", "--runtime"));
                    }
                    runtime = Some(value);
                } else {
                    registry = Some(value);
                }
            }
            FlagMatch::None => {
                if !token.starts_with('-') && action.is_none() {
                    action = Some(token);
                } else {
                    extras.push(token);
                }
            }
        }
    }
    let Some(act) = action else {
        return Some(cli_err("missing_required", "action"));
    };
    if !matches!(act, "status" | "ensure") {
        return Some(cli_err("invalid_choice", "action"));
    }
    if runtime.is_none() {
        return Some(cli_err("missing_required", "--runtime"));
    }
    if !extras.is_empty() {
        return Some(cli_err("unrecognized_arguments", &extras.join(" ")));
    }
    Some(cli_reply("ok", Some(act), runtime, registry, 0, None, None))
}

fn record_matches_expected(record: &Map<String, Value>, expected: &Map<String, Value>) -> bool {
    let kind_ok = match record.get("type") {
        None => true,
        Some(Value::String(s)) => s == "stdio",
        _ => false,
    };
    if !kind_ok {
        return false;
    }
    let empty_env = Value::Object(Map::new());
    expected.iter().all(|(key, want)| {
        let have = match record.get(key) {
            Some(v) => v,
            None if key == "env" => &empty_env,
            None => &Value::Null,
        };
        have == want
    })
}

fn evaluate_status(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "status" => {
            let registration = obj.get("registration")?.as_str()?;
            let checkout_is_dir = obj.get("checkout_is_dir")?.as_bool()?;
            let healthy = obj.get("healthy")?.as_bool()?;
            let state = if matches!(registration, "missing_runtime" | "registration_conflict") {
                registration
            } else if !checkout_is_dir {
                "missing_checkout"
            } else if !healthy {
                "missing_installation"
            } else if registration == "registered" {
                "ready"
            } else {
                registration
            };
            let exit_code = if state == "ready" { 0 } else { 1 };
            Some(json!({"status": state, "exit_code": exit_code}))
        }
        "host_record" => {
            let runtime = obj.get("runtime")?.as_str()?;
            let expected = obj.get("expected")?.as_object()?;
            if runtime == "codex" {
                let returncode = obj.get("returncode")?.as_i64()?;
                if returncode != 0 {
                    let stderr = obj.get("stderr")?.as_str()?.to_ascii_lowercase();
                    if stderr.contains("not found") || stderr.contains("no mcp server named") {
                        return Some(
                            json!({"state": "missing_registration", "error": Value::Null}),
                        );
                    }
                    return Some(
                        json!({"state": Value::Null, "error": "Codex registration lookup failed"}),
                    );
                }
                let record = obj.get("record")?.as_object()?;
                if record.get("enabled") == Some(&Value::Bool(false)) {
                    return Some(json!({"state": "registration_conflict", "error": Value::Null}));
                }
                let empty = Map::new();
                let transport = match record.get("transport") {
                    None => &empty,
                    Some(Value::Object(map)) => map,
                    _ => {
                        return Some(
                            json!({"state": "registration_conflict", "error": Value::Null}),
                        )
                    }
                };
                let state = if record_matches_expected(transport, expected) {
                    "registered"
                } else {
                    "registration_conflict"
                };
                Some(json!({"state": state, "error": Value::Null}))
            } else if runtime == "claude" {
                match obj.get("record")? {
                    Value::Null => {
                        Some(json!({"state": "missing_registration", "error": Value::Null}))
                    }
                    Value::Object(record) => {
                        let state = if record_matches_expected(record, expected) {
                            "registered"
                        } else {
                            "registration_conflict"
                        };
                        Some(json!({"state": state, "error": Value::Null}))
                    }
                    _ => None,
                }
            } else {
                None
            }
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "device_mcp_policy_tests.rs"]
mod tests;
