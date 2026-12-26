use super::WatchdogIpcPolicy;
use serde_json::json;

#[test]
fn validate_event_enforces_safe_enum_opaque_ids_and_positive_attempt() {
    let ok = WatchdogIpcPolicy::probe(&json!({
        "kind": "validate_event",
        "event_type": "worker.heartbeat",
        "state": "running",
        "worker_id": "worker-1:slot_2",
        "result_id": "res.01",
        "attempt": 2,
    }))
    .unwrap();
    assert_eq!(ok["valid"], true);

    let bad_enum = WatchdogIpcPolicy::probe(&json!({
        "kind": "validate_event",
        "event_type": "Run Started",
        "state": "running",
        "worker_id": null, "result_id": null, "attempt": null,
    }))
    .unwrap();
    assert_eq!(bad_enum["valid"], false);
    assert_eq!(bad_enum["error"], "event_type must be a safe enum");

    let bad_worker = WatchdogIpcPolicy::probe(&json!({
        "kind": "validate_event",
        "event_type": "worker.heartbeat",
        "state": "running",
        "worker_id": "../secret path", "result_id": null, "attempt": 1,
    }))
    .unwrap();
    assert_eq!(bad_worker["valid"], false);
    assert_eq!(
        bad_worker["error"],
        "worker_id must be an opaque identifier"
    );

    let bad_attempt = WatchdogIpcPolicy::probe(&json!({
        "kind": "validate_event",
        "event_type": "worker.heartbeat",
        "state": "running",
        "worker_id": "w1", "result_id": null, "attempt": 0,
    }))
    .unwrap();
    assert_eq!(bad_attempt["valid"], false);
    assert_eq!(bad_attempt["error"], "attempt must be a positive integer");
}

#[test]
fn filter_summarize_and_append_bounds_handle_schema_and_cap() {
    let events = json!([
        {"event_type": "run.started"},
        "malformed",
        {"event_type": "worker.heartbeat"},
        {"event_type": "worker.heartbeat"},
        {"event_type": ""},
    ]);
    let filtered = WatchdogIpcPolicy::probe(&json!({
        "kind": "filter_events", "schema_version": 1, "events": events,
        "event_type": "worker.heartbeat",
    }))
    .unwrap();
    assert_eq!(filtered["indexes"], json!([2, 3]));

    let summary = WatchdogIpcPolicy::probe(&json!({
        "kind": "summarize_events", "schema_version": 1, "events": events,
    }))
    .unwrap();
    assert_eq!(summary["total"], 4);
    assert_eq!(
        summary["counts"],
        json!({"run.started": 1, "unknown": 1, "worker.heartbeat": 2})
    );

    let bounds = WatchdogIpcPolicy::probe(&json!({
        "kind": "append_bounds", "schema_version": 1, "events_is_list": true,
        "existing_count": 500, "max_events": 500,
    }))
    .unwrap();
    assert_eq!(bounds["reset_list"], false);
    assert_eq!(bounds["keep_from_index"], 1);
    assert_eq!(bounds["dropped_count"], 1);
}
