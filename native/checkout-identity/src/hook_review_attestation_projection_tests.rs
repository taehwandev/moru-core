use super::*;

#[test]
fn projects_ledger_fields_gate_record_and_allowlisted_failure_fields() {
    let att = json!({
        "attestation_id": "a".repeat(64),
        "review_scope": "working-tree",
        "review_paths_fingerprint": "b".repeat(64),
        "changed_path_count": 3,
        "review_subject_fingerprint": "c".repeat(64),
    });
    let gate = HookReviewAttestationProjection::probe(
        "hook-review-attestation-projection",
        &json!({
            "kind": "gate_record",
            "attestation": att,
            "workflow_validate_rc": 0,
            "vibeguard_overall": "Ready",
            "reported_findings": true,
        }),
    )
    .unwrap();
    assert!(gate["evidence"]
        .as_str()
        .unwrap()
        .contains("reported findings"));
    assert_eq!(gate["fields"]["review_outcome"], json!("findings"));
    assert_eq!(gate["fields"]["changed_path_count"], json!("3"));

    let fail_fields = HookReviewAttestationProjection::probe(
        "hook-review-attestation-projection",
        &json!({
            "kind": "failure_fields",
            "signature": "sig123",
            "review_snapshot_stability": {
                "snapshot_available": true,
                "changed_fields": ["files", "/secret/path", "limits", "raw_hash"],
            },
        }),
    )
    .unwrap();
    assert_eq!(
        fail_fields["fields"]["review_snapshot_available"],
        json!("true")
    );
    assert_eq!(
        fail_fields["fields"]["review_snapshot_changed_fields"],
        json!("files, limits")
    );
}

#[test]
fn projects_canonical_attestation_payload_and_classifies_stability() {
    let sha = "a".repeat(64);
    let projected = HookReviewAttestationProjection::probe(
        "hook-review-attestation-projection",
        &json!({
            "kind": "project_attestation_payload",
            "agent_run_id": "run-1",
            "preflight_evidence": {"path": "runs/r/preflight.json", "sha256": sha},
            "route_fingerprint": sha,
            "project_git": {"head": "1".repeat(40)},
            "rules_git": {"head": "2".repeat(40)},
            "rules_inputs": null,
            "protected_rules_inputs": null,
            "review_checks": null,
            "project_inputs": null,
            "review_scope": "working-tree",
            "review_paths": [],
            "review_paths_fingerprint": sha,
            "review_subject": {"kind": "working-tree"},
            "review_subject_fingerprint": sha,
            "changed_path_count": 1,
            "vibeguard_overall": "Ready",
        }),
    )
    .unwrap();
    let id = projected["attestation_id"].as_str().unwrap();
    assert_eq!(id.len(), 64);
    assert_eq!(projected["payload"]["attestation_id"], json!(id));

    let wt = HookReviewAttestationProjection::probe(
        "hook-review-attestation-projection",
        &json!({
            "kind": "worktree_stability",
            "subject_kind": "working-tree",
            "status_after_rc": 0,
            "status_after_review_only": false,
            "full_status_after_rc": 0,
            "full_status_after_review_only": false,
            "subject_changed": false,
            "paths_changed": false,
            "full_changed": true,
        }),
    )
    .unwrap();
    assert_eq!(
        wt["failures"],
        json!(["review hook changed files outside the review pathspec; review hooks must stay read-only"])
    );

    let snap = HookReviewAttestationProjection::probe(
        "hook-review-attestation-projection",
        &json!({
            "kind": "snapshot_stability",
            "before": {"files": {"a": 1}, "scope": "working-tree"},
            "after": null,
            "capture_failure": {"kind": "git_read_failed", "operation": "status", "returncode": 128},
        }),
    )
    .unwrap();
    assert_eq!(snap["stable"], json!(false));
    assert!(snap["failure"]
        .as_str()
        .unwrap()
        .contains("(local Git status exited 128)"));
}
