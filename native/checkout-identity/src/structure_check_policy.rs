//! owner: StructureCheckPolicy; allowed imports: serde_json, crate::python_text::PythonText, and child structure_rule_config_policy;
//! forbidden imports: filesystem, process, environment, clocks, git commands or state writers;
//! callers/tests: scripts/agent-structure-check.py, scripts/agent_structure_rule_config.py, structure_check_policy_tests.rs, test_agent_structure_check_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_structure_check tests.test_agent_structure_limits_config tests.test_agent_structure_rule_config tests.test_agent_structure_check_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};

#[path = "structure_rule_config_policy.rs"]
mod rule_config;

const CLI_FLAGS: &[&str] = &["--help", "--project", "--review-path"];
const LIMIT_RELAXATION_FIELDS: &[&str] = &[
    "limits",
    "exclude_paths",
    "creative_paths",
    "exclude_blender_scripts",
];

pub(super) struct StructureCheckPolicy;

impl StructureCheckPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "structure-check-cli-parse" => parse_cli(payload),
            "structure-config-guard" => evaluate_config_guard(payload),
            "structure-limits-validate" => {
                rule_config::StructureRuleConfigPolicy::validate_limits(payload)
            }
            "structure-glob-policy" => {
                rule_config::StructureRuleConfigPolicy::evaluate_glob(payload)
            }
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

fn opt_obj<'a>(obj: &'a Map<String, Value>, key: &str) -> Option<Option<&'a Map<String, Value>>> {
    match obj.get(key) {
        None | Some(Value::Null) => Some(None),
        Some(Value::Object(map)) => Some(Some(map)),
        _ => None,
    }
}

fn str_vec(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn match_cli_flag(name: &str) -> Option<&'static str> {
    if name.len() < 3 || !name.starts_with("--") {
        return None;
    }
    CLI_FLAGS
        .iter()
        .copied()
        .find(|flag| flag.starts_with(name))
}

fn cli_reply(
    status: &str,
    project: Option<&str>,
    review_paths: &[&str],
    exit_code: i64,
    error_kind: Option<&str>,
    error_detail: Option<&str>,
) -> Value {
    json!({
        "status": status,
        "project": project,
        "review_paths": review_paths,
        "exit_code": exit_code,
        "error_kind": error_kind,
        "error_detail": error_detail,
    })
}

fn cli_err(kind: &str, detail: &str) -> Value {
    cli_reply("error", None, &[], 2, Some(kind), Some(detail))
}

fn parse_cli(payload: &Value) -> Option<Value> {
    let argv = str_vec(payload.as_object()?.get("argv")?)?;
    let mut project: Option<&str> = None;
    let mut review_paths: Vec<&str> = Vec::new();
    let mut extras: Vec<&str> = Vec::new();
    let mut after_dd = false;
    let mut idx = 0usize;
    while idx < argv.len() {
        let token = argv[idx];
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
            return Some(cli_reply("help", None, &[], 0, None, None));
        }
        if token.starts_with("-h") {
            return Some(cli_err("ignored_argument", "-h/--help"));
        }
        let (name, inline) = token
            .split_once('=')
            .map_or((token, None), |(k, v)| (k, Some(v)));
        match match_cli_flag(name) {
            Some("--help") => {
                return Some(if inline.is_some() {
                    cli_err("ignored_argument", "-h/--help")
                } else {
                    cli_reply("help", None, &[], 0, None, None)
                });
            }
            Some(flag) => {
                let value = match inline {
                    Some(v) => v,
                    None if idx < argv.len() && PythonText::ordinary_option_value(argv[idx]) => {
                        let v = argv[idx];
                        idx += 1;
                        v
                    }
                    None => return Some(cli_err("expected_argument", flag)),
                };
                if flag == "--project" {
                    project = Some(value);
                } else {
                    review_paths.push(value);
                }
            }
            None => extras.push(token),
        }
    }
    if !extras.is_empty() {
        return Some(cli_err("unrecognized_arguments", &extras.join(" ")));
    }
    Some(cli_reply("ok", project, &review_paths, 0, None, None))
}

fn has_float(value: &Value) -> bool {
    match value {
        Value::Number(n) => n.is_f64(),
        Value::Array(items) => items.iter().any(has_float),
        Value::Object(map) => map.values().any(has_float),
        _ => false,
    }
}

fn py_int_val(value: &Value) -> Option<i128> {
    match value {
        Value::Bool(b) => Some(i128::from(*b)),
        Value::Number(n) => n
            .as_i64()
            .map(i128::from)
            .or_else(|| n.as_u64().map(i128::from)),
        _ => None,
    }
}

fn py_val_eq(left: &Value, right: &Value) -> bool {
    if let (Some(a), Some(b)) = (py_int_val(left), py_int_val(right)) {
        return a == b;
    }
    match (left, right) {
        (Value::Null, Value::Null) => true,
        (Value::String(a), Value::String(b)) => a == b,
        (Value::Array(a), Value::Array(b)) => {
            a.len() == b.len() && a.iter().zip(b.iter()).all(|(x, y)| py_val_eq(x, y))
        }
        (Value::Object(a), Value::Object(b)) => py_map_eq(a, b),
        _ => false,
    }
}

fn py_map_eq(left: &Map<String, Value>, right: &Map<String, Value>) -> bool {
    left.len() == right.len()
        && left
            .iter()
            .all(|(k, v)| right.get(k).is_some_and(|w| py_val_eq(v, w)))
}

fn has_relaxation_field(map: &Map<String, Value>) -> bool {
    map.keys()
        .any(|key| LIMIT_RELAXATION_FIELDS.contains(&key.as_str()))
}

fn evaluate_config_guard(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let is_git_repo = obj.get("is_git_repo")?.as_bool()?;
    let default_rule_path = obj.get("default_rule_path")?.as_str()?;
    let base_label = obj.get("base_label")?.as_str()?;
    let base_text = opt_str(obj, "base_text")?;
    let target_text = opt_str(obj, "target_text")?;
    let base_payload = opt_obj(obj, "base_payload")?;
    let moru_payload = opt_obj(obj, "moru_payload")?;
    let override_payload = opt_obj(obj, "override_payload")?;

    let drift_failure = if is_git_repo && base_text != target_text {
        Some(format!(
            "structure rules: {default_rule_path} changed relative to base ({base_label}) and requires human review before modifying structure limits, exclusions, or rules"
        ))
    } else {
        None
    };

    let mut override_failures: Vec<String> = Vec::new();
    if moru_payload.is_some_and(|m| !m.is_empty() && has_relaxation_field(m)) {
        override_failures.push(format!(
            "structure rules: .moru/structure-rules.json cannot configure structure limits, exclude_paths, creative_paths, or exclude_blender_scripts; commit {default_rule_path} for human review"
        ));
    }
    if let Some(ov) = override_payload {
        if !ov.is_empty() && has_relaxation_field(ov) {
            let matches_base = match base_payload {
                Some(base) => {
                    if ov.values().any(has_float) || base.values().any(has_float) {
                        return None;
                    }
                    py_map_eq(ov, base)
                }
                None => false,
            };
            if !matches_base {
                override_failures.push(
                    "structure rules: MORU_STRUCTURE_RULES cannot override structure limits or exclusions beyond the committed base config"
                        .to_string(),
                );
            }
        }
    }

    Some(json!({
        "drift_failure": drift_failure,
        "override_failures": override_failures,
    }))
}

#[cfg(test)]
#[path = "structure_check_policy_tests.rs"]
mod tests;
