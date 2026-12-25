use super::ExhaustiveRecordPolicy;
use serde_json::json;

#[test]
fn classifies_korean_and_english_exhaustive_requests_and_bootstrap_kind() {
    assert_eq!(
        ExhaustiveRecordPolicy::probe(
            "exhaustive-request-classify",
            &json!({"text": "여기 있는 워크트리를 전부 정리해줘"})
        ),
        Some(json!({"is_exhaustive": true, "bootstrap_kind": "worktrees"}))
    );
    assert_eq!(
        ExhaustiveRecordPolicy::probe(
            "exhaustive-request-classify",
            &json!({"text": "Clean up ALL merged branches to the end"})
        ),
        Some(json!({"is_exhaustive": true, "bootstrap_kind": "merged_branches"}))
    );
    assert_eq!(
        ExhaustiveRecordPolicy::probe(
            "exhaustive-request-classify",
            &json!({"text": "Fix one typo in README.md"})
        ),
        Some(json!({"is_exhaustive": false, "bootstrap_kind": null}))
    );
}

#[test]
fn reconciles_manifest_and_reverts_still_present_worktrees() {
    assert_eq!(
        ExhaustiveRecordPolicy::probe(
            "exhaustive-reconcile-manifest",
            &json!({
                "kind": "worktrees",
                "entries": [["/wt/a", "verified_done"], ["/wt/b", "verified_done"], ["/wt/c", "blocked"]],
                "current_items": ["/wt/b", "/wt/new-d"],
            })
        ),
        Some(json!({
            "total": 3,
            "verified_done": 1,
            "preserved": 0,
            "blocked": 1,
            "unexamined": 1,
            "new_candidates": ["/wt/new-d"],
            "unexamined_ids": ["/wt/b"],
            "blocked_ids": ["/wt/c"],
            "summary_line": "열거 3 / 완료 1 / 보존 0 / 차단 1 / 미조사 1",
        }))
    );
}

#[test]
fn formats_completion_failures_and_stop_continuation_notes() {
    let summary = "열거 4 / 완료 1 / 보존 0 / 차단 1 / 미조사 2";
    let failures = ExhaustiveRecordPolicy::probe(
        "exhaustive-completion-report",
        &json!({
            "kind": "failures",
            "unexamined": 2,
            "blocked": 1,
            "summary_line": summary,
            "unexamined_ids": ["a", "b"],
            "blocked_ids": ["c"],
            "command": "python3 rec.py",
        }),
    )
    .expect("failures");
    let rows = failures["failures"].as_array().expect("rows");
    assert_eq!(rows.len(), 2);
    assert!(rows[0].as_str().unwrap().contains("2 unexamined item(s)"));
    assert!(rows[1].as_str().unwrap().contains("1 blocked item(s)"));

    assert_eq!(
        ExhaustiveRecordPolicy::probe(
            "exhaustive-completion-report",
            &json!({
                "kind": "stop_note",
                "has_actionable_remaining": true,
                "summary_line": summary,
                "batch": ["a", "b"],
            })
        ),
        Some(json!({
            "note": format!("Exhaustive manifest remaining ({summary}). Continue the next batch now (do not stop early): a, b")
        }))
    );
}

#[test]
fn validates_record_cli_transitions_updates_and_status_counts() {
    assert_eq!(
        ExhaustiveRecordPolicy::probe(
            "exhaustive-record-policy",
            &json!({"kind": "validate_cli", "has_items": true, "status": null})
        ),
        Some(json!({"valid": false, "error": "--item needs --status"}))
    );
    assert_eq!(
        ExhaustiveRecordPolicy::probe(
            "exhaustive-record-policy",
            &json!({"kind": "validate_transition", "status": "preserved", "reason": "  \t ", "item_exists": true})
        ),
        Some(json!({
            "valid": false,
            "error_kind": "value",
            "error": "status 'preserved' requires a non-empty reason",
            "trimmed_reason": null,
        }))
    );
    assert_eq!(
        ExhaustiveRecordPolicy::probe(
            "exhaustive-record-policy",
            &json!({
                "kind": "plan_and_count",
                "explicit_items": ["y", "a", "y"],
                "remaining": "preserved",
                "status": "verified_done",
                "unexamined": ["z", "a", "y", "x"],
            })
        ),
        Some(json!({
            "valid": true,
            "error": null,
            "updates": [
                ["y", "verified_done"],
                ["a", "verified_done"],
                ["y", "verified_done"],
                ["z", "preserved"],
                ["x", "preserved"],
            ],
        }))
    );
    assert_eq!(
        ExhaustiveRecordPolicy::probe(
            "exhaustive-record-policy",
            &json!({"kind": "count_statuses", "statuses": ["verified_done", "preserved", null, "verified_done"]})
        ),
        Some(json!({"counts": {"verified_done": 2, "preserved": 1, "unexamined": 1}}))
    );
}
