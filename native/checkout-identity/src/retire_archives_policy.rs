//! owner: RetireArchivesPolicy; allowed imports: serde_json, crate::python_text::PythonText, and child retire_archives_proof_policy;
//! forbidden imports: filesystem, process, environment, clocks, archive deletion or git writers;
//! callers/tests: scripts/agent_retire_archives.py, retire_archives_policy_tests.rs, test_agent_retire_archives_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_retire_archives tests.test_agent_retire_archives_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Value};

#[path = "retire_archives_proof_policy.rs"]
mod proof;

pub(super) struct RetireArchivesPolicy;

impl RetireArchivesPolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "retire-archives-cli-validate" => validate_cli(payload),
            "retire-archives-classify-item" => {
                proof::RetireArchivesProofPolicy::classify_item(payload)
            }
            "retire-archives-runtime-proof" => {
                proof::RetireArchivesProofPolicy::runtime_proof(payload)
            }
            "retire-archives-project-report" => project_report(payload),
            _ => None,
        }
    }
}

fn str_vec(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn cli_reply(status: &str, code: i64, kind: Option<&str>, detail: Option<&str>) -> Value {
    json!({
        "status": status, "project": Value::Null, "discard": Vec::<&str>::new(),
        "minimum_age": 86400, "effective_minimum_age": 86400, "dry_run": false,
        "exit_code": code, "error_kind": kind, "error_detail": detail,
    })
}

fn cli_err(kind: &str, detail: &str) -> Value {
    cli_reply("error", 2, Some(kind), Some(detail))
}

fn validate_cli(payload: &Value) -> Option<Value> {
    let argv = str_vec(payload.as_object()?.get("argv")?)?;
    let (mut project, mut minimum_age, mut dry_run) = (None, 86400i64, false);
    let (mut discard, mut extras, mut after_dd, mut idx) = (Vec::new(), Vec::new(), false, 0usize);
    while idx < argv.len() {
        let token = argv[idx];
        idx += 1;
        if !after_dd && token == "--" {
            after_dd = true;
            continue;
        }
        if !after_dd {
            if token == "-h" {
                return Some(cli_reply("help", 0, None, None));
            }
            if token.starts_with("-h") {
                return Some(cli_err("ignored_argument", "-h/--help"));
            }
            let (name, inline) = token
                .split_once('=')
                .map_or((token, None), |(k, v)| (k, Some(v)));
            match name {
                "--help" => {
                    return Some(if inline.is_some() {
                        cli_err("ignored_argument", "-h/--help")
                    } else {
                        cli_reply("help", 0, None, None)
                    });
                }
                "--dry-run" => {
                    if inline.is_some() {
                        return Some(cli_err("ignored_argument", "--dry-run"));
                    }
                    dry_run = true;
                    continue;
                }
                "--discard" | "--minimum-age" => {
                    let value = match inline {
                        Some(v) => v,
                        None if idx < argv.len()
                            && PythonText::ordinary_option_value(argv[idx]) =>
                        {
                            let v = argv[idx];
                            idx += 1;
                            v
                        }
                        None => return Some(cli_err("expected_argument", name)),
                    };
                    if name == "--discard" {
                        discard.push(value);
                    } else if let Ok(parsed) = value.trim().parse::<i64>() {
                        minimum_age = parsed;
                    } else {
                        return Some(cli_err("invalid_int", value));
                    }
                    continue;
                }
                _ if token.starts_with('-') && token != "-" => {
                    extras.push(token);
                    continue;
                }
                _ => {}
            }
        }
        if project.is_none() {
            project = Some(token);
        } else {
            extras.push(token);
        }
    }
    let Some(proj) = project else {
        return Some(cli_err("missing_required", "project"));
    };
    if !extras.is_empty() {
        return Some(cli_err("unrecognized_arguments", &extras.join(" ")));
    }
    Some(json!({
        "status": "ok", "project": proj, "discard": discard,
        "minimum_age": minimum_age, "effective_minimum_age": minimum_age.max(0),
        "dry_run": dry_run, "exit_code": 0,
        "error_kind": Value::Null, "error_detail": Value::Null,
    }))
}

fn project_report(payload: &Value) -> Option<Value> {
    let raw = payload.as_object()?.get("rows")?.as_array()?;
    let (mut eligible_count, mut removed_count, mut kept_count) = (0usize, 0usize, 0usize);
    for item in raw {
        let row = item.as_object()?;
        let _path = row.get("path")?.as_str()?;
        let removed = row.get("removed")?.as_bool()?;
        let proof = row.get("proof")?.as_str()?;
        let kept = row.get("kept")?.as_str()?;
        if proof.is_empty() == kept.is_empty() || (removed && proof.is_empty()) {
            return Some(json!({
                "valid": false, "rows": Vec::<Value>::new(),
                "total": raw.len(), "eligible_count": 0, "removed_count": 0, "kept_count": 0,
            }));
        }
        if !proof.is_empty() {
            eligible_count += 1;
        }
        if removed {
            removed_count += 1;
        }
        if !kept.is_empty() {
            kept_count += 1;
        }
    }
    Some(json!({
        "valid": true, "rows": raw, "total": raw.len(),
        "eligible_count": eligible_count, "removed_count": removed_count, "kept_count": kept_count,
    }))
}

#[cfg(test)]
#[path = "retire_archives_policy_tests.rs"]
mod tests;
