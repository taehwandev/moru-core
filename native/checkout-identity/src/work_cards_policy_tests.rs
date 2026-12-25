use super::*;

#[test]
fn validate_inputs_checks_open_settle_and_schema_version() {
    let work_id = "0123456789abcdef0123456789abcdef";
    let ok = WorkCardsPolicy::probe(
        "work-cards-validate-inputs",
        &json!({
            "kind": "open",
            "work_id": work_id,
            "run_id": "",
            "summary": "  fix\t 한글\n  bug  ",
        }),
    )
    .unwrap();
    assert_eq!(ok["valid"], json!(true));
    assert_eq!(ok["run_id"], json!(work_id));
    assert_eq!(ok["summary"], json!("fix 한글 bug"));

    let bad_summary = WorkCardsPolicy::probe(
        "work-cards-validate-inputs",
        &json!({
            "kind": "open",
            "work_id": work_id,
            "run_id": "",
            "summary": "bad\x00line",
        }),
    )
    .unwrap();
    assert_eq!(bad_summary["valid"], json!(false));

    let bad_state = WorkCardsPolicy::probe(
        "work-cards-validate-inputs",
        &json!({"kind": "settle", "work_id": "bad", "state": "active"}),
    )
    .unwrap();
    assert_eq!(bad_state["valid"], json!(false));
    assert_eq!(
        bad_state["error"],
        json!("cards settle only to ('done', 'cancelled')")
    );

    let bad_ver = WorkCardsPolicy::probe(
        "work-cards-validate-inputs",
        &json!({"kind": "schema_version", "version": 4}),
    )
    .unwrap();
    assert_eq!(bad_ver["valid"], json!(false));
    assert_eq!(
        bad_ver["error"],
        json!("unsupported work-card schema version 4")
    );
}

#[test]
fn stale_state_and_context_lines_enforce_liveness_and_recall_cap() {
    let done = WorkCardsPolicy::probe(
        "work-cards-stale-state",
        &json!({"project_exists": true, "registry_state": "completed"}),
    )
    .unwrap();
    assert_eq!(done["settled_state"], json!("done"));
    assert_eq!(done["is_stale"], json!(true));

    let active = WorkCardsPolicy::probe(
        "work-cards-stale-state",
        &json!({"project_exists": true, "registry_state": "running"}),
    )
    .unwrap();
    assert_eq!(active["settled_state"], json!(""));
    assert_eq!(active["is_stale"], json!(false));

    let missing_dir = WorkCardsPolicy::probe(
        "work-cards-stale-state",
        &json!({"project_exists": false, "registry_state": "running"}),
    )
    .unwrap();
    assert_eq!(missing_dir["settled_state"], json!("cancelled"));

    let ctx = WorkCardsPolicy::probe(
        "work-cards-context-lines",
        &json!({
            "live": [
                {"work_id": "a", "command": "fix", "updated_at": "2026-12-26T00:00:00Z", "summary": "first"},
                {"work_id": "b", "command": "review", "updated_at": "2026-12-25", "summary": "second"},
            ],
            "unchecked": 3,
            "max_items": 1,
        }),
    )
    .unwrap();
    assert_eq!(ctx["hidden"], json!(4));
    assert_eq!(ctx["lines"].as_array().unwrap().len(), 3);
    assert_eq!(ctx["lines"][1], json!("- a [fix, 2026-12-26] first"));
    assert_eq!(ctx["lines"][2], json!("- 4 more: `work-cards list`"));
}

#[test]
fn cli_close_formats_found_and_missing_outcomes() {
    let work_id = "0123456789abcdef0123456789abcdef";
    let ok = WorkCardsPolicy::probe(
        "work-cards-cli-close",
        &json!({"command": "close", "work_id": work_id, "state": "done", "changed": true}),
    )
    .unwrap();
    assert_eq!(ok["found"], json!(true));
    assert_eq!(ok["output"], json!({"work_id": work_id, "state": "done"}));

    let missing = WorkCardsPolicy::probe(
        "work-cards-cli-close",
        &json!({"command": "close", "work_id": work_id, "state": "cancelled", "changed": false}),
    )
    .unwrap();
    assert_eq!(missing["found"], json!(false));
    assert_eq!(missing["error"], json!(MISSING_ACTIVE_ERROR));
}
