//! owner: LiveDeviceCliPolicy; allowed imports: serde_json and crate::python_text::PythonText;
//! forbidden imports: filesystem, process, environment, clocks, device commands or state writers;
//! callers/tests: live_device_policy.rs, scripts/live_device.py, live_device_policy_tests.rs, test_live_device_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_live_device tests.test_live_device_arm tests.test_live_device_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Value};

const STATUS_FLAGS: &[&str] = &["--help", "--project", "--json"];
const CHECK_FLAGS: &[&str] = &["--help", "--project", "--json", "--files", "--since"];
const START_FLAGS: &[&str] = &[
    "--help",
    "--project",
    "--json",
    "--platform",
    "--wait",
    "--link",
];
const OPEN_FLAGS: &[&str] = &["--help", "--project", "--json", "--link"];
const STOP_FLAGS: &[&str] = &["--help", "--project", "--json"];

enum FlagMatch {
    Unique(&'static str),
    Ambiguous,
    None,
}

pub(super) struct LiveDeviceCliPolicy;

impl LiveDeviceCliPolicy {
    pub(super) fn parse(payload: &Value) -> Option<Value> {
        let argv = payload
            .as_object()?
            .get("argv")?
            .as_array()?
            .iter()
            .map(Value::as_str)
            .collect::<Option<Vec<&str>>>()?;
        if argv.is_empty() {
            return Some(cli_err("missing_command", "command"));
        }
        if argv[0] == "--" {
            return None;
        }
        if argv[0] == "-h" || (argv[0].len() >= 3 && "--help".starts_with(argv[0])) {
            return Some(cli_reply("help", 0, None, None));
        }
        if argv[0].starts_with("-h") {
            return None;
        }
        if let Some((head, _)) = argv[0].split_once('=') {
            if head.len() >= 3 && "--help".starts_with(head) {
                return Some(cli_err("ignored_argument", "-h/--help"));
            }
        }
        let command = argv[0];
        let flags = match command {
            "status" => STATUS_FLAGS,
            "check" => CHECK_FLAGS,
            "start" => START_FLAGS,
            "open" => OPEN_FLAGS,
            "stop" => STOP_FLAGS,
            _ => return Some(cli_err("invalid_command", command)),
        };
        parse_subcommand(command, flags, &argv[1..])
    }
}

fn match_flag(name: &str, flags: &[&'static str]) -> FlagMatch {
    if name.len() < 3 || !name.starts_with("--") {
        return FlagMatch::None;
    }
    if let Some(&exact) = flags.iter().find(|&&flag| flag == name) {
        return FlagMatch::Unique(exact);
    }
    let mut matched = None;
    for &flag in flags {
        if flag.starts_with(name) {
            if matched.is_some() {
                return FlagMatch::Ambiguous;
            }
            matched = Some(flag);
        }
    }
    matched.map_or(FlagMatch::None, FlagMatch::Unique)
}

fn cli_reply(status: &str, exit_code: i64, kind: Option<&str>, detail: Option<&str>) -> Value {
    json!({
        "status": status, "command": Value::Null, "project": ".", "json": false,
        "files": [], "since": Value::Null, "platform": Value::Null, "wait": 300.0,
        "link": Value::Null, "exit_code": exit_code, "error_kind": kind, "error_detail": detail,
    })
}

fn cli_err(kind: &str, detail: &str) -> Value {
    cli_reply("error", 2, Some(kind), Some(detail))
}

fn parse_py_float(raw: &str) -> Option<Result<f64, ()>> {
    let trimmed = raw.trim_matches(PythonText::whitespace);
    if trimmed.is_empty() {
        return Some(Err(()));
    }
    if trimmed.contains('_') || !trimmed.is_ascii() {
        return None;
    }
    let lower = trimmed.to_ascii_lowercase();
    if lower.contains("inf") || lower.contains("nan") {
        return None;
    }
    match trimmed.parse::<f64>() {
        Ok(val) if val.is_finite() => Some(Ok(val)),
        Ok(_) => None,
        Err(_) => Some(Err(())),
    }
}

fn parse_subcommand(command: &str, flags: &[&'static str], rest: &[&str]) -> Option<Value> {
    let (mut project, mut since, mut platform, mut link) = (".", None, None, None);
    let (mut files, mut extras) = (Vec::new(), Vec::new());
    let (mut as_json, mut wait, mut after_dd, mut idx) = (false, 300.0f64, false, 0usize);
    while idx < rest.len() {
        let token = rest[idx];
        idx += 1;
        if after_dd {
            extras.push(token);
            continue;
        }
        if token == "--" {
            after_dd = true;
            continue;
        }
        if token == "-h" {
            return Some(cli_reply("help", 0, None, None));
        }
        if token.starts_with("-h") {
            return None;
        }
        let (name, inline) = token
            .split_once('=')
            .map_or((token, None), |(k, v)| (k, Some(v)));
        match match_flag(name, flags) {
            FlagMatch::Ambiguous => return Some(cli_err("ambiguous_option", name)),
            FlagMatch::None => extras.push(token),
            FlagMatch::Unique("--help") => {
                return Some(if inline.is_some() {
                    cli_err("ignored_argument", "-h/--help")
                } else {
                    cli_reply("help", 0, None, None)
                });
            }
            FlagMatch::Unique("--json") => {
                if inline.is_some() {
                    return Some(cli_err("ignored_argument", "--json"));
                }
                as_json = true;
            }
            FlagMatch::Unique("--files") => {
                let mut collected = Vec::new();
                if let Some(v) = inline {
                    collected.push(v);
                } else {
                    while idx < rest.len() && PythonText::ordinary_option_value(rest[idx]) {
                        collected.push(rest[idx]);
                        idx += 1;
                    }
                }
                if collected.is_empty() {
                    return Some(cli_err("expected_argument", "--files"));
                }
                files = collected;
            }
            FlagMatch::Unique(flag) => {
                let value = match inline {
                    Some(v) => v,
                    None if idx < rest.len() && PythonText::ordinary_option_value(rest[idx]) => {
                        let v = rest[idx];
                        idx += 1;
                        v
                    }
                    None => return Some(cli_err("expected_argument", flag)),
                };
                match flag {
                    "--project" => project = value,
                    "--since" => since = Some(value),
                    "--link" => link = Some(value),
                    "--platform" => {
                        if !matches!(value, "android" | "ios") {
                            return Some(cli_err("invalid_choice", "--platform"));
                        }
                        platform = Some(value);
                    }
                    "--wait" => match parse_py_float(value)? {
                        Ok(v) => wait = v,
                        Err(()) => return Some(cli_err("invalid_float", "--wait")),
                    },
                    _ => {}
                }
            }
        }
    }
    if command == "open" && link.is_none() {
        return Some(cli_err("missing_required", "--link"));
    }
    if !extras.is_empty() {
        return Some(cli_err("unrecognized_arguments", &extras.join(" ")));
    }
    Some(json!({
        "status": "ok", "command": command, "project": project, "json": as_json,
        "files": files, "since": since, "platform": platform, "wait": wait, "link": link,
        "exit_code": 0, "error_kind": Value::Null, "error_detail": Value::Null,
    }))
}
