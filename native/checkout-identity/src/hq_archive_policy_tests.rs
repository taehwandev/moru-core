use super::HqArchivePolicy;
use serde_json::json;

#[test]
fn cli_validate_handles_flags_abbreviations_days_and_errors() {
    let ok = HqArchivePolicy::probe(
        "hq-archive-cli-validate",
        &json!({"argv": ["--proj", "/tmp/p", "--d=14", "preview"]}),
    )
    .unwrap();
    assert_eq!(ok["status"], "ok");
    assert_eq!(ok["action"], "preview");
    assert_eq!(ok["project"], "/tmp/p");
    assert_eq!(ok["days"], 14);

    let help = HqArchivePolicy::probe("hq-archive-cli-validate", &json!({"argv": ["-h"]})).unwrap();
    assert_eq!(help["status"], "help");
    assert_eq!(help["exit_code"], 0);

    let bad_days = HqArchivePolicy::probe(
        "hq-archive-cli-validate",
        &json!({"argv": ["--project", "/tmp/p", "--days", "0", "apply"]}),
    )
    .unwrap();
    assert_eq!(bad_days["status"], "error");
    assert_eq!(bad_days["error_kind"], "invalid_days");

    let bad_int = HqArchivePolicy::probe(
        "hq-archive-cli-validate",
        &json!({"argv": ["--project", "/tmp/p", "--days", "abc", "preview"]}),
    )
    .unwrap();
    assert_eq!(bad_int["error_kind"], "invalid_int");

    let bad_action = HqArchivePolicy::probe(
        "hq-archive-cli-validate",
        &json!({"argv": ["--project", "/tmp/p", "delete"]}),
    )
    .unwrap();
    assert_eq!(bad_action["error_kind"], "invalid_action");
}

#[test]
fn eligibility_enforces_retention_session_and_leader_report_guards() {
    // Cutoff: 2026-12-12T00:00:00Z = 1797033600_000_000 us
    let cutoff = 1_797_033_600_000_000i64;
    let ok_run = HqArchivePolicy::probe(
        "hq-archive-classify-eligibility",
        &json!({
            "kind": "run", "key": "r1", "cutoff_epoch_us": cutoff,
            "row": {"runId": "r1", "state": "done", "finishedAt": "2026-12-01T09:00:00+09:00", "sessionClosed": true, "sessionId": "s1"},
        }),
    )
    .unwrap();
    assert_eq!(ok_run["eligible"], true);
    assert_eq!(ok_run["archive_month"], "2026-12");

    let open_session = HqArchivePolicy::probe(
        "hq-archive-classify-eligibility",
        &json!({
            "kind": "run", "key": "r1", "cutoff_epoch_us": cutoff,
            "row": {"runId": "r1", "state": "done", "finishedAt": "2026-12-01T00:00:00Z", "sessionClosed": 1, "sessionId": "s1"},
        }),
    )
    .unwrap();
    assert_eq!(open_session["eligible"], false);
    assert_eq!(open_session["reason"], "open_session");

    let naive_ts = HqArchivePolicy::probe(
        "hq-archive-classify-eligibility",
        &json!({
            "kind": "run", "key": "r1", "cutoff_epoch_us": cutoff,
            "row": {"runId": "r1", "state": "done", "finishedAt": "2026-12-01T00:00:00"},
        }),
    )
    .unwrap();
    assert_eq!(naive_ts["eligible"], false);
    assert_eq!(naive_ts["reason"], "missing_or_unexpired_timestamp");

    let unreported = HqArchivePolicy::probe(
        "hq-archive-classify-eligibility",
        &json!({
            "kind": "lead_receipt", "key": "leadreq-a", "cutoff_epoch_us": cutoff,
            "request_source": "leader", "reported_marker_present": false,
            "row": {"id": "leadreq-a", "state": "done", "doneAt": "2026-12-01T00:00:00Z"},
        }),
    )
    .unwrap();
    assert_eq!(unreported["eligible"], false);
    assert_eq!(unreported["reason"], "unreported_leader_result");

    let sub_active = HqArchivePolicy::probe(
        "hq-archive-classify-eligibility",
        &json!({
            "kind": "sub_request", "key": "subreq-a", "filename": "subreq-a.processed.json",
            "run_present": true, "live_request_exists": false, "waiting_request_exists": true,
            "row": {"runId": "r1"},
        }),
    )
    .unwrap();
    assert_eq!(sub_active["eligible"], false);
    assert_eq!(sub_active["reason"], "active_sub_request_file");
}

#[test]
fn index_plan_and_report_projection_preserve_safety_and_order() {
    let conflict = HqArchivePolicy::probe(
        "hq-archive-index-plan",
        &json!({
            "mode": "merge_apply", "preview_matches": true, "any_destination_exists": false,
            "entries": [{"source": "runs/a", "path": "archive/2026-11/runs/a"}],
            "preview": [{"source": "runs/a", "path": "archive/2026-12/runs/a"}],
        }),
    )
    .unwrap();
    assert_eq!(conflict["allow_apply"], false);
    assert_eq!(conflict["reason"], "destination_changed");

    let resolved = HqArchivePolicy::probe(
        "hq-archive-index-plan",
        &json!({
            "mode": "resolve_path", "relative": "runs/a/status.json", "live_exists": false,
            "entries": [{"source": "runs/a", "path": "archive/2026-12/runs/a"}],
        }),
    )
    .unwrap();
    assert_eq!(resolved["valid"], true);
    assert_eq!(resolved["from_archive"], true);
    assert_eq!(resolved["resolved"], "archive/2026-12/runs/a/status.json");

    let escape = HqArchivePolicy::probe(
        "hq-archive-index-plan",
        &json!({"mode": "resolve_path", "relative": "../outside", "live_exists": false, "entries": []}),
    )
    .unwrap();
    assert_eq!(escape["valid"], false);
    assert_eq!(escape["reason"], "unsafe_archive_path");

    let report = HqArchivePolicy::probe(
        "hq-archive-project-report",
        &json!({
            "entries": [
                {"source": "runs/b", "files": 2, "bytes": 30},
                {"source": "runs/a", "files": 1, "bytes": 12},
            ]
        }),
    )
    .unwrap();
    assert_eq!(report["files"], 3);
    assert_eq!(report["bytes"], 42);
    assert_eq!(report["entries"][0]["source"], "runs/a");
}
