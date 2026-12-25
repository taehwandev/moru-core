//! owner: PathClaimCliPolicy; allowed imports: serde_json and crate::python_text::PythonText;
//! forbidden imports: filesystem, process, environment, clocks, shells or state writers;
//! callers/tests: path_claim_policy.rs, scripts/path_claims.py, path_claim_policy_tests.rs, test_path_claims_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_path_claims tests.test_path_claims_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Value};

const CLAIM_FLAGS: &[&str] = &[
    "--help",
    "--project",
    "--holder",
    "--path",
    "--ttl",
    "--wait",
];
const RELEASE_FLAGS: &[&str] = &["--help", "--project", "--holder", "--path", "--all"];
const STATUS_FLAGS: &[&str] = &["--help", "--project", "--holder", "--json"];
const RECORD_FLAGS: &[&str] = &["--help", "--project", "--holder", "--files", "--from-hook"];
const CHECK_FLAGS: &[&str] = &[
    "--help",
    "--project",
    "--holder",
    "--files",
    "--json",
    "--since",
];

pub(super) struct PathClaimCliPolicy;

enum FlagMatch {
    Unique(&'static str),
    Ambiguous,
    None,
}

impl PathClaimCliPolicy {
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
        if argv[0] == "-h" || (argv[0].len() >= 3 && "--help".starts_with(argv[0])) {
            return Some(cli_reply("help", 0, None, None));
        }
        if argv[0].starts_with("-h") || argv[0].starts_with("--help=") {
            return Some(cli_err("ignored_argument", "-h/--help"));
        }
        let command = argv[0];
        let flags = match command {
            "claim" => CLAIM_FLAGS,
            "release" => RELEASE_FLAGS,
            "status" => STATUS_FLAGS,
            "record" => RECORD_FLAGS,
            "check" => CHECK_FLAGS,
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
        "status": status, "command": Value::Null, "project": Value::Null, "holder": Value::Null,
        "paths": [], "all": false, "ttl": 1800, "wait": 0.0, "json": false, "files": [],
        "from_hook": false, "since": Value::Null, "record_missing_target": false,
        "exit_code": exit_code, "error_kind": kind, "error_detail": detail,
    })
}

fn cli_err(kind: &str, detail: &str) -> Value {
    cli_reply("error", 2, Some(kind), Some(detail))
}

fn parse_py_int(raw: &str) -> Option<Result<i64, ()>> {
    let trimmed = raw.trim_matches(PythonText::whitespace);
    if trimmed.is_empty() || trimmed.contains('_') || !trimmed.is_ascii() {
        return if trimmed.is_empty() {
            Some(Err(()))
        } else {
            None
        };
    }
    match trimmed.parse::<i64>() {
        Ok(val) => Some(Ok(val)),
        Err(_) => {
            let digits = trimmed.strip_prefix(['+', '-']).unwrap_or(trimmed);
            if !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit()) {
                None
            } else {
                Some(Err(()))
            }
        }
    }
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
    let (mut project, mut holder, mut since) = (None, None, None);
    let (mut paths, mut files, mut extras) = (Vec::new(), Vec::new(), Vec::new());
    let (mut all, mut as_json, mut from_hook) = (false, false, false);
    let (mut ttl, mut wait) = (1800i64, 0.0f64);
    let (mut after_dd, mut idx) = (false, 0usize);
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
            return Some(cli_err("ignored_argument", "-h/--help"));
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
            FlagMatch::Unique(flag @ ("--all" | "--json" | "--from-hook")) => {
                if inline.is_some() {
                    return Some(cli_err("ignored_argument", flag));
                }
                match flag {
                    "--all" => all = true,
                    "--json" => as_json = true,
                    "--from-hook" => from_hook = true,
                    _ => {}
                }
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
                    "--project" => project = Some(value),
                    "--holder" => holder = Some(value),
                    "--path" => paths.push(value),
                    "--since" => since = Some(value),
                    "--ttl" => match parse_py_int(value)? {
                        Ok(v) => ttl = v,
                        Err(()) => return Some(cli_err("invalid_int", "--ttl")),
                    },
                    "--wait" => match parse_py_float(value)? {
                        Ok(v) => wait = v,
                        Err(()) => return Some(cli_err("invalid_float", "--wait")),
                    },
                    _ => {}
                }
            }
        }
    }
    if command == "release" && all && !paths.is_empty() {
        return Some(cli_err("mutually_exclusive", "--all/--path"));
    }
    let mut missing = Vec::new();
    if command != "record" && project.is_none() {
        missing.push("--project");
    }
    if command == "claim" && paths.is_empty() {
        missing.push("--path");
    }
    if !missing.is_empty() {
        return Some(cli_err("missing_required", &missing.join(", ")));
    }
    if command == "release" && !all && paths.is_empty() {
        return Some(cli_err("missing_required_group", "--path/--all"));
    }
    if !extras.is_empty() {
        return Some(cli_err("unrecognized_arguments", &extras.join(" ")));
    }
    let record_missing_target =
        command == "record" && !from_hook && (project.is_none() || files.is_empty());
    Some(json!({
        "status": "ok", "command": command, "project": project, "holder": holder,
        "paths": paths, "all": all, "ttl": ttl, "wait": wait, "json": as_json,
        "files": files, "from_hook": from_hook, "since": since,
        "record_missing_target": record_missing_target,
        "exit_code": 0, "error_kind": Value::Null, "error_detail": Value::Null,
    }))
}
