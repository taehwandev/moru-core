use super::FinishStatusPolicy;
use serde_json::json;

#[test]
fn cli_parse_handles_precedence_abbreviations_negative_numbers_and_errors() {
    let ok = FinishStatusPolicy::probe(
        "finish-status-cli-parse",
        &json!({
            "argv": [
                "--run-id=deadbeef",
                "--project",
                "unused",
                "--proj=/tmp/repo",
                "--run",
                "-1.5",
            ]
        }),
    )
    .unwrap();
    assert_eq!(ok["status"], "ok");
    assert_eq!(ok["project"], "/tmp/repo");
    assert_eq!(ok["run_id"], "-1.5");
    assert_eq!(ok["exit_code"], 0);

    let dash = FinishStatusPolicy::probe(
        "finish-status-cli-parse",
        &json!({"argv": ["--project", "-", "--run-id="]}),
    )
    .unwrap();
    assert_eq!(dash["status"], "ok");
    assert_eq!(dash["project"], "-");
    assert_eq!(dash["run_id"], "");

    let help = FinishStatusPolicy::probe(
        "finish-status-cli-parse",
        &json!({"argv": ["--unknown", "--he"]}),
    )
    .unwrap();
    assert_eq!(help["status"], "help");
    assert_eq!(help["exit_code"], 0);

    let missing_val = FinishStatusPolicy::probe(
        "finish-status-cli-parse",
        &json!({"argv": ["--project", "--help"]}),
    )
    .unwrap();
    assert_eq!(missing_val["status"], "error");
    assert_eq!(missing_val["error_kind"], "expected_argument");
    assert_eq!(missing_val["error_detail"], "--project");
    assert_eq!(missing_val["exit_code"], 2);

    let bad_num = FinishStatusPolicy::probe(
        "finish-status-cli-parse",
        &json!({"argv": ["--project=/tmp/a", "--run-id", "-1e5"]}),
    )
    .unwrap();
    assert_eq!(bad_num["error_kind"], "expected_argument");
    assert_eq!(bad_num["error_detail"], "--run-id");

    let dd_help = FinishStatusPolicy::probe(
        "finish-status-cli-parse",
        &json!({"argv": ["--project=/tmp/a", "--", "--help"]}),
    )
    .unwrap();
    assert_eq!(dd_help["error_kind"], "unrecognized_arguments");
    assert_eq!(dd_help["error_detail"], "-- --help");

    let missing_req = FinishStatusPolicy::probe(
        "finish-status-cli-parse",
        &json!({"argv": ["--", "--project=/tmp/a"]}),
    )
    .unwrap();
    assert_eq!(missing_req["error_kind"], "missing_required");
    assert_eq!(missing_req["error_detail"], "--project");

    let ignored =
        FinishStatusPolicy::probe("finish-status-cli-parse", &json!({"argv": ["-hx"]})).unwrap();
    assert_eq!(ignored["error_kind"], "ignored_argument");
    assert_eq!(ignored["error_detail"], "-h/--help");
}

#[test]
fn select_run_enforces_moru_dir_preflight_normalization_and_id_validation() {
    let unavailable = FinishStatusPolicy::probe(
        "finish-status-select-run",
        &json!({
            "moru_dir_exists": false,
            "requested_run_id": "abcd1234",
            "preflight_evidence": null,
        }),
    )
    .unwrap();
    assert_eq!(unavailable["proceed"], false);
    assert_eq!(unavailable["early_status"], "unavailable");
    assert_eq!(unavailable["target_run_id"], "abcd1234");

    let unverified = FinishStatusPolicy::probe(
        "finish-status-select-run",
        &json!({
            "moru_dir_exists": true,
            "requested_run_id": "",
            "preflight_evidence": ".moru/runs/abcd1234/preflight.json",
        }),
    )
    .unwrap();
    assert_eq!(unverified["proceed"], false);
    assert_eq!(unverified["early_status"], "unverified");

    let invalid = FinishStatusPolicy::probe(
        "finish-status-select-run",
        &json!({
            "moru_dir_exists": true,
            "requested_run_id": "../escape",
            "preflight_evidence": "C:\\repo\\.moru\\runs\\abcd1234\\preflight.json",
        }),
    )
    .unwrap();
    assert_eq!(invalid["proceed"], false);
    assert_eq!(invalid["early_status"], "invalid_run_id");
    assert_eq!(invalid["finish_run_id"], "abcd1234");

    let matched = FinishStatusPolicy::probe(
        "finish-status-select-run",
        &json!({
            "moru_dir_exists": true,
            "requested_run_id": null,
            "preflight_evidence": "C:\\repo\\.moru\\runs\\ABCD-1234\\PREFLIGHT.JSON\n",
        }),
    )
    .unwrap();
    assert_eq!(matched["proceed"], true);
    assert_eq!(matched["target_run_id"], "ABCD-1234");
    assert_eq!(matched["finish_matches_target"], true);
}

#[test]
fn classify_evidence_uses_latest_registry_entry_and_finish_precedence() {
    let failed_latest = FinishStatusPolicy::probe(
        "finish-status-classify",
        &json!({
            "target_run_id": "abcd1234",
            "finish_present": true,
            "finish_matches_target": true,
            "failure_count": 0,
            "missed_gates": [],
            "vibeguard_overall": "Ready",
            "has_finish_timestamp": false,
            "registry_runs": [
                {"index": 0, "run_id": "abcd1234", "state_is_completed": true, "state_display": "completed"},
                {"index": 1, "run_id": "abcd1234", "state_is_completed": false, "state_display": "running"},
            ],
            "finish_path": "/repo/.moru/finish.json",
            "registry_path": "/repo/.moru/run-registry.json",
        }),
    )
    .unwrap();
    assert_eq!(failed_latest["matched_registry_index"], 1);
    assert_eq!(failed_latest["finish_verified"], false);
    assert_eq!(failed_latest["finish_status"], "failed");
    assert_eq!(failed_latest["recorded_at_source"], "registry");
    assert_eq!(failed_latest["evidence_path"], "/repo/.moru/finish.json");

    let reg_only = FinishStatusPolicy::probe(
        "finish-status-classify",
        &json!({
            "target_run_id": "abcd1234",
            "finish_present": true,
            "finish_matches_target": false,
            "failure_count": 0,
            "missed_gates": [],
            "vibeguard_overall": "Ready",
            "has_finish_timestamp": true,
            "registry_runs": [
                {"index": 2, "run_id": "abcd1234", "state_is_completed": true, "state_display": "completed"},
            ],
            "finish_path": "/repo/.moru/finish.json",
            "registry_path": "/repo/.moru/run-registry.json",
        }),
    )
    .unwrap();
    assert_eq!(reg_only["finish_verified"], false);
    assert_eq!(reg_only["finish_status"], "completed");
    assert_eq!(reg_only["evidence_path"], "/repo/.moru/run-registry.json");
    assert_eq!(reg_only["recorded_at_source"], "registry");

    let missing = FinishStatusPolicy::probe(
        "finish-status-classify",
        &json!({
            "target_run_id": "ffffffff",
            "finish_present": false,
            "finish_matches_target": false,
            "failure_count": 0,
            "missed_gates": [],
            "vibeguard_overall": null,
            "has_finish_timestamp": false,
            "registry_runs": [],
            "finish_path": "/repo/.moru/finish.json",
            "registry_path": "/repo/.moru/run-registry.json",
        }),
    )
    .unwrap();
    assert_eq!(missing["finish_verified"], false);
    assert_eq!(missing["finish_status"], "missing");
    assert_eq!(missing["recorded_at_source"], "none");
    assert_eq!(missing["evidence_path"], "/repo/.moru/finish.json");

    assert!(FinishStatusPolicy::probe(
        "finish-status-classify",
        &json!({"target_run_id": "../escape"}),
    )
    .is_none());
}
