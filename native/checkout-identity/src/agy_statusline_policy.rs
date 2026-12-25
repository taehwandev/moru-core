//! owner: AgyStatuslinePolicy; allowed imports: serde_json, crate::statusline::Renderer;
//! forbidden imports: filesystem reads/writes, network, subprocesses, environment, or clocks;
//! callers/tests: scripts/agy_statusline.py, scripts/support/statusline.py, scripts/support/agy_setup.py, agy_statusline_policy_tests.rs, test_agy_statusline_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agy_statusline tests.test_statusline tests.test_agy_statusline_policy_native.

use crate::statusline::Renderer;
use serde_json::{json, Value};

const STATUSLINE_MARKER: &str = "MORU_STATUSLINE=1 ";
const CHAIN_SEPARATOR: &str = " --chain ";
const MAX_UNWRAP_DEPTH: usize = 64;

pub(super) struct AgyStatuslinePolicy;

impl AgyStatuslinePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "agy-statusline-render-policy" => render_policy(payload),
            "agy-statusline-merge-policy" => merge_policy(payload),
            "agy-statusline-cli-policy" => cli_policy(payload),
            _ => None,
        }
    }
}

fn render_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let payload_text = obj.get("payload_text")?.as_str()?;
    let home = obj.get("home")?.as_str()?;
    let color = obj.get("color")?.as_bool()?;
    let chained = obj.get("chained_output")?.as_str()?;
    let mine = Renderer::render(payload_text, home, color)?;
    let line = match (mine.is_empty(), chained.is_empty()) {
        (true, true) => String::new(),
        (false, true) => mine.clone(),
        (true, false) => chained.to_owned(),
        (false, false) => format!("{mine}  {chained}"),
    };
    Some(json!({
        "mine": mine,
        "line": line,
    }))
}

fn is_managed(command: &str) -> bool {
    command.starts_with(STATUSLINE_MARKER)
}

fn unquote_single(value: &str) -> String {
    if value.len() >= 2 && value.starts_with('\'') && value.ends_with('\'') {
        value[1..value.len() - 1].replace("'\\''", "'")
    } else {
        value.to_owned()
    }
}

fn quote_single(value: &str) -> String {
    format!("'{}'", value.replace('\'', "'\\''"))
}

fn chained_command(command: &str) -> String {
    let Some(index) = command.find(CHAIN_SEPARATOR) else {
        return String::new();
    };
    let tail = Renderer::strip(&command[index + CHAIN_SEPARATOR.len()..]);
    unquote_single(tail)
}

fn merge_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let command = obj.get("command")?.as_str()?;
    let dry_run = obj.get("dry_run")?.as_bool()?;
    let existing = obj.get("existing_statusline")?;

    let existing_command = match existing.as_object() {
        Some(map) => {
            let kind = match map.get("type") {
                None | Some(Value::Null) => "",
                Some(v) => v.as_str()?,
            };
            if kind == "command" {
                match map.get("command") {
                    None | Some(Value::Null) => "",
                    Some(v) => v.as_str()?,
                }
            } else {
                ""
            }
        }
        None => "",
    };

    let mut chained = if is_managed(existing_command) {
        chained_command(existing_command)
    } else {
        existing_command.to_owned()
    };
    let mut depth = 0usize;
    while is_managed(&chained) {
        if depth >= MAX_UNWRAP_DEPTH {
            return None;
        }
        chained = chained_command(&chained);
        depth += 1;
    }

    let desired = if Renderer::strip(&chained).is_empty() {
        command.to_owned()
    } else {
        format!("{command} --chain {}", quote_single(&chained))
    };

    let (status, should_write) = if existing_command == desired {
        ("ok", false)
    } else if dry_run {
        ("would_update", false)
    } else {
        ("installed", true)
    };

    Some(json!({
        "status": status,
        "should_write": should_write,
        "desired_command": &desired,
        "chained_command": chained,
        "entry": {
            "type": "command",
            "command": &desired,
            "enabled": true,
        },
    }))
}

fn is_chain_flag(flag: &str) -> bool {
    flag.len() >= 3 && "--chain".starts_with(flag)
}

fn is_dash_value(value: &str) -> bool {
    if value == "-" {
        return true;
    }
    let Some(rest) = value.strip_prefix('-') else {
        return false;
    };
    !rest.is_empty()
        && rest.chars().any(char::is_numeric)
        && rest.chars().all(|c| c == '.' || c.is_numeric())
}

fn cli_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "parse_chain" => {
            let raw = obj.get("argv")?.as_array()?;
            let mut argv = Vec::with_capacity(raw.len());
            for item in raw {
                argv.push(item.as_str()?);
            }
            let mut chain = "";
            let mut index = 0usize;
            while index < argv.len() {
                let token = argv[index];
                if let Some((flag, inline)) = token.split_once('=') {
                    if is_chain_flag(flag) {
                        chain = inline;
                        index += 1;
                        continue;
                    }
                    return Some(json!({"parsed": false, "chain": Value::Null}));
                }
                if is_chain_flag(token) {
                    let Some(&next) = argv.get(index + 1) else {
                        return Some(json!({"parsed": false, "chain": Value::Null}));
                    };
                    if next.starts_with('-') && !is_dash_value(next) {
                        return Some(json!({"parsed": false, "chain": Value::Null}));
                    }
                    chain = next;
                    index += 2;
                    continue;
                }
                return Some(json!({"parsed": false, "chain": Value::Null}));
            }
            Some(json!({"parsed": true, "chain": chain}))
        }
        "color_enabled" => {
            let no_color = obj.get("no_color")?.as_str()?;
            Some(json!({"color": Renderer::strip(no_color).is_empty()}))
        }
        "output_plan" => {
            let line = obj.get("line")?.as_str()?;
            Some(json!({
                "write_stdout": !line.is_empty(),
                "exit_code": 0,
            }))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "agy_statusline_policy_tests.rs"]
mod tests;
