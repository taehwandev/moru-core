use super::MaintenanceSchedulerPolicy;
use serde_json::json;

#[test]
fn plist_spec_projects_bounded_daily_launch_agent_fields() {
    let spec = MaintenanceSchedulerPolicy::probe(&json!({
        "kind": "plist_spec",
        "label": "com.taehwandev.moru-core.maintenance",
        "python_executable": "/usr/bin/python3",
        "root": "/tmp/moru-core",
        "script_path": "/tmp/moru-core/scripts/agent-os-maintenance.py",
        "interval_seconds": 86400,
        "max_records": 100,
    }))
    .unwrap();
    assert_eq!(spec["Label"], "com.taehwandev.moru-core.maintenance");
    assert_eq!(spec["StartInterval"], 86400);
    assert_eq!(spec["RunAtLoad"], true);
    assert_eq!(spec["Nice"], 10);
    assert_eq!(
        spec["ProgramArguments"],
        json!([
            "/usr/bin/python3",
            "/tmp/moru-core/scripts/agent-os-maintenance.py",
            "--all-projects",
            "--project",
            "/tmp/moru-core",
            "--max-records",
            "100",
        ])
    );
}

#[test]
fn action_plan_protects_isolated_home_and_non_darwin() {
    let linux = MaintenanceSchedulerPolicy::probe(&json!({
        "kind": "action_plan", "platform": "linux", "dry_run": false,
        "matches": false, "loaded": false, "isolated_home": false, "health_status": "missing",
    }))
    .unwrap();
    assert_eq!(linux["supported"], false);
    assert_eq!(linux["write_plist"], false);

    let isolated = MaintenanceSchedulerPolicy::probe(&json!({
        "kind": "action_plan", "platform": "darwin", "dry_run": false,
        "matches": false, "loaded": true, "isolated_home": true,
        "health_status": "skipped_isolated_home",
    }))
    .unwrap();
    assert_eq!(isolated["write_plist"], true);
    assert_eq!(isolated["bootout"], false);
    assert_eq!(isolated["bootstrap"], false);
    assert_eq!(isolated["final_status"], "skipped_isolated_home");

    let reload = MaintenanceSchedulerPolicy::probe(&json!({
        "kind": "action_plan", "platform": "darwin", "dry_run": false,
        "matches": false, "loaded": true, "isolated_home": false, "health_status": "missing",
    }))
    .unwrap();
    assert_eq!(reload["write_plist"], true);
    assert_eq!(reload["bootout"], true);
    assert_eq!(reload["bootstrap"], true);
    assert_eq!(reload["final_status"], "installed");
}
