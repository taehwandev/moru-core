use super::MaintenanceRegistryPolicy;
use serde_json::json;

#[test]
fn bounded_history_evicts_settled_before_open_and_caps_open_tail() {
    let res = MaintenanceRegistryPolicy::probe(&json!({
        "kind": "bounded_history",
        "states": ["running", "completed", "failed", "cancelled", "running"],
        "max_runs": 3,
    }))
    .unwrap();
    assert_eq!(res["keep_indexes"], json!([0, 2, 4]));

    let all_open = MaintenanceRegistryPolicy::probe(&json!({
        "kind": "bounded_history",
        "states": ["running", "failed", "reconcile_required", "paused"],
        "max_runs": 2,
    }))
    .unwrap();
    assert_eq!(all_open["keep_indexes"], json!([2, 3]));
}

#[test]
fn resume_holder_state_and_scoped_sweep_respect_grace_and_dead_owners() {
    let now = "2026-01-02T12:00:00+00:00";
    let within_window = "2026-01-02T11:30:00+00:00";
    let past_stale_within_grace = "2026-01-02T09:00:00+00:00";
    let past_grace = "2026-01-01T23:00:00+00:00";

    let dead = MaintenanceRegistryPolicy::probe(&json!({
        "kind": "resume_holder_state",
        "now": now, "stale_after_seconds": 3600, "grace_multiplier": 12,
        "updated_at": within_window, "owner_death_proven": true, "owner_gone": true,
    }))
    .unwrap();
    assert_eq!(dead["holder"], "dead_proven");

    let live_grace = MaintenanceRegistryPolicy::probe(&json!({
        "kind": "resume_holder_state",
        "now": now, "stale_after_seconds": 3600, "grace_multiplier": 12,
        "updated_at": past_stale_within_grace, "owner_death_proven": false, "owner_gone": false,
    }))
    .unwrap();
    assert_eq!(live_grace["holder"], "live");

    let sweep = MaintenanceRegistryPolicy::probe(&json!({
        "kind": "scoped_stale_sweep",
        "sweep_dead_owners": true,
        "now": now, "stale_after_seconds": 3600, "grace_multiplier": 12,
        "runs": [
            {"state": "running", "same_path": true, "updated_at": past_stale_within_grace,
             "owner_death_proven": false, "owner_gone": false},
            {"state": "claiming", "same_path": false, "updated_at": within_window,
             "owner_death_proven": true, "owner_gone": true},
            {"state": "running", "same_path": false, "updated_at": past_grace,
             "owner_death_proven": false, "owner_gone": true},
            {"state": "running", "same_path": true, "updated_at": past_grace,
             "owner_death_proven": false, "owner_gone": false},
        ],
    }))
    .unwrap();
    assert_eq!(sweep["recovered"], json!([1, 3]));
    assert_eq!(sweep["held"], json!([0]));
}

#[test]
fn settle_checkout_runs_enforces_liveness_and_terminal_hq_outcomes() {
    let ok = MaintenanceRegistryPolicy::probe(&json!({
        "kind": "settle_checkout_runs",
        "cwd_in_project": false,
        "hq_attempts": {"hq-1": "done", "hq-2": "stopped"},
        "runs": [
            {"state": "running", "hq_run_id": "hq-1", "owners_gone": true},
            {"state": "completed", "hq_run_id": "hq-1", "owners_gone": false},
            {"state": "failed", "hq_run_id": "hq-2", "owners_gone": true},
        ],
    }))
    .unwrap();
    assert_eq!(ok["status"], "ok");
    assert_eq!(ok["updates"].as_array().unwrap().len(), 2);
    assert_eq!(ok["updates"][0]["state"], "completed");
    assert_eq!(ok["updates"][1]["state"], "cancelled");

    let live_err = MaintenanceRegistryPolicy::probe(&json!({
        "kind": "settle_checkout_runs",
        "cwd_in_project": true,
        "hq_attempts": {"hq-1": "done"},
        "runs": [{"state": "running", "hq_run_id": "hq-1", "owners_gone": true}],
    }))
    .unwrap();
    assert_eq!(live_err["status"], "error");
    assert_eq!(live_err["error"], "a live process is using this worktree");

    let non_terminal = MaintenanceRegistryPolicy::probe(&json!({
        "kind": "settle_checkout_runs",
        "cwd_in_project": false,
        "hq_attempts": {"hq-1": "running"},
        "runs": [{"state": "running", "hq_run_id": "hq-1", "owners_gone": true}],
    }))
    .unwrap();
    assert_eq!(non_terminal["status"], "error");
    assert_eq!(non_terminal["error"], "HQ attempt is not terminal");
}
