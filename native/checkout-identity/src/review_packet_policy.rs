//! owner: review-packet input/check validation, static path/secret disclosure guard, and CLI findings-unwrap/error-redaction policy.
//! allowed imports: serde_json, std::collections::HashSet, and crate::python_text::PythonText.
//! forbidden imports: filesystem, git execution, environment reads, credentials, clocks, and writes.
//! callers/tests: completion_process, agent_review_packet, review_packet_policy_tests, and test_agent_review_packet_policy_native.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

use crate::python_text::PythonText;
use serde_json::{json, Value};
use std::collections::HashSet;

const MAX_FILES: usize = 25;
const MAX_CHECKS: usize = 50;
const MAX_FIELD: usize = 300;
const MIN_BYTES: i64 = 2048;
const MAX_BYTES: i64 = 1024 * 1024;
const SECRET_NAMES: &[&str] = &[
    ".netrc",
    ".npmrc",
    ".pypirc",
    "credentials",
    "credentials.json",
    "id_rsa",
    "id_ed25519",
];
const SECRET_SUFFIXES: &[&str] = &[".env", ".pem", ".key", ".p12", ".pfx", ".keystore"];
const REDACTED_CLI_ERROR: &str = "a local file could not be read, parsed or written";

pub(super) struct ReviewPacketPolicy;

impl ReviewPacketPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "review-packet-validate-inputs" => Self::validate_inputs(payload),
            "review-packet-validate-checks" => Self::validate_checks(payload),
            "review-packet-path-guard" => Self::path_guard(payload),
            "review-packet-cli-error" => Self::cli_error(payload),
            _ => None,
        }
    }

    fn validate_inputs(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 4)?;
        let max_bytes = obj.get("max_bytes")?;
        let valid_budget = max_bytes
            .as_i64()
            .is_some_and(|v| (MIN_BYTES..=MAX_BYTES).contains(&v));
        if !valid_budget {
            return Some(json!({
                "valid": false,
                "error": format!("max_bytes must be an integer between {MIN_BYTES} and {MAX_BYTES}"),
            }));
        }
        let paths = obj.get("paths")?.as_array()?;
        if paths.is_empty() || paths.len() > MAX_FILES || !unique_strings(paths) {
            return Some(json!({
                "valid": false,
                "error": format!("paths must be a list of unique entries (at most {MAX_FILES}; paths needs one)"),
            }));
        }
        let contexts = obj.get("contexts")?.as_array()?;
        if contexts.len() > MAX_FILES || !unique_strings(contexts) {
            return Some(json!({
                "valid": false,
                "error": format!("contexts must be a list of unique entries (at most {MAX_FILES}; paths needs one)"),
            }));
        }
        if !obj.get("findings_valid")?.as_bool()? {
            return Some(json!({
                "valid": false,
                "error": "findings must be a list of finding dicts or non-empty strings",
            }));
        }
        let mut specs = Vec::with_capacity(contexts.len());
        for (idx, item) in contexts.iter().enumerate() {
            let Some(spec) = item.as_str() else {
                return Some(json!({
                    "valid": false,
                    "error": format!("contexts[{idx}]: expected path.py:Qualified.Symbol"),
                }));
            };
            let Some((rel, symbol)) = spec.split_once(':') else {
                return Some(json!({
                    "valid": false,
                    "error": format!("contexts[{idx}]: expected path.py:Qualified.Symbol"),
                }));
            };
            if !rel.ends_with(".py")
                || symbol.is_empty()
                || !symbol.split('.').all(is_python_identifier)
            {
                return Some(json!({
                    "valid": false,
                    "error": format!("contexts[{idx}]: expected path.py:Qualified.Symbol"),
                }));
            }
            specs.push(json!([rel, symbol]));
        }
        Some(json!({"valid": true, "specs": specs}))
    }

    fn validate_checks(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 1)?;
        let Some(checks) = obj.get("checks")?.as_array() else {
            return Some(json!({
                "valid": false,
                "error": format!("checks must be a list of at most {MAX_CHECKS} recorded entries"),
            }));
        };
        if checks.len() > MAX_CHECKS {
            return Some(json!({
                "valid": false,
                "error": format!("checks must be a list of at most {MAX_CHECKS} recorded entries"),
            }));
        }
        let mut items = Vec::with_capacity(checks.len());
        for (idx, item) in checks.iter().enumerate() {
            let valid_pair = item.as_object().and_then(|map| {
                if map.len() != 2 {
                    return None;
                }
                let check = map.get("check")?.as_str()?;
                let result = map.get("result")?.as_str()?;
                if valid_check_field(check) && valid_check_field(result) {
                    Some((check, result))
                } else {
                    None
                }
            });
            let Some((check, result)) = valid_pair else {
                return Some(json!({
                    "valid": false,
                    "error": format!("checks[{idx}]: expected exactly non-empty printable 'check' and 'result' strings"),
                }));
            };
            items.push(json!({"check": check, "result": result}));
        }
        Some(json!({"valid": true, "items": items}))
    }

    fn path_guard(payload: &Value) -> Option<Value> {
        let obj = payload.as_object().filter(|o| o.len() == 2)?;
        let label = obj.get("label")?.as_str()?;
        let rel = match obj.get("rel")?.as_str() {
            Some(s) => s,
            None => {
                return Some(json!({
                    "allowed": false,
                    "error": format!("{label}: expected a printable repo-relative path"),
                }));
            }
        };
        let char_len = rel.chars().count();
        if char_len == 0 || char_len > MAX_FIELD || !rel.chars().all(PythonText::printable) {
            return Some(json!({
                "allowed": false,
                "error": format!("{label}: expected a printable repo-relative path"),
            }));
        }
        let parts: Vec<&str> = rel.split('/').collect();
        if rel.starts_with('~')
            || rel.contains('\\')
            || rel.contains(':')
            || parts.iter().any(|&p| p.is_empty() || p == "." || p == "..")
        {
            return Some(json!({
                "allowed": false,
                "error": format!("{label}: path must be normalized, repo-relative and free of '..'"),
            }));
        }
        for part in parts {
            let lower = PythonText::lowercase(part);
            if lower == ".git"
                || lower.starts_with(".env")
                || SECRET_NAMES.contains(&lower.as_str())
                || SECRET_SUFFIXES.iter().any(|suffix| lower.ends_with(suffix))
            {
                return Some(json!({
                    "allowed": false,
                    "error": format!("{label}: .git, env-like and credential paths are not allowed"),
                }));
            }
        }
        Some(json!({"allowed": true, "error": Value::Null}))
    }

    fn cli_error(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "unwrap_findings" if obj.len() == 3 => {
                let is_dict = obj.get("is_dict")?.as_bool()?;
                let has_key = obj.get("has_findings_key")?.as_bool()?;
                Some(json!({"use_key": is_dict && has_key}))
            }
            "safe_error" if obj.len() == 3 => {
                let is_packet_error = obj.get("is_packet_error")?.as_bool()?;
                let message = obj.get("message")?.as_str()?;
                let safe = if is_packet_error {
                    message
                } else {
                    REDACTED_CLI_ERROR
                };
                Some(json!({
                    "stderr_line": format!("error: {safe}"),
                    "exit_code": 2,
                }))
            }
            _ => None,
        }
    }
}

fn unique_strings(items: &[Value]) -> bool {
    let mut seen = HashSet::with_capacity(items.len());
    items
        .iter()
        .all(|item| item.as_str().is_some_and(|s| seen.insert(s)))
}

fn is_python_identifier(segment: &str) -> bool {
    let mut chars = segment.chars();
    let Some(first) = chars.next() else {
        return false;
    };
    PythonText::identifier_char(first, true)
        && chars.all(|ch| PythonText::identifier_char(ch, false))
}

fn valid_check_field(value: &str) -> bool {
    let trimmed = value.trim_matches(PythonText::whitespace);
    !trimmed.is_empty()
        && value.chars().count() <= MAX_FIELD
        && value.chars().all(PythonText::printable)
}

#[cfg(test)]
#[path = "review_packet_policy_tests.rs"]
mod tests;
