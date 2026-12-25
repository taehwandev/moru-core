use super::*;

#[test]
fn snapshot_validate_checks_manifest_and_required_fields() {
    let ok = OsStatusPolicy::probe(
        "os-status-snapshot-validate",
        &json!({
            "kind": "snapshot",
            "present_keys": ["api_version", "snapshot_id", "captured_at", "consistency", "api_contract", "task_counts", "events"],
            "api_version": 2,
            "consistency": "project-state-lock",
            "api_contract": {
                "contract_version": 1, "status_api_version": 2, "task_schema_version": 1,
                "capsule_schema_version": 3, "evidence_schema_version": 1, "event_schema_version": 1,
            },
            "has_runtime_adapters": true,
            "adapter_failures": [],
        }),
    )
    .unwrap();
    assert_eq!(ok["failures"], json!([]));

    let bad = OsStatusPolicy::probe(
        "os-status-snapshot-validate",
        &json!({
            "kind": "api_manifest",
            "manifest": {"contract_version": 99, "status_api_version": 2},
        }),
    )
    .unwrap();
    assert!(bad["failures"].as_array().unwrap().len() >= 5);
}

#[test]
fn goal_schema_enforces_aggregate_only_bounds_and_median_types() {
    let valid_even = json!({
        "schemaVersion": 1,
        "workType": "fix",
        "goal": {
            "turns": 2, "zeroUsageRecordTurns": 0, "usageRecords": 2,
            "freshInput": 100, "cachedInput": 50, "cacheWriteInput": 0, "output": 20,
            "freshInputPlusOutputP90": 70, "usageRecordsP90": 1,
            "freshInputPlusOutputMedian": 60.0, "usageRecordsMedian": 1.0,
            "topDecileTokenShare": 0.5,
        },
        "coverage": {
            "invalidLines": 0, "duplicateRecords": 0, "orphanUsageRecords": 0,
            "unkeyedUsageRecords": 0, "usageWithoutTotals": 0, "supersededTurns": 0,
            "openTurns": 0, "manualTurns": 0, "manualUsageRecords": 0,
            "unknownTurns": 0, "unknownUsageRecords": 0,
        },
    });
    assert_eq!(
        OsStatusPolicy::probe(
            "os-status-goal-schema",
            &json!({"report": valid_even, "work_type": "fix"})
        ),
        Some(json!({"valid": true}))
    );

    let mut bad_median = valid_even.clone();
    bad_median["goal"]["freshInputPlusOutputMedian"] = json!(60);
    assert_eq!(
        OsStatusPolicy::probe(
            "os-status-goal-schema",
            &json!({"report": bad_median, "work_type": "fix"})
        ),
        Some(json!({"valid": false}))
    );
}

#[test]
fn snapshot_rollup_and_long_run_row_match_exact_labels() {
    let rollup = OsStatusPolicy::probe(
        "os-status-snapshot-rollup",
        &json!({
            "run_states": ["running", "paused", "completed", null],
            "task_states": ["queued", "queued", "", null],
            "event_types": ["run.started", ""],
        }),
    )
    .unwrap();
    assert_eq!(rollup["active_runs"], json!(2));
    assert_eq!(rollup["task_counts"], json!({"queued": 2, "unknown": 2}));
    assert_eq!(
        rollup["event_counts"],
        json!({"run.started": 1, "unknown": 1})
    );

    let stale_shell = OsStatusPolicy::probe(
        "os-status-long-run-row",
        &json!({
            "source": "셸",
            "folder_name": "run-1",
            "state": "running",
            "quota_limited": false,
            "usage_pause": false,
            "age_seconds": 60.0,
            "stale_seconds": 45.0,
            "doc_name": "build",
            "doc_phase": "test",
            "started_at": "2026-01-01T00:00:00Z",
            "when_iso": "2026-01-01T00:01:00+00:00",
            "log_relpath": ".moru/shell-runs/run-1/output.log",
        }),
    )
    .unwrap();
    assert_eq!(stale_shell["status"], json!("확인 필요"));
    assert_eq!(stale_shell["display_name"], json!("build · test"));
}
