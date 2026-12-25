//! owner: CodexStatuslinePolicy; allowed imports: serde_json, std::path::Path;
//! forbidden imports: filesystem reads/writes, network, subprocesses, environment, or clocks;
//! callers/tests: scripts/support/codex_statusline_setup.py, codex_statusline_policy_tests.rs, test_codex_statusline_setup_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_codex_statusline_setup tests.test_codex_statusline_setup_policy_native.

use serde_json::{json, Value};
use std::path::Path;

const USAGE: &str = "usage: moru-hook codex-statusline-setup\n";
const APPLY_AMBIGUOUS: &str = "native Codex statusline apply outcome could not be determined";

pub(super) struct CodexStatuslinePolicy;

impl CodexStatuslinePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "codex-statusline-setup-plan" => setup_plan(payload),
            "codex-statusline-merge-policy" => merge_policy(payload),
            "codex-statusline-cli-report" => cli_report(payload),
            _ => None,
        }
    }
}

fn setup_plan(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "delegate_home" => {
            let home = obj.get("home")?.as_str()?;
            let target = obj.get("target")?.as_str()?;
            let dry_run = obj.get("dry_run")?.as_bool()?;
            let home_path = Path::new(home);
            let delegate = !home.is_empty()
                && !home.contains('\0')
                && !target.contains('\0')
                && home_path.is_absolute()
                && Path::new(target) == home_path.join(".codex").join("config.toml");
            let operation = if delegate {
                Some(if dry_run {
                    "codex-status-line-plan"
                } else {
                    "codex-status-line-apply"
                })
            } else {
                None
            };
            Some(json!({"delegate": delegate, "operation": operation}))
        }
        "validate_setup_reply" => {
            let dry_run = obj.get("dry_run")?.as_bool()?;
            let reply = obj.get("reply")?;
            let changed = if dry_run { "would_update" } else { "installed" };
            let valid_status = reply
                .as_object()
                .filter(|m| m.len() == 1)
                .and_then(|m| m.get("status")?.as_str())
                .filter(|&s| s == "ok" || s == "missing" || s == changed);
            if let Some(status) = valid_status {
                return Some(json!({
                    "action": "return",
                    "status": status,
                    "error": Value::Null,
                }));
            }
            if !dry_run {
                return Some(json!({
                    "action": "raise_os_error",
                    "status": Value::Null,
                    "error": APPLY_AMBIGUOUS,
                }));
            }
            Some(json!({
                "action": "fallback",
                "status": Value::Null,
                "error": Value::Null,
            }))
        }
        _ => None,
    }
}

fn merge_policy(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "validate_merge_reply" => {
            let original = obj.get("original_text")?.as_str()?;
            let reply = obj.get("reply")?;
            let valid_status = reply.as_object().filter(|m| m.len() == 2).and_then(|m| {
                let status = m.get("status")?.as_str()?;
                let text = m.get("text")?.as_str()?;
                if !matches!(status, "ok" | "missing" | "changed") {
                    return None;
                }
                if (status == "changed") != (text != original) {
                    return None;
                }
                Some(status)
            });
            Some(json!({
                "valid": valid_status.is_some(),
                "status": valid_status,
            }))
        }
        "write_transition" => {
            let status = obj.get("merge_status")?.as_str()?;
            let dry_run = obj.get("dry_run")?.as_bool()?;
            match (status, dry_run) {
                ("changed", true) => {
                    Some(json!({"should_write": false, "final_status": "would_update"}))
                }
                ("changed", false) => {
                    Some(json!({"should_write": true, "final_status": "installed"}))
                }
                ("ok" | "missing", _) => {
                    Some(json!({"should_write": false, "final_status": status}))
                }
                _ => None,
            }
        }
        _ => None,
    }
}

fn cli_report(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "cli_args" => {
            let raw_args = obj.get("args")?.as_array()?;
            let mut args = Vec::with_capacity(raw_args.len());
            for item in raw_args {
                args.push(item.as_str()?);
            }
            if args.is_empty() {
                return Some(json!({
                    "action": "run",
                    "exit_code": 0,
                    "stdout": Value::Null,
                    "stderr": Value::Null,
                }));
            }
            if args.len() == 1 && matches!(args[0], "--help" | "-h") {
                return Some(json!({
                    "action": "help",
                    "exit_code": 0,
                    "stdout": USAGE,
                    "stderr": Value::Null,
                }));
            }
            Some(json!({
                "action": "usage_error",
                "exit_code": 2,
                "stdout": Value::Null,
                "stderr": USAGE,
            }))
        }
        "format_result" => {
            let status = obj.get("status")?.as_str()?;
            if !matches!(status, "installed" | "ok" | "missing" | "would_update") {
                return None;
            }
            let target = obj.get("target")?.as_str()?;
            let exit_code = if matches!(status, "installed" | "ok") {
                0
            } else {
                1
            };
            Some(json!({
                "stdout_line": format!("Codex quota status line: {status} ({target})"),
                "exit_code": exit_code,
            }))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "codex_statusline_policy_tests.rs"]
mod tests;
