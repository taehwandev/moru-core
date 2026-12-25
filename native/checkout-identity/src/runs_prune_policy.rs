//! owner: RunsPrunePolicy; allowed imports: serde_json, crate::python_text::PythonText, and child runs_prune_retention_policy;
//! forbidden imports: filesystem, process, environment, clocks, locks or deletion writers;
//! callers/tests: scripts/runs-prune.py, runs_prune_policy_tests.rs, test_runs_prune_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_runs_prune tests.test_runs_prune_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Value};

#[path = "runs_prune_retention_policy.rs"]
mod retention;

const CLI_FLAGS: &[&str] = &[
    "--help",
    "--project",
    "--keep",
    "--abandoned-after-seconds",
    "--orphan-after-seconds",
    "--apply",
];

enum FlagMatch {
    Unique(&'static str),
    Ambiguous,
    None,
}

pub(super) struct RunsPrunePolicy;

impl RunsPrunePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "runs-prune-cli-parse" => parse_cli(payload),
            "runs-prune-report-format" => format_report(payload),
            "runs-prune-classify" => retention::RunsPruneRetentionPolicy::classify(payload),
            "runs-prune-apply-guard" => retention::RunsPruneRetentionPolicy::apply_guard(payload),
            _ => None,
        }
    }
}

fn match_flag(name: &str) -> FlagMatch {
    if name.len() < 3 || !name.starts_with("--") {
        return FlagMatch::None;
    }
    if let Some(&exact) = CLI_FLAGS.iter().find(|&&flag| flag == name) {
        return FlagMatch::Unique(exact);
    }
    let mut matched = None;
    for &flag in CLI_FLAGS {
        if flag.starts_with(name) {
            if matched.is_some() {
                return FlagMatch::Ambiguous;
            }
            matched = Some(flag);
        }
    }
    matched.map_or(FlagMatch::None, FlagMatch::Unique)
}

fn parse_py_int(raw: &str) -> Option<Result<i64, ()>> {
    let trimmed = raw.trim_matches(PythonText::whitespace);
    if trimmed.is_empty() {
        return Some(Err(()));
    }
    if trimmed.contains('_') || !trimmed.is_ascii() {
        return None;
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

fn cli_reply(
    status: &str,
    project: Option<&str>,
    keep: i64,
    abandoned: i64,
    orphan: i64,
    apply: bool,
    exit_code: i64,
    error_kind: Option<&str>,
    error_detail: Option<&str>,
) -> Value {
    json!({
        "status": status, "project": project, "keep": keep,
        "abandoned_after_seconds": abandoned, "orphan_after_seconds": orphan,
        "apply": apply, "exit_code": exit_code,
        "error_kind": error_kind, "error_detail": error_detail,
    })
}

fn default_reply(
    status: &str,
    defs: (i64, i64, i64),
    exit_code: i64,
    kind: Option<&str>,
    detail: Option<&str>,
) -> Value {
    cli_reply(
        status, None, defs.0, defs.1, defs.2, false, exit_code, kind, detail,
    )
}

fn parse_cli(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let argv = obj
        .get("argv")?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<Vec<&str>>>()?;
    let defs = (
        obj.get("default_keep")
            .and_then(Value::as_i64)
            .unwrap_or(10),
        obj.get("default_abandoned_after_seconds")
            .and_then(Value::as_i64)
            .unwrap_or(30 * 24 * 60 * 60),
        obj.get("default_orphan_after_seconds")
            .and_then(Value::as_i64)
            .unwrap_or(14 * 24 * 60 * 60),
    );
    let err = |k, d| default_reply("error", defs, 2, Some(k), Some(d));
    let help = || default_reply("help", defs, 0, None, None);

    let (mut project, mut keep, mut abandoned, mut orphan, mut apply) =
        (None, defs.0, defs.1, defs.2, false);
    let (mut extras, mut after_dd, mut idx) = (Vec::new(), false, 0usize);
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
            return Some(help());
        }
        if token.starts_with("-h") {
            return Some(err("ignored_argument", "-h/--help"));
        }
        let (name, inline) = token
            .split_once('=')
            .map_or((token, None), |(k, v)| (k, Some(v)));
        match match_flag(name) {
            FlagMatch::Ambiguous => return Some(err("ambiguous_option", name)),
            FlagMatch::None => extras.push(token),
            FlagMatch::Unique("--help") => {
                return Some(if inline.is_some() {
                    err("ignored_argument", "-h/--help")
                } else {
                    help()
                });
            }
            FlagMatch::Unique("--apply") => {
                if inline.is_some() {
                    return Some(err("ignored_argument", "--apply"));
                }
                apply = true;
            }
            FlagMatch::Unique(flag) => {
                let value = match inline {
                    Some(v) => v,
                    None if idx < argv.len() && PythonText::ordinary_option_value(argv[idx]) => {
                        let v = argv[idx];
                        idx += 1;
                        v
                    }
                    None => return Some(err("expected_argument", flag)),
                };
                if flag == "--project" {
                    project = Some(value);
                } else {
                    let Ok(parsed) = parse_py_int(value)? else {
                        return Some(err("invalid_int", flag));
                    };
                    match flag {
                        "--keep" => keep = parsed,
                        "--abandoned-after-seconds" => abandoned = parsed,
                        "--orphan-after-seconds" => orphan = parsed,
                        _ => {}
                    }
                }
            }
        }
    }
    if !extras.is_empty() {
        return Some(err("unrecognized_arguments", &extras.join(" ")));
    }
    Some(cli_reply(
        "ok", project, keep, abandoned, orphan, apply, 0, None, None,
    ))
}

fn format_report(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    match obj.get("mode")?.as_str()? {
        "missing" => {
            let directory = obj.get("directory")?.as_str()?;
            Some(json!({"lines": [format!("no run directory at {directory}")], "exit_code": 0}))
        }
        "report" => {
            let directory = obj.get("directory")?.as_str()?;
            let finished = obj.get("finished_count")?.as_u64()?;
            let unfinished = obj.get("unfinished_count")?.as_u64()?;
            let abandoned = obj.get("abandoned_count")?.as_u64()?;
            let orphaned = obj.get("orphaned_count")?.as_u64()?;
            let unclassified = obj.get("unclassified_count")?.as_u64()?;
            let kept = obj.get("kept_count")?.as_u64()?;
            let removable = obj.get("removable_count")?.as_u64()?;
            let apply = obj.get("apply")?.as_bool()?;
            let mut lines = vec![
                format!("runs: {directory}"),
                format!("finished: {finished}  unfinished: {unfinished}  abandoned: {abandoned}  orphaned: {orphaned}"),
            ];
            if unclassified > 0 {
                let bytes = obj.get("unclassified_bytes")?.as_u64()?;
                lines.push(format!(
                    "not named like a run id, never removed: {unclassified} ({bytes} bytes)"
                ));
            }
            lines.push(format!(
                "keeping the newest {kept} finished; removable: {removable}"
            ));
            if unfinished > 0 {
                let preview = obj.get("unfinished_preview")?.as_array()?;
                lines.push("unfinished runs are kept while they can still be resumed:".to_string());
                for item in preview.iter().take(5) {
                    let row = item.as_object()?;
                    let name = row.get("name")?.as_str()?;
                    let phase = row.get("phase").and_then(Value::as_str).unwrap_or("");
                    let shown = if phase.is_empty() {
                        "unreadable"
                    } else {
                        phase
                    };
                    lines.push(format!("    {name}  phase={shown}"));
                }
                if unfinished > 5 {
                    lines.push(format!("    ... and {} more", unfinished - 5));
                }
            }
            if removable == 0 {
                lines.push("nothing to remove".to_string());
                return Some(json!({"lines": lines, "exit_code": 0}));
            }
            let freed = obj.get("removable_bytes")?.as_u64()?;
            lines.push(format!("bytes to free: {freed}"));
            if !apply {
                lines.push("report only; pass --apply to remove them".to_string());
                return Some(json!({"lines": lines, "exit_code": 0}));
            }
            let removed = obj.get("removed_count")?.as_u64()?;
            lines.push(format!("removed {removed} run(s)"));
            Some(json!({"lines": lines, "exit_code": if removed == removable { 0 } else { 1 }}))
        }
        _ => None,
    }
}

#[cfg(test)]
#[path = "runs_prune_policy_tests.rs"]
mod tests;
