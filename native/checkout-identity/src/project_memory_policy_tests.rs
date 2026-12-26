use super::*;

#[test]
fn retire_policy_handles_idempotency_transitions_and_self_replace_rejection() {
    let active = ProjectMemoryPolicy::probe(
        "memory-retire-policy",
        &json!({
            "record_id": "0123456789abcdef",
            "status": "active",
            "replaced_by": "fedcba9876543210",
            "retired_at": "2026-12-26T00:00:00+00:00",
        }),
    )
    .unwrap();
    assert_eq!(active["already_retired"], json!(false));
    assert_eq!(active["write_needed"], json!(true));
    assert_eq!(active["set_replaced_by"], json!("fedcba9876543210"));

    let retired = ProjectMemoryPolicy::probe(
        "memory-retire-policy",
        &json!({
            "record_id": "0123456789abcdef",
            "status": "retired",
            "replaced_by": "",
            "retired_at": "2026-12-26T00:00:00+00:00",
        }),
    )
    .unwrap();
    assert_eq!(retired["already_retired"], json!(true));
    assert_eq!(retired["write_needed"], json!(false));

    assert!(ProjectMemoryPolicy::probe(
        "memory-retire-policy",
        &json!({
            "record_id": "0123456789abcdef",
            "status": "active",
            "replaced_by": "0123456789abcdef",
            "retired_at": "2026-12-26T00:00:00+00:00",
        }),
    )
    .is_none());
}

#[test]
fn cli_guard_blocks_mixed_recall_bad_retire_id_and_negative_days() {
    let mixed = ProjectMemoryPolicy::probe(
        "memory-cli-guard",
        &json!({
            "command": "recall",
            "has_analysis_question": true,
            "has_analysis_context": false,
            "has_request": true,
            "has_target_summary": false,
            "has_target_paths": false,
        }),
    )
    .unwrap();
    assert_eq!(mixed["valid"], json!(false));
    assert_eq!(
        mixed["error"],
        json!("analysis lookup cannot be mixed with lexical recall options")
    );

    let bad_id = ProjectMemoryPolicy::probe(
        "memory-cli-guard",
        &json!({"command": "retire", "record_id": "NOT-HEX"}),
    )
    .unwrap();
    assert_eq!(bad_id["valid"], json!(false));
    assert_eq!(bad_id["error"], json!("invalid memory id"));

    let neg = ProjectMemoryPolicy::probe(
        "memory-cli-guard",
        &json!({"command": "consolidate", "within_days": -1}),
    )
    .unwrap();
    assert_eq!(neg["valid"], json!(false));
    assert_eq!(neg["error"], json!("--within-days must not be negative"));
}

#[test]
fn summary_notice_quotes_paths_like_python_shlex_and_suppresses_empty_counts() {
    let empty = ProjectMemoryPolicy::probe(
        "memory-summary-notice",
        &json!({
            "counts": {"expired": 0, "expiring": 0, "duplicates": 0, "shared_source": 0, "unfinished": 0},
            "project": "/tmp/my repo",
            "launcher": "moru-hook",
        }),
    )
    .unwrap();
    assert_eq!(empty["line"], json!(""));
    assert_eq!(empty["has_findings"], json!(false));

    let notice = ProjectMemoryPolicy::probe(
        "memory-summary-notice",
        &json!({
            "counts": {"expired": 1, "expiring": 0, "duplicates": 2, "shared_source": 0, "unfinished": 1},
            "project": "/tmp/o'brien 한글",
            "launcher": "/home/u/.moru/bin/moru-hook",
        }),
    )
    .unwrap();
    assert_eq!(notice["has_findings"], json!(true));
    assert_eq!(
        notice["command"],
        json!("/home/u/.moru/bin/moru-hook project-memory --project '/tmp/o'\"'\"'brien 한글' consolidate")
    );
    assert_eq!(
        notice["line"],
        json!("Project memory upkeep: expired=1 expiring=0 duplicates=2 shared_source=0 unfinished=1 -> /home/u/.moru/bin/moru-hook project-memory --project '/tmp/o'\"'\"'brien 한글' consolidate")
    );
}

#[test]
fn analysis_freshness_preserves_positions_and_declines_partial_validation() {
    let current = "a".repeat(64);
    let stale = "b".repeat(64);
    let mut request = json!({"current": current, "snapshots": [stale, current, current, stale]});
    assert_eq!(
        ProjectMemoryPolicy::probe("memory-analysis-freshness", &request),
        Some(json!({"positions": [1, 2]}))
    );
    request["current"] = json!("c".repeat(64));
    assert_eq!(
        ProjectMemoryPolicy::analysis_freshness(&request),
        Some(json!({"positions": []}))
    );
    request["snapshots"][3] = json!("A".repeat(64));
    assert!(ProjectMemoryPolicy::analysis_freshness(&request).is_none());
}
