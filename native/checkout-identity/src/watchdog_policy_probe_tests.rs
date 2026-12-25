use super::*;

#[test]
fn cycle_plan_validates_bounds_and_computes_sleep_count() {
    let ok = WatchdogPolicyProbe::probe(
        "watchdog-cycle-plan",
        &json!({
            "max_cycles": 3,
            "interval_seconds": 1.5,
            "stale_after_seconds": 3600,
            "retention_seconds": 86400,
            "max_records": 100,
        }),
    )
    .unwrap();
    assert_eq!(ok["ok"], json!(true));
    assert_eq!(ok["plan"]["sleep_count"], json!(2));
    assert_eq!(ok["plan"]["thresholds_valid"], json!(true));

    let bad = WatchdogPolicyProbe::probe(
        "watchdog-cycle-plan",
        &json!({
            "max_cycles": 0,
            "interval_seconds": -1.0,
            "stale_after_seconds": 3600,
            "retention_seconds": 86400,
            "max_records": 100,
        }),
    )
    .unwrap();
    assert_eq!(bad["ok"], json!(false));
    assert_eq!(
        bad["error"],
        json!("max-cycles must be positive and interval-seconds cannot be negative")
    );
}

#[test]
fn cycle_summary_classifies_health_and_rejects_impossible_requeue_counts() {
    let degraded = WatchdogPolicyProbe::probe(
        "watchdog-cycle-summary",
        &json!({
            "kind": "pass_summary",
            "dry_run": false,
            "recovered_runs": 1,
            "recovered_tasks": 2,
            "requeued_tasks": 1,
            "settled_runs": 0,
            "include_skill_curation": false,
            "skill_curation": null,
            "pruned": {"runs": 0, "tasks": 0, "events": 0},
            "pruned_run_evidence": {"removed": 0},
        }),
    )
    .unwrap();
    assert_eq!(degraded["health"], json!("degraded"));
    assert_eq!(degraded["summary"]["requeued_tasks"], json!(1));

    let impossible = WatchdogPolicyProbe::probe(
        "watchdog-cycle-summary",
        &json!({
            "kind": "pass_summary",
            "dry_run": false,
            "recovered_runs": 0,
            "recovered_tasks": 1,
            "requeued_tasks": 2,
            "settled_runs": 0,
            "include_skill_curation": false,
            "skill_curation": null,
            "pruned": {},
            "pruned_run_evidence": {},
        }),
    );
    assert!(impossible.is_none());

    let env = WatchdogPolicyProbe::probe(
        "watchdog-cycle-summary",
        &json!({
            "kind": "cycles_envelope",
            "expected_cycles": 2,
            "cycles": [
                {"recovered_runs": 0, "recovered_tasks": 0, "requeued_tasks": 0, "settled_runs": 0},
                {"recovered_runs": 1, "recovered_tasks": 1, "requeued_tasks": 1, "settled_runs": 2},
            ],
        }),
    )
    .unwrap();
    assert_eq!(env["health"], json!("recovered"));
    assert_eq!(env["totals"]["settled_runs"], json!(2));
}

#[test]
fn scheduler_policy_enforces_capacity_priority_and_transition_guards() {
    let cap = WatchdogPolicyProbe::probe(
        "watchdog-scheduler-policy",
        &json!({"kind": "capacity", "independent_slices": 4, "requested_workers": 9}),
    )
    .unwrap();
    assert_eq!(cap["capacity"], json!(3));

    let pick = WatchdogPolicyProbe::probe(
        "watchdog-scheduler-policy",
        &json!({
            "kind": "claim_next",
            "capacity": 2,
            "tasks": [
                {"state": "running", "priority": 9, "queued_at": "2026-01-01T00:00:00Z"},
                {"state": "queued", "priority": 5, "queued_at": "2026-01-01T00:00:01Z"},
                {"state": "queued", "priority": 5, "queued_at": "2026-01-01T00:00:02Z"},
            ],
        }),
    )
    .unwrap();
    assert_eq!(pick["selected_index"], json!(2));

    let guard = WatchdogPolicyProbe::probe(
        "watchdog-scheduler-policy",
        &json!({
            "kind": "guard_transition",
            "action": "transition",
            "task_state": "running",
            "attempt": 2,
            "capacity": null,
            "running_count": 1,
            "target_state": "completed",
            "expected_state": "running",
            "expected_attempt": 1,
        }),
    )
    .unwrap();
    assert_eq!(guard["admit"], json!(false));
    assert!(guard["next_state"].is_null());
}

#[test]
fn maintenance_roots_excludes_macos_privacy_folders_from_default_roots() {
    let out = WatchdogPolicyProbe::probe(
        "watchdog-maintenance-roots",
        &json!({
            "moru_root": "/moru",
            "registry_projects": ["/Users/me/Desktop/explicit"],
            "explicit_search_roots": null,
            "registry_search_roots": ["/reg"],
            "env_search_roots": ["/env"],
            "default_search_roots": [
                {"path": "/Users/me/Desktop", "name": "Desktop"},
                {"path": "/Users/me/Documents", "name": "Documents"},
                {"path": "/Users/me/Downloads", "name": "Downloads"},
                {"path": "/Users/me/git", "name": "git"},
            ],
        }),
    )
    .unwrap();
    assert_eq!(
        out["candidates"],
        json!(["/moru", "/Users/me/Desktop/explicit"])
    );
    assert_eq!(
        out["search_roots"],
        json!(["/reg", "/env", "/Users/me/git"])
    );
}
