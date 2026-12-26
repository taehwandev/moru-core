//! owner: Unit tests for HookTransferCancelPolicy.
//! allowed imports: super::HookTransferCancelPolicy and serde_json.
//! forbidden imports: filesystem, process execution, environment reads, locks, and writes.
//! callers/tests: hook_transfer_cancel_policy unit test suite.
//! verification: rustfmt --check --edition 2021 (cargo test deferred per full-migration.md).

use super::HookTransferCancelPolicy;
use serde_json::{json, Value};

#[test]
fn validate_receipt_enforces_schema_reason_digests_and_bindings() {
    let hex64 = "a".repeat(64);
    let receipt = json!({
        "schema_version": 1,
        "status": "cancelled",
        "reason": "transferred_to_completed_linked_worktree",
        "source_run_id": "run1",
        "replacement_run_id": "run2",
        "request_fingerprint": hex64,
        "created_at": "2026-12-26T00:00:00+00:00",
        "verified_worktree_signature": "b".repeat(64),
    });
    assert_eq!(
        HookTransferCancelPolicy::probe(
            "hook-transfer-cancel-policy",
            &json!({
                "kind": "validate_receipt",
                "cancellation": receipt,
                "source_run_id": "run1",
                "request_fingerprint": "a".repeat(64),
            })
        ),
        Some(json!({"failure": Value::Null, "needs_timestamp_check": false}))
    );

    let mismatched = HookTransferCancelPolicy::probe(
        "hook-transfer-cancel-policy",
        &json!({
            "kind": "validate_receipt",
            "cancellation": receipt,
            "source_run_id": "other",
            "request_fingerprint": Value::Null,
        }),
    )
    .expect("mismatch reply");
    assert_eq!(
        mismatched["failure"],
        json!("cancellation receipt source_run_id does not match the bound source run")
    );
}

#[test]
fn scope_settlement_and_transfer_checks_match_python_wording() {
    let dirty = HookTransferCancelPolicy::probe(
        "hook-transfer-cancel-policy",
        &json!({"kind": "recorded_scope_refusal", "changed": 3}),
    )
    .expect("dirty reply");
    assert!(dirty["refusal"][0]
        .as_str()
        .expect("line")
        .contains("recorded 3 changed path(s)"));

    let foreign = HookTransferCancelPolicy::probe(
        "hook-transfer-cancel-policy",
        &json!({
            "kind": "settlement_refusal",
            "refusals": [],
            "state": "running",
            "is_cancellable_state": true,
            "require_owner": true,
            "owner_is_recorded": true,
            "owner_matches_process": false,
        }),
    )
    .expect("foreign reply");
    assert!(foreign["refusal"]
        .as_str()
        .expect("msg")
        .contains("owned by another runtime process"));

    let transfer = HookTransferCancelPolicy::probe(
        "hook-transfer-cancel-policy",
        &json!({
            "kind": "validate_transfer_checks",
            "paths": {
                "source_project_matches": true,
                "source_rules_matches": true,
                "replacement_rules_matches": true,
                "same_evidence": false,
                "same_project": false
            },
            "git": {
                "source_is_checkout": true,
                "replacement_is_checkout": true,
                "same_common_dir": true,
                "git_status_ok": true,
                "git_status_dirty": true
            },
            "source_run": {
                "registered": true,
                "cancellable": true,
                "owned": true,
                "request_fingerprint": "fp1",
                "command": "refactor"
            },
            "replacement_run": {
                "registered": true,
                "completed": false,
                "request_fingerprint": "fp2",
                "command": "bugfix"
            },
            "session": {
                "source_present": true,
                "same_session": false
            }
        }),
    )
    .expect("transfer reply");
    let failures = transfer["failures"].as_array().expect("failures");
    assert_eq!(failures.len(), 5);
}
