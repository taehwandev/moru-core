use super::*;

#[test]
fn failure_policy_covers_all_lifecycle_recovery_branches() {
    let base = |overrides: &[(&str, Value)]| -> Value {
        let mut obj = json!({
            "success": false,
            "repair_cycle": 0,
            "invocation_error": false,
            "pending_closeout": false,
            "refreshable_failure": false,
            "fresh_start_required": false,
            "drift_receipt": "",
            "verification_failure": "",
        });
        for (k, v) in overrides {
            obj[*k] = v.clone();
        }
        obj
    };

    let ok = HookLifecyclePolicy::probe("hook-failure-policy", &base(&[("success", json!(true))]))
        .unwrap();
    assert_eq!(ok["policy"]["next_action"], json!("continue"));
    assert_eq!(ok["details"], json!([]));

    let ok_resumed = HookLifecyclePolicy::probe(
        "hook-failure-policy",
        &base(&[("success", json!(true)), ("repair_cycle", json!(1))]),
    )
    .unwrap();
    assert_eq!(
        ok_resumed["policy"]["next_action"],
        json!("resume_failed_checkpoint")
    );

    let fresh = HookLifecyclePolicy::probe(
        "hook-failure-policy",
        &base(&[("fresh_start_required", json!(true))]),
    )
    .unwrap();
    assert_eq!(
        fresh["policy"]["next_action"],
        json!("fresh_start_and_rerun_review")
    );

    let invoc = HookLifecyclePolicy::probe(
        "hook-failure-policy",
        &base(&[("invocation_error", json!(true))]),
    )
    .unwrap();
    assert_eq!(
        invoc["policy"]["next_action"],
        json!("fix_invocation_and_rerun")
    );

    let drift = HookLifecyclePolicy::probe(
        "hook-failure-policy",
        &base(&[("drift_receipt", json!("doc_receipt_then_review"))]),
    )
    .unwrap();
    assert_eq!(
        drift["policy"]["next_action"],
        json!("record_drift_receipts_rerun_review_and_retry_finish")
    );
    assert!(drift["details"][0]
        .as_str()
        .unwrap()
        .contains("review attestation is also stale"));

    let stop =
        HookLifecyclePolicy::probe("hook-failure-policy", &base(&[("repair_cycle", json!(1))]))
            .unwrap();
    assert_eq!(
        stop["policy"]["next_action"],
        json!("stop_after_repair_verification_failed")
    );
}

#[test]
fn worker_boundary_and_validate_args_enforce_exact_contracts() {
    let ro = HookLifecyclePolicy::probe(
        "hook-worker-boundary",
        &json!({"parent_readonly": "1", "expected_evidence": "", "actual_evidence": null}),
    )
    .unwrap();
    assert_eq!(ro["ok"], json!(false));

    let review_promote = HookLifecyclePolicy::probe(
        "hook-validate-args",
        &json!({
            "hook": "review",
            "commit_ready": false,
            "has_continue_from": false,
            "has_reuse_inputs": false,
            "request_classified": false,
            "has_classification_evidence": false,
            "has_request": false,
            "review_scope": "working-tree",
            "review_paths": ["  src/app.py  ", ""],
            "has_review_base": false,
            "has_review_head": false,
            "has_gate_name": false,
        }),
    )
    .unwrap();
    assert_eq!(review_promote["ok"], json!(true));
    assert_eq!(review_promote["review_scope"], json!("pathspec"));
    assert_eq!(review_promote["review_paths"], json!(["src/app.py"]));

    let bad_range = HookLifecyclePolicy::probe(
        "hook-validate-args",
        &json!({
            "hook": "review",
            "commit_ready": false,
            "has_continue_from": false,
            "has_reuse_inputs": false,
            "request_classified": false,
            "has_classification_evidence": false,
            "has_request": false,
            "review_scope": "commit-range",
            "review_paths": ["src/app.py"],
            "has_review_base": true,
            "has_review_head": true,
            "has_gate_name": false,
        }),
    )
    .unwrap();
    assert_eq!(bad_range["ok"], json!(false));
    assert!(bad_range["error"]
        .as_str()
        .unwrap()
        .contains("does not accept --review-path"));
}

#[test]
fn compact_start_effects_normalizes_target_and_enforces_approval_ceiling() {
    let long_target = format!("{} tail words here", "word ".repeat(50));
    let res = HookLifecyclePolicy::probe(
        "hook-compact-start-effects",
        &json!({
            "command": "refactor",
            "requested_effect": "",
            "approved_effect": "git_write",
            "raw_target_summary": long_target,
        }),
    )
    .unwrap();
    assert_eq!(res["shortened"], json!(true));
    assert!(res["target_chars"].as_u64().unwrap() <= 200);
    assert!(res["target_summary"].as_str().unwrap().ends_with('…'));
    assert_eq!(res["requested_effect"], json!("git_write"));
    assert_eq!(res["effective_effect"], json!("git_write"));
    assert_eq!(res["problem"], json!(""));

    let missing_approval = HookLifecyclePolicy::probe(
        "hook-compact-start-effects",
        &json!({
            "command": "commit",
            "requested_effect": "read",
            "approved_effect": "local_write",
            "raw_target_summary": "bounded commit",
        }),
    )
    .unwrap();
    assert_eq!(missing_approval["normalized_approved"], json!(""));
    assert_eq!(missing_approval["effective_effect"], json!("git_write"));
    assert!(missing_approval["problem"]
        .as_str()
        .unwrap()
        .contains("pass --approved-effect"));
}
