//! owner: AgentEntryCliPolicy; allowed imports: crate::python_text::PythonText and serde_json;
//! forbidden imports: filesystem, process, environment, clocks, or registry I/O;
//! callers/tests: native/checkout-identity/src/completion_process.rs, scripts/agent-entry.py, agent_entry_cli_policy_tests.rs, tests/test_agent_entry_phase2_native.py;
//! verification: rustfmt --check and focused Python unittest suites.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};

const ENTRY_FLAGS: &[&str] = &[
    "--help",
    "--request",
    "--cwd",
    "--runtime",
    "--command",
    "--registry",
    "--search-root",
    "--max-depth",
    "--include-default-search-roots",
    "--no-default-search-roots",
    "--format",
];
const RUNTIMES: &[&str] = &["codex", "claude", "antigravity", "grok", "generic"];
const FORMATS: &[&str] = &["text", "json"];

pub(super) struct AgentEntryCliPolicy;

impl AgentEntryCliPolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("mode")?.as_str()? {
            "parse_cli" => parse_cli(obj),
            "exit_and_output_plan" => exit_and_output_plan(obj),
            _ => None,
        }
    }
}

enum FlagMatch {
    None,
    Unique(&'static str),
    Ambiguous(Vec<&'static str>),
}

fn match_flag(name: &str) -> FlagMatch {
    if name.len() < 3 || !name.starts_with("--") {
        return FlagMatch::None;
    }
    let hits: Vec<&'static str> = ENTRY_FLAGS
        .iter()
        .copied()
        .filter(|flag| flag.starts_with(name))
        .collect();
    match hits.len() {
        0 => FlagMatch::None,
        1 => FlagMatch::Unique(hits[0]),
        _ => FlagMatch::Ambiguous(hits),
    }
}

fn cli_reply(status: &str, code: i64, kind: Option<&str>, detail: Option<&str>) -> Value {
    json!({
        "status": status,
        "request": Value::Null,
        "cwd": Value::Null,
        "runtime": Value::Null,
        "command": Value::Null,
        "registry": Value::Null,
        "search_roots": [],
        "max_depth": 2,
        "include_default_search_roots": false,
        "format": Value::Null,
        "exit_code": code,
        "error_kind": kind,
        "error_detail": detail,
    })
}

fn cli_err(kind: &str, detail: &str) -> Value {
    cli_reply("error", 2, Some(kind), Some(detail))
}

struct ParsedCli<'a> {
    request: Option<&'a str>,
    cwd: &'a str,
    runtime: &'a str,
    command: &'a str,
    registry: Option<&'a str>,
    search_roots: Vec<&'a str>,
    max_depth: i64,
    include_default: bool,
    no_default: bool,
    fmt: &'a str,
}

fn apply_cli_flag<'a>(state: &mut ParsedCli<'a>, flag: &str, value: &'a str) -> Option<Value> {
    match flag {
        "--request" => state.request = Some(value),
        "--cwd" => state.cwd = value,
        "--runtime" => {
            if !RUNTIMES.contains(&value) {
                return Some(cli_err("invalid_choice", "--runtime"));
            }
            state.runtime = value;
        }
        "--command" => state.command = value,
        "--registry" => state.registry = Some(value),
        "--search-root" => state.search_roots.push(value),
        "--max-depth" => {
            let Ok(parsed) = value.trim().parse::<i64>() else {
                return Some(cli_err("invalid_int", "--max-depth"));
            };
            state.max_depth = parsed;
        }
        "--format" => {
            if !FORMATS.contains(&value) {
                return Some(cli_err("invalid_choice", "--format"));
            }
            state.fmt = value;
        }
        _ => {}
    }
    None
}

fn parse_cli(obj: &Map<String, Value>) -> Option<Value> {
    let argv: Vec<&str> = obj
        .get("argv")?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<_>>>()?;
    let default_cwd = obj.get("default_cwd")?.as_str()?;

    let mut state = ParsedCli {
        request: None,
        cwd: default_cwd,
        runtime: "generic",
        command: "task",
        registry: None,
        search_roots: Vec::new(),
        max_depth: 2,
        include_default: false,
        no_default: false,
        fmt: "text",
    };
    let mut extras: Vec<&str> = Vec::new();
    let mut after_dd = false;
    let mut idx = 0usize;

    while idx < argv.len() {
        let token = argv[idx];
        idx += 1;
        if after_dd || token == "--" {
            after_dd = true;
            extras.push(token);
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
        match match_flag(name) {
            FlagMatch::Ambiguous(hits) => {
                return Some(cli_err("ambiguous_option", &hits.join(", ")));
            }
            FlagMatch::None => extras.push(token),
            FlagMatch::Unique("--help") => {
                return Some(if inline.is_some() {
                    cli_err("ignored_argument", "-h/--help")
                } else {
                    cli_reply("help", 0, None, None)
                });
            }
            FlagMatch::Unique(
                flag @ ("--include-default-search-roots" | "--no-default-search-roots"),
            ) => {
                if inline.is_some() {
                    return Some(cli_err("ignored_argument", flag));
                }
                if flag == "--include-default-search-roots" {
                    state.include_default = true;
                } else {
                    state.no_default = true;
                }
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
                if let Some(err) = apply_cli_flag(&mut state, flag, value) {
                    return Some(err);
                }
            }
        }
    }

    if state.request.is_none() {
        return Some(cli_err("missing_required", "--request"));
    }
    if !extras.is_empty() {
        return Some(cli_err("unrecognized_arguments", &extras.join(" ")));
    }
    Some(json!({
        "status": "ok",
        "request": state.request,
        "cwd": state.cwd,
        "runtime": state.runtime,
        "command": state.command,
        "registry": state.registry,
        "search_roots": state.search_roots,
        "max_depth": state.max_depth,
        "include_default_search_roots": state.include_default && !state.no_default,
        "format": state.fmt,
        "exit_code": 0,
        "error_kind": Value::Null,
        "error_detail": Value::Null,
    }))
}

fn exit_and_output_plan(obj: &Map<String, Value>) -> Option<Value> {
    let status = obj.get("status")?.as_str()?;
    let runtime = obj.get("runtime")?.as_str()?;
    let selected_path = match obj.get("selected_path") {
        None | Some(Value::Null) => None,
        Some(Value::String(s)) => Some(s.as_str()),
        _ => return None,
    };
    let fmt = obj.get("format")?.as_str()?;
    let native_text = match obj.get("native_report_text") {
        None | Some(Value::Null) => None,
        Some(Value::String(s)) => Some(s.as_str()),
        _ => return None,
    };
    let exit_code = match status {
        "selected" => 0,
        "ambiguous" => 2,
        _ => 3,
    };
    if fmt == "json" {
        return Some(json!({
            "exit_code": exit_code,
            "output_mode": "json",
            "use_native_text": false,
        }));
    }
    let expected_header = format!("status: {status}\nruntime: {runtime}");
    let header_ok = native_text.is_some_and(|text| {
        let starts = text == expected_header
            || text
                .strip_prefix(&expected_header)
                .is_some_and(|rest| rest.starts_with('\n'));
        let project_ok = match (status, selected_path) {
            ("selected", Some(path)) => text.contains(&format!("\nproject: {path}")),
            _ => true,
        };
        starts && project_ok
    });
    Some(json!({
        "exit_code": exit_code,
        "output_mode": if header_ok { "native_text" } else { "fallback_text" },
        "use_native_text": header_ok,
    }))
}

#[cfg(test)]
#[path = "agent_entry_cli_policy_tests.rs"]
mod tests;
