use super::WatchdogSchedulerStatePolicy;
use serde_json::json;

#[test]
fn plan_enqueue_normalizes_bounds_and_caps_queue_tail() {
    let ok = WatchdogSchedulerStatePolicy::probe(&json!({
        "kind": "plan_enqueue",
        "run_id": "run-1",
        "priority": 5,
        "independent_slices": -2,
        "requested_workers": 0,
        "max_retries": -3,
        "partial_result_id": "partial-1",
        "existing_count": 200,
        "max_tasks": 200,
    }))
    .unwrap();
    assert_eq!(ok["ok"], true);
    assert_eq!(ok["record_fields"]["independent_slices"], 0);
    assert_eq!(ok["record_fields"]["requested_workers"], 1);
    assert_eq!(ok["record_fields"]["max_attempts"], 1);
    assert_eq!(ok["record_fields"]["partial_result_id"], "partial-1");
    assert_eq!(ok["keep_from_index"], 1);

    let bad = WatchdogSchedulerStatePolicy::probe(&json!({
        "kind": "plan_enqueue",
        "run_id": "",
        "priority": 0, "independent_slices": 1, "requested_workers": 1,
        "max_retries": 0, "partial_result_id": null,
        "existing_count": 0, "max_tasks": 200,
    }))
    .unwrap();
    assert_eq!(bad["ok"], false);
    assert_eq!(bad["error"], "run_id is required");
}

#[test]
fn plan_checkpoint_and_normalize_state_enforce_running_target_and_schema() {
    let cp = WatchdogSchedulerStatePolicy::probe(&json!({
        "kind": "plan_checkpoint",
        "task_id": "t2",
        "result_id": "res-1",
        "tasks": [
            {"task_id": "t1", "state": "queued"},
            {"task_id": "t2", "state": "running"},
        ],
    }))
    .unwrap();
    assert_eq!(cp["ok"], true);
    assert_eq!(cp["target_index"], 1);

    let not_running = WatchdogSchedulerStatePolicy::probe(&json!({
        "kind": "plan_checkpoint",
        "task_id": "t1", "result_id": "res-1",
        "tasks": [{"task_id": "t1", "state": "queued"}],
    }))
    .unwrap();
    assert_eq!(not_running["ok"], true);
    assert!(not_running["target_index"].is_null());

    let bad_schema = WatchdogSchedulerStatePolicy::probe(&json!({
        "kind": "normalize_state", "schema_version": 2, "tasks_is_list": true,
    }))
    .unwrap();
    assert_eq!(bad_schema["valid"], false);
    assert_eq!(bad_schema["reset_empty"], true);
}
