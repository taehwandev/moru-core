//! owner: MaintenancePolicy; allowed imports: serde_json, crate::python_text::PythonText, and child maintenance_sweep_policy;
//! forbidden imports: filesystem, process, environment, clocks, state writers;
//! callers/tests: scripts/agent_os_maintenance.py, scripts/agent-os-maintenance.py, maintenance_policy_tests.rs, test_agent_os_maintenance_policy_native.py;
//! verification: rustfmt --check and python3 -m unittest tests.test_agent_os_maintenance_projects tests.test_agent_os_maintenance_policy_native.

use crate::python_text::PythonText;
use serde_json::{json, Value};

#[path = "maintenance_sweep_policy.rs"]
mod sweep;

const DEFAULT_STALE_AFTER: i64 = 3600;
const DEFAULT_RETENTION: i64 = 30 * 24 * 60 * 60;
const DEFAULT_ORPHAN_AFTER: i64 = 14 * 24 * 60 * 60;
const DEFAULT_MAX_RECORDS: i64 = 100;

const MAINTENANCE_FLAGS: &[&str] = &[
    "--help",
    "--project",
    "--all-projects",
    "--projects-registry",
    "--dry-run",
    "--stale-after-seconds",
    "--retention-seconds",
    "--orphan-after-seconds",
    "--max-records",
];

pub(super) struct MaintenancePolicy;

impl MaintenancePolicy {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "maintenance-cli-validate" => validate_cli(payload),
            "maintenance-retention-options" => {
                sweep::MaintenanceSweepPolicy::retention_options(payload)
            }
            "maintenance-checkout-sweep-admit" => {
                sweep::MaintenanceSweepPolicy::sweep_admit(payload)
            }
            "maintenance-batch-summary" => sweep::MaintenanceSweepPolicy::batch_summary(payload),
            _ => None,
        }
    }
}

enum FlagMatch {
    Exact(&'static str),
    Ambiguous,
    None,
}

fn match_flag(name: &str) -> FlagMatch {
    if name.len() < 3 || !name.starts_with("--") {
        return FlagMatch::None;
    }
    if let Some(&exact) = MAINTENANCE_FLAGS.iter().find(|&&f| f == name) {
        return FlagMatch::Exact(exact);
    }
    let mut matched = None;
    for &flag in MAINTENANCE_FLAGS {
        if flag.starts_with(name) {
            if matched.is_some() {
                return FlagMatch::Ambiguous;
            }
            matched = Some(flag);
        }
    }
    match matched {
        Some(f) => FlagMatch::Exact(f),
        None => FlagMatch::None,
    }
}

fn cli_reply(status: &str, code: i64, kind: Option<&str>, detail: Option<&str>) -> Value {
    json!({
        "status": status, "project": Value::Null, "all_projects": false,
        "projects_registry": Value::Null, "dry_run": false,
        "stale_after_seconds": DEFAULT_STALE_AFTER,
        "retention_seconds": DEFAULT_RETENTION,
        "orphan_after_seconds": DEFAULT_ORPHAN_AFTER,
        "max_records": DEFAULT_MAX_RECORDS,
        "exit_code": code, "error_kind": kind, "error_detail": detail,
    })
}

fn cli_err(kind: &str, detail: &str) -> Value {
    cli_reply("error", 2, Some(kind), Some(detail))
}

fn validate_cli(payload: &Value) -> Option<Value> {
    let obj = payload.as_object()?;
    let argv: Vec<&str> = obj
        .get("argv")?
        .as_array()?
        .iter()
        .map(Value::as_str)
        .collect::<Option<_>>()?;
    let mut project = match obj.get("default_project") {
        None | Some(Value::Null) => None,
        Some(Value::String(s)) => Some(s.as_str()),
        _ => return None,
    };
    let (mut all_projects, mut dry_run) = (false, false);
    let mut projects_registry: Option<&str> = None;
    let mut stale_after = DEFAULT_STALE_AFTER;
    let mut retention = DEFAULT_RETENTION;
    let mut orphan_after = DEFAULT_ORPHAN_AFTER;
    let mut max_records = DEFAULT_MAX_RECORDS;
    let (mut extras, mut after_dd, mut idx) = (Vec::new(), false, 0usize);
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
            FlagMatch::Ambiguous => return Some(cli_err("ambiguous_option", name)),
            FlagMatch::None => extras.push(token),
            FlagMatch::Exact("--help") => {
                return Some(if inline.is_some() {
                    cli_err("ignored_argument", "-h/--help")
                } else {
                    cli_reply("help", 0, None, None)
                });
            }
            FlagMatch::Exact(flag @ ("--all-projects" | "--dry-run")) => {
                if inline.is_some() {
                    return Some(cli_err("ignored_argument", flag));
                }
                if flag == "--all-projects" {
                    all_projects = true;
                } else {
                    dry_run = true;
                }
            }
            FlagMatch::Exact(flag) => {
                let value = match inline {
                    Some(v) => v,
                    None if idx < argv.len() && PythonText::ordinary_option_value(argv[idx]) => {
                        let v = argv[idx];
                        idx += 1;
                        v
                    }
                    None => return Some(cli_err("expected_argument", flag)),
                };
                match flag {
                    "--project" => project = Some(value),
                    "--projects-registry" => projects_registry = Some(value),
                    _ => {
                        let Ok(parsed) = value.trim().parse::<i64>() else {
                            return Some(cli_err("invalid_int", value));
                        };
                        match flag {
                            "--stale-after-seconds" => stale_after = parsed,
                            "--retention-seconds" => retention = parsed,
                            "--orphan-after-seconds" => orphan_after = parsed,
                            "--max-records" => max_records = parsed,
                            _ => {}
                        }
                    }
                }
            }
        }
    }
    if !extras.is_empty() {
        return Some(cli_err("unrecognized_arguments", &extras.join(" ")));
    }
    Some(json!({
        "status": "ok", "project": project, "all_projects": all_projects,
        "projects_registry": projects_registry, "dry_run": dry_run,
        "stale_after_seconds": stale_after, "retention_seconds": retention,
        "orphan_after_seconds": orphan_after, "max_records": max_records,
        "exit_code": 0, "error_kind": Value::Null, "error_detail": Value::Null,
    }))
}

#[cfg(test)]
#[path = "maintenance_policy_tests.rs"]
mod tests;
