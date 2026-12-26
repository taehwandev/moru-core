//! owner: MaintenanceSchedulerPolicy; allowed imports: serde_json;
//! forbidden imports: filesystem, process, environment, clocks, state writers;
//! callers/tests: scripts/support/maintenance_scheduler.py, maintenance_scheduler_policy_tests.rs, test_agent_os_maintenance_phase2_native.py;
//! verification: rustfmt --check --edition 2021 and python3 -m unittest tests.test_agent_os_maintenance_phase2_native tests.test_maintenance_scheduler.

use serde_json::{json, Map, Value};

pub(super) struct MaintenanceSchedulerPolicy;

impl MaintenanceSchedulerPolicy {
    pub(super) fn probe(payload: &Value) -> Option<Value> {
        let obj = payload.as_object()?;
        match obj.get("kind")?.as_str()? {
            "plist_spec" => plist_spec(obj),
            "action_plan" => action_plan(obj),
            _ => None,
        }
    }
}

fn non_empty_safe(value: Option<&Value>) -> Option<&str> {
    let s = value?.as_str()?;
    (!s.is_empty() && !s.contains('\0')).then_some(s)
}

fn plist_spec(obj: &Map<String, Value>) -> Option<Value> {
    let label = non_empty_safe(obj.get("label"))?;
    let python_executable = non_empty_safe(obj.get("python_executable"))?;
    let root = non_empty_safe(obj.get("root"))?;
    let script_path = non_empty_safe(obj.get("script_path"))?;
    let interval_seconds = obj.get("interval_seconds")?.as_u64()?;
    let max_records = obj.get("max_records")?.as_u64()?;
    if interval_seconds == 0 || max_records == 0 {
        return None;
    }
    Some(json!({
        "Label": label,
        "ProgramArguments": [
            python_executable,
            script_path,
            "--all-projects",
            "--project",
            root,
            "--max-records",
            max_records.to_string(),
        ],
        "WorkingDirectory": root,
        "RunAtLoad": true,
        "StartInterval": interval_seconds,
        "ProcessType": "Background",
        "Nice": 10,
    }))
}

fn action_plan(obj: &Map<String, Value>) -> Option<Value> {
    let platform = obj.get("platform")?.as_str()?;
    let dry_run = obj.get("dry_run")?.as_bool()?;
    let matches = obj.get("matches")?.as_bool()?;
    let loaded = obj.get("loaded")?.as_bool()?;
    let isolated_home = obj.get("isolated_home")?.as_bool()?;
    let health_status = obj.get("health_status")?.as_str()?;
    if !matches!(health_status, "ok" | "missing" | "skipped_isolated_home") {
        return None;
    }
    if platform != "darwin" {
        return Some(json!({
            "supported": false,
            "write_plist": false,
            "bootout": false,
            "bootstrap": false,
            "final_status": "unsupported",
        }));
    }
    if isolated_home {
        return Some(json!({
            "supported": true,
            "write_plist": !dry_run && !matches,
            "bootout": false,
            "bootstrap": false,
            "final_status": health_status,
        }));
    }
    if !dry_run && health_status == "missing" {
        return Some(json!({
            "supported": true,
            "write_plist": !matches,
            "bootout": loaded,
            "bootstrap": true,
            "final_status": "installed",
        }));
    }
    Some(json!({
        "supported": true,
        "write_plist": false,
        "bootout": false,
        "bootstrap": false,
        "final_status": health_status,
    }))
}

#[cfg(test)]
#[path = "maintenance_scheduler_policy_tests.rs"]
mod tests;
