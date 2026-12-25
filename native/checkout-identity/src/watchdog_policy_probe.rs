//! owner: watchdog CLI cycle planning, pass/cycle health rollup, maintenance root privacy filtering, and scheduler policy dispatch.
//! allowed imports: serde_json and private watchdog_scheduler_policy submodule.
//! forbidden imports: filesystem, process execution, environment reads, clocks, locks, and writes.
//! callers/tests: completion_process, agent-os-watchdog, agent_os_maintenance, agent_scheduler, and watchdog parity tests.
//! verification: focused Python parity/security tests and rustfmt --check --edition 2021.

#[path = "watchdog_scheduler_policy.rs"]
mod watchdog_scheduler_policy;

use serde_json::{json, Map, Value};
use watchdog_scheduler_policy::WatchdogSchedulerPolicy;

const MAX_CYCLES: i64 = 100_000;
const MAX_ENVELOPE_CYCLES: usize = 1024;
const MAX_ROOTS: usize = 1024;

pub(super) struct WatchdogPolicyProbe;

impl WatchdogPolicyProbe {
    pub(super) fn probe(operation: &str, payload: &Value) -> Option<Value> {
        match operation {
            "watchdog-cycle-plan" => Self::cycle_plan(payload),
            "watchdog-cycle-summary" => Self::cycle_summary(payload),
            "watchdog-scheduler-policy" => WatchdogSchedulerPolicy::evaluate(payload),
            "watchdog-maintenance-roots" => Self::maintenance_roots(payload),
            _ => None,
        }
    }

    fn cycle_plan(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 5 {
            return None;
        }
        let max_cycles = obj.get("max_cycles")?.as_i64()?;
        let interval = obj
            .get("interval_seconds")?
            .as_f64()
            .filter(|v| v.is_finite())?;
        let stale_after = obj.get("stale_after_seconds")?.as_i64()?;
        let retention = obj.get("retention_seconds")?.as_i64()?;
        let max_records = obj.get("max_records")?.as_i64()?;
        if max_cycles < 1 || interval < 0.0 {
            return Some(json!({
                "ok": false,
                "error": "max-cycles must be positive and interval-seconds cannot be negative",
                "plan": null,
            }));
        }
        if max_cycles > MAX_CYCLES {
            return None;
        }
        Some(json!({
            "ok": true,
            "error": "",
            "plan": {
                "max_cycles": max_cycles,
                "sleep_count": max_cycles - 1,
                "interval_seconds": interval,
                "stale_after_seconds": stale_after,
                "retention_seconds": retention,
                "max_records": max_records,
                "thresholds_valid": stale_after >= 1 && retention >= 1 && max_records >= 1,
            },
        }))
    }

    fn cycle_summary(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "pass_summary" if obj.len() == 10 => Self::pass_summary(obj),
            "cycles_envelope" if obj.len() == 3 => Self::cycles_envelope(obj),
            _ => None,
        }
    }

    fn pass_summary(obj: &Map<String, Value>) -> Option<Value> {
        let dry_run = obj.get("dry_run")?.as_bool()?;
        let rec_runs = obj.get("recovered_runs")?.as_i64().filter(|&v| v >= 0)?;
        let rec_tasks = obj.get("recovered_tasks")?.as_i64().filter(|&v| v >= 0)?;
        let req_tasks = obj.get("requeued_tasks")?.as_i64().filter(|&v| v >= 0)?;
        let settled = obj.get("settled_runs")?.as_i64().filter(|&v| v >= 0)?;
        let include_skill = obj.get("include_skill_curation")?.as_bool()?;
        let skill = obj.get("skill_curation")?;
        let pruned = obj.get("pruned")?;
        let evidence = obj.get("pruned_run_evidence")?;
        if !pruned.is_object() || !evidence.is_object() || (!dry_run && req_tasks > rec_tasks) {
            return None;
        }
        let mut summary = Map::new();
        let health = if dry_run {
            summary.insert("dry_run".into(), json!(true));
            summary.insert("settled_runs".into(), json!(settled));
            summary.insert("pruned".into(), pruned.clone());
            summary.insert("pruned_run_evidence".into(), evidence.clone());
            if settled > 0 {
                "recovered"
            } else {
                "healthy"
            }
        } else {
            summary.insert("recovered_runs".into(), json!(rec_runs));
            summary.insert("recovered_tasks".into(), json!(rec_tasks));
            summary.insert("requeued_tasks".into(), json!(req_tasks));
            if include_skill {
                if !skill.is_object() {
                    return None;
                }
                summary.insert("skill_curation".into(), skill.clone());
            } else if !skill.is_null() {
                return None;
            }
            summary.insert("settled_runs".into(), json!(settled));
            summary.insert("pruned".into(), pruned.clone());
            summary.insert("pruned_run_evidence".into(), evidence.clone());
            if req_tasks < rec_tasks {
                "degraded"
            } else if rec_runs > 0 || rec_tasks > 0 || settled > 0 {
                "recovered"
            } else {
                "healthy"
            }
        };
        Some(json!({"summary": Value::Object(summary), "health": health}))
    }

    fn cycles_envelope(obj: &Map<String, Value>) -> Option<Value> {
        let expected = usize::try_from(obj.get("expected_cycles")?.as_i64()?).ok()?;
        let cycles = obj.get("cycles")?.as_array()?;
        if expected == 0 || cycles.len() != expected || cycles.len() > MAX_ENVELOPE_CYCLES {
            return None;
        }
        let (mut rr, mut rt, mut rq, mut sr, mut degraded) = (0i64, 0i64, 0i64, 0i64, false);
        for item in cycles {
            let m = item.as_object()?;
            let c_rr = m.get("recovered_runs")?.as_i64().filter(|&v| v >= 0)?;
            let c_rt = m.get("recovered_tasks")?.as_i64().filter(|&v| v >= 0)?;
            let c_rq = m.get("requeued_tasks")?.as_i64().filter(|&v| v >= 0)?;
            let c_sr = m.get("settled_runs")?.as_i64().filter(|&v| v >= 0)?;
            if c_rq > c_rt {
                return None;
            }
            if c_rq < c_rt {
                degraded = true;
            }
            rr = rr.checked_add(c_rr)?;
            rt = rt.checked_add(c_rt)?;
            rq = rq.checked_add(c_rq)?;
            sr = sr.checked_add(c_sr)?;
        }
        let health = if degraded {
            "degraded"
        } else if rr > 0 || rt > 0 || sr > 0 {
            "recovered"
        } else {
            "healthy"
        };
        Some(json!({
            "cycles": cycles,
            "health": health,
            "totals": {
                "recovered_runs": rr,
                "recovered_tasks": rt,
                "requeued_tasks": rq,
                "settled_runs": sr,
            },
        }))
    }

    fn maintenance_roots(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        if obj.len() != 6 {
            return None;
        }
        let moru_root = obj.get("moru_root")?.as_str().filter(|s| !s.is_empty())?;
        let mut candidates = vec![moru_root.to_owned()];
        for root in Self::str_vec(obj.get("registry_projects")?)? {
            if !root.is_empty() {
                candidates.push(root);
            }
        }
        let search_roots = if !obj.get("explicit_search_roots")?.is_null() {
            Self::str_vec(obj.get("explicit_search_roots")?)?
        } else {
            let mut roots = Self::str_vec(obj.get("registry_search_roots")?)?;
            roots.extend(Self::str_vec(obj.get("env_search_roots")?)?);
            let defaults = obj.get("default_search_roots")?.as_array()?;
            if defaults.len() > MAX_ROOTS {
                return None;
            }
            for entry in defaults {
                let m = entry.as_object()?;
                if m.len() != 2 {
                    return None;
                }
                let name = m.get("name")?.as_str()?;
                let path = m.get("path")?.as_str()?;
                if !matches!(name, "Desktop" | "Documents" | "Downloads") {
                    roots.push(path.to_owned());
                }
            }
            roots
        };
        Some(json!({"candidates": candidates, "search_roots": search_roots}))
    }

    fn str_vec(v: &Value) -> Option<Vec<String>> {
        let arr = v.as_array()?;
        if arr.len() > MAX_ROOTS {
            return None;
        }
        arr.iter()
            .map(|item| item.as_str().map(str::to_owned))
            .collect()
    }
}

#[cfg(test)]
#[path = "watchdog_policy_probe_tests.rs"]
mod tests;
