//! owner: JudgeServicePolicy; allowed imports: serde_json, std::path;
//! forbidden imports: filesystem reads/writes, network, subprocesses, environment, or clocks;
//! callers/tests: scripts/page_verify/judge_service.py, judge_service_policy_tests.rs, test_judge_service_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_page_verify tests.test_judge_service_policy_native.

use serde_json::{json, Map, Value};
use std::path::Path;

const ARCHIVE_MIN_ROWS: u64 = 1024;
const ARCHIVE_MAX_ROWS: u64 = 4096;
const MAX_KEY_CHARS: usize = 200;
const MAX_ERROR_CHARS: usize = 200;

pub(super) struct JudgeServicePolicy;

impl JudgeServicePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "judge-service-cli-parse" => parse_cli(payload),
            "judge-service-request-guard" => request_guard(payload),
            "judge-service-state-policy" => state_policy(payload),
            "judge-service-response-policy" => response_policy(payload),
            _ => None,
        }
    }
}

fn str_list<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Vec<&'a str>> {
    obj.get(key)?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect()
}

fn cli_empty(status: &str, action: &str, error: Option<String>) -> Option<Value> {
    Some(json!({
        "status": status, "action": action, "token_file": Value::Null,
        "port": Value::Null, "keep_dir": Value::Null, "bind": Value::Null, "error": error,
    }))
}

fn parse_cli(payload: &Value) -> Option<Value> {
    let argv = str_list(payload.as_object()?, "argv")?;
    let (mut token_file, mut keep_dir) = (None, None);
    let (mut port, mut bind, mut idx) = (8765i64, "127.0.0.1", 0usize);
    while idx < argv.len() {
        let tok = argv[idx];
        if tok == "-h" || tok == "--help" {
            return cli_empty("help", "help", None);
        }
        let (flag, inline) = tok
            .split_once('=')
            .map_or((tok, None), |(f, v)| (f, Some(v)));
        if !matches!(flag, "--token-file" | "--port" | "--keep-dir" | "--bind") {
            return cli_empty(
                "error",
                "unrecognized_option",
                Some(format!("unrecognized arguments: {}", argv[idx..].join(" "))),
            );
        }
        let val = match inline {
            Some(v) => {
                idx += 1;
                v
            }
            None => {
                let Some(&next) = argv.get(idx + 1) else {
                    return cli_empty(
                        "error",
                        "missing_value",
                        Some(format!("argument {flag}: expected one argument")),
                    );
                };
                idx += 2;
                next
            }
        };
        match flag {
            "--token-file" => token_file = Some(val),
            "--keep-dir" => keep_dir = Some(val),
            "--bind" => bind = val,
            "--port" => {
                let Ok(parsed) = val.trim().parse::<i64>() else {
                    return cli_empty(
                        "error",
                        "invalid_port",
                        Some(format!("argument --port: invalid int value: '{val}'")),
                    );
                };
                if !(0..=65535).contains(&parsed) {
                    return cli_empty(
                        "error",
                        "invalid_port",
                        Some("argument --port: must be between 0 and 65535".into()),
                    );
                }
                port = parsed;
            }
            _ => {}
        }
    }
    Some(json!({
        "status": "ok",
        "action": "run",
        "token_file": token_file,
        "port": port,
        "keep_dir": keep_dir,
        "bind": bind,
        "error": Value::Null,
    }))
}

fn request_guard(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let auth_matched = obj.get("auth_matched")?.as_bool()?;
    let content_length = match obj.get("content_length") {
        None | Some(Value::Null) => None,
        Some(v) => Some(v.as_i64()?),
    };
    let path = obj.get("path")?.as_str()?;
    let max_body = obj.get("max_body_bytes")?.as_i64().filter(|&n| n > 0)?;

    if !auth_matched {
        return Some(json!({
            "allowed": false, "status": 401, "error": "unauthorized", "route": Value::Null,
        }));
    }
    if !content_length.is_some_and(|n| n > 0 && n <= max_body) {
        return Some(json!({
            "allowed": false, "status": 413, "error": "body size not accepted", "route": Value::Null,
        }));
    }
    let route = match path {
        "/derive" => "derive",
        "/judge" => "judge",
        "/state" => "state",
        _ => {
            return Some(json!({
                "allowed": false, "status": 404, "error": "unknown path", "route": Value::Null,
            }));
        }
    };
    Some(json!({
        "allowed": true, "status": 200, "error": Value::Null, "route": route,
    }))
}

fn state_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let op = match obj.get("op") {
        None | Some(Value::Null) => "",
        Some(v) => v.as_str()?,
    };
    let raw_key = obj.get("raw_key")?.as_str()?;
    let value_is_null = obj.get("value_is_null")?.as_bool()?;
    let value_is_dict = obj.get("value_is_dict")?.as_bool()?;
    let key_exists = obj.get("key_exists")?.as_bool()?;
    let state_len = obj.get("state_len")?.as_u64()?;
    let max_keys = obj.get("max_keys")?.as_u64().filter(|&n| n > 0)?;

    let key: String = raw_key.chars().take(MAX_KEY_CHARS).collect();
    if op == "put" {
        let action = if value_is_null {
            "delete"
        } else if value_is_dict && (key_exists || state_len < max_keys) {
            "set"
        } else {
            "noop"
        };
        return Some(json!({
            "key": key, "action": action, "response_status": 200, "response_kind": "ok",
        }));
    }
    Some(json!({
        "key": key, "action": "get", "response_status": 200, "response_kind": "value",
    }))
}

fn response_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "keep_plan" => {
            let names = str_list(obj, "image_names")?;
            let items_count = obj.get("items_count")?.as_u64()?;
            let results_count = obj.get("results_count")?.as_u64()?;
            let mut safe_images = Vec::with_capacity(names.len());
            let mut rejected_images = Vec::new();
            for raw in names {
                let safe = Path::new(raw)
                    .file_name()
                    .and_then(|s| s.to_str())
                    .filter(|s| !s.is_empty() && *s != "." && *s != "..");
                match safe {
                    Some(name) => safe_images.push(name),
                    None => rejected_images.push(raw),
                }
            }
            Some(json!({
                "safe_images": safe_images,
                "rejected_images": rejected_images,
                "items_archive_eligible": (ARCHIVE_MIN_ROWS..=ARCHIVE_MAX_ROWS).contains(&items_count),
                "results_archive_eligible": (ARCHIVE_MIN_ROWS..=ARCHIVE_MAX_ROWS).contains(&results_count),
            }))
        }
        "error_response" => {
            let error_type = obj.get("error_type")?.as_str()?;
            let msg: String = obj
                .get("error_message")?
                .as_str()?
                .chars()
                .take(MAX_ERROR_CHARS)
                .collect();
            Some(json!({
                "status": 500,
                "body": {"error": format!("{error_type}: {msg}")},
            }))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "judge_service_policy_tests.rs"]
mod tests;
