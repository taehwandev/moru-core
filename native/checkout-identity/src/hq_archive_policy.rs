//! owner: HqArchivePolicy; allowed imports: serde_json, std::collections::HashMap, crate::python_text::PythonText, and child hq_archive_retention_policy;
//! forbidden imports: filesystem, process, environment, clocks, archive writers;
//! callers/tests: scripts/agent_hq_archive.py, hq_archive_policy_tests.rs, test_agent_hq_archive_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_hq_archive tests.test_agent_hq_archive_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};
use std::collections::HashMap;

#[path = "hq_archive_retention_policy.rs"]
mod retention;

const ARCHIVE_FLAGS: &str = "--help --project --days";

pub(super) struct HqArchivePolicy;

impl HqArchivePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "hq-archive-cli-validate" => validate_cli(payload),
            "hq-archive-classify-eligibility" => {
                retention::HqArchiveRetentionPolicy::classify(payload)
            }
            "hq-archive-index-plan" => index_plan(payload),
            "hq-archive-project-report" => project_report(payload),
            _ => None,
        }
    }
}

fn str_vec(value: &Value) -> Option<Vec<&str>> {
    value.as_array()?.iter().map(Value::as_str).collect()
}

fn is_safe_rel_path(path: &str) -> bool {
    !path.is_empty()
        && !path.starts_with('/')
        && !path.contains('\0')
        && !path.contains('\\')
        && path
            .split('/')
            .all(|seg| !seg.is_empty() && seg != "." && seg != "..")
}

fn safe_pair(item: &Value) -> Option<(&str, &str)> {
    let row = item.as_object()?;
    let src = row.get("source").and_then(Value::as_str)?;
    let dst = row.get("path").and_then(Value::as_str)?;
    (is_safe_rel_path(src) && is_safe_rel_path(dst)).then_some((src, dst))
}

fn match_archive_flag(name: &str) -> Option<&'static str> {
    (name.len() >= 3 && name.starts_with("--"))
        .then(|| ARCHIVE_FLAGS.split(' ').find(|f| f.starts_with(name)))?
}

fn cli_reply(status: &str, code: i64, kind: Option<&str>, detail: Option<&str>) -> Value {
    json!({
        "status": status, "action": Value::Null, "project": Value::Null, "days": 7,
        "exit_code": code, "error_kind": kind, "error_detail": detail,
    })
}

fn cli_err(kind: &str, detail: &str) -> Value {
    cli_reply("error", 2, Some(kind), Some(detail))
}

fn validate_cli(payload: &Value) -> Option<Value> {
    let argv = str_vec(payload.as_object()?.get("argv")?)?;
    let (mut project, mut action, mut days) = (None, None, 7i64);
    let (mut extras, mut after_dd, mut idx) = (Vec::new(), false, 0usize);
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
            match match_archive_flag(name) {
                Some("--help") => {
                    return Some(if inline.is_some() {
                        cli_err("ignored_argument", "-h/--help")
                    } else {
                        cli_reply("help", 0, None, None)
                    });
                }
                Some(flag) => {
                    let value = match inline {
                        Some(v) => v,
                        None if idx < argv.len()
                            && PythonText::ordinary_option_value(argv[idx]) =>
                        {
                            let v = argv[idx];
                            idx += 1;
                            v
                        }
                        None => return Some(cli_err("expected_argument", flag)),
                    };
                    if flag == "--project" {
                        project = Some(value);
                    } else if let Ok(parsed) = value.trim().parse::<i64>() {
                        days = parsed;
                    } else {
                        return Some(cli_err("invalid_int", value));
                    }
                    continue;
                }
                None if token.starts_with('-') && token != "-" => {
                    extras.push(token);
                    continue;
                }
                None => {}
            }
        }
        if action.is_none() {
            action = Some(token);
        } else {
            extras.push(token);
        }
    }
    match (project, action) {
        (None, None) => Some(cli_err("missing_required", "--project, action")),
        (None, Some(_)) => Some(cli_err("missing_required", "--project")),
        (Some(_), None) => Some(cli_err("missing_required", "action")),
        (Some(_), Some(act)) if !matches!(act, "preview" | "apply" | "restore") => {
            Some(cli_err("invalid_action", act))
        }
        (Some(_), Some(_)) if !extras.is_empty() => {
            Some(cli_err("unrecognized_arguments", &extras.join(" ")))
        }
        (Some(_), Some(_)) if days < 1 => {
            Some(cli_err("invalid_days", "retention days must be positive"))
        }
        (Some(proj), Some(act)) => Some(json!({
            "status": "ok", "action": act, "project": proj, "days": days,
            "exit_code": 0, "error_kind": Value::Null, "error_detail": Value::Null,
        })),
    }
}

fn apply_denied(reason: &str) -> Value {
    json!({"allow_apply": false, "reason": reason, "merged_entries": []})
}

fn resolve_reply(
    valid: bool,
    resolved: Option<&str>,
    from_archive: bool,
    reason: Option<&str>,
) -> Value {
    json!({"valid": valid, "resolved": resolved, "from_archive": from_archive, "reason": reason})
}

fn index_plan(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "merge_apply" => merge_apply(obj),
        "resolve_path" => resolve_path(obj),
        _ => None,
    }
}

fn merge_apply(obj: &Map<String, Value>) -> Option<Value> {
    let preview_matches = obj.get("preview_matches")?.as_bool()?;
    let dest_exists = obj.get("any_destination_exists")?.as_bool()?;
    let entries = obj.get("entries")?.as_array()?;
    let preview = obj.get("preview")?.as_array()?;
    if !preview_matches {
        return Some(apply_denied("candidates_changed"));
    }
    if dest_exists {
        return Some(apply_denied("destination_exists"));
    }
    let mut merged: Vec<Value> = Vec::new();
    let mut positions: HashMap<String, usize> = HashMap::new();
    for (from_preview, list) in [(false, entries), (true, preview)] {
        for item in list {
            let Some((src, dst)) = safe_pair(item) else {
                return Some(apply_denied("unsafe_entry_path"));
            };
            if let Some(&idx) = positions.get(src) {
                if from_preview && merged[idx].get("path").and_then(Value::as_str) != Some(dst) {
                    return Some(apply_denied("destination_changed"));
                }
                merged[idx] = item.clone();
            } else {
                positions.insert(src.to_string(), merged.len());
                merged.push(item.clone());
            }
        }
    }
    Some(json!({"allow_apply": true, "reason": Value::Null, "merged_entries": merged}))
}

fn resolve_path(obj: &Map<String, Value>) -> Option<Value> {
    let relative = obj.get("relative")?.as_str()?;
    let live_exists = obj.get("live_exists")?.as_bool()?;
    let entries = obj.get("entries")?.as_array()?;
    if !is_safe_rel_path(relative) {
        return Some(resolve_reply(
            false,
            None,
            false,
            Some("unsafe_archive_path"),
        ));
    }
    if live_exists {
        return Some(resolve_reply(true, Some(relative), false, None));
    }
    for item in entries {
        let Some((src, dst)) = safe_pair(item) else {
            return Some(resolve_reply(
                false,
                None,
                false,
                Some("invalid_index_entry"),
            ));
        };
        if relative == src
            || (relative.starts_with(src) && relative.as_bytes().get(src.len()) == Some(&b'/'))
        {
            let mapped = format!("{dst}{}", &relative[src.len()..]);
            return Some(if is_safe_rel_path(&mapped) {
                resolve_reply(true, Some(&mapped), true, None)
            } else {
                resolve_reply(false, None, false, Some("unsafe_archive_path"))
            });
        }
    }
    Some(resolve_reply(true, Some(relative), false, None))
}

fn project_report(payload: &Value) -> Option<Value> {
    let raw = payload.as_object()?.get("entries")?.as_array()?;
    let mut rows: Vec<(String, Value)> = Vec::with_capacity(raw.len());
    let (mut total_files, mut total_bytes) = (0i64, 0i64);
    for item in raw {
        let obj = item.as_object()?;
        let source = obj.get("source")?.as_str()?;
        let files = obj.get("files")?.as_i64().filter(|&n| n >= 0)?;
        let bytes = obj.get("bytes")?.as_i64().filter(|&n| n >= 0)?;
        total_files = total_files.checked_add(files)?;
        total_bytes = total_bytes.checked_add(bytes)?;
        rows.push((source.to_string(), item.clone()));
    }
    rows.sort_by(|a, b| a.0.cmp(&b.0));
    let entries: Vec<Value> = rows.into_iter().map(|(_, v)| v).collect();
    Some(json!({"entries": entries, "files": total_files, "bytes": total_bytes}))
}

#[cfg(test)]
#[path = "hq_archive_policy_tests.rs"]
mod tests;
