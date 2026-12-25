//! owner: ClaudeStatuslinePolicy; allowed imports: serde_json, crate::python_text::PythonText, crate::statusline::Renderer;
//! forbidden imports: filesystem reads/writes, network, subprocesses, environment, or clocks;
//! callers/tests: scripts/claude_statusline.py, scripts/support/claude_setup.py, claude_statusline_policy_tests.rs, test_claude_statusline_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_claude_statusline tests.test_statusline tests.test_claude_statusline_policy_native.

use crate::python_text::PythonText;
use crate::statusline::Renderer;
use serde_json::{json, Value};

const STATUSLINE_MARKER: &str = "MORU_STATUSLINE=1 ";
const CHAIN_SEPARATOR: &str = " --chain ";
const MAX_UNWRAP_DEPTH: usize = 64;

pub(super) struct ClaudeStatuslinePolicy;

impl ClaudeStatuslinePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "claude-statusline-render-policy" => render_policy(payload),
            "claude-statusline-merge-policy" => merge_policy(payload),
            "claude-statusline-cli-policy" => cli_policy(payload),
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

    // Claude Code's settings.json statusLine entry carries only type and command
    // (never an AGY-only enabled key).
    Some(json!({
        "status": status,
        "should_write": should_write,
        "desired_command": &desired,
        "chained_command": chained,
        "entry": {
            "type": "command",
            "command": &desired,
        },
    }))
}

fn is_chain_flag(flag: &str) -> bool {
    flag.len() >= 3 && "--chain".starts_with(flag)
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
                    if !PythonText::ordinary_option_value(next) {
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
#[path = "claude_statusline_policy_tests.rs"]
mod tests;
