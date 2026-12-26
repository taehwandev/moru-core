use super::WatchdogCliHealthPolicy;
use serde_json::json;

#[test]
fn validate_cli_handles_abbreviations_ambiguity_bounds_and_non_finite_floats() {
    let ok = WatchdogCliHealthPolicy::probe(&json!({
        "kind": "validate_cli",
        "argv": ["--pro", "/tmp/p", "--int=0.5", "--max-c", "3", "--stale-after-seconds", "120"],
        "default_project": "/cwd",
    }))
    .unwrap();
    assert_eq!(ok["status"], "ok");
    assert_eq!(ok["project"], "/tmp/p");
    assert_eq!(ok["interval_seconds"], 0.5);
    assert_eq!(ok["max_cycles"], 3);
    assert_eq!(ok["stale_after_seconds"], 120);

    let ambig = WatchdogCliHealthPolicy::probe(&json!({
        "kind": "validate_cli", "argv": ["--max", "5"], "default_project": "/cwd",
    }))
    .unwrap();
    assert_eq!(ambig["status"], "error");
    assert_eq!(ambig["error_kind"], "ambiguous_option");

    let neg_interval = WatchdogCliHealthPolicy::probe(&json!({
        "kind": "validate_cli", "argv": ["--interval-seconds", "-0.5"], "default_project": "/cwd",
    }))
    .unwrap();
    assert_eq!(neg_interval["status"], "error");
    assert_eq!(neg_interval["error_kind"], "invalid_bounds");

    let nan_interval = WatchdogCliHealthPolicy::probe(&json!({
        "kind": "validate_cli", "argv": ["--interval-seconds", "nan"], "default_project": "/cwd",
    }))
    .unwrap();
    assert_eq!(nan_interval["status"], "error");
    assert_eq!(nan_interval["error_kind"], "non_finite_float");
}

#[test]
fn classify_health_detects_degraded_escalation_and_incomplete_runs() {
    let degraded = WatchdogCliHealthPolicy::probe(&json!({
        "kind": "classify_health",
        "expected_cycles": 2,
        "cycles": [
            {"recovered_runs": 1, "recovered_tasks": 2, "requeued_tasks": 1, "settled_runs": 1,
             "pruned": {"runs": 3}, "pruned_run_evidence": {"removed": 2}},
            {"recovered_runs": 0, "recovered_tasks": 0, "requeued_tasks": 0, "settled_runs": 0,
             "pruned": {"runs": 0}, "pruned_run_evidence": {"removed": 0}},
        ],
    }))
    .unwrap();
    assert_eq!(degraded["health"], "degraded");
    assert_eq!(degraded["escalation_needed"], true);
    assert_eq!(degraded["recommended_action"], "inspect_failed_tasks");
    assert_eq!(degraded["failed_requeues"], 1);
    assert_eq!(degraded["total_pruned_runs"], 3);

    let incomplete = WatchdogCliHealthPolicy::probe(&json!({
        "kind": "classify_health",
        "expected_cycles": 2,
        "cycles": [{"recovered_runs": 0, "recovered_tasks": 0, "requeued_tasks": 0, "settled_runs": 0}],
    }))
    .unwrap();
    assert_eq!(incomplete["health"], "degraded");
    assert_eq!(incomplete["escalation_needed"], true);
    assert_eq!(
        incomplete["recommended_action"],
        "investigate_incomplete_run"
    );

    let healthy = WatchdogCliHealthPolicy::probe(&json!({
        "kind": "classify_health",
        "expected_cycles": 1,
        "cycles": [{"recovered_runs": 0, "recovered_tasks": 0, "requeued_tasks": 0, "settled_runs": 0}],
    }))
    .unwrap();
    assert_eq!(healthy["health"], "healthy");
    assert_eq!(healthy["escalation_needed"], false);
    assert_eq!(healthy["recommended_action"], "none");
}
