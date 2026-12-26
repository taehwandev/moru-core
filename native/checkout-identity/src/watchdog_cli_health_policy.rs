//! owner: WatchdogCliHealthPolicy; allowed imports: serde_json and crate::python_text::PythonText;
//! forbidden imports: filesystem, process, environment, clocks, state writers;
//! callers/tests: scripts/agent-os-watchdog.py, watchdog_cli_health_policy_tests.rs, test_agent_os_watchdog_phase2_native.py;
//! verification: rustfmt --check --edition 2021 and python3 -m unittest tests.test_agent_os_watchdog_phase2_native tests.test_agent_os_watchdog_policy_native tests.test_agent_os_watchdog.

use crate::python_text::PythonText;
use serde_json::{json, Map, Value};

const DEFAULT_STALE_AFTER: i64 = 3600;
const DEFAULT_RETENTION: i64 = 30 * 24 * 60 * 60;
const DEFAULT_MAX_RECORDS: i64 = 100;
const DEFAULT_INTERVAL: f64 = 60.0;
const DEFAULT_MAX_CYCLES: i64 = 1;

const WATCHDOG_FLAGS: &[&str] = &[
    "--help",
    "--project",
    "--stale-after-seconds",
    "--retention-seconds",
    "--max-records",
    "--interval-seconds",
    "--max-cycles",
];

pub(super) struct WatchdogCliHealthPolicy;

impl WatchdogCliHealthPolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "validate_cli" => validate_cli(obj),
            "classify_health" => classify_health(obj),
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
    if let Some(&exact) = WATCHDOG_FLAGS.iter().find(|&&f| f == name) {
        return FlagMatch::Exact(exact);
    }
    let mut matched = None;
    for &flag in WATCHDOG_FLAGS {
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
        "status": status,
        "project": Value::Null,
        "stale_after_seconds": DEFAULT_STALE_AFTER,
        "retention_seconds": DEFAULT_RETENTION,
        "max_records": DEFAULT_MAX_RECORDS,
        "interval_seconds": DEFAULT_INTERVAL,
        "max_cycles": DEFAULT_MAX_CYCLES,
        "exit_code": code,
        "error_kind": kind,
        "error_detail": detail,
    })
}

fn cli_err(kind: &str, detail: &str) -> Value {
    cli_reply("error", 2, Some(kind), Some(detail))
}

fn validate_cli(obj: &Map<String, Value>) -> Option<Value> {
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
    let mut stale_after = DEFAULT_STALE_AFTER;
    let mut retention = DEFAULT_RETENTION;
    let mut max_records = DEFAULT_MAX_RECORDS;
    let mut interval = DEFAULT_INTERVAL;
    let mut max_cycles = DEFAULT_MAX_CYCLES;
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
                    "--interval-seconds" => {
                        let Ok(parsed) = value.trim().parse::<f64>() else {
                            return Some(cli_err("invalid_float", value));
                        };
                        if !parsed.is_finite() {
                            return Some(cli_err("non_finite_float", value));
                        }
                        interval = parsed;
                    }
                    _ => {
                        let Ok(parsed) = value.trim().parse::<i64>() else {
                            return Some(cli_err("invalid_int", value));
                        };
                        match flag {
                            "--stale-after-seconds" => stale_after = parsed,
                            "--retention-seconds" => retention = parsed,
                            "--max-records" => max_records = parsed,
                            "--max-cycles" => max_cycles = parsed,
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
    if max_cycles < 1 || interval < 0.0 {
        return Some(cli_err(
            "invalid_bounds",
            "max-cycles must be positive and interval-seconds cannot be negative",
        ));
    }
    Some(json!({
        "status": "ok",
        "project": project,
        "stale_after_seconds": stale_after,
        "retention_seconds": retention,
        "max_records": max_records,
        "interval_seconds": interval,
        "max_cycles": max_cycles,
        "exit_code": 0,
        "error_kind": Value::Null,
        "error_detail": Value::Null,
    }))
}

fn opt_u64(map: &Map<String, Value>, key: &str) -> Option<u64> {
    match map.get(key) {
        None | Some(Value::Null) => Some(0),
        Some(v) => v.as_u64(),
    }
}

fn nested_u64(row: &Map<String, Value>, outer: &str, inner: &str) -> Option<u64> {
    match row.get(outer) {
        None | Some(Value::Null) => Some(0),
        Some(Value::Object(m)) => opt_u64(m, inner),
        _ => None,
    }
}

fn classify_health(obj: &Map<String, Value>) -> Option<Value> {
    let expected_cycles = usize::try_from(obj.get("expected_cycles")?.as_u64()?).ok()?;
    let cycles = obj.get("cycles")?.as_array()?;
    if expected_cycles == 0 || cycles.len() > 1024 {
        return None;
    }
    let (mut rr, mut rt, mut rq, mut sr, mut pruned_runs, mut removed_ev) =
        (0u64, 0u64, 0u64, 0u64, 0u64, 0u64);
    for item in cycles {
        let row = item.as_object()?;
        let c_rr = opt_u64(row, "recovered_runs")?;
        let c_rt = opt_u64(row, "recovered_tasks")?;
        let c_rq = opt_u64(row, "requeued_tasks")?;
        let c_sr = opt_u64(row, "settled_runs")?;
        if c_rq > c_rt {
            return None;
        }
        rr = rr.checked_add(c_rr)?;
        rt = rt.checked_add(c_rt)?;
        rq = rq.checked_add(c_rq)?;
        sr = sr.checked_add(c_sr)?;
        pruned_runs = pruned_runs.checked_add(nested_u64(row, "pruned", "runs")?)?;
        removed_ev = removed_ev.checked_add(nested_u64(row, "pruned_run_evidence", "removed")?)?;
    }
    let failed_requeues = rt - rq;
    let completed = cycles.len();
    let incomplete = completed < expected_cycles;
    let health = if completed == 0 {
        "empty"
    } else if failed_requeues > 0 || incomplete {
        "degraded"
    } else if rr > 0 || rt > 0 || sr > 0 {
        "recovered"
    } else {
        "healthy"
    };
    let escalation_needed = failed_requeues > 0 || incomplete;
    let recommended_action = if failed_requeues > 0 {
        "inspect_failed_tasks"
    } else if incomplete {
        "investigate_incomplete_run"
    } else if rr > 0 || rt > 0 || sr > 0 {
        "monitor"
    } else {
        "none"
    };
    Some(json!({
        "health": health,
        "escalation_needed": escalation_needed,
        "recommended_action": recommended_action,
        "cycles_completed": completed,
        "expected_cycles": expected_cycles,
        "total_recovered_runs": rr,
        "total_recovered_tasks": rt,
        "total_requeued_tasks": rq,
        "failed_requeues": failed_requeues,
        "total_settled_runs": sr,
        "total_pruned_runs": pruned_runs,
        "total_removed_evidence": removed_ev,
    }))
}

#[cfg(test)]
#[path = "watchdog_cli_health_policy_tests.rs"]
mod tests;
